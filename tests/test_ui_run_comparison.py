"""Unit tests for the run-comparison helpers."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.run_result_persistence import PersistedRunResult
from src.ui.ui_run_comparison import _RESULT_OPTIONS, _delta_label, _result_kind, _result_text, _run_label


def _run(**kwargs: object) -> PersistedRunResult:
    base: dict[str, object] = {
        "run_id": "2026-08-05T21:34:12.123",
        "results": [],
        "total": 14,
        "passed": 14,
        "failed": 0,
        "skipped": 0,
        "errors": 0,
        "duration": 142.0,
    }
    base.update(kwargs)
    return PersistedRunResult(**base)  # type: ignore[arg-type]


def test_delta_label_states() -> None:
    assert _delta_label("passed", "passed") == "Same"
    assert _delta_label("failed", "passed") == "Fixed"
    assert _delta_label("passed", "failed") == "Regressed"
    assert _delta_label("skipped", "passed") == "Fixed"
    assert _delta_label("failed", "skipped") == "Changed"
    assert _delta_label("missing", "passed") == "Fixed"


def test_run_label_formats_counts() -> None:
    label = _run_label(_run())
    assert "14 passed" in label and "0 failed" in label and "0 skipped" in label
    assert "08-05" in label


def test_run_label_handles_short_run_id() -> None:
    label = _run_label(_run(run_id="abc123", total=3, passed=2, failed=1))
    assert "2 passed" in label and "1 failed" in label


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        (None, ("Not run yet", "Not run yet")),
        (
            {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "errors": 0},
            ("No tests ran", "No tests"),
        ),
        (
            {"total": 2, "passed": 2, "failed": 0, "skipped": 0, "errors": 0},
            ("2 passed", "Passed"),
        ),
        (
            {"total": 2, "passed": 1, "failed": 1, "skipped": 0, "errors": 0},
            ("1 passed, 1 failed", "Has failures"),
        ),
        (
            {"total": 1, "passed": 0, "failed": 0, "skipped": 0, "errors": 1},
            ("0 passed, 1 errors", "Has failures"),
        ),
        (
            {"total": 3, "passed": 2, "failed": 0, "skipped": 1, "errors": 0},
            ("2 passed, 1 skipped", "Passed with skips"),
        ),
        (
            {"total": 2, "passed": 0, "failed": 0, "skipped": 2, "errors": 0},
            ("0 passed, 2 skipped", "Skipped only"),
        ),
        (
            {"total": 3, "passed": 1, "failed": 0, "skipped": 0, "errors": 0},
            ("1 passed", "Other result"),
        ),
    ],
)
def test_result_text_and_kind_use_truthful_buckets(counts: dict[str, int] | None, expected: tuple[str, str]) -> None:
    assert _result_text(counts) == expected
    assert _result_kind(counts) == expected[1]


def test_result_filter_offers_and_selects_every_truthful_bucket(_isolated_storage_root: Path) -> None:
    root = _isolated_storage_root
    outcomes: list[tuple[str, dict[str, int] | None]] = [
        ("passed", {"total": 2, "passed": 2, "failed": 0, "skipped": 0, "errors": 0}),
        ("failed", {"total": 2, "passed": 1, "failed": 1, "skipped": 0, "errors": 0}),
        ("error", {"total": 1, "passed": 0, "failed": 0, "skipped": 0, "errors": 1}),
        ("mixed", {"total": 3, "passed": 2, "failed": 0, "skipped": 1, "errors": 0}),
        ("skipped", {"total": 2, "passed": 0, "failed": 0, "skipped": 2, "errors": 0}),
        ("zero", {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "errors": 0}),
        ("notrun", None),
        ("other", {"total": 3, "passed": 1, "failed": 0, "skipped": 0, "errors": 0}),
    ]
    run_ids: list[str] = []
    for index, (label, outcome) in enumerate(outcomes):
        run_id = f"20261224-{120000 + index:06d}-{label}"
        run_ids.append(run_id)
        _write_run(
            root,
            run_id,
            created_at=f"2026-12-24T12:{index:02d}:00+00:00",
            story=f"Story {label}",
            outcome=outcome,
        )

    expected_by_filter = {
        "All results": set(run_ids),
        "Passed": {run_ids[0]},
        "Passed with skips": {run_ids[3]},
        "Skipped only": {run_ids[4]},
        "Has failures": {run_ids[1], run_ids[2]},
        "No tests": {run_ids[5]},
        "Not run yet": {run_ids[6]},
        "Other result": {run_ids[7]},
    }
    assert set(_RESULT_OPTIONS) == set(expected_by_filter)

    at = AppTest.from_function(_render_compare, default_timeout=30)
    at.run(timeout=30)
    assert not at.exception, at.exception
    result_box = next(box for box in at.selectbox if box.label == "Result")
    assert list(result_box.options) == list(_RESULT_OPTIONS)

    for value, expected in expected_by_filter.items():
        result_box = next(box for box in at.selectbox if box.label == "Result")
        result_box.set_value(value)
        at.run(timeout=30)
        assert not at.exception, at.exception
        picker = at.dataframe[0].value
        assert set(picker["Run id"]) == expected, (value, list(picker["Run id"]))
        assert len(picker) == len(expected)

    # A skipped-only run is never presented or selectable as Passed.
    result_box = next(box for box in at.selectbox if box.label == "Result")
    result_box.set_value("Skipped only")
    at.run(timeout=30)
    skipped_table = at.dataframe[0].value
    assert list(skipped_table["Result"]) == ["0 passed, 2 skipped"]


def test_merge_rerun_results_keeps_passing_tests() -> None:
    """A failed-only rerun must merge back into the previous full result."""
    from src.pipeline_run_service import merge_rerun_results
    from src.pytest_output_parser import RunResult, TestResult

    def tr(name: str, status: str) -> TestResult:
        return TestResult(name=name, status=status, duration=1.0, error_message="", file_path="")

    previous = RunResult(
        results=[tr("test_a", "passed"), tr("test_b", "failed"), tr("test_c", "passed")],
        total=3,
        passed=2,
        failed=1,
    )
    rerun = RunResult(
        results=[tr("test_b", "failed")],  # still fails on rerun
        total=1,
        passed=0,
        failed=1,
    )
    merged = merge_rerun_results(previous, rerun)
    assert len(merged.results) == 3, "passing tests must not be dropped"
    assert merged.results[0].name == "test_a" and merged.results[0].status == "passed"
    assert merged.results[1].name == "test_b" and merged.results[1].status == "failed"
    assert merged.results[2].name == "test_c" and merged.results[2].status == "passed"
    assert merged.total == 3 and merged.passed == 2 and merged.failed == 1


def test_merge_rerun_updates_fixed_test() -> None:
    from src.pipeline_run_service import merge_rerun_results
    from src.pytest_output_parser import RunResult, TestResult

    def tr(name: str, status: str) -> TestResult:
        return TestResult(name=name, status=status, duration=1.0, error_message="", file_path="")

    previous = RunResult(results=[tr("test_a", "failed")], total=1, failed=1)
    rerun = RunResult(results=[tr("test_a", "passed")], total=1, passed=1)
    merged = merge_rerun_results(previous, rerun)
    assert merged.results[0].status == "passed"
    assert merged.passed == 1 and merged.failed == 0


@pytest.fixture(autouse=True)
def _isolated_storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A temp artefacts root resolved through src/paths, with clean singletons."""
    from src.run_result_persistence import _reset_db
    from src.storage import reset_storage

    for name in (
        "TANCAT_STORAGE_ROOT",
        "AITEST_STORAGE_ROOT",
        "TANCAT_DEV_STORAGE",
        "TANCAT_ARTEFACTS_ROOT",
        "TANCAT_WORKSPACE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    root = tmp_path / "custom-artefacts"
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(root))
    reset_storage()
    _reset_db()
    yield root
    reset_storage()
    _reset_db()


