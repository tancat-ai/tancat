"""The five must-fix findings in the CLI spec (docs/specs/FEATURE_SPEC_CLI001_cli_surface.md).

Each test fails if its fix is reverted. The findings came from driving the CLI as a
user on 2026-11-04; the owner agreed all five and chose `Quit` as the one leave word.
On 2026-12-02 the numbered list became actions only: `Q` is the single leave shortcut.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from src.cli import main as cli_main
from src.cli import menu_renderer, retro_ui
from src.cli.session import Session


def _drive_main_menu(
    monkeypatch: pytest.MonkeyPatch,
    pick: object,
) -> tuple[int, list[str]]:
    """Run one interactive pass with a fake menu, returning (exit code, options)."""
    session = Session()
    monkeypatch.setattr(cli_main, "create_session", lambda: session)
    monkeypatch.setattr(cli_main, "_apply_session_llm_config", lambda _session: None)
    monkeypatch.setattr(cli_main, "_apply_project_storage", lambda: None)

    seen: dict[str, list[str]] = {}

    def fake_print_menu(options: list[str], *args: object, **kwargs: object) -> int:
        seen["options"] = list(options)
        return pick(options)  # type: ignore[operator]

    monkeypatch.setattr(cli_main, "print_menu", fake_print_menu)
    return asyncio.run(cli_main.interactive_session()), seen["options"]


# Finding 1: the numbered list carries actions only; Q is the one leave shortcut.
def test_main_menu_has_no_numbered_quit_and_no_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    code, options = _drive_main_menu(monkeypatch, lambda opts: -1)

    assert code == 0
    assert "Quit" not in options
    assert "Exit" not in options


def test_the_q_shortcut_is_the_only_leave_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(menu_renderer, "_running_in_git_bash", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "q")

    assert menu_renderer.print_menu(["One"], "Choose") == -1
    out = capsys.readouterr().out
    assert "[Q] Quit" in out


# Finding 5: the leave message says what persists and what does not.
def test_the_leave_message_names_what_persists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)
    code, _options = _drive_main_menu(monkeypatch, lambda opts: -1)
    out = capsys.readouterr().out

    assert code == 0
    assert (
        "Your story, URL and requirements are not saved between runs; your LLM settings, consent mode and POM mode are."
    ) in out
    assert "Jira key" not in out
    assert "Quitting without saving" not in out


# Finding 2: an empty line finishes the additional-URLs prompt, and the prompt says how.
def test_additional_urls_empty_line_finishes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(menu_renderer, "print_menu", lambda *args, **kwargs: 0)
    monkeypatch.setattr(menu_renderer, "read_optional", lambda *args, **kwargs: "https://example.com/")

    calls = {"n": 0}

    def fake_input(*args: object, **kwargs: object) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return ""
        raise AssertionError("the prompt asked for a second line after an empty first line")

    monkeypatch.setattr("builtins.input", fake_input)

    starting, additional = menu_renderer.collect_urls()
    out = capsys.readouterr().out

    assert starting == "https://example.com/"
    assert additional == ""
    assert calls["n"] == 1
    assert "[B] Back" in out
    assert "[M] Main Menu" in out
    assert "[Q] Quit" in out


# Finding 3: `tancat licence --help` is a real help page and exits 0.
@pytest.mark.parametrize("flag", ["--help", "-h", "help"])
def test_licence_help_exits_zero(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main.main(["licence", flag]) == 0

    captured = capsys.readouterr()
    assert "Usage:" in captured.out
    assert "tancat licence activate" in captured.out
    assert captured.err == ""


# Finding 4: every drawn border is the terminal width at 80 and at 120.
@pytest.mark.parametrize("width", [80, 120])
def test_screen_borders_match_the_terminal_width(
    width: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(retro_ui, "_terminal_width", lambda: width)

    retro_ui.render_header("TanCat", "Generate Playwright tests from user stories with AI")
    retro_ui.render_shortcuts([("Q", "Quit")])
    retro_ui.render_separator()
    retro_ui.clear_screen()

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    starts = {
        retro_ui.BOX.corner_tl,
        retro_ui.BOX.tee_r,
        retro_ui.BOX.v_line,
        retro_ui.BOX.corner_bl,
        "=",
    }
    borders = [line for line in lines if line[0] in starts]

    assert borders
    assert {retro_ui._visible_len(line) for line in borders} == {width}
