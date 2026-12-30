"""t-1783: the run counter follows every path that executes a run.

The hole: ``UsageMeter().assert_run_allowed()`` had one call site and the CLI had no way to
execute a saved package at all. A free install driven from the command line never touched the run
limit, so the paid tier's differentiator - unlimited runs - was bypassed from the CLI, and two
pre-v1 rows (the fifth run and its refusal; the three identical runs) could not be run.

What is held here:

* a refused run from the new command exits non-zero with the meter's own sentence, the same one
  the UI shows;
* a counted run adds exactly one row to the run history and one to the meter, and running twice
  adds two;
* the UI path still counts once - the report step no longer persists the run a second time;
* a run under a Pro licence is not refused;
* the command runs one named test without inventing a second pytest command line.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from argparse import Namespace
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _licence_free(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A machine with no licence, and enforcement on: the free tier."""
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    monkeypatch.delenv("AITEST_FREE_TIER_RUNS", raising=False)
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)


def _paid_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An activated Pro licence on this machine: signed, so it holds whether or not the
    suite's certificate bypass is in place (``tests/test_licence_signature.py`` restores the
    real check for the rest of its worker's life).
    """
    from datetime import date

    from tests.licence_signing import signed_cache, use_test_key

    use_test_key()
    path = tmp_path / "licence.json"
    today = date.today()
    iso = today.isoformat()
    record = signed_cache(
        created_at=f"{iso}T00:00:00+00:00",
        certificate_window_end=date(today.year + 1, today.month, today.day).isoformat(),
        release_date=iso,
        tier="pro",
    )
    path.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)


@pytest.fixture(autouse=True)
def _isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Every run in this file writes into a temporary storage root, never the real one."""
    from src.run_result_persistence import _reset_db
    from src.storage import init_storage, reset_storage

    root = tmp_path / "root"
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(root))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    # The service spawns a real pytest; give that child its own temporary directory, so it never
    # shares pytest-of-<user> with the run that started it (two pytest processes cleanuping the
    # same basetemp is how a test directory disappears under a running test).
    child_temp = root / "tmp"
    child_temp.mkdir(parents=True, exist_ok=True)
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(child_temp))
    # The run starts a real pytest. Under xdist this process carries the outer session's pytest
    # variables; a child that inherits them behaves as part of this session instead of as a
    # standalone run, and its temp handling then races the parent's.
    for name in list(os.environ):
        if name.startswith("PYTEST_"):
            monkeypatch.delenv(name, raising=False)
    init_storage(root=root, workspace="default")
    # ``sqlite_persistence`` resolves its default file at import, so the storage change alone
    # would leave the run history in the real workspace. The repo's other persistence tests
    # patch the same constant.
    monkeypatch.setattr("src.sqlite_persistence._DEFAULT_DB_FILE", root / "evidence" / "run_results.sqlite")
    _reset_db()
    try:
        yield root
    finally:
        reset_storage()
        _reset_db()


def _package(
    root: Path,
    *,
    passes: bool = True,
    name: str = "test_demo",
    run_layout: bool = False,
) -> Path:
    body = "    assert True\n" if passes else "    assert False, 'deliberate'\n"
    if run_layout:
        run_id = "20261221-133939-generate"
        run_dir = root / "runs" / run_id
        package = run_dir / "package"
        package.mkdir(parents=True, exist_ok=True)
        (run_dir / "run.json").write_text(
            json.dumps({"run_id": run_id, "kind": "generate", "workspace": "default", "state_root": str(root)}),
            encoding="utf-8",
        )
    else:
        package = root / "generated_tests" / name
        package.mkdir(parents=True, exist_ok=True)
    test_name = "test_demo.py" if run_layout else f"{name}.py"
    (package / test_name).write_text(
        f"def test_01_passes():\n{body}\n\ndef test_02_second():\n{body}",
        encoding="utf-8",
    )
    return package


def _run(package: Path, *, test: str = "") -> int:
    from src.cli.run_tests import run

    return run(Namespace(package=str(package), test=test, json=False))


def _history_rows(root: Path) -> int:
    db = root / "evidence" / "run_results.sqlite"
    if not db.exists():
        return 0
    conn = sqlite3.connect(db)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        table = "run_executions" if "run_executions" in tables else "runs"
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


def _meter_runs() -> int:
    from src.usage_meter import UsageMeter

    return UsageMeter().count_runs_this_month()


def _refusal_sentence(monkeypatch: pytest.MonkeyPatch) -> str:
    """The sentence the meter raises, which every surface must show unchanged."""
    from src.usage_meter import FreeTierLimitError, UsageMeter

    with pytest.raises(FreeTierLimitError) as raised:
        UsageMeter().assert_run_allowed()
    return str(raised.value)


# ---------------------------------------------------------------------------
# The counted path
# ---------------------------------------------------------------------------


