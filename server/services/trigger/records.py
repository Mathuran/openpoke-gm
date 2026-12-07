from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class TriggerRecord(BaseModel):
    """Serialized trigger representation returned to callers."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    agent_name: str
    payload: str
    start_time: str | None = None
    next_fire_at: str | None = None
    recurrence_rule: str | None = None
    timezone: str | None = None
    status: str
    last_error: str | None = None
    failure_count: int = 0
    created_at: str
    updated_at: str


__all__ = ["TriggerRecord"]
