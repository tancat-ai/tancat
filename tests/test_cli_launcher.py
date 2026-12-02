"""The CLI launcher starts fast, and every platform has a documented start path.

The old launcher ran a full `uv sync` on every start. On this machine that spent
2.2s preparing and 23.8s uninstalling 47 packages before the menu appeared. The
environment is created once by `uv sync` (the install docs say so); `uv run`
keeps it in step with the lockfile only when something has changed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "launch_cli.sh"

#: The documents a person reads to start the CLI. Each must name the console
#: script and the module entry point, because `bash` is not on Windows.
DOCS = (
    "README.md",
    "docs/PROJECT_KNOWLEDGE.md",
    "docs/user/getting-started/install.md",
    "docs/user/getting-started/first-run.md",
    "docs/user/getting-started/what-is-tancat.md",
)


def _launcher_commands() -> list[str]:
    """The executable lines of the launcher, without comments or blank lines."""
    lines = LAUNCHER.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


def test_launcher_does_not_run_a_full_sync_on_every_start() -> None:
    commands = _launcher_commands()

    assert not any(command.startswith("uv sync") for command in commands), (
        "launch_cli.sh still runs a full uv sync on every start"
    )
    assert "uv run python -m cli.main" in commands


def test_launcher_tells_the_user_to_sync_once() -> None:
    text = LAUNCHER.read_text(encoding="utf-8")

    assert "uv sync" in text
    assert "once" in text.lower()


@pytest.mark.parametrize("relative", DOCS)
def test_each_cli_doc_names_both_entry_points(relative: str) -> None:
    text = (ROOT / relative).read_text(encoding="utf-8")

    assert "tancat" in text, f"{relative} does not name the tancat console script"
    assert "python -m cli.main" in text, f"{relative} does not name the module entry point"


@pytest.mark.parametrize("relative", ["README.md", "docs/user/getting-started/install.md"])
def test_the_main_cli_docs_name_windows_and_unix(relative: str) -> None:
    text = (ROOT / relative).read_text(encoding="utf-8")

    assert "Windows" in text, f"{relative} gives no Windows start path"
    assert "macOS" in text and "Linux" in text, f"{relative} gives no macOS/Linux start path"
