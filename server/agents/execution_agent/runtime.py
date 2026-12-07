"""Simplified Execution Agent Runtime."""

import asyncio
import inspect
import json
from dataclasses import dataclass
from typing import Any

from ... import wire
from ...config import get_settings
from ...logging_config import logger
from ...openrouter_client import request_chat_completion
from ...services.avatar import get_avatar_bus
from .agent import ExecutionAgent
from .tools import build_tool_schemas, get_tool_registry


@dataclass
class ExecutionResult:
    """Result from an execution agent."""

    agent_name: str
    success: bool
    response: str
    error: str | None = None
    tools_executed: list[str] = None
    tool_args: list[str] = None  # JSON of each call's arguments, parallel to tools_executed
    cancelled: bool = False  # stopped before finishing, because a newer request replaced it


# Tool calls that change something outside this run, in words for a report on a stopped run.
CHANGE_TOOLS = {
    "gmail_create_draft": "saved a draft",
    "gmail_update_draft": "edited a draft",
    "gmail_delete_draft": "deleted a draft",
    wire.GMAIL_SEND_DRAFT: "sent an email",
    "gmail_forward_email": "forwarded an email",
    "gmail_reply_to_thread": "sent a reply",
    wire.CREATE_TRIGGER: "set a reminder",
    wire.UPDATE_TRIGGER: "changed a reminder",
}


def changes_note(
    changes: list[str], in_flight: str | None = None, *, lead: str = "Before it ended it had already"
) -> str:
    """A sentence for a report on a run that did not finish: what it had already changed, and a change that was
    still being made when it ended (the call may yet go through, e.g. a send already handed to Gmail).

    Empty when there is nothing to say, so a run that changed nothing reports exactly what it did before."""

    note = ""
    if changes:
        note += f" {lead}: {', '.join(changes)}."
    if in_flight in CHANGE_TOOLS:
        note += f" A step was still in progress when it ended and may yet complete: {CHANGE_TOOLS[in_flight]}."
    return note


