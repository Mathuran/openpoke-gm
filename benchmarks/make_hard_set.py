"""Write the hard routing fixture: agents recorded from real runs, then questions written blind (PAID steps marked).

    python -m benchmarks.make_hard_set plan                                   # $0: what each step costs
    python -m benchmarks.run --suite hard_build --profile cheap --pace instant --jobs 6 --max-usd 4     # PAID: run the errands
    python -m benchmarks.make_hard_set assemble RUN_DIR                       # $0: results.json -> fixture (agents)
    python -m benchmarks.make_hard_set questions --max-usd 0.5                # PAID: write and check the questions
    python -m benchmarks.make_hard_set questions --dry-run                    # $0: prompts and placeholder wording

Fairness rules this file enforces:

- The question writer sees one ``Ask.happened`` line (what the user remembers) and the person's first name. It never
  sees an agent name, an agent card, a log or another errand.
- A separate pass checks each question against the one-line gist of all 200 errands (again no names of agents, no
  cards). A question is ``ok`` only if that pass picks exactly the intended errand (or none, for a new request);
  otherwise it is kept but marked ``ambiguous`` / ``unanchored`` and reported apart.
- A question whose facts never reached the agent's log during the build (the model did not do that step) has no right
  answer in the history; it is marked ``not_in_history`` and reported apart.
- Nothing here reads a benchmark result.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

from benchmarks import hard_world as W
from benchmarks.make_blind_paraphrases import PRICES, Call, _openrouter_call, clean
from benchmarks.scenarios import HARD_FIXTURE

MODEL = "anthropic/claude-haiku-5.5"
WRITER_SYSTEM = (
    "You write the short chat messages a busy person sends to their personal assistant. "
    "Reply with the message only: no quotes, no preamble."
)
WRITER_ROUTED = (
    "A while ago your assistant handled something for you by email. This is what you remember: {happened} "
    "The person on the other end is {first}. Write the one short message you would send your assistant now. "
    "Ask about what happened, in your own words, the way you would type it in a chat. Do not describe the errand "
    "formally and do not state the details you are asking for. {ref}"
)
REF_RULE = {
    "name": "Mention {first} by first name.",
    "pronoun": "You were just talking about this person, so do not use the name: say he, she or they.",
}
WRITER_NEW = (
    "{want} Write the one short message you would send your assistant now to get this started. "
    "Word it the way you naturally would in a chat."
)
CHECK_SYSTEM = "You check which of a person's past errands a short chat message could be about."
CHECK_PROMPT = (
    "Message from the person to their assistant:\n{text}\n\nPast errands, each handled separately "
    "(the contact's first name in brackets):\n{errands}\n\nWhich of these errands could the message be following up "
    "on? List the number of every errand it plausibly refers to, most likely first. A message that starts something "
    "none of them covers is about none. Answer with numbers separated by commas, or NONE. Nothing else."
)
_FACT = re.compile(r"\$[\d,]+|\b\d+(?:st|nd|rd|th)\b|\b\d[\d,.]*\d\b|\b\d\b")
# Rough Haiku cost per unit, for `plan` only (CLAUDE.md prices; the build turn is the workload suite's measured
# find/draft turn, $0.0023, times 1.5 for the larger tool results of the busy mailbox).
EST_BUILD_TURN_USD = 0.0035
EST_RUN_TURN_USD = {"old": 0.0012, "new": 0.0025}


def facts(spec: W.Spec, ask: W.Ask) -> list[str]:
    """What must be in the log for an ask to be answerable: the numbers, amounts and dates in the mail of the step it is
    about, or the mail's four longest words when it has no number."""

    texts = [mail.text for mail in spec.steps[ask.step].mail]
    found = {m for text in texts for m in _FACT.findall(text)}
    if not found:
        words = {w.lower() for text in texts for w in re.findall(r"[A-Za-z]{6,}", text)} - {spec.person.first.lower()}
        found = set(sorted(words, key=lambda w: (-len(w), w))[:4])
    return sorted(found)


