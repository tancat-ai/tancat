"""t-2221: export P0 gaps - JUnit compatibility and one traceability model.

These tests cover the JUnit XML contract (required suite metadata, strict
failure/error types, matching counts, stable module identity, XML-safe text,
properties, attachment opt-in) and the real condition/story/criterion/test/file
fields carried by every report and evidence export. The offline Windy Road/Ant
shape check is structural because no XSD validator package is installed in the
test environment.
"""

from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from src.coverage_utils import RequirementCoverage
from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.pipeline_report_service import PipelineReportService
from src.pytest_output_parser import RunResult, TestResult
from src.report_builder import build_report_dicts
from src.report_formatters import generate_html_report, generate_jira_report, generate_local_report
from src.sqlite_persistence import SQLitePersistence


def _write_sidecar(
    evidence_dir: Path,
    filename: str,
    *,
    test_name: str = "test_checkout[chromium]",
    condition_ref: str = "TC01.01",
    story_ref: str = "S01",
    status: str = "failed",
    duration_s: float = 2.5,
    criterion: str = "Clicking pays",
    steps: list[dict[str, Any]] | None = None,
    **extra_test: Any,
) -> Path:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    sidecar = {
        "schema_version": "1.0",
        "test": {
            "name": test_name,
            "condition_ref": condition_ref,
            "story_ref": story_ref,
            "status": status,
            "duration_s": duration_s,
            "criterion": criterion,
            **extra_test,
        },
        "page": {"url": "https://example.test/"},
        "steps": steps if steps is not None else [],
    }
    path = evidence_dir / filename
    path.write_text(json.dumps(sidecar), encoding="utf-8")
    return path


def _make_run_package(
    tmp_path: Path,
    run_id: str,
    *,
    test_file: str = "test_checkout.py",
    test_function: str = "test_checkout",
    manifest: bool = True,
) -> tuple[Path, Path]:
    run_dir = tmp_path / "runs" / run_id
    package = run_dir / "package"
    evidence = run_dir / "evidence"
    package.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": run_id, "kind": "run"}), encoding="utf-8")
    (package / test_file).write_text(f"def {test_function}(page):\n    pass\n", encoding="utf-8")
    if manifest:
        (package / "package_manifest.json").write_text(
            json.dumps({"package_name": "checkout", "generated_test_files": [test_file]}),
            encoding="utf-8",
        )
    return package, evidence


def _index(base_dir: Path, db_name: str = "index.sqlite") -> EvidenceIndex:
    index = EvidenceIndex(SQLitePersistence(db_path=base_dir / db_name))
    index.build_or_refresh(base_dir=base_dir, force=True)
    return index


def _export_junit(index: EvidenceIndex, **kwargs: Any) -> str:
    return export_evidence(index, "junit", enforce_cap=False, charge_meter=False, **kwargs)


def test_junit_meets_offline_windy_road_and_consumer_shape(tmp_path: Path) -> None:
    package, evidence = _make_run_package(tmp_path, "20261223-101112-checkout")
    _write_sidecar(
        evidence,
        "test_checkout[chromium].evidence.json",
        finished_at="2026-12-23T10:11:12.123456+00:00",
        steps=[
            {
                "step": 1,
                "type": "click",
                "label": "Pay",
                "screenshot": "evidence/checkout.png",
                "result": {"status": "failed", "error": "AssertionError: price wrong"},
            }
        ],
    )
    index = _index(tmp_path)
    root = ET.fromstring(_export_junit(index))
    suite = root.find("testsuite")
    assert suite is not None

    # Windy Road/Ant required suite contract (offline structural XSD check).
    for attr in ("name", "timestamp", "hostname", "tests", "failures", "errors", "time"):
        assert suite.get(attr), f"missing JUnit testsuite attribute {attr}"
    assert suite.get("timestamp") == "2026-12-23T10:11:12"
    assert re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}", suite.get("timestamp", ""))
    assert suite.get("tests") == "1"
    assert suite.get("failures") == "1"
    assert suite.get("errors") == "0"
    assert suite.get("skipped") == "0"

    cases = suite.findall("testcase")
    assert len(cases) == 1
    case = cases[0]
    assert case.get("classname") == "test_checkout"
    assert case.get("classname") != "20261223-101112-checkout"
    assert case.get("file") == "test_checkout.py"
    assert case.get("name", "").startswith("TC01.01_")
    assert case.get("time") == "2.500"
    failure = case.find("failure")
    assert failure is not None
    assert failure.get("type") == "failure"
    assert "price wrong" in (failure.get("message") or "")
    props = {prop.get("name"): prop.get("value") for prop in case.findall("properties/property")}
    assert props == {
        "condition_ref": "TC01.01",
        "story_ref": "S01",
        "criterion": "Clicking pays",
        "test_id": "test_checkout",
        "test_file": "test_checkout.py",
    }
    assert case.find("system-out") is None
    # Every failure/error element carries a type attribute.
    for elem in root.iter():
        if elem.tag in ("failure", "error"):
            assert elem.get("type"), f"missing type on {elem.tag}"


