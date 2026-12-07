"""Small ANSI styling helpers for interactive installer output."""
from __future__ import annotations

import getpass
import os
import sys
from collections.abc import TextIO

GREEN = "32"
RED = "31"


def _supports_color(stream: TextIO) -> bool:
    return stream.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM", "") != "dumb"


def paint(value: str, color: str, *, stream: TextIO | None = None) -> str:
    """Return colored text only when the target terminal supports ANSI colors."""
    target = stream or sys.stdout
    if not _supports_color(target):
        return value
    return f"\033[{color}m{value}\033[0m"


def ask(prompt: str = "") -> str:
    """Read visible input with a green prompt."""
    return input(paint(prompt, GREEN))


def ask_secret(prompt: str = "") -> str:
    """Read hidden input with a green prompt."""
    return getpass.getpass(paint(prompt, GREEN), stream=sys.stderr)


def success(message: str, *, file: TextIO | None = None) -> None:
    target = file or sys.stdout
    print(paint(message, GREEN, stream=target), file=target)


def warning(message: str, *, file: TextIO | None = None) -> None:
    target = file or sys.stdout
    print(paint(message, RED, stream=target), file=target)


def error(message: str, *, file: TextIO | None = None) -> None:
    target = file or sys.stderr
    print(paint(message, RED, stream=target), file=target)