def asks(world: list[W.Spec]) -> list[dict[str, Any]]:
    """Every question to write, in a fixed order. Follow-ups alternate between naming the person and not."""

    out: list[dict[str, Any]] = []
    for index, spec in enumerate(world):
        for k, ask in enumerate(spec.asks):
            ref = "name" if len(out) % 2 == 0 else "pronoun"
            out.append(
                {
                    "id": f"{index:03d}-{k}",
                    "kind": "routed",
                    "expected": spec.name,
                    "group": spec.group,
                    "depth": spec.depth(ask),
                    "ref": ref,
                    "person": spec.person.first,
                    "facts": facts(spec, ask),
                    "prompt": WRITER_ROUTED.format(
                        happened=ask.happened,
                        first=spec.person.first,
                        ref=REF_RULE[ref].format(first=spec.person.first),
                    ),
                }
            )
    for k, new in enumerate(W.NEW_ASKS):
        out.append(
            {
                "id": f"new-{k:02d}",
                "kind": "new",
                "expected": None,
                "group": f"new_{new['kind']}",
                "depth": None,
                "ref": "name",
                "person": new["person"],
                "facts": [],
                "prompt": WRITER_NEW.format(want=new["want"]),
            }
        )
    return out


def errand_list(world: list[W.Spec], qid: str) -> tuple[str, list[int]]:
    """The numbered gists shown to the checker, in an order fixed per question; and which spec each number is."""

    order = list(range(len(world)))
    random.Random(zlib.crc32(qid.encode())).shuffle(order)
    lines = [f"{number}. [{world[i].person.first}] {world[i].gist}" for number, i in enumerate(order, 1)]
    return "\n".join(lines), order


def read_check(answer: str, order: list[int], world: list[W.Spec]) -> list[str] | None:
    """Agent names the checker listed ([] for NONE); None if the answer cannot be read."""

    text = answer.strip().strip(".")
    if text.upper().startswith("NONE"):
        return []
    numbers = [int(x) for x in re.findall(r"\d+", text)]
    if not numbers or any(not 1 <= x <= len(order) for x in numbers):
        return None
    return list(dict.fromkeys(world[order[x - 1]].name for x in numbers))


def is_misaddressed(text: str, person: str) -> bool:
    """The writer greeted the contact instead of the assistant ("Hey Nadia, did the printer ..."): not a message a user
    would send their assistant, so it is kept out of the headline tables."""

    return bool(person) and re.match(rf"\s*(hey|hi|hello)[ ,]+{re.escape(person)}\b", text, re.IGNORECASE) is not None


def status_of(ask: dict[str, Any], picked: list[str] | None, in_history: bool) -> str:
    if ask["kind"] == "routed" and not in_history:
        return "not_in_history"
    if picked is None:
        return "unchecked"
    if ask["expected"] is None:
        return "ok" if not picked else "ambiguous"
    if ask["expected"] not in picked:
        return "unanchored"
    return "ok" if picked == [ask["expected"]] else "ambiguous"


def fact_share(ask: dict[str, Any], agent: dict[str, Any]) -> float:
    """Share of the ask's facts found in the agent's log (1.0 when the ask has no checkable fact)."""

    text = " ".join(payload for _, payload in agent["log"]).lower()
    return sum(f.lower() in text for f in ask["facts"]) / len(ask["facts"]) if ask["facts"] else 1.0


def _usd(response: dict, model: str) -> float:
    usage = response.get("usage") or {}
    if isinstance(usage.get("cost"), (int, float)):
        return float(usage["cost"])
    price = PRICES[model]
    return (usage.get("prompt_tokens", 0) * price[0] + usage.get("completion_tokens", 0) * price[1]) / 1e6


def _text(response: dict) -> str:
    return (response["choices"][0]["message"].get("content") or "").strip()


