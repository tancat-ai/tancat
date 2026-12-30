"""The two packaging commands: ``tancat ui`` and ``tancat install-browser``.

Offline: the subprocess calls are recorded, never run. The install proof in the
job report is the real execution from a tool environment.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from src.cli import main as cli_main


def _record_call(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_call(command: list[str], **kwargs: object) -> int:
        calls.append(command)
        return 0

    monkeypatch.setattr(cli_main.subprocess, "call", fake_call)
    monkeypatch.setattr(cli_main, "_installed_chromium_locations", lambda: [])
    return calls


def test_help_lists_ui_and_install_browser(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "tancat ui" in out
    assert "tancat install-browser" in out


def test_ui_starts_streamlit_on_the_default_port(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _record_call(monkeypatch)
    monkeypatch.delenv("TANCAT_UI_PORT", raising=False)

    assert cli_main.main(["ui"]) == 0
    assert len(calls) == 1
    command = calls[0]
    assert command[:4] == [sys.executable, "-m", "streamlit", "run"]
    app = Path(command[4])
    assert app.name == "streamlit_app.py"
    assert app.parent.name == "ui"
    assert command[command.index("--server.port") + 1] == "8501"
    assert "http://localhost:8501" in capsys.readouterr().out


def test_ui_respects_aitest_ui_port(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_call(monkeypatch)
    monkeypatch.setenv("TANCAT_UI_PORT", "8600")

    assert cli_main.main(["ui"]) == 0
    assert calls[0][calls[0].index("--server.port") + 1] == "8600"


def test_ui_explicit_port_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_call(monkeypatch)
    monkeypatch.setenv("TANCAT_UI_PORT", "8600")

    assert cli_main.main(["ui", "--port", "8700"]) == 0
    assert calls[0][calls[0].index("--server.port") + 1] == "8700"


def test_ui_refuses_a_non_numeric_port(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _record_call(monkeypatch)
    monkeypatch.setenv("TANCAT_UI_PORT", "not-a-port")

    assert cli_main.main(["ui"]) == 2
    assert "TANCAT_UI_PORT is not a number" in capsys.readouterr().err


def test_install_browser_runs_the_playwright_installer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _record_call(monkeypatch)

    assert cli_main.main(["install-browser"]) == 0
    assert calls == [[sys.executable, "-m", "playwright", "install", "chromium"]]
    out = capsys.readouterr().out
    assert "Chromium" in out
    assert "does not change your project" in out
    assert "Chromium is installed" in out


def test_both_commands_have_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main.main(["ui", "--help"]) == 0
    assert "usage: tancat ui" in capsys.readouterr().out
    assert cli_main.main(["install-browser", "--help"]) == 0
    assert "usage: tancat install-browser" in capsys.readouterr().out
