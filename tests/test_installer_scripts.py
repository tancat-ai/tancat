"""t-1648: the Windows installer's shape, held by tests.

The installer is a buyer's first contact with the product, so the rules that matter are
mechanical and belong in a test rather than in a review: no prompts, per-user install,
the user PATH, an uninstall that asks before touching anything the buyer made, no
traceback in the low-code path, and no claim that signing removes SmartScreen.

These read the scripts as text. Nothing here runs PowerShell or Inno Setup, so the suite
stays fast and works on any platform.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALLER = REPO_ROOT / "scripts" / "installer"
BOOTSTRAP = INSTALLER / "bootstrap.ps1"
INNO = INSTALLER / "tancat.iss"
BUILD = INSTALLER / "build.ps1"
LAUNCHER = INSTALLER / "TanCat.cmd"
INSTALL_PAGE = REPO_ROOT / "landing" / "install.html"
PDF_SOURCE = REPO_ROOT / "docs" / "implementation" / "tancat-pro-install-and-licence.html"


#: The one address the page may link: it resolves to the newest release that carries the asset.
LATEST_RELEASE_URL = "https://github.com/tancat-ai/tancat/releases/latest/download/TanCat-Setup.exe"


def _strip_comments(text: str) -> str:
    """Installer text with ;-comment lines and { ... } Pascal comments removed."""
    import re

    lines = [line for line in text.splitlines() if not line.lstrip().startswith(";")]
    return re.sub(r"\{[^}]*\}", " ", "\n".join(lines))


def _said(text: str) -> str:
    """The installer's own words: the [Messages] values and the MsgBox strings, no comments."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(";"))


def _read(path: Path) -> str:
    assert path.is_file(), f"{path} is missing"
    return path.read_text(encoding="utf-8")


def test_the_three_scripts_and_the_launcher_exist() -> None:
    for path in (BOOTSTRAP, INNO, BUILD, LAUNCHER):
        assert path.is_file(), f"the installer is missing {path.name}"


def test_the_bootstrap_never_prompts() -> None:
    """A buyer double-clicks; anything that waits for typed input hangs a double-click."""
    text = _read(BOOTSTRAP)
    for prompt in ("Read-Host", "-Confirm", "PromptForChoice", "pause"):
        assert prompt not in text, f"bootstrap.ps1 prompts with {prompt!r}"


def test_the_bootstrap_uses_uv_as_the_engine() -> None:
    """uv installs Python and the package; the installer must not bundle either."""
    text = _read(BOOTSTRAP)
    assert "https://astral.sh/uv/install.ps1" in text, "the official uv installer is not used"
    assert "tool install" in text or "tool', 'install'" in text, "the bootstrap does not run uv tool install"
    assert "tool upgrade" in text or "tool', 'upgrade'" in text, "the bootstrap has no upgrade path"
    for bundled in ("pyinstaller", "nuitka", "python-3.14-embed"):
        assert bundled not in text.lower(), f"the installer bundles an interpreter: {bundled}"


def test_the_bootstrap_runs_the_commands_that_exist() -> None:
    """install-browser and ui are real today; setup, start and doctor are not."""
    text = _read(BOOTSTRAP)
    assert "'install-browser'" in text
    assert "'ui'" in text
    # uv's own subcommands are fair game (tool uninstall is how a broken tool env is
    # repaired). What must not appear is a tancat command that does not exist.
    for invented in ("tancat setup", "tancat start", "tancat doctor", "tancat uninstall"):
        assert invented not in text, f"the bootstrap calls a command that does not exist: {invented}"


def test_failures_give_three_sentences_and_a_log() -> None:
    """One sentence on what failed, one on why, one on the fix; details in a file."""
    text = _read(BOOTSTRAP)
    assert "function Stop-WithHelp" in text
    for label in ("What failed:", "Why:", "Fix:", "The details are in:"):
        assert label in text, f"the failure message has no {label!r}"
    assert "TanCat\\logs" in text or "TanCat\\\\logs" in text, "failures are not logged under LOCALAPPDATA"


def test_the_install_is_per_user_and_on_the_user_path() -> None:
    text = _read(INNO)
    assert "PrivilegesRequired=lowest" in text, "the installer asks for administrator rights"
    assert "DefaultDirName={localappdata}" in text, "the install is not per user"
    assert 'ValueName: "Path"' in text and "HKEY_CURRENT_USER" in text, "the user PATH is not set"
    assert "{group}" in text, "there is no Start-menu shortcut"
    assert "UninstallDisplayName" in text, "there is no Add/Remove Programs entry"


