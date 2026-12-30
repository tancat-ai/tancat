"""One resolver, one run id, one folder (j-0430, audit t-1886).

The audit found one eval run scattering its files across four trees: packages in the script
checkout's ``generated_tests``, evidence and log in ``%TEMP%``, the database in the eval store,
and the store's own ``generated_tests`` empty. Now ``src.paths.run_paths`` decides every output
path of a run, and these tests hold the pieces together:

- a run's package, evidence, report and log share one folder named by one id, and ``run.json``
  carries the same id;
- the storage root is never ``Path.cwd()`` - with the env unset an installed copy writes under the
  user data folder, not wherever it was launched;
- the results database lives in the workspace, outside every run folder, so clearing a run's
  evidence leaves the results rows alone;
- the eval harness derives its defaults from ``--db`` (no more empty store folder);
- ``scripts/audit_paths.py`` fails on a planted writer and passes on the real tree.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.paths import (
    make_run_id,
    run_id_for_package,
    run_paths,
    storage_root,
)
from src.secure_config import data_dir

REPO_ROOT = Path(__file__).resolve().parent.parent


def _installed_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No storage env, no initialised singleton, only the isolated data dir the suite points at."""
    for name in ("TANCAT_STORAGE_ROOT", "AITEST_STORAGE_ROOT", "TANCAT_WORKSPACE", "TANCAT_DEV_STORAGE"):
        monkeypatch.delenv(name, raising=False)
    # A singleton initialised by an earlier test in this worker would outrank the env (it is the
    # explicit in-process answer); clear it so the env path under test is the one that answers.
    from src.storage import reset_storage

    reset_storage()
    return tmp_path


def test_one_run_is_one_folder_with_one_id(tmp_path: Path) -> None:
    paths = run_paths(kind="generate", slug="login flow", root=tmp_path, create=True)

    assert re.fullmatch(r"\d{8}-\d{6}-login-flow", paths.run_id), paths.run_id
    assert paths.run_dir == tmp_path / "runs" / paths.run_id  # the default workspace is the root
    assert paths.package_dir == paths.run_dir / "package"
    assert paths.evidence_dir == paths.run_dir / "evidence"
    assert paths.report_dir == paths.run_dir / "report"
    assert paths.log_file == paths.run_dir / "logs" / "run.log"

    record = json.loads(paths.run_json.read_text(encoding="utf-8"))
    assert record["run_id"] == paths.run_id
    assert record["run_dir"] == str(paths.run_dir)


def test_the_run_id_is_sortable_and_carries_no_path(tmp_path: Path) -> None:
    first = make_run_id("generate", "a story with / and : and \\ characters")
    assert re.match(r"^\d{8}-\d{6}-[a-z0-9-]+$", first), first
    assert first.startswith(first[:15] + "-a-story-with")
    assert "/" not in first and "\\" not in first


