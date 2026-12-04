"""Tool definitions for interaction agent."""

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Optional

from ...agent_mode import is_legacy
from ...logging_config import logger
from ...services.conversation import get_conversation_log
from ...services.execution import get_agent_directory, get_execution_agent_logs
from ...services.execution.ranker import find_similar, rank_agents
from ...services.execution.results import record_execution_result
from ..execution_agent.batch_manager import ExecutionBatchManager


@dataclass
class ToolResult:
    """Standardized payload returned by interaction-agent tools."""

    success: bool
    payload: Any = None
    user_message: Optional[str] = None
    recorded_reply: bool = False

# Tool schemas for OpenRouter
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "send_message_to_agent",
            "description": "Deliver instructions to a specific execution agent. Creates a new agent if the name doesn't exist in the roster, or reuses an existing one.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent_name": {
                        "type": "string",
                        "description": "Human-readable agent name describing its purpose (e.g., 'Vercel Job Offer', 'Email to Sharanjeet'). This name will be used to identify and potentially reuse the agent."
                    },
                    "instructions": {"type": "string", "description": "Instructions for the agent to execute."},
                    "force_new": {"type": "boolean", "description": "Create a new agent even if a similar one exists. Only after a 'similar agent exists' reply when the task really is different."},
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
            "name": "send_draft",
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
            "name": "find_agents",
            "description": "Search every execution agent, including ones not shown in <active_agents> and archived ones, by your own words (people, companies, topics). Returns the top 5 cards. Use before creating an agent when the right one might exist but isn't listed.",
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
    from datetime import datetime, timezone

    records = get_agent_directory().all(include_archived=True)
    if not records:
        return ToolResult(success=True, payload={"agents": [], "note": "No agents exist yet."})
    top = await rank_agents(records, query, datetime.now(timezone.utc), k=5)
    return ToolResult(success=True, payload={"agents": [_card(r, s) for r, s in top]})


def update_memory(section: str, op: str, text: str, reason: str) -> ToolResult:
    """Apply one audited edit to the talker's core memory."""
    from ...services.conversation.core_memory import MemoryError, get_core_memory

    try:
        content = get_core_memory().update(section, op, text, reason)
    except MemoryError as exc:
        return ToolResult(success=False, payload={"error": str(exc)})
    return ToolResult(success=True, payload={"section": section, "content": content})


# Create or reuse execution agent and dispatch instructions asynchronously
async def send_message_to_agent(agent_name: str, instructions: str, force_new: bool = False) -> ToolResult:
    """Send instructions to an execution agent."""
    directory = get_agent_directory()
    is_new = directory.get(agent_name) is None

    if is_new and not force_new and not is_legacy():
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

    directory.touch_request(agent_name, instructions)
    get_execution_agent_logs().record_request(agent_name, instructions)

    action = "Created" if is_new else "Reused"
    logger.info(f"{action} agent: {agent_name}")

    async def _execute_async() -> None:
        try:
            result = await _EXECUTION_BATCH_MANAGER.execute_agent(agent_name, instructions)
            status = "SUCCESS" if result.success else "FAILED"
            logger.info(f"Agent '{agent_name}' completed: {status}")
            record_execution_result(agent_name, instructions, result)
        except Exception as exc:  # pragma: no cover - defensive
            logger.error(f"Agent '{agent_name}' failed: {str(exc)}")

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.error("No running event loop available for async execution")
        return ToolResult(success=False, payload={"error": "No event loop available"})

    loop.create_task(_execute_async())

    return ToolResult(
        success=True,
        payload={
            "status": "submitted",
            "agent_name": agent_name,
            "new_agent_created": is_new,
        },
    )


# Send immediate message to user and record in conversation history
def send_message_to_user(message: str) -> ToolResult:
    """Record a user-visible reply in the conversation log."""
    log = get_conversation_log()
    log.record_reply(message)

    return ToolResult(
        success=True,
        payload={"status": "delivered"},
        user_message=message,
        recorded_reply=True,
    )


# Format and record email draft for user review
def send_draft(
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
def get_tool_schemas():
    """Return OpenAI-compatible tool schemas (legacy mode: the original four tools)."""
    return _legacy_tool_schemas() if is_legacy() else TOOL_SCHEMAS


_LEGACY_TOOL_NAMES = {"send_message_to_agent", "send_message_to_user", "send_draft", "wait"}


def _legacy_tool_schemas():
    """The pre-upgrade tool set: no find_agents / update_memory, and no force_new on send_message_to_agent."""
    import copy

    schemas = [copy.deepcopy(s) for s in TOOL_SCHEMAS if s["function"]["name"] in _LEGACY_TOOL_NAMES]
    for schema in schemas:
        if schema["function"]["name"] == "send_message_to_agent":
            schema["function"]["parameters"]["properties"].pop("force_new", None)
    return schemas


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
        if name == "send_draft":
            return send_draft(**args)
        if name == "wait":
            return wait(**args)
        if name in ("find_agents", "update_memory") and is_legacy():
            logger.warning("unexpected tool", extra={"tool": name})
            return ToolResult(success=False, payload={"error": f"Unknown tool: {name}"})
        if name == "find_agents":
            return await find_agents(**args)
        if name == "update_memory":
            return update_memory(**args)

        logger.warning("unexpected tool", extra={"tool": name})
        return ToolResult(success=False, payload={"error": f"Unknown tool: {name}"})
    except json.JSONDecodeError:
        return ToolResult(success=False, payload={"error": "Invalid JSON"})
    except TypeError as exc:
        return ToolResult(success=False, payload={"error": f"Missing required arguments: {exc}"})
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("tool call failed", extra={"tool": name, "error": str(exc)})
        return ToolResult(success=False, payload={"error": "Failed to execute"})
