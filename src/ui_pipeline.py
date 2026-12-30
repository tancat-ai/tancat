"""Pipeline execution helpers for the Streamlit UI — business logic only."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from src.code_normalizer import repair_stray_closing_delimiters
from src.code_validator import (
    repair_missing_fixture_parameters,
    validate_generated_test_code,
    validate_python_syntax,
)
from src.journey_models import CredentialProfile, JourneyStep
from src.llm_client import LLMClient
from src.orchestrator import TestOrchestrator
from src.pipeline_report_service import PipelineReportBundle, PipelineReportService
from src.pipeline_run_service import PipelineRunService
from src.pipeline_writer import PipelineArtifactWriter
from src.provider_config import get_provider_defaults
from src.pytest_output_parser import RunResult
from src.selector_reuse import report_lines
from src.spec_analyzer import SpecAnalyzer, TestCondition, observable_expected
from src.test_generator import TestGenerator
from src.test_plan import TestPlan, build_story_ref
from src.test_table import ProgressCallback, TestTable, TestTableExpander, build_table

# Backwards-compatible alias used by streamlit_app and tests.
_get_provider_defaults = get_provider_defaults

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Non-code output detection (B-041)
# ---------------------------------------------------------------------------


def _looks_like_non_code_output(code: str) -> bool:
    """Return True when *code* looks like a JSON/dict blob, not Python.

    A mis-configured provider/model occasionally answers the skeleton prompt
    with a structured JSON snippet (e.g. ``{"test": "test_t01_..."}``) instead
    of Python. The old flow surfaced this as a cryptic save-time SyntaxError
    ("Line 11: unexpected indent"); callers use this to raise a clear error.
    """
    stripped = code.lstrip()
    if not stripped:
        return False
    if stripped[:1] in ("{", "["):
        return True
    # JSON-object member lines like  "test": "test_t01..."
    return bool(re.search(r'(?m)^\s*"[^"]+\s*":', code))


# ---------------------------------------------------------------------------
# Requirements parsing
# ---------------------------------------------------------------------------


def parse_requirements_text(raw_text: str) -> tuple[str, str]:
    """Return (user_story, criteria) from raw requirements text.

    If the text cannot be parsed as a structured specification, the
    cleaned text is returned for both fields.
    """
    from src.user_story_parser import FeatureParser

    parser = FeatureParser()
    result = parser.parse(raw_text)
    if result.success and result.specification is not None:
        specification = result.specification
        requirement_model = parser.build_requirement_model(specification)
        return specification.user_story.strip(), requirement_model.to_numbered_text().strip()

    cleaned = raw_text.strip()
    return cleaned, cleaned


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------


def parse_target_urls(base_url: str, urls_input: str) -> list[str]:
    """Deduplicate and order target URLs from UI inputs."""
    urls = [url.strip() for url in urls_input.splitlines() if url.strip()]
    if base_url.strip() and base_url.strip() not in urls:
        urls.insert(0, base_url.strip())
    return urls


# ---------------------------------------------------------------------------
# Test plan building
# ---------------------------------------------------------------------------


def build_test_plan(
    *,
    user_story: str,
    criteria: str,
    provider: str,
    provider_base_url: str,
    model_name: str,
) -> TestPlan:
    """Analyze requirements and return a living test plan for review."""
    client = LLMClient(provider=provider, model=model_name, base_url=provider_base_url)
    analyzer = SpecAnalyzer(llm_client=client)
    spec_text = f"User Story:\n{user_story}\n\nAcceptance Criteria:\n{criteria}"
    conditions = analyzer.analyze(spec_text)
    return TestPlan.from_conditions(
        story_ref=build_story_ref(user_story),
        sprint="Backlog",
        conditions=conditions,
    )


def build_test_table(
    *,
    plan: TestPlan,
    provider: str,
    provider_base_url: str,
    model_name: str,
    on_condition: ProgressCallback | None = None,
) -> TestTable:
    """Expand a reviewed plan into a Test Table (one row per test scenario).

    Shared by both the Streamlit UI and the CLI (AI-034 Phase 2). Falls back to
    one deterministic row per condition when the LLM is unavailable.

    Args:
        on_condition: Optional ``(index_1_based, total)`` progress hook forwarded
            to the expander, which makes one LLM call per condition. Without it a
            caller sees no output for the whole loop.
    """
    client = LLMClient(provider=provider, model=model_name, base_url=provider_base_url)
    expander = TestTableExpander(llm_client=client)
    return build_table(plan.conditions, expander=expander, on_condition=on_condition)


def plan_column_order(*, show_resolved_target: bool = False) -> list[str]:
    """Return the plan editor column order.

    Reviewed sits immediately after ID so it is visible without horizontal
    scrolling; the deletion checkboxes stay in the far-left row header.
    Flagged and the metadata columns stay to the right as secondary columns.
    Resolved target is only shown once a generation has filled it.
    """
    order = ["id", "reviewed", "text", "expected", "tests", "flagged"]
    if show_resolved_target:
        order.append("resolved_target")
    order.extend(["type", "intent", "source"])
    return order


def test_table_column_order(*, show_basis: bool = False) -> list[str]:
    """Return the test-table editor column order; Basis only when it has values."""
    order = ["reviewed"]
    if show_basis:
        order.append("basis")
    order.extend(["id", "condition_ref", "intent", "expected_action", "expected_target"])
    return order


def plan_rows_from_plan(
    plan: TestPlan,
    test_table: TestTable | None = None,
    resolved_targets: Mapping[str, str] | None = None,
) -> list[dict[str, object]]:
    """Return editable table rows for the current plan.

    When a ``test_table`` is supplied, each row gains a ``tests`` column showing
    how many test rows that condition expands into (AI-034 Phase 2).

    ``resolved_targets`` (t-1908) maps a condition id to the selector the last
    run resolved for it (or an unverified note); the row carries it as
    ``resolved_target`` so a tester sees what was checked beside the criterion.
    """
    rows: list[dict[str, object]] = []
    targets = resolved_targets or {}
    for condition in plan.conditions:
        row: dict[str, object] = {
            "reviewed": condition.id in plan.reviewed_ids,
            "id": condition.id,
            "type": condition.type,
            "intent": condition.intent,
            "text": condition.text,
            "expected": observable_expected(condition.text, condition.expected),
            "resolved_target": targets.get(condition.id, ""),
            "source": condition.source,
            "flagged": condition.flagged,
            "src": condition.src,
        }
        if test_table is not None:
            row["tests"] = test_table.tests_count_for(condition.id)
        rows.append(row)
    return rows


def _condition_token(condition_id: str) -> str:
    """Normalise a condition id the way a test function name carries it."""
    return re.sub(r"[^a-z0-9]+", "_", condition_id.lower()).strip("_")


def resolved_targets_from_verdicts(
    plan: TestPlan,
    verdicts: Sequence[Mapping[str, object]] | None,
) -> dict[str, str]:
    """Map each plan condition id to what the last run resolved/checked (t-1908).

    A verdict carries the test name, status, ``checked`` selector and reason.
    The test name usually carries the condition ref (``test_tc01_04_...``);
    when there are exactly enough verdicts in order, the positional fallback
    covers skeletons whose function names were not yet renamed.
    """
    if not verdicts:
        return {}
    items = [v for v in verdicts if isinstance(v, Mapping)]
    targets: dict[str, str] = {}
    for index, condition in enumerate(plan.conditions):
        token = _condition_token(condition.id)
        match: Mapping[str, object] | None = None
        if token:
            match = next(
                (v for v in items if token in _condition_token(str(v.get("test_name", "")))),
                None,
            )
        if match is None and index < len(items):
            match = items[index]
        if match is None:
            continue
        checked = str(match.get("checked", "") or "").strip()
        status = str(match.get("status", "") or "")
        if checked:
            targets[condition.id] = checked
        elif status == "unverified":
            reason = str(match.get("reason", "") or "").strip()
            targets[condition.id] = f"unverified - {reason}" if reason else "unverified"
        elif status:
            targets[condition.id] = status.replace("_", " ")
    return targets


def test_table_rows(table: TestTable) -> list[dict[str, object]]:
    """Return editable table rows for the current test table."""
    return [
        {
            "reviewed": row.id in table.confirmed_row_ids,
            "basis": (
                "bulk"
                if row.id in table.bulk_confirmed_row_ids
                else ("read" if row.id in table.reviewed_row_ids else "")
            ),
            "id": row.id,
            "condition_ref": row.condition_ref,
            "intent": row.intent,
            "expected_action": row.expected_action,
            "expected_target": row.expected_target,
        }
        for row in table.rows
    ]


# ---------------------------------------------------------------------------
# Scrape feedback (F2) — make scrape failures/warnings visible in the UI
# ---------------------------------------------------------------------------


def scrape_feedback(last_result: Any) -> tuple[list[str], list[str], int]:
    """Derive ``(warnings, errors, captured_pages)`` from a pipeline result.

    The UI has always rendered ``pipeline_scraper_warnings``,
    ``pipeline_scraper_errors`` and ``pipeline_journey_captured_count``, but
    nothing populated them, so a failed or partial scrape looked clean. This
    turns the orchestrator's per-URL scrape errors and journey diagnostics into
    the three values the UI expects.

    Args:
        last_result: ``PipelineRunResult`` (or any object with the same
            attributes). ``None`` yields empty feedback.
    """
    if last_result is None:
        return [], [], 0

    scraped_errors = getattr(last_result, "scraped_errors", None) or {}
    errors = [f"{url}: {message}" for url, message in scraped_errors.items() if message]

    diagnostics = getattr(last_result, "pipeline_diagnostics", None) or {}
    warnings: list[str] = []
    journey_error = diagnostics.get("journey_error")
    if journey_error:
        warnings.append(str(journey_error))
    failed_steps = diagnostics.get("journey_failed_steps") or []
    if failed_steps:
        warnings.append("journey step(s) failed: " + ", ".join(str(step) for step in failed_steps))
    redirects = diagnostics.get("auth_redirects") or []
    if redirects:
        warnings.append("redirected to another page: " + ", ".join(str(url) for url in redirects))

    pages_visited = getattr(last_result, "pages_visited", None) or []
    if pages_visited:
        captured = len(pages_visited)
    else:
        scraped_pages = getattr(last_result, "scraped_pages", None) or {}
        captured = sum(1 for elements in scraped_pages.values() if elements)

    return warnings, errors, captured


# ---------------------------------------------------------------------------
# Pipeline execution (async)
# ---------------------------------------------------------------------------


class PipelineSessionState:
    """Thin wrapper around Streamlit session state for testability."""

    def __init__(self, state: dict[str, Any] | None = None) -> None:
        self._state = state if state is not None else {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._state.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._state[key] = value


async def _recover_generated_code(
    code: str,
    *,
    generator: TestGenerator,
    session: PipelineSessionState,
) -> str:
    """Apply safe, bounded recovery before generated code is validated.

    Deterministic repairs first: add a missing same-module/shared fixture
    parameter, and drop a stray closing-delimiter-only line when that alone makes
    the file parse. If syntax is still invalid (and the output is not a non-code
    provider response), one model repair pass is attempted; the candidate must be
    valid Python and keep every test function and recorded step. Failures are
    recorded and raised by the caller's normal validation, never hidden by a skip.
    """
    notes: list[str] = []
    repaired = repair_missing_fixture_parameters(code)
    if repaired != code:
        notes.append("added the missing fixture parameter to the test signature")
    code = repaired

    syntax_error = validate_python_syntax(code)
    if syntax_error is not None:
        code, stray_note = repair_stray_closing_delimiters(code)
        if stray_note:
            notes.append(stray_note)
            syntax_error = validate_python_syntax(code)

    if syntax_error is not None and not _looks_like_non_code_output(code):
        candidate, repair_note = await generator.repair_generated_code(code, syntax_error, max_attempts=1)
        if candidate:
            code = candidate
            notes.append(repair_note)
        else:
            notes.append(f"syntax repair did not fix the file: {repair_note}")

    repaired = repair_missing_fixture_parameters(code)
    if repaired != code:
        note = "added the missing fixture parameter to the test signature"
        if note not in notes:
            notes.append(note)
    code = repaired

    session.set("pipeline_code_recovery", notes)
    if notes:
        logger.warning("Generated-code recovery: %s", "; ".join(notes))
    return code


async def run_pipeline(
    *,
    user_story: str,
    criteria: str,
    provider: str,
    provider_base_url: str,
    model_name: str,
    target_urls: list[str],
    consent_mode: str,
    reviewed_conditions: list[TestCondition] | None = None,
    session: PipelineSessionState | None = None,
    credential_profile: CredentialProfile | None = None,
    journey_steps: list[JourneyStep] | None = None,
    pom_mode: bool = False,
    prebuilt_skeleton: str | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> None:
    """Execute the full skeleton-first pipeline.

    Side-effects:
    - Updates session state with pipeline artifacts
    - Writes test file and manifest to disk
    """
    if session is None:
        session = PipelineSessionState()

    def _stage(name: str) -> None:
        if on_stage is not None:
            on_stage(name)

    # Last line of defence: a licence without the Pro ``pom`` claim never runs POM,
    # even when a stale saved setting reached this call.
    from src.usage_meter import pom_allowed

    pom_mode = bool(pom_mode) and pom_allowed()

    _stage("reading the story...")
    client = LLMClient(provider=provider, model=model_name, base_url=provider_base_url)

    conditions = list(reviewed_conditions or [])
    if not conditions:
        analyzer = SpecAnalyzer(llm_client=client)
        spec_text = f"User Story:\n{user_story}\n\nAcceptance Criteria:\n{criteria}"
        conditions = analyzer.analyze(spec_text)
    session.set("pipeline_conditions", conditions)

    if conditions:
        conditions_text = "\n".join(
            f"{i}. [{c.id}] {c.text} -> Expected: {c.expected}" for i, c in enumerate(conditions, 1)
        )
    else:
        conditions_text = criteria

    _stage("building the tests...")
    generator = TestGenerator(client=client, model_name=model_name)
    orchestrator = TestOrchestrator(
        generator,
        credential_profile=credential_profile,
        journey_steps=journey_steps,
        pom_mode=pom_mode,
        provider=provider,
        model=model_name,
    )

    final_code = await orchestrator.run_pipeline(
        user_story=user_story,
        conditions=conditions_text,
        target_urls=target_urls,
        consent_mode=consent_mode,
        reviewed_conditions=conditions,
        prebuilt_skeleton=prebuilt_skeleton,
    )
    last_result = orchestrator.last_result
    _stage("checking the tests...")
    final_code = await _recover_generated_code(final_code, generator=generator, session=session)
    if last_result is not None:
        last_result.final_code = final_code

    # F2: surface scrape failures/warnings. The three keys are copied back to
    # st.session_state (see _PIPELINE_KEYS in streamlit_app.py); before this
    # they were only ever read, so a failed scrape looked clean.
    scrape_warnings, scrape_errors, captured_pages = scrape_feedback(last_result)
    session.set("pipeline_scraper_warnings", scrape_warnings)
    session.set("pipeline_scraper_errors", scrape_errors)
    session.set("pipeline_journey_captured_count", captured_pages)

    # Store results in session state
    session.set("pipeline_results", final_code)
    session.set("pipeline_skeleton", last_result.skeleton_code if last_result else "")
    session.set("pipeline_urls", last_result.pages_to_scrape if last_result else target_urls)
    session.set("pipeline_scraped_pages", last_result.scraped_pages if last_result else {})
    session.set("pipeline_unresolved", last_result.unresolved_placeholders if last_result else [])
    # t-1656: reported, never corrected - the same lines the CLI and the artifacts carry.
    session.set(
        "pipeline_selector_reuses",
        report_lines(last_result.selector_reuses) if last_result else [],
    )
    # t-1908: what each criterion resolved to, so the test-plan screen can show
    # the resolved target beside the criterion it was chosen for.
    session.set(
        "pipeline_verification_verdicts",
        [verdict.to_dict() for verdict in last_result.test_verification_verdicts] if last_result else [],
    )
    session.set("pipeline_criteria", conditions_text)

    # Clear previous run results
    for key in (
        "pipeline_run_result",
        "pipeline_run_output",
        "pipeline_run_command",
        "pipeline_run_return_code",
        "pipeline_local_report",
        "pipeline_jira_report",
        "pipeline_html_report",
        "pipeline_local_report_path",
        "pipeline_jira_report_path",
        "pipeline_html_report_path",
        "pipeline_jira_blocked",
    ):
        session.set(key, "" if key.endswith(("_output", "_report", "_blocked")) else None)

    # Validate generated code
    syntax_error = validate_python_syntax(final_code)
    if syntax_error:
        # B-041: if the LLM answered with a JSON/plain-text blob instead of
        # code, the raw SyntaxError ("Line 11: unexpected indent") is cryptic.
        # Surface the likely cause — a mis-configured provider/model — instead.
        if _looks_like_non_code_output(final_code):
            raise ValueError(
                "The LLM returned a JSON/plain-text response instead of Python code. "
                "Check the Provider Base URL and Model in the sidebar — the request "
                "may be hitting the wrong server (e.g. Ollama on :11434 instead of "
                "the configured local OpenAI-compatible server)."
            )
        # Debug: store failing code lines in session state for UI display
        lines = final_code.splitlines()
        debug_lines: list[str] = []
        start_line = max(0, 5)  # Line 6 (0-indexed)
        end_line = min(len(lines), 15)
        for i in range(start_line, end_line):
            line_repr = repr(lines[i])
            debug_lines.append(f"Line {i + 1}: {line_repr}")
        session.set("pipeline_syntax_debug", "\n".join(debug_lines))
        session.set("pipeline_full_code", final_code)
        session.set("pipeline_saved_path", "")
        session.set("pipeline_manifest_path", "")
        recovery_notes = list(session.get("pipeline_code_recovery") or [])
        recovery_detail = f" Recovery attempts: {'; '.join(recovery_notes)}." if recovery_notes else ""
        raise ValueError(
            f"Generated code failed syntax validation: {syntax_error}. No test package was written."
            f"{recovery_detail} Fix the failing generated line or re-run with a different model."
        )

    generated_code_error = validate_generated_test_code(final_code)
    if generated_code_error:
        session.set("pipeline_full_code", final_code)
        session.set("pipeline_saved_path", "")
        session.set("pipeline_manifest_path", "")
        raise ValueError(f"Generated code failed validation: {generated_code_error}")

    # Write artifacts
    primary_url = target_urls[0] if target_urls else ""
    additional_urls = target_urls[1:] if len(target_urls) > 1 else []
    if last_result is not None:
        artifact_writer = PipelineArtifactWriter()
        artifact_set = artifact_writer.write_run_artifacts(
            run_result=last_result,
            story_text=user_story,
            base_url=primary_url,
            provider=provider,
            model=model_name,
            additional_urls=additional_urls,
        )
        session.set("pipeline_saved_path", artifact_set.test_file_path)
        session.set("pipeline_manifest_path", artifact_set.manifest_path)


# ---------------------------------------------------------------------------
# Test execution
# ---------------------------------------------------------------------------


def execute_saved_test(saved_path: str) -> Any:
    """Run a saved test file and return the execution result."""
    return PipelineRunService().run_saved_test(saved_path)


def execute_failed_only(
    saved_path: str,
    previous_run: RunResult,
) -> Any:
    """Re-run only the failed tests from a previous run."""
    return PipelineRunService().run_saved_test(
        saved_path,
        rerun_failed_only=True,
        previous_run=previous_run,
    )


# ---------------------------------------------------------------------------
# Report building
# ---------------------------------------------------------------------------


def build_report_bundle(
    *,
    criteria_text: str,
    generated_code: str,
    run_result: RunResult,
    saved_path: str,
) -> PipelineReportBundle:
    """Build report artifacts for the current pipeline run."""
    # saved_path may be a test FILE or a package DIRECTORY (sidebar package
    # load / Re-run Saved Suite) — the report must land INSIDE the package,
    # not in its parent (generated_tests/).
    saved = Path(saved_path).resolve()
    package_dir = str(saved if saved.is_dir() else saved.parent)
    return PipelineReportService().build_reports(
        criteria_text=criteria_text,
        generated_code=generated_code,
        run_result=run_result,
        package_dir=package_dir,
    )


def store_report_bundle(report_bundle: PipelineReportBundle, session: PipelineSessionState) -> None:
    """Persist report content and file paths in session state."""
    session.set("pipeline_local_report", report_bundle.local_report)
    session.set("pipeline_jira_report", report_bundle.jira_report)
    # t-1970: the refusal sentence (empty when Jira was produced or switched off).
    session.set("pipeline_jira_blocked", report_bundle.jira_blocked)
    session.set("pipeline_html_report", report_bundle.html_report)
    session.set("pipeline_local_report_path", report_bundle.local_report_path)
    session.set("pipeline_jira_report_path", report_bundle.jira_report_path)
    session.set("pipeline_html_report_path", report_bundle.html_report_path)


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------


def safe_read_text(path: str) -> str:
    """Read a text file if it exists, otherwise return an empty string."""
    if not path:
        return ""
    file_path = Path(path)
    if not file_path.exists():
        return ""
    return file_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Evidence sidecar discovery
# ---------------------------------------------------------------------------


def _run_layout_evidence_dirs(base_dir: Path) -> list[Path]:
    """Run-layout evidence dirs when *base_dir* is a workspace's generated_tests dir.

    t-1951 (the blocker from the t-1939 review): a fresh run writes its package
    and sidecars to ``runs/<run-id>/package`` + ``runs/<run-id>/evidence`` (see
    src/paths.py), not under ``generated_tests``. The Evidence page passed
    ``generated_tests`` and found nothing. The run-layout dirs come from the
    run-paths resolver (:func:`src.paths.list_run_evidence_dirs`).
    """
    from src.paths import list_run_evidence_dirs

    if base_dir.name != "generated_tests":
        return []
    return list_run_evidence_dirs(base_dir.parent)


def find_evidence_sidecars(base_dir: Path) -> list[Path]:
    """Find all evidence sidecars under generated_tests, a package, or the run layout.

    Covers both storage layouts: legacy ``generated_tests/<pkg>/evidence/`` and
    run-layout ``runs/<run-id>/evidence/`` (t-1951) when *base_dir* is the
    storage's generated_tests directory.
    """
    sidecars: list[Path] = []
    if not base_dir.exists():
        # A workspace can have a runs/ layout and no generated_tests/ dir.
        for evidence_dir in _run_layout_evidence_dirs(base_dir):
            sidecars.extend(evidence_dir.glob("*.evidence.json"))
        sidecars.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return sidecars
    if base_dir.is_file():
        base_dir = base_dir.parent
    for evidence_dir in find_all_evidence_dirs(base_dir):
        sidecars.extend(evidence_dir.glob("*.evidence.json"))
    sidecars.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return sidecars


def find_all_evidence_dirs(base_dir: Path) -> list[Path]:
    """Return all evidence directories under generated_tests/, a package, or the run layout."""
    dirs: list[Path] = []
    if base_dir.exists():
        if base_dir.is_file():
            base_dir = base_dir.parent
        # Check for evidence in the base_dir itself (when viewing a single test package)
        if base_dir.name.startswith("test_"):
            pkg_evidence = base_dir / "evidence"
            if pkg_evidence.exists():
                dirs.append(pkg_evidence)
        # Always search legacy sub-packages — evidence lives inside each test_*/evidence/
        if base_dir.is_dir():
            for test_pkg in sorted(base_dir.iterdir()):
                if test_pkg.is_dir():
                    pkg_evidence = test_pkg / "evidence"
                    if pkg_evidence.exists():
                        dirs.append(pkg_evidence)
    # t-1951: the run layout's evidence dirs, newest run first.
    dirs.extend(_run_layout_evidence_dirs(base_dir))
    return dirs


def find_sidecar_for_test(base_dir: Path, test_name: str) -> Path | None:
    """Find a sidecar by test name across every evidence directory (both layouts)."""
    for evidence_dir in find_all_evidence_dirs(base_dir):
        for candidate in evidence_dir.glob(f"{test_name}*.evidence.json"):
            return candidate
    return None
