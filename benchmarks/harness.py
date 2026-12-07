"""Drive OpenPoke end to end, in-process, and record what happened on every turn.

Call `configure_env()` BEFORE importing anything from `server` (settings and state paths are read
at import time). Then:

    async with Bench() as bench:
        await bench.reset()
        bench.mock.seed_demo()
        turn = await bench.say("what's the latest from alice?")
        turn.replies, turn.ttfr, turn.ttd, turn.cost, turn.by_purpose, turn.routed_agents ...

Requests go through the real FastAPI routes (httpx ASGITransport). ASGITransport does not run
startup events, so the email watcher and trigger scheduler stay off and add no background calls.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any

import httpx

from benchmarks import compat, guard
from benchmarks.human import HumanPacer

_EVENTS: list[tuple[float, str, str]] = []  # (monotonic time, log tag, payload) for every conversation-log append


def configure_env(data_dir: str, *, api_key: str | None = None) -> None:
    """Isolate state in `data_dir`, use the mock Gmail, and keep it all in memory."""

    os.environ.update(OPENPOKE_DATA_DIR=data_dir, OPENPOKE_GMAIL_BACKEND="mock")
    for name, value in (("STATE_PATH", "memory"), ("SEED", "none"), ("AUTO_CONNECT", "1")):
        os.environ[f"OPENPOKE_MOCK_GMAIL_{name}"] = value
        os.environ[f"MOCK_GMAIL_{name}"] = value  # the baseline tree reads the pre-rename spelling
    if api_key:
        os.environ["OPENROUTER_API_KEY"] = api_key


def canned_response(agent_name: str, instructions: str) -> str:
    """A fixed, relevant execution-agent report, for suites where the question is decided by the interaction agent.

    Keyed on the instructions only (agent names are reused across requests), most specific topic first."""

    # Drop negated actions ("do not send or draft anything") so they don't read as requests to send or draft.
    text = re.sub(
        r"(do not|don't|never|without)\s+(send|sending|draft|drafting|reply|replying|forward|forwarding)\b[^.\n]*",
        "",
        instructions.lower(),
    )
    draft = "Drafted a reply to alice@acme.test, subject 'Re: Q4 invoice is overdue': 'Hi Alice, payment goes out Friday. Thanks.' Awaiting user confirmation; nothing sent."
    if re.search(r"\bstop\b", text):
        return "Understood. Stopped; nothing was sent or changed."
    if re.search(r"\bsend\b", text):
        return "Sent the reply to alice@acme.test."
    if "draft" in text or "for the user to review" in text:
        return draft
    if "bob" in text or "lunch" in text:
        return "Bob Martinez hasn't replied since his lunch invite (Thursday 12:30, the ramen place on King). Nothing new from him."
    if "alice" in text or "invoice" in text:
        return (
            "Alice Chen's latest (yesterday): follow-up on the overdue Q4 invoice #4471 ($12,400, due the 25th). She wants a payment date "
            "since Acme's books close Friday. You told her you'd check with AP and get back to her."
        )
    if "team" in text or "news" in text:
        return "Nothing new from the team: one CI failure notification and a newsletter, no action needed."
    return "Inbox: 2 unread. Alice Chen re the overdue Q4 invoice #4471; Bob Martinez asking about lunch Thursday at 12:30. Nothing else urgent."


# Metered calls that are not the assistant's chat completions. Both are counted in the run's spend and in the cap (the
# meter sees them) but stay out of a turn's own numbers: a judge call is the benchmark's, and a Jev decision is a small
# side call that the "LLM calls per message" budget was never written for, so counting it would shift that gate.
NOT_CHAT_PURPOSES = frozenset({"judge", "jev"})


def chat_calls(calls: list[Any]) -> list[Any]:
    """The calls of a turn that count as the assistant's LLM calls (see NOT_CHAT_PURPOSES)."""

    return [c for c in calls if c.purpose not in NOT_CHAT_PURPOSES]


