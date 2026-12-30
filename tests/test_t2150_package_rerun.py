"""t-2158: rerun truth - subset/no-match preserve the full package snapshot,
failed-only and self-heal persist the merged full suite, and stale sidecars do
not appear in a partial refresh.
"""

from __future__ import annotations

import json
import os
from argparse import Namespace
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.sqlite_persistence import SQLitePersistence


@pytest.fixture(autouse=True)
def _isolated_package_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from src.run_result_persistence import _reset_db
    from src.storage import init_storage, reset_storage

    local = tmp_path / "local"
    art = tmp_path / "artefacts"
    child_temp = tmp_path / "child-temp"
    child_temp.mkdir()
    monkeypatch.delenv("TANCAT_STORAGE_ROOT", raising=False)
    monkeypatch.delenv("AITEST_STORAGE_ROOT", raising=False)
    monkeypatch.delenv("TANCAT_DEV_STORAGE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(art))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    monkeypatch.setenv("AITEST_SELF_TEST", "1")
    monkeypatch.setenv("AITEST_FREE_TIER_RUNS", "50")
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(child_temp))
    for name in list(os.environ):
        if name.startswith("PYTEST_"):
            monkeypatch.delenv(name, raising=False)
    reset_storage()
    _reset_db()
    init_storage(workspace="default")
    yield tmp_path
    reset_storage()
    _reset_db()


def _make_package(
    root: Path, body: str, *, run_id: str = "20261221-133939-generate", with_conftest: bool = True
) -> Path:
    from src.generated_conftest import install_into

    run_dir = root / "artefacts" / "runs" / run_id
    package = run_dir / "package"
    package.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps({"run_id": run_id, "kind": "generate", "workspace": "default"}),
        encoding="utf-8",
    )
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": run_id,
                "run_id": run_id,
                "created_at": "2026-12-21T13:39:39",
                "generated_test_files": ["test_demo.py"],
                "page_object_files": [],
            }
        ),
        encoding="utf-8",
    )
    if with_conftest:
        install_into(package)
    (package / "test_demo.py").write_text(body, encoding="utf-8")
    return package


def _db_path(root: Path) -> Path:
    return root / "local" / "TanCat" / "evidence" / "run_results.sqlite"


def _db_state(root: Path) -> tuple[list[tuple], list[str], int]:
    db_path = _db_path(root)
    if not db_path.is_file():
        return ([], [], 0)
    db = SQLitePersistence(db_path=db_path)
    try:
        runs = db._conn.execute(
            "SELECT run_id, total, passed, failed, skipped, errors FROM runs ORDER BY created_at"
        ).fetchall()
        names = [r[0] for r in db._conn.execute("SELECT name FROM test_results ORDER BY id").fetchall()]
        executions = db._conn.execute("SELECT COUNT(*) FROM run_executions").fetchone()[0]
        return ([tuple(r) for r in runs], names, int(executions))
    finally:
        db.close()


def _manifest(package: Path) -> dict:
    return json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))


def _report_json(package: Path) -> dict:
    return json.loads((package / "report_local.json").read_text(encoding="utf-8"))


def _two_passing() -> str:
    return "def test_one():\n    assert True\n\ndef test_two():\n    assert True\n"


