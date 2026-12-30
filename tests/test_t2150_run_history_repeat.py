"""t-2150: every execution counts while the per-package snapshot stays latest.

The execution ledger is additive: ``run_executions`` / ``run_execution_results``
keep every run, while ``runs`` / ``test_results`` keep the latest snapshot for
package readers. Legacy DB files (only ``runs`` and ``test_results``) count
their existing rows as one execution each and never double-count after the
back-fill.
"""

from __future__ import annotations

import json
import os
import sqlite3
from argparse import Namespace
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from src.pytest_output_parser import RunResult, TestResult
from src.sqlite_persistence import SQLitePersistence
from src.usage_meter import UsageMeter


@pytest.fixture(autouse=True)
def _clean_run_state() -> Iterator[None]:
    from src.run_result_persistence import _reset_db
    from src.storage import reset_storage

    reset_storage()
    _reset_db()
    yield
    reset_storage()
    _reset_db()


def _result(*tests: tuple[str, str]) -> RunResult:
    results = [TestResult(name, status, 0.1, "boom" if status != "passed" else "", "f.py") for name, status in tests]
    return RunResult(
        results=results,
        total=len(results),
        passed=sum(1 for r in results if r.status == "passed"),
        failed=sum(1 for r in results if r.status == "failed"),
        skipped=sum(1 for r in results if r.status == "skipped"),
        errors=sum(1 for r in results if r.status == "error"),
        duration=0.2,
        raw_output="output",
    )


def _meter(db_path: Path, root: Path) -> UsageMeter:
    return UsageMeter(
        run_db_path=db_path,
        ledger_path=root / "evidence" / ".usage_ledger.json",
        storage_root=root,
        env={"AITEST_ENFORCE_FREE_TIER": "1"},
    )


def _cli_package(root: Path, art: Path, run_id: str) -> Path:
    from src.generated_conftest import install_into

    run_dir = art / "runs" / run_id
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
    install_into(package)
    (package / "test_demo.py").write_text(
        "def test_one():\n    assert True\n\ndef test_two():\n    assert True\n",
        encoding="utf-8",
    )
    return package


def test_each_execution_of_a_run_package_counts_towards_the_meter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.cli.run_tests import run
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
    monkeypatch.delenv("AITEST_FREE_TIER_RUNS", raising=False)
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(child_temp))
    for name in list(os.environ):
        if name.startswith("PYTEST_"):
            monkeypatch.delenv(name, raising=False)
    reset_storage()
    init_storage(workspace="default")

    run_id = "20261221-133939-generate"
    package = _cli_package(tmp_path, art, run_id)

    assert run(Namespace(package=str(package), test="", json=True)) == 0
    assert run(Namespace(package=str(package), test="", json=True)) == 0

    db_path = local / "TanCat" / "evidence" / "run_results.sqlite"
    db = SQLitePersistence(db_path=db_path)
    try:
        snapshot = db._conn.execute("SELECT run_id, total, passed FROM runs").fetchall()
        executions = db.load_run_executions(run_id)
        stats = db.run_stats_by_package()
    finally:
        db.close()
    assert len(snapshot) == 1 and tuple(snapshot[0]) == (run_id, 2, 2)
    assert len(executions) == 2
    assert any(count == 2 for count, _last in stats.values()), stats
    assert _meter(db_path, local / "TanCat").count_runs_this_month() == 2

    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_results_count"] == 2


