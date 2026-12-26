"""D1-D4 regressions from the 2026-12-26 pre-release rerun pack (t-2277)."""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.pipeline_run_service import PipelineRunService
from src.sqlite_persistence import SQLitePersistence
from src.usage_meter import UsageMeter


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


def _make_package(root: Path, body: str, run_id: str = "20261226-120000-generate") -> Path:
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
                "created_at": "2026-12-26T12:00:00",
                "generated_test_files": ["test_demo.py"],
                "page_object_files": [],
            }
        ),
        encoding="utf-8",
    )
    install_into(package)
    (package / "test_demo.py").write_text(body, encoding="utf-8")
    return package


def _db_state(root: Path) -> tuple[int, tuple[int, int] | None]:
    db_path = root / "local" / "TanCat" / "evidence" / "run_results.sqlite"
    if not db_path.is_file():
        return 0, None
    db = SQLitePersistence(db_path=db_path)
    try:
        executions = int(db._conn.execute("SELECT COUNT(*) FROM run_executions").fetchone()[0])
        latest = db._conn.execute("SELECT passed, failed FROM runs ORDER BY created_at DESC LIMIT 1").fetchone()
        return executions, (int(latest[0]), int(latest[1])) if latest is not None else None
    finally:
        db.close()


def _manifest(package: Path) -> dict[str, Any]:
    return json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))


def _junit_counts(package: Path) -> tuple[int, int, int]:
    root = ET.parse(package.parent / "report" / "junit.xml").getroot()
    suite = root.find("testsuite")
    assert suite is not None
    return int(suite.get("tests", "0")), int(suite.get("failures", "0")), int(suite.get("skipped", "0"))


def _two_tests(second_passes: bool) -> str:
    second = "assert True" if second_passes else "assert False, 'deliberate'"
    return f"def test_one():\n    assert True\n\ndef test_two():\n    {second}\n"


def test_d1_manifest_run_count_tracks_the_execution_ledger_after_subset_and_failed_only(
    _isolated_package_workspace: Path,
) -> None:
    root = _isolated_package_workspace
    package = _make_package(root, _two_tests(second_passes=False))
    service = PipelineRunService()

    first = service.run_saved_test(str(package))
    assert first.return_code == 1
    assert _db_state(root) == (1, (1, 1))
    assert _manifest(package)["run_results_count"] == 1

    subset = service.run_saved_test(str(package), match="test_one")
    assert subset.return_code == 0
    assert _db_state(root) == (2, (1, 1))
    assert _manifest(package)["run_results_count"] == 2

    (package / "test_demo.py").write_text(_two_tests(second_passes=True), encoding="utf-8")
    failed_only = service.run_saved_test(
        str(package),
        rerun_failed_only=True,
        previous_run=first.run_result,
    )
    assert failed_only.return_code == 0
    executions, latest = _db_state(root)
    assert executions == 3
    assert latest == (2, 0)
    assert _manifest(package)["run_results_count"] == 3
    assert _manifest(package)["passed"] == 2 and _manifest(package)["failed"] == 0
    assert UsageMeter().count_runs_this_month() == 3


