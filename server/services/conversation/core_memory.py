"""Talker-edited core memory: ``## Identity`` and ``## About the user``.

Stored in ``data/core_memory.md``; every edit is appended to
``data/core_memory.log`` with its reason. Writes are atomic (temp file, then
``os.replace``). Identity is seeded on first run from the personality section of
the interaction agent's system prompt.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

SECTIONS = {"identity": "Identity", "user": "About the user"}
CAPS = {"identity": 1024, "user": 2048}
OPS = ("add", "replace", "remove")


class MemoryError(ValueError):
    """Rejected memory edit (bad section/op, over cap, text not found)."""


def _seed_identity() -> str:
    prompt = Path(__file__).resolve().parents[2] / "agents" / "interaction_agent" / "system_prompt.md"
    try:
        text = prompt.read_text(encoding="utf-8")
    except Exception:
        return ""
    start = text.find("\nPersonality\n")
    if start == -1:
        return ""
    body = text[start + len("\nPersonality\n"):]
    end = body.find("\nPronoun Preferences")
    body = body[:end if end != -1 else None].strip()
    lines = ["- " + line.strip() for line in body.splitlines() if line.strip()]
    lines.append("- I say plainly when the user is wrong and don't fold on pushback without new evidence.")
    seed = "\n".join(lines)
    return seed[: CAPS["identity"]]


class CoreMemory:
    def __init__(self, path: Path, log_path: Optional[Path] = None, seed_identity: bool = True):
        self._path = path
        self._log_path = log_path or path.with_suffix(".log")
        self._lock = threading.Lock()
        self._sections: dict[str, str] = {"identity": "", "user": ""}
        if path.exists():
            self._parse(path.read_text(encoding="utf-8"))
        elif seed_identity:
            self._sections["identity"] = _seed_identity()
            self._save()

    def _parse(self, text: str) -> None:
        for key, title in SECTIONS.items():
            m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
            self._sections[key] = m.group(1).strip() if m else ""

    def render(self) -> str:
        parts = []
        for key, title in SECTIONS.items():
            parts.append(f"## {title}\n{self._sections[key] or '(empty)'}")
        return "\n\n".join(parts)

    def get(self, section: str) -> str:
        return self._sections[section]

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".core_memory.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(self.render() + "\n")
            os.replace(tmp, self._path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def update(self, section: str, op: str, text: str, reason: str) -> str:
        """Apply one edit. ``replace`` takes ``old => new``; ``remove`` takes the text to drop."""
        if section not in SECTIONS:
            raise MemoryError(f"section must be one of {sorted(SECTIONS)}")
        if op not in OPS:
            raise MemoryError(f"op must be one of {list(OPS)}")
        text = (text or "").strip()
        if not text:
            raise MemoryError("text is required")
        if not (reason or "").strip():
            raise MemoryError("reason is required")
        with self._lock:
            current = self._sections[section]
            if op == "add":
                line = text if text.startswith("- ") else f"- {text}"
                new = f"{current}\n{line}".strip()
            elif op == "replace":
                if "=>" not in text:
                    raise MemoryError("replace text must be 'old text => new text'")
                old, repl = (s.strip() for s in text.split("=>", 1))
                if not old or old not in current:
                    raise MemoryError("old text not found in section")
                new = current.replace(old, repl, 1)
            else:
                if text not in current:
                    raise MemoryError("text not found in section")
                new = "\n".join(l for l in current.replace(text, "", 1).splitlines() if l.strip() not in ("", "-"))
            if len(new.encode("utf-8")) > CAPS[section]:
                raise MemoryError(
                    f"{SECTIONS[section]} would exceed {CAPS[section]} bytes; remove or replace something first"
                )
            self._sections[section] = new.strip()
            self._save()
            entry = {
                "at": datetime.now(timezone.utc).isoformat(),
                "section": section,
                "op": op,
                "text": text,
                "reason": reason.strip(),
            }
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
            return self._sections[section]


_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
_core_memory: Optional[CoreMemory] = None


def get_core_memory() -> CoreMemory:
    global _core_memory
    if _core_memory is None:
        _core_memory = CoreMemory(_DATA_DIR / "core_memory.md")
    return _core_memory
