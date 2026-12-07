"""The Python and TypeScript avatar types must list the same events."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

from server.schemas.avatar import AgentEvent, AgentEventType

TYPES_TS = (Path(__file__).resolve().parents[2] / "web" / "lib" / "avatar" / "types.ts").read_text(encoding="utf-8")


def ts_union(name: str) -> list:
    match = re.search(rf"export type {name} =([^;]+);", TYPES_TS)
    assert match, f"{name} not found in web/lib/avatar/types.ts"
    return re.findall(r"'([a-z_]+)'", match.group(1))


def ts_interface_fields(name: str) -> dict:
    match = re.search(rf"export interface {name} \{{(.*?)\n\}}", TYPES_TS, re.S)
    assert match, f"{name} not found in web/lib/avatar/types.ts"
    body = match.group(1)
    body = re.sub(r"//[^\n]*", "", body)
    return {m.group(1): m.group(2) == "?" for m in re.finditer(r"(\w+)(\??):", body)}


def test_event_types_match_the_typescript_union():
    assert ts_union("AgentEventType") == list(get_args(AgentEventType))


def test_event_fields_match_the_typescript_interface():
    python = {name: not field.is_required() for name, field in AgentEvent.model_fields.items()}
    assert ts_interface_fields("AgentEvent") == python


def test_the_avatar_poses_are_the_seven_the_brief_names():
    assert ts_union("AvatarState") == ["idle", "thinking", "searching", "reading", "writing", "success", "error"]
