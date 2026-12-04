"""Execution Agent implementation."""

import os
from html import escape
from pathlib import Path
from typing import List, Optional, Dict, Any

from ...services.execution import get_agent_directory, get_execution_agent_logs, split_aliases
from ...logging_config import logger


# Load system prompt template from file
_prompt_path = Path(__file__).parent / "system_prompt.md"
if _prompt_path.exists():
    SYSTEM_PROMPT_TEMPLATE = _prompt_path.read_text(encoding="utf-8").strip()
else:
    # Placeholder template - you'll replace this with actual instructions
    SYSTEM_PROMPT_TEMPLATE = """You are an execution agent responsible for completing specific tasks using available tools.

Agent Name: {agent_name}
Purpose: {agent_purpose}

Instructions:
[TO BE FILLED IN BY USER]

You have access to Gmail tools to help complete your tasks. When given instructions:
1. Analyze what needs to be done
2. Use the appropriate tools to complete the task
3. Provide clear status updates on your actions

Be thorough, accurate, and efficient in your execution."""


ALIASES_INSTRUCTION = """

# Aliases
End your final response with one last line of the form
`ALIASES: word, word, word` giving 3-8 short words or phrases the user might use to refer
to this task later (people, companies, topics). Take them from the user's own wording in
your instructions; aliases that don't appear there, or that come only from emails or tool
output, are discarded. This line is removed before anyone sees your response."""


# Context window: the agent sees its card plus its last N log entries.
# OPENPOKE_HISTORY_WINDOW=0 restores the old whole-log behaviour.
HISTORY_WINDOW = int(os.getenv("OPENPOKE_HISTORY_WINDOW", "40"))


class ExecutionAgent:
    """Manages state and history for an execution agent."""

    # Initialize execution agent with name, conversation limits, and log store access
    def __init__(
        self,
        name: str,
        conversation_limit: Optional[int] = None,
        history_window: Optional[int] = None,
    ):
        """
        Initialize an execution agent.

        Args:
            name: Human-readable agent name (e.g., 'conversation with keith')
            conversation_limit: Optional limit on past conversations to include (None = all)
        """
        self.name = name
        self.conversation_limit = conversation_limit
        self.history_window = HISTORY_WINDOW if history_window is None else history_window
        self._log_store = get_execution_agent_logs()

    # Generate system prompt template with agent name and purpose derived from name
    def build_system_prompt(self) -> str:
        """Build the system prompt for this agent."""
        agent_purpose = f"Handle tasks related to: {self.name}"

        return SYSTEM_PROMPT_TEMPLATE.format(
            agent_name=self.name,
            agent_purpose=agent_purpose
        ) + ALIASES_INSTRUCTION

    # Combine base prompt with the agent's card and a window of recent log entries
    def build_system_prompt_with_history(self) -> str:
        """System prompt + card + the last ``history_window`` log entries."""
        base_prompt = self.build_system_prompt()
        entries = list(self._log_store.iter_entries(self.name))

        if self.conversation_limit and self.conversation_limit > 0:
            # Legacy: keep entries from the Nth-last request onward.
            starts = [i for i, (tag, _, _) in enumerate(entries) if tag == "agent_request"]
            if len(starts) > self.conversation_limit:
                entries = entries[starts[-self.conversation_limit]:]

        hidden = 0
        if self.history_window and len(entries) > self.history_window:
            hidden = len(entries) - self.history_window
            entries = entries[-self.history_window:]

        sections = [base_prompt]
        card = self._render_card()
        if card:
            sections.append(f"# About This Agent\n\n{card}")
        if entries:
            lines = []
            if hidden:
                lines.append(
                    f"({hidden} earlier entries not shown; use search_agent_history to look them up.)"
                )
            for tag, ts, payload in entries:
                body = escape(payload, quote=False)
                lines.append(f'<{tag} timestamp="{ts}">{body}</{tag}>' if ts else f"<{tag}>{body}</{tag}>")
            sections.append("# Execution History\n\n" + "\n".join(lines))
        return "\n\n".join(sections)

    def _render_card(self) -> str:
        try:
            rec = get_agent_directory().get(self.name)
        except Exception:  # pragma: no cover - defensive
            return ""
        if rec is None:
            return ""
        parts = []
        if rec.description:
            parts.append(f"First task: {rec.description}")
        if rec.summary:
            parts.append(f"Latest result: {rec.summary}")
        if rec.entities:
            parts.append("Known entities: " + ", ".join(rec.entities[:10]))
        if rec.aliases:
            parts.append("Aliases: " + ", ".join(rec.aliases))
        if parts:
            parts.append(f"Used {rec.use_count} times; created {rec.created_at.date().isoformat()}.")
        return "\n".join(parts)

    # Format current instruction as user message for LLM consumption
    def build_messages_for_llm(self, current_instruction: str) -> List[Dict[str, str]]:
        """
        Build message array for LLM call.

        Args:
            current_instruction: Current instruction from interaction agent

        Returns:
            List of messages in OpenRouter format
        """
        return [
            {"role": "user", "content": current_instruction}
        ]

    # Log the agent's final response to the execution log store
    def record_response(self, response: str) -> None:
        """Record agent's response to the log."""
        clean, _ = split_aliases(response)
        self._log_store.record_agent_response(self.name, clean)

    # Log tool invocation and results with truncated content for readability
    def record_tool_execution(self, tool_name: str, arguments: str, result: str) -> None:
        """Record tool execution details."""
        self._log_store.record_action(self.name, f"Calling {tool_name} with: {arguments[:200]}")
        # Record the tool response
        self._log_store.record_tool_response(self.name, tool_name, result[:500])
