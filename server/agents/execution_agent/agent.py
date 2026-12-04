"""Execution Agent implementation."""

import os
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ...agent_mode import is_legacy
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


# Context window: the agent sees its card plus its most recent log entries, up to
# a token budget (estimated as chars/4). The latest exchange is always kept, and
# long tool outputs inside kept entries are cut to head + tail. Older entries
# stay reachable through search_agent_history.
# OPENPOKE_HISTORY_TOKENS=0 restores the old whole-log behaviour.
HISTORY_TOKEN_BUDGET = int(os.getenv("OPENPOKE_HISTORY_TOKENS", "6000"))
TOOL_OUTPUT_CHARS = 1200  # ~300 tokens: enough for ids/addresses at either end of a result
TOOL_HEAD_CHARS = 800
TOOL_LOG_CHARS = 4000  # what the log keeps per tool result (was a hard cut at 500)

Entry = Tuple[str, str, str]


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def truncate_middle(text: str, limit: int = TOOL_OUTPUT_CHARS, head: int = TOOL_HEAD_CHARS) -> str:
    """Keep the head and tail of a long text with a marker for what was cut."""
    if len(text) <= limit:
        return text
    tail = max(0, limit - head)
    omitted = len(text) - head - tail
    return f"{text[:head]}[… {omitted} chars omitted …]{text[len(text) - tail:] if tail else ''}"


def _render_entry(tag: str, ts: str, payload: str) -> str:
    if tag == "tool_response":
        payload = truncate_middle(payload)
    body = escape(payload, quote=False)
    return f'<{tag} timestamp="{ts}">{body}</{tag}>' if ts else f"<{tag}>{body}</{tag}>"


def _latest_exchange_start(entries: Sequence[Entry]) -> int:
    """Index where the latest completed exchange starts (its agent_request).

    The newest request is usually the one being run right now (no response yet),
    so the floor reaches back to the last request that got an agent_response.
    """
    if not entries:
        return 0
    seen_response = False
    for i in range(len(entries) - 1, -1, -1):
        tag = entries[i][0]
        if tag == "agent_response":
            seen_response = True
        elif tag == "agent_request" and seen_response:
            return i
    requests = [i for i, (tag, _, _) in enumerate(entries) if tag == "agent_request"]
    return requests[-1] if requests else len(entries) - 1


def select_history(entries: Sequence[Entry], budget_tokens: int) -> Tuple[List[str], int]:
    """(rendered lines, hidden count): newest entries within ``budget_tokens``.

    Everything from the latest exchange on is kept even over budget; older
    entries are added newest-first while they fit, stopping at the first that
    doesn't so the shown history stays contiguous. ``budget_tokens <= 0`` keeps
    everything.
    """
    rendered = [_render_entry(*e) for e in entries]
    if budget_tokens <= 0:
        return rendered, 0
    floor = _latest_exchange_start(entries)
    used = sum(estimate_tokens(r) for r in rendered[floor:])
    start = floor
    while start > 0:
        cost = estimate_tokens(rendered[start - 1])
        if used + cost > budget_tokens:
            break
        used += cost
        start -= 1
    return rendered[start:], start


class ExecutionAgent:
    """Manages state and history for an execution agent."""

    # Initialize execution agent with name, conversation limits, and log store access
    def __init__(
        self,
        name: str,
        conversation_limit: Optional[int] = None,
        history_tokens: Optional[int] = None,
    ):
        """
        Initialize an execution agent.

        Args:
            name: Human-readable agent name (e.g., 'conversation with keith')
            conversation_limit: Optional limit on past conversations to include (None = all)
            history_tokens: Token budget for the execution history (0 = whole log)
        """
        self.name = name
        self.conversation_limit = conversation_limit
        self.history_tokens = HISTORY_TOKEN_BUDGET if history_tokens is None else history_tokens
        self._log_store = get_execution_agent_logs()

    # Generate system prompt template with agent name and purpose derived from name
    def build_system_prompt(self) -> str:
        """Build the system prompt for this agent."""
        agent_purpose = f"Handle tasks related to: {self.name}"

        return SYSTEM_PROMPT_TEMPLATE.format(
            agent_name=self.name,
            agent_purpose=agent_purpose
        ) + ("" if is_legacy() else ALIASES_INSTRUCTION)

    # Combine base prompt with the agent's card and a window of recent log entries
    def build_system_prompt_with_history(self) -> str:
        """System prompt + card + the most recent log entries within ``history_tokens``."""
        base_prompt = self.build_system_prompt()
        if is_legacy():
            return self._legacy_prompt_with_history(base_prompt)
        entries = list(self._log_store.iter_entries(self.name))

        if self.conversation_limit and self.conversation_limit > 0:
            # Legacy: keep entries from the Nth-last request onward.
            starts = [i for i, (tag, _, _) in enumerate(entries) if tag == "agent_request"]
            if len(starts) > self.conversation_limit:
                entries = entries[starts[-self.conversation_limit]:]

        shown, hidden = select_history(entries, self.history_tokens)

        sections = [base_prompt]
        card = self._render_card()
        if card:
            sections.append(f"# About This Agent\n\n{card}")
        if shown:
            lines = []
            if hidden:
                lines.append(
                    f"({hidden} earlier entries not shown; use search_agent_history to look them up.)"
                )
            lines.extend(shown)
            sections.append("# Execution History\n\n" + "\n".join(lines))
        return "\n\n".join(sections)

    def _legacy_prompt_with_history(self, base_prompt: str) -> str:
        """Original behaviour: the whole log, untruncated, no card, no search tool."""
        transcript = self._log_store.load_transcript(self.name)
        if not transcript:
            return base_prompt
        if self.conversation_limit and self.conversation_limit > 0:
            lines = transcript.split("\n")
            if sum(1 for line in lines if "<agent_request" in line) > self.conversation_limit:
                kept = 0
                cutoff = len(lines)
                for i in range(len(lines) - 1, -1, -1):
                    if "<agent_request" in lines[i]:
                        kept += 1
                        if kept == self.conversation_limit:
                            cutoff = i
                            break
                transcript = "\n".join(lines[cutoff:])
        return f"{base_prompt}\n\n# Execution History\n\n{transcript}"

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
        # Stored generously so search_agent_history can find details; the prompt
        # shows only head + tail of it (TOOL_OUTPUT_CHARS).
        stored = result[:500] if is_legacy() else truncate_middle(result, TOOL_LOG_CHARS, TOOL_LOG_CHARS - 1000)
        self._log_store.record_tool_response(self.name, tool_name, stored)
