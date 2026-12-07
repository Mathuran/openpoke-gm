"""Tool definitions for interaction agent."""

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from ... import wire
from ...logging_config import logger
from ...services.conversation import get_conversation_log
from ...services.execution import get_agent_directory, get_execution_agent_log_store, history_search
from ...services.execution.ranker import find_similar, rank_agents
from ...services.execution.results import record_execution_result
from ...utils.background import spawn_background
from ..execution_agent.batch_manager import ExecutionBatchManager


@dataclass
class ToolResult:
    """Standardized payload returned by interaction-agent tools."""

    success: bool
    payload: Any = None
    user_message: str | None = None
    recorded_reply: bool = False


# Tool schemas for OpenRouter
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "send_message_to_agent",
            "description": "Deliver instructions to a specific execution agent. Creates a new agent if the name doesn't exist in the agent directory, or reuses an existing one.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent_name": {
                        "type": "string",
                        "description": "Human-readable agent name describing its purpose (e.g., 'Vercel Job Offer', 'Email to Sharanjeet'). This name will be used to identify and potentially reuse the agent.",
                    },
                    "instructions": {"type": "string", "description": "Instructions for the agent to execute."},
                    "force_new": {
                        "type": "boolean",
                        "description": "Create a new agent even if a similar one exists. Only after a 'similar agent exists' reply when the task really is different.",
                    },
                    "replaces_running": {
                        "type": "boolean",
                        "description": "Stop this agent's running work and do this instead. Only when the user corrected or narrowed a request that is still running.",
                    },
                    "separate": {
                        "type": "boolean",
                        "description": "Report this result on its own, as soon as it is ready. Use when it is unrelated to the other work you are starting.",
                    },
                },
                "required": ["agent_name", "instructions"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_message_to_user",
            "description": "Deliver a natural-language response directly to the user. Use this for updates, confirmations, or any assistant response the user should see immediately.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "Plain-text message that will be shown to the user and recorded in the conversation log.",
                    },
                },
                "required": ["message"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": wire.SHOW_DRAFT,
            "description": "Record an email draft so the user can review the exact text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {
                        "type": "string",
                        "description": "Recipient email for the draft.",
                    },
                    "subject": {
                        "type": "string",
                        "description": "Email subject for the draft.",
                    },
                    "body": {
                        "type": "string",
                        "description": "Email body content (plain text).",
                    },
                },
                "required": ["to", "subject", "body"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wait",
            "description": "Wait silently when a message is already in conversation history to avoid duplicating responses. Adds a <wait> log entry that is not visible to the user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Brief explanation of why waiting (e.g., 'Message already sent', 'Draft already created').",
                    },
                },
                "required": ["reason"],
                "additionalProperties": False,
            },
        },
    },
]

