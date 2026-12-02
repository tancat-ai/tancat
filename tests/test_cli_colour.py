"""The interactive menu is one green; colour is reserved for meaning.

The owner saw the State block and the "Enter selection:" prompt in white/grey
while the menu and box rules were green. These tests pin the ordinary text to
the palette's green, keep red for errors and amber for warnings, and keep the
no-colour path for piped output.
"""

from __future__ import annotations

import pytest

from src.cli import color, menu_renderer, retro_ui

GREEN = "\033[32m"
BRIGHT_GREEN = "\033[1;32m"
INVERSE_GREEN = "\033[7;32m"


def _tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(color.os, "isatty", lambda _fd: True)


def _not_a_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(color.os, "isatty", lambda _fd: False)


# Finding: the State block was dim grey, not the menu's green.
def test_state_block_is_the_same_green_as_the_menu(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _tty(monkeypatch)

    retro_ui.render_state(["  LLM : openai-local / llama"])
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]

    assert lines
    for line in lines:
        assert GREEN in line
        assert "\033[2m" not in line, "the State block is dim/grey again"
        assert "\033[37m" not in line and "\033[39m" not in line


# Finding: "Enter selection:" was plain white while the menu was green.
def test_enter_selection_prompt_is_green(monkeypatch: pytest.MonkeyPatch) -> None:
    _tty(monkeypatch)
    monkeypatch.setattr(menu_renderer, "_running_in_git_bash", lambda: True)

    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return "1"

    monkeypatch.setattr("builtins.input", fake_input)

    assert menu_renderer.print_menu(["One"], "Choose") == 0
    assert len(prompts) == 1
    assert GREEN in prompts[0]
    assert "\033[2m" not in prompts[0]


# Finding: a render at 80 columns must be one green, with selection the only lift.
def test_menu_at_80_columns_is_one_green(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _tty(monkeypatch)
    monkeypatch.setattr(retro_ui, "_terminal_width", lambda: 80)

    retro_ui.render_header("TanCat", "Generate Playwright tests from user stories with AI")
    retro_ui.render_state(["  LLM : openai-local / llama"])
    retro_ui.render_menu(
        ["Configure LLM", "Check LLM", "Enter User Story", "Load Existing Generated Tests"], selected=0
    )
    retro_ui.render_shortcuts([("Q", "Quit")])

    out = capsys.readouterr().out

    assert "\033[2m" not in out, "a dim/grey element is back in the menu"
    assert "\033[37m" not in out and "\033[39m" not in out
    for line in out.splitlines():
        if line.strip():
            assert any(code in line for code in (GREEN, BRIGHT_GREEN, INVERSE_GREEN)), line


def test_semantic_colours_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    _tty(monkeypatch)

    assert color.text("ordinary").startswith(GREEN)
    assert color.selected("chosen").startswith(BRIGHT_GREEN)
    assert color.error("failed").startswith("\033[31m")
    assert color.warning("careful").startswith("\033[33m")


def test_print_text_is_green(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _tty(monkeypatch)

    color.print_text("ordinary line")

    assert capsys.readouterr().out == f"{GREEN}ordinary line\033[0m\n"


def test_no_colour_when_not_a_tty(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _not_a_tty(monkeypatch)
    monkeypatch.setattr(menu_renderer, "_running_in_git_bash", lambda: True)

    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return "1"

    monkeypatch.setattr("builtins.input", fake_input)

    retro_ui.render_state(["  LLM : openai-local / llama"])
    assert menu_renderer.print_menu(["One"], "Choose") == 0
    assert "\033[" not in capsys.readouterr().out
    assert "\033[" not in prompts[0]