async def write_questions(data: dict[str, Any], max_usd: float, call: Call | None = None, model: str = MODEL) -> dict:
    """Fill ``data['questions']``: one writer call and one check call per ask. Raises before passing ``max_usd``."""

    call = call or _openrouter_call
    world = W.specs()
    agents = {a["name"]: a for a in data["agents"]}
    spent, largest = 0.0, 0.002
    questions = []
    for ask in asks(world):
        if spent + 2 * largest > max_usd:
            raise RuntimeError(f"stopping before the cap: spent ${spent:.4f} of ${max_usd:.2f}")
        response = await call(model, WRITER_SYSTEM, ask["prompt"])
        cost = _usd(response, model)
        text = clean(_text(response))
        if not text:
            raise RuntimeError(f"empty question for {ask['id']}")
        errands, order = errand_list(world, ask["id"])
        check = await call(model, CHECK_SYSTEM, CHECK_PROMPT.format(text=text, errands=errands))
        check_cost = _usd(check, model)
        spent += cost + check_cost
        largest = max(largest, cost, check_cost)
        picked = read_check(_text(check), order, world)
        share = fact_share(ask, agents[ask["expected"]]) if ask["expected"] else 1.0
        questions.append(
            {
                **{k: ask[k] for k in ("id", "kind", "expected", "group", "depth", "ref")},
                "text": text,
                "names_person": bool(ask["person"]) and ask["person"].lower() in text.lower(),
                "facts_in_log": round(share, 2),
                "check": picked,
                "status": "misaddressed"
                if ask["kind"] == "routed" and is_misaddressed(text, ask["person"])
                else status_of(ask, picked, share >= 0.5),
            }
        )
    data["questions"] = questions
    data["meta"]["questions"] = {
        "model": model,
        "writer_system": WRITER_SYSTEM,
        "writer_routed": WRITER_ROUTED,
        "writer_new": WRITER_NEW,
        "check_prompt": CHECK_PROMPT,
        "spent_usd": round(spent, 4),
    }
    return data


def placeholder_questions(data: dict[str, Any]) -> dict:
    """Questions without a model (offline tests): the first words of what happened, every one marked ok."""

    world = W.specs()
    by_name = {s.name: s for s in world}
    questions = []
    for ask in asks(world):
        if ask["expected"]:
            k = int(ask["id"].split("-")[1])
            text = f"check the email about {by_name[ask['expected']].asks[k].happened[:60].lower()}"
        else:
            text = f"email request {ask['id']}: " + W.NEW_ASKS[int(ask["id"][4:])]["want"][36:90]
        questions.append(
            {
                **{k: ask[k] for k in ("id", "kind", "expected", "group", "depth", "ref")},
                "text": text,
                "names_person": False,
                "facts_in_log": 1.0,
                "check": [ask["expected"]] if ask["expected"] else [],
                "status": "ok",
            }
        )
    data["questions"] = questions
    data["meta"]["questions"] = {"model": "placeholder"}
    return data


