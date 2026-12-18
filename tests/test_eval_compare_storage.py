"""d-0348: eval_harness compare uses the same resolved storage DB as run.

A static run into a temp storage root persists to <root>/evidence/run_results.sqlite;
compare must resolve that same path through src/paths.py instead of the hardcoded
repo-root evidence path. A fresh storage root with no run says so cleanly.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_EVAL_DIR = _REPO_ROOT / "scripts" / "eval"
if str(_EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(_EVAL_DIR))

import eval_harness  # noqa: E402


@pytest.fixture
def temp_eval_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from src.storage import reset_storage

    store = tmp_path / "eval-store"
    monkeypatch.setenv("TANCAT_STORAGE_ROOT", str(store))
    # Empty AITEST_STORAGE_ROOT = not set; isolate_eval_store must copy the
    # canonical TANCAT_STORAGE_ROOT for the run's storage singleton (d-0348).
    monkeypatch.setenv("AITEST_STORAGE_ROOT", "")
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    monkeypatch.delenv("TANCAT_DEV_STORAGE", raising=False)
    reset_storage()
    yield store
    reset_storage()


def test_compare_after_static_run_uses_temp_storage_root_and_baseline(
    temp_eval_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.storage import reset_storage

    run_rc = eval_harness.main(["run", "--mode", "static"])
    run_output = capsys.readouterr()
    assert run_rc == 0, run_output.out + run_output.err

    db_path = temp_eval_root / "evidence" / "run_results.sqlite"
    assert db_path.is_file(), f"static run did not write the resolved storage DB: {db_path}"

    # Compare in the same process with the storage singleton reset resolves the
    # same root from the environment, as a separate CLI process would.
    reset_storage()
    compare_rc = eval_harness.main(["compare"])
    compare_output = capsys.readouterr()
    combined = compare_output.out + compare_output.err
    assert compare_rc == 0, combined
    assert "BASELINE COMPARISON" in compare_output.out, combined
    assert "Resolution accuracy" in compare_output.out, combined
    assert "No eval results database found" not in compare_output.err, combined
    assert db_path.is_file(), "compare did not use the temp storage DB"


def test_compare_on_a_fresh_root_with_no_run_says_so_cleanly(
    temp_eval_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = temp_eval_root / "evidence" / "run_results.sqlite"
    rc = eval_harness.main(["compare"])
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert rc == 1, combined
    assert "No eval results database found" in captured.err, combined
    assert str(db_path) in captured.err, combined
    assert "run --mode static" in captured.err, combined
    assert "Traceback" not in combined, combined
    assert "sqlite3.OperationalError" not in combined, combined
    assert not db_path.exists(), "a refused compare must not create an empty database"
