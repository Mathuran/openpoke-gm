"""Seeding cards through the real directory write path. Runs in a subprocess so it can never touch this process's state."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRIPT = r"""
import json, sys, tempfile
from benchmarks.harness import Bench, configure_env
configure_env(tempfile.mkdtemp(prefix="openpoke-test-"))
from benchmarks import scenarios as S
cards = S.routing_set(50)[0]
counts = Bench.__new__(Bench).seed_cards(cards)
from server.services.execution import get_agent_directory, get_execution_agent_log_store
d = get_agent_directory()
c = cards[0]
rec = d.get(c["name"])
print(json.dumps({"counts": counts, "active": len(d.names()), "description": rec.description, "summary": rec.summary,
                  "entities": rec.entities, "aliases": rec.aliases, "age_days": (rec.created_at - rec.last_used_at).days,
                  "last_used_days_ago": None, "log_has_request": bool(list(get_execution_agent_log_store().iter_entries(c["name"]))),
                  "card": c}))
"""


def test_seed_cards_goes_through_the_directory_and_drops_ungrounded_aliases():
    done = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    card = out["card"]
    assert out["counts"] == {
        "cards": 50,
        "aliases_proposed": 150,
        "aliases_kept": 100,
    }  # 2 of 3 per card are in the user's words
    assert out["active"] == 50
    assert out["description"] == card["request"]
    assert out["summary"].startswith(card["response"].split(" Last contact")[0])
    assert any("@" in e for e in out["entities"])
    assert out["aliases"] == card["aliases"][:2]
    assert out["log_has_request"]
