"""j-0447: every export is produced from a fresh run layout and tells the truth.

Fixture: one run package under <root>/<ws>/runs/<run-id>/package with a sibling
evidence/ directory, one pass, one fail, one skip. No browser, no network.
"""

from __future__ import annotations

import csv
import io
import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import pytest

from src.evidence_bundle import create_evidence_bundle
from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.generated_conftest import install_into
from src.pipeline_run_service import PipelineRunService
from src.run_history_cli import format_run_history_table
from src.sqlite_persistence import SQLitePersistence

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
)
_RUN_ID = "20261216-133759-generate"
_LONG_ERROR = "Section 'Blue Top' shows no price. " + "detail " * 260 + "END-OF-FULL-MESSAGE"

TEST_FILE = '''"""Fixture: one pass, one fail, one skip."""
import time

import pytest


def test_01_pass():
    time.sleep(0.02)


def test_02_fail():
    assert "expected" == "actual"


def test_03_skip():
    pytest.skip("check not run: no page was recorded")
'''


def _sidecar(name: str, status: str, shot: str, *, verified: bool, failed: bool = False) -> dict[str, Any]:
    number = {"test_01_pass": "01", "test_02_fail": "02", "test_03_skip": "03"}[name]
    result: dict[str, Any] = {"status": "failed" if failed else "passed", "run_count": 1}
    if failed:
        result["error"] = _LONG_ERROR
        result["failure_note"] = _LONG_ERROR
    verification = (
        {
            "test_name": name,
            "status": "verified_by_element",
            "label": "verified by element",
            "checked": "'#buy'",
            "page_url": "https://example.test/",
            "reason": "",
        }
        if verified
        else {
            "test_name": name,
            "status": "unverified",
            "label": "unverified",
            "checked": "",
            "page_url": "",
            "reason": "1 of 4 placeholders unresolved: 'cart badge'",
        }
    )
    return {
        "schema_version": "1.0",
        "test": {
            "name": name,
            "condition_ref": f"TC01.{number}",
            "story_ref": f"S{number}",
            "status": status,
            "duration_s": 0.02,
            "criterion": f"criterion for {name}",
            "expected": f"expected result for {name}",
            "verification": verification,
            "selector_reuses": [],
        },
        "page": {"url": "https://example.test/"},
        "run_history": {
            "total_runs": 1,
            "passed_runs": 1 if status == "passed" else 0,
            "failed_runs": 1 if status == "failed" else 0,
            **({"skipped_runs": 1} if status == "skipped" else {}),
        },
        "steps": [
            {
                "step": 1,
                "type": "navigate",
                "label": "Navigate to https://example.test/",
                "value": "https://example.test/",
                "screenshot": shot,
                "element": {},
                "url": "https://example.test/",
                "frame_url": "https://example.test/",
                "frame_doc_width": 1280,
                "frame_doc_height": 900,
                "result": {"status": "passed", "run_count": 1},
            },
            {
                "step": 2,
                "type": "assertion" if failed else "click",
                "label": "Buy item",
                "locator": "#buy",
                "screenshot": shot,
                "element": {
                    "viewport_pct": {"x": 40.0, "y": 60.0},
                    "doc_width": 1280,
                    "doc_height": 900,
                },
                "url": "https://example.test/",
                "frame_url": "https://example.test/",
                "frame_doc_width": 1280,
                "frame_doc_height": 900,
                "result": result,
            },
        ],
        "page_expectations": [],
        "journey": {},
    }


