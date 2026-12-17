"""t-2013: the live CI leg reads the real action/report.py report.md completely.

The old `_extract_ci_markdown` parser stopped at the first non-bullet line, so a
multiline failure note cut a 4-test report down to one row, and it did not return
duration_s/test_id/story_ref that `_FORMAT_FIELDS["markdown"]` compares. The parser
now walks the whole per-test block, keeps continuation lines in the reason, and
reads the fields action/report.py writes on each row.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import action.report as ci_report  # noqa: E402
import scripts.parity_check as parity_check  # noqa: E402
import scripts.parity_gate as parity_gate  # noqa: E402


def _action_report_fixture(tmp_path: Path) -> tuple[Any, Path, dict[str, Path], list[dict[str, Any]]]:
    """Run the real action/report.py over the 4-test recorded fixture."""
    outputs = parity_check.render_run_outputs(parity_check.DEFAULT_RUN_FIXTURE, tmp_path / "work")
    package = outputs["json"].parent
    evidence = package.parent / "evidence"
    sidecars = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(evidence.glob("*.evidence.json"))]
    assert len(sidecars) == 4

    root = ET.Element("testsuites")
    suite = ET.SubElement(
        root,
        "testsuite",
        {"name": "pytest", "tests": "4", "failures": "2", "errors": "0", "skipped": "1", "time": "49.682"},
    )
    for sidecar in sidecars:
        test = sidecar["test"]
        case = ET.SubElement(
            suite,
            "testcase",
            {"name": str(test["name"]), "classname": "fixture", "time": str(test.get("duration_s", 0.0))},
        )
        if test["status"] == "failed":
            ET.SubElement(case, "failure", {"message": str(sidecar.get("steps", [{}])[-1])[:200]})
        elif test["status"] == "skipped":
            ET.SubElement(case, "skipped", {"message": "skipped"})
    junit = tmp_path / "junit.xml"
    ET.ElementTree(root).write(junit, encoding="utf-8", xml_declaration=True)

    result_dir = tmp_path / "results"
    assert (
        ci_report.main(
            [
                "--mode",
                "generate-and-run",
                "--junit",
                str(junit),
                "--package",
                str(package),
                "--output",
                str(result_dir),
            ]
        )
        == 0
    )
    formats = {
        "markdown": result_dir / "report.md",
        "json": result_dir / "report.json",
        "html": result_dir / "report.html",
    }
    return package, evidence, formats, sidecars


def _ci_leg(tmp_path: Path, package: Path, evidence: Path, formats: dict[str, Path]) -> parity_gate.LegResult:
    return parity_gate.LegResult(
        name="ci_action",
        surface="ci_action",
        mode="flat",
        work_dir=tmp_path,
        package_dir=package,
        evidence_dir=evidence,
        formats=formats,
        exit_code=1,
    )


def test_action_report_markdown_extracts_all_four_rows_with_required_fields(tmp_path: Path) -> None:
    _package, _evidence, formats, sidecars = _action_report_fixture(tmp_path)
    markdown = formats["markdown"].read_text(encoding="utf-8")
    # The multiline failure note is present in the report.
    assert "Call log:" in markdown

    extracted = parity_gate._extract_format("markdown", formats["markdown"])
    assert extracted.get("_ci_markdown") is True
    assert extracted["totals"]["total"] == 4
    assert extracted["totals"]["passed"] == 1
    assert extracted["totals"]["failed"] == 2
    assert extracted["totals"]["skipped"] == 1

    truth = parity_check._truth_tests(sidecars)
    assert set(extracted["tests"]) == set(truth)
    for base, expected in truth.items():
        got = extracted["tests"][base]
        for field in parity_gate._FORMAT_FIELDS["markdown"]:
            assert field in got, f"{base} missing {field}"
        assert got["status"] == expected["status"]
        assert got["duration_s"] == expected["duration_s"], base
        assert got["test_id"] == expected["test_id"], base
        assert got["story_ref"] == expected["story_ref"], base
        assert parity_check._normalised_criterion(got["criterion"]) == parity_check._normalised_criterion(
            expected["criterion"]
        ), base
        assert got["skip_reason"] == expected["skip_reason"], base
        assert got["failure_note"] == expected["failure_note"], base
        if expected["status"] == "failed":
            assert "\n" in got["failure_note"], f"{base}: multiline failure note was cut"
    assert extracted["totals"]["wall_duration_s"] == 49.68


def test_a_clean_mocked_ci_leg_compares_equal(tmp_path: Path) -> None:
    package, evidence, formats, _sidecars = _action_report_fixture(tmp_path)
    leg = _ci_leg(tmp_path, package, evidence, formats)

    report = parity_gate.Report()
    parity_gate.check_leg_s_formats(leg, report)
    assert not report.failures, [(r.artefact, r.expected, r.actual) for r in report.failures]

    local = parity_gate.LegResult(
        name="headless_flat",
        surface="headless",
        mode="flat",
        work_dir=tmp_path / "work",
        package_dir=package,
        evidence_dir=evidence,
        formats={
            "markdown": package / "report_local.md",
            "json": package / "report_local.json",
            "html": package / "report.html",
            "jira": package / "report_jira.md",
        },
        exit_code=1,
    )
    assert all(path.is_file() for path in local.formats.values())
    compare_report = parity_gate.Report()
    parity_gate.compare_legs([local, leg], compare_report)
    assert not compare_report.failures, [(r.artefact, r.expected, r.actual) for r in compare_report.failures]


def test_a_planted_diff_in_one_ci_markdown_row_still_diffs(tmp_path: Path) -> None:
    package, evidence, formats, _sidecars = _action_report_fixture(tmp_path)
    md_path = formats["markdown"]
    text = md_path.read_text(encoding="utf-8")
    old = "- `test_tc01_01_product_list_displayed[chromium]` — passed ·"
    new = "- `test_tc01_01_product_list_displayed[chromium]` — failed ·"
    assert old in text
    md_path.write_text(text.replace(old, new, 1), encoding="utf-8")
    leg = _ci_leg(tmp_path, package, evidence, formats)

    report = parity_gate.Report()
    parity_gate.check_leg_s_formats(leg, report)
    failed = {r.artefact for r in report.failures}
    assert "ci_action markdown test_tc01_01_product_list_displayed facts" in failed, failed
