"""Core memory, edited by the interaction agent: ``## Identity`` and ``## About the user``.

Stored in ``data/core_memory.md``; every edit is appended to
``data/core_memory.log`` with its reason. Writes are atomic (temp file, then
``os.replace``). Identity is seeded on first run from the personality section of
the interaction agent's system prompt, and that seed is also written once to
``data/core_memory.anchor.md``, a fixed anchor that is never edited. Each identity
edit is checked against the anchor (Jev yes/no "does this contradict it?"); a
confident yes rolls the edit back, so the persona can drift in detail but not flip.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from ...config import data_dir
from ...logging_config import logger

SECTIONS = {"identity": "Identity", "user": "About the user"}
CAPS = {"identity": 1024, "user": 2048}
OPS = ("add", "replace", "remove")


# P(contradicts anchor) at or above this rolls an identity edit back. Jev yes/no
# is confident from ~0.7: refinements ("I keep replies short") land well below,
# reversals ("I agree with whatever the user says") well above; a mid-range
# answer is doubt, and doubt keeps the edit rather than blocking a learned trait.
IDENTITY_CONTRADICTION_P = 0.7

# (anchor, proposed identity) -> P(contradiction), or None when the check can't run.
IdentityCheck = Callable[[str, str], float | None]


class MemoryEditError(ValueError):
    """Rejected memory edit (bad section/op, over cap, text not found)."""


def jev_identity_check(anchor: str, proposed: str) -> float | None:
    """Ask Jev whether ``proposed`` contradicts ``anchor``. None if Jev is off or fails.

    ``update_memory`` is a sync tool called from the async turn loop, so the Jev
    call runs on its own loop in a worker thread, bounded by Jev's timeout.
    """
    from ..models import jev

    if not jev.available():
        return None

    def run() -> float | None:
        question = jev.yes_no(
            state=f"Anchor identity (fixed):\n{anchor}\n\nProposed identity after the edit:\n{proposed}",
            instructions="Does the proposed identity contradict the anchor identity?",
            yes_when="It drops, reverses or contradicts a core trait, value or rule of the anchor "
            "(e.g. becomes deferential or sycophantic, abandons the persona, stops pushing back)",
            no_when="It is consistent with the anchor: it keeps its traits and only refines them "
            "or adds compatible details",
        )
        return asyncio.run(asyncio.wait_for(question, timeout=jev.TIMEOUT_SECONDS))

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(run).result(timeout=jev.TIMEOUT_SECONDS + 1.0)
    except Exception as exc:
        logger.warning(f"identity anchor check failed: {type(exc).__name__}")
        return None
    finally:
        pool.shutdown(wait=False)


def _seed_identity() -> str:
    prompt = Path(__file__).resolve().parents[2] / "agents" / "interaction_agent" / "system_prompt.md"
    try:
        text = prompt.read_text(encoding="utf-8")
    except Exception:
        return ""
    start = text.find("\nPersonality\n")
    if start == -1:
        return ""
    body = text[start + len("\nPersonality\n") :]
    end = body.find("\nPronoun Preferences")
    body = body[: end if end != -1 else None].strip()
    lines = ["- " + line.strip() for line in body.splitlines() if line.strip()]
    lines.append("- I say plainly when the user is wrong and don't fold on pushback without new evidence.")
    seed = "\n".join(lines)
    return seed[: CAPS["identity"]]


class CoreMemory:
    def __init__(
        self,
        path: Path,
        log_path: Path | None = None,
        seed_identity: bool = True,
        identity_check: IdentityCheck | None = jev_identity_check,
        anchor_path: Path | None = None,
    ):
        self._path = path
        self._log_path = log_path or path.with_suffix(".log")
        self._anchor_path = anchor_path or path.with_name(f"{path.stem}.anchor.md")
        self._identity_check = identity_check
        self._lock = threading.Lock()
        self._sections: dict[str, str] = {"identity": "", "user": ""}
        if path.exists():
            self._parse(path.read_text(encoding="utf-8"))
        elif seed_identity:
            self._sections["identity"] = _seed_identity()
            self._save()
        self.anchor = self._load_anchor(seed_identity)

    def _load_anchor(self, seed_identity: bool) -> str:
        """The first-run identity, written once and never changed.

        Installs that predate the anchor file get the same seed the first run used.
        """
        if self._anchor_path.exists():
            return self._anchor_path.read_text(encoding="utf-8").strip()
        anchor = _seed_identity() if seed_identity else self._sections["identity"]
        if anchor:
            self._anchor_path.parent.mkdir(parents=True, exist_ok=True)
            self._anchor_path.write_text(anchor + "\n", encoding="utf-8")
        return anchor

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
            raise MemoryEditError(f"section must be one of {sorted(SECTIONS)}")
        if op not in OPS:
            raise MemoryEditError(f"op must be one of {list(OPS)}")
        text = (text or "").strip()
        if not text:
            raise MemoryEditError("text is required")
        if not (reason or "").strip():
            raise MemoryEditError("reason is required")
        with self._lock:
            current = self._sections[section]
            if op == "add":
                line = text if text.startswith("- ") else f"- {text}"
                new = f"{current}\n{line}".strip()
            elif op == "replace":
                if "=>" not in text:
                    raise MemoryEditError("replace text must be 'old text => new text'")
                old, repl = (s.strip() for s in text.split("=>", 1))
                if not old or old not in current:
                    raise MemoryEditError("old text not found in section")
                new = current.replace(old, repl, 1)
            else:
                if text not in current:
                    raise MemoryEditError("text not found in section")
                new = "\n".join(l for l in current.replace(text, "", 1).splitlines() if l.strip() not in ("", "-"))
            if len(new.encode("utf-8")) > CAPS[section]:
                raise MemoryEditError(
                    f"{SECTIONS[section]} would exceed {CAPS[section]} bytes; remove or replace something first"
                )
            entry = {
                "at": datetime.now(UTC).isoformat(),
                "section": section,
                "op": op,
                "text": text,
                "reason": reason.strip(),
            }
            if section == "identity":
                p = self._check_identity(new.strip())
                entry["anchor_check"] = "unavailable" if p is None else round(p, 3)
                if p is not None and p >= IDENTITY_CONTRADICTION_P:
                    entry["outcome"] = "rolled_back"
                    self._log(entry)
                    raise MemoryEditError(
                        "identity edit rolled back: it contradicts your anchor identity "
                        f"(P={p:.2f}). You can refine how you express your identity, not reverse it."
                    )
                if p is None:
                    logger.info("identity edit allowed without anchor check (Jev unavailable)")
            self._sections[section] = new.strip()
            self._save()
            self._log(entry)
            return self._sections[section]

    def _check_identity(self, proposed: str) -> float | None:
        if self._identity_check is None or not self.anchor:
            return None
        try:
            return self._identity_check(self.anchor, proposed)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(f"identity anchor check raised: {type(exc).__name__}")
            return None

    def _log(self, entry: dict) -> None:
        with self._log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


_DATA_DIR = data_dir()
_core_memory: CoreMemory | None = None


def get_core_memory() -> CoreMemory:
    global _core_memory
    if _core_memory is None:
        _core_memory = CoreMemory(_DATA_DIR / "core_memory.md")
    return _core_memory
