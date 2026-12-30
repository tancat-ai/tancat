"""t-2148: re-running one generated package updates its run row instead of failing UNIQUE."""

from __future__ import annotations

import json
import os
import sqlite3
from argparse import Namespace
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.pytest_output_parser import RunResult, TestResult
from src.sqlite_persistence import SQLitePersistence


@pytest.fixture(autouse=True)
def _clean_run_state() -> Iterator[None]:
    from src.run_result_persistence import _reset_db
    from src.storage import reset_storage

    reset_storage()
    _reset_db()
    yield
    reset_storage()
    _reset_db()


def test_same_run_id_upserts_latest_counts_and_replaces_test_results(tmp_path: Path) -> None:
    db = SQLitePersistence(db_path=tmp_path / "runs.sqlite")
    first = RunResult(
        results=[TestResult("test_old", "passed", 0.1, "", "f.py")],
        total=1,
        passed=1,
        duration=1.0,
        raw_output="first output",
    )
    second = RunResult(
        results=[
            TestResult("test_new_pass", "passed", 0.2, "", "f.py"),
            TestResult("test_new_fail", "failed", 0.3, "bad", "f.py"),
        ],
        total=2,
        passed=1,
        failed=1,
        duration=2.5,
        raw_output="second output",
    )
    run_id = "20261221-133939-generate"
    assert db.persist_run_result(first, test_package="pkg-old", run_id=run_id) == run_id
    assert db.persist_run_result(second, test_package="pkg-new", run_id=run_id) == run_id

    rows = db._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchall()
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["test_package"] == "pkg-new"
    assert (row["total"], row["passed"], row["failed"]) == (2, 1, 1)
    assert row["duration"] == 2.5
    assert row["raw_output"] == "second output"

    names = [
        r["name"]
        for r in db._conn.execute("SELECT name FROM test_results WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
    ]
    assert names == ["test_new_pass", "test_new_fail"], names
    loaded = db.load_run_result(run_id)
    assert loaded is not None
    assert loaded.total == 2 and loaded.passed == 1 and loaded.failed == 1
    assert [r.name for r in loaded.results] == ["test_new_pass", "test_new_fail"]
    assert len(db.load_all_run_results()) == 1


def test_failed_second_persist_rolls_back_to_the_first_execution(tmp_path: Path) -> None:
    db = SQLitePersistence(db_path=tmp_path / "runs.sqlite")
    run_id = "20261221-133939-generate"
    db.persist_run_result(
        RunResult(results=[TestResult("test_old", "passed", 0.1, "", "f.py")], total=1, passed=1),
        test_package="pkg",
        run_id=run_id,
    )
    bad = RunResult(
        results=[TestResult(None, "passed", 0.1, "", "f.py")],  # type: ignore[arg-type]
        total=1,
        passed=1,
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.persist_run_result(bad, test_package="pkg", run_id=run_id)

    loaded = db.load_run_result(run_id)
    assert loaded is not None
    assert loaded.total == 1
    assert [r.name for r in loaded.results] == ["test_old"]


def test_cli_run_tests_twice_on_one_package_persists_one_updated_row(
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
    run_dir = art / "runs" / run_id
    package = run_dir / "package"
    package.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": run_id, "kind": "generate"}), encoding="utf-8")
    test_file = package / "test_demo.py"
    test_file.write_text("def test_one():\n    assert True\n", encoding="utf-8")

    assert run(Namespace(package=str(package), test="", json=True)) == 0
    test_file.write_text("def test_one():\n    assert True\n\ndef test_two():\n    assert True\n", encoding="utf-8")
    assert run(Namespace(package=str(package), test="", json=True)) == 0

    db_path = local / "TanCat" / "evidence" / "run_results.sqlite"
    assert db_path.is_file()
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT run_id, total, passed, failed FROM runs").fetchall()
        names = [r[0] for r in conn.execute("SELECT name FROM test_results ORDER BY id").fetchall()]
    finally:
        conn.close()
    assert rows == [(run_id, 2, 2, 0)], rows
    assert sorted(names) == ["test_one", "test_two"], names
