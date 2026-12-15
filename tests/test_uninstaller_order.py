"""The uninstaller's order: Inno asks before us, so our only question belongs after its Yes.

d-0294, from the real run's uninstaller log: `InitializeUninstall` runs BEFORE Inno shows its own
confirmation, so with the licence question there the buyer was asked "do you also want to delete
your licence" before being asked whether to remove anything at all.

What is pinned here:

1. `InitializeUninstall` asks nothing - no call, no message box;
2. the licence question is asked in `CurUninstallStepChanged` at `usUninstall`, the step that
   gates the delete;
3. it is asked in exactly one place, and only behind Inno's Yes: a cancelled confirmation aborts
   before `usUninstall`, so the question never appears;
4. the one `DelTree` still cannot run without that question's explicit Yes.
"""

from __future__ import annotations

import re
from pathlib import Path

ISS = Path(__file__).resolve().parent.parent / "scripts" / "installer" / "tancat.iss"


def _spoken() -> str:
    """The script with its `;` comments dropped, so a word in a comment is not a call."""
    return "\n".join(ln for ln in ISS.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith(";"))


def _block(signature: str) -> str:
    """One [Code] routine, from its `function`/`procedure` line to the next top-level one."""
    text = _spoken()
    start = text.index(signature)
    rest = text[start + len(signature) :]
    end = re.search(r"\n(?:function|procedure)\s+\w+", rest)
    return rest[: end.start()] if end else rest


def _us_uninstall_branch() -> str:
    body = _block("procedure CurUninstallStepChanged")
    start = body.index("if CurUninstallStep = usUninstall then")
    nxt = body.find("else if CurUninstallStep", start)
    return body[start : nxt if nxt != -1 else len(body)]


def test_initializeuninstall_asks_nothing() -> None:
    body = _block("function InitializeUninstall")
    assert "AskDeleteLicence" not in body
    assert "MsgBox" not in body


def test_the_licence_question_is_asked_in_the_usuninstall_step() -> None:
    branch = _us_uninstall_branch()
    assert "DeleteLicenceWanted := AskDeleteLicence()" in branch


def test_a_cancelled_confirmation_never_reaches_the_question() -> None:
    """One call site, and it is behind Inno's Yes: No aborts before usUninstall exists."""
    text = _spoken()
    calls = re.findall(r":=\s*AskDeleteLicence\(\)", text)
    definitions = re.findall(r"function\s+AskDeleteLicence\s*\(\s*\)\s*:\s*Boolean", text)
    assert len(calls) == 1, f"{len(calls)} call sites - the question must be asked once"
    assert len(definitions) == 1

    call_at = text.index(":= AskDeleteLicence()")
    branch_at = text.index("if CurUninstallStep = usUninstall then")
    assert call_at > branch_at
    # And nothing between the two that could ask it outside that branch.
    assert "MsgBox(" not in _block("function InitializeUninstall")
    assert "MsgBox(" not in _block("function PrepareToInstall")


def test_the_delete_still_needs_the_explicit_yes() -> None:
    text = _spoken()
    # DeleteLicenceWanted is set in exactly one place, from the question's answer.
    assignments = re.findall(r"DeleteLicenceWanted\s*:=", text)
    assert len(assignments) == 1, assignments
    assert "DeleteLicenceWanted := AskDeleteLicence()" in text

    branch = _us_uninstall_branch()
    ask = branch.index("DeleteLicenceWanted := AskDeleteLicence()")
    guard = branch.index("if DeleteLicenceWanted then")
    tree = branch.index("DelTree(")
    assert ask < guard < tree
    assert branch.count("DelTree(") == 1
    # The guard is the whole gate: the DelTree is not reachable from anywhere else.
    assert text.count("DelTree(") == 1
