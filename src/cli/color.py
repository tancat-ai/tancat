"""ANSI colour helpers for the CLI.

Wraps text in ANSI colour codes when stdout is a terminal;
falls back to plain text when piped or redirected.
"""

from __future__ import annotations

import os

#: One palette for the interactive CLI. Ordinary text is green; colour is
#: reserved for meaning: red errors, amber warnings, bright green selection.
GREEN = "32"
BRIGHT_GREEN = "1;32"
RED = "31"
AMBER = "33"
CYAN = "36"
BOLD = "1"
INVERSE_GREEN = "7;32"
DIM_GREEN = "2;32"
PHOSPHOR = "100"


def _c(text: str, code: str) -> str:
    """Wrap *text* in an ANSI colour code when stdout is a terminal."""
    try:
        if os.isatty(1):
            return f"\033[{code}m{text}\033[0m"
    except Exception:
        pass
    return text


def cyan(text: str) -> str:
    return _c(text, CYAN)


def green(text: str) -> str:
    return _c(text, GREEN)


def red(text: str) -> str:
    return _c(text, RED)


def yellow(text: str) -> str:
    return _c(text, AMBER)


def bold(text: str) -> str:
    return _c(text, BOLD)


# ── Semantic palette for the interactive menu ────────────────────────────


def text(value: str) -> str:
    """Ordinary interactive text: the same green as the menu chrome."""
    return _c(value, GREEN)


def selected(value: str) -> str:
    """The highlighted menu item: brighter green, not a different hue."""
    return _c(value, BRIGHT_GREEN)


def cursor(value: str) -> str:
    """The '>' selection cursor: inverse green."""
    return _c(value, INVERSE_GREEN)


def error(value: str) -> str:
    """A failure: red."""
    return _c(value, RED)


def warning(value: str) -> str:
    """A warning: amber."""
    return _c(value, AMBER)


def print_text(message: str) -> None:
    """Print one ordinary interactive line in the palette's green."""
    print(text(message))


# ── Retro (CHOICE-style) phosphor colours ──────────────────────────────────


def phosphor_green(text: str) -> str:
    """Legacy bright ANSI 100 accent, used by the run-results output; the menu uses selected()."""
    return _c(text, PHOSPHOR)


def dim_green(text: str) -> str:
    """Legacy dim green, used by the run-results output; the menu does not use dim text."""
    return _c(text, DIM_GREEN)


def inverse_green(text: str) -> str:
    """Inverse green for existing callers; the menu uses cursor()."""
    return _c(text, INVERSE_GREEN)


def phosphor_reset() -> str:
    """ANSI reset code as a standalone string. Useful for mid-line colour changes."""
    return "\033[0m"