def test_the_installer_stops_and_restarts_only_our_process() -> None:
    text = _read(INNO)
    assert "app.pid" in text, "the installer does not track the app's process"
    assert "taskkill" in text
    assert "/IM " not in text, "the installer kills by image name, which takes every python.exe with it"
    assert "/PID " in text, "the installer does not kill by the process id bootstrap wrote"


def test_the_uninstaller_asks_before_removing_the_licence() -> None:
    """j-0421: one message box before the removal, and it says the licence is kept (d-0287)."""
    text = _read(INNO)

    assert "InitializeUninstall" in text
    assert "ConfirmUninstall=" in text, "Inno's own confirmation is not switched off"
    assert "AskDeleteLicence" in text, "BOX 2 is not asked from [Code]"
    assert "MB_YESNO or MB_DEFBUTTON2" in text, "the boxes must be Yes/No with No as the default"
    assert "TSetupForm" not in _strip_comments(text), "a form is back in uninstall code - it dies at run time"


def test_the_build_reports_a_hash_and_refuses_without_inno() -> None:
    text = _read(BUILD)
    assert "Get-FileHash" in text and "SHA256" in text, "the build does not print a SHA-256"
    assert "Inno Setup 6 is not installed" in text, "the build does not explain the missing compiler"
    assert "exit 2" in text, "a missing compiler is not a clean, non-zero exit"


def test_the_docs_give_the_download_the_hash_and_the_smartscreen_path() -> None:
    for page in (INSTALL_PAGE, PDF_SOURCE):
        text = _read(page)
        assert "TanCat-Setup.exe" in text, f"{page.name} does not name the download"
        assert "SHA-256" in text, f"{page.name} does not mention the hash"
        assert "Run anyway" in text and "More info" in text, f"{page.name} does not give the SmartScreen path"
        assert "bootstrap.ps1" in text, f"{page.name} does not give the command path"


def test_the_docs_do_not_promise_that_signing_removes_the_warning() -> None:
    for page in (INSTALL_PAGE, PDF_SOURCE):
        text = _read(page).lower()
        assert "does not remove that warning" in text
        for wrong in ("signed, so windows will not warn", "no warning once signed"):
            assert wrong not in text, f"{page.name} claims signing removes SmartScreen"


def test_the_payloads_are_pinned_to_one_line_ending() -> None:
    """d-0212: without the pin, a CRLF checkout and an LF checkout build different files."""
    attributes = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    for pattern in ("scripts/installer/*.ps1", "scripts/installer/*.cmd"):
        line = next((ln for ln in attributes.splitlines() if ln.startswith(pattern)), None)
        assert line is not None, f"{pattern} is not pinned in .gitattributes"
        assert "eol=crlf" in line, f"{pattern} is not pinned to CRLF: {line!r}"


def test_the_build_is_reproducible_in_content_and_time() -> None:
    """t-1669: line endings AND timestamps decide the installer's bytes.

    The payload pin handles the first. The second is the compiler embedding each source
    file's time, which made three checkouts of one commit build three installers; build.ps1
    stages the payloads at a fixed path and normalises their timestamps.
    """
    text = _read(BUILD)
    assert "staging" in text, "the build no longer stages the payloads at a fixed path"
    assert "LastWriteTimeUtc" in text, "the build no longer normalises the payload timestamps"


def test_concurrent_builds_cannot_share_a_staging_folder() -> None:
    """d-0214: one fixed staging path made two builds collide, with a raw Windows error."""
    text = _read(BUILD)
    assert "tancat-installer-build-" in text, "the staging folder is not unique per process"
    assert "finally" in text, "the staging folder is not cleaned up on every path"
    readme = (INSTALLER / "README.md").read_text(encoding="utf-8")
    assert "amended" in readme, "the README still says the installer creates the release"


