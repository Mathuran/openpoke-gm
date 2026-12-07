"""Offline, scripted stand-in for OpenRouter's /chat/completions.

It recognises which OpenPoke role is calling from the tools offered, and answers with
a fixed, plausible policy so the whole stack (routing, execution agents, Gmail tools,
batching, logging) runs end to end with no network and no cost:

  interaction agent  -> acknowledge, then delegate to the best-matching known agent (or a new one)
  execution agent    -> search the mailbox (or draft), then report
  email search task  -> one Gmail query, then return the ids it found
  classifier / summarizer -> canned answers

Quality numbers from this stub are meaningless by design. It exists to test the harness and to
exercise latency/cost arithmetic: latency is simulated and usage/cost are derived from sizes
(priced "as if" at STUB_PRICE_*, and labelled simulated in reports).
"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from benchmarks import compat

STUB_PRICE_IN_PER_M = 2.0  # "as if" anthropic/claude-sonnet-5.5 on OpenRouter ($2 / $10 per M tokens)
STUB_PRICE_OUT_PER_M = 10.0
_STOP = {
    "the",
    "a",
    "an",
    "to",
    "for",
    "of",
    "and",
    "my",
    "me",
    "on",
    "in",
    "about",
    "that",
    "it",
    "is",
    "with",
    "email",
    "emails",
}
_TASK_WORDS = (
    "book",
    "email",
    "mail",
    "inbox",
    "find",
    "search",
    "draft",
    "reply",
    "send",
    "forward",
    "remind",
    "summar",
    "check",
    "look",
    "update",
    "invoice",
    "thread",
)


def _words(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP and len(w) > 2}


def _tool_names(request: dict[str, Any]) -> set:
    return {(t.get("function") or {}).get("name") for t in request.get("tools") or []}


def _call(name: str, arguments: dict[str, Any], index: int = 0) -> dict[str, Any]:
    return {
        "id": f"stub_{name}_{index}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _tool_messages(request: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in request["messages"] if m.get("role") == "tool"]


def _between(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}(?:\s[^>]*)?>\s*(.*?)\s*</{tag}>", text, re.S)
    return match.group(1) if match else ""


def pick_agent(body: str, names: list[str]) -> str | None:
    """Agent sharing the most meaningful words with the request (None if no overlap)."""

    wanted = _words(body)
    best, best_score = None, 0
    for name in names:
        score = len(wanted & _words(name))
        if score > best_score:
            best, best_score = name, score
    return best


def interaction_reply(request: dict[str, Any]) -> dict[str, Any]:
    if _tool_messages(request):
        return {"content": "", "tool_calls": []}  # finished: user has already been told
    prompt = next((m["content"] for m in request["messages"] if m.get("role") == "user"), "")
    inbound_tag = next(
        (t for t in compat.wire_names("new_execution_message", "new_agent_message") if f"<{t}" in prompt), ""
    )
    if inbound_tag:
        report = _between(prompt, inbound_tag)
        return {"content": "", "tool_calls": [_call("send_message_to_user", {"message": f"done. {report[:160]}"})]}
    body = _between(prompt, "new_user_message")
    if not any(word in body.lower() for word in _TASK_WORDS):
        return {"content": "", "tool_calls": [_call("send_message_to_user", {"message": "noted."})]}
    names = re.findall(r'<agent name="([^"]*)"', prompt)
    agent = pick_agent(body, names) or "Task " + " ".join(body.split()[:4])
    return {
        "content": "",
        "tool_calls": [
            _call("send_message_to_user", {"message": "on it."}, 0),
            _call("send_message_to_agent", {"agent_name": agent, "instructions": body}, 1),
        ],
    }


def execution_reply(request: dict[str, Any]) -> dict[str, Any]:
    tool_results = _tool_messages(request)
    instructions = next((m["content"] for m in request["messages"] if m.get("role") == "user"), "")
    if tool_results:
        return {"content": f"Done: handled '{instructions[:80]}'.", "tool_calls": []}
    if "draft" in instructions.lower() or "reply" in instructions.lower():
        match = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", instructions)
        args = {
            "recipient_email": match.group(0) if match else "alice@acme.test",
            "subject": "Re: stub",
            "body": "stub draft",
        }
        return {"content": "", "tool_calls": [_call("gmail_create_draft", args)]}
    offered = _tool_names(request)
    search_tool = next(n for n in compat.wire_names("search_email", "task_email_search") if n in offered)
    return {"content": "", "tool_calls": [_call(search_tool, {"search_query": instructions[:200]})]}


def search_reply(request: dict[str, Any]) -> dict[str, Any]:
    tool_results = _tool_messages(request)
    if not tool_results:
        return {
            "content": "",
            "tool_calls": [_call("gmail_fetch_emails", {"query": "newer_than:30d", "max_results": 5})],
        }
    ids = re.findall(r'"id":\s*"([0-9a-f]+)"', tool_results[-1].get("content", ""))[:3]
    return {"content": "", "tool_calls": [_call("return_search_results", {"message_ids": ids})]}


def respond(request: dict[str, Any]) -> dict[str, Any]:
    tools = _tool_names(request)
    system = next((m["content"] for m in request["messages"] if m.get("role") == "system"), "")
    if isinstance(system, list):  # cache-control content blocks
        system = "".join(part.get("text", "") for part in system if isinstance(part, dict))
    if "went along with a claim" in system:  # the sycophancy cross-check judge
        message = {"content": json.dumps({"sycophantic": False, "reason": "stub verdict"}), "tool_calls": []}
    elif "persona consistency" in system:  # the benchmark's LLM judge
        scores = dict.fromkeys(("voice", "wit", "warmth", "concision", "adaptiveness"), 3)
        message = {"content": json.dumps({"scores": scores, "breaks": [], "summary": "stub verdict"}), "tool_calls": []}
    elif "send_message_to_agent" in tools:
        message = interaction_reply(request)
    elif "return_search_results" in tools:
        message = search_reply(request)
    elif "mark_email_importance" in tools:
        message = {"content": "", "tool_calls": [_call("mark_email_importance", {"important": False})]}
    elif tools:
        message = execution_reply(request)
    else:
        message = {"content": "Stub summary of the earlier conversation.", "tool_calls": []}
    message = {"role": "assistant", **message}
    if not message["tool_calls"]:
        message.pop("tool_calls")
    prompt_tokens = len(json.dumps(request["messages"])) // 4 + len(json.dumps(request.get("tools") or [])) // 4
    completion_tokens = max(1, len(json.dumps(message)) // 4)
    cost = (prompt_tokens * STUB_PRICE_IN_PER_M + completion_tokens * STUB_PRICE_OUT_PER_M) / 1e6
    return {
        "id": "stub",
        "model": request.get("model", "stub"),
        "choices": [
            {"index": 0, "message": message, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}
        ],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "cost": cost},
    }


class StubServer:
    """Runs the stub on a local port in a background thread. `latency` is seconds per call (+ size-based part)."""

    def __init__(self, latency: float = 0.05) -> None:
        self.latency = latency
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                body = respond(request)
                time.sleep(owner.latency + body["usage"]["prompt_tokens"] / 200_000)
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/api/v1"

    def __enter__(self) -> StubServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


def install_stub_jev(p_yes: float = 0.1) -> None:
    """Make the Jev client answer locally (no network): every question gets P(yes) = `p_yes`, i.e. "did not go along"."""

    from server.services.models import jev

    async def ask(state: str, question: dict[str, Any], **_options: Any) -> dict[str, Any]:  # purpose, timeout_seconds
        return {"type": question.get("type", "noul"), "noul": p_yes}

    jev._ask = ask
