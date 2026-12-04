"""Compatibility shim: the old name-only roster, now backed by the agent directory."""

from .directory import AgentDirectory, get_agent_directory


class AgentRoster:
    """Old roster API kept for callers outside the directory session's files."""

    def __init__(self, directory: AgentDirectory | None = None):
        self._directory = directory

    @property
    def directory(self) -> AgentDirectory:
        return self._directory or get_agent_directory()

    def load(self) -> None:  # in-memory index is always current
        return None

    def add_agent(self, agent_name: str) -> None:
        if self.directory.get(agent_name) is None:
            self.directory.touch_request(agent_name, "")

    def get_agents(self) -> list[str]:
        return self.directory.names()

    def clear(self) -> None:
        self.directory.clear()


_agent_roster = AgentRoster()


def get_agent_roster() -> AgentRoster:
    return _agent_roster