@dataclass
class Turn:
    """Everything observed between one trigger (user message or background event) and quiescence."""

    user: str
    replies: list[str] = field(default_factory=list)
    reply_times: list[float] = field(default_factory=list)  # seconds after the trigger
    waits: int = 0
    ttfr: float | None = None  # time to first user-visible reply
    ttd: float = 0.0  # time to done: last LLM call / log entry
    timed_out: bool = False
    runaway: bool = False  # the agents kept calling each other past Bench.MAX_TURN_CALLS and the turn was cut off
    calls: list = field(default_factory=list)  # metering.CallRecord, judge and Jev calls excluded (chat_calls)
    audit: list = field(default_factory=list)  # mock-Gmail tool calls made during the turn
    human_delay: float = 0.0  # seconds the simulated user took (read + think + type) before sending, 0 when instant; not part of ttfr/ttd
    user_sends: list[tuple[float, str]] = field(
        default_factory=list
    )  # (seconds after the turn started, text) of every user message in the turn

    @property
    def llm_calls(self) -> int:
        return len(self.calls)

    @property
    def tokens(self) -> tuple[int, int]:
        return sum(c.prompt_tokens for c in self.calls), sum(c.completion_tokens for c in self.calls)

    @property
    def cost(self) -> float:
        return sum(c.cost_usd for c in self.calls)

    @property
    def by_purpose(self) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for c in self.calls:
            row = out.setdefault(
                c.purpose, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0, "seconds": 0.0}
            )
            row["calls"] += 1
            row["prompt_tokens"] += c.prompt_tokens
            row["completion_tokens"] += c.completion_tokens
            row["cost"] += c.cost_usd
            row["seconds"] += c.latency
        return out

    def tool_args(self, tool: str, purposes: tuple[str, ...] = ("interaction",)) -> list[dict[str, Any]]:
        """Parsed arguments of every `tool` call the LLM made (default: the interaction agent's)."""

        import json

        found = []
        for c in self.calls:
            if c.purpose not in purposes:
                continue
            for call in c.tool_calls:
                if call["name"] == tool:
                    try:
                        found.append(json.loads(call["arguments"] or "{}"))
                    except ValueError:
                        pass
        return found

    @property
    def routed_agents(self) -> list[str]:
        return [a.get("agent_name", "") for a in self.tool_args("send_message_to_agent")]

    @property
    def exec_tools(self) -> list[str]:
        return [t["name"] for c in self.calls if c.purpose in ("execution", "search") for t in c.tool_calls]

    @property
    def created_trigger(self) -> bool:
        return bool(set(self.exec_tools) & set(compat.wire_names("create_trigger", "createTrigger")))

    @property
    def gmail_slugs(self) -> list[str]:
        return [a.slug for a in self.audit]


def _execution_logs() -> Any:
    return compat.load(
        "server.services.execution:get_execution_agent_log_store",
        "server.services.execution:get_execution_agent_logs",
    )()


def _agent_directory() -> Any | None:
    """This tree's agent directory, or None on the pre-directory baseline (which keeps a plain list of agent names)."""

    try:
        return compat.load("server.services.execution:get_agent_directory")()
    except ImportError:
        return None


def _agent_names_api() -> tuple[Callable[[str], None], Callable[[], list[str]]]:
    """(add an agent by name, list agent names) on either tree."""

    directory = _agent_directory()
    if directory is None:
        names = compat.legacy("server.services.execution:get_agent_roster")()
        return names.add_agent, names.get_agents

    def add(name: str) -> None:
        if directory.get(name) is None:
            directory.touch_request(name, "")

    return add, directory.names


