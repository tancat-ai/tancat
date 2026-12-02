"""CHOICE-inspired retro terminal UI.

Renders green-on-black, box-drawing menus with a selection indicator
reminiscent of the classic CHOICE mainframe menu system.

Cross-platform: uses ANSI escape codes (Win10+, macOS, Linux) and
standard input() for all user interaction. No curses dependency.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from .color import _c, cursor, selected, warning
from .color import text as body

# ── Screen management ──────────────────────────────────────────────────────


def clear_screen() -> None:
    """Clear the terminal and move cursor to 0,0.

    Uses ANSI escape sequences which work on modern Windows (Win10+),
    macOS, and Linux terminals. When stdout is not a TTY (e.g. subprocess
    pipe, CI logging), writes a separator line instead so captured output
    remains readable.
    """
    if sys.stdout.isatty():
        # \033[H = move cursor to home position (0,0)
        # \033[J = clear from cursor to end of screen
        sys.stdout.write("\033[H\033[J")
    else:
        sys.stdout.write("\n" + "=" * _effective_width() + "\n")
    sys.stdout.flush()


def move_cursor(x: int = 0, y: int = 0) -> None:
    """Move cursor to absolute position (column x, row y)."""
    if sys.stdout.isatty():
        sys.stdout.write(f"\033[{y + 1};{x + 1}H")
        sys.stdout.flush()


def hide_cursor() -> None:
    """Hide the terminal cursor for a cleaner retro look."""
    if sys.stdout.isatty():
        sys.stdout.write("\033[?25l")
        sys.stdout.flush()


def show_cursor() -> None:
    """Show the terminal cursor."""
    if sys.stdout.isatty():
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


# ── Box-drawing characters ─────────────────────────────────────────────────


@dataclass
class _BoxChars:
    """Typed namespace for box-drawing characters."""

    corner_tl: str = "┌"
    corner_tr: str = "┐"
    corner_bl: str = "└"
    corner_br: str = "┘"
    h_line: str = "─"
    v_line: str = "│"
    tee_l: str = "┤"
    tee_r: str = "├"
    tee_u: str = "┬"
    tee_d: str = "┴"
    cross: str = "┼"


# Unicode box-drawing set (double-line style — closest to CHOICE aesthetic)
BOX = _BoxChars()


def _box_char(attr: str) -> str:
    """Return a plain box-drawing character for the given attribute name.

    Color is applied at the LINE level (see _color_line) to avoid
    ANSI escape sequences interfering with string length calculations
    and border alignment.
    """
    return getattr(BOX, attr)  # type: ignore[attr-defined]


def _color_line(line: str, bright: bool = False) -> str:
    """Apply green color to an entire line.

    Wrapping the full line in a single ANSI pair avoids per-character
    escape sequences that break border alignment when terminals calculate
    string lengths for padding/truncation.
    """
    return _green(line, bright=bright)


def _visible_len(text: str) -> int:
    """Return visible character length, stripping ANSI escape sequences."""
    import re

    return len(re.sub(r"\033\[\d+(;\d+)*m", "", text))


def _inner_width() -> int:
    """Usable width inside the box borders (the box width minus 2)."""
    return _effective_width() - 2


def _truncate_middle(text: str, max_len: int) -> str:
    """Truncate *text* to *max_len* visible chars, keeping the start readable.

    Preserves the tail when the result is shorter than *max_len* (i.e. the
    full text fits) so nothing is lost.  Only shrinks when genuinely too wide.
    """
    if _visible_len(text) <= max_len:
        return text
    if max_len <= 4:
        return text[:max_len]
    keep = max_len - 3
    return text[:keep] + "..."


# ── Screen layout ──────────────────────────────────────────────────────────


def _terminal_width() -> int:
    """Return the terminal width, defaulting to 78 if undetectable."""
    try:
        return os.get_terminal_size().columns
    except AttributeError, OSError:
        return 78


def _effective_width() -> int:
    """Return the drawn box width: the terminal width, with a 40-column floor."""
    return max(40, _terminal_width())


# ── Rendering helpers ──────────────────────────────────────────────────────


def _green(text: str, bright: bool = False) -> str:
    """Apply the interactive palette's green.

    *bright=True* is the selected item: bright green (1;32). *bright=False* is
    ordinary text and chrome: the same green (32). Falls back to plain text
    when stdout is not a tty.
    """
    return selected(text) if bright else body(text)


def _dim(text: str) -> str:
    """Apply dim (half-bright) ANSI style.

    Kept for callers that need a deliberately dim style; the interactive menu
    no longer uses it for ordinary text.
    """
    return _c(text, "2")


def _bold(text: str) -> str:
    """Apply bold ANSI style."""
    return _c(text, "1")


def _inverse(text: str) -> str:
    """Apply inverse video (green background, black foreground)."""
    return cursor(text)


# ── Public API ─────────────────────────────────────────────────────────────


def render_header(title: str, subtitle: str = "") -> None:
    """Render a CHOICE-style header box.

    Example::

        ┌─────────────────────────────────────────────────────────────┐
        │  AI PLAYWRIGHT TEST GENERATOR                              │
        │  Generate Playwright tests from user stories with AI       │
        ├─────────────────────────────────────────────────────────────┤

    """
    inner = _inner_width()

    def _content_line(text: str) -> str:
        """One line inside the box, padded to *inner* columns."""
        plain = f"  {text}"
        if _visible_len(plain) > inner:
            plain = "  " + _truncate_middle(text, max(1, inner - 2))
        padding = max(0, inner - _visible_len(plain))
        return BOX.v_line + plain + " " * padding + BOX.v_line

    top = _color_line(BOX.corner_tl + BOX.h_line * inner + BOX.corner_tr)
    sep = _color_line(BOX.tee_r + BOX.h_line * inner + BOX.tee_l)

    print(top)
    print(_color_line(_content_line(title)))
    if subtitle:
        print(_color_line(_content_line(subtitle)))
    else:
        print(_color_line(BOX.v_line + " " * inner + BOX.v_line))
    print(sep)


def render_menu(
    items: Sequence[str],
    selected: int = 0,
    group_labels: list[str] | None = None,
) -> None:
    """Render a menu with CHOICE-style selection indicator.

    The *selected* item is prefixed with ``> `` and rendered in bright
    green. All other items are rendered in dim green.

    Args:
        items: Menu item labels.
        selected: Zero-based index of the highlighted item.
        group_labels: Optional section headers (blank lines separate groups).

    Example output::

        > Configure LLM
          Enter User Story
          Re-enter Target URLs
    """
    for i, item in enumerate(items):
        numbered_item = f"[{i + 1}] {item}"
        if i == selected:
            # Bright green with inverse-video cursor
            print("   " + _inverse("> ") + _green(numbered_item, bright=True), flush=True)
        else:
            # Standard/dim green
            print("   " + _green("  " + numbered_item, bright=False), flush=True)


def render_state(state_lines: list[str]) -> None:
    """Render a state summary block in the same green as the menu.

    Each line is rendered as a key-value pair in ordinary green; no dim or grey.

    Example output::

        State:
          LLM : ollama / qwen3.5:35b
          URL : https://automationexercise.com
    """
    if not state_lines:
        return
    print("   " + body("State:"))
    for line in state_lines:
        print("   " + body(line))


def render_shortcut_bar(shortcuts: list[tuple[str, str]]) -> None:
    """Deprecated thin bar.  Prefer :func:`render_shortcuts` for the
    action-buttons layout.  Kept for backwards compatibility and tests.
    """
    render_shortcuts(shortcuts)


def render_shortcuts(entries: list[tuple[str, str]]) -> None:
    """Render a bottom row of key-action "buttons" in green box-drawing.

    Each entry is a ``(key, label)`` pair rendered as an ``[key] Label``
    button.  Buttons flow horizontally and wrap to additional lines when they
    do not fit on one line — nothing is ever dropped, so every action stays
    visible and usable even when there are many of them.

    Args:
        entries: List of (key, label) pairs, e.g.
            ``[("M", "Main Menu"), ("B", "Back"), ("Q", "Quit")]``

    Example output (fits one line)::

        ├─────────────────────────────────────────────────────────────┤
        │  [M] Main Menu   [B] Back   [Q] Quit                       │
        └─────────────────────────────────────────────────────────────┘

    Wraps to a second line when the buttons do not fit on one line.
    """
    inner = _inner_width()
    usable = inner - 2  # one space of padding on each side inside the border
    top = _color_line(BOX.tee_r + BOX.h_line * inner + BOX.tee_l)
    bottom = _color_line(BOX.corner_bl + BOX.h_line * inner + BOX.corner_br)
    rows = _shortcut_button_rows(entries, usable)

    print(top, flush=True)
    for row in rows:
        print(_color_line(BOX.v_line + row.ljust(inner) + BOX.v_line), flush=True)
    print(bottom, flush=True)


def _shortcut_button_rows(entries: list[tuple[str, str]], usable: int) -> list[str]:
    """Lay out ``[key] Label`` buttons into rows that fit *usable* columns.

    Buttons are packed greedily onto each row and wrapped to the next row
    when the next button would not fit.  A row is never wider than *usable*.
    """
    buttons: list[str] = []
    for key, label in entries:
        if not key:
            continue
        buttons.append(f"[{key}] {label}" if label else f"[{key}]")

    rows: list[str] = []
    row_parts: list[str] = []
    current_len = 0
    for btn in buttons:
        btn_len = _visible_len(btn)
        add = btn_len if current_len == 0 else 2 + btn_len
        if current_len and current_len + add > usable:
            rows.append(" " + _truncate_middle("  ".join(row_parts), usable))
            row_parts = []
            current_len = 0
            add = btn_len
        row_parts.append(btn)
        current_len += add
    if row_parts or not rows:
        rows.append(" " + _truncate_middle("  ".join(row_parts), usable))
    return rows


def render_separator() -> None:
    """Render a horizontal rule inside a box."""
    inner = _inner_width()
    print(_color_line(BOX.v_line + BOX.h_line * inner + BOX.v_line))


def render_status_bar(
    message: str,
    shortcuts: list[tuple[str, str]] | None = None,
) -> None:
    """Render a full screen with header, message, and shortcut bar.

    Convenience wrapper for simple single-screen displays.
    """
    render_header("AI PLAYWRIGHT TEST GENERATOR", "")
    print()
    print("   " + body(message))
    print()
    if shortcuts:
        render_shortcut_bar(shortcuts)


# ── Simple text input (retro-styled) ───────────────────────────────────────


def prompt_input(prompt_text: str, default: str = "") -> str:
    """Display a retro-styled input prompt.

    Returns the user's input (or *default* on empty input).
    """
    prompt = prompt_text
    if default:
        prompt += f" (default: {default})"
    prompt += ": "
    value = input(body(prompt))
    return value.strip() or default


def prompt_non_empty(prompt_text: str) -> str:
    """Like :func:`prompt_input` but rejects empty values."""
    while True:
        value = prompt_input(prompt_text)
        if value:
            return value
        print("   " + warning("  Input cannot be empty. Please try again."))