TOOL_SCHEMAS += [
    {
        "type": "function",
        "function": {
            "name": "stop_agent_work",
            "description": "Stop an agent's running work, when the user says to drop a request ('never mind', 'stop'). To change a request instead, use send_message_to_agent with replaces_running.",
            "parameters": {
                "type": "object",
                "properties": {"agent_name": {"type": "string", "description": "The agent whose work to stop."}},
                "required": ["agent_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_agents",
            "description": "Search every execution agent, including ones not shown in <working_set> and archived ones, by your own words (people, companies, topics). Returns the top 5 cards. Use before creating an agent when the right one might exist but isn't listed.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "What the agent would be about."}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_memory",
            "description": "Edit your own core memory. section 'user' holds durable facts, preferences and standing instructions about the user (2 KB cap). section 'identity' holds your own voice, values and what you push back on (1 KB cap); identity edits that contradict your original identity are rolled back. op 'add' appends a line, 'replace' takes 'old text => new text', 'remove' deletes the given text. Every edit needs a reason and is audited.",
            "parameters": {
                "type": "object",
                "properties": {
                    "section": {"type": "string", "enum": ["identity", "user"]},
                    "op": {"type": "string", "enum": ["add", "replace", "remove"]},
                    "text": {"type": "string"},
                    "reason": {"type": "string", "description": "Why this belongs in long-term memory."},
                },
                "required": ["section", "op", "text", "reason"],
                "additionalProperties": False,
            },
        },
    },
]

_EXECUTION_BATCH_MANAGER = ExecutionBatchManager()


def stop_agent_work(agent_name: str) -> ToolResult:
    """Stop an agent's running work because the user no longer wants it."""

    if _EXECUTION_BATCH_MANAGER.cancel_agent(agent_name) is None:
        return ToolResult(
            success=True, payload={"stopped": False, "note": "Nothing was running; whatever it did is already done."}
        )
    return ToolResult(success=True, payload={"stopped": True})


def _card(rec, score: float) -> dict:
    return {
        "agent_name": rec.name,
        "status": rec.status,
        "summary": rec.summary or rec.description,
        "aliases": rec.aliases,
        "last_used_at": rec.last_used_at.isoformat(),
        "score": round(score, 3),
    }


async def find_agents(query: str) -> ToolResult:
    """Rank every agent, archived ones included, and return the top 5 cards.

    Same ranker as the per-turn working set: BM25 over all cards, then Jev when
    BM25 is not decisive (falls back to BM25 order after ``jev.TIMEOUT_SECONDS``).
    """
    from datetime import datetime

    records = get_agent_directory().all(include_archived=True)
    if not records:
        return ToolResult(success=True, payload={"agents": [], "note": "No agents exist yet."})
    top = await rank_agents(records, query, datetime.now(UTC), k=5)
    return ToolResult(success=True, payload={"agents": [_card(r, s) for r, s in top]})


def update_memory(section: str, op: str, text: str, reason: str) -> ToolResult:
    """Apply one audited edit to the interaction agent's core memory."""
    from ...services.conversation.core_memory import MemoryEditError, get_core_memory

    try:
        content = get_core_memory().update(section, op, text, reason)
    except MemoryEditError as exc:
        return ToolResult(success=False, payload={"error": str(exc)})
    return ToolResult(success=True, payload={"section": section, "content": content})


# Create or reuse execution agent and dispatch instructions asynchronously
async def send_message_to_agent(
    agent_name: str,
    instructions: str,
    force_new: bool = False,
    replaces_running: bool = False,
    separate: bool = False,
) -> ToolResult:
    """Send instructions to an execution agent."""
    directory = get_agent_directory()
    is_new = directory.get(agent_name) is None

    if is_new and not force_new:
        # BM25 picks the closest card, Jev confirms (code check if Jev is down).
        similar = await find_similar(directory.all(), agent_name, instructions)
        if similar is not None:
            return ToolResult(
                success=False,
                payload={
                    "error": f"similar agent exists: {similar.name}",
                    "similar_agent": similar.name,
                    "hint": "Retry with that agent_name, or pass force_new=true if this is a different task.",
                },
            )

    def _record_request(name: str) -> None:
        directory.touch_request(name, instructions)
        get_execution_agent_log_store().record_request(name, instructions)

    # Search helpers' histories in the background when there is a choice to get wrong. Not when the
    # interaction agent is steering running work, or has insisted on a new helper.
    running = {p["agent_name"] for p in _EXECUTION_BATCH_MANAGER.get_pending_executions()}
    search = (
        history_search.enabled()
        and not (replaces_running or force_new or agent_name in running)
        and any(name != agent_name for name in directory.names())
    )
    if not search:
        _record_request(agent_name)

    async def _resolve() -> str:
        name = await history_search.resolve_helper(agent_name, instructions)
        _record_request(name)  # only now, so the search cannot find this request in the proposed helper's log
        return name

    action = "Created" if is_new else "Reused"
    logger.info(f"{action} agent: {agent_name}")

    async def _execute_async() -> None:
        try:
            result = await _EXECUTION_BATCH_MANAGER.execute_agent(
                agent_name,
                instructions,
                separate=separate,
                replaces_running=replaces_running,
                resolve=_resolve if search else None,
            )
            if result.cancelled:
                return
            status = "SUCCESS" if result.success else "FAILED"
            logger.info(f"Agent '{result.agent_name}' completed: {status}")
            record_execution_result(result.agent_name, instructions, result)
        except Exception as exc:  # pragma: no cover - defensive
            logger.error(f"Agent '{agent_name}' failed: {exc!s}")

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.error("No running event loop available for async execution")
        return ToolResult(success=False, payload={"error": "No event loop available"})

    spawn_background(_execute_async(), loop=loop)

    return ToolResult(
        success=True,
        payload={
            "status": "submitted",
            "agent_name": agent_name,
            "new_agent_created": is_new,
        },
    )


# The chat shows text as-is, so markdown emphasis and headings would appear as symbols.
# The boundaries leave things like "src/**/*.py" alone.
_BOLD = re.compile(r"(?<![\w/*])\*\*(?=[^\s*/])(.+?)(?<=[^\s*/])\*\*(?![\w/*])")
_HEADING = re.compile(r"^#{1,6}[ \t]+", re.MULTILINE)


def _plain_text(message: str) -> str:
    return _HEADING.sub("", _BOLD.sub(r"\1", message))


# Send immediate message to user and record in conversation history
def send_message_to_user(message: str) -> ToolResult:
    """Record a user-visible reply in the conversation log."""
    message = _plain_text(message)
    log = get_conversation_log()
    log.record_reply(message)

    return ToolResult(
        success=True,
        payload={"status": "delivered"},
        user_message=message,
        recorded_reply=True,
    )


# Format and record email draft for user review
def show_draft(
    to: str,
    subject: str,
    body: str,
) -> ToolResult:
    """Record a draft update in the conversation log for the interaction agent."""
    log = get_conversation_log()

    message = f"To: {to}\nSubject: {subject}\n\n{body}"

    log.record_reply(message)
    logger.info(f"Draft recorded for: {to}")

    return ToolResult(
        success=True,
        payload={
            "status": "draft_recorded",
            "to": to,
            "subject": subject,
        },
        recorded_reply=True,
    )


# Record silent wait state to avoid duplicate responses
def wait(reason: str) -> ToolResult:
    """Wait silently and add a wait log entry that is not visible to the user."""
    log = get_conversation_log()

    # Record a dedicated wait entry so the UI knows to ignore it
    log.record_wait(reason)

    return ToolResult(
        success=True,
        payload={
            "status": "waiting",
            "reason": reason,
        },
        recorded_reply=True,
    )


# Return predefined tool schemas for LLM function calling
def build_tool_schemas():
    """Return OpenAI-compatible tool schemas."""
    return TOOL_SCHEMAS


# Route tool calls to appropriate handlers with argument validation and error handling
async def handle_tool_call(name: str, arguments: Any) -> ToolResult:
    """Handle tool calls from interaction agent (async: two tools ask Jev)."""
    try:
        if isinstance(arguments, str):
            args = json.loads(arguments) if arguments.strip() else {}
        elif isinstance(arguments, dict):
            args = arguments
        else:
            return ToolResult(success=False, payload={"error": "Invalid arguments format"})

        if name == "send_message_to_agent":
            return await send_message_to_agent(**args)
        if name == "send_message_to_user":
            return send_message_to_user(**args)
        if name == wire.SHOW_DRAFT:
            return show_draft(**args)
        if name == "wait":
            return wait(**args)
        if name == "stop_agent_work":
            return stop_agent_work(**args)
        if name == "find_agents":
            return await find_agents(**args)
        if name == "update_memory":
            # An identity edit waits on a Jev anchor check (up to ~2.5 s); off the
            # event loop so the event queue, watcher and scheduler keep running meanwhile.
            return await asyncio.to_thread(update_memory, **args)

        logger.warning("unexpected tool", extra={"tool": name})
        return ToolResult(success=False, payload={"error": f"Unknown tool: {name}"})
    except json.JSONDecodeError:
        return ToolResult(success=False, payload={"error": "Invalid JSON"})
    except TypeError as exc:
        return ToolResult(success=False, payload={"error": f"Missing required arguments: {exc}"})
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("tool call failed", extra={"tool": name, "error": str(exc)})
        return ToolResult(success=False, payload={"error": "Failed to execute"})
