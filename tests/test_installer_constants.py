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
    whole = ISS.read_text(encoding="utf-8")
    cut = whole.index("\n[Code]\n")
    # Only inside [Code] are constants quoted strings; [Messages] is plain text to the guard.
    text = whole[:cut] + whole[cut:].replace("{%LOCALAPPDATA}", "{userprofile}", 1)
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


def _code() -> str:
    """The installer's [Code] section with ;-comment lines and { ... } comments removed."""
    text = ISS.read_text(encoding="utf-8")
    code = text[text.index("\n[Code]\n") :]
    lines = [line for line in code.splitlines() if not line.lstrip().startswith(";")]
    return re.sub(r"\{[^}]*\}", " ", "\n".join(lines))


def _messages() -> str:
    text = ISS.read_text(encoding="utf-8")
    return text[text.index("[Messages]") : text.index("[Code]\nconst")]


def _message_lines() -> list[str]:
    """The [Messages] lines that set something - comments dropped, so a quoted token is not a hit."""
    return [ln.strip() for ln in _messages().splitlines() if "=" in ln and not ln.lstrip().startswith(";")]


def _message(key: str) -> str:
    """One [Messages] value, asserted to be present."""
    for line in _message_lines():
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.strip()
    raise AssertionError(f"{key} is not set in [Messages]")


def _message_keys() -> list[str]:
    return [line.partition("=")[0].strip() for line in _message_lines()]


def test_box_1_is_inno_confirmation_asking_one_thing() -> None:
    r"""j-0424: BOX 1 is Inno's ConfirmUninstall - NOT blank (a blank one shows an EMPTY box).

    The text was blanked before and the buyer saw an empty "TanCat Uninstall" window (d-0287).

    j-0427: Inno does not expand constants inside a [Messages] value. The real run showed the
    literal {%LOCALAPPDATA}\TanCat in the box (d-0295), so BOX 1 carries no path at all.

    j-0429: the owner settled the wording - one question, no licence, no hint of a second
    question. No is Inno's default, and No removes nothing.
    """
    value = _message("ConfirmUninstall")

    assert value == "Remove TanCat from this account?", value
    assert "licence" not in value.lower(), "BOX 1 must not mention the licence"
    for hint in ("also", "next", "then", "will be", "step"):
        assert hint not in value.lower(), f"BOX 1 hints at a later question: {hint!r}"
    assert "{" not in value and "}" not in value, f"a constant token would be shown literally: {value}"
    # %n is a newline Inno does expand in a message; %1 (the app name) and {%...} are not.
    assert "{%" not in value and "%1" not in value, f"a token would be shown literally: {value}"


def test_the_tool_s_last_box_states_one_neutral_fact() -> None:
    """j-0425: Inno's own completion box says a thing true in both cases, with no token.

    d-0301: {code:...} compiled and then printed literally in the real run, so the message is a
    plain sentence now, and every brace or percent form is forbidden by the sweep below.
    """
    value = _message("UninstalledAll")

    assert value == "TanCat was removed from your computer.", value
    assert "licence" not in value.lower(), "the neutral box must not speak about the licence"
    assert "{" not in value and "%" not in value, f"a token would be shown literally: {value}"


def test_our_closing_box_states_the_fact_and_names_the_folder_when_kept() -> None:
    """j-0425: our own box (ShowDone) is where the licence is spoken about - both texts asserted."""
    code = _code()

    assert "GetUninstallCompleteMessage" not in code, "the literal-printing code message is back"
    done = code[code.index("procedure ShowDone();") : code.index("function NeedsAddPath")]

    assert done.count("MsgBox(") == 2, "our box must be the kept text or the deleted text"
    assert "Your licence and your saved settings are still on this machine, in this folder:" in done
    assert "Your licence and your saved settings were deleted from:" in done
    assert "LicenceFolder()" in done, "the folder is not rendered by our code"
    assert "Deleting that folder removes them." in done
    # d-0302: the tool's box already says the app was removed. Ours must not say it again.
    assert "TanCat was removed" not in done, "our box repeats the tool's own sentence"
    assert "if DeleteLicenceWanted then" in done, "the two texts must branch on BOX 2's answer"
    assert "mbInformation, MB_OK" in done and "MB_YESNO" not in done, "our box must not ask"


def test_our_closing_box_runs_after_the_removal_and_before_the_tool_s_last_box() -> None:
    """j-0425: the order the owner's run showed - our box, then Inno's own completion box."""
    code = _code()
    post = code[code.index("CurUninstallStep = usPostUninstall") :]
    post = post[: post.index("end;")]

    assert "ShowDone();" in post, "our closing box is not shown after the removal"


def test_the_licence_question_cannot_stop_a_silent_uninstall() -> None:
    """j-0425: /SILENT and /VERYSILENT must not wait on a question, and silence keeps the licence."""
    code = _code()
    ask2 = code[code.index("function AskDeleteLicence(): Boolean;") : code.index("procedure ShowDone();")]

    assert "SuppressibleMsgBox(" in ask2, "a box from MsgBox is never suppressed in a silent run"
    assert "IDNO)" in ask2, "the suppressed answer must be NO - keep the licence"
    assert "if UninstallSilent then" in ask2 and "Result := False" in ask2
    assert "MB_DEFBUTTON2" in ask2, "No must stay the default for a person answering it"