def _write_run(
    root: Path,
    run_id: str,
    *,
    workspace: str = "default",
    story: str = "Blue Top cart",
    url: str = "https://automationexercise.com/products",
    created_at: str = "2026-12-23T09:12:00+00:00",
    outcome: dict[str, int] | None = None,
    readable_run_json: bool = True,
) -> Path:
    workspace_dir = root if workspace == "default" else root / workspace
    run_dir = workspace_dir / "runs" / run_id
    package = run_dir / "package"
    package.mkdir(parents=True, exist_ok=True)
    if readable_run_json:
        data: dict[str, object] = {
            "run_id": run_id,
            "kind": "generate",
            "workspace": workspace,
            "created_at": created_at,
            "story": story,
            "url": url,
        }
        if outcome is not None:
            data["outcome"] = outcome
        (run_dir / "run.json").write_text(json.dumps(data), encoding="utf-8")
    else:
        (run_dir / "run.json").write_text("{not json", encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": run_id,
                "run_id": run_id,
                "created_at": created_at,
                "source_story": story,
                "starting_url": url,
                "generated_test_files": ["test_demo.py"],
            }
        ),
        encoding="utf-8",
    )
    (package / "test_demo.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")
    return package


def _persist(package: Path, results: list[tuple[str, str]]) -> None:
    from src.pytest_output_parser import RunResult, TestResult
    from src.run_result_persistence import persist_run_result

    parsed = [
        TestResult(name=name, status=status, duration=0.1, error_message="", file_path="") for name, status in results
    ]
    run_result = RunResult(
        results=parsed,
        total=len(parsed),
        passed=sum(1 for _name, status in results if status == "passed"),
        failed=sum(1 for _name, status in results if status == "failed"),
        skipped=sum(1 for _name, status in results if status == "skipped"),
    )
    persist_run_result(run_result, test_package=str(package))


def _render_compare() -> None:  # pragma: no cover - executed by AppTest
    from src.ui.ui_run_comparison import RunComparison

    RunComparison().render()


