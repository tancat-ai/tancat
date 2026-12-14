"""The uninstaller's words: a constant Inno defines, naming the folder the product really uses.

Two failures, both met by a buyer, both pinned here:

- 2026-12-12: `Runtime error (at 16:782): internal error: Unknown constant "userprofile"` - no
  window, and the product stayed installed. Inno has no `{userprofile}`, and `ISCC` accepts an
  unknown constant until the installer runs, so the compiler cannot be the check.
- 2026-12-13: the replacement, `{userpf}`, *exists* and means User Program Files, so the guard
  passed and the prompt named `...\\AppData\\Local\\Programs\\.ai-test-gen` while the product kept
  its licence in the user's home. Existence is not meaning, and a test that only compares the
  prompt with the delete passes when both are wrong (d-0269).

What is pinned now:

1. no installer source uses a constant Inno does not define (a known-good list, not one bad word);
2. the rendered path **is** `src.secure_config._config_dir()`, read from the product, not assumed;
3. the licence question comes after Inno's own confirmation, and the last box says what it opens;
4. the build refuses before it compiles.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


def _said(text: str) -> str:
    """The installer's own words: the [Messages] values and the MsgBox strings, no comments."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(";"))


ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "installer"
ISS = INSTALLER / "tancat.iss"
GUARD = INSTALLER / "inno_constants.py"
BUILD = INSTALLER / "build.ps1"

sys.path.insert(0, str(INSTALLER))
sys.path.insert(0, str(ROOT))
import inno_constants  # noqa: E402

from src.secure_config import _config_dir  # noqa: E402

#: `{%NAME}` is Inno's environment-variable form, expanded when the installer runs. Rendering it
#: here the same way is what lets a test compare the installer's text with the product's path.
_ENV_FORM = re.compile(r"\{%([A-Za-z_][A-Za-z0-9_]*)\}")

#: The Inno constants a path might reach for, rendered from the environment so a failure prints
#: the folder a buyer would have seen - seeing `...\\AppData\\Local\\Programs\\TanCat` in the
#: message is the whole point of d-0269.
_RISKY = {
    "userpf": r"%LOCALAPPDATA%\Programs",
    "localappdata": r"%LOCALAPPDATA%",
    "userappdata": r"%APPDATA%",
    "userdocs": r"%USERPROFILE%\Documents",
    "pf": r"%ProgramFiles%",
}


def _render(text: str) -> str:
    """Inno's expansion for the forms this repo uses: `{%NAME}` from the environment, and the
    directory constants the guard's meaning list warns about."""
    rendered = _ENV_FORM.sub(lambda m: os.environ.get(m.group(1), ""), text)
    for name, value in _RISKY.items():
        rendered = rendered.replace("{" + name + "}", os.path.expandvars(value))
    return rendered


def _uninstall_folder() -> str:
    """The folder the uninstaller names and deletes, rendered the way Inno renders it.

    Both the sentence and the `DelTree` go through one function, `LicenceFolder()`, so this reads
    that one answer - it cannot pass by comparing two copies of a wrong value.
    """
    text = ISS.read_text(encoding="utf-8")
    start = text.index("function LicenceFolder(): string;")
    function = text[start : text.index("end;", start)]
    match = re.search(r"Result := ExpandConstant\('([^']*)'\)", function)
    assert match, "LicenceFolder() no longer builds its path with ExpandConstant"
    return _render(match.group(1))


def test_no_installer_source_uses_an_unknown_constant() -> None:
    """The real sources, not a sample: a known-good list, so the next bad word is caught too."""
    offending = inno_constants.scan_paths(inno_constants.sources())
    assert offending == [], "installer sources use a constant Inno Setup does not define: " + ", ".join(
        f"{Path(name).name}:{line}:{{{constant}}}" for name, line, constant in offending
    )


def test_the_guard_names_the_constant_the_file_and_the_line() -> None:
    """The buyer's exact failure, in a copy of the real file: reported where it sits."""
    text = ISS.read_text(encoding="utf-8").replace("{%LOCALAPPDATA}", "{userprofile}", 1)
    found = inno_constants.scan_text(text, name="tancat.iss")

    assert found, "the guard missed {userprofile}, the constant that broke the uninstaller"
    name, line, constant = found[0]
    assert (name, constant) == ("tancat.iss", "userprofile")
    assert text.splitlines()[line - 1].count("{userprofile}") == 1, "the line number must point at the token"


def test_the_guard_names_what_the_risky_constants_mean() -> None:
    """Existence is not meaning: the list a reader checks before reaching for one (d-0269)."""
    meanings = inno_constants.CONSTANT_MEANINGS

    assert "Program Files" in meanings["userpf"]
    assert "NOT the user's profile" in meanings["userpf"]
    assert "NOT an Inno constant" in meanings["userprofile"]
    for name in ("userappdata", "localappdata", "userdocs", "app"):
        assert name in meanings, f"{name} has no meaning recorded"


def test_the_environment_variable_and_preprocessor_forms_are_allowed() -> None:
    """`{%NAME}` and `{#NAME}` are not fixed names, and neither is a `{code:...}` call."""
    text = (
        'Name: "{%LOCALAPPDATA}"\n'
        'Value: "{#AppName}"\n'
        'Path: "{code:GetPath|Default}" and "{param:Port|8501}" and "{reg:HKCU\\\\Software,Value}"\n'
        'Msg: "{cm:SomeMessage}"\n'
        'Group: "{{literal braces}}"\n'
    )
    assert inno_constants.scan_text(text) == []


