"""j-0531 / d-0376: single-test Run history names packages and can scope to this package.

Two saved packages with a test of the same name must both appear, each with
its own package name and run date. The Scope control filters to the package
the selected evidence belongs to; with one package it is hidden and the source
line stays simple.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from src.ui import ui_evidence


def _result(name: str, status: str, duration: float, error: str = "") -> SimpleNamespace:
    return SimpleNamespace(name=name, status=status, duration=duration, error_message=error)


def _run(run_id: str, package: Path, results: list[SimpleNamespace]) -> SimpleNamespace:
    return SimpleNamespace(
        run_id=run_id,
        test_package=str(package),
        created_at="",
        results=results,
    )


def _two_package_runs(tmp_path: Path) -> list[SimpleNamespace]:
    return [
        _run(
            "20261223-091200-generate",
            tmp_path / "runs" / "20261223-091200-generate" / "package",
            [_result("test_shared_check[chromium]", "passed", 12.34)],
        ),
        _run(
            "20261222-101500-generate",
            tmp_path / "runs" / "20261222-101500-generate" / "package",
            [_result("test_shared_check", "failed", 5.6, "Section shows no price")],
        ),
    ]


def _render_history(test_name: str, selected_package: str) -> None:  # pragma: no cover - AppTest
    from pathlib import Path

    from src.ui.ui_evidence import EvidenceViewer

    EvidenceViewer(Path("."))._render_test_run_history(test_name, selected_package)


def _patch_history(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runs: list[SimpleNamespace]) -> None:
    monkeypatch.setattr("src.run_result_persistence.load_all_executions", lambda *a, **k: runs)
    monkeypatch.setattr(
        ui_evidence,
        "get_storage",
        lambda: SimpleNamespace(workspace="default", generated_tests_dir=lambda: tmp_path),
    )


def test_two_packages_list_package_and_allow_scope_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_history(monkeypatch, tmp_path, _two_package_runs(tmp_path))
    at = AppTest.from_function(
        _render_history,
        default_timeout=20,
        args=("test_shared_check[chromium]", "20261223-091200-generate"),
    )
    at.run(timeout=20)
    assert not at.exception, at.exception

    assert len(at.radio) == 1
    scope = at.radio[0]
    assert scope.label == "Scope"
    assert list(scope.options) == ["All packages (2)", "This package"]

    captions = [str(c.value) for c in at.caption]
    assert any(
        "Source: workspace run ledger (run_results.sqlite)" in c
        and "workspace default" in c
        and "showing all packages (2 packages), 2 runs" in c
        for c in captions
    ), captions

    table = at.dataframe[0].value
    assert list(table.columns) == ["Run date", "Package", "Status", "Duration", "Error"]
    assert len(table) == 2
    packages = list(table["Package"])
    assert any("20261223-091200-generate" in p and "Dec 23, 09:12" in p for p in packages), packages
    assert any("20261222-101500-generate" in p and "Dec 22, 10:15" in p for p in packages), packages
    assert list(table["Status"]) == ["Passed", "Failed"]
    assert list(table["Duration"]) == ["12.3s", "5.6s"]

    at.radio[0].set_value("This package").run(timeout=20)
    assert not at.exception, at.exception
    filtered = at.dataframe[0].value
    assert len(filtered) == 1
    assert filtered.iloc[0]["Package"].startswith("20261223-091200-generate")
    assert filtered.iloc[0]["Status"] == "Passed"
    assert any("showing this package (20261223-091200-generate), 1 run" in str(c.value) for c in at.caption)


def test_one_package_hides_scope_and_keeps_source_simple(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [_two_package_runs(tmp_path)[0]]
    _patch_history(monkeypatch, tmp_path, runs)
    at = AppTest.from_function(
        _render_history,
        default_timeout=20,
        args=("test_shared_check[chromium]", "20261223-091200-generate"),
    )
    at.run(timeout=20)
    assert not at.exception, at.exception
    assert list(at.radio) == []
    table = at.dataframe[0].value
    assert len(table) == 1
    assert any(
        "Source: workspace run ledger (run_results.sqlite)" in str(c.value) and "1 package, 1 run." in str(c.value)
        for c in at.caption
    )


def test_no_history_keeps_the_plain_empty_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_history(monkeypatch, tmp_path, [])
    at = AppTest.from_function(
        _render_history,
        default_timeout=20,
        args=("test_missing[chromium]", "20261223-091200-generate"),
    )
    at.run(timeout=20)
    assert not at.exception, at.exception
    assert [str(i.value) for i in at.info] == [
        "No earlier runs of this test are recorded yet. Run the suite again to build a history here."
    ]
    assert list(at.dataframe) == []
    assert list(at.radio) == []


def test_scope_filters_a_legacy_generated_tests_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    legacy_name = "test_20261218_090000_legacy_cart"
    runs = [
        _run(
            "20261223-091200-generate",
            tmp_path / "runs" / "20261223-091200-generate" / "package",
            [_result("test_shared_check", "passed", 10.0)],
        ),
        _run(
            "2026-12-18T09:00:00+00:00",
            tmp_path / "generated_tests" / legacy_name,
            [_result("test_shared_check", "failed", 2.5, "Legacy selector not found")],
        ),
    ]
    _patch_history(monkeypatch, tmp_path, runs)
    at = AppTest.from_function(
        _render_history,
        default_timeout=20,
        args=("test_shared_check", legacy_name),
    )
    at.run(timeout=20)
    assert not at.exception, at.exception
    assert len(at.dataframe[0].value) == 2
    assert any("2026-12-18 09:00" in d for d in at.dataframe[0].value["Run date"])

    at.radio[0].set_value("This package").run(timeout=20)
    assert not at.exception, at.exception
    table = at.dataframe[0].value
    assert len(table) == 1
    assert legacy_name in table.iloc[0]["Package"]
    assert "Dec 18, 09:00" in table.iloc[0]["Package"]
    assert table.iloc[0]["Status"] == "Failed"


def test_iso_timestamp_run_id_is_formatted() -> None:
    assert ui_evidence._format_run_id_date("2026-12-23T09:12:45.123456+00:00") == "2026-12-23 09:12"
    assert ui_evidence._format_run_id_date("20261223-091200-generate") == "2026-12-23 09:12"
    assert ui_evidence._format_run_id_date("manual-run") == "manual-run"


def test_history_rows_keep_existing_shape_and_add_package_identity(tmp_path: Path) -> None:
    runs: list[Any] = _two_package_runs(tmp_path)
    rows = ui_evidence._history_rows_for_test("test_shared_check[chromium]", runs)
    assert len(rows) == 2
    assert rows[0]["Run Date"] == "2026-12-23 09:12"
    assert rows[0]["Package Key"] == "20261223-091200-generate"
    assert rows[0]["Package"] == "20261223-091200-generate (Dec 23, 09:12)"
    assert rows[1]["Package Key"] == "20261222-101500-generate"
    assert rows[1]["Status"] == "failed"