def test_subset_then_full_keeps_full_snapshot(
    _isolated_package_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.cli.run_tests import run
    from src.usage_meter import UsageMeter

    root = _isolated_package_workspace
    package = _make_package(root, _two_passing())
    assert run(Namespace(package=str(package), test="", json=True)) == 0
    _runs, _names, _execs = _db_state(root)
    report_before = (package / "report.html").read_bytes()
    run_json_before = (package.parent / "run.json").read_bytes()

    assert run(Namespace(package=str(package), test="test_one", json=True)) == 0

    runs, names, executions = _db_state(root)
    assert runs == [("20261221-133939-generate", 2, 2, 0, 0, 0)]
    assert sorted(names) == ["test_one", "test_two"]
    assert executions == 2
    assert (package / "report.html").read_bytes() == report_before
    assert (package.parent / "run.json").read_bytes() == run_json_before
    assert _manifest(package)["passed"] == 2
    # D1: the manifest's run count follows the SQLite execution ledger, even
    # though the rest of the package snapshot stays byte-identical.
    assert _manifest(package)["run_results_count"] == 2
    assert UsageMeter().count_runs_this_month() == 2

    # A full run afterwards is recorded normally and updates the full snapshot.
    assert run(Namespace(package=str(package), test="", json=True)) == 0
    runs, names, executions = _db_state(root)
    assert runs == [("20261221-133939-generate", 2, 2, 0, 0, 0)]
    assert sorted(names) == ["test_one", "test_two"]
    assert executions == 3
    assert _manifest(package)["run_results_count"] == 3


def test_no_match_leaves_db_manifest_report_unchanged(
    _isolated_package_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.cli.run_tests import run

    root = _isolated_package_workspace
    package = _make_package(root, _two_passing())
    assert run(Namespace(package=str(package), test="", json=True)) == 0
    manifest_before = (package / "package_manifest.json").read_bytes()
    report_before = (package / "report.html").read_bytes()
    report_json_before = (package / "report_local.json").read_bytes()
    run_json_before = (package.parent / "run.json").read_bytes()
    runs_before, names_before, execs_before = _db_state(root)

    assert run(Namespace(package=str(package), test="no_such_test", json=True)) == 5

    assert _db_state(root) == (runs_before, names_before, execs_before)
    assert (package / "package_manifest.json").read_bytes() == manifest_before
    assert (package / "report.html").read_bytes() == report_before
    assert (package / "report_local.json").read_bytes() == report_json_before
    assert (package.parent / "run.json").read_bytes() == run_json_before


def test_failed_only_persists_merged_full_result(
    _isolated_package_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.pipeline_run_service import PipelineRunService
    from src.usage_meter import UsageMeter

    root = _isolated_package_workspace
    body = "def test_one():\n    assert True\n\ndef test_two():\n    assert False, 'deliberate'\n"
    package = _make_package(root, body)
    service = PipelineRunService()
    first = service.run_saved_test(str(package))
    assert first.return_code != 0
    assert (first.run_result.total, first.run_result.passed, first.run_result.failed) == (2, 1, 1)

    (package / "test_demo.py").write_text(_two_passing(), encoding="utf-8")
    second = service.run_saved_test(
        str(package),
        rerun_failed_only=True,
        previous_run=first.run_result,
    )

    assert second.return_code == 0
    assert (second.run_result.total, second.run_result.passed, second.run_result.failed) == (2, 2, 0)
    runs, names, executions = _db_state(root)
    assert runs == [("20261221-133939-generate", 2, 2, 0, 0, 0)]
    assert sorted(names) == ["test_one", "test_two"]
    assert executions == 2
    assert _manifest(package)["passed"] == 2
    assert _manifest(package)["failed"] == 0
    assert _manifest(package)["total"] == 2
    assert _manifest(package)["run_results_count"] == 2
    report = _report_json(package)
    assert report["passed"] == 2 and report["failed"] == 0 and report["total"] == 2
    assert UsageMeter().count_runs_this_month() == 2


def test_subset_rerun_restores_evidence_bytes_exactly(
    _isolated_package_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.cli.run_tests import run

    root = _isolated_package_workspace
    package = _make_package(root, "def test_one():\n    assert True\n")
    assert run(Namespace(package=str(package), test="", json=True)) == 0
    evidence = package.parent / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    old_shot = b"OLD-FULL-RUN-SCREENSHOT-BYTES"
    old_sidecar = b'{"schema_version": 2, "test": {"name": "test_one", "status": "passed"}, "steps": []}'
    (evidence / "test_x_0_navigate.png").write_bytes(old_shot)
    (evidence / "test_one.evidence.json").write_bytes(old_sidecar)
    (evidence / "notes.txt").write_bytes(b"keep-me")
    before = {
        path.relative_to(evidence).as_posix(): path.read_bytes()
        for path in sorted(evidence.rglob("*"))
        if path.is_file()
    }
    assert before["test_x_0_navigate.png"] == old_shot

    # A subset test that overwrites a deterministic screenshot name and adds a file.
    (package / "test_demo.py").write_text(
        "from pathlib import Path\n\n"
        "def test_one():\n"
        "    ev = Path(__file__).resolve().parent.parent / 'evidence'\n"
        "    (ev / 'test_x_0_navigate.png').write_bytes(b'NEW-SCREENSHOT-FROM-SUBSET')\n"
        "    (ev / 'subset_created.png').write_bytes(b'NEW-FILE-FROM-SUBSET')\n"
        "    assert True\n\n"
        "def test_two():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    assert run(Namespace(package=str(package), test="test_one", json=True)) == 0

    after = {
        path.relative_to(evidence).as_posix(): path.read_bytes()
        for path in sorted(evidence.rglob("*"))
        if path.is_file()
    }
    assert after == before
    assert after["test_x_0_navigate.png"] == old_shot
    assert "subset_created.png" not in after


def test_stale_sidecar_not_reported_after_subset_run(tmp_path: Path) -> None:
    from src.package_report import refresh_package_after_run

    package = tmp_path / "package"
    evidence = package / "evidence"
    evidence.mkdir(parents=True)
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "20261221-133939-generate",
                "run_id": "20261221-133939-generate",
                "created_at": "2026-12-21T13:39:39",
                "generated_test_files": ["test_demo.py"],
                "page_object_files": [],
            }
        ),
        encoding="utf-8",
    )
    (package / "test_demo.py").write_text(_two_passing(), encoding="utf-8")
    urls = {"test_one": "https://example.com/one", "test_two": "https://example.com/two"}
    for name, url in urls.items():
        (evidence / f"{name}.evidence.json").write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "test": {"name": name, "status": "passed", "condition_ref": name},
                    "page": {"url": url},
                    "steps": [
                        {
                            "type": "navigate",
                            "label": "go",
                            "value": url,
                            "url": url,
                            "result": {"status": "passed"},
                        }
                    ],
                    "finished_at": "2026-12-21T13:40:00+00:00",
                }
            ),
            encoding="utf-8",
        )
    refresh_package_after_run(
        package,
        [
            {
                "name": "test_one",
                "status": "passed",
                "duration": 0.1,
                "error_message": "",
                "file_path": "test_demo.py",
                "skip_reason": "",
            }
        ],
        wall_duration_s=0.1,
        count_run=False,
    )
    manifest = _manifest(package)
    assert manifest["evidence_paths"] == ["evidence/test_one.evidence.json"]
    assert all("test_two" not in path for path in manifest["evidence_paths"])

    # t-2165: the HTML report, URL list and suite heatmap use the same scoped set.
    from src.heatmap_utils import generate_suite_heatmap, list_evidence_urls

    scoped = [evidence / "test_one.evidence.json"]
    html = (package / "report.html").read_text(encoding="utf-8")
    assert "https://example.com/one" in html
    assert "https://example.com/two" not in html
    assert list_evidence_urls(evidence) == ["https://example.com/one", "https://example.com/two"]
    assert list_evidence_urls(evidence, sidecar_paths=scoped) == ["https://example.com/one"]
    stale_heatmap = generate_suite_heatmap(
        evidence_dir=evidence,
        page_url="https://example.com/two",
        sidecar_paths=scoped,
    )
    assert "No evidence points found" in stale_heatmap
    assert "test_two.evidence.json" not in html


