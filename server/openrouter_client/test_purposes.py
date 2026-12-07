"""The cost meter labels each LLM call by a substring of the calling module's name (metering._PURPOSES).

Renaming a module that calls the model can silently relabel its calls as ``other``, and every report that splits
cost, calls or latency by purpose then loses a row. This test finds every caller statically and pins its label.
"""

from __future__ import annotations

import ast
from pathlib import Path

from server.openrouter_client.metering import purpose_of

SERVER = Path(__file__).resolve().parents[1]

# module -> purpose, for every module under server/ that calls request_chat_completion.
EXPECTED = {
    "server.agents.execution_agent.runtime": "execution",
    "server.agents.execution_agent.tasks.search_email.tool": "search",
    "server.agents.interaction_agent.runtime": "interaction",
    "server.services.conversation.summarization.summarizer": "summarizer",
    "server.services.execution.history_search": "helper_search",
    "server.services.gmail.importance_classifier": "classifier",
}


def _callers() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(SERVER.rglob("*.py")):
        if path.name.startswith("test_") or path.name == "conftest.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name == "request_chat_completion":
                module = ".".join(("server", *path.relative_to(SERVER).with_suffix("").parts))
                found[module] = purpose_of(module)
    return found


def test_every_llm_caller_has_a_real_purpose():
    found = _callers()
    assert found == EXPECTED, f"callers or their purpose labels changed: {found}"
    assert "other" not in found.values()
