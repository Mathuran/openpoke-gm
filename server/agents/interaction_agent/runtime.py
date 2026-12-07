"""Interaction Agent Runtime - handles LLM calls for user and agent turns."""

import inspect
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape
from typing import TYPE_CHECKING, Any

from ... import wire
from ...config import get_settings
from ...logging_config import logger
from ...openrouter_client import request_chat_completion
from ...services.conversation import get_conversation_log, get_working_memory_log
from . import agent as _agent
from .agent import build_system_prompt, prepare_message_with_history
from .tools import ToolResult, build_tool_schemas, handle_tool_call

if TYPE_CHECKING:  # pragma: no cover
    from ...services.conversation.event_queue import InboundEvent

_SOURCE_LABELS = {
    wire.EXECUTION_KIND: wire.EXECUTION_KIND,
    "trigger": "trigger",
    "watcher": "watcher",
    "heartbeat": "heartbeat",
}
# Shown when part of a failed turn will not be retried.
FAILURE_NOTICE = "something went wrong on my end and i couldn't finish that. check what got done before you ask again."


async def render_jev_working_set(latest_text: str, use_jev: bool = True) -> str:
    """Rank the working set with BM25 + Jev before the turn; return the rendered block.

    Ranking is async (Jev is a network call) while agent.py's render is sync, so
    the runtime ranks here and passes the order in. Jev returning None (error,
    timeout, ``OPENPOKE_JEV=off``) falls back to stage 1's order inside
    ``rank_agents``.
    """

    from ...services.execution.ranker import rank_agents

    active, query, now, pinned = _agent.working_set_inputs(latest_text)
    if not active:
        return "None"
    if not query.strip():
        return _agent.render_working_set(active, query, now, pinned)
    ranking = await rank_agents(active, query, now, k=len(active), use_jev=use_jev)
    # ranking.likely is the gap-based set when Jev ran (R6), or the BM25 leader
    # when BM25 was decisive and Jev was skipped (R8). p_new only accompanies
    # Jev probabilities; with BM25 scores there is nothing to re-derive.
    return _agent.render_working_set(
        active,
        query,
        now,
        pinned,
        likely=list(ranking.likely) or None,
        p_new=ranking.p_new if ranking.used_jev else None,
        ranked=list(ranking),
    )


def render_event_blocks(events: list["InboundEvent"]) -> str:
    """Render one grouped turn: user messages and agent-side events as tagged blocks."""

    blocks: list[str] = []
    for event in events:
        # Escaped like the history is: an execution result or a mail summary is text an LLM wrote after reading mail,
        # and must not be able to close its block and open a forged <new_user_message>.
        body = escape(event.text.strip(), quote=False)
        if event.kind == "user":
            blocks.append(f"<new_user_message>\n{body}\n</new_user_message>")
        else:
            label = _SOURCE_LABELS.get(event.kind, wire.EXECUTION_KIND)
            blocks.append(
                f'<{wire.NEW_EXECUTION_MESSAGE} source="{escape(label, quote=True)}">\n{body}\n</{wire.NEW_EXECUTION_MESSAGE}>'
            )
    return "\n\n".join(blocks)


@dataclass
class InteractionResult:
    """Result from the interaction agent."""

    success: bool
    response: str
    error: str | None = None
    execution_agents_used: int = 0


@dataclass
class _ToolCall:
    """Parsed tool invocation from an LLM response."""

    identifier: str | None
    name: str
    arguments: dict[str, Any]


@dataclass
class _LoopSummary:
    """Aggregate information produced by the interaction loop."""

    last_assistant_text: str = ""
    user_messages: list[str] = field(default_factory=list)
    tool_names: list[str] = field(default_factory=list)
    execution_agents: set[str] = field(default_factory=set)
    shown: set[str] = field(default_factory=set)  # normalized texts already shown to the user this turn
    chose_silence: bool = False  # the last tool was ``wait``, with nothing new since


# Tools after which the model has nothing left to say: it replied, handed the work to an agent, or chose silence.
_QUIET_TOOLS = frozenset({"wait", "send_message_to_user", "send_message_to_agent"})


