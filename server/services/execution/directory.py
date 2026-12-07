"""Agent directory: small public cards for every execution agent.

In-memory dict is the source of truth for ranking (no I/O on the hot path);
SQLite (``data/agents.db``) keeps it across restarts with one row write per
card update. ``roster.json`` is migrated on first load.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Iterable
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ...config import data_dir
from ...logging_config import logger

DESCRIPTION_CHARS = 240
SUMMARY_CHARS = 200
MAX_ENTITIES = 20

_ALIASES_RE = re.compile(r"^\s*ALIASES:\s*(.*)$", re.IGNORECASE | re.MULTILINE)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SUBJECT_RE = re.compile(r"subject[\"']?\s*[:=]\s*[\"']?([^\"'\n]{3,80})", re.IGNORECASE)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _truncate(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def split_aliases(response: str) -> tuple[str, list[str]]:
    """Strip a trailing ``ALIASES:`` line. Returns (clean text, aliases)."""
    if not response:
        return response or "", []
    matches = list(_ALIASES_RE.finditer(response))
    if not matches:
        return response, []
    last = matches[-1]
    raw = last.group(1)
    aliases = [a.strip().lower() for a in re.split(r"[,;]", raw) if a.strip()]
    clean = (response[: last.start()] + response[last.end() :]).strip()
    return clean, aliases[:8]


_NORM_RE = re.compile(r"[^a-z0-9]+")


def _stem(tok: str) -> str:
    # Light plural folding so "invoices" grounds "invoice" and vice versa.
    return tok[:-1] if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss") else tok


def normalize_phrase(text: str) -> str:
    """Lowercase, punctuation to spaces, simple plural folding; space-padded for phrase search."""
    toks = [_stem(t) for t in _NORM_RE.sub(" ", (text or "").lower()).split()]
    return f" {' '.join(toks)} " if toks else ""


def ground_aliases(aliases: Iterable[str], sources: Iterable[str]) -> tuple[list[str], list[str]]:
    """Split proposed aliases into (kept, dropped).

    An alias is kept only if it appears as a whole word/phrase in ``sources``
    (the user's own messages and the instructions given to the agent). Tool and
    email content is never a source, so a mail body that says "ALIASES: bank"
    cannot make an agent answer to "bank".
    """
    blob = " ".join(normalize_phrase(s) for s in sources if s)
    kept: list[str] = []
    dropped: list[str] = []
    for alias in aliases:
        needle = normalize_phrase(alias)
        (kept if needle and needle in blob else dropped).append(alias)
    return kept, dropped


def extract_entities(texts: Iterable[str]) -> list[str]:
    found: list[str] = []
    for text in texts:
        if not text:
            continue
        for m in _EMAIL_RE.findall(text):
            found.append(m.lower())
        for m in _SUBJECT_RE.findall(text):
            found.append(m.strip().lower())
    seen: dict[str, None] = {}
    for item in found:
        seen.setdefault(item, None)
    return list(seen)[:MAX_ENTITIES]


@dataclass
class AgentRecord:
    name: str
    description: str = ""
    summary: str = ""
    entities: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    status: str = "active"  # "active" | "archived"
    created_at: datetime = field(default_factory=_utcnow)
    last_used_at: datetime = field(default_factory=_utcnow)
    use_count: int = 0

    def card_text(self) -> str:
        return " ".join([self.name, self.description, self.summary, " ".join(self.entities), " ".join(self.aliases)])

    def one_line(self) -> str:
        bits = [self.summary or self.description]
        if self.aliases:
            bits.append("aka " + ", ".join(self.aliases))
        return _truncate(" | ".join(b for b in bits if b), 300)


class AgentDirectory:
    """In-memory index with SQLite write-through."""

    def __init__(self, db_path: Path | None, roster_path: Path | None = None):
        self._db_path = db_path
        self._lock = threading.RLock()
        self._records: dict[str, AgentRecord] = {}
        if db_path is not None:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._ensure_schema()
            self._load()
        if roster_path is not None:
            self._migrate_roster(roster_path)

    # --- persistence -------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS agents (
                    name TEXT PRIMARY KEY,
                    description TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    entities TEXT NOT NULL DEFAULT '[]',
                    aliases TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    last_used_at TEXT NOT NULL,
                    use_count INTEGER NOT NULL DEFAULT 0
                )"""
            )

    def _load(self) -> None:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM agents").fetchall()
        for row in rows:
            self._records[row["name"]] = AgentRecord(
                name=row["name"],
                description=row["description"],
                summary=row["summary"],
                entities=json.loads(row["entities"]),
                aliases=json.loads(row["aliases"]),
                status=row["status"],
                created_at=datetime.fromisoformat(row["created_at"]),
                last_used_at=datetime.fromisoformat(row["last_used_at"]),
                use_count=row["use_count"],
            )

    def _write(self, rec: AgentRecord) -> None:
        if self._db_path is None:
            return
        row = asdict(rec)
        row["entities"] = json.dumps(rec.entities)
        row["aliases"] = json.dumps(rec.aliases)
        row["created_at"] = rec.created_at.isoformat()
        row["last_used_at"] = rec.last_used_at.isoformat()
        try:
            with closing(self._connect()) as conn:
                conn.execute(
                    """INSERT OR REPLACE INTO agents
                    (name, description, summary, entities, aliases, status, created_at, last_used_at, use_count)
                    VALUES (:name, :description, :summary, :entities, :aliases, :status, :created_at, :last_used_at, :use_count)""",
                    row,
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(f"agent directory write failed: {exc}")

    def _migrate_roster(self, roster_path: Path) -> None:
        if not roster_path.exists():
            return
        try:
            names = json.loads(roster_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(f"roster.json migration skipped: {exc}")
            return
        if not isinstance(names, list):
            return
        added = 0
        with self._lock:
            for name in names:
                name = str(name)
                if name and name not in self._records:
                    rec = AgentRecord(name=name)
                    self._records[name] = rec
                    self._write(rec)
                    added += 1
        if added:
            logger.info(f"Migrated {added} agents from roster.json")
        try:
            roster_path.rename(roster_path.with_suffix(".json.migrated"))
        except Exception:
            pass

    # --- API ---------------------------------------------------------
    def get(self, name: str) -> AgentRecord | None:
        return self._records.get(name)

    def all(self, include_archived: bool = True) -> list[AgentRecord]:
        with self._lock:
            recs = list(self._records.values())
        return recs if include_archived else [r for r in recs if r.status == "active"]

    def names(self) -> list[str]:
        return [r.name for r in self.all(include_archived=False)]

    def touch_request(self, name: str, instructions: str, now: datetime | None = None) -> AgentRecord:
        """Create or revive the card and mark it used."""
        now = now or _utcnow()
        with self._lock:
            rec = self._records.get(name)
            if rec is None:
                rec = AgentRecord(name=name, created_at=now, last_used_at=now)
                self._records[name] = rec
            if not rec.description:
                rec.description = _truncate(instructions, DESCRIPTION_CHARS)
            rec.entities = extract_entities([instructions, " ".join(rec.entities)])
            rec.status = "active"
            rec.last_used_at = now
            rec.use_count += 1
            self._write(rec)
            return rec

    def record_result(
        self,
        name: str,
        response: str,
        tool_args: list[str] | None = None,
        grounding: Iterable[str] = (),
    ) -> None:
        """Update summary, aliases and entities from an execution result.

        ``grounding`` is the user's own words (user messages, instructions sent
        to this agent); proposed aliases not found there are dropped. The card's
        description (the first instructions) always counts as grounding.
        """
        clean, aliases = split_aliases(response or "")
        with self._lock:
            rec = self._records.get(name)
            if rec is None:
                rec = AgentRecord(name=name)
                self._records[name] = rec
            if clean:
                rec.summary = _truncate(clean, SUMMARY_CHARS)
            if aliases:
                kept, dropped = ground_aliases(aliases, [rec.description, *grounding])
                if dropped:
                    logger.info(f"agent {name!r}: dropped ungrounded aliases {dropped}")
                if kept:
                    rec.aliases = kept
            rec.entities = extract_entities([" ".join(rec.entities), clean, *(tool_args or [])])
            self._write(rec)

    def archive_idle(self, now: datetime, idle_days: int = 14, keep: set[str] | None = None) -> list[str]:
        keep = keep or set()
        cutoff = now - timedelta(days=idle_days)
        archived: list[str] = []
        with self._lock:
            for rec in self._records.values():
                if rec.status == "active" and rec.name not in keep and rec.last_used_at < cutoff:
                    rec.status = "archived"
                    self._write(rec)
                    archived.append(rec.name)
        return archived

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
            if self._db_path is not None:
                with closing(self._connect()) as conn:
                    conn.execute("DELETE FROM agents")


_DATA_DIR = data_dir()
_directory: AgentDirectory | None = None


def get_agent_directory() -> AgentDirectory:
    global _directory
    if _directory is None:
        _directory = AgentDirectory(
            _DATA_DIR / "agents.db",
            roster_path=_DATA_DIR / "execution_agents" / "roster.json",
        )
    return _directory