class ExecutionAgentRuntime:
    """Manages the execution of a single agent request."""

    MAX_TOOL_ITERATIONS = 8

    # Initialize execution agent runtime with settings, tools, and agent instance
    def __init__(self, agent_name: str):
        settings = get_settings()
        self.agent = ExecutionAgent(agent_name)
        self.api_key = settings.openrouter_api_key
        self.model = settings.execution_agent_model
        self.tool_registry = get_tool_registry(agent_name=agent_name)
        self.tool_schemas = build_tool_schemas()
        self.changes: list[str] = []  # what this run has changed so far (see CHANGE_TOOLS)
        # The change tool being run right now; left set when the run is cut off in the middle of it
        self.in_flight: str | None = None

        if not self.api_key:
            raise ValueError("OpenRouter API key not configured. Set OPENROUTER_API_KEY environment variable.")

    # Main execution loop for running agent with LLM calls and tool execution
    async def execute(self, instructions: str) -> ExecutionResult:
        """Execute the agent with given instructions."""
        try:
            # Build system prompt with history
            system_prompt = self.agent.system_prompt_parts()

            # Start conversation with the instruction
            messages = [{"role": "user", "content": instructions}]
            tools_executed: list[str] = []
            tool_args_executed: list[str] = []
            final_response: str | None = None

            for iteration in range(self.MAX_TOOL_ITERATIONS):
                logger.info(f"[{self.agent.name}] Requesting plan (iteration {iteration + 1})")
                get_avatar_bus().emit("thinking")  # the avatar acts out background work
                response = await self._make_llm_call(system_prompt, messages, with_tools=True)
                assistant_message = response.get("choices", [{}])[0].get("message", {})

                if not assistant_message:
                    raise RuntimeError("LLM response did not include an assistant message")

                raw_tool_calls = assistant_message.get("tool_calls", []) or []
                parsed_tool_calls = self._extract_tool_calls(raw_tool_calls)

                assistant_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": assistant_message.get("content", "") or "",
                }
                if raw_tool_calls:
                    assistant_entry["tool_calls"] = raw_tool_calls
                messages.append(assistant_entry)

                if not parsed_tool_calls:
                    final_response = assistant_entry["content"] or "No action required."
                    break

                for tool_call in parsed_tool_calls:
                    tool_name = tool_call.get("name", "")
                    tool_args = tool_call.get("arguments", {})
                    call_id = tool_call.get("id")

                    if not tool_name:
                        logger.warning("Tool call missing name: %s", tool_call)
                        failure = {"error": "Tool call missing name; unable to execute."}
                        tool_message = {
                            "role": "tool",
                            "tool_call_id": call_id or "unknown_tool",
                            "content": self._format_tool_result(tool_name or "<unknown>", False, failure, tool_args),
                        }
                        messages.append(tool_message)
                        continue

                    tools_executed.append(tool_name)
                    tool_args_executed.append(self._safe_json_dump(tool_args))
                    logger.info(f"[{self.agent.name}] Executing tool: {tool_name}")

                    self.in_flight = tool_name if tool_name in CHANGE_TOOLS else None
                    get_avatar_bus().emit("tool_started", tool=tool_name)
                    success, result = await self._execute_tool(tool_name, tool_args)
                    get_avatar_bus().emit("tool_finished", tool=tool_name)
                    self.in_flight = None  # (a cancelled await never gets here, which is the point)

                    if success:
                        # Gmail reports a refused call in the payload rather than raising.
                        refused = isinstance(result, dict) and (
                            result.get("successful") is False or result.get("error")
                        )
                        if tool_name in CHANGE_TOOLS and not refused:
                            self.changes.append(CHANGE_TOOLS[tool_name])
                        logger.info(f"[{self.agent.name}] Tool {tool_name} completed successfully")
                        record_payload = self._safe_json_dump(result)
                    else:
                        error_detail = result.get("error") if isinstance(result, dict) else str(result)
                        logger.warning(f"[{self.agent.name}] Tool {tool_name} failed: {error_detail}")
                        record_payload = error_detail

                    self.agent.record_tool_execution(tool_name, self._safe_json_dump(tool_args), record_payload)

                    tool_message = {
                        "role": "tool",
                        "tool_call_id": call_id or tool_name,
                        "content": self._format_tool_result(tool_name, success, result, tool_args),
                    }
                    messages.append(tool_message)

            else:
                raise RuntimeError("Reached tool iteration limit without final response")

            if final_response is None:
                raise RuntimeError("LLM did not return a final response")

            self.agent.record_response(final_response)

            return ExecutionResult(
                agent_name=self.agent.name,
                success=True,
                response=final_response,
                tools_executed=tools_executed,
                tool_args=tool_args_executed,
            )

        except Exception as e:
            logger.error(f"[{self.agent.name}] Execution failed: {e}")
            error_msg = str(e)
            note = changes_note(self.changes, self.in_flight)
            failure_text = (
                f"Failed to complete task: {error_msg}.{note}" if note else f"Failed to complete task: {error_msg}"
            )
            self.agent.record_response(f"Error: {error_msg}{note}")

            return ExecutionResult(agent_name=self.agent.name, success=False, response=failure_text, error=error_msg)

    # Execute OpenRouter API call with system prompt, messages, and optional tool schemas
    async def _make_llm_call(self, system_prompt: tuple[str, str], messages: list[dict], with_tools: bool) -> dict:
        """Make an LLM call."""
        tools_to_send = self.tool_schemas if with_tools else None
        logger.info(
            f"[{self.agent.name}] Calling LLM with model: {self.model}, tools: {len(tools_to_send) if tools_to_send else 0}"
        )
        shared, own = system_prompt  # see ExecutionAgent.system_prompt_parts: the shared head is cached across agents
        return await request_chat_completion(
            model=self.model,
            messages=messages,
            system=shared,
            system_tail=own,
            api_key=self.api_key,
            tools=tools_to_send,
        )

    # Parse and validate tool calls from LLM response into structured format
    def _extract_tool_calls(self, raw_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Extract tool calls from an assistant message."""
        tool_calls: list[dict[str, Any]] = []

        for tool in raw_tools:
            function = tool.get("function", {})
            name = function.get("name", "")
            args = function.get("arguments", "")

            if isinstance(args, str):
                try:
                    args = json.loads(args) if args else {}
                except json.JSONDecodeError:
                    args = {}

            if name:
                tool_calls.append(
                    {
                        "id": tool.get("id"),
                        "name": name,
                        "arguments": args,
                    }
                )

        return tool_calls

    # Safely convert objects to JSON with fallback to string representation
    def _safe_json_dump(self, payload: Any) -> str:
        """Serialize payload to JSON, falling back to string representation."""
        try:
            return json.dumps(payload, default=str)
        except TypeError:
            return str(payload)

    # Format tool execution results into JSON structure for LLM consumption
    def _format_tool_result(
        self,
        tool_name: str,
        success: bool,
        result: Any,
        arguments: dict[str, Any],
    ) -> str:
        """Build a structured string for tool responses."""
        if success:
            payload: dict[str, Any] = {
                "tool": tool_name,
                "status": "success",
                "arguments": arguments,
                "result": result,
            }
        else:
            error_detail = result.get("error") if isinstance(result, dict) else str(result)
            payload = {
                "tool": tool_name,
                "status": "error",
                "arguments": arguments,
                "error": error_detail,
            }
        return self._safe_json_dump(payload)

    # Execute tool function from registry with error handling and async support
    async def _execute_tool(self, tool_name: str, arguments: dict) -> tuple[bool, Any]:
        """Execute a tool. Returns (success, result)."""
        tool_func = self.tool_registry.get(tool_name)
        if not tool_func:
            return False, {"error": f"Unknown tool: {tool_name}"}

        try:
            if inspect.iscoroutinefunction(tool_func):
                result = await tool_func(**arguments)
            else:
                # A sync tool (every real Gmail call is a blocking HTTP request) runs in a worker thread, so the chat,
                # the scheduler and the other agents keep running while it waits.
                result = await asyncio.to_thread(tool_func, **arguments)
                if inspect.isawaitable(result):
                    result = await result
            return True, result
        except Exception as e:
            return False, {"error": str(e)}