def test_the_pages_carry_a_fingerprint_block() -> None:
    """d-0208: the page promised a SHA-256 and printed none.

    The value now comes from a marked block that a script rewrites from the built file, so a page
    that offers a download either names its fingerprint or says the build is not published yet.
    """
    for page in (INSTALL_PAGE, PDF_SOURCE):
        text = _read(page)
        assert "<!-- fingerprint:start -->" in text, f"{page.name} has no fingerprint block"
        assert "<!-- fingerprint:end -->" in text, f"{page.name} has an unclosed fingerprint block"
        block = text[text.index("<!-- fingerprint:start -->") : text.index("<!-- fingerprint:end -->")]
        has_hash = re.search(r"\b[0-9A-Fa-f]{64}\b", block) is not None
        assert has_hash or "not published yet" in block, (
            f"{page.name} offers a download but neither prints a fingerprint nor says it is unpublished"
        )
        assert "printed beside the download" not in text, (
            f"{page.name} promises a value beside the download instead of printing it"
        )


def test_the_sentence_beside_the_block_names_no_link() -> None:
    """t-1688: "belongs to the exact file the download link serves" - there is no link.

    The sentence has to be true now and stay true when a download link is added, so it names the
    file, not a delivery mechanism.
    """
    sentence = re.compile(
        r"<strong[^>]*>Check the file\.</strong> That fingerprint belongs to <code[^>]*>TanCat-Setup\.exe</code> "
        r"and to no other file\."
    )
    for page in (INSTALL_PAGE, PDF_SOURCE):
        text = _read(page)
        assert "download link" not in text, f"{page.name} still names a download link"
        assert "exact file the download" not in text, f"{page.name} still pins the hash to the download"
        assert sentence.search(text), f"{page.name} does not name TanCat-Setup.exe in the file-check sentence"
        assert "TanCat-Setup-" not in text, f"{page.name} names a versioned installer asset"
        assert "releases/download/v" not in text, f"{page.name} names a versioned download URL"
        assert "Check the file." in text, f"{page.name} does not carry the file-check heading"
        # t-1695: the link exists now, and the rule is that it can only be the one address that
        # always resolves to the asset: the latest release's copy of TanCat-Setup.exe.
        for href in re.findall(r'href="([^"]+)"', text):
            if "TanCat-Setup" in href:
                assert href == LATEST_RELEASE_URL, (
                    f"{page.name} links {href}; the only permitted download address is {LATEST_RELEASE_URL}"
                )


def test_the_block_carries_the_version_and_the_build_date() -> None:
    """t-1688: the generated block dropped both, so the page never said which build it prints."""
    for page in (INSTALL_PAGE, PDF_SOURCE):
        text = _read(page)
        block = text[text.index("<!-- fingerprint:start -->") : text.index("<!-- fingerprint:end -->")]
        assert re.search(r"version \d+\.\d+\.\d+", block), f"{page.name}: no version in the block"
        if "not published yet" in block:
            assert not re.search(r"\b[0-9A-Fa-f]{64}\b", block), f"{page.name}: unpublished build prints a hash"
            continue
        # t-1712: once the asset is on a release the block dates the upload; before that, the build.
        dated = re.search(r"(built \d{1,2} [A-Z][a-z]+ \d{4}|published \d{4}-\d{2}-\d{2})", block)
        assert dated, f"{page.name}: no build or upload date in the block"


def test_the_pages_agree_with_the_artifact_record() -> None:
    """The CI shape: no artefact is built there, so the committed page is checked against the record.

    t-1712: the record now has two named states. When ``release`` is uploaded the page must carry
    the *served* file's hash; otherwise it carries the build's, or says nothing is published.
    """
    record = INSTALLER / "artifact.json"
    assert record.is_file(), "scripts/installer/artifact.json is missing"
    data = json.loads(record.read_text(encoding="utf-8"))
    assert data.get("note"), "artifact.json does not say it is generated"
    build = data.get("build") or {}
    release = data.get("release") or {}

    if release.get("state") == "uploaded":
        expected = (release["sha256"], release["version"])
    elif build.get("state") == "built":
        expected = (build["sha256"], build["version"])
    else:
        for page in (INSTALL_PAGE, PDF_SOURCE):
            assert "not published yet" in _read(page), f"{page.name} claims a build that does not exist"
        return

    for page in (INSTALL_PAGE, PDF_SOURCE):
        text = _read(page)
        assert expected[0] in text, f"{page.name} does not carry the recorded SHA-256"
        assert expected[1] in text, f"{page.name} does not carry the recorded version"


