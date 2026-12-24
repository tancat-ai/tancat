"""Build report artifacts for generated pipeline test packages."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from src.coverage_utils import build_coverage_analysis
from src.pytest_output_parser import RunResult
from src.report_utils import build_report_dicts, generate_html_report, generate_jira_report, generate_local_report

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PipelineReportBundle:
    """Report content and saved paths for one pipeline run."""

    coverage_rows: list[dict]
    local_report: str
    jira_report: str
    html_report: str
    local_report_path: str = ""
    jira_report_path: str = ""
    html_report_path: str = ""
    # B-100: the same rows as machine-readable JSON, so a consumer can read the
    # per-test verification verdict without scraping the markdown/HTML.
    local_json: str = ""
    local_json_path: str = ""
    #: Set when the Jira-ready Markdown report was refused by the tier gate (Phase 6e): the
    #: free reports are still produced, but report_jira.md was not written.
    jira_blocked: str = ""


class PipelineReportService:
    """Create report artifacts from generated code and pytest run results."""

    def build_reports(
        self,
        *,
        criteria_text: str,
        generated_code: str,
        run_result: RunResult,
        package_dir: str = "",
        jira_project_key: str = "",
    ) -> PipelineReportBundle:
        """Return generated report strings and optionally save them into the package.

        Args:
            criteria_text: The acceptance criteria lines.
            generated_code: The generated test code.
            run_result: Parsed pytest run results.
            package_dir: Where to save report files (empty = don't save).
            jira_project_key: Jira project key shown in the Jira-ready Markdown report
                header (B-036 Phase 4 — export-time field; default "").
        """
        criteria_lines = [line.strip() for line in criteria_text.splitlines() if line.strip()]
        coverage_analysis = build_coverage_analysis(criteria_lines, generated_code)
        evidence_dir = None
        if package_dir:
            from src.paths import evidence_dir_for_package

            evidence_dir = evidence_dir_for_package(package_dir)
        coverage_rows = build_report_dicts(
            coverage_analysis,
            run_result,
            package_dir=package_dir,
            evidence_dir=str(evidence_dir) if evidence_dir is not None else "",
        )
        local_report = generate_local_report(
            coverage_rows,
            package_dir=Path(package_dir) if package_dir else None,
            evidence_dir=evidence_dir,
            total_duration=run_result.duration if run_result.duration else None,
        )
        # Phase 6e — Jira is the one metered, Pro-gated export. Gate it here so a
        # free deployment that has spent its export cap is refused the Jira
        # report, while the free reports (local markdown, HTML, JSON) are still
        # produced. Everything else (HTML, CSV, NDJSON, JUnit) stays free.
        #
        # t-1970 (G4): the project key follows one rule on every surface
        # (explicit flag, then the saved setting, then TEST) - resolving it here
        # means a caller that passes no key (the UI) gets the same header as the
        # menu and headless. AITEST_JIRA_EXPORT=0 (the CI action) writes no
        # Jira file and raises no refusal at all.
        from src.report_formats import jira_export_enabled, resolve_jira_project_key
        from src.usage_meter import FreeTierLimitError, UsageMeter

        jira_report = ""
        jira_blocked = ""
        jira_meter: Any = None
        if jira_export_enabled():
            jira_meter = UsageMeter()
            try:
                jira_meter.assert_export_allowed("jira")
            except FreeTierLimitError as exc:
                jira_blocked = str(exc)
            else:
                jira_report = generate_jira_report(
                    coverage_rows,
                    project_key=resolve_jira_project_key(jira_project_key),
                )
        # Embed failed-step screenshots (base64) so the HTML report carries
        # diagnostic images without depending on the evidence folder. Passing
        # tests' full screenshot galleries stay on the Evidence & Reports page
        # — embedding everything would bloat the HTML (full-page PNGs ~3.4MB).
        # The package directory name names the run (story slug + timestamp),
        # so a saved report.html says which run it belongs to.
        screenshots_dir = Path(package_dir) if package_dir else None
        package_title = Path(package_dir).name if package_dir else ""
        from src.paths import run_id_for_package

        manifest_payload: dict[str, object] = {}
        if package_dir:
            manifest_file = Path(package_dir) / "package_manifest.json"
            if manifest_file.is_file():
                try:
                    manifest_payload = json.loads(manifest_file.read_text(encoding="utf-8"))
                except OSError, ValueError:
                    manifest_payload = {}
        run_id = str(manifest_payload.get("run_id") or "")
        if not run_id and package_dir:
            run_id = run_id_for_package(package_dir) or ""
        html_report = generate_html_report(
            coverage_rows,
            screenshots_dir=screenshots_dir,
            evidence_dir=evidence_dir,
            title=package_title,
            run_id=run_id,
        )

        local_report_path = ""
        jira_report_path = ""
        html_report_path = ""
        summary = {
            "total": len(coverage_rows),
            "passed": sum(1 for row in coverage_rows if row.get("status") == "passed"),
            "failed": sum(1 for row in coverage_rows if row.get("status") == "failed"),
            "skipped": sum(1 for row in coverage_rows if row.get("status") == "skipped"),
            "pending": sum(1 for row in coverage_rows if row.get("status") == "pending"),
            "unknown": sum(
                1 for row in coverage_rows if row.get("status") not in ("passed", "failed", "skipped", "pending")
            ),
            "duration_s": round(float(run_result.duration or 0.0), 3),
        }
        local_json = json.dumps(
            {
                "schema_version": "1.0",
                "generated_at": datetime.now().isoformat(),
                "run_id": run_id,
                "package": Path(package_dir).name if package_dir else "",
                "story": manifest_payload.get("source_story", ""),
                "url": manifest_payload.get("starting_url", ""),
                "provider": manifest_payload.get("provider", ""),
                "model": manifest_payload.get("model", ""),
                **summary,
                "summary": summary,
                "coverage": coverage_rows,
            },
            indent=2,
            ensure_ascii=False,
        )
        local_json_path = ""
        if package_dir:
            package_path = Path(package_dir)
            package_path.mkdir(parents=True, exist_ok=True)
            local_path = package_path / "report_local.md"
            jira_path = package_path / "report_jira.md"
            html_path = package_path / "report.html"
            json_path = package_path / "report_local.json"
            local_path.write_text(local_report, encoding="utf-8")
            if jira_report:
                _write_text_atomic(jira_path, jira_report)
                jira_report_path = str(jira_path.absolute())
                # t-1970: a written Jira-ready Markdown report is one export in the ledger, the
                # same as CSV/NDJSON/JUnit. The gate above allows only tiers that
                # grant jira_export (Pro, no export cap); recording keeps the
                # ledger complete and must never break the export. t-2152: the
                # charge runs after the write and is keyed on the destination,
                # format and stable report content, so rebuilding the same
                # package's report does not add another export.
                if jira_meter is not None:
                    try:
                        jira_meter.record_export(
                            "jira",
                            jira_report_path,
                            content_hash=_report_content_hash(jira_report),
                        )
                    except Exception as exc:  # pragma: no cover - defensive
                        logger.warning("Could not record the Jira-ready Markdown export: %s", exc)
            html_path.write_text(html_report, encoding="utf-8")
            json_path.write_text(local_json, encoding="utf-8")
            local_report_path = str(local_path.absolute())
            html_report_path = str(html_path.absolute())
            local_json_path = str(json_path.absolute())

        return PipelineReportBundle(
            coverage_rows=coverage_rows,
            local_report=local_report,
            jira_report=jira_report,
            html_report=html_report,
            local_report_path=local_report_path,
            jira_report_path=jira_report_path,
            html_report_path=html_report_path,
            local_json=local_json,
            local_json_path=local_json_path,
            jira_blocked=jira_blocked,
        )


def _write_text_atomic(path: Path, text: str) -> None:
    """Write *text* to *path* via a sibling temp file and an atomic replace.

    A failed write leaves no partial report and never reaches the export meter.
    """
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _report_content_hash(report: str) -> str:
    """Content hash for the Jira-ready Markdown export meter - ignores the header clock.

    ``generate_jira_report`` stamps ``Generated: YYYY-MM-DD HH:MM:SS`` in the
    header, so two identical rebuilds a second apart differ only on that line.
    The meter keys on the report's content, not the time it was rendered.
    """
    stable = "\n".join(line for line in report.splitlines() if not line.startswith("Generated: "))
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()
