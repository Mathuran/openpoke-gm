from __future__ import annotations

from typing import List

from pydantic import BaseModel


class HealthResponse(BaseModel):
    ok: bool
    service: str
    version: str


class RootResponse(BaseModel):
    status: str
    service: str
    version: str
    endpoints: List[str]


class SetTimezoneRequest(BaseModel):
    timezone: str


class SetTimezoneResponse(BaseModel):
    ok: bool = True
    timezone: str


class AgentModeResponse(BaseModel):
    ok: bool = True
    mode: str  # "new" or "legacy": what the next turn will run
    source: str  # "settings" (chosen in the app), "env" (OPENPOKE_AGENT_MODE), "default" or "forced"
    options: List[str]


class SetAgentModeRequest(BaseModel):
    mode: str
