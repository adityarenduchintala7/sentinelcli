"""Small shared helpers: text, time, paths and output clean-up."""

from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path

ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def shorten(text: str, limit: int, ellipsis: str = "…") -> str:
    """Trim text to fit exactly ``limit`` cells (all glyphs used are narrow)."""
    if limit <= 0:
        return ""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    if limit <= len(ellipsis):
        return text[:limit]
    return text[: limit - len(ellipsis)] + ellipsis


def pad(text: str, width: int) -> str:
    return shorten(text, width).ljust(width)


def plural(n: int, one: str, many: str | None = None) -> str:
    return one if n == 1 else (many if many is not None else one + "s")


def age_days(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    days = seconds / 86400
    if days < 1 / 24:
        return "just now"
    if days < 1:
        return f"{int(days * 24)}h ago"
    if days < 60:
        return f"{int(days)}d ago"
    return f"{int(days / 30)}mo ago"


def sanitize_output(line: str) -> str:
    """Make a child-process line safe and readable in the log view."""
    line = ANSI_RE.sub("", line)
    if "\r" in line:
        # apt's progress meter rewrites one line with CR; keep the latest state.
        line = line.rsplit("\r", 1)[-1]
    line = CONTROL_RE.sub("", line).replace("\t", "    ")
    return line.rstrip()


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    path = Path(base) / "sentinelcli"
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path
    except OSError:
        fallback = Path(tempfile.gettempdir()) / f"sentinelcli-{os.getuid()}"
        fallback.mkdir(parents=True, exist_ok=True, mode=0o700)
        return fallback


def new_log_path(prefix: str = "install") -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    logs = state_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = logs / f"{prefix}-{stamp}.log"
    # A collision is possible if two runs start in the same second.
    n = 2
    while path.exists():
        path = logs / f"{prefix}-{stamp}-{n}.log"
        n += 1
    return path


def command_line(argv: list[str]) -> str:
    import shlex
    return " ".join(shlex.quote(part) for part in argv)