def test_the_root_is_the_user_data_folder_not_the_cwd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An installed copy must not write wherever it was launched from."""
    _installed_env(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    assert storage_root() == data_dir()
    assert storage_root() != Path.cwd()


def test_the_checkout_walk_is_only_a_dev_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    _installed_env(monkeypatch, Path())
    monkeypatch.setenv("TANCAT_DEV_STORAGE", "1")
    assert (storage_root() / "pyproject.toml").is_file(), "dev switch must point at this checkout"


def test_the_explicit_flag_beats_the_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TANCAT_STORAGE_ROOT", str(tmp_path / "env"))
    assert storage_root(tmp_path / "flag") == tmp_path / "flag"


def test_results_live_outside_the_run_folder_and_survive_an_evidence_clear(tmp_path: Path) -> None:
    paths = run_paths(kind="run", root=tmp_path, create=True)
    assert paths.results_db == tmp_path / "evidence" / "run_results.sqlite"
    assert paths.run_dir not in paths.results_db.parents

    paths.results_db.parent.mkdir(parents=True, exist_ok=True)
    paths.results_db.write_text("results", encoding="utf-8")
    (paths.evidence_dir / "shot.png").write_bytes(b"x")

    # Clearing the run's evidence (a later job's prune) leaves the results database alone.
    import shutil

    shutil.rmtree(paths.evidence_dir)
    assert paths.results_db.read_text(encoding="utf-8") == "results"
    assert paths.run_json.exists()


def test_the_generator_writes_its_package_into_a_run_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PipelineArtifactWriter(output_dir=None) owns a run: package, run.json, manifest run_id."""
    from src.orchestrator import PipelineRunResult
    from src.pipeline_writer import PipelineArtifactWriter
    from src.storage import reset_storage

    reset_storage()
    monkeypatch.setenv("TANCAT_STORAGE_ROOT", str(tmp_path))
    monkeypatch.delenv("TANCAT_WORKSPACE", raising=False)
    monkeypatch.delenv("TANCAT_DEV_STORAGE", raising=False)

    result = PipelineRunResult(final_code="def test_one():\n    assert True\n")
    writer = PipelineArtifactWriter()
    artifact = writer.write_run_artifacts(
        run_result=result, story_text="login flow", base_url="https://example.test", provider="p", model="m"
    )

    run_dir = Path(artifact.run_dir)
    assert run_dir.parent == tmp_path / "runs"
    assert Path(artifact.test_file_path).parent == run_dir / "package"
    assert (run_dir / "run.json").is_file()
    manifest = json.loads((run_dir / "package" / "package_manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_id"] == artifact.run_id
    assert run_id_for_package(Path(artifact.test_file_path).parent) == artifact.run_id
    reset_storage()


def test_package_evidence_follows_the_package_into_the_run_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from src.evidence_tracker import EvidenceTracker

    paths = run_paths(kind="generate", root=tmp_path, create=True)
    # Same page stand-in the other path-only EvidenceTracker tests use (test_b100_part2).
    tracker = EvidenceTracker(MagicMock(), "test_x", test_package_dir=paths.package_dir)
    assert Path(tracker.evidence_dir) == paths.evidence_dir


def test_the_eval_harness_defaults_follow_its_database_store(tmp_path: Path) -> None:
    """j-0430: the eval default that ignored --db is gone - package and evidence land in the run."""
    import scripts.eval.eval_harness as harness

    store = tmp_path / "eval_store"
    db = store / "evidence" / "run_results.sqlite"
    args = type(
        "Args", (), {"db": str(db), "test_output": None, "evidence_dir": None, "log": None, "run_group": "g1"}
    )()

    paths, db_path, package_dir, evidence_dir, log_path = harness._eval_run_paths(args)

    assert db_path == db
    assert paths.root == tmp_path and paths.workspace == "eval_store"
    assert package_dir == paths.package_dir
    assert evidence_dir == paths.evidence_dir
    assert log_path == paths.log_file
    assert paths.run_dir.parent == store / "runs"


def test_the_guard_catches_a_planted_writer_and_the_real_tree_is_clean(tmp_path: Path) -> None:
    import scripts.audit_paths as audit

    real = audit.run_audit()
    assert real.errors == []
    assert real.violations == [], [f"{v.file}:{v.line} {v.rule}" for v in real.violations]

    planted = tmp_path / "writer.py"
    planted.write_text(
        "from pathlib import Path\n"
        "def out():\n"
        "    return Path.cwd() / 'generated_tests' / 'pkg'\n"
        "def scratch():\n"
        "    import tempfile\n"
        "    return tempfile.mkdtemp()\n",
        encoding="utf-8",
    )
    found = audit.run_audit([str(tmp_path)])
    rules = {v.rule for v in found.violations}
    assert {"hardcoded-output-dir", "cwd-rooted", "writer-owned-temp"} <= rules, rules


def test_every_command_says_where_it_wrote() -> None:
    text = (REPO_ROOT / "src" / "paths.py").read_text(encoding="utf-8")
    assert "Run {self.run_id} written to {self.run_dir}" in text
    for rel in ("src/cli/headless.py", "src/cli/run_tests.py"):
        body = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "written to" in body or (
            rel == "src/cli/run_tests.py" and "Run saved. Results are in Evidence & Reports." in body
        ), f"{rel} does not print where the run went"
    harness = (REPO_ROOT / "scripts/eval/eval_harness.py").read_text(encoding="utf-8")
    assert "run_paths.where()" in harness, "the eval harness does not print where the run went"
