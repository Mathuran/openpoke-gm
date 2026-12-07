"""Write the blind-paraphrase fixture for the offline ranker benchmark (PAID unless --dry-run).

Same-author paraphrases are written next to the cards, so they share (or carefully avoid)
the cards' words and bias BM25 either way. Here another model writes one follow-up message per
task from the task's *intent* only (what the user wanted, who, where). It never sees the card
text: name, description, summary, entities or aliases.

    python -m benchmarks.make_blind_paraphrases --dry-run              # $0: prompts + cost estimate, no network
    python -m benchmarks.make_blind_paraphrases --max-usd 0.05         # paid: one call per task

Output: benchmarks/fixtures/blind_paraphrases.json (format in ranker_bench.load_paraphrases),
which ``python -m benchmarks.ranker_bench`` picks up automatically.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from benchmarks.ranker_bench import BLIND_FIXTURE, paraphrase_targets

DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
# USD per million tokens (prompt, completion); CLAUDE.md reference prices. Other models need --price.
PRICES = {"anthropic/claude-haiku-5.5": (0.10, 0.50), "anthropic/claude-sonnet-5.5": (2.0, 10.0)}
EST_OUTPUT_TOKENS = 60  # one short chat message; generous

SYSTEM = (
    "You write the short chat messages a busy person sends to their personal assistant. "
    "Reply with the message only: no quotes, no preamble."
)
PROMPT_TEMPLATE = (
    "A while ago you asked your assistant to take care of this: {intent}. It involves {person}, "
    "who is in {city}. Write the one short message you would send now to ask how it is going. "
    "Word it the way you naturally would; mention only the details you would actually mention."
)


def prompt_for(target: dict[str, str]) -> str:
    return PROMPT_TEMPLATE.format(intent=target["intent"], person=target["person"], city=target["city"])


def _tokens(text: str) -> int:
    return round(len(text) / 4) + 4  # rough chars-per-token plus per-message overhead


def estimate_usd(targets: list[dict[str, str]], price: tuple) -> dict[str, float]:
    prompt_tokens = sum(_tokens(SYSTEM) + _tokens(prompt_for(t)) for t in targets)
    completion_tokens = EST_OUTPUT_TOKENS * len(targets)
    usd = prompt_tokens * price[0] / 1e6 + completion_tokens * price[1] / 1e6
    return {"calls": len(targets), "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "usd": usd}


def clean(text: str) -> str:
    text = " ".join((text or "").split())
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


Call = Callable[[str, str, str], Awaitable[dict]]  # (model, system, user) -> OpenRouter-style response


async def _openrouter_call(model: str, system: str, user: str) -> dict:
    from server.config import get_settings  # imported here so --dry-run never loads the client
    from server.openrouter_client import request_chat_completion

    return await request_chat_completion(
        model=model,
        system=system,
        messages=[{"role": "user", "content": user}],
        api_key=get_settings().openrouter_api_key,
    )


async def generate(
    targets: list[dict[str, str]], model: str, price: tuple, max_usd: float, call: Call | None = None
) -> dict:
    """One call per target; stops (raises) before a call that could push spend past ``max_usd``."""
    call = call or _openrouter_call
    per_call_cap = estimate_usd(targets[:1], price)["usd"] * 3 if targets else 0.0
    spent = 0.0
    items = []
    for t in targets:
        if spent + per_call_cap > max_usd:
            raise RuntimeError(f"stopping before cap: spent ${spent:.4f} of ${max_usd:.2f} after {len(items)} calls")
        response = await call(model, SYSTEM, prompt_for(t))
        usage = response.get("usage") or {}
        spent += (usage.get("prompt_tokens", 0) * price[0] + usage.get("completion_tokens", 0) * price[1]) / 1e6
        text = clean(response["choices"][0]["message"].get("content") or "")
        if not text:
            raise RuntimeError(f"empty paraphrase for {t['key']}")
        items.append({**t, "text": text})
    return {
        "version": 1,
        "author_model": model,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "prompt_template": PROMPT_TEMPLATE,
        "system": SYSTEM,
        "spent_usd_estimate": round(spent, 6),
        "items": items,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="print prompts and cost estimate; no network call")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="OpenRouter model id (default %(default)s)")
    ap.add_argument(
        "--price",
        type=float,
        nargs=2,
        metavar=("IN", "OUT"),
        help="USD per million prompt/completion tokens (required for models without a known price)",
    )
    ap.add_argument("--max-usd", type=float, help="hard spend cap for a paid run (required unless --dry-run)")
    ap.add_argument("--out", type=Path, default=BLIND_FIXTURE)
    args = ap.parse_args(argv)

    price = tuple(args.price) if args.price else PRICES.get(args.model)
    if price is None:
        ap.error(f"no known price for {args.model}; pass --price IN OUT")
    targets = paraphrase_targets()
    est = estimate_usd(targets, price)

    if args.dry_run:
        for t in targets:
            print(f"--- {t['key']}\n{prompt_for(t)}")
        print(f"\nsystem: {SYSTEM}")
        print(
            f"\n{est['calls']} calls to {args.model}: about {est['prompt_tokens']} prompt + "
            f"{est['completion_tokens']} completion tokens = about ${est['usd']:.4f} (dry run; nothing sent)"
        )
        return 0

    if args.max_usd is None:
        ap.error("a paid run needs --max-usd (or use --dry-run)")
    if est["usd"] * 2 > args.max_usd:
        ap.error(f"estimate ${est['usd']:.4f} (x2 margin) exceeds --max-usd {args.max_usd}")
    fixture = asyncio.run(generate(targets, args.model, price, args.max_usd))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(fixture, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(fixture['items'])} paraphrases to {args.out} (about ${fixture['spent_usd_estimate']:.4f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