def assemble(results: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The fixture's agents from a ``hard_build`` run, in world order, and what to know before using them."""

    world = W.specs()
    rows = {r["name"]: r for r in results["hard_build"]["rows"]}
    meta = results["meta"]
    notes = []
    missing = [s.name for s in world if s.name not in rows]
    if missing:
        raise SystemExit(f"the build run is missing {len(missing)} agents (first: {missing[:3]}): incomplete run")
    if meta.get("stopped"):
        raise SystemExit(f"the build run stopped early: {meta['stopped']}")
    agents = []
    for spec in world:
        row = rows[spec.name]
        errors = sum(len(t["errors"]) for t in row["turns"])
        delegated = sum(t["delegated"] for t in row["turns"])
        if errors:
            notes.append(f"{spec.name}: {errors} failed LLM calls during its build")
        if not row["log"]:
            notes.append(f"{spec.name}: the model never delegated, the agent has no history")
        if row["other_agents"]:
            notes.append(f"{spec.name}: the run also created {row['other_agents']} (dropped)")
        agents.append(
            {
                "name": spec.name,
                "group": spec.group,
                "person": spec.person.first,
                "stale": spec.stale,
                "pair": spec.pair,
                "log": row["log"],
                "card_calls": row["card_calls"],
                "card": row["card"],
                "own_names": row["own_names"],
                "build": {"steps": len(spec.steps), "delegated": delegated, "errors": errors},
            }
        )
    spent = sum(t["cost_all"] for r in rows.values() for t in r["turns"])
    data = {
        "version": 1,
        "meta": {
            "build_profile": meta["profile"],
            "build_models": meta["models"],
            "build_git_sha": meta.get("git_sha"),
            "build_started": meta.get("started"),
            "build_spent_usd": round(spent, 4),
            "sizes": list(W.SIZES),
        },
        "agents": agents,
        "questions": [],
    }
    return data, notes


def plan() -> str:
    world = W.specs()
    turns = sum(len(s.steps) for s in world)
    todo = asks(world)
    gist_tokens = sum(len(s.gist) for s in world) // 4 + 6 * len(world)
    check_usd = len(todo) * (gist_tokens + 200) * PRICES[MODEL][0] / 1e6
    runs = len(todo) * len(W.SIZES)
    lines = [
        f"build      {len(world)} agents, {turns} real turns  ~${turns * EST_BUILD_TURN_USD:.2f}  "
        f"(suggested cap --max-usd {max(1.0, round(turns * EST_BUILD_TURN_USD * 2)):.0f})",
        f"questions  {len(todo)} writer calls + {len(todo)} checks of ~{gist_tokens} tokens  ~${check_usd + 0.01:.2f}  (cap 0.5)",
    ]
    total = turns * EST_BUILD_TURN_USD + check_usd + 0.01
    for side, usd in EST_RUN_TURN_USD.items():
        lines.append(
            f"run {side:4}   {runs} turns ({len(todo)} questions x {len(W.SIZES)} sizes)  ~${runs * usd:.2f}  (cap 1.5)"
        )
        total += runs * usd
    kinds = Counter(a["group"] for a in todo)
    lines.append(
        f"total      ~${total:.2f} on Haiku; sum of caps ${max(1.0, round(turns * EST_BUILD_TURN_USD * 2)) + 0.5 + 3:.1f}"
    )
    lines.append(f"questions by group: {dict(kinds)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["plan", "assemble", "questions"])
    parser.add_argument("run_dir", nargs="?", help="assemble: the hard_build run directory")
    parser.add_argument("--fixture", type=Path, default=HARD_FIXTURE)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="questions: print the prompts, write placeholders only with --placeholders",
    )
    parser.add_argument(
        "--placeholders", action="store_true", help="questions --dry-run: write placeholder questions (offline tests)"
    )
    parser.add_argument("--max-usd", type=float, help="questions: hard spend cap (required for the paid step)")
    args = parser.parse_args(argv)
    if args.command == "plan":
        print(plan())
        return 0
    if args.command == "assemble":
        if not args.run_dir:
            parser.error("assemble needs the hard_build run directory")
        data, notes = assemble(json.loads((Path(args.run_dir) / "results.json").read_text()))
        args.fixture.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
        print("\n".join(notes))
        print(
            f"wrote {args.fixture}: {len(data['agents'])} agents, {len(notes)} notes, build spend ${data['meta']['build_spent_usd']}"
        )
        return 0
    data = json.loads(args.fixture.read_text(encoding="utf-8"))
    if args.dry_run:
        todo = asks(W.specs())
        for ask in todo[:3] + todo[-2:]:
            print(f"--- {ask['id']}\n{ask['prompt']}")
        print(f"\n{len(todo)} questions; system: {WRITER_SYSTEM}\n(dry run; nothing sent)")
        if args.placeholders:
            args.fixture.write_text(
                json.dumps(placeholder_questions(data), ensure_ascii=False) + "\n", encoding="utf-8"
            )
        return 0
    if args.max_usd is None:
        parser.error("the paid step needs --max-usd (or use --dry-run)")
    if data["meta"].get("build_profile") == "stub":
        parser.error("this fixture was built with the stub model; build the real one first")
    data = asyncio.run(write_questions(data, args.max_usd))
    args.fixture.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        f"wrote {len(data['questions'])} questions to {args.fixture}: {dict(Counter(q['status'] for q in data['questions']))}, "
        f"spent ${data['meta']['questions']['spent_usd']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