def test_a_comment_is_not_read_as_a_constant() -> None:
    """Pascal comments in [Code] are brace groups; only quoted strings hold constants."""
    text = (
        "[Code]\n"
        "{ this comment has a brace group but is not a constant }\n"
        "// {userprofile} in a line comment is prose too\n"
        "procedure X;\n"
        "begin\n"
        "  MsgBox(ExpandConstant('{%LOCALAPPDATA}'), mbInformation, MB_OK);\n"
        "end;\n"
    )
    assert inno_constants.scan_text(text) == []


def test_one_message_box_before_the_removal_keeps_the_licence() -> None:
    """j-0421: our own words in a MsgBox - Yes removes, No cancels, the licence is kept.

    The custom form was clever and did not exist at run time: TSetupForm.Create(nil) compiles in
    uninstall code but has no resource, so the uninstaller died before showing anything
    (d-0287). A message box is the shape proven on the a0640c43 build.
    """
    text = ISS.read_text(encoding="utf-8")
    ask = text[text.index("function AskRemove(): Boolean;") : text.index("procedure ShowDone();")]

    assert "mbConfirmation, MB_YESNO or MB_DEFBUTTON2" in ask, "No must be the default, and it must be Yes/No"
    assert "TanCat will be removed from this user account." in ask
    assert "will be KEPT on this machine, in this folder:" in ask
    assert "LicenceFolder()" in ask, "the box does not print the folder on its own line"
    assert "Result := Answer = IDYES;" in ask, "Yes must proceed and No must cancel"
    messages = text[text.index("[Messages]") : text.index("[Code]\nconst")]
    assert "ConfirmUninstall=" in messages, "Inno's own confirmation is not switched off"


def test_the_uninstaller_never_deletes_the_licence_folder() -> None:
    """No delete path at all: the licence is kept, and the ending says how to remove it."""
    text = ISS.read_text(encoding="utf-8")
    code = text[text.index("\n[Code]\n") :]

    assert "DelTree" not in code, "the uninstaller has a delete path for the licence again"
    assert "LicenceFolder()" in code


def test_one_message_box_at_the_end_states_the_fact() -> None:
    """One ending, a plain OK: removed, still here, the folder, and how to delete it."""
    text = ISS.read_text(encoding="utf-8")
    done = text[text.index("procedure ShowDone();") :]

    assert text.count("ShowDone();") == 2, "the ending must be declared once and called once"
    assert text.count("    ShowDone();") == 1, "the ending is shown more than once"
    assert "TanCat was removed." in done
    assert "Your licence and your saved settings are still on this machine, in this folder:" in done
    assert "LicenceFolder()" in done, "the ending does not name the folder on its own line"
    assert "Deleting that folder removes them." in done
    assert "mbInformation, MB_OK" in done, "the ending must be one OK box, not a question"


def test_no_uninstall_code_path_builds_a_form() -> None:
    """The compile-versus-runtime lesson, as a test: no form, no custom form, ever again (d-0287)."""
    text = ISS.read_text(encoding="utf-8")
    code = text[text.index("\n[Code]\n") :]
    # Comments may name the failure; code may not call it.
    lines = [line for line in code.splitlines() if not line.lstrip().startswith(";")]
    stripped = re.sub(r"\{[^}]*\}", " ", "\n".join(lines))

    assert "TSetupForm" not in stripped, "uninstall code creates a TSetupForm again - it compiles and dies at run time"
    assert "CreateCustomForm" not in stripped, "CreateCustomForm does not exist in uninstall code"
    assert "TNewCheckBox" not in stripped and "TNewButton" not in stripped


def test_the_installer_names_the_folder_the_product_actually_uses() -> None:
    r"""The rendered path equals the product's own data folder - read, not assumed (d-0269, j-0411).

    The separator is normalised before comparing: the .iss is Windows-only, so it joins with a
    backslash, while `Path` joins with the host's separator - on the Linux runner that made the
    two strings differ by `\` and `/` alone (found by CI on the first pull request).
    """
    expected = os.path.normcase(os.path.normpath(str(_config_dir()))).replace("\\", "/")
    rendered = os.path.normcase(os.path.normpath(_uninstall_folder())).replace("\\", "/")

    assert rendered == expected, (
        f"the uninstaller names {rendered!r}, but the product keeps its licence and settings in {expected!r}"
    )


def test_the_build_runs_the_guard_before_it_compiles() -> None:
    """A rebuild must fail on the same mistake, not learn about it from a buyer."""
    build = BUILD.read_text(encoding="utf-8")

    assert "inno_constants.py" in build, "build.ps1 does not call the constant guard"
    guard_at = build.index("inno_constants.py")
    compile_at = build.index("$iscc.Path")
    assert guard_at < compile_at, "the guard must run before ISCC is invoked"
    assert "$LASTEXITCODE -ne 0" in build[guard_at:compile_at], "a guard failure must stop the build"


def test_the_guard_runs_as_a_command_and_says_what_to_do() -> None:
    """The entry point the build calls: exit 0 on the real sources, and a fix line on a bad one."""
    ok = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True, cwd=ROOT)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "Installer constants are defined" in ok.stdout

    bad_file = ROOT / "tancat-bad-probe.iss"
    try:
        bad_file.write_text('Name: "{userprofile}\\"\n', encoding="utf-8")
        bad = subprocess.run([sys.executable, str(GUARD), str(bad_file)], capture_output=True, text=True, cwd=ROOT)
        assert bad.returncode == 1
        assert "{userprofile}" in bad.stdout
        assert "userpf" in bad.stdout, "the failure must say the constant to use instead"
    finally:
        bad_file.unlink(missing_ok=True)