def test_junit_classname_and_file_are_stable_across_run_ids(tmp_path: Path) -> None:
    for run_id in ("20261223-101112-first", "20261223-111213-second"):
        package, evidence = _make_run_package(tmp_path, run_id, test_file="test_flow.py", test_function="test_flow")
        _write_sidecar(
            evidence,
            "test_flow[chromium].evidence.json",
            test_name="test_flow[chromium]",
            status="passed",
            steps=[],
        )
    index = _index(tmp_path)
    root = ET.fromstring(_export_junit(index))
    suite = root.find("testsuite")
    assert suite is not None
    cases = suite.findall("testcase")
    assert len(cases) == 2
    assert {c.get("classname") for c in cases} == {"test_flow"}
    assert {c.get("file") for c in cases} == {"test_flow.py"}
    assert all(c.get("classname") not in {"20261223-101112-first", "20261223-111213-second"} for c in cases)


def test_junit_error_and_partial_pass_have_matching_elements_and_counts(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    evidence = package / "evidence"
    _write_sidecar(
        evidence,
        "test_error[chromium].evidence.json",
        test_name="test_error[chromium]",
        condition_ref="TC01.01",
        status="error",
        verdict={"status": "error", "reason": "boom"},
    )
    _write_sidecar(
        evidence,
        "test_partial[chromium].evidence.json",
        test_name="test_partial[chromium]",
        condition_ref="TC01.02",
        status="partial_pass",
    )
    _write_sidecar(
        evidence,
        "test_failed[chromium].evidence.json",
        test_name="test_failed[chromium]",
        condition_ref="TC01.03",
        status="failed",
    )
    _write_sidecar(
        evidence,
        "test_skipped[chromium].evidence.json",
        test_name="test_skipped[chromium]",
        condition_ref="TC01.04",
        status="skipped",
    )
    root = ET.fromstring(_export_junit(_index(tmp_path)))
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "4"
    assert suite.get("failures") == "2"  # failed + partial_pass
    assert suite.get("errors") == "1"
    assert suite.get("skipped") == "1"

    errors = list(suite.iter("error"))
    failures = list(suite.iter("failure"))
    skipped = list(suite.iter("skipped"))
    assert len(errors) == int(suite.get("errors", "0"))
    assert len(failures) == int(suite.get("failures", "0"))
    assert len(skipped) == int(suite.get("skipped", "0"))
    assert errors[0].get("type") == "error"
    assert "boom" in (errors[0].get("message") or "")
    by_name = {c.get("name", "").split("_", 1)[0]: c for c in suite.findall("testcase")}
    assert by_name["TC01.01"].find("error") is not None
    assert by_name["TC01.01"].find("failure") is None
    assert by_name["TC01.02"].find("failure") is not None
    partial_failure = by_name["TC01.02"].find("failure")
    assert partial_failure is not None
    assert partial_failure.get("type") == "partial_pass"
    failed_failure = by_name["TC01.03"].find("failure")
    assert failed_failure is not None
    assert failed_failure.get("type") == "failure"


def test_junit_sanitizes_control_chars_and_keeps_non_ascii(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    evidence = package / "evidence"
    _write_sidecar(
        evidence,
        "test_ctrl[chromium].evidence.json",
        test_name="test_ctrl[chromium]",
        story_ref="S\u000b1",
        steps=[
            {
                "step": 1,
                "type": "click",
                "label": "x",
                "result": {"status": "failed", "error": "bad\u000bchar\u0000 caf\u00e9"},
            }
        ],
    )
    xml_text = _export_junit(_index(tmp_path))
    assert "\u000b" not in xml_text
    assert "\u0000" not in xml_text
    root = ET.fromstring(xml_text)
    failure = root.find(".//failure")
    assert failure is not None
    assert "caf\u00e9" in (failure.get("message") or "")
    assert "bad char" in (failure.get("message") or "")
    props = {prop.get("name"): prop.get("value") for prop in root.findall(".//testcase/properties/property")}
    assert props["story_ref"] == "S 1"


def test_junit_keeps_duplicate_test_names_and_omits_empty_properties(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    evidence = package / "evidence"
    _write_sidecar(
        evidence,
        "a.evidence.json",
        test_name="test_same[chromium]",
        condition_ref="TC01.01",
        status="passed",
    )
    _write_sidecar(
        evidence,
        "b.evidence.json",
        test_name="test_same[chromium]",
        condition_ref="TC01.01",
        status="passed",
    )
    root = ET.fromstring(_export_junit(_index(tmp_path)))
    suite = root.find("testsuite")
    assert suite is not None
    cases = suite.findall("testcase")
    assert len(cases) == 2
    assert suite.get("tests") == "2"
    assert [c.get("name") for c in cases] == [
        "TC01.01_test_same_chromium",
        "TC01.01_test_same_chromium",
    ]
    # A sidecar with no traceability values gets no empty properties element.
    p2 = tmp_path / "pkg2"
    _write_sidecar(
        p2 / "evidence",
        "test_min[chromium].evidence.json",
        test_name="test_min[chromium]",
        condition_ref="",
        story_ref="",
        criterion="",
        status="passed",
    )
    root2 = ET.fromstring(_export_junit(_index(tmp_path, "index2.sqlite")))
    min_case = next(c for c in root2.iter("testcase") if c.get("name") == "_test_min_chromium")
    min_props = {prop.get("name"): prop.get("value") for prop in min_case.findall("properties/property")}
    assert min_props == {"test_id": "test_min"}
    assert min_case.get("file") == ""


def test_junit_system_out_attachments_only_when_requested(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    evidence = package / "evidence"
    _write_sidecar(
        evidence,
        "test_shot[chromium].evidence.json",
        test_name="test_shot[chromium]",
        condition_ref="TC01.01",
        status="failed",
        steps=[
            {
                "step": 1,
                "type": "click",
                "label": "one",
                "screenshot": "evidence/one.png",
                "result": {"status": "failed", "error": "x"},
            },
            {
                "step": 2,
                "type": "click",
                "label": "dup",
                "screenshot": "evidence/one.png",
                "result": {"status": "passed"},
            },
            {
                "step": 3,
                "type": "click",
                "label": "two",
                "screenshot": "evidence\\two.png",
                "result": {"status": "passed"},
            },
        ],
    )
    index = _index(tmp_path)
    default_xml = _export_junit(index)
    assert "[[ATTACHMENT|" not in default_xml
    assert "<system-out" not in default_xml

    attached_xml = _export_junit(index, include_attachments=True)
    root = ET.fromstring(attached_xml)
    system_out = root.find(".//testcase/system-out")
    assert system_out is not None
    text = system_out.text or ""
    assert text.count("[[ATTACHMENT|evidence/one.png]]") == 1
    assert text.count("[[ATTACHMENT|evidence/two.png]]") == 1
    assert "\\" not in text


def test_junit_reproducible_timestamp_and_hostname_can_be_supplied(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    _write_sidecar(
        package / "evidence",
        "test_a[chromium].evidence.json",
        test_name="test_a[chromium]",
        status="passed",
    )
    xml_text = _export_junit(_index(tmp_path), suite_timestamp="2026-12-24T09:08:07+02:00", suite_hostname="ci-runner")
    suite = ET.fromstring(xml_text).find("testsuite")
    assert suite is not None
    assert suite.get("timestamp") == "2026-12-24T09:08:07"
    assert suite.get("hostname") == "ci-runner"


def test_traceability_is_real_in_reports_csv_ndjson_and_junit(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    evidence = package / "evidence"
    package.mkdir()
    (package / "test_checkout.py").write_text(
        '@pytest.mark.evidence(condition_ref="TC01.01", story_ref="S01")\ndef test_checkout(page):\n    pass\n',
        encoding="utf-8",
    )
    _write_sidecar(
        evidence,
        "test_checkout[chromium].evidence.json",
        status="passed",
        steps=[],
    )
    coverage = {
        "requirements": [
            RequirementCoverage(
                id="TC-001",
                description="checkout accepts payment",
                status="covered",
                linked_tests=["test_checkout"],
            )
        ]
    }
    run = RunResult(
        results=[
            TestResult(
                name="test_checkout",
                status="passed",
                duration=1.25,
                error_message="",
                file_path="test_checkout.py",
            )
        ],
        total=1,
        passed=1,
    )
    rows = build_report_dicts(coverage, run, package_dir=str(package), evidence_dir=str(evidence))
    assert len(rows) == 1
    row = rows[0]
    assert row["condition_ref"] == "TC01.01"
    assert row["story_ref"] == "S01"
    assert row["criterion"] == "Clicking pays"
    assert row["test_id"] == "test_checkout"
    assert row["test_file"] == "test_checkout.py"
    assert row["tc_id"] == "TC01.01"

    local = generate_local_report(rows, package_dir=package, evidence_dir=evidence)
    for bit in (
        "**Condition ref:** TC01.01",
        "**Story ref:** S01",
        "**Criterion:** Clicking pays",
        "**Test:** `test_checkout`",
        "**Test file:** test_checkout.py",
    ):
        assert bit in local, f"local markdown missing {bit}"
    jira = generate_jira_report(rows, test_execution_date="2026-12-24", project_key="TEST")
    for bit in (
        "*Condition ref:* TC01.01",
        "*Story ref:* S01",
        "*Test:* `test_checkout`",
        "*Test file:* test_checkout.py",
        "*Criterion:* Clicking pays",
    ):
        assert bit in jira, f"Jira markdown missing {bit}"
    html = generate_html_report(rows, screenshots_dir=package, evidence_dir=evidence)
    for bit in ("Condition ref:", "TC01.01", "Story ref:", "S01", "Test file:", "test_checkout.py", "Criterion:"):
        assert bit in html, f"HTML report missing {bit}"

    # Local JSON from the service writer carries the real refs and no synthetic TC-001.
    bundle = PipelineReportService().build_reports(
        criteria_text="1. checkout accepts payment",
        generated_code=(package / "test_checkout.py").read_text(encoding="utf-8"),
        run_result=run,
        package_dir=str(package),
        jira_project_key="TEST",
    )
    payload = json.loads(bundle.local_json)
    json_row = payload["coverage"][0]
    assert json_row["condition_ref"] == "TC01.01"
    assert json_row["story_ref"] == "S01"
    assert json_row["criterion"] == "Clicking pays"
    assert json_row["test_file"] == "test_checkout.py"
    assert "TC-001" not in json.dumps(payload)

    index = _index(tmp_path)
    csv_text = export_evidence(index, "csv", enforce_cap=False, charge_meter=False)
    csv_rows = list(csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff"))))
    assert len(csv_rows) == 1
    csv_row = csv_rows[0]
    assert csv_row["condition_ref"] == "TC01.01"
    assert csv_row["story_ref"] == "S01"
    assert csv_row["criterion"] == "Clicking pays"
    assert csv_row["test_id"] == "test_checkout"
    assert csv_row["test_file"] == "test_checkout.py"
    nd = [
        json.loads(line)
        for line in export_evidence(index, "ndjson", enforce_cap=False, charge_meter=False).splitlines()
    ]
    assert nd[0]["test"]["condition_ref"] == "TC01.01"
    assert nd[0]["test"]["story_ref"] == "S01"
    assert nd[0]["test"]["criterion"] == "Clicking pays"
    assert nd[0]["test"]["name"] == "test_checkout[chromium]"
    assert nd[0]["test"]["test_file"] == "test_checkout.py"
    junit_root = ET.fromstring(_export_junit(index))
    case = junit_root.find(".//testcase")
    assert case is not None
    assert case.get("classname") == "test_checkout"
    assert case.get("file") == "test_checkout.py"
    props = {prop.get("name"): prop.get("value") for prop in case.findall("properties/property")}
    for key, expected in (
        ("condition_ref", "TC01.01"),
        ("story_ref", "S01"),
        ("criterion", "Clicking pays"),
        ("test_id", "test_checkout"),
        ("test_file", "test_checkout.py"),
    ):
        assert props[key] == expected


def _load_parity() -> Any:
    import importlib.util
    import sys

    script = Path(__file__).resolve().parents[1] / "scripts" / "parity_check.py"
    spec = importlib.util.spec_from_file_location("parity_check_t2221", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_parity_check_asserts_traceability_refs_in_every_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_parity()
    report = mod.Report()
    mod.check_run_fixture(mod.DEFAULT_RUN_FIXTURE, report, tmp_path)
    assert not report.failures, [r.artefact for r in report.failures]
    assert any(r.axis == "s" and "condition_ref" in r.artefact for r in report.rows)
    assert any(r.axis == "s" and "story_ref" in r.artefact for r in report.rows)
    assert any(r.axis == "s" and "test_file" in r.artefact for r in report.rows)

    import src.report_formatters as report_formatters

    real_jira = report_formatters.generate_jira_report

    def drop_condition_ref(*args: Any, **kwargs: Any) -> str:
        text = real_jira(*args, **kwargs)
        return "\n".join(line for line in text.splitlines() if "Condition ref" not in line)

    monkeypatch.setattr(report_formatters, "generate_jira_report", drop_condition_ref)
    bad = mod.Report()
    mod.check_run_fixture(mod.DEFAULT_RUN_FIXTURE, bad, tmp_path / "bad")
    assert any(r.axis == "s" and "jira" in r.artefact and "condition_ref" in r.artefact for r in bad.failures), [
        r.artefact for r in bad.failures
    ]


def test_source_metadata_supplies_refs_without_a_sidecar(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "test_checkout.py").write_text(
        '@pytest.mark.evidence(condition_ref="TC02.01", story_ref="S02")\ndef test_checkout(page):\n    pass\n',
        encoding="utf-8",
    )
    rows = build_report_dicts(
        {
            "requirements": [
                RequirementCoverage(
                    id="TC-001",
                    description="checkout",
                    status="covered",
                    linked_tests=["test_checkout"],
                )
            ]
        },
        RunResult(results=[TestResult("test_checkout", "passed", 1.0, "", "test_checkout.py")], total=1, passed=1),
        package_dir=str(package),
    )
    row = rows[0]
    assert row["condition_ref"] == "TC02.01"
    assert row["story_ref"] == "S02"
    assert row["test_file"] == "test_checkout.py"
    assert row["tc_id"] == "TC02.01"
    assert "TC-001" not in json.dumps(row)


def test_package_refresh_keeps_real_refs_in_local_json(tmp_path: Path) -> None:
    from src.package_report import refresh_package_after_run

    package, evidence = _make_run_package(tmp_path, "20261224-090000-refresh")
    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    manifest.update(
        {
            "created_at": "2026-12-24T09:00:00",
            "source_story": "As a shopper, I want to pay",
            "starting_url": "https://example.test/",
            "provider": "fixture",
            "model": "fixture",
        }
    )
    (package / "package_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (package / "test_checkout.py").write_text(
        '@pytest.mark.evidence(condition_ref="TC01.01", story_ref="S01")\ndef test_checkout(page):\n    pass\n',
        encoding="utf-8",
    )
    _write_sidecar(evidence, "test_checkout[chromium].evidence.json", status="passed", steps=[])
    refresh_package_after_run(
        package,
        [
            {
                "name": "test_checkout",
                "status": "passed",
                "duration": 1.25,
                "error_message": "",
                "file_path": "test_checkout.py",
            }
        ],
        wall_duration_s=1.25,
        count_run=False,
    )
    payload = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    row = payload["coverage"][0]
    assert row["condition_ref"] == "TC01.01"
    assert row["story_ref"] == "S01"
    assert row["criterion"] == "Clicking pays"
    assert row["test_file"] == "test_checkout.py"
    assert row["tc_id"] == "TC01.01"
    assert "TC-001" not in json.dumps(payload)


def test_local_markdown_criterion_round_trips_through_the_parity_parser() -> None:
    """Local markdown carries the full criterion text, like HTML and Jira (j-0619)."""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "parity_check_local_md", Path(__file__).resolve().parent.parent / "scripts" / "parity_check.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    rows = [
        {
            "test_name": "TC-01",
            "test_id": "test_checkout",
            "condition_ref": "TC-01",
            "story_ref": "S01",
            "criterion": "Open the Products page and verify the product list shows Blue Top.",
            "status": "passed",
            "duration": 1.25,
            "screenshots": [],
            "error_message": "",
        }
    ]
    markdown = generate_local_report(rows)
    assert "**Criterion:** Open the Products page and verify the product list shows Blue Top." in markdown
    parsed = mod.extract_s_local_markdown(markdown)
    assert parsed["tests"]["test_checkout"]["criterion"] == (
        "Open the Products page and verify the product list shows Blue Top."
    )