def test_the_progress_and_the_failure_boxes_are_left_to_inno() -> None:
    """Only the completion text is cut: the warnings Inno shows carry facts we must not drop."""
    for key in ("UninstalledMost", "UninstalledAndNeedsRestart"):
        assert key not in _message_keys(), f"{key} is overridden - its warning would be lost"


def _rendered_code_messages() -> list[str]:
    """Every MsgBox in [Code], as Inno would show it: literals joined, folder rendered."""
    import sys

    sys.path.insert(0, str(ROOT))
    from src.secure_config import _config_dir

    code = _code()
    folder = str(_config_dir())
    out: list[str] = []
    for match in re.finditer(r"MsgBox\(\s*", code):
        span = code[match.end() :]
        cut = len(span)
        deep = 0
        quoted = False
        for k, ch in enumerate(span):
            if ch == "'":
                quoted = not quoted
            elif not quoted:
                if ch == "(":
                    deep += 1
                elif ch == ")":
                    deep -= 1
                elif ch == "," and deep == 0:
                    cut = k
                    break
        expr = span[:cut]
        expr = expr.replace("LicenceFolder()", "'__FOLDER__'").replace("#13#10", "'\n'")
        text = "".join(re.findall(r"'((?:[^']|'')*)'", expr))
        out.append(text.replace("__FOLDER__", folder))
    return out


def test_no_message_a_buyer_reads_carries_an_inno_token() -> None:
    """j-0427: a token shown literally is d-0295. No message may contain one after rendering."""
    for line in _message_lines():
        key, _, value = line.partition("=")
        assert "{%" not in value, f"{key} would show an environment constant literally"
        assert "%1" not in value, f"{key} would show a parameter literally"
        # j-0425/d-0301: no brace form is allowed here. {%NAME} does not expand, and {code:...} was
        # accepted by the compiler and then printed literally in the real run.
        assert "{" not in value and "}" not in value, f"{key} carries a brace token Inno will show literally"
    # Separators are normalised first: the .iss joins with a backslash because it is Windows-only,
    # while Path joins with the host's separator - on the Linux runner the two differed by that
    # alone (the same failure 1e032a42 fixed in the sibling test).
    expected = os.path.normcase(os.path.normpath(str(_config_dir()))).replace("\\", "/")
    rendered = os.path.normcase(os.path.normpath(_render("{%LOCALAPPDATA}\\TanCat"))).replace("\\", "/")
    assert rendered == expected, f"the folder our code names is {rendered!r}, but the product uses {expected!r}"
    for text in _rendered_code_messages():
        assert "{%" not in text and "}" not in text, f"a box would show a constant literally: {text}"


def test_box_2_asks_about_the_licence_after_box_1_yes_and_defaults_to_no() -> None:
    """j-0424: BOX 2 asks after Inno's own Yes - from usUninstall, not from InitializeUninstall.

    d-0294: Inno calls InitializeUninstall BEFORE it shows its confirmation, so a question put
    there came first. The order is pinned in tests/test_uninstaller_order.py; here the words.
    """
    code = _code()
    ask2 = code[code.index("function AskDeleteLicence(): Boolean;") : code.index("procedure ShowDone();")]
    branch = code[code.index("CurUninstallStep = usUninstall") : code.index("CurUninstallStep = usPostUninstall")]

    assert "Do you also want to delete your licence and your saved settings?" in ask2
    assert "'They are kept in ' + LicenceFolder() + '.'" in ask2, "the folder is not named in BOX 2"
    assert "mbConfirmation, MB_YESNO or MB_DEFBUTTON2" in ask2, "No must be the default in BOX 2"
    assert "DeleteLicenceWanted := AskDeleteLicence();" in branch
    assert "AskRemove" not in code, "the old extra box is back in [Code]"


def test_the_delete_happens_only_on_the_yes_in_box_2() -> None:
    """The one DelTree is guarded by the flag BOX 2 alone sets."""
    code = _code()

    assert code.count("DelTree(") == 1
    assert "if DeleteLicenceWanted then" in code[code.index("CurUninstallStep = usUninstall") :]
    assert "DeleteLicenceWanted := AskDeleteLicence();" in code


def test_the_kept_text_prints_the_folder_on_its_own_line() -> None:
    """j-0424, carried to j-0425: the kept text prints the folder on a line of its own."""
    code = _code()
    done = code[code.index("procedure ShowDone();") : code.index("function NeedsAddPath")]

    assert "'Your licence and your saved settings are still on this machine, in this folder:' + #13#10 +" in done
    assert "LicenceFolder() + #13#10 + #13#10 +" in done, "the folder is not on its own line"


def test_no_uninstall_code_path_builds_a_form() -> None:
    """The compile-versus-runtime lesson, as a test: no form, no custom form, ever again (d-0287)."""
    code = _code()

    assert "TSetupForm" not in code, "uninstall code creates a TSetupForm again - it compiles and dies at run time"
    assert "CreateCustomForm" not in code, "CreateCustomForm does not exist in uninstall code"
    assert "TNewCheckBox" not in code and "TNewButton" not in code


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