def test_fresh_storage_no_match_does_not_create_run_db(
    _isolated_package_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.cli.run_tests import run

    root = _isolated_package_workspace
    package = _make_package(root, _two_passing(), with_conftest=False)
    db_path = _db_path(root)
    assert not db_path.exists()
    assert run(Namespace(package=str(package), test="no_such_test", json=True)) == 5
    assert not db_path.exists()


def test_self_heal_repeat_records_full_run_without_manifest_drift(
    _isolated_package_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.self_healing import SelfHealingRunner
    from src.usage_meter import UsageMeter

    root = _isolated_package_workspace
    body = "def test_one():\n    assert True\n\ndef test_two():\n    assert False, 'deliberate'\n"
    package = _make_package(root, body)
    test_file = package / "test_demo.py"
    runner = SelfHealingRunner(max_iterations=1)
    first = runner.heal(test_file)
    assert first.final_results
    runs1, _names1, execs1 = _db_state(root)
    manifest1 = _manifest(package)
    assert runs1 == [("20261221-133939-generate", 2, 1, 1, 0, 0)]
    assert manifest1["run_results_count"] == 1
    assert manifest1["total"] == 2 and manifest1["failed"] == 1

    second = runner.heal(test_file)
    assert second.final_results
    runs2, _names2, execs2 = _db_state(root)
    manifest2 = _manifest(package)
    assert runs2 == [("20261221-133939-generate", 2, 1, 1, 0, 0)]
    assert execs2 == execs1 + 1 == 2
    assert manifest2["run_results_count"] == 2
    assert manifest2["total"] == 2 and manifest2["failed"] == 1
    assert UsageMeter().count_runs_this_month() == 2