def test_flaky_history_keeps_both_executions_of_one_package(tmp_path: Path) -> None:
    db_path = tmp_path / "runs.sqlite"
    db = SQLitePersistence(db_path=db_path)
    run_id = "20261221-133939-generate"
    failed = _result(("test_one", "passed"), ("test_two", "failed"))
    passed = _result(("test_one", "passed"), ("test_two", "passed"))
    try:
        db.persist_run_result(failed, test_package="pkg", run_id=run_id)
        db.persist_run_result(passed, test_package="pkg", run_id=run_id)

        flaky = db.get_flaky_tests(min_runs=2)
        assert "test_two" in {name for name, _ in flaky}
        assert db.compute_run_history().total_runs == 2
        assert len(db.load_run_executions(run_id)) == 2
        assert db.query_test_history(include_flaky=True)
        assert {row["run_id"] for row in db.query_test_history()} == {run_id}
        assert len(db.get_run_stats_for_chart()) == 2
        latest = db.load_run_result(run_id)
        assert latest is not None and (latest.total, latest.passed, latest.failed) == (2, 2, 0)
    finally:
        db.close()
    assert _meter(db_path, tmp_path).count_runs_this_month() == 2


def test_record_execution_appends_without_replacing_latest_snapshot(tmp_path: Path) -> None:
    db_path = tmp_path / "runs.sqlite"
    db = SQLitePersistence(db_path=db_path)
    run_id = "20261221-133939-generate"
    full = _result(("test_one", "passed"), ("test_two", "passed"))
    filtered = _result(("test_one", "passed"))
    try:
        db.persist_run_result(full, test_package="pkg", run_id=run_id)
        execution_id = db.record_execution(filtered, test_package="pkg", run_id=run_id)
        assert execution_id > 0
        latest = db.load_run_result(run_id)
        assert latest is not None and latest.total == 2
        assert len(db.load_run_executions(run_id)) == 2
        assert db.load_run_executions(run_id)[-1].total == 1
    finally:
        db.close()
    assert _meter(db_path, tmp_path).count_runs_this_month() == 2


def test_old_db_rows_still_count_after_execution_ledger(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    now = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE runs (run_id TEXT PRIMARY KEY, test_package TEXT NOT NULL DEFAULT '', "
            "total INTEGER NOT NULL DEFAULT 0, passed INTEGER NOT NULL DEFAULT 0, "
            "failed INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0, "
            "errors INTEGER NOT NULL DEFAULT 0, duration REAL NOT NULL DEFAULT 0.0, "
            "raw_output TEXT, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE test_results (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, "
            "name TEXT NOT NULL, status TEXT NOT NULL, duration REAL NOT NULL DEFAULT 0.0, "
            "error_message TEXT, file_path TEXT)"
        )
        conn.execute(
            "INSERT INTO runs (run_id, test_package, total, passed, failed, skipped, errors, duration, "
            "raw_output, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("legacy-run", "pkg", 2, 1, 1, 0, 0, 0.5, "legacy", now),
        )
        conn.execute(
            "INSERT INTO test_results (run_id, name, status, duration, error_message, file_path) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-run", "test_a", "passed", 0.1, "", "f.py"),
        )
        conn.execute(
            "INSERT INTO test_results (run_id, name, status, duration, error_message, file_path) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-run", "test_b", "failed", 0.2, "bad", "f.py"),
        )
        conn.commit()
    finally:
        conn.close()

    # A meter reading the untouched old file directly still counts the row once.
    assert _meter(db_path, tmp_path).count_runs_this_month() == 1

    db = SQLitePersistence(db_path=db_path)
    try:
        loaded = db.load_run_result("legacy-run")
        assert loaded is not None and loaded.total == 2
        legacy_executions = db.load_all_executions()
        assert len(legacy_executions) == 1
        assert legacy_executions[0].execution_id > 0
        assert {r.name for r in legacy_executions[0].results} == {"test_a", "test_b"}
        # Re-open / re-running schema must not add a second legacy execution.
        db._create_schema()
        assert len(db.load_all_executions()) == 1

        db.persist_run_result(
            _result(("test_a", "passed"), ("test_b", "passed")), test_package="pkg", run_id="legacy-run"
        )
        assert len(db.load_run_executions("legacy-run")) == 2
        latest = db.load_run_result("legacy-run")
        assert latest is not None and (latest.total, latest.passed, latest.failed) == (2, 2, 0)
    finally:
        db.close()
    assert _meter(db_path, tmp_path).count_runs_this_month() == 2