def _make_run(tmp_path: Path) -> tuple[Path, Path, Path]:
    storage = tmp_path / "storage"
    package = storage / "ws" / "runs" / _RUN_ID / "package"
    evidence = package.parent / "evidence"
    evidence.mkdir(parents=True)
    package.mkdir(parents=True)
    (package.parent / "run.json").write_text(
        json.dumps({"run_id": _RUN_ID, "kind": "generate", "workspace": "ws"}), encoding="utf-8"
    )
    (package / "test_fixture.py").write_text(TEST_FILE, encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "run_id": _RUN_ID,
                "created_at": "2026-12-16T13:37:59",
                "source_story": "fixture story",
                "starting_url": "https://example.test/",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "llama",
                "generated_test_files": ["test_fixture.py"],
                "page_object_files": [],
                "scrape_manifest_path": "scrape_manifest.json",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (package / "coverage_summary.json").write_text(
        json.dumps(
            {
                "generated_at": "2026-12-16T13:37:59.746036",
                "journey_count": 3,
                "unresolved_placeholder_count": 1,
                "unresolved_placeholders": [
                    "pytest.skip(\"Skipping: unresolved placeholders for: 'cart badge'. 3 of 4 placeholders resolved\")"
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (package / "verification_strength.json").write_text(
        json.dumps(
            {
                "generated_at": "2026-12-16T13:37:59",
                "verdicts": [
                    {
                        "test_name": "test_01_pass",
                        "status": "verified_by_element",
                        "label": "verified by element",
                        "checked": "'#buy'",
                        "page_url": "https://example.test/",
                        "reason": "",
                    },
                    {
                        "test_name": "test_02_fail",
                        "status": "verified_by_element",
                        "label": "verified by element",
                        "checked": "'#buy'",
                        "page_url": "https://example.test/",
                        "reason": "",
                    },
                    {
                        "test_name": "test_03_skip",
                        "status": "unverified",
                        "label": "unverified",
                        "checked": "",
                        "page_url": "",
                        "reason": "1 of 4 placeholders unresolved: 'cart badge'",
                    },
                ],
                "selector_reuses": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    for name, status, shot, verified, failed in (
        ("test_01_pass", "passed", "pass.png", True, False),
        ("test_02_fail", "failed", "fail.png", True, True),
        ("test_03_skip", "skipped", "skip.png", False, False),
    ):
        (evidence / f"{name}.evidence.json").write_text(
            json.dumps(_sidecar(name, status, shot, verified=verified, failed=failed), indent=2),
            encoding="utf-8",
        )
        (evidence / shot).write_bytes(_PNG)
    install_into(package)
    return storage, package, evidence


@pytest.fixture(autouse=True)
def _isolated_meter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.usage_meter import UsageMeter

    monkeypatch.setattr(UsageMeter, "_ledger", lambda self: tmp_path / "usage_ledger.json")
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "0")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))


def _run(storage: Path, package: Path) -> Any:
    from src.storage import init_storage, reset_storage

    reset_storage()
    init_storage(root=storage, workspace="ws")
    return PipelineRunService().run_saved_test(str(package), persist=False, cwd=str(storage))


def test_the_run_writes_junit_and_its_log_and_the_exports_tell_the_truth(tmp_path: Path) -> None:
    storage, package, evidence = _make_run(tmp_path)
    run_dir = package.parent

    execution = _run(storage, package)
    result = execution.run_result
    assert execution.return_code == 1
    assert (result.passed, result.failed, result.skipped) == (1, 1, 1)
    assert result.duration > 0

    # Run's own JUnit and log exist in the layout paths.py names.
    junit_path = run_dir / "report" / "junit.xml"
    assert junit_path.is_file(), "the run wrote no junit.xml in report/"
    junit_root = ET.parse(junit_path).getroot()
    suite = junit_root.find("testsuite") if junit_root.tag == "testsuites" else junit_root
    assert suite is not None
    assert suite.get("tests") == "3"
    assert suite.get("failures") == "1"
    assert suite.get("skipped") == "1"
    assert (run_dir / "logs" / "run.log").is_file()

    # Manifest: relative paths, outcome counts, markdown label.
    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    assert manifest["duration_s"] == pytest.approx(round(result.duration, 3))
    assert (manifest["total"], manifest["passed"], manifest["failed"], manifest["skipped"]) == (3, 1, 1, 1)
    assert all(not Path(p).is_absolute() for p in manifest["evidence_paths"])
    assert all((package / p).resolve().exists() for p in manifest["evidence_paths"])
    assert {"html", "markdown", "json"} <= {r["format"] for r in manifest["reports"]}
    assert all(not Path(r["path"]).is_absolute() for r in manifest["reports"])

    # report_local.json: summary, skipped with reason, no "verified" on the failed row,
    # story_ref/screenshots/page_url on passed rows, expected locators not test names.
    payload = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    assert payload["run_id"] == _RUN_ID
    assert payload["summary"]["passed"] == 1
    assert payload["summary"]["failed"] == 1
    assert payload["summary"]["skipped"] == 1
    assert payload["summary"]["duration_s"] == pytest.approx(round(result.duration, 3))
    rows = {row["test_id"].split("[")[0]: row for row in payload["coverage"]}
    skipped = rows["test_03_skip"]
    assert skipped["status"] == "skipped"
    assert skipped["skip_reason"] == "check not run: no page was recorded"
    assert skipped["run_result"] == "check not run: no page was recorded"
    passed = rows["test_01_pass"]
    assert passed["story_ref"] == "S01"
    assert passed["page_url"] == "https://example.test/"
    assert passed["screenshots"], "passed row carries its screenshots"
    assert all((package / s["path"]).resolve().exists() for s in passed["screenshots"])
    assert passed["expected_locators"] == ["#buy"]
    assert "test_01_pass" not in " ".join(passed["expected_locators"])
    failed = rows["test_02_fail"]
    assert failed["verification"]["label"] != "verified by element"
    assert "verified_by_element" != failed["verification"]["status"]
    assert failed["verdict"]["status"] == "failed"

    # report_local.md: same summary, skipped/reason, failed not verified, paths resolve.
    markdown = (package / "report_local.md").read_text(encoding="utf-8")
    assert "**Skipped:** 1" in markdown
    assert "**Skip reason:** check not run: no page was recorded" in markdown
    assert f"**Total Duration:** {result.duration:.2f}s" in markdown
    failed_md = markdown.split("### 2.", 1)[1].split("### 3.", 1)[0]
    assert "verified by element" not in failed_md
    assert "was not proven" in failed_md
    assert "**Run:** " + _RUN_ID in markdown

    # Sidecars stamped: run id, timestamps, outcome/verdict, skip reason, history fixed.
    for name, status in (("test_01_pass", "passed"), ("test_02_fail", "failed"), ("test_03_skip", "skipped")):
        sidecar = json.loads((evidence / f"{name}.evidence.json").read_text(encoding="utf-8"))
        assert sidecar["run_id"] == _RUN_ID
        assert sidecar["started_at"] and sidecar["finished_at"]
        test = sidecar["test"]
        assert test["outcome"] == status
        assert test["verdict"]["status"] == status
        assert test["verification_scope"] == "generation-time"
        assert not str(sidecar["steps"][0]["screenshot"]).startswith("evidence/")
        if status == "skipped":
            assert test["skip_reason"] == "check not run: no page was recorded"
            assert sidecar["run_history"]["failed_runs"] == 0
        if status == "failed":
            assert "verified_by_element" not in json.dumps(test["verdict"])

    strength = json.loads((package / "verification_strength.json").read_text(encoding="utf-8"))
    failed_verdict = next(v for v in strength["verdicts"] if v["test_name"] == "test_02_fail")
    assert failed_verdict["status"] == "failed"
    assert "verified_by_element" not in json.dumps(failed_verdict)

    coverage = json.loads((package / "coverage_summary.json").read_text(encoding="utf-8"))
    assert coverage["unresolved_placeholders"] == ["cart badge"]

    # Evidence CLI exports from the workspace index find all three sidecars.
    from src.storage import init_storage, reset_storage

    reset_storage()
    init_storage(root=storage, workspace="ws")
    db = SQLitePersistence(db_path=tmp_path / "index.sqlite")
    index = EvidenceIndex(db=db)
    assert index.build_or_refresh() == 3
    assert len(index.search()) == 3

    csv_text = export_evidence(index, "csv", charge_meter=False, enforce_cap=False)
    csv_rows = list(csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff"))))
    assert len(csv_rows) == 3
    header = csv_rows[0].keys()
    for column in ("reason", "criterion", "verdict", "run_time"):
        assert column in header
    by_name = {row["test_name"]: row for row in csv_rows}
    assert by_name["test_03_skip"]["reason"] == "check not run: no page was recorded"
    assert by_name["test_03_skip"]["verdict"] == "skipped"
    assert by_name["test_02_fail"]["reason"].endswith("END-OF-FULL-MESSAGE")
    assert "criterion for test_01_pass" == by_name["test_01_pass"]["criterion"]
    assert by_name["test_01_pass"]["run_time"]

    ndjson = [
        json.loads(line)
        for line in export_evidence(index, "ndjson", charge_meter=False, enforce_cap=False).splitlines()
    ]
    assert len(ndjson) == 3
    nd_skip = next(record for record in ndjson if record["test"]["name"] == "test_03_skip")
    assert nd_skip["run_history"]["failed_runs"] == 0
    assert nd_skip["test"]["skip_reason"] == "check not run: no page was recorded"

    junit_text = export_evidence(index, "junit", charge_meter=False, enforce_cap=False)
    export_root = ET.fromstring(junit_text)
    export_suite = export_root.find("testsuite")
    assert export_suite is not None
    assert (export_suite.get("tests"), export_suite.get("failures"), export_suite.get("skipped")) == ("3", "1", "1")
    assert float(export_suite.get("time", "0")) == pytest.approx(round(result.duration, 3))
    cases = export_suite.findall("testcase")
    assert len({case.get("classname") for case in cases}) == 1
    assert cases[0].get("classname") != "automationexercise.products"
    skipped_case = next(case for case in cases if case.find("skipped") is not None)
    skipped_elem = skipped_case.find("skipped")
    assert skipped_elem is not None
    assert "check not run" in (skipped_elem.get("message", "") + (skipped_elem.text or ""))
    failed_case = next(case for case in cases if case.find("failure") is not None)
    failure_elem = failed_case.find("failure")
    assert failure_elem is not None
    assert failure_elem.get("message", "").endswith("END-OF-FULL-MESSAGE")
    assert len(failure_elem.get("message", "")) > 200

    # Bundle resolves the sibling evidence dir from package or run dir.
    for target in (package, run_dir):
        zip_path, count = create_evidence_bundle(target, output=tmp_path / f"{target.name}.zip")
        assert count >= 6
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
        assert all(name.startswith("evidence/") for name in names)
        assert "evidence/test_03_skip.evidence.json" in names

    # Run history DB: date/package readable, error_message filled for failed/skipped.
    history_db = SQLitePersistence(db_path=tmp_path / "history.sqlite")
    history_db.persist_run_result(result, str(package), run_id=_RUN_ID)
    loaded = history_db.load_run_result(_RUN_ID)
    assert loaded is not None
    by_test = {item.name: item for item in loaded.results}
    assert by_test["test_02_fail"].error_message
    assert by_test["test_03_skip"].error_message == "check not run: no page was recorded"
    table = format_run_history_table([loaded])
    assert "2026-12-16 13:37" in table
    assert _RUN_ID in table
    assert "C:\\" not in table and "C:/" not in table