def test_the_build_calls_the_writer_and_claims_nothing_manual() -> None:
    """t-1688: the build never ran the writer, and its closing text asked a person to paste a hash."""
    text = _read(BUILD)
    assert "write_fingerprint.py" in text, "build.ps1 does not call the fingerprint writer"
    assert "paste" not in text.lower(), "build.ps1 still asks a person to paste the hash somewhere"


def test_the_fingerprint_writer_reads_the_built_file() -> None:
    """The value is derived, never typed: the script hashes the artefact it is given."""
    script = INSTALLER / "write_fingerprint.py"
    assert script.is_file(), "scripts/installer/write_fingerprint.py is missing"
    text = script.read_text(encoding="utf-8")
    assert "hashlib.sha256" in text, "the writer does not hash a file"
    assert "fingerprint:start" in text, "the writer does not know the block it rewrites"


def test_ci_runs_the_fingerprint_check() -> None:
    """d-0228: CI must run --check against artifact.json (no dist/ needed there)."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/installer/write_fingerprint.py --check" in workflow


def test_the_fingerprint_matches_the_built_file_when_it_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The writer hashes the build file it is given and puts that value on every page.

    Independent of a developer's gitignored dist/TanCat-Setup.exe: a stale local
    build used to redden the suite against the recorded release (d-0228). Uses a
    temporary build, temporary pages and a temporary artifact record instead.
    """
    import hashlib
    import importlib.util
    import sys

    writer = INSTALLER / "write_fingerprint.py"
    spec = importlib.util.spec_from_file_location("write_fingerprint_t2004", writer)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    pages = []
    for name in ("install.html", "pdf-source.html"):
        page = tmp_path / name
        page.write_text("<!-- fingerprint:start -->old<!-- fingerprint:end -->\n", encoding="utf-8")
        pages.append(module.Page(page, "tiny", "mono"))
    record = tmp_path / "artifact.json"
    setup = tmp_path / "TanCat-Setup.exe"
    setup.write_bytes(b"a fresh local installer fixture")
    monkeypatch.setattr(module, "PAGES", tuple(pages))
    monkeypatch.setattr(module, "ARTIFACT", record)
    monkeypatch.setattr(module, "project_version", lambda: "9.9.9")

    assert module.main(["--setup", str(setup)]) == 0
    expected = hashlib.sha256(setup.read_bytes()).hexdigest().lower()
    for page in pages:
        assert expected in page.path.read_text(encoding="utf-8").lower(), page.path.name
    saved = json.loads(record.read_text(encoding="utf-8"))
    assert saved["build"]["sha256"] == expected


def test_one_launch_path_only() -> None:
    """d-0209: two starters raced over one uv tool install."""
    text = _read(INNO)
    assert "postinstall" in text, "the wizard's postinstall entry is gone"
    assert "StartAppAfterInstall" not in text, "the second start path is back"


def test_the_uninstall_names_the_whole_folder_and_defaults_to_keep() -> None:
    """d-0210 asked about 'the licence'; j-0424 offers to delete it only on a Yes in BOX 2."""
    text = _read(INNO)
    code = _strip_comments(text)

    # j-0429: BOX 1 asks one thing and never mentions the licence; the kept fact is BOX 3's, and
    # the folder is named by BOX 2 and BOX 3.
    assert "Your licence and your saved settings are still on this machine, in this folder:" in text, (
        "our closing box must say what is kept"
    )
    for jargon in ("local config key", "last-run record", "doctor log", "all of its components"):
        assert jargon not in _said(text), f"the uninstall flow still uses the internal word {jargon!r}"
    assert "LicenceFolder()" in text, "the boxes do not name the folder"
    assert code.count("DelTree(") == 1, "there must be one delete, the one BOX 2 gates"
    assert "if DeleteLicenceWanted then" in code


def test_the_uninstall_removes_the_path_entry_it_added() -> None:
    """d-0211: the entry was added and never removed."""
    text = _read(INNO)
    assert "RemoveFromUserPath" in text, "there is no PATH cleanup"
    assert "RegWriteExpandStringValue" in text, "the cleaned PATH is never written back"
    assert "StripPathEntry" in text, "the cleanup does not remove exactly one segment"