def test_a_counted_run_adds_one_row_to_history_and_meter(
    _isolated_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paid_licence(monkeypatch, tmp_path)
    package = _package(_isolated_workspace)

    code = _run(package)

    assert code == 0, f"a passing package must exit 0 (code {code})"
    assert _history_rows(_isolated_workspace) == 1, (
        f"the run was not recorded; package={package} exists={package.exists()}\n"
        f"rows={_history_rows(_isolated_workspace)} meter={_meter_runs()}"
    )
    assert _meter_runs() == 1


@pytest.mark.parametrize("run_layout", [False, True], ids=["legacy", "run-layout"])
def test_running_twice_counts_twice(
    _isolated_workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    run_layout: bool,
) -> None:
    _licence_free(monkeypatch, tmp_path)
    package = _package(_isolated_workspace, run_layout=run_layout)

    from src.pipeline_run_service import PipelineRunService

    first = PipelineRunService().run_saved_test(str(package))
    second = PipelineRunService().run_saved_test(str(package))

    assert first.return_code == 0, first.display_output[-900:]
    assert second.return_code == 0, second.display_output[-900:]
    assert _history_rows(_isolated_workspace) == 2, (
        f"rows={_history_rows(_isolated_workspace)} meter={_meter_runs()}\n{second.display_output[-900:]}"
    )
    assert _meter_runs() == 2
    if run_layout:
        conn = sqlite3.connect(_isolated_workspace / "evidence" / "run_results.sqlite")
        try:
            # One latest package snapshot, two counted executions.
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        finally:
            conn.close()


def test_a_failing_run_is_still_counted(
    _isolated_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run happened, so it counts: the limit is about executions, not about green tests."""
    _paid_licence(monkeypatch, tmp_path)
    package = _package(_isolated_workspace, passes=False)

    code = _run(package)

    assert code != 0, "a failing package must not exit 0"
    assert _history_rows(_isolated_workspace) == 1


# ---------------------------------------------------------------------------
# The refusal
# ---------------------------------------------------------------------------


def test_a_free_cli_run_is_refused_with_the_pro_message(
    _isolated_workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.usage_meter import CI_REQUIRES_PRO_MESSAGE

    _licence_free(monkeypatch, tmp_path)
    package = _package(_isolated_workspace)

    code = _run(package)
    printed = capsys.readouterr()

    assert code == 2, "a Free local headless run must be refused as a configuration error"
    assert CI_REQUIRES_PRO_MESSAGE in printed.err
    assert "Buy a licence at tancat.dev" in printed.err
    assert "tancat licence activate <KEY>" in printed.err
    assert _history_rows(_isolated_workspace) == 0, "a refused run must not be counted"


def test_the_ui_and_the_cli_show_the_same_refusal(
    _isolated_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One sentence, whichever surface refused: the service raises it, and no wrapper rewrites it."""
    from src.pipeline_run_service import PipelineRunService
    from src.usage_meter import FreeTierLimitError

    _licence_free(monkeypatch, tmp_path)
    monkeypatch.setenv("AITEST_FREE_TIER_RUNS", "0")
    package = _package(_isolated_workspace)
    sentence = _refusal_sentence(monkeypatch)

    with pytest.raises(FreeTierLimitError) as raised:
        PipelineRunService().run_saved_test(str(package / "test_demo.py"))

    assert str(raised.value) == sentence, "the service rewrote the refusal, so the UI would say something else"


def test_the_command_line_refusal_matches_the_pro_message(
    _isolated_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real process: Free gets exit code 2 and the plain Pro message."""
    from src.usage_meter import CI_REQUIRES_PRO_MESSAGE

    _licence_free(monkeypatch, tmp_path)
    package = _package(_isolated_workspace)

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [sys.executable, "-m", "cli.main", "run-tests", str(package)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env=env,
    )

    assert proc.returncode == 2, f"a Free run exited {proc.returncode}:\n{proc.stdout[-800:]}\n{proc.stderr[-800:]}"
    assert CI_REQUIRES_PRO_MESSAGE in proc.stderr
    assert proc.stdout == ""


# ---------------------------------------------------------------------------
# Pro, the named test, and the bad path
# ---------------------------------------------------------------------------


def test_a_run_under_a_pro_licence_is_not_refused(
    _isolated_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paid_licence(monkeypatch, tmp_path)
    monkeypatch.setenv("AITEST_FREE_TIER_RUNS", "0")  # would refuse any free deployment
    package = _package(_isolated_workspace)

    code = _run(package)

    assert code == 0, "Pro must run with no cap"


def test_the_command_runs_one_named_test(
    _isolated_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paid_licence(monkeypatch, tmp_path)
    package = _package(_isolated_workspace, name="test_named")
    (package / "test_named.py").write_text(
        "def test_01_passes():\n    assert True\n\ndef test_02_fails():\n    assert False, 'deliberate'\n",
        encoding="utf-8",
    )

    assert _run(package, test="test_01") == 0, "--test must select one test and let it pass"


def test_a_path_that_is_not_a_package_is_a_configuration_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _paid_licence(monkeypatch, tmp_path)
    from src.cli.run_tests import EXIT_CONFIG_ERROR, run

    assert run(Namespace(package=str(tmp_path / "nope"), test="", json=False)) == EXIT_CONFIG_ERROR


# ---------------------------------------------------------------------------
# No double count
# ---------------------------------------------------------------------------


def test_the_ui_report_step_does_not_count_again() -> None:
    """The UI persisted the run itself as well as through the service - two rows per run.

    The report step now only builds the report. Read the committed file rather than trusting
    the comment: a second ``persist_run_result`` call there would halve the free tier.
    """
    shared = (REPO_ROOT / "src" / "ui" / "shared.py").read_text(encoding="utf-8")

    assert "persist_run_result" not in shared, "the UI report step persists the run a second time"


def test_the_service_is_the_one_place_that_gates_and_counts() -> None:
    """One call site for the gate, one for the recording - or the two drift apart again.

    Read from the syntax tree, not the text: a docstring may mention either name without calling
    it, and it is the call that decides a run.
    """
    import ast

    def call_sites(name: str) -> list[str]:
        found: list[str] = []
        for path in (REPO_ROOT / "src").rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                    if called == name:
                        found.append(path.name)
                        break
        return found

    assert sorted(call_sites("assert_run_allowed")) == ["pipeline_run_service.py"], (
        "every surface must ask the service, or the free-tier rule exists twice"
    )
    # The backend module is the recorder itself; no product surface may record on its own.
    recorders = [name for name in call_sites("persist_run_result") if name != "run_result_persistence.py"]
    assert recorders == ["pipeline_run_service.py"], "a run must be recorded in one place, or a surface counts twice"
