"""t-2150 R6: EvidenceIndex canonical keys, cross-base idempotency and purge.

One sidecar must be one row whichever scan root finds it (workspace root or
``generated_tests``), and a refresh must drop rows whose sidecar is gone.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.sqlite_persistence import SQLitePersistence

RUN_ID = "20261221-133939-generate"


def _sidecar_payload(
    test_name: str = "test_x",
    *,
    status: str = "passed",
    page_url: str = "https://automationexercise.com/view_cart",
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "test": {
            "name": test_name,
            "condition_ref": "TC01.01",
            "story_ref": "S06",
            "status": status,
        },
        "page": {"url": page_url},
        "steps": [
            {"step": 1, "type": "navigate", "label": "open cart", "value": page_url},
            {"step": 2, "type": "assertion", "label": "cart visible"},
        ],
    }


def _write_sidecar(path: Path, test_name: str = "test_x", *, status: str = "passed") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_sidecar_payload(test_name, status=status)), encoding="utf-8")
    return path


def _row_count(index: EvidenceIndex) -> int:
    return int(index._conn.execute("SELECT COUNT(*) FROM evidence_index").fetchone()[0])


def _insert_legacy_row(index: EvidenceIndex, sidecar_path: str, test_name: str = "test_x") -> None:
    """Insert a row shaped like the old relative-key index."""
    index._conn.execute(
        """
        INSERT INTO evidence_index
            (sidecar_path, test_name, condition_ref, story_ref, status,
             page_url, step_labels, step_types, step_locators, step_values,
             test_package, file_mtime, indexed_at, run_at)
        VALUES (?, ?, 'TC01.01', 'S06', 'passed', '', '', '', '', '', 'legacy', 0.0, '', '')
        """,
        (sidecar_path, test_name),
    )
    index._conn.commit()


def _run_sidecar(workspace: Path, test_name: str = "test_x", *, status: str = "passed") -> Path:
    return _write_sidecar(
        workspace / "runs" / RUN_ID / "evidence" / f"{test_name}.evidence.json",
        test_name,
        status=status,
    )


def test_one_sidecar_indexed_from_workspace_and_generated_tests_bases_is_one_row(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    generated_tests = workspace / "generated_tests"
    generated_tests.mkdir(parents=True)
    sidecar = _run_sidecar(workspace)

    index = EvidenceIndex(db=SQLitePersistence(db_path=tmp_path / "idx.sqlite"))

    assert index.build_or_refresh(base_dir=workspace, force=True) == 1
    assert _row_count(index) == 1
    first_key = index.search()[0].sidecar_path
    assert Path(first_key).is_absolute()

    # The UI scans generated_tests; the run-layout sidecar is reached there too
    # and must land on the SAME canonical key, not a second row.
    assert index.build_or_refresh(base_dir=generated_tests, force=True) == 1
    assert _row_count(index) == 1
    results = index.search()
    assert len(results) == 1
    assert results[0].sidecar_path == first_key
    assert Path(results[0].sidecar_path) == sidecar.resolve()

    # Search, filters and every export still find the row.
    assert len(index.search(query="test_x")) == 1
    options = index.get_filter_options()
    assert options.total_indexed == 1
    assert options.statuses == ["passed"]
    assert results[0].test_package == RUN_ID
    assert index.get_test_package_path(results[0].sidecar_path).is_file()
    assert index.get_sidecar_detail(results[0].sidecar_path) is not None

    csv_text = export_evidence(index, "csv", charge_meter=False, enforce_cap=False)
    assert "test_x" in csv_text
    assert len(csv_text.strip().splitlines()) == 2
    ndjson_lines = export_evidence(index, "ndjson", charge_meter=False, enforce_cap=False).splitlines()
    assert len(ndjson_lines) == 1
    junit_text = export_evidence(index, "junit", charge_meter=False, enforce_cap=False)
    assert 'tests="1"' in junit_text


def test_force_refresh_removes_rows_for_deleted_sidecars(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    generated_tests = workspace / "generated_tests"
    generated_tests.mkdir(parents=True)
    run_sidecar = _run_sidecar(workspace, "test_run")
    legacy_sidecar = _write_sidecar(
        generated_tests / "test_pkg" / "evidence" / "test_pkg.evidence.json",
        "test_pkg",
    )

    index = EvidenceIndex(db=SQLitePersistence(db_path=tmp_path / "idx.sqlite"))
    assert index.build_or_refresh(base_dir=workspace, force=True) == 2
    assert _row_count(index) == 2
    assert {r.test_name for r in index.search()} == {"test_run", "test_pkg"}
    assert index.get_filter_options().total_indexed == 2

    legacy_sidecar.unlink()
    assert index.build_or_refresh(base_dir=workspace, force=True) == 1
    assert _row_count(index) == 1
    assert {r.test_name for r in index.search()} == {"test_run"}
    assert index.get_filter_options().total_indexed == 1
    csv_text = export_evidence(index, "csv", charge_meter=False, enforce_cap=False)
    assert "test_run" in csv_text
    assert "test_pkg" not in csv_text

    run_sidecar.unlink()
    assert index.build_or_refresh(base_dir=workspace, force=True) == 0
    assert _row_count(index) == 0
    assert index.search() == []
    assert index.get_filter_options().total_indexed == 0
    csv_after = export_evidence(index, "csv", charge_meter=False, enforce_cap=False)
    rows = list(io.StringIO(csv_after.lstrip("\ufeff")))
    assert len(rows) == 1  # header only, no deleted test


def test_force_refresh_same_base_keeps_one_row(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    _run_sidecar(workspace)
    index = EvidenceIndex(db=SQLitePersistence(db_path=tmp_path / "idx.sqlite"))

    assert index.build_or_refresh(base_dir=workspace, force=True) == 1
    assert _row_count(index) == 1
    assert index.build_or_refresh(base_dir=workspace, force=True) == 1
    assert _row_count(index) == 1
    assert index.build_or_refresh(base_dir=workspace, force=False) == 0
    assert _row_count(index) == 1
    assert len(index.search()) == 1


def test_old_relative_and_absolute_rows_are_deduped_on_refresh(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    generated_tests = workspace / "generated_tests"
    generated_tests.mkdir(parents=True)
    sidecar = _run_sidecar(workspace)

    index = EvidenceIndex(db=SQLitePersistence(db_path=tmp_path / "idx.sqlite"))
    _insert_legacy_row(index, f"runs/{RUN_ID}/evidence/test_x.evidence.json")
    _insert_legacy_row(index, str(sidecar))
    assert _row_count(index) == 2

    assert index.build_or_refresh(base_dir=generated_tests, force=True) == 1
    assert _row_count(index) == 1
    assert index.search()[0].sidecar_path == str(sidecar.resolve())
