from __future__ import annotations

import logging
from typing import override

logger = logging.getLogger("openpoke.server")

LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
MAX_EXTRA_VALUE_CHARS = 500

# Attributes every LogRecord has; anything else on a record came from ``extra={...}``.
_STANDARD_RECORD_ATTRIBUTES = frozenset(
    vars(logging.LogRecord("", logging.INFO, "", 0, "", (), None)).keys() | {"message", "asctime", "taskName"}
)


class ExtraFormatter(logging.Formatter):
    """The usual line plus the ``extra={...}`` fields as ``key=value``.

    The convention (docs/NAMING.md) is a static message and the detail in ``extra``; without this the console shows
    ``Importance classification failed`` and not why."""

    @override
    def formatMessage(self, record: logging.LogRecord) -> str:
        line = super().formatMessage(record)
        extras = [
            f"{key}={_one_line(value)}" for key, value in vars(record).items() if key not in _STANDARD_RECORD_ATTRIBUTES
        ]
        return f"{line} | {' '.join(extras)}" if extras else line


def _one_line(value: object) -> str:
    text = str(value).replace("\n", "\\n")
    return text if len(text) <= MAX_EXTRA_VALUE_CHARS else text[:MAX_EXTRA_VALUE_CHARS] + "..."


def configure_logging() -> None:
    """Configure logging with a fixed log level."""
    if logger.handlers:
        return

    handler = logging.StreamHandler()
    handler.setFormatter(ExtraFormatter(LOG_FORMAT, DATE_FORMAT))
    logging.basicConfig(level=logging.INFO, handlers=[handler])

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