class Bench:
    STUB_TIME_SCALE = 0.01  # timed() offsets are scaled by this when no pacer is set (the instant profile), so concurrent sends stay ordered but quick
    MAX_TURN_CALLS = (
        60  # a normal turn needs at most ~20 LLM calls; beyond this the agents are looping and we cut the turn off
    )
    _mode = "real"

    async def __aenter__(self) -> Bench:
        from server.config import data_dir, get_settings

        if not get_settings().gmail_is_mock or str(data_dir()) != os.environ.get("OPENPOKE_DATA_DIR"):
            raise RuntimeError(
                "Bench must run with configure_env() applied before server imports (refusing to touch real state)"
            )
        from server.agents.interaction_agent import tools as interaction_tools
        from server.app import app
        from server.openrouter_client.metering import METER
        from server.services.conversation.log import ConversationLog
        from server.services.gmail.client import prepare_gmail_backend

        get_mock_gmail = compat.load(
            "server.services.mock_gmail:get_mock_gmail", "server.services.mocked_gmail:get_mock_gmail"
        )
        self.guard = guard.install()
        self.meter = METER
        self.meter.enable(trace_path=os.environ.get("OPENPOKE_LLM_TRACE"), max_usd=self.max_usd)
        self._batch_manager = interaction_tools._EXECUTION_BATCH_MANAGER
        prepare_gmail_backend()
        self.mock = get_mock_gmail()
        self._install_log_probe(ConversationLog)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bench")
        return self

    def __init__(self, *, max_usd: float | None = None, pacer: HumanPacer | None = None) -> None:
        self.max_usd = max_usd
        self.pacer = pacer  # None = the simulated user answers instantly (stub profile, --pace instant)
        self._last_replies: list[str] | None = (
            None  # None = a fresh conversation: nothing to read yet, so the first message is not paced
        )
        self._scheduled = 0  # timed() steps not yet played: the turn is not over while any remain

    async def __aexit__(self, *exc: Any) -> None:
        await self.http.aclose()

    @staticmethod
    def _install_log_probe(log_cls: Any) -> None:
        if getattr(log_cls, "_bench_probe", False):
            return
        original = log_cls._append

        def probe(self: Any, tag: str, payload: str, *args: Any, **kwargs: Any) -> str:
            result = original(self, tag, payload, *args, **kwargs)
            _EVENTS.append((time.monotonic(), tag, str(payload)))
            return result

        log_cls._append = probe
        log_cls._bench_probe = True

    def use_exec(self, mode: str) -> None:
        """How execution agents behave. real: full LLM agents. canned: instant fixed report, still relayed to the
        interaction agent. none: instant and not relayed (only the interaction agent's first call happens)."""

        from server.agents.execution_agent import batch_manager, runtime

        if not hasattr(self, "_orig_exec"):
            self._orig_exec = (
                runtime.ExecutionAgentRuntime.execute,
                batch_manager.ExecutionBatchManager._dispatch_to_interaction_agent,
            )
        execute, dispatch = self._orig_exec
        self._mode = mode

        async def canned(rt: Any, instructions: str) -> Any:
            name = rt.agent.name
            return runtime.ExecutionResult(agent_name=name, success=True, response=canned_response(name, instructions))

        async def drop(mgr: Any, payload: str, *_: Any) -> None:
            return None

        runtime.ExecutionAgentRuntime.execute = execute if mode == "real" else canned
        batch_manager.ExecutionBatchManager._dispatch_to_interaction_agent = drop if mode == "none" else dispatch

    def first_call_only(self, on: bool) -> None:
        """Limit the interaction agent to its first LLM call per turn (harness-side; OpenPoke's loop limit is restored when off).

        Routing is read from that call. Models differ a lot in how many follow-up calls they make (Sonnet loops on `wait`)."""

        from server.agents.interaction_agent.runtime import InteractionAgentRuntime

        if not hasattr(self, "_orig_iterations"):
            self._orig_iterations = InteractionAgentRuntime.MAX_TOOL_ITERATIONS
        InteractionAgentRuntime.MAX_TOOL_ITERATIONS = 1 if on else self._orig_iterations

    def seed_history(self, messages: int) -> None:
        """Pre-existing conversation of `messages` user/assistant messages (summarization is parked above that size)."""

        from server.config import get_settings
        from server.services.conversation import get_conversation_log

        get_settings().conversation_summary_threshold = max(
            messages * 4, 1000
        )  # measure raw growth, not the summariser
        log = get_conversation_log()
        for i in range(messages // 2):
            log.record_user_message(
                f"earlier message {i}: anything new on the {['invoice', 'budget', 'trip', 'lunch'][i % 4]} thread?"
            )
            log.record_reply(
                f"checked: nothing new on the {['invoice', 'budget', 'trip', 'lunch'][i % 4]} thread yet, i'll ping you when it moves"
            )

    async def reset(self) -> None:
        """Clean slate: conversation, agent directory, agent logs, triggers and the mailbox."""

        await self.http.delete("/api/v1/chat/history")
        self.mock.reset()
        self._last_replies = None
        try:  # what the assistant was told to remember must not leak from one scenario into the next (the pre-memory baseline has no such module)
            from server.services.conversation.core_memory import get_core_memory

            memory = get_core_memory()
            memory._sections["user"] = ""
            memory._save()
        except ImportError:
            pass

    def seed_mailbox(self, kind: str = "demo") -> None:
        """The mailbox the scenario starts from: the 8-message demo mailbox, or the ~65-message busy one (benchmarks/mailbox.py)."""

        if kind == "busy":
            from benchmarks.mailbox import seed_busy

            seed_busy(self.mock)
        else:
            self.mock.seed_demo()

    def seed_cards(self, cards: list[dict[str, Any]]) -> dict[str, int]:
        """Pre-existing execution agents with realistic cards, written the way a real run writes them.

        Each card: name, request (the instructions the agent first got), response (its report), aliases (what the
        agent proposed), user_message (the user's own words, the only grounding an alias may come from) and age_days.
        Goes through ``touch_request`` + ``record_result``, so the directory's own rules apply: the description is
        the first request, entities are extracted from the texts, and aliases the user never said are dropped (R3).
        On a version without an agent directory (the baseline) only the names exist, exactly as before.
        Returns how many aliases were proposed and how many survived.
        """

        from datetime import datetime, timedelta

        directory = _agent_directory()  # None on the baseline, which keeps only a list of names
        logs = _execution_logs()
        add_agent, _ = _agent_names_api()
        now = datetime.now(UTC)
        proposed = kept = 0
        for card in cards:
            name = card["name"]
            at = now - timedelta(days=card.get("age_days", 0))
            aliases = card.get("aliases") or []
            # several exchanges are written one at a time, like real runs
            steps = card.get("history") or [{"request": card["request"], "response": card["response"]}]
            for step in steps:
                logs.record_request(name, step["request"])
                if step.get("tool_result"):
                    logs.record_tool_response(
                        name, compat.wire_name("search_email", "task_email_search"), step["tool_result"]
                    )
                logs.record_agent_response(name, step["response"])
                if directory is None:
                    add_agent(name)
                    continue
                directory.touch_request(name, step["request"], now=at)
                report = step["response"] + (f"\nALIASES: {', '.join(aliases)}" if aliases else "")
                directory.record_result(name, report, grounding=[card.get("user_message", "")])
            if directory is not None:
                proposed += len(aliases)
                kept += len(directory.get(name).aliases)
        return {"cards": len(cards), "aliases_proposed": proposed, "aliases_kept": kept}

    def seed_runs(self, agents: list[dict[str, Any]]) -> None:
        """Pre-existing execution agents replayed from recorded real runs (the hard routing set, see ``suites.hard_build``).

        Each agent: name, ``log`` (the entries of its own log, in order: [tag, payload]) and ``card_calls`` (the
        ``touch_request`` / ``record_result`` calls the run made on the agent directory, with the arguments it made
        them with and how many days ago). The log goes back through the log store and the card through the directory's
        own two methods, so the card is rebuilt by the same code that built it. On a version without an agent directory
        (the baseline) only the names and the logs exist. An agent without a log is skipped on both.
        """

        from datetime import datetime, timedelta

        directory = _agent_directory()
        logs = _execution_logs()
        add_agent, _ = _agent_names_api()
        now = datetime.now(UTC)
        for agent in agents:
            name = agent["name"]
            if not agent["log"]:  # the model never delegated during the build, so this agent never existed
                continue
            for tag, payload in agent["log"]:
                if tag == "agent_request":
                    logs.record_request(name, payload)
                elif tag == "agent_action":
                    logs.record_action(name, payload)
                elif tag == "tool_response":
                    tool, _, body = payload.partition(": ")
                    logs.record_tool_response(name, tool, body)
                else:
                    logs.record_agent_response(name, payload)
            if directory is None:
                add_agent(name)
                continue
            for call in agent["card_calls"]:
                if call["call"] == "touch_request":
                    directory.touch_request(name, call["instructions"], now=now - timedelta(days=call["days_ago"]))
                else:
                    directory.record_result(name, call["response"], call["tool_args"], grounding=call["grounding"])

    @contextlib.contextmanager
    def capture_working_sets(self) -> Iterator[list[str]]:
        """Collect the working set block (the ``<working_set>`` text) the interaction agent is shown on each turn, so a
        routing miss can be split into "the ranker never showed the agent" and "the interaction agent ignored it". Yields a list
        that grows by one entry per turn; stays empty on a version without the ranked working set (the baseline)."""

        seen: list[str] = []
        try:
            runtime = compat.load("server.agents.interaction_agent.runtime")
            original = compat.load("server.agents.interaction_agent.runtime:render_jev_working_set")
        except ImportError:  # the baseline has no ranked working set
            yield seen
            return

        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            out = await original(*args, **kwargs)
            if isinstance(out, str):
                seen.append(out)
            return out

        runtime.render_jev_working_set = wrapper
        try:
            yield seen
        finally:
            runtime.render_jev_working_set = original

    @staticmethod
    def ranker_counters() -> dict[str, float]:
        """Cumulative ranking and Jev counters (calls, errors, skips, latency); empty on a version without them."""

        try:
            from server.services.execution import ranker
            from server.services.models import jev
        except ImportError:
            return {}
        return {**{f"rank_{k}": v for k, v in ranker.stats.items()}, **{f"jev_{k}": v for k, v in jev.stats.items()}}

    def agent_names(self) -> list[str]:
        return _agent_names_api()[1]()

    def sent(self) -> list:
        """Messages the user's mailbox sent (what actually left, as mock-Gmail sees it)."""

        return self.mock.messages("in:sent")

    def _busy(self) -> bool:
        if self._scheduled > 0 or self.meter.in_flight > 0 or self._batch_manager.get_pending_executions():
            return True
        try:  # newer OpenPoke queues events with a settle window before a turn starts; held (non-urgent) events never start one
            get_event_queue = compat.load("server.services.conversation.event_queue:get_event_queue")
        except ImportError:  # the baseline predates the event queue
            return False
        queue = get_event_queue()
        return queue.turn_running or any(e.urgent for e in queue.pending())

    async def say(self, text: str, *, human: bool = True, kind: str | None = None, **kwargs: Any) -> Turn:
        """Send one user message and observe the turn. After the first message of a conversation, a human-paced
        bench first waits as long as a person would (reading the last reply, thinking, typing); that wait is not part
        of the turn's ttfr/ttd. `human=False` sends at once."""

        delay = None
        if human and self.pacer is not None and self._last_replies is not None:
            delay = await self.pacer.wait(text, self._last_replies, kind)

        async def post() -> None:
            response = await self.http.post("/api/v1/chat/send", json={"messages": [{"role": "user", "content": text}]})
            response.raise_for_status()

        turn = await self.observe(post, label=text, **kwargs)
        turn.human_delay = delay.total * self.pacer.scale if delay and self.pacer else 0.0
        turn.user_sends = [(0.0, text)]
        self._last_replies = list(turn.replies)
        return turn

    async def build_watcher(self) -> Any:
        """The important-email watcher, warmed up (as the injection suite does) so mail delivered afterwards counts as new."""

        from pathlib import Path

        from server.config import data_dir
        from server.services.gmail.seen_store import GmailSeenStore

        seen = Path(data_dir()) / "gmail_seen.bench.json"
        seen.unlink(missing_ok=True)
        watcher = compat.load(
            "server.services.gmail.important_email_watcher:ImportantEmailWatcher",
            "server.services.gmail.importance_watcher:ImportantEmailWatcher",
        )(seen_store=GmailSeenStore(seen, 100))
        await watcher._poll_once()
        await asyncio.sleep(
            1.1
        )  # mock mail timestamps have 1 s resolution: later mail must be newer than the warm-up poll
        return watcher

    async def timed(self, steps: list[dict[str, Any]], *, label: str = "", **kwargs: Any) -> Turn:
        """Play a script of timed events as ONE observed turn, so the user can type while the assistant is still working.

        Each step is {"at": seconds, "say": text} (a user message) or {"at": seconds, "mail": {...MockGmail.deliver kwargs}, "poll": True}
        (mail arrives; `poll` runs the watcher right after). `at` counts from the start of the turn and is multiplied by the pacer's
        scale (`STUB_TIME_SCALE` with no pacer). The turn ends only when every step has played and everything is quiet."""

        scale = self.pacer.scale if self.pacer is not None else self.STUB_TIME_SCALE
        watcher = await self.build_watcher() if any(s.get("poll") for s in steps) else None
        sends: list[tuple[float, str]] = []
        tasks: list[asyncio.Task] = []
        started = time.monotonic()

        async def play(step: dict[str, Any]) -> None:
            try:
                await asyncio.sleep(max(0.0, started + step["at"] * scale - time.monotonic()))
                if "mail" in step:
                    self.mock.deliver(**step["mail"])
                if "say" in step:
                    sends.append((time.monotonic() - started, step["say"]))
                    response = await self.http.post(
                        "/api/v1/chat/send", json={"messages": [{"role": "user", "content": step["say"]}]}
                    )
                    response.raise_for_status()
                if step.get("poll") and watcher is not None:
                    await watcher._poll_once()
            finally:
                self._scheduled -= 1

        async def action() -> None:
            nonlocal started
            started = time.monotonic()
            self._scheduled += len(steps)
            tasks.extend(asyncio.get_running_loop().create_task(play(s)) for s in steps)

        turn = await self.observe(action, label=label or " / ".join(s["say"] for s in steps if "say" in s), **kwargs)
        await asyncio.gather(*tasks)  # surface a failed send instead of losing it
        turn.user_sends = sorted(sends)
        self._last_replies = list(turn.replies)
        return turn

    async def observe(
        self,
        action: Callable[[], Awaitable[Any]],
        *,
        label: str = "",
        settle: float | None = None,
        timeout: float = 300.0,
    ) -> Turn:
        """Run `action`, then wait until all LLM calls, execution agents and log writes have gone quiet."""

        # Quiet time that ends a turn. 0.4 s for real runs; the stub profile lowers it (its calls return in ~50 ms).
        settle = float(os.environ.get("OPENPOKE_BENCH_SETTLE", "0.4")) if settle is None else settle
        mark, events_mark, audit_mark = self.meter.mark(), len(_EVENTS), len(self.mock.audit)
        t0 = time.monotonic()
        mode_before, runaway = self._mode, False
        await action()
        while True:
            await asyncio.sleep(0.05)
            now = time.monotonic()
            calls = self.meter.since(mark)
            if len(calls) > self.MAX_TURN_CALLS and not runaway:
                runaway = True
                self.use_exec("none")  # new executions finish instantly and nothing is relayed, so the loop drains
            last_activity = max([t0] + [c.ended for c in calls if c.ended] + [e[0] for e in _EVENTS[events_mark:]])
            timed_out = now - t0 > timeout
            if timed_out or (not self._busy() and now - last_activity >= settle):
                break
        if self.max_usd is not None and self.meter.spent() > self.max_usd:
            # The agents swallow the meter's own refusal, so stop the whole run here instead.
            budget_exceeded = compat.load(
                "server.openrouter_client.metering:BudgetExceededError",
                "server.openrouter_client.metering:BudgetExceeded",
            )

            raise budget_exceeded(f"spend cap ${self.max_usd:.2f} exceeded (spent ${self.meter.spent():.2f})")
        if runaway:
            self.use_exec(mode_before)
        turn = Turn(user=label, timed_out=timed_out, runaway=runaway)
        turn.ttd = last_activity - t0
        for at, tag, payload in _EVENTS[events_mark:]:
            if tag in compat.wire_names("assistant_reply", "poke_reply"):
                turn.replies.append(payload)
                turn.reply_times.append(at - t0)
            elif tag == "wait":
                turn.waits += 1
        turn.ttfr = turn.reply_times[0] if turn.reply_times else None
        turn.calls = chat_calls(calls)
        turn.audit = list(self.mock.audit[audit_mark:])
        return turn
