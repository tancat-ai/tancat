"""Export meter policy (t-2150 R7 / t-2160).

Owner policy: charge an export only after a successful write. Repeating the
same destination + format + content counts once, a failed write records
nothing and leaves no partial file, and rebuilding the same package's Jira
report does not grow the ledger on every rewrite.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.pipeline_report_service import PipelineReportService
from src.pytest_output_parser import RunResult, TestResult
from src.sqlite_persistence import SQLitePersistence
from src.usage_meter import UsageMeter
from tests.test_usage_meter import _paid_license


@pytest.fixture(autouse=True)
def _isolated_meter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every case on its own empty ledger and an unlicensed tier."""
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.delenv("AITEST_ENFORCE_FREE_TIER", raising=False)
    monkeypatch.setattr(UsageMeter, "_ledger", lambda self: tmp_path / "usage_ledger.json")


@pytest.fixture
def index(tmp_path: Path) -> EvidenceIndex:
    """Two sidecars (one pass, one fail) in a throwaway index."""
    db = SQLitePersistence(db_path=tmp_path / "evidence.sqlite")
    idx = EvidenceIndex(db=db)
    base = tmp_path / "generated_tests"
    base.mkdir()
    for name, status in (("test_checkout", "passed"), ("test_cart", "failed")):
        sidecar = {
            "schema_version": "1.0",
            "test": {
                "name": f"{name}[chromium]",
                "condition_ref": "TC01.01",
                "story_ref": "S01",
                "status": status,
                "duration_s": 1.0,
            },
            "page": {"url": "https://automationexercise.com/view_cart"},
            "steps": [
                {"step": 1, "type": "navigate", "label": "Open page"},
                {"step": 2, "type": "assertion", "label": "Content visible"},
            ],
            "page_expectations": [],
        }
        (base / f"{name}[chromium].evidence.json").write_text(json.dumps(sidecar), encoding="utf-8")
    idx.build_or_refresh(base_dir=base)
    return idx


def test_export_same_destination_twice_follows_export_policy(index: EvidenceIndex, tmp_path: Path) -> None:
    meter = UsageMeter()
    out = tmp_path / "evidence.csv"

    assert export_evidence(index, "csv", output=out, enforce_cap=False) == str(out)
    first_bytes = out.read_bytes()
    assert meter.count_exports_this_month() == 1

    # Same destination + format + content -> one export, file still valid.
    export_evidence(index, "csv", output=out, enforce_cap=False)
    assert out.read_bytes() == first_bytes
    assert meter.count_exports_this_month() == 1

    # Different content to the same destination is a new export.
    export_evidence(index, "csv", status="failed", output=out, enforce_cap=False)
    assert meter.count_exports_this_month() == 2

    # Same content to a different destination is a new export too.
    other = tmp_path / "other.csv"
    export_evidence(index, "csv", output=other, enforce_cap=False)
    assert meter.count_exports_this_month() == 3


def test_failed_export_write_is_not_recorded(index: EvidenceIndex, tmp_path: Path) -> None:
    meter = UsageMeter()
    out = tmp_path / "missing-parent" / "evidence.csv"

    with pytest.raises(OSError) as exc_info:
        export_evidence(index, "csv", output=out, enforce_cap=False)

    assert not out.exists()
    assert not out.parent.exists()
    assert meter.count_exports_this_month() == 0
    assert "\n" not in str(exc_info.value).strip()


def test_jira_report_rebuild_records_one_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _paid_license(monkeypatch, tier="self-serve")
    meter = UsageMeter()
    pkg = tmp_path / "pkg"
    run_result = RunResult(
        results=[
            TestResult(
                name="test_01_checkout",
                status="passed",
                duration=1.0,
                error_message="",
                file_path="generated_tests/test_checkout.py",
            )
        ],
        total=1,
        passed=1,
        failed=0,
        duration=1.0,
    )
    service = PipelineReportService()

    for _ in range(2):
        bundle = service.build_reports(
            criteria_text="1. checkout works",
            generated_code="def test_01_checkout(page):\n    pass",
            run_result=run_result,
            package_dir=str(pkg),
            jira_project_key="payments",
        )
        assert bundle.jira_report_path
        assert Path(bundle.jira_report_path).exists()

    assert meter.count_exports_this_month() == 1
    ledger = json.loads((tmp_path / "usage_ledger.json").read_text(encoding="utf-8"))
    assert len(ledger["exports"]) == 1
    assert ledger["exports"][0]["format"] == "jira"
