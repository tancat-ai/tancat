"""t-2262: P1 export hygiene.

Covers portable CSV/NDJSON rows and documented missing-sidecar placeholders,
consistent error/partial-pass summaries, and clean-suite export hygiene with
the golden package in both Flat and POM modes.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.export_service import export_clean_suite
from src.package_report import refresh_package_after_run
from src.pipeline_models import ExportMode
from src.sqlite_persistence import SQLitePersistence

REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN_PACKAGE = REPO_ROOT / "fixtures" / "golden_package"


def _sidecar(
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
    **test_extra: Any,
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
                    **test_extra,
                },
                "page": {"url": "https://example.test/cart"},
                "steps": steps if steps is not None else [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _run_package(
    tmp_path: Path,
    run_id: str = "20261224-130000-hygiene",
) -> tuple[Path, Path]:
    run_dir = tmp_path / "runs" / run_id
    package = run_dir / "package"
    evidence = run_dir / "evidence"
    package.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": run_id, "kind": "run"}), encoding="utf-8")
    (package / "test_checkout.py").write_text("def test_checkout(page):\n    pass\n", encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps({"package_name": run_id, "generated_test_files": ["test_checkout.py"]}),
        encoding="utf-8",
    )
    return package, evidence


def _index(base_dir: Path, db_name: str = "index.sqlite") -> EvidenceIndex:
    index = EvidenceIndex(SQLitePersistence(db_path=base_dir / db_name))
    index.build_or_refresh(base_dir=base_dir, force=True)
    return index


def _csv_rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline="")))


def _csv_list_items(raw: str) -> list[str]:
    """Independent decoder for the export's escaped pipe-joined list cells."""
    items: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            current.append({"n": "\n", "r": "\r", "\\": "\\", "|": "|"}.get(raw[i + 1], raw[i + 1]))
            i += 2
            continue
        if ch == "|":
            items.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    if current or raw.endswith("|"):
        items.append("".join(current))
    return items