def test_active_runs_come_from_custom_artefacts_root_and_ledger_result_wins(
    _isolated_storage_root: Path,
) -> None:
    from src.ui.ui_run_comparison import list_active_runs

    root = _isolated_storage_root
    new_package = _write_run(
        root,
        "20261223-091200-generate",
        created_at="2026-12-23T09:12:00+00:00",
        outcome={"total": 1, "passed": 0, "failed": 1, "skipped": 0, "errors": 0},
    )
    _persist(new_package, [("test_a", "passed"), ("test_b", "failed")])
    _write_run(
        root,
        "20261222-101500-generate",
        created_at="2026-12-22T10:15:00+00:00",
        outcome={"total": 1, "passed": 1, "failed": 0, "skipped": 0, "errors": 0},
    )
    _write_run(
        root,
        "20261221-081000-generate",
        workspace="other",
        story="Other story",
        url="https://example.org/checkout",
        created_at="2026-12-21T08:10:00+00:00",
        outcome={"total": 1, "passed": 1, "failed": 0, "skipped": 0, "errors": 0},
    )
    _write_run(root, "20261220-070000-generate", readable_run_json=False)
    legacy = root / "generated_tests" / "legacy.package"
    legacy.mkdir(parents=True)
    (legacy / "package_manifest.json").write_text(json.dumps({"package_name": "legacy.package"}), encoding="utf-8")

    runs, looked = list_active_runs()

    assert looked == root
    assert [run.run_id for run in runs] == [
        "20261223-091200-generate",
        "20261222-101500-generate",
        "20261221-081000-generate",
    ]
    assert "legacy.package" not in [run.run_id for run in runs]
    newest = runs[0]
    assert newest.package_dir == new_package
    assert newest.workspace == "default"
    assert newest.date_text == "Dec 23, 09:12"
    assert newest.story == "Blue Top cart"
    assert newest.site == "automationexercise.com"
    assert newest.result == "1 passed, 1 failed", "ledger result must win over stale run.json outcome"
    assert newest.execution is not None
    other = runs[2]
    assert other.workspace == "other"
    assert other.site == "example.org"


def test_empty_picker_has_no_raw_path_and_names_run_and_fix(_isolated_storage_root: Path) -> None:
    at = AppTest.from_function(_render_compare, default_timeout=30)
    at.run(timeout=30)

    assert not at.exception, at.exception
    infos = " ".join(str(item.value) for item in at.info)
    assert infos == "No runs recorded yet. Run a suite from Run & Fix to create one."
    assert str(_isolated_storage_root) not in infos
    assert "tancat run-tests" not in infos


def test_picker_lists_custom_root_runs_and_compares_two(_isolated_storage_root: Path) -> None:
    root = _isolated_storage_root
    old_package = _write_run(root, "20261222-101500-generate", created_at="2026-12-22T10:15:00+00:00")
    _persist(old_package, [("test_a", "passed"), ("test_b", "passed")])
    new_package = _write_run(root, "20261223-091200-generate", created_at="2026-12-23T09:12:00+00:00")
    _persist(new_package, [("test_a", "passed"), ("test_b", "failed")])
    _write_run(
        root,
        "20261221-081000-generate",
        workspace="other",
        story="Other story",
        url="https://example.org/checkout",
        created_at="2026-12-21T08:10:00+00:00",
        outcome={"total": 1, "passed": 1, "failed": 0, "skipped": 0, "errors": 0},
    )
    legacy = root / "generated_tests" / "legacy.package"
    legacy.mkdir(parents=True)
    (legacy / "package_manifest.json").write_text(json.dumps({"package_name": "legacy.package"}), encoding="utf-8")

    at = AppTest.from_function(_render_compare, default_timeout=30)
    at.run(timeout=30)

    assert not at.exception, at.exception
    labels = [item.label for item in at.selectbox]
    assert "Story" in labels
    assert "Site" in labels
    assert "Workspace" in labels
    assert "Result" in labels
    assert "Run A" in labels
    assert "Run B" in labels

    picker = at.dataframe[0].value
    assert list(picker.columns) == ["Date", "Story", "Site", "Workspace", "Result", "Run id"]
    assert list(picker["Run id"]) == [
        "20261223-091200-generate",
        "20261222-101500-generate",
        "20261221-081000-generate",
    ]
    assert "legacy.package" not in picker["Run id"].tolist()
    assert picker.loc[picker["Run id"] == "20261223-091200-generate", "Result"].iloc[0] == "1 passed, 1 failed"
    assert picker.loc[picker["Run id"] == "20261223-091200-generate", "Date"].iloc[0] == "Dec 23, 09:12"

    comparison = at.dataframe[1].value
    assert list(comparison["Test"]) == ["test_a", "test_b"]
    assert list(comparison["Change"]) == ["Same", "Regressed"]

    story_box = next(box for box in at.selectbox if box.label == "Story")
    story_box.set_value("Other story")
    at.run(timeout=30)
    filtered_picker = at.dataframe[0].value
    assert list(filtered_picker["Run id"]) == ["20261221-081000-generate"]
    assert len(at.dataframe) == 1, "fewer than two matching runs shows the filter table only"