def _turn_is_over(tool_calls: list[_ToolCall], succeeded: list[bool], summary: _LoopSummary) -> bool:
    """Whether this round of tool calls finished the turn, so the loop need not ask the model again.

    Only a reply with no tool call used to end a turn, and Sonnet answered, then called ``wait`` seven times in a row
    until the iteration limit (78% of its interaction calls in the 7 Dec workload run were ``wait`` alone). Two rounds
    are final by design: nothing but ``wait`` ("say nothing"), and a hand-off to an agent once the user has been told
    (an agent's result starts the next turn). A hand-off that was refused ("similar agent exists") is not final.
    """

    names = [call.name for call in tool_calls]
    if all(name == "wait" for name in names):
        return True
    return (
        all(name in _QUIET_TOOLS for name in names)
        and all(succeeded)
        and "send_message_to_agent" in names
        and bool(summary.user_messages)
    )


class InteractionAgentRuntime:
    """Manages the interaction agent's request processing."""

    MAX_TOOL_ITERATIONS = 8

    # Initialize interaction agent runtime with settings and service dependencies
    def __init__(self) -> None:
        settings = get_settings()
        self.api_key = settings.openrouter_api_key
        self.model = settings.interaction_agent_model
        self.settings = settings
        self.conversation_log = get_conversation_log()
        self.working_memory_log = get_working_memory_log()
        self.tool_schemas = build_tool_schemas()

        if not self.api_key:
            raise ValueError("OpenRouter API key not configured. Set OPENROUTER_API_KEY environment variable.")

    # Event queue entry point: one turn for a grouped batch of inbound events
    async def handle_events(self, events: list["InboundEvent"]) -> InteractionResult:
        """Handle every event the event queue grouped into this turn, with mid-turn steering."""

        # Each steered message, with how many tools had run when it arrived.
        steered: list[tuple[InboundEvent, int]] = []
        summary = _LoopSummary()
        try:
            transcript_before = self._load_conversation_transcript()
            for event in events:
                self._record_inbound(event)

            system_prompt = build_system_prompt()
            grouped = render_event_blocks(events)
            try:
                working_set = await render_jev_working_set("\n".join(e.text for e in events))
            except Exception as exc:  # never block a turn on ranking
                logger.warning("jev working set failed", extra={"error": str(exc)})
                working_set = None
            # working_set None: agent.py ranks without Jev.
            messages = prepare_message_with_history(
                "", transcript_before, working_set=working_set, current_turn=grouped
            )

            from ...services.conversation.event_queue import drain_user_events

            def steer() -> list["InboundEvent"]:
                taken = drain_user_events()
                steered.extend((event, len(summary.tool_names)) for event in taken)
                return taken

            logger.info("Processing event queue turn", extra={"events": len(events)})
            await self._run_interaction_loop(system_prompt, messages, steer=steer, summary=summary)

            final_response = self._finalize_response(summary)
            if final_response and not summary.user_messages:
                self.conversation_log.record_reply(final_response)

            return InteractionResult(
                success=True,
                response=final_response,
                execution_agents_used=len(summary.execution_agents),
            )
        except Exception as exc:
            logger.error("Interaction agent (event queue turn) failed", extra={"error": str(exc)})
            await self._recover_failed_turn(events, steered, summary)
            return InteractionResult(success=False, response="", error=str(exc))

    async def _recover_failed_turn(
        self,
        events: list["InboundEvent"],
        steered: list[tuple["InboundEvent", int]],
        summary: _LoopSummary,
    ) -> None:
        """Retry what no tool has acted on; tell the user if anything is given up.

        Replaying something a tool acted on could repeat a draft, a send or a
        reply. So the starting events are retried only if no tool ran, and a
        steered message only if no tool ran after it arrived.
        """

        ran = len(summary.tool_names)
        retry = [] if ran else list(events)
        retry += [event for event, ran_before in steered if ran_before == ran]
        # Only a tool that changed something is given up on: a reply, a hand-off or silence leaves nothing undone,
        # and the notice after a good reply read as an error in the user's own conversation.
        gave_up = any(name not in _QUIET_TOOLS for name in summary.tool_names)
        if retry:
            from ...services.conversation.event_queue import requeue

            try:
                dropped = await requeue(retry)  # those already retried once
                gave_up = gave_up or bool(dropped)
            except Exception:  # pragma: no cover - defensive
                logger.error("requeue after a failed turn failed")
                gave_up = True
        # A heartbeat is our own idle check: the user is not waiting on it.
        if not gave_up or (not steered and all(e.kind == "heartbeat" for e in events)):
            return
        try:
            self.conversation_log.record_reply(FAILURE_NOTICE)
        except Exception:  # pragma: no cover - the log itself may be what failed
            logger.error("could not tell the user about a failed turn")

    def _record_inbound(self, event: "InboundEvent") -> None:
        if getattr(event, "recorded", False):
            return  # a requeued event is already in the log
        if event.kind == "user":
            self.conversation_log.record_user_message(event.text)
        else:
            self.conversation_log.record_execution_message(event.text, kind=event.kind)
        try:
            event.recorded = True
        except AttributeError:  # pragma: no cover - non-dataclass test doubles
            pass

    # Main entry point for processing user messages through the LLM interaction loop
    async def execute(self, user_message: str) -> InteractionResult:
        """Handle a user-authored message."""

        try:
            transcript_before = self._load_conversation_transcript()
            self.conversation_log.record_user_message(user_message)

            system_prompt = build_system_prompt()
            messages = prepare_message_with_history(user_message, transcript_before, message_type="user")

            logger.info("Processing user message through interaction agent")
            summary = await self._run_interaction_loop(system_prompt, messages)

            final_response = self._finalize_response(summary)

            if final_response and not summary.user_messages:
                self.conversation_log.record_reply(final_response)

            return InteractionResult(
                success=True,
                response=final_response,
                execution_agents_used=len(summary.execution_agents),
            )

        except Exception as exc:
            logger.error("Interaction agent failed: %s", exc, exc_info=True)
            return InteractionResult(
                success=False,
                response="",
                error=str(exc),
            )

    # Handle incoming messages from execution agents and generate appropriate responses
    async def handle_execution_message(self, execution_message: str) -> InteractionResult:
        """Process a status update emitted by an execution agent."""

        try:
            transcript_before = self._load_conversation_transcript()
            self.conversation_log.record_execution_message(execution_message)

            system_prompt = build_system_prompt()
            messages = prepare_message_with_history(
                execution_message, transcript_before, message_type=wire.EXECUTION_KIND
            )

            logger.info("Processing execution agent results")
            summary = await self._run_interaction_loop(system_prompt, messages)

            final_response = self._finalize_response(summary)

            if final_response and not summary.user_messages:
                self.conversation_log.record_reply(final_response)

            return InteractionResult(
                success=True,
                response=final_response,
                execution_agents_used=len(summary.execution_agents),
            )

        except Exception as exc:
            logger.error("Interaction agent (agent message) failed", extra={"error": str(exc)})
            return InteractionResult(
                success=False,
                response="",
                error=str(exc),
            )

    # Core interaction loop that handles LLM calls and tool executions until completion
    async def _run_interaction_loop(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        steer: Callable[[], list["InboundEvent"]] | None = None,
        summary: _LoopSummary | None = None,
    ) -> _LoopSummary:
        """Iteratively query the LLM until it issues a final response.

        ``steer`` is called between iterations; any user messages it returns are
        appended before the next LLM call so the user can redirect a running turn.
        Pass ``summary`` to still see what ran if the loop raises.
        """

        summary = summary or _LoopSummary()

        for iteration in range(self.MAX_TOOL_ITERATIONS):
            # Never steer into the last iteration: if the model still wants a
            # tool there, the turn fails and the message would be stranded.
            # Left queued, it starts the next turn instead.
            last = iteration == self.MAX_TOOL_ITERATIONS - 1
            if steer is not None and iteration > 0 and not last:
                steering = steer()
                if steering:
                    for event in steering:
                        self._record_inbound(event)
                    messages.append({"role": "user", "content": render_event_blocks(steering)})
                    summary.chose_silence = False  # a new message may deserve a reply
                    logger.info("Steering running turn", extra={"messages": len(steering)})
            response = await self._make_llm_call(system_prompt, messages)
            assistant_message = self._extract_assistant_message(response)

            assistant_content = (assistant_message.get("content") or "").strip()
            if assistant_content:
                summary.last_assistant_text = assistant_content

            raw_tool_calls = assistant_message.get("tool_calls") or []
            parsed_tool_calls = self._parse_tool_calls(raw_tool_calls)

            assistant_entry: dict[str, Any] = {
                "role": "assistant",
                "content": assistant_message.get("content", "") or "",
            }
            if raw_tool_calls:
                assistant_entry["tool_calls"] = raw_tool_calls
            messages.append(assistant_entry)

            if not parsed_tool_calls:
                break

            ran = [await self._run_tool_call(tool_call, summary) for tool_call in parsed_tool_calls]
            messages.extend(message for message, _ in ran)

            if _turn_is_over(parsed_tool_calls, [ok for _, ok in ran], summary):
                break
        else:
            raise RuntimeError("Reached tool iteration limit without final response")

        if not summary.user_messages and not summary.last_assistant_text:
            logger.warning("Interaction loop exited without assistant content")

        return summary

    @staticmethod
    def _user_visible_text(tool_call: _ToolCall) -> str:
        """Normalized text a user-facing tool would show, or "" for other tools."""

        args = tool_call.arguments
        if tool_call.name == "send_message_to_user":
            text = args.get("message")
        elif tool_call.name == wire.SHOW_DRAFT:
            text = "\n".join(str(args.get(k, "")) for k in ("to", "subject", "body"))
        else:
            return ""
        return " ".join(str(text or "").split()).lower()

    def _repeated_user_text(self, tool_call: _ToolCall, summary: _LoopSummary) -> bool:
        text = self._user_visible_text(tool_call)
        return bool(text) and text in summary.shown

    # Load conversation history, preferring summarized version if available
    def _load_conversation_transcript(self) -> str:
        if self.settings.summarization_enabled:
            rendered = self.working_memory_log.render_transcript()
            if rendered.strip():
                return rendered
        return self.conversation_log.load_transcript()

    # Execute API call to OpenRouter with system prompt, messages, and tool schemas
    async def _make_llm_call(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Make an LLM call via OpenRouter."""

        logger.debug(
            "Interaction agent calling LLM",
            extra={"model": self.model, "tools": len(self.tool_schemas)},
        )
        return await request_chat_completion(
            model=self.model,
            messages=messages,
            system=system_prompt,
            api_key=self.api_key,
            tools=self.tool_schemas,
        )

    # Extract the assistant's message from the OpenRouter API response structure
    def _extract_assistant_message(self, response: dict[str, Any]) -> dict[str, Any]:
        """Return the assistant message from the raw response payload."""

        choice = (response.get("choices") or [{}])[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise RuntimeError("LLM response did not include an assistant message")
        return message

    # Convert raw LLM tool calls into structured _ToolCall objects with validation
    def _parse_tool_calls(self, raw_tool_calls: list[dict[str, Any]]) -> list[_ToolCall]:
        """Normalize tool call payloads from the LLM."""

        parsed: list[_ToolCall] = []
        for raw in raw_tool_calls:
            function_block = raw.get("function") or {}
            name = function_block.get("name")
            if not isinstance(name, str) or not name:
                logger.warning("Skipping tool call without name", extra={"tool": raw})
                continue

            arguments, error = self._parse_tool_arguments(function_block.get("arguments"))
            if error:
                logger.warning("Tool call arguments invalid", extra={"tool": name, "error": error})
                parsed.append(
                    _ToolCall(
                        identifier=raw.get("id"),
                        name=name,
                        arguments={"__invalid_arguments__": error},
                    )
                )
                continue

            parsed.append(_ToolCall(identifier=raw.get("id"), name=name, arguments=arguments))

        return parsed

    # Parse and validate tool arguments from various formats (dict, JSON string, etc.)
    def _parse_tool_arguments(self, raw_arguments: Any) -> tuple[dict[str, Any], str | None]:
        """Convert tool arguments into a dictionary, reporting errors."""

        if raw_arguments is None:
            return {}, None

        if isinstance(raw_arguments, dict):
            return raw_arguments, None

        if isinstance(raw_arguments, str):
            if not raw_arguments.strip():
                return {}, None
            try:
                parsed = json.loads(raw_arguments)
            except json.JSONDecodeError as exc:
                return {}, f"invalid json: {exc}"
            if isinstance(parsed, dict):
                return parsed, None
            return {}, "decoded arguments were not an object"

        return {}, f"unsupported argument type: {type(raw_arguments).__name__}"

    # Execute tool calls with error handling and logging, returning standardized results
    async def _execute_tool(self, tool_call: _ToolCall) -> ToolResult:
        """Execute a tool call and convert low-level errors into structured results."""

        if "__invalid_arguments__" in tool_call.arguments:
            error = tool_call.arguments["__invalid_arguments__"]
            self._log_tool_invocation(tool_call, stage="rejected", error=str(error))
            return ToolResult(success=False, payload={"error": error})

        try:
            self._log_tool_invocation(tool_call, stage="start")
            result = handle_tool_call(tool_call.name, tool_call.arguments)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:  # pragma: no cover - defensive
            logger.error(
                "Tool execution crashed",
                extra={"tool": tool_call.name, "error": str(exc)},
            )
            self._log_tool_invocation(tool_call, stage="error", error=str(exc))
            return ToolResult(success=False, payload={"error": str(exc)})

        if not isinstance(result, ToolResult):
            logger.warning(
                "Tool did not return ToolResult; coercing",
                extra={"tool": tool_call.name},
            )
            wrapped = ToolResult(success=True, payload=result)
            self._log_tool_invocation(tool_call, stage="done")
            return wrapped

        status = "success" if result.success else "error"
        logger.debug(
            "Tool executed",
            extra={
                "tool": tool_call.name,
                "status": status,
            },
        )
        self._log_tool_invocation(tool_call, stage="done")
        return result

    # Format tool execution results into JSON for LLM consumption

    async def _run_tool_call(self, tool_call: _ToolCall, summary: _LoopSummary) -> tuple[dict[str, Any], bool]:
        """Run one tool call of the loop, note it in ``summary``; returns the tool message for the model and success."""

        summary.tool_names.append(tool_call.name)
        summary.chose_silence = tool_call.name == "wait"

        if tool_call.name == "send_message_to_agent":
            agent_name = tool_call.arguments.get("agent_name")
            if isinstance(agent_name, str) and agent_name:
                summary.execution_agents.add(agent_name)

        repeat = self._repeated_user_text(tool_call, summary)
        if repeat:
            # The model re-sent text it already sent this turn (seen live after
            # update_memory): don't show the user the same message twice.
            result = ToolResult(
                success=True,
                payload={"status": "not sent", "reason": "this exact message was already sent this turn"},
            )
        else:
            result = await self._execute_tool(tool_call)
            shown = self._user_visible_text(tool_call)
            if shown and result.success:
                summary.shown.add(shown)

        if result.user_message:
            summary.user_messages.append(result.user_message)

        message = {
            "role": "tool",
            "tool_call_id": tool_call.identifier or tool_call.name,
            "content": self._format_tool_result(tool_call, result),
        }
        return message, result.success

    def _format_tool_result(self, tool_call: _ToolCall, result: ToolResult) -> str:
        """Render a tool execution result back to the LLM."""

        payload: dict[str, Any] = {
            "tool": tool_call.name,
            "status": "success" if result.success else "error",
            "arguments": {key: value for key, value in tool_call.arguments.items() if key != "__invalid_arguments__"},
        }

        if result.payload is not None:
            key = "result" if result.success else "error"
            payload[key] = result.payload

        return self._safe_json_dump(payload)

    # Safely serialize objects to JSON with fallback to string representation
    def _safe_json_dump(self, payload: Any) -> str:
        """Serialize payload to JSON, falling back to repr on failure."""

        try:
            return json.dumps(payload, default=str)
        except TypeError:
            return repr(payload)

    # Log tool execution stages (start, done, error); a rejected or crashed call also logs its cause
    def _log_tool_invocation(self, tool_call: _ToolCall, *, stage: str, error: str | None = None) -> None:
        """Emit structured logs for tool lifecycle events (never the arguments or results, which hold user text)."""

        extra = {"tool": tool_call.name, "stage": stage}
        if error is not None:
            extra["error"] = error

        if stage == "done":
            logger.info(f"Tool '{tool_call.name}' completed", extra=extra)
        elif stage in {"error", "rejected"}:
            logger.warning(f"Tool '{tool_call.name}' {stage}", extra=extra)
        else:
            logger.debug(f"Tool '{tool_call.name}' {stage}", extra=extra)

    # Determine final user-facing response from interaction loop summary
    def _finalize_response(self, summary: _LoopSummary) -> str:
        """Decide what text should be exposed to the user as the final reply."""

        if summary.user_messages:
            return summary.user_messages[-1]
        if summary.chose_silence:
            return ""  # text after ``wait`` is the model narrating why it is quiet

        return unwrap_leaked_tool_call(summary.last_assistant_text)


_LEAKED_CALL = re.compile(r"^\s*send_message_to_user\s*[:(]\s*(.*?)\s*\)?\s*$", re.DOTALL)


def unwrap_leaked_tool_call(text: str) -> str:
    """If the model wrote `send_message_to_user: "hi"` or `send_message_to_user({"message": "hi"})` as plain text,
    return just the message so tool names never reach the user."""

    match = _LEAKED_CALL.match(text or "")
    if not match:
        return text
    body = match.group(1)
    try:
        value = json.loads(body)
        if isinstance(value, dict):
            value = value.get("message", "")
        if isinstance(value, str):
            return value
    except ValueError:
        pass
    return body.strip().strip('"')