def test_the_artefact_has_a_home() -> None:
    """t-1669, t-1714: the instructions must name the address the page actually links.

    The first version accepted a versioned asset and a versioned address; the page links the fixed
    name on the latest release, so following the old text would have produced a 404 that --check
    could not see. d-0237: the release instructions must not name a versioned asset or URL at all.
    """
    readme = INSTALLER / "README.md"
    assert readme.is_file(), "scripts/installer/README.md is missing"
    text = readme.read_text(encoding="utf-8")
    assert LATEST_RELEASE_URL in text, "the README does not give the address the page links"
    assert "TanCat-Setup-" not in text, "the README names a versioned installer asset"
    assert "releases/download/v" not in text, "the README names a versioned download URL"
    assert "--from-release" in text, "the README does not name the step that follows an upload"

    record = json.loads((INSTALLER / "artifact.json").read_text(encoding="utf-8"))
    release = record.get("release") or {}
    if release.get("state") == "uploaded" and release.get("tag"):
        assert f"`{release['tag']}`" in text, "the README does not name the uploaded release tag"

    build = _read(BUILD)
    assert "releases/latest/download/TanCat-Setup.exe" in build, (
        "the build output does not name the address the page links"
    )
    assert "--from-release" in build, "the build output does not name the step that follows an upload"
    assert "TanCat-Setup-" not in build, "the build output names a versioned installer asset"
    assert "releases/download/v" not in build, "the build output names a versioned download URL"


