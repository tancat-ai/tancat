"""The uninstaller's prompt must name the folder it deletes, with a constant Inno defines.

The buyer's report, twice on 2026-12-12: `Runtime error (at 16:782): internal error: Unknown
constant "userprofile"`, then no window, and the product stayed installed. Inno Setup has no
`{userprofile}`; the user profile is `{userpf}`, and `{%USERPROFILE}` is the environment
variable. `ISCC` compiles the bad source without complaint - the constant is resolved when the
installer runs - so the compiler cannot be the check and these tests are.

Three things are pinned here:

1. no installer source uses a constant Inno does not define, checked against a known-good list
   rather than a search for the one bad word;
2. the text the prompt prints is the folder the uninstaller deletes, both derived from the one
   value the script holds (`.ai-test-gen` under the profile);
3. the build refuses before it compiles, so a rebuild cannot quietly ship the old mistake.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "installer"
ISS = INSTALLER / "tancat.iss"
GUARD = INSTALLER / "inno_constants.py"
BUILD = INSTALLER / "build.ps1"

sys.path.insert(0, str(INSTALLER))
import inno_constants  # noqa: E402


def test_no_installer_source_uses_an_unknown_constant() -> None:
    """The real sources, not a sample: a known-good list, so the next bad word is caught too."""
    offending = inno_constants.scan_paths(inno_constants.sources())
    assert offending == [], "installer sources use a constant Inno Setup does not define: " + ", ".join(
        f"{Path(name).name}:{line}:{{{constant}}}" for name, line, constant in offending
    )


def test_the_guard_names_the_constant_the_file_and_the_line() -> None:
    """The buyer's exact failure, in a copy of the real file: reported where it sits."""
    text = ISS.read_text(encoding="utf-8").replace("{userpf}", "{userprofile}", 1)
    found = inno_constants.scan_text(text, name="tancat.iss")

    assert found, "the guard missed {userprofile}, the constant that broke the uninstaller"
    name, line, constant = found[0]
    assert (name, constant) == ("tancat.iss", "userprofile")
    assert text.splitlines()[line - 1].count("{userprofile}") == 1, "the line number must point at the token"


def test_the_environment_variable_and_preprocessor_forms_are_allowed() -> None:
    """`{%NAME}` and `{#NAME}` are not fixed names, and neither is a `{code:...}` call."""
    text = (
        'Name: "{%USERPROFILE}"\n'
        'Value: "{#AppName}"\n'
        'Path: "{code:GetPath|Default}" and "{param:Port|8501}" and "{reg:HKCU\\\\Software,Value}"\n'
        'Msg: "{cm:SomeMessage}"\n'
        'Group: "{{literal braces}}"\n'
    )
    assert inno_constants.scan_text(text) == []


def test_a_comment_is_not_read_as_a_constant(tmp_path: Path) -> None:
    """Pascal comments in [Code] are brace groups; only quoted strings hold constants."""
    text = (
        "[Code]\n"
        "{ this comment has a brace group but is not a constant }\n"
        "// {userprofile} in a line comment is prose too\n"
        "procedure X;\n"
        "begin\n"
        "  MsgBox(ExpandConstant('{userpf}'), mbInformation, MB_OK);\n"
        "end;\n"
    )
    assert inno_constants.scan_text(text) == []


def test_the_prompt_prints_the_folder_the_uninstaller_deletes() -> None:
    """One value, two uses: the sentence and the DelTree must name the same folder."""
    text = ISS.read_text(encoding="utf-8")

    shown = re.search(r"ExpandConstant\('\{userpf\}\\?\\?([^']*)'\)", text)
    deleted = re.search(r"LicenceDir := ExpandConstant\('\{userpf\}\\?' \+ LicenceDirName\)", text)
    folder = re.search(r"LicenceDirName = '([^']+)'", text)

    assert shown and deleted and folder, "the prompt or the delete no longer uses {userpf} and LicenceDirName"
    assert shown.group(1).strip("\\") == folder.group(1), (
        f"the prompt prints a different folder than the one the script names: {shown.group(1)!r} vs {folder.group(1)!r}"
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
        bad_file.write_text('Name: "{userprofile}\\.ai-test-gen"\n', encoding="utf-8")
        bad = subprocess.run([sys.executable, str(GUARD), str(bad_file)], capture_output=True, text=True, cwd=ROOT)
        assert bad.returncode == 1
        assert "{userprofile}" in bad.stdout
        assert "userpf" in bad.stdout, "the failure must say the constant to use instead"
    finally:
        bad_file.unlink(missing_ok=True)