class TestPortableEvidenceExports:
    def test_csv_sidecar_paths_are_package_relative_in_both_layouts(self, tmp_path: Path) -> None:
        run_root = tmp_path / "run"
        run_package, run_evidence = _run_package(run_root)
        _sidecar(run_evidence, "test_checkout[chromium].evidence.json")
        rows = _csv_rows(export_evidence(_index(run_root), "csv", enforce_cap=False, charge_meter=False))
        assert len(rows) == 1
        rel = rows[0]["sidecar_path"]
        assert rel == "../evidence/test_checkout[chromium].evidence.json"
        assert not Path(rel).is_absolute() and ":" not in rel
        assert (run_package / rel).resolve().is_file()

        legacy_root = tmp_path / "legacy"
        legacy_package = legacy_root / "generated_tests" / "pkg_alpha"
        _sidecar(legacy_package / "evidence", "test_checkout[chromium].evidence.json")
        rows = _csv_rows(export_evidence(_index(legacy_root), "csv", enforce_cap=False, charge_meter=False))
        rel = rows[0]["sidecar_path"]
        assert rel == "evidence/test_checkout[chromium].evidence.json"
        assert (legacy_package / rel).resolve().is_file()

    def test_csv_escapes_pipes_and_newlines_and_quotes_multiline_cells(self, tmp_path: Path) -> None:
        package, evidence = _run_package(tmp_path)
        _sidecar(
            evidence,
            "test_checkout[chromium].evidence.json",
            criterion="Checkout | saves\ncart",
            steps=[
                {
                    "step": 1,
                    "type": "click|special",
                    "label": "Save | Continue",
                    "result": {"status": "failed", "error": "line one\nline two, with comma"},
                },
                {
                    "step": 2,
                    "type": "verify\nstep",
                    "label": "back\\slash",
                    "result": {"status": "passed"},
                },
            ],
        )
        out = tmp_path / "out.csv"
        export_evidence(_index(tmp_path), "csv", output=out, enforce_cap=False, charge_meter=False)
        raw_bytes = out.read_bytes()
        assert b"\r\r\n" not in raw_bytes
        rows = _csv_rows(raw_bytes.decode("utf-8"))
        assert len(rows) == 1
        row = rows[0]
        assert row["criterion"] == "Checkout | saves\ncart"
        assert row["reason"] == "line one\nline two, with comma"
        assert row["step_types"] == r"click\|special|verify\nstep"
        assert row["step_labels"] == r"Save \| Continue|back\\slash"
        assert _csv_list_items(row["step_types"]) == ["click|special", "verify\nstep"]
        assert _csv_list_items(row["step_labels"]) == ["Save | Continue", "back\\slash"]
        assert (package / row["sidecar_path"]).resolve().is_file()

    @pytest.mark.parametrize("failure", ["missing", "corrupt"])
    def test_ndjson_missing_sidecar_is_a_documented_placeholder(self, tmp_path: Path, failure: str) -> None:
        _package, evidence = _run_package(tmp_path)
        path = _sidecar(
            evidence,
            "test_checkout[chromium].evidence.json",
            status="passed",
            condition_ref="TC01.01",
            story_ref="S01",
        )
        index = _index(tmp_path)
        if failure == "missing":
            path.unlink()
        else:
            path.write_text("{not json", encoding="utf-8")
        text = export_evidence(index, "ndjson", enforce_cap=False, charge_meter=False)
        lines = [line for line in text.splitlines() if line.strip()]
        assert len(lines) == 1
        obj = json.loads(lines[0])
        assert obj["evidence_missing"] is True
        assert "Sidecar missing or unreadable" in obj["note"]
        assert obj["steps"] == []
        assert obj["test"]["name"] == "test_checkout[chromium]"
        assert obj["test"]["condition_ref"] == "TC01.01"
        assert obj["test"]["story_ref"] == "S01"
        assert obj["test"]["status"] == "passed"
        assert obj["test"]["sidecar_path"] == "../evidence/test_checkout[chromium].evidence.json"

    def test_statuses_and_summaries_render_error_and_partial_pass_consistently(self, tmp_path: Path) -> None:
        package, evidence = _run_package(tmp_path)
        statuses = ["passed", "failed", "error", "partial_pass", "skipped"]
        for idx, status in enumerate(statuses, 1):
            _sidecar(
                evidence,
                f"test_case_{idx}[chromium].evidence.json",
                test_name=f"test_case_{idx}[chromium]",
                condition_ref=f"TC01.0{idx}",
                status=status,
            )
        csv_rows = _csv_rows(export_evidence(_index(tmp_path), "csv", enforce_cap=False, charge_meter=False))
        assert {row["status"] for row in csv_rows} == set(statuses)
        ndjson_objs = [
            json.loads(line)
            for line in export_evidence(_index(tmp_path), "ndjson", enforce_cap=False, charge_meter=False).splitlines()
            if line.strip()
        ]
        assert {obj["test"]["status"] for obj in ndjson_objs} == set(statuses)

        manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
        manifest.update(
            {
                "created_at": "2026-12-24T13:00:00",
                "source_story": "As a shopper I want a mixed result",
                "starting_url": "https://example.test/",
                "provider": "fixture",
                "model": "fixture",
            }
        )
        (package / "package_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (package / "test_checkout.py").unlink()
        test_file = package / "test_mixed.py"
        test_file.write_text(
            "\n\n".join(f"def test_case_{idx}(page):\n    pass" for idx in range(1, 6)),
            encoding="utf-8",
        )
        refresh_package_after_run(
            package,
            [
                {
                    "name": f"test_case_{idx}",
                    "status": status,
                    "duration": 0.5,
                    "error_message": "",
                    "file_path": "test_mixed.py",
                }
                for idx, status in enumerate(statuses, 1)
            ],
            wall_duration_s=2.5,
            count_run=False,
        )
        payload = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
        summary = payload["summary"]
        assert summary == {
            "total": 5,
            "passed": 1,
            "failed": 1,
            "errors": 1,
            "partial_pass": 1,
            "skipped": 1,
            "pending": 0,
            "unknown": 0,
            "duration_s": 2.5,
        }
        status_by_name = {row["test_id"]: row["status"] for row in payload["coverage"]}
        assert status_by_name["test_case_1"] == "passed"
        assert status_by_name["test_case_3"] == "error"
        assert status_by_name["test_case_4"] == "partial_pass"

        html = (package / "report.html").read_text(encoding="utf-8")
        for label, value in (
            ("Total Tests", 5),
            ("Passed", 1),
            ("Failed", 1),
            ("Errors", 1),
            ("Partial pass", 1),
            ("Skipped", 1),
            ("Unknown", 0),
        ):
            marker = f"<div class='stat-value'>{value}</div><div class='stat-label'>{label}</div>"
            assert marker in html, f"HTML summary missing {label}={value}"
        assert "status-error" in html and "status-partial_pass" in html
        assert ">ERROR<" in html and ">PARTIAL_PASS<" in html
        markdown = (package / "report_local.md").read_text(encoding="utf-8")
        assert "- **Errors:** 1" in markdown
        assert "- **Partial pass:** 1" in markdown
        assert "- **Unknown:** 0" in markdown

    def test_ci_report_counts_error_and_keeps_unknown_zero(self, tmp_path: Path) -> None:
        import action.report as ci_report

        junit = tmp_path / "junit.xml"
        junit.write_text(
            """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="2" failures="0" errors="1" skipped="0" time="1.0">
    <testcase name="test_ok" classname="test_mod" time="0.5"/>
    <testcase name="test_err" classname="test_mod" time="0.5">
      <error type="error" message="fixture failed">fixture failed</error>
    </testcase>
  </testsuite>
</testsuites>
""",
            encoding="utf-8",
        )
        out = tmp_path / "ci"
        assert ci_report.main(["--mode", "run-existing", "--junit", str(junit), "--output", str(out)]) == 0
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        assert report["tests"]["errors"] == 1
        assert report["summary"]["errors"] == 1
        assert report["summary"]["unknown"] == 0
        html = (out / "report.html").read_text(encoding="utf-8")
        assert "<div class='stat-value'>1</div><div class='stat-label'>Errors</div>" in html
        assert "status-error" in html


class TestCleanSuiteExportHygiene:
    @pytest.mark.parametrize("mode", [ExportMode.FLAT, ExportMode.POM])
    def test_golden_fixture_flat_and_pom_exports_are_clean_and_accurate(self, tmp_path: Path, mode: ExportMode) -> None:
        result = export_clean_suite(
            source_package_dir=GOLDEN_PACKAGE,
            export_mode=mode,
            output_base_dir=str(tmp_path / "out"),
            story_slug="golden",
        )
        export_dir = Path(result.export_dir)
        readme = (export_dir / "README.md").read_text(encoding="utf-8")
        assert readme.isascii(), "README must be ASCII only"
        assert "\u2014" not in readme, "README still has an em dash"
        assert "scrape_manifest.json" not in readme, "README lists scrape_manifest.json when absent"
        assert "Copied from the source package under `evidence/`" in readme
        assert "0 evidence sidecar(s), 0 screenshot(s), 1 run-history database file(s)" in readme
        assert "`evidence/run_results.sqlite`" in readme
        assert "Screenshot evidence and failure diagnostics are not captured" not in readme
        assert "EvidenceTracker dependency has been stripped" in readme
        if mode == ExportMode.POM:
            assert "`pages/`" in readme
        else:
            assert "`pages/`" not in readme
        if mode == ExportMode.FLAT:
            assert not (export_dir / "pages").exists()
        else:
            assert (export_dir / "pages" / "home_page.py").is_file()
            assert (export_dir / "pages" / "cart_page.py").is_file()
            pom_text = "\n".join(p.read_text(encoding="utf-8") for p in (export_dir / "pages").glob("*.py"))
            assert "EvidenceTracker" not in pom_text
            assert "self.tracker" not in pom_text
        test_text = (export_dir / "test_golden_flow.py").read_text(encoding="utf-8")
        assert "evidence_tracker" not in test_text
        assert "@pytest.mark.evidence" not in test_text

    def test_run_layout_export_copies_package_evidence_not_the_workspace_db(self, tmp_path: Path) -> None:
        from src.paths import run_paths_for_package

        root = tmp_path / "root"
        run_id = "20261224-130500-hygiene"
        run_dir = root / "runs" / run_id
        package = run_dir / "package"
        evidence = run_dir / "evidence"
        package.mkdir(parents=True)
        evidence.mkdir(parents=True)
        state_root = tmp_path / "state"
        state_root.mkdir(parents=True)
        (run_dir / "run.json").write_text(
            json.dumps({"run_id": run_id, "kind": "run", "workspace": "default", "state_root": str(state_root)}),
            encoding="utf-8",
        )
        (package / "test_flow.py").write_text(
            "from playwright.sync_api import Page\n\n\ndef test_flow(page: Page) -> None:\n    page.goto('https://example.test/')\n",
            encoding="utf-8",
        )
        (package / "package_manifest.json").write_text(
            json.dumps({"package_name": run_id, "generated_test_files": ["test_flow.py"]}),
            encoding="utf-8",
        )
        _sidecar(evidence, "test_flow[chromium].evidence.json", test_name="test_flow[chromium]")
        (evidence / "screenshot.png").write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        paths = run_paths_for_package(package)
        assert paths is not None
        paths.results_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(paths.results_db)
        conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, test_name TEXT)")
        conn.execute("INSERT INTO runs (test_name) VALUES ('other-run')")
        conn.commit()
        conn.close()

        result = export_clean_suite(
            source_package_dir=package,
            export_mode=ExportMode.FLAT,
            output_base_dir=str(tmp_path / "out"),
            story_slug="hygiene",
        )
        export_dir = Path(result.export_dir)
        assert (export_dir / "evidence" / "test_flow[chromium].evidence.json").is_file()
        assert (export_dir / "evidence" / "screenshot.png").is_file()
        assert not (export_dir / "evidence" / "run_results.sqlite").exists()
        assert not (export_dir / "evidence" / "playwright_tests.db").exists()
        readme = (export_dir / "README.md").read_text(encoding="utf-8")
        assert readme.isascii()
        assert "1 evidence sidecar(s), 1 screenshot(s), 0 run-history database file(s)" in readme
        assert "run_results.sqlite" not in readme
        assert "scrape_manifest.json" not in readme

    def test_readme_lists_scrape_manifest_only_when_copied_and_sanitises_non_ascii(self, tmp_path: Path) -> None:
        source = tmp_path / "source"
        source.mkdir()
        (source / "test_flow.py").write_text(
            "from playwright.sync_api import Page\n\n\ndef test_flow(page: Page) -> None:\n    page.goto('https://example.test/')\n",
            encoding="utf-8",
        )
        (source / "package_manifest.json").write_text(
            json.dumps(
                {
                    "source_story": "Story \u2014 caf\u00e9",
                    "starting_url": "https://example.test/",
                    "provider": "fixture",
                    "model": "fixture",
                    "created_at": "2026-12-24T13:00:00",
                }
            ),
            encoding="utf-8",
        )
        (source / "scrape_manifest.json").write_text("{}", encoding="utf-8")
        _sidecar(
            source / "evidence",
            "test_flow[chromium].evidence.json",
            test_name="test_flow[chromium]",
            status="failed",
            steps=[{"step": 1, "type": "click", "label": "Button", "result": {"status": "failed", "error": "x"}}],
        )
        (source / "evidence" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        result = export_clean_suite(
            source_package_dir=source,
            export_mode=ExportMode.FLAT,
            output_base_dir=str(tmp_path / "out"),
            story_slug="with-manifest",
        )
        export_dir = Path(result.export_dir)
        readme = (export_dir / "README.md").read_text(encoding="utf-8")
        assert readme.isascii()
        assert "\u2014" not in readme and "caf\u00e9" not in readme
        assert "`scrape_manifest.json` - Original scrape data from the source package" in readme
        assert "1 evidence sidecar(s), 1 screenshot(s), 0 run-history database file(s), 0 other file(s)" in readme
        assert "`evidence/test_flow[chromium].evidence.json`" in readme
        assert "`evidence/shot.png`" in readme
