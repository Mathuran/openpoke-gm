"""The hard routing set: build it from real runs (``hard_build``) and ask its questions end to end (``hard``).

``hard_build`` (current tree only) plays every agent of ``hard_world`` through the real interaction and execution
agents against the busy mock mailbox, one fresh conversation per agent, and records what the run wrote: the agent's
log and the calls that built its card. The only thing the harness decides is the agent's name (vague on purpose);
instructions, tool calls, reports and aliases are the model's.

``hard`` replays those agents into a clean tree (``Bench.seed_runs``; the baseline gets the names and the logs) and
asks each question once per directory size with the full turn running: every interaction agent call, ``find_agents``,
the similar-agent guard and the background history search. Only the execution agents are switched off. The answer is
the agent whose log the request landed in.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from benchmarks import compat
from benchmarks import hard_world as W
from benchmarks import scenarios as S
from benchmarks.harness import Bench, _agent_directory, _execution_logs
from benchmarks.suites import Cfg, _requests_per_helper, classify_routing, mine, read_working_set, turn_row


def _all_calls(bench: Bench, mark: int) -> dict[str, Any]:
    """Every metered call since ``mark``, Jev included (a turn's own numbers leave Jev out)."""

    calls = bench.meter.since(mark)
    by_purpose: dict[str, dict[str, float]] = {}
    for call in calls:
        row = by_purpose.setdefault(call.purpose, {"calls": 0, "cost": 0.0})
        row["calls"] += 1
        row["cost"] += call.cost_usd
    return {"cost_all": sum(c.cost_usd for c in calls), "calls_all": len(calls), "by_purpose_all": by_purpose}


def _directory() -> Any:
    directory = _agent_directory()
    if directory is None:
        raise RuntimeError("the hard routing set is built on a tree that has the agent directory, not on the baseline")
    return directory


# --- build -----------------------------------------------------------------------------------------------


@contextlib.contextmanager
def _pinned_name(name: str, own_names: list[str]) -> Iterator[None]:
    """Every agent the interaction agent starts in this block is ``name`` (the scripted, vague one); the name the
    model chose itself is appended to ``own_names``."""

    tools: Any = compat.load("server.agents.interaction_agent.tools")
    original = tools.send_message_to_agent

    async def pinned(agent_name: str, instructions: str, **options: Any) -> Any:
        own_names.append(agent_name)
        options.pop("force_new", None)
        return await original(name, instructions, force_new=True, **options)

    tools.send_message_to_agent = pinned
    try:
        yield
    finally:
        tools.send_message_to_agent = original


@contextlib.contextmanager
def _recorded_card_calls(calls: list[dict[str, Any]], days_ago: list[int]) -> Iterator[None]:
    """Append every ``touch_request`` / ``record_result`` the run makes on the agent directory to ``calls``.

    ``days_ago[0]`` is when the step being played happened in the scripted world."""

    directory = _directory()
    touch, result = directory.touch_request, directory.record_result

    def touch_request(name: str, instructions: str, now: datetime | None = None) -> Any:
        calls.append({"call": "touch_request", "name": name, "instructions": instructions, "days_ago": days_ago[0]})
        return touch(name, instructions, now=now)

    def record_result(name: str, response: str, tool_args: list[str] | None = None, grounding: Any = ()) -> None:
        grounding = [g for g in grounding if g]
        calls.append(
            {
                "call": "record_result",
                "name": name,
                "response": response,
                "tool_args": list(tool_args or []),
                "grounding": grounding,
            }
        )
        result(name, response, tool_args, grounding=grounding)

    directory.touch_request = touch_request
    directory.record_result = record_result
    try:
        yield
    finally:
        directory.touch_request = touch
        directory.record_result = result


def mail_before(spec: W.Spec, day: int, world: list[W.Spec]) -> list[tuple[int, W.Mail]]:
    """(days ago, mail) for everything this person had sent by ``day`` days ago, oldest first: the mailbox holds the
    mail of the person's other errands too, as a real one does."""

    found = [
        (step.day, mail)
        for other in world
        if other.person == spec.person
        for step in other.steps
        if step.day >= day
        for mail in step.mail
    ]
    return sorted(found, key=lambda item: -item[0])


async def build_agent(bench: Bench, spec: W.Spec, world: list[W.Spec]) -> dict[str, Any]:
    await bench.reset()
    bench.seed_mailbox("busy")
    now = datetime.now(UTC)
    delivered: set[tuple[int, str]] = set()
    card_calls: list[dict[str, Any]] = []
    days_ago = [spec.steps[0].day]
    turns = []
    own_names: list[str] = []
    with _pinned_name(spec.name, own_names), _recorded_card_calls(card_calls, days_ago):
        for step in spec.steps:
            days_ago[0] = step.day
            for day, mail in mail_before(spec, step.day, world):
                if (day, mail.subject) not in delivered:
                    delivered.add((day, mail.subject))
                    bench.mock.deliver(
                        frm=spec.person.sender, subject=mail.subject, text=mail.text, at=now - timedelta(days=day)
                    )
            mark = bench.meter.mark()
            turn = await bench.say(step.say, human=False)
            turns.append(
                {
                    **turn_row(turn),
                    **_all_calls(bench, mark),
                    "delegated": bool(turn.routed_agents),
                    "exec_tools": turn.exec_tools,
                }
            )
    directory = _directory()
    record = directory.get(spec.name)
    card = None
    if record is not None:
        card = {k: v for k, v in asdict(record).items() if k in ("description", "summary", "entities", "aliases")}
    return {
        "name": spec.name,
        "group": spec.group,
        "person": spec.person.first,
        "stale": spec.stale,
        "log": [[tag, payload] for tag, _, payload in _execution_logs().iter_entries(spec.name)],
        "card_calls": [c for c in card_calls if c.pop("name") == spec.name],
        "card": card,
        "own_names": own_names,
        "other_agents": sorted(set(bench.agent_names()) - {spec.name}),
        "turns": turns,
    }


async def hard_build(bench: Bench, cfg: Cfg) -> dict[str, Any]:
    bench.use_exec("real")
    world = W.specs()
    todo = [s for s in world if not cfg.tasks or s.name in cfg.tasks]
    return {"rows": [await build_agent(bench, spec, world) for spec in mine(todo, cfg)]}


# --- run -------------------------------------------------------------------------------------------------


def fixture_digest(data: dict[str, Any]) -> str:
    """Identifies the agents and questions a run used, so two runs can be checked to be on the same set."""

    body = json.dumps([data["agents"], data["questions"]], sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


@contextlib.contextmanager
def observed_routing() -> Iterator[dict[str, list]]:
    """What the routing machinery did during a turn, beyond the interaction agent's own tool calls.

    ``found``: agent names each ``find_agents`` call returned. ``resolved``: [proposed, kept] for every request the
    history search looked at. Both stay empty on a version without them (the baseline)."""

    seen: dict[str, list] = {"found": [], "resolved": []}
    try:
        tools = compat.load("server.agents.interaction_agent.tools")
        history_search = compat.load("server.services.execution.history_search")
        find_agents, resolve_helper = tools.find_agents, history_search.resolve_helper
    except (ImportError, AttributeError):
        yield seen
        return

    async def find(query: str) -> Any:
        result = await find_agents(query)
        payload = result.payload if isinstance(result.payload, dict) else {}
        seen["found"].append([a["agent_name"] for a in payload.get("agents", [])])
        return result

    async def resolve(proposed: str, request: str) -> str:
        kept = await resolve_helper(proposed, request)
        seen["resolved"].append([proposed, kept])
        return kept

    tools.find_agents = find
    history_search.resolve_helper = resolve
    try:
        yield seen
    finally:
        tools.find_agents = find_agents
        history_search.resolve_helper = resolve_helper


def replayed_card_mismatches(agents: list[dict[str, Any]]) -> list[str]:
    """Agents whose replayed card differs from the card the real run left ([] on the baseline, which has no cards)."""

    directory = _agent_directory()
    if directory is None:
        return []
    wrong = []
    for agent in agents:
        if not agent["log"]:
            continue
        record = directory.get(agent["name"])
        card = agent.get("card") or {}
        if record is None or any(getattr(record, key) != value for key, value in card.items()):
            wrong.append(agent["name"])
    return wrong


async def hard(bench: Bench, cfg: Cfg) -> dict[str, Any]:
    from server.config import get_settings

    bench.use_exec("none")
    data = S.hard_set(cfg.routing_file)
    if data["meta"].get("build_profile") == "stub" and get_settings().openrouter_api_key != "stub-key":
        raise ValueError("this hard routing fixture was built with the stub model: build the real one first")
    agents = data["agents"]
    items = [(n, q) for n in cfg.hard_sizes for q in data["questions"] for _ in range(cfg.repeat)]
    rows = []
    card_mismatches: dict[int, list[str]] = {}
    for n, q in mine(items, cfg):
        await bench.reset()
        bench.seed_mailbox("demo")
        bench.seed_runs(agents[:n])
        if n not in card_mismatches:  # once per size: the replay must rebuild the cards the real runs built
            card_mismatches[n] = replayed_card_mismatches(agents[:n])
        before = set(bench.agent_names())
        counts = _requests_per_helper(sorted(before))
        counters = bench.ranker_counters()
        mark = bench.meter.mark()
        with bench.capture_working_sets() as shown, observed_routing() as seen:
            turn = await bench.say(q["text"])
        after_counters = bench.ranker_counters()
        after = _requests_per_helper(sorted(set(bench.agent_names()) | set(turn.routed_agents)))
        ran = [name for name, count in after.items() if count > counts.get(name, 0)]
        working_set = read_working_set(shown[0]) if shown else None
        expected = q["expected"]
        rows.append(
            {
                **turn_row(turn),
                **_all_calls(bench, mark),
                "kind": "hard",
                "n": n,
                "qid": q["id"],
                "text": q["text"],
                "expected": expected,
                "routed": turn.routed_agents,
                "ran": ran,
                "created": sorted(set(turn.routed_agents) - before),
                "found": seen["found"],
                "resolved": seen["resolved"],
                "working_set": working_set,
                "in_working_set": (expected in working_set["shown"]) if working_set and expected else None,
                "outcome": classify_routing(expected, ran, before),
                "outcome_proposed": classify_routing(expected, turn.routed_agents, before),
                "ranker": {k: after_counters[k] - counters.get(k, 0) for k in after_counters},
            }
        )
    mismatched = sorted({name for names in card_mismatches.values() for name in names})
    return {
        "rows": rows,
        "fixture": {"digest": fixture_digest(data), "agents": len(agents), "card_mismatches": mismatched},
    }
