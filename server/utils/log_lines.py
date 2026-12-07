"""Reading the append-only log files back (conversation, working memory, execution agents)."""

from __future__ import annotations


def split_log_lines(text: str) -> list[str]:
    """One entry per physical line, split on ``\\n`` only.

    The writers fold ``\\r\\n``, ``\\r`` and ``\\n`` inside an entry into the two characters backslash-n and write every
    other character as it is. ``str.splitlines()`` would also cut an entry at form feed, vertical tab, NEL, U+2028 and
    the FS/GS/RS controls (text pasted from a PDF or a web page), and the two halves would not parse: the entry would
    vanish from the history."""

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


__all__ = ["split_log_lines"]
