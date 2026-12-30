"""t-1821 (q-0438, q-0434): the site is published from a manifest, and a run cannot write into it.

Two connected faults.

**The publish was a folder copy.** ``.github/workflows/pages-deploy.yml`` staged the site with
``cp -r landing/. _site/`` and no exclusions, so anything sitting in ``landing/`` went public - an
internal file reached the site twice that way. The deploy now runs
``scripts/maintenance/publish_site.py``, which copies only the paths named in
``landing/site.manifest.json`` and refuses, by name, any file it finds that the manifest does not
name (and any entry it names that does not exist).

**A run could write into that folder.** ``TANCAT_WORKSPACE=landing`` (the variable name since j-0411) put ``evidence/`` and
``generated_tests/`` beside the pages, and the copy would publish both. The cause is fixed, not the
symptom: the storage layer **refuses** a workspace that resolves inside the checkout's published
``landing/`` folder, so nothing is written there at all. The manifest is then a second, independent
boundary.

What is held here:

* an unlisted file in ``landing/`` is refused by the publish step, and named - one test for each of
  the three shapes the brief asked for (``.md``, ``.json``, ``.txt``);
* a listed file still publishes, and the manifest itself never does;
* a manifest entry with no file behind it is refused, and named;
* the deploy workflow still stages from the manifest (no folder copy can come back silently);
* the manifest lists exactly the tracked files of ``landing/``, so it cannot rot;
* a workspace inside ``landing/`` is refused with a sentence naming the fix, and an ordinary
  workspace is untouched.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LANDING = REPO_ROOT / "landing"
MANIFEST = LANDING / "site.manifest.json"
SCRIPT = REPO_ROOT / "scripts" / "maintenance" / "publish_site.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pages-deploy.yml"


def _run_script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A tiny landing folder with its own manifest: two files that may go out."""
    source = tmp_path / "landing"
    source.mkdir()
    (source / "index.html").write_text("<html>home</html>", encoding="utf-8")
    (source / "fonts").mkdir()
    (source / "fonts" / "inter.woff2").write_bytes(b"wOF2data")
    (source / "site.manifest.json").write_text(
        json.dumps({"publish": ["index.html", "fonts/inter.woff2"]}), encoding="utf-8"
    )
    return source


# ---------------------------------------------------------------------------
# Rule 1: only what the manifest names is published
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("planted", ["internal-notes.md", "draft.json", "scratch.txt"])
def test_an_unlisted_file_is_refused_and_named(site: Path, tmp_path: Path, planted: str) -> None:
    """The brief's three shapes: a .md, a .json and a .txt."""
    (site / planted).write_text("not for the public", encoding="utf-8")
    dest = tmp_path / "_site"

    result = _run_script("--source", str(site), "--dest", str(dest))

    assert result.returncode != 0, "the publish step accepted a file the manifest does not name"
    assert planted in result.stderr, result.stderr
    assert "not named in its manifest" in result.stderr
    assert not dest.exists() or not any(dest.iterdir()), "a refused publish must copy nothing"


def test_all_three_planted_files_are_named_in_one_refusal(site: Path, tmp_path: Path) -> None:
    """One run, three leaks: the message names every one, so nobody fixes them one deploy at a time."""
    for planted in ("internal-notes.md", "draft.json", "scratch.txt"):
        (site / planted).write_text("x", encoding="utf-8")

    result = _run_script("--source", str(site), "--dest", str(tmp_path / "_site"))

    assert result.returncode != 0
    for planted in ("internal-notes.md", "draft.json", "scratch.txt"):
        assert planted in result.stderr, f"{planted} was not named:\n{result.stderr}"


def test_the_tracked_landing_folder_passes_its_own_manifest() -> None:
    """The real manifest and the real folder agree: the deploy step is green as it stands."""
    result = _run_script("--check")

    assert result.returncode == 0, result.stderr
    assert "file(s) named in landing/site.manifest.json" in result.stdout


def test_a_listed_file_still_publishes(site: Path, tmp_path: Path) -> None:
    dest = tmp_path / "_site"

    result = _run_script("--source", str(site), "--dest", str(dest))

    assert result.returncode == 0, result.stderr
    assert (dest / "index.html").read_text(encoding="utf-8") == "<html>home</html>"
    assert (dest / "fonts" / "inter.woff2").read_bytes() == b"wOF2data"


def test_the_manifest_itself_is_never_published(site: Path, tmp_path: Path) -> None:
    dest = tmp_path / "_site"

    assert _run_script("--source", str(site), "--dest", str(dest)).returncode == 0

    assert not (dest / "site.manifest.json").exists(), "the list is not content"