def test_d1_manifest_run_count_tracks_self_heal_execution(
    _isolated_package_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.self_healing import SelfHealingRunner

    root = _isolated_package_workspace
    package = _make_package(root, _two_tests(second_passes=False))
    runner = SelfHealingRunner(max_iterations=1)
    monkeypatch.setattr(runner, "_review_and_suggest", lambda *args, **kwargs: None)

    report = runner.heal(package / "test_demo.py")

    assert report.remaining == 1
    executions, _latest = _db_state(root)
    assert executions == 1
    assert _manifest(package)["run_results_count"] == 1


def test_d2_noop_self_heal_records_no_run_meter_or_package_change(
    _isolated_package_workspace: Path,
) -> None:
    from src.self_healing import SelfHealingRunner

    root = _isolated_package_workspace
    package = _make_package(root, _two_tests(second_passes=True))
    first = PipelineRunService().run_saved_test(str(package))
    assert first.return_code == 0
    assert _db_state(root) == (1, (2, 0))
    assert _manifest(package)["run_results_count"] == 1
    meter_before = UsageMeter().count_runs_this_month()
    manifest_before = (package / "package_manifest.json").read_bytes()
    report_before = (package / "report.html").read_bytes()
    run_json_before = (package.parent / "run.json").read_bytes()

    report = SelfHealingRunner(max_iterations=1).heal(package / "test_demo.py")

    assert report.total_failures == 0
    assert report.fixed == 0 and report.remaining == 0
    assert report.patches == []
    assert _db_state(root) == (1, (2, 0))
    assert UsageMeter().count_runs_this_month() == meter_before == 1
    assert _manifest(package)["run_results_count"] == 1
    assert (package / "package_manifest.json").read_bytes() == manifest_before
    assert (package / "report.html").read_bytes() == report_before
    assert (package.parent / "run.json").read_bytes() == run_json_before


def test_d3_failed_only_refreshes_the_run_junit_xml(_isolated_package_workspace: Path) -> None:
    root = _isolated_package_workspace
    package = _make_package(root, _two_tests(second_passes=False))
    service = PipelineRunService()

    first = service.run_saved_test(str(package))
    assert first.return_code == 1
    assert _junit_counts(package) == (2, 1, 0)

    (package / "test_demo.py").write_text(_two_tests(second_passes=True), encoding="utf-8")
    second = service.run_saved_test(
        str(package),
        rerun_failed_only=True,
        previous_run=first.run_result,
    )

    assert second.return_code == 0
    assert _junit_counts(package) == (2, 0, 0)
    report = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    assert report["summary"]["passed"] == 2 and report["summary"]["failed"] == 0
    assert _manifest(package)["passed"] == 2 and _manifest(package)["failed"] == 0


def test_d3_self_heal_refreshes_the_run_junit_xml(_isolated_package_workspace: Path) -> None:
    from src.self_healing import SelfHealingRunner

    root = _isolated_package_workspace
    package = _make_package(root, _two_tests(second_passes=True))
    test_path = package / "test_demo.py"
    test_path.write_text(
        "def test_selector():\n    raise TimeoutError(\"waiting for page.locator('#old')\")\n",
        encoding="utf-8",
    )
    # A real failing run leaves the stale failing JUnit beside the package.
    first = PipelineRunService().run_saved_test(str(package))
    assert first.return_code != 0
    junit = package.parent / "report" / "junit.xml"
    assert junit.is_file()
    assert _junit_counts(package)[1] == 1

    mock_llm = MagicMock()
    mock_llm.generate_test.return_value = json.dumps(
        {
            "fixable": True,
            "diagnosis": "Wrong selector",
            "strategy": "replace_locator",
            "old_line": "    raise TimeoutError(\"waiting for page.locator('#old')\")",
            "new_line": "    assert True",
            "confidence": 0.9,
        }
    )
    runner = SelfHealingRunner(
        llm_client=mock_llm,
        max_iterations=1,
        rag_store=MagicMock(),
    )

    report = runner.heal(test_path)

    assert report.fixed == 1 and report.remaining == 0
    assert _junit_counts(package) == (1, 0, 0)
    report_json = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    assert report_json["summary"]["passed"] == 1 and report_json["summary"]["failed"] == 0


def test_d4_missing_export_parent_prints_one_sentence_and_charges_nothing(
    _isolated_package_workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import cli.evidence_cli as cli
    import src.evidence_export as evidence_export

    class _Index:
        def search(self, **_kwargs: object) -> list[object]:
            return [object()]

    monkeypatch.setattr(cli, "_build_index", lambda: _Index())
    monkeypatch.setattr(evidence_export, "_csv_text", lambda index, **kwargs: "test_name\nx\n")
    missing_parent = tmp_path / "missing-parent"
    output = missing_parent / "evidence.csv"

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["export", "--format", "csv", "--output", str(output)])

    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "ERROR: could not write the evidence export" in captured.err
    assert "Traceback" not in combined
    assert not output.exists()
    assert not missing_parent.exists()
    assert UsageMeter().count_exports_this_month() == 0