@pytest.mark.parametrize("planted", ["README.md", "build.ps1"])
def test_a_concrete_versioned_asset_in_release_instructions_fails_the_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, planted: str
) -> None:
    """j-0490 blocker: a concrete TanCat-Setup-0.1.2.exe must fail, not pass a placeholder regex."""
    installer = tmp_path / "installer"
    installer.mkdir()
    readme = (INSTALLER / "README.md").read_text(encoding="utf-8")
    build_text = (BUILD).read_text(encoding="utf-8")
    if planted == "README.md":
        old = "| asset | **`TanCat-Setup.exe`**"
        assert old in readme
        readme = readme.replace(old, "| asset | **`TanCat-Setup-0.1.2.exe`**", 1)
    else:
        old = "Release asset name: TanCat-Setup.exe"
        assert old in build_text
        build_text = build_text.replace(old, "Release asset name: TanCat-Setup-0.1.2.exe", 1)
    (installer / "README.md").write_text(readme, encoding="utf-8")
    (installer / "build.ps1").write_text(build_text, encoding="utf-8")
    (installer / "artifact.json").write_text(
        (INSTALLER / "artifact.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    module = sys.modules[__name__]
    monkeypatch.setattr(module, "INSTALLER", installer)
    monkeypatch.setattr(module, "BUILD", installer / "build.ps1")

    with pytest.raises(AssertionError, match="versioned installer asset"):
        test_the_artefact_has_a_home()


def test_the_bootstrap_reports_a_uv_resolution_failure_with_uvs_own_reason() -> None:
    """j-0571: 'No solution found' is a package/Python mismatch, not a proxy problem."""
    text = _read(BOOTSTRAP)
    assert "function Get-UvResolutionReason" in text
    helper = text[text.index("function Get-UvInstallFailure") : text.index("function Find-Uv")]
    no_solution = helper[helper.index("No solution found") : helper.index("Build failures")]
    assert "no wheels with a matching platform tag" in no_solution
    assert "Get-UvResolutionReason" in no_solution
    assert "uv reported:" in no_solution
    assert "proxy" not in no_solution.lower(), "a missing wheel must not be blamed on a proxy"
    assert "firewall" not in no_solution.lower(), "a missing wheel must not be blamed on a firewall"

    fallback = helper[helper.index("TanCat could not be installed.", helper.index("Build failures")) :]
    assert "uv could not download the packages, which is usually a proxy, a firewall or no internet." in fallback
    assert "Get-UvInstallFailure -Output $installOutput -Uv $uv" in text


def test_public_python_requirement_names_python_314_without_plus() -> None:
    """j-0571: the cap means Python 3.14, not '3.14 or newer' / '3.14+'."""
    files = (
        "README.md",
        "CONTRIBUTING.md",
        "docs/user/getting-started/install.md",
        "docs/implementation/tancat-pro-install-and-licence.html",
        "landing/index.html",
        "landing/install.html",
    )
    for relative in files:
        text = _read(REPO_ROOT / relative)
        assert "Python 3.14 or newer" not in text, f"{relative} still says 3.14 or newer"
        assert "Python 3.14+" not in text, f"{relative} still says Python 3.14+"
        assert "Python 3.14" in text, f"{relative} does not name Python 3.14"
    install = _read(REPO_ROOT / "docs/user/getting-started/install.md")
    assert 'requires-python = ">=3.14,<3.15"' not in install, "install still shows pyproject jargon"
    assert "Python 3.14 is required (3.15 is not supported yet)." in install


def test_the_bootstrap_pins_the_tool_environment_to_python_314() -> None:
    """j-0574: a stale uv-managed 3.15 must not be reused by install or upgrade."""
    text = _read(BOOTSTRAP)
    match = re.search(r"\$script:ToolPython\s*=\s*'([^']+)'", text)
    assert match is not None, "bootstrap.ps1 has no shared $script:ToolPython value"
    assert match.group(1) == "3.14", f"the shared tool Python is {match.group(1)!r}, not 3.14"

    install_line = next(line for line in text.splitlines() if "& $uv tool install" in line)
    upgrade_line = next(line for line in text.splitlines() if "& $uv tool upgrade" in line)
    for label, line in (("install", install_line), ("upgrade", upgrade_line)):
        assert "--python $script:ToolPython" in line, f"uv tool {label} does not pin --python 3.14: {line!r}"
    assert "--reinstall" not in upgrade_line and "--force" not in upgrade_line, (
        "upgrade forces a reinstall instead of reusing a working 3.14 environment"
    )

    helper = text[text.index("function Get-UvInstallFailure") : text.index("function Find-Uv")]
    assert helper.count("--python $script:ToolPython") >= 2, "the by-hand Fix strings lost the Python 3.14 pin"
    assert "uv tool upgrade --python $script:ToolPython 'tancat[pdf,ocr]'" in text, (
        "the upgrade Fix text lost the Python 3.14 pin or the PDF/OCR extras"
    )
    # Literal by-hand command forms are documented for a reader.
    assert 'uv tool install --python 3.14 "tancat[pdf,ocr]"' in text
    assert 'uv tool upgrade --python 3.14 "tancat[pdf,ocr]"' in text


def test_the_bootstrap_installs_the_pdf_and_ocr_extras_for_wheel_and_published_package() -> None:
    """j-0575: the Windows setup must install the extras that document mode needs."""
    text = _read(BOOTSTRAP)
    assert '$script:InstallSpec = "tancat[pdf,ocr] @ $PackageSpec"' in text, (
        "a local wheel is installed without the [pdf,ocr] extras"
    )
    assert '$script:InstallSpec = "tancat[pdf,ocr]"' in text, (
        "the published package is installed without the [pdf,ocr] extras"
    )
    assert "$script:InstallSpec = $PackageSpec" not in text
    assert '"tancat @ $PackageSpec"' not in text
    for command in ("& $uv tool install", "& $uv tool upgrade"):
        line = next(line for line in text.splitlines() if command in line)
        assert "--python $script:ToolPython $script:InstallSpec" in line, line


def test_the_install_docs_install_the_pdf_and_ocr_extras() -> None:
    """j-0575: every buyer install path names the extras and the extra-aware sync."""
    for relative in (
        "README.md",
        "docs/user/getting-started/install.md",
        "docs/user/guides/cli-and-ci.md",
        "docs/user/guides/support.md",
        "landing/install.html",
        "docs/implementation/tancat-pro-install-and-licence.html",
    ):
        text = _read(REPO_ROOT / relative)
        assert "tancat[pdf,ocr]" in text, f"{relative} does not install the PDF and OCR extras"
        assert "uv tool install tancat\n" not in text, f"{relative} still shows a plain tool install"
        assert "uv tool install tancat</code>" not in text, f"{relative} still shows a plain tool install"
    for relative in (
        "README.md",
        "docs/user/getting-started/install.md",
        "landing/install.html",
        "landing/index.html",
        "docs/implementation/tancat-pro-install-and-licence.html",
    ):
        text = _read(REPO_ROOT / relative)
        assert "uv sync --extra pdf --extra ocr" in text, f"{relative} still shows a plain uv sync"
    pyproject = _read(REPO_ROOT / "pyproject.toml")
    assert "air-gapped customer who doesn't need OCR" not in pyproject, (
        "the pyproject comment still says OCR is left out for air-gapped installs"
    )
    assert "Windows Setup program installs" in pyproject