def test_a_manifest_entry_with_no_file_is_refused_and_named(site: Path, tmp_path: Path) -> None:
    """A stale entry hides a broken page: refuse it rather than deploy a site with a 404 inside."""
    (site / "index.html").unlink()

    result = _run_script("--source", str(site), "--dest", str(tmp_path / "_site"))

    assert result.returncode != 0
    assert "index.html" in result.stderr
    assert "do not exist on disk" in result.stderr


def test_the_manifest_lists_every_tracked_file_of_landing() -> None:
    """The manifest cannot rot: it is exactly the tracked files, minus itself."""
    tracked = subprocess.run(
        ["git", "ls-files", "landing"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    expected = sorted(path[len("landing/") :] for path in tracked if path != "landing/site.manifest.json")
    listed = sorted(json.loads(MANIFEST.read_text(encoding="utf-8"))["publish"])

    assert listed == expected, (
        "landing/site.manifest.json and the tracked files of landing/ disagree; add or remove the "
        f"path deliberately. Only in the manifest: {sorted(set(listed) - set(expected))}; only on "
        f"disk: {sorted(set(expected) - set(listed))}"
    )


def test_the_deploy_still_stages_from_the_manifest() -> None:
    """The premise cannot go quiet: the workflow runs the script, and no folder copy is back."""
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "scripts/maintenance/publish_site.py" in workflow
    assert "cp -r landing/." not in workflow, "the blind folder copy is back"
    assert "_site" in workflow


def test_the_exclusion_comment_names_no_exhaustive_list() -> None:
    """The old comment listed seven internal directories when docs/ had sixteen (q-0438 part 2)."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    mkdocs = (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")

    for text, name in ((workflow, "pages-deploy.yml"), (mkdocs, "mkdocs.yml")):
        assert "docs/user/" in text, name
        for stale in ("docs/private", "docs/sessions", "docs/specs", "docs/plans", "docs/archived"):
            assert stale not in text, f"{name} still enumerates internal directories: {stale}"

    assert "docs_dir: docs/user" in mkdocs


# ---------------------------------------------------------------------------
# Rule 2: a run cannot write into the published folder
# ---------------------------------------------------------------------------


def _checkout_with_a_site(tmp_path: Path) -> Path:
    """A root that looks like this checkout: a landing/ folder with a real index.html in it."""
    root = tmp_path / "checkout"
    (root / "landing").mkdir(parents=True)
    (root / "landing" / "index.html").write_text("<html></html>", encoding="utf-8")
    return root


@pytest.mark.parametrize("workspace", ["landing", "landing/evidence", "landing/generated_tests"])
def test_a_workspace_inside_landing_is_refused(tmp_path: Path, workspace: str) -> None:
    """The cause: no run may aim at the published folder, however the name is spelled."""
    from src.storage import init_storage, reset_storage

    root = _checkout_with_a_site(tmp_path)
    try:
        with pytest.raises(ValueError) as raised:
            init_storage(root=root, workspace=workspace)

        message = str(raised.value)
        assert "inside landing/" in message
        assert "TANCAT_WORKSPACE" in message
        assert not (root / "landing" / "evidence").exists(), "the refusal must not create anything first"
    finally:
        reset_storage()


def test_an_ordinary_workspace_is_untouched(tmp_path: Path) -> None:
    from src.storage import init_storage, reset_storage

    root = _checkout_with_a_site(tmp_path)
    try:
        backend = init_storage(root=root, workspace="landing-area")
        assert backend.generated_tests_dir().is_dir()
        assert (root / "landing-area" / "evidence").is_dir()

        default = init_storage(root=root, workspace="default")
        assert default.evidence_dir().is_dir()
    finally:
        reset_storage()


def test_a_folder_named_landing_without_a_site_is_allowed(tmp_path: Path) -> None:
    """The rule is about the published site, not about the word: a buyer's own landing/ is theirs."""
    from src.storage import init_storage, reset_storage

    root = tmp_path / "plain"
    (root / "landing").mkdir(parents=True)  # no index.html: not a published site
    try:
        backend = init_storage(root=root, workspace="landing")
        assert backend.evidence_dir().is_dir()
    finally:
        reset_storage()


def test_the_cli_turns_the_refusal_into_one_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`tancat run` with TANCAT_WORKSPACE=landing: exit 2 and one line, not a traceback."""
    from src.cli.headless import EXIT_CONFIG_ERROR, build_parser, run

    monkeypatch.setenv("AITEST_SELF_TEST", "1")
    root = _checkout_with_a_site(tmp_path)
    args = build_parser().parse_args(
        [
            "--story",
            "a visitor opens the page",
            "--url",
            "http://localhost:9",
            "--workspace",
            "landing",
            "--provider",
            "openai-local",
            "--storage-root",
            str(root),
        ]
    )

    code = run(args)

    err = capsys.readouterr().err
    assert code == EXIT_CONFIG_ERROR, f"exit {code}: {err}"
    assert "Traceback" not in err
    assert "inside landing/" in err
