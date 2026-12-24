"""t-2262: per-PR offline validator for the evidence JUnit export.

Fixture-based only: no Jira/Xray/Zephyr/Azure/GitLab account or network call.
The validator checks the structural contract the exporter promises.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.sqlite_persistence import SQLitePersistence
from tests.junit_evidence_validator import validate_evidence_junit


def _write_sidecar(
    evidence_dir: Path,
    filename: str,
    *,
    test_name: str = "test_checkout[chromium]",
    condition_ref: str = "TC01.01",
    story_ref: str = "S01",
    status: str = "passed",
    criterion: str = "Checkout works",
    duration_s: float = 1.25,
    steps: list[dict[str, Any]] | None = None,
    **extra_test: Any,
) -> Path:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / filename
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "test": {
                    "name": test_name,
                    "condition_ref": condition_ref,
                    "story_ref": story_ref,
                    "status": status,
                    "criterion": criterion,
                    "duration_s": duration_s,
                    **extra_test,
                },
                "page": {"url": "https://example.test/cart"},
                "steps": steps if steps is not None else [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _make_package(tmp_path: Path, run_id: str = "20261224-120000-validator") -> tuple[Path, Path]:
    run_dir = tmp_path / "runs" / run_id
    package = run_dir / "package"
    evidence = run_dir / "evidence"
    package.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": run_id, "kind": "run"}), encoding="utf-8")
    (package / "test_checkout.py").write_text("def test_checkout(page):\n    pass\n", encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps({"package_name": "checkout", "generated_test_files": ["test_checkout.py"]}),
        encoding="utf-8",
    )
    return package, evidence


def _index(tmp_path: Path, name: str = "validator_index.sqlite") -> EvidenceIndex:
    index = EvidenceIndex(SQLitePersistence(db_path=tmp_path / name))
    index.build_or_refresh(base_dir=tmp_path, force=True)
    return index


def _junit(index: EvidenceIndex, **kwargs: Any) -> str:
    return export_evidence(index, "junit", enforce_cap=False, charge_meter=False, **kwargs)


def _mixed_fixture(tmp_path: Path) -> EvidenceIndex:
    package, evidence = _make_package(tmp_path)
    _write_sidecar(
        evidence,
        "test_checkout[chromium].evidence.json",
        steps=[{"step": 1, "type": "click", "label": "Pay", "result": {"status": "failed", "error": "price"}}],
        finished_at="2026-12-24T12:00:03+00:00",
    )
    _write_sidecar(
        evidence,
        "test_error[chromium].evidence.json",
        test_name="test_error[chromium]",
        condition_ref="TC01.02",
        status="error",
        verdict={"status": "error", "reason": "fixture error"},
        finished_at="2026-12-24T12:00:03+00:00",
    )
    _write_sidecar(
        evidence,
        "test_partial[chromium].evidence.json",
        test_name="test_partial[chromium]",
        condition_ref="TC01.03",
        status="partial_pass",
        finished_at="2026-12-24T12:00:03+00:00",
    )
    _write_sidecar(
        evidence,
        "test_skip[chromium].evidence.json",
        test_name="test_skip[chromium]",
        condition_ref="TC01.04",
        status="skipped",
        skip_reason="no page recorded",
        finished_at="2026-12-24T12:00:03+00:00",
    )
    return _index(tmp_path)


def test_validator_accepts_a_full_evidence_fixture(tmp_path: Path) -> None:
    index = _mixed_fixture(tmp_path)
    xml_text = _junit(index, suite_timestamp="2026-12-24T12:00:03+02:00", suite_hostname="ci-runner")

    assert validate_evidence_junit(xml_text) == []

    root = ET.fromstring(xml_text)
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "4"
    assert suite.get("failures") == "2"  # failed + partial_pass
    assert suite.get("errors") == "1"
    assert suite.get("skipped") == "1"
    assert suite.get("timestamp") == "2026-12-24T12:00:03"
    assert suite.get("hostname") == "ci-runner"
    assert len(suite.findall(".//failure[@type='partial_pass']")) == 1
    assert len(suite.findall(".//error[@type='error']")) == 1


def test_validator_rejects_malformed_xml(tmp_path: Path) -> None:
    problems = validate_evidence_junit("<testsuites><testsuite")
    assert any("not well-formed XML" in problem for problem in problems)


def test_validator_catches_count_drift_type_and_property_faults(tmp_path: Path) -> None:
    index = _mixed_fixture(tmp_path)
    xml_text = _junit(index, suite_timestamp="2026-12-24T12:00:03+00:00", suite_hostname="ci-runner")
    root = ET.fromstring(xml_text)
    suite = root.find("testsuite")
    assert suite is not None
    suite.set("timestamp", "24/12/2026")
    suite.set("failures", "9")
    case = next(case for case in suite.findall("testcase") if case.find("failure") is not None)
    failure = case.find("failure")
    assert failure is not None
    del failure.attrib["type"]
    props = case.find("properties")
    assert props is not None
    test_id = next(prop for prop in props if prop.get("name") == "test_id")
    props.remove(test_id)

    serialized = ET.tostring(root, encoding="unicode")
    problems = validate_evidence_junit(serialized)
    joined = "\n".join(problems)
    assert "timestamp is not YYYY-MM-DDTHH:MM:SS" in joined
    assert "failures=9" in joined
    assert "missing non-empty type" in joined
    assert "missing required test_id property" in joined


def test_validator_requires_suite_fields_and_rejects_run_id_classname(tmp_path: Path) -> None:
    index = _mixed_fixture(tmp_path)
    xml_text = _junit(index, suite_timestamp="2026-12-24T12:00:03+00:00", suite_hostname="ci-runner")
    root = ET.fromstring(xml_text)
    suite = root.find("testsuite")
    assert suite is not None
    del suite.attrib["hostname"]
    case = suite.find("testcase")
    assert case is not None
    case.set("classname", "20261224-120000-validator")
    case.set("file", "/tmp/test_checkout.py")
    problems = validate_evidence_junit(ET.tostring(root, encoding="unicode"))
    joined = "\n".join(problems)
    assert "missing required attribute 'hostname'" in joined
    assert "classname is a run id" in joined
    assert "file is not a relative POSIX path" in joined


def test_classname_and_timestamp_are_stable_across_run_ids(tmp_path: Path) -> None:
    classnames: set[str] = set()
    for run_id in ("20261224-120001-first", "20261224-120002-second"):
        root_dir = tmp_path / run_id
        package, evidence = _make_package(root_dir, run_id)
        _write_sidecar(
            evidence,
            "test_checkout[chromium].evidence.json",
            finished_at="2026-12-24T12:00:03+00:00",
        )
        index = EvidenceIndex(SQLitePersistence(db_path=root_dir / "index.sqlite"))
        index.build_or_refresh(base_dir=root_dir, force=True)
        xml_text = _junit(index, suite_hostname="ci-runner")
        assert validate_evidence_junit(xml_text) == []
        suite = ET.fromstring(xml_text).find("testsuite")
        assert suite is not None
        assert suite.get("timestamp") == "2026-12-24T12:00:03"
        case = suite.find("testcase")
        assert case is not None
        assert case.get("classname") == "test_checkout"
        assert case.get("file") == "test_checkout.py"
        classnames.add(str(case.get("classname")))
    assert classnames == {"test_checkout"}


def test_validator_accepts_the_ci_action_export_fixture(tmp_path: Path) -> None:
    import action.export_evidence_junit as exporter

    evidence = tmp_path / "evidence"
    _write_sidecar(
        evidence,
        "test_flow[chromium].evidence.json",
        test_name="test_flow[chromium]",
        condition_ref="TC-01",
        story_ref="S01",
        status="passed",
    )
    _write_sidecar(
        evidence,
        "test_partial[chromium].evidence.json",
        test_name="test_partial[chromium]",
        condition_ref="TC-02",
        story_ref="S01",
        status="partial_pass",
    )
    out = tmp_path / "junit-evidence.xml"
    assert exporter.main(["--evidence-dir", str(evidence), "--output", str(out)]) == 0
    xml_text = out.read_text(encoding="utf-8")
    assert validate_evidence_junit(xml_text) == []
    assert "<error" not in xml_text
    assert xml_text.count("<failure") == 1
