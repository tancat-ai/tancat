"""The installer's own screens: two pages that asked nothing are gone, and the last page says one thing.

What the owner met walking the real wizard on 2026-12-14 (d-0290, d-0291, d-0292):

- a "Select additional tasks" page whose sentence repeated three times, with a clipped
  "Create a desktop shortcut" label - one checkbox, and a page for it;
- a "Ready to install" page that added a click and nothing else;
- a last page titled "Completing the Setup Wizard" over a body saying "Setup has finished
  installing" (two tenses), "the installed shortcuts" plural when one shortcut existed, and a
  launch offer pointing at the desktop shortcut he had not ticked.

What is pinned here:

1. no tasks page (the desktop shortcut is a fixed choice, not a question) and no ready page;
2. every message this file overrides is a real string of our own, never Inno's stock text;
3. the completion title and body agree in tense, name one shortcut, and the launch offer is
   conditional on that shortcut existing;
4. the page-capture script states when it may be run, and no test or build runner calls it.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "installer"
ISS = INSTALLER / "tancat.iss"
CAPTURE = INSTALLER / "capture_wizard_pages.ps1"


def _source() -> str:
    return ISS.read_text(encoding="utf-8")


def _spoken() -> list[str]:
    """The script's lines with comments dropped."""
    return [ln for ln in _source().splitlines() if not ln.lstrip().startswith(";")]


def _section(name: str) -> list[str]:
    """The lines of one [Section], comments dropped, without the header itself."""
    joined: list[str] = []
    buffer = ""
    for line in _spoken():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            joined.append(stripped)
            continue
        if not stripped:
            continue
        if buffer:
            stripped = f"{buffer} {stripped}"
            buffer = ""
        if stripped.endswith("\\"):
            buffer = stripped[:-1].strip()
            continue
        joined.append(stripped)

    out: list[str] = []
    inside = False
    for line in joined:
        if line.startswith("[") and line.endswith("]"):
            inside = line == f"[{name}]"
            continue
        if inside:
            out.append(line)
    return out


def _messages() -> dict[str, str]:
    """Every key=value this file sets in [Messages]."""
    found: dict[str, str] = {}
    for line in _section("Messages"):
        key, _, value = line.partition("=")
        found[key.strip()] = value.strip()
    return found


def _setup_value(key: str) -> str | None:
    for line in _section("Setup"):
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.strip()
    return None


def test_no_tasks_page_exists_at_all() -> None:
    """The tasks page goes away with its content: [Tasks] is empty, and nothing hides it."""
    assert "[Tasks]" not in _spoken()
    assert "desktopicon" not in _spoken()
    # Inno 6.7.3 has no DisableTasks directive - the compiler rejects it - so the page cannot be
    # switched off, only emptied. If a task is ever added back, this test should fail with it.
    assert "DisableTasks" not in _spoken()


def test_the_desktop_shortcut_is_a_fixed_choice_not_a_question() -> None:
    """One shortcut on the desktop, always; no Tasks: flag left on it."""
    desktop = [ln for ln in _section("Icons") if "{userdesktop}" in ln]
    assert len(desktop) == 1, desktop
    assert "Tasks:" not in desktop[0]
    assert "{app}\\{#LauncherName}" in desktop[0]


def test_the_ready_page_is_switched_off() -> None:
    assert _setup_value("DisableReadyPage") == "yes"


def test_the_completion_title_and_body_agree_and_name_one_shortcut() -> None:
    messages = _messages()
    heading = messages.get("FinishedHeadingLabel", "")
    body = messages.get("FinishedLabel", "")

    assert heading and body, messages
    # Our words, not Inno's: no stock sentence may survive in either.
    assert "Completing" not in heading
    assert "has finished installing" not in heading + body
    assert "installed shortcuts" not in body
    # One tense, and it is the same tense in both.
    assert "is installed" in heading and "is installed" in body
    # One shortcut, named as the one thing it is, in the two places it now exists.
    assert "TanCat shortcut" in body
    assert "desktop" in body
    assert "Start menu" in body


def test_every_message_this_file_overrides_is_a_real_string() -> None:
    """Not one override may be left blank or inherit Inno's stock text."""
    messages = _messages()
    assert len(messages) >= 2, messages
    for key, value in messages.items():
        if key == "ConfirmUninstall":
            # j-0411's switch-off of Inno's own confirmation; j-0421 replaces the empty value
            # with the first of its three boxes on its own branch. This branch is cut before it.
            continue
        assert value, f"{key} is blank - Inno would draw an empty control or show stock text"
        assert not value.startswith("%"), f"{key} still points at a stock message"


def test_the_launch_offer_exists_only_when_the_shortcut_it_names_does() -> None:
    run = _section("Run")
    assert len(run) == 1, run
    assert "postinstall" in run[0]
    assert "Check: HasDesktopShortcut" in run[0]

    code = "\n".join(_section("Code"))
    assert re.search(r"function\s+HasDesktopShortcut\s*\(\s*\)\s*:\s*Boolean", code)
    shortcut = code.split("function HasDesktopShortcut", 1)[1].split("end;", 1)[0]
    assert "FileExists" in shortcut
    assert "{userdesktop}\\{#AppName}.lnk" in shortcut


def test_the_capture_script_says_when_it_may_be_run_and_nothing_calls_it() -> None:
    text = CAPTURE.read_text(encoding="utf-8")
    low = text.lower()
    assert "scheduled" in low and "owner" in low
    assert "never run it" in low
    assert "-setuppath" in low
    # A page-capture run opens windows and installs, so nothing may reach it from a test or a
    # build: it is a person's tool, named only here.
    for path in list((ROOT / "tests").glob("*.py")) + [INSTALLER / "build.ps1"]:
        if path == Path(__file__):
            continue
        assert "capture_wizard_pages" not in path.read_text(encoding="utf-8", errors="ignore"), path.name
