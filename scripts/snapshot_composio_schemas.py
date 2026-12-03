"""Snapshot Composio Gmail tool schemas for the mocked Gmail service.

Mocked Gmail validates every call OpenPoke makes against these snapshots, so drift
between OpenPoke's tool arguments and Composio's real contract shows up in tests.

Usage (needs COMPOSIO_API_KEY in the environment or .env):
    .venv/bin/python scripts/snapshot_composio_schemas.py            # write snapshots
    .venv/bin/python scripts/snapshot_composio_schemas.py --check    # exit 1 on drift
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.config import get_settings  # noqa: E402  (loads .env)

SCHEMA_DIR = ROOT / "server" / "services" / "mocked_gmail" / "schemas"

# Slugs OpenPoke calls today (Tier 1). Add Tier 2 slugs here as the mock grows.
SLUGS = [
    "GMAIL_GET_PROFILE",
    "GMAIL_FETCH_EMAILS",
    "GMAIL_CREATE_EMAIL_DRAFT",
    "GMAIL_SEND_DRAFT",
    "GMAIL_DELETE_DRAFT",
    "GMAIL_LIST_DRAFTS",
    "GMAIL_REPLY_TO_THREAD",
    "GMAIL_FORWARD_MESSAGE",
    "GMAIL_GET_CONTACTS",
    "GMAIL_GET_PEOPLE",
    "GMAIL_SEARCH_PEOPLE",
]


def _to_dict(value):
    if hasattr(value, "model_dump"):
        return value.model_dump()
    return value


def fetch(slug: str) -> dict:
    from composio import Composio  # type: ignore

    api_key = get_settings().composio_api_key
    client = Composio(api_key=api_key) if api_key else Composio()
    tool = client.tools.get_raw_composio_tool_by_slug(slug)
    data = _to_dict(tool)
    return {
        "slug": slug,
        "version": data.get("version"),
        "input_schema": _to_dict(data.get("input_parameters")) or {},
        "output_schema": _to_dict(data.get("output_parameters")) or {},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare instead of writing; exit 1 on drift.")
    args = parser.parse_args()

    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
    drifted = []
    for slug in SLUGS:
        snapshot = fetch(slug)
        path = SCHEMA_DIR / f"{slug}.json"
        rendered = json.dumps(snapshot, indent=2, sort_keys=True) + "\n"
        if args.check:
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            existing_body = json.loads(existing) if existing else {}
            if {k: existing_body.get(k) for k in ("input_schema", "output_schema")} != {
                k: snapshot[k] for k in ("input_schema", "output_schema")
            }:
                drifted.append(slug)
            continue
        path.write_text(rendered, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}")

    if args.check:
        if drifted:
            print("Schema drift detected: " + ", ".join(drifted))
            return 1
        print("No drift.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
