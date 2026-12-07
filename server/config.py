"""Simplified configuration management."""

import os
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field


def _load_env_file() -> None:
    """Load .env from root directory if present."""
    env_path = Path(__file__).parent.parent / ".env"
    if not env_path.is_file():
        return
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, value = stripped.split("=", 1)
                key, value = key.strip(), value.strip().strip("'\"")
                if key and value and key not in os.environ:
                    os.environ[key] = value
    except Exception:
        pass


_load_env_file()


DEFAULT_APP_NAME = "OpenPoke Server"
DEFAULT_APP_VERSION = "0.3.0"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"  # what OpenPoke runs on by default; each role can be overridden by env (see Settings)
PROD_MODEL = "anthropic/claude-sonnet-5.5"  # the fixed LLM-judge model for benchmarks; not a Settings default


def data_dir() -> Path:
    """Directory for all on-disk state; OPENPOKE_DATA_DIR relocates it (benchmarks use a temp dir)."""
    override = os.getenv("OPENPOKE_DATA_DIR", "").strip()
    return Path(override) if override else Path(__file__).parent / "data"


def _env_int(name: str, fallback: int) -> int:
    try:
        return int(os.getenv(name, str(fallback)))
    except (TypeError, ValueError):
        return fallback


class Settings(BaseModel):
    """Application settings with lightweight env fallbacks."""

    # App metadata
    app_name: str = Field(default=DEFAULT_APP_NAME)
    app_version: str = Field(default=DEFAULT_APP_VERSION)

    # Server runtime
    server_host: str = Field(default=os.getenv("OPENPOKE_HOST", "0.0.0.0"))
    server_port: int = Field(default=_env_int("OPENPOKE_PORT", 8001))

    # LLM model selection
    interaction_agent_model: str = Field(default=os.getenv("OPENPOKE_INTERACTION_AGENT_MODEL", DEFAULT_MODEL))
    execution_agent_model: str = Field(default=os.getenv("OPENPOKE_EXECUTION_AGENT_MODEL", DEFAULT_MODEL))
    execution_agent_search_model: str = Field(default=os.getenv("OPENPOKE_EXECUTION_AGENT_SEARCH_MODEL", DEFAULT_MODEL))
    summarizer_model: str = Field(default=os.getenv("OPENPOKE_SUMMARIZER_MODEL", DEFAULT_MODEL))
    email_classifier_model: str = Field(default=os.getenv("OPENPOKE_EMAIL_CLASSIFIER_MODEL", DEFAULT_MODEL))

    # Credentials / integrations
    openrouter_api_key: Optional[str] = Field(default=os.getenv("OPENROUTER_API_KEY"))
    composio_gmail_auth_config_id: Optional[str] = Field(default=os.getenv("COMPOSIO_GMAIL_AUTH_CONFIG_ID"))
    composio_api_key: Optional[str] = Field(default=os.getenv("COMPOSIO_API_KEY"))

    # Gmail backend from the environment: "composio" (real Gmail) or "mock" (local Gmail clone in
    # server/services/mocked_gmail). Only the startup default: the live choice is made in the Settings
    # modal and read through `gmail_is_mock` / services.runtime_settings (stored value, else this env).
    gmail_backend: str = Field(default=os.getenv("OPENPOKE_GMAIL_BACKEND", "composio").strip().lower())
    mock_gmail_user_email: str = Field(default=os.getenv("MOCK_GMAIL_USER_EMAIL", "me@openpoke.test"))
    mock_gmail_user_name: str = Field(default=os.getenv("MOCK_GMAIL_USER_NAME", "OpenPoke Tester"))
    # JSON file the mock inbox persists to; set to "memory" to keep it in memory only.
    mock_gmail_state_path: str = Field(
        default=os.getenv("MOCK_GMAIL_STATE_PATH", str(data_dir() / "mock_gmail.json"))
    )
    mock_gmail_auto_connect: bool = Field(default=os.getenv("MOCK_GMAIL_AUTO_CONNECT", "1") != "0")
    mock_gmail_strict: bool = Field(default=os.getenv("MOCK_GMAIL_STRICT", "0") == "1")
    # Seed to load into an empty mock inbox: "demo" or "none".
    mock_gmail_seed: str = Field(default=os.getenv("MOCK_GMAIL_SEED", "demo").strip().lower())
    mock_gmail_public_url: Optional[str] = Field(default=os.getenv("MOCK_GMAIL_PUBLIC_URL"))

    # Avatar: OPENPOKE_AVATAR_MOCK=1 streams a scripted demo of background work, for developing the UI
    # without running any agent.
    avatar_mock: bool = Field(default=os.getenv("OPENPOKE_AVATAR_MOCK", "0") == "1")

    # HTTP behaviour
    cors_allow_origins_raw: str = Field(default=os.getenv("OPENPOKE_CORS_ALLOW_ORIGINS", "*"))
    enable_docs: bool = Field(default=os.getenv("OPENPOKE_ENABLE_DOCS", "1") != "0")
    docs_url: Optional[str] = Field(default=os.getenv("OPENPOKE_DOCS_URL", "/docs"))

    # Summarisation controls
    conversation_summary_threshold: int = Field(default=_env_int("OPENPOKE_SUMMARY_THRESHOLD", 100))
    conversation_summary_tail_size: int = Field(default=10)

    @property
    def cors_allow_origins(self) -> List[str]:
        """Parse CORS origins from comma-separated string."""
        if self.cors_allow_origins_raw.strip() in {"", "*"}:
            return ["*"]
        return [origin.strip() for origin in self.cors_allow_origins_raw.split(",") if origin.strip()]

    @property
    def resolved_docs_url(self) -> Optional[str]:
        """Return documentation URL when docs are enabled."""
        return (self.docs_url or "/docs") if self.enable_docs else None

    @property
    def gmail_is_mock(self) -> bool:
        """True when Gmail calls go to the local mock inbox instead of Composio.

        Reads the runtime store on every access (stored value, else OPENPOKE_GMAIL_BACKEND, else
        "composio") rather than this instance's cached copy of the env, so the Settings modal can
        switch backends without a restart.
        """
        from .services.runtime_settings import get_gmail_backend

        return get_gmail_backend() == "mock"

    @property
    def summarization_enabled(self) -> bool:
        """Flag indicating conversation summarisation is active."""
        return self.conversation_summary_threshold > 0


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
