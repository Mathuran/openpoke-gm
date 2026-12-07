"""Start-up migrations: data written under an earlier name is moved to its current name (docs/NAMING.md, section C).

This module and ``wire.py`` are the only places that spell the old names. A migration is idempotent and never deletes
user data: a file is renamed, never copied over another one, and a column is renamed in place.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .logging_config import logger

# current name -> the name it had before the wire rename, relative to the data directory
LEGACY_DATA_FILES = {
    "conversation/conversation.log": "conversation/poke_conversation.log",
    "conversation/working_memory.log": "conversation/poke_working_memory.log",
}

TRIGGERS_SCHEMA_VERSION = 2  # 1: ``next_trigger`` became ``next_fire_at``; 2: ``failure_count`` was added


def data_file(data_dir: Path, name: str) -> Path:
    """The path of ``name`` under ``data_dir``, after moving a file written under its earlier name to it."""

    legacy = LEGACY_DATA_FILES.get(name)
    return rename_data_file(data_dir / legacy, data_dir / name) if legacy else data_dir / name


def rename_data_file(old: Path, new: Path) -> Path:
    """Move ``old`` to ``new`` when only ``old`` exists; return the path to use.

    If both exist the new one wins and the old one is left alone (it is never merged or overwritten). If the move
    fails, the old file keeps being used, so no history disappears.
    """

    if new.exists() or not old.exists():
        if new.exists() and old.exists():
            logger.warning(
                "old and new data file both exist; using the new one", extra={"old": str(old), "new": str(new)}
            )
        return new
    try:
        old.rename(new)
    except OSError as exc:
        logger.warning("data file rename failed; keeping the old name", extra={"old": str(old), "error": str(exc)})
        return old
    logger.info("renamed data file", extra={"old": str(old), "new": str(new)})
    return new


def migrate_triggers_schema(conn: sqlite3.Connection) -> None:
    """Bring the ``triggers`` table to the current schema, guarded by ``PRAGMA user_version``.

    Raises if the rename fails: the code cannot run against the old column name.
    """

    if conn.execute("PRAGMA user_version").fetchone()[0] >= TRIGGERS_SCHEMA_VERSION:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(triggers)")}
        if "next_trigger" in columns and "next_fire_at" not in columns:
            conn.execute("ALTER TABLE triggers RENAME COLUMN next_trigger TO next_fire_at")  # the index follows
        if "failure_count" not in columns:
            conn.execute("ALTER TABLE triggers ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 0")
        conn.execute(f"PRAGMA user_version = {TRIGGERS_SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
