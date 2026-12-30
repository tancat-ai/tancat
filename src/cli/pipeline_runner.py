"""CLI pipeline execution, test running, and report generation.

Extracted from cli/main.py for easier debugging. All function signatures
and imports are preserved exactly — this is a pure extraction, no refactoring.
"""

from __future__ import annotations

import os
import shutil
import sys
import textwrap
from pathlib import Path
from typing import Any

from src.evidence_loader import (
    get_failure_diagnostics,
    load_evidence_for_package,
)
from src.export_service import export_clean_suite
from src.failure_classifier import FailureCategory, classify_failure
from src.pipeline_artifact_manager import find_existing_packages
from src.pipeline_models import ExportMode
from src.pipeline_report_service import PipelineReportService
from src.pipeline_run_service import PipelineRunService
from src.pytest_output_parser import RunResult, is_run_result
from src.run_result_persistence import load_all_run_results
from src.spec_analyzer import TestCondition
from src.storage import get_storage
from src.test_plan import (
    PLAN_INTENT_COLUMN_LABEL,
    PLAN_SRC_COLUMN_LABEL,
    PLAN_TYPE_COLUMN_LABEL,
)
from src.test_table import (
    ACTION_HINT_COLUMN_LABEL,
    TestRow,
    TestTable,
    table_to_conditions,
    write_table_record,
)
from src.ui_pipeline import (
    PipelineSessionState,
    parse_requirements_text,
)
from src.ui_pipeline import (
    build_test_plan as ui_build_test_plan,
)
from src.ui_pipeline import (
    build_test_table as ui_build_test_table,
)
from src.ui_pipeline import (
    parse_target_urls as ui_parse_target_urls,
)
from src.ui_pipeline import (
    run_pipeline as ui_run_pipeline,
)

from .color import cyan, green, red, yellow
from .menu_renderer import (
    BACK_MAIN,
    NavigationRequest,
    is_interactive_nav,
    nav_input,
    pause_nav,
    print_header,
    print_menu,
    read_optional,
    render_nav,
)
from .run_results_display import render_run_history_summary, render_run_results


def _hold_error() -> None:
    """Keep an error screen readable until the user dismisses it (interactive only)."""
    if is_interactive_nav():
        pause_nav()


def _plain_label(value: str) -> str:
    """A readable display label for an internal token such as happy_path."""
    return value.replace("_", " ").strip().capitalize() if value else ""


def _action_label(value: str) -> str:
    labels = {
        "SELECT": "Select",
        "CLICK": "Click",
        "FILL": "Fill in",
        "ASSERT": "Check",
        "NAVIGATE": "Navigate",
    }
    return labels.get(str(value).upper(), str(value))


# ── Export ────────────────────────────────────────────────────────────────


def export_clean_package(session: Any) -> None:
    """Export a clean test suite without EvidenceTracker dependency."""
    from .menu_renderer import print_menu

    print_header("Export Clean Package")

    if not session.pipeline_saved_path:
        print(yellow("  No generated test package found. Run the pipeline first."))
        pause_nav()
        return

    source_path = Path(session.pipeline_saved_path)
    # pipeline_saved_path may hold the generated test FILE (ui_pipeline stores
    # the artifact file path); export operates on the package DIRECTORY.
    if source_path.is_file():
        source_path = source_path.parent
    if not source_path.exists():
        print(yellow(f"  Package directory not found: {source_path}"))
        pause_nav()
        return

    # Choose export mode
    mode_choice = print_menu(
        [
            "Flat (inline locators)",
            "POM (page-object modules)",
        ],
        "Select export mode:",
        back=BACK_MAIN,
    )

    export_mode = ExportMode.FLAT if mode_choice == 0 else ExportMode.POM
    mode_label = "Flat" if export_mode == ExportMode.FLAT else "POM"

    print(f"\n  Exporting ({mode_label})...\n")

    try:
        result = export_clean_suite(
            source_package_dir=source_path,
            export_mode=export_mode,
            output_base_dir="exported_tests",
            story_slug=session.story_slug or "",
        )
        print(green(result.summary()))
        print()
    except FileNotFoundError as exc:
        print(red(f"  Export failed: {exc}"))
    except Exception as exc:
        print(red(f"  Export failed: {exc}"))

    pause_nav()


# ── Requirements parsing ──────────────────────────────────────────────────


def parse_requirements(raw: str) -> tuple[str, str]:
    """Parse raw text into user story and acceptance criteria."""
    return parse_requirements_text(raw)


# ── Living test plan ──────────────────────────────────────────────────────


def _resolved_targets_for_session(session: Any) -> dict[str, str]:
    """Condition id -> resolved target for the plan table (t-1908)."""
    verdicts = getattr(session, "pipeline_verification_verdicts", None) or []
    plan = getattr(session, "test_plan", None)
    if not verdicts or plan is None:
        return {}
    from src.ui_pipeline import resolved_targets_from_verdicts

    return resolved_targets_from_verdicts(plan, verdicts)


async def build_test_plan(session: Any) -> None:
    """Analyze requirements and build the requirements to test for review.

    After building the plan, enters an interactive editing loop where the
    user can edit individual requirements (type, intent, text, expected, etc.)
    before signing off.
    """
    print_header("Requirements to Test")

    user_story, criteria = parse_requirements(session.raw_requirements)
    if not user_story or not criteria:
        print(yellow("  Could not parse user story or criteria. Add a story and numbered criteria first."))
        _hold_error()
        return

    try:
        session.test_plan = ui_build_test_plan(
            user_story=user_story,
            criteria=criteria,
            provider=session.provider,
            provider_base_url=session.provider_base_url,
            model_name=session.model_name,
        )
        session.pipeline_conditions = session.test_plan.conditions
        req_count = len(session.pipeline_conditions)
        req_word = "requirement" if req_count == 1 else "requirements"
        print(green(f"  Built {req_count} {req_word}."))
    except Exception as exc:
        print(yellow(f"  Could not build requirements: {exc}"))
        _hold_error()
        return

    # Interactive editing loop
    while True:
        _display_conditions_table(
            session.test_plan,
            _resolved_targets_for_session(session),
        )
        print()

        action = print_menu(
            ["Edit a requirement", "Approve requirements", "Cancel"],
            "Requirement actions",
            shortcuts=[("E", "Edit"), ("S", "Approve"), ("C", "Cancel")],
            back=BACK_MAIN,
        )

        if action == 0:
            # Edit mode. B returns to this review screen, not out to main.
            try:
                _edit_condition_interactive(session)
            except NavigationRequest as nav:
                if nav.action == "back":
                    continue
                raise
            continue
        elif action == 1:
            # Sign off
            render_nav(BACK_MAIN)
            tester_name = read_optional("  Tester name:", "Anonymous")
            sign_notes = read_optional("  Sign-off notes (optional):")
            session.test_plan = session.test_plan.sign_off(
                tester_name=tester_name,
                sign_off_notes=sign_notes,
            )
            session.plan_confirmed = True
            print(green("  Requirements approved."))
            return
        else:
            print(yellow("  Requirements not approved. Generation is locked."))
            _hold_error()
            return


def _display_conditions_table(plan: Any, resolved_targets: dict[str, str] | None = None) -> None:
    """Print a formatted table of all requirements in the plan.

    The Requirement column wraps to the full available terminal width so long
    requirement descriptions are fully visible - previously hard-truncated at
    50 chars, which cut off the meaningful part of the text.

    ``resolved_targets`` (t-1908) prints the selector the last run resolved for
    each criterion underneath it, so the tester reads target beside claim.
    """
    if not plan or not plan.conditions:
        print(yellow("  No requirements to show."))
        return

    id_w, type_w, intent_w = 12, 16, 20
    terminal = shutil.get_terminal_size((120, 24))
    text_width = max(40, terminal.columns - (2 + id_w + 1 + type_w + 1 + intent_w + 1 + 1))

    print(f"\n  {'ID':<{id_w}} {'Type':<{type_w}} {'Intent':<{intent_w}} {'Requirement'}")
    print("  " + "-" * max(40, min(120, terminal.columns - 2)))
    for c in plan.conditions:
        flagged = " ⚑" if c.flagged else ""
        lines = textwrap.wrap(c.text, width=text_width) or [""]
        print(
            f"  {c.id:<{id_w}} {_plain_label(c.type):<{type_w}} {_plain_label(c.intent):<{intent_w}} {lines[0]}{flagged}"
        )
        for extra in lines[1:]:
            print(f"  {'':<{id_w}} {'':<{type_w}} {'':<{intent_w}} {extra}")
        target = (resolved_targets or {}).get(c.id, "")
        if target:
            print(f"  {'':<{id_w}} {'':<{type_w}} {'':<{intent_w}}   resolved target: {target}")
    print("  You can edit any requirement before you approve the requirements.")


_CONDITION_FIELDS: list[tuple[str, str, list[str]]] = [
    (
        "type",
        PLAN_TYPE_COLUMN_LABEL,
        ["happy_path", "boundary", "negative", "exploratory", "regression", "ambiguity"],
    ),
    (
        "intent",
        PLAN_INTENT_COLUMN_LABEL,
        ["element_presence", "element_behavior", "state_assertion", "journey_step", "journey_outcome"],
    ),
    ("text", "Requirement", []),
    ("expected", "Expected outcome", []),
    ("source", "Source reference", []),
    ("flagged", "Flagged for review", ["true", "false"]),
    ("src", PLAN_SRC_COLUMN_LABEL, ["ai", "manual", "automation"]),
]


def _edit_condition_interactive(session: Any) -> None:
    """Let the user pick a condition by ID and edit its fields."""
    plan = session.test_plan
    if not plan or not plan.conditions:
        return

    # Build a lookup by ID
    condition_ids = [c.id for c in plan.conditions]
    id_index = print_menu(condition_ids, "Select requirement to edit", back=BACK_MAIN)
    if id_index < 0:
        return

    condition_id = condition_ids[id_index]
    condition = next(c for c in plan.conditions if c.id == condition_id)

    while True:
        print_header(f"Editing: {condition_id}")
        print("  Current values:")
        for field_name, field_label, _ in _CONDITION_FIELDS:
            val = getattr(condition, field_name, "")
            print(f"    {field_label}: {val}")
        print()

        field_labels = [f"{label} ({getattr(condition, name, '')})" for name, label, _ in _CONDITION_FIELDS]
        field_labels.append("Done editing")

        field_idx = print_menu(field_labels, "Which field to edit?", back=BACK_MAIN)
        if field_idx < 0 or field_idx == len(_CONDITION_FIELDS):
            break  # Done or cancelled

        name, label, options = _CONDITION_FIELDS[field_idx]
        current = str(getattr(condition, name, ""))

        if options:
            # Dropdown-style: show options with current highlighted
            opt_idx = print_menu(options, f"Select {label}", back=BACK_MAIN)
            if opt_idx >= 0:
                new_val: Any = options[opt_idx]
                if name == "flagged":
                    new_val = new_val == "true"
                setattr(condition, name, new_val)
                print(green(f"  ✓ {label} updated to: {new_val}"))
        else:
            # Free-text field
            render_nav(BACK_MAIN)
            new_val = read_optional(f"  New {label} (Enter to keep current):", current)
            if new_val != current:
                setattr(condition, name, new_val)
                print(green(f"  ✓ {label} updated."))

        # Apply to plan
        session.test_plan = plan.replace_condition(condition_id, condition)

        if name == "text":
            # Re-derive intent when text changes
            from src.spec_analyzer import infer_condition_intent

            new_intent = infer_condition_intent(condition.text)
            if new_intent != condition.intent:
                condition.intent = new_intent
                session.test_plan = plan.replace_condition(condition_id, condition)
                print(green(f"  ✓ Intent re-derived: {new_intent}"))

        pause_nav()


async def _prompt_sign_off(session: Any) -> None:
    """Prompt the user to sign off the requirements to test, with optional editing."""
    print_header("Requirements Sign-Off Required")

    while True:
        if session.test_plan and session.test_plan.conditions:
            _display_conditions_table(
                session.test_plan,
                _resolved_targets_for_session(session),
            )
            print()

        action = print_menu(
            ["Approve requirements", "Edit a requirement", "Cancel"],
            "Requirements need approval before generation",
            shortcuts=[("S", "Approve"), ("E", "Edit"), ("C", "Cancel")],
            back=BACK_MAIN,
        )

        if action == 0:
            render_nav(BACK_MAIN)
            tester_name = read_optional("  Tester name:", "Anonymous")
            sign_notes = read_optional("  Sign-off notes (optional):")
            if session.test_plan is not None:
                session.test_plan = session.test_plan.sign_off(
                    tester_name=tester_name,
                    sign_off_notes=sign_notes,
                )
            session.plan_confirmed = True
            print(green("  Requirements approved."))
            return
        elif action == 1:
            try:
                _edit_condition_interactive(session)
            except NavigationRequest as nav:
                if nav.action == "back":
                    continue
                raise
            continue
        else:
            print(yellow("  Approval cancelled."))
            _hold_error()
            return


# -- Test Cases (AI-034 Phase 2) -------------------------------------------


def build_test_table_interactive(session: Any) -> None:
    """Build test cases from the signed-off requirements for review.

    Mirrors the Requirements to Test workflow: the LLM proposes rows, the tester
    can edit them, then confirm before generation.
    """
    print_header("Test Cases")
    if not session.test_plan or not session.test_plan.conditions:
        print(yellow("  No requirements to build test cases from. Build and approve the requirements first."))
        _hold_error()
        return
    if not session.plan_confirmed:
        print(yellow("  The requirements are not approved. Approve the requirements first."))
        _hold_error()
        return

    try:
        session.test_table = ui_build_test_table(
            plan=session.test_plan,
            provider=session.provider,
            provider_base_url=session.provider_base_url,
            model_name=session.model_name,
        )
        session.test_table_confirmed = False
    except Exception as exc:
        print(yellow(f"  Could not build test cases: {exc}"))
        _hold_error()
        return

    while True:
        _display_test_rows_table(session.test_table)
        print()

        action = print_menu(
            [
                "Edit a test case",
                "Rebuild test cases",
                "Confirm all test cases",
                "Use the requirements as they are",
            ],
            "Test case actions",
            shortcuts=[("E", "Edit"), ("R", "Rebuild"), ("C", "Confirm"), ("S", "Use requirements")],
            back=BACK_MAIN,
        )

        if action == 0:
            try:
                _edit_test_row_interactive(session)
            except NavigationRequest as nav:
                if nav.action == "back":
                    continue
                raise
            continue
        elif action == 1:
            try:
                session.test_table = ui_build_test_table(
                    plan=session.test_plan,
                    provider=session.provider,
                    provider_base_url=session.provider_base_url,
                    model_name=session.model_name,
                )
                session.test_table_confirmed = False
                print(green("  Test cases rebuilt."))
            except Exception as exc:
                print(yellow(f"  Could not build test cases ({exc})."))
            continue
        elif action == 2:
            table = session.test_table
            # CLI confirm-all is a bulk confirmation, not a claim that every
            # row was read. Record it that way.
            session.test_table = TestTable(
                rows=table.rows,
                confirmed_ids=set(table.row_ids),
                bulk_confirmed_ids=set(table.row_ids),
            )
            session.test_table_confirmed = True
            count = len(table.rows)
            noun = "test case" if count == 1 else "test cases"
            print(green(f"  All {count} {noun} confirmed. You can run the pipeline now."))
            return
        else:
            print(
                yellow(
                    "  Using the requirements as they are - generation will use the requirements "
                    "without confirming test cases."
                )
            )
            return


def _display_test_rows_table(table: Any) -> None:
    """Print a formatted table of all test cases.

    The Test case column wraps to the full available terminal width so long
    test cases are fully visible - previously hard-truncated at 50 chars.
    """
    if not table or not table.rows:
        print(yellow("  No test cases built."))
        return

    id_w, cond_w, action_w, ok_w = 6, 11, 12, 4
    terminal = shutil.get_terminal_size((120, 24))
    text_width = max(40, terminal.columns - (2 + id_w + 1 + cond_w + 1 + action_w + 1 + ok_w + 1 + 1))

    print(
        f"\n  {'ID':<{id_w}} {'Requirement':<{cond_w}} {ACTION_HINT_COLUMN_LABEL:<{action_w}} {'OK':<{ok_w}} {'Test case'}"
    )
    print("  " + "-" * max(40, min(120, terminal.columns - 2)))
    for row in table.rows:
        reviewed = "✔" if row.id in table.confirmed_row_ids else "–"
        lines = textwrap.wrap(row.intent, width=text_width) or [""]
        print(
            f"  {row.id:<{id_w}} {row.condition_ref:<{cond_w}} {_action_label(row.expected_action):<{action_w}} {reviewed:<{ok_w}} {lines[0]}"
        )
        for extra in lines[1:]:
            print(f"  {'':<{id_w}} {'':<{cond_w}} {'':<{action_w}} {'':<{ok_w}} {extra}")
    print("  These are the checks TanCat will build tests for.")


_ROW_FIELDS: list[tuple[str, str, list[str]]] = [
    ("intent", "Test case", []),
    ("expected_action", ACTION_HINT_COLUMN_LABEL, ["SELECT", "CLICK", "FILL", "ASSERT", "NAVIGATE"]),
    ("expected_target", "Target", []),
]


def _edit_test_row_interactive(session: Any) -> None:
    """Let the user pick a test case by ID and edit its fields."""
    table = session.test_table
    if not table or not table.rows:
        return

    row_ids = [row.id for row in table.rows]
    id_index = print_menu(row_ids, "Select test case to edit", back=BACK_MAIN)
    if id_index < 0:
        return

    row_id = row_ids[id_index]
    row = next(r for r in table.rows if r.id == row_id)

    while True:
        print_header(f"Editing: {row_id}")
        print("  Current values:")
        for field_name, field_label, _ in _ROW_FIELDS:
            print(f"    {field_label}: {getattr(row, field_name, '')}")
        print()

        field_index = print_menu([label for _, label, _ in _ROW_FIELDS] + ["Done"], "Field to edit", back=BACK_MAIN)
        if field_index < 0 or field_index >= len(_ROW_FIELDS):
            break

        field_name, field_label, options = _ROW_FIELDS[field_index]
        if options:
            option_index = print_menu(options, f"Select {field_label}", back=BACK_MAIN)
            if option_index < 0:
                continue
            new_value = options[option_index]
        else:
            render_nav(BACK_MAIN)
            new_value = read_optional(f"  New {field_label.lower()} (Enter to keep):")
            if not new_value:
                continue

        row_data = row.to_dict()
        row_data[field_name] = new_value
        updated = TestRow.from_dict(row_data)
        session.test_table = table.update_row(row_id, updated)
        table = session.test_table
        row = updated


# ── Pipeline execution ────────────────────────────────────────────────────


def _select_conditions_for_generation(session: Any) -> list[TestCondition]:
    """Choose generation conditions: confirmed test cases first, then requirements.

    AI-034 Phase 3 - a confirmed Test Cases table (one skeleton per row) takes
    precedence over the raw requirements.
    """
    if session.test_table is not None and session.test_table.confirmed_row_ids:
        return table_to_conditions(session.test_table)
    conditions = list(session.pipeline_conditions or [])
    if not conditions and session.test_plan:
        conditions = session.test_plan.conditions
    return conditions


def _preflight_model(session: Any) -> str:
    """Check the model server before the interactive pipeline starts; "" when ready."""
    from src.llm_health import build_client, check_llm

    base = session.provider_base_url or "(the default address)"
    print(cyan(f"  Checking your model server at {base}..."))
    try:
        client = build_client(
            session.provider,
            base_url=session.provider_base_url or None,
            model=session.model_name or None,
        )
        result = check_llm(client, requested_model=session.model_name or None)
    except Exception:
        return f"Could not reach your model server at {base}. Start it, then try again."
    if result.ok:
        return ""
    if not result.reachable:
        return f"Could not reach your model server at {base}. Start it, then try again."
    return f"Could not use your model server at {base}. Check it with Check LLM, then try again."


async def run_pipeline(session: Any, *, prebuilt_skeleton: str | None = None) -> None:
    """Execute the full intelligent pipeline."""
    print_header("Run pipeline")

    user_story, criteria = parse_requirements(session.raw_requirements)
    target_urls = ui_parse_target_urls(session.starting_url, session.additional_urls)

    if not user_story.strip():
        session.pipeline_error = "Please provide a user story."
        print(red(f"  {session.pipeline_error}"))
        _hold_error()
        return
    if not criteria.strip():
        session.pipeline_error = "Please provide acceptance criteria."
        print(red(f"  {session.pipeline_error}"))
        _hold_error()
        return
    if not session.plan_confirmed:
        if session.test_plan and session.test_plan.conditions:
            print(yellow("  Requirements exist but are not approved. Prompting for approval..."))
            await _prompt_sign_off(session)
            if not session.plan_confirmed:
                print(yellow("  Pipeline skipped - requirements not approved."))
                _hold_error()
                return
        else:
            session.pipeline_error = "Cannot run yet: build and sign off the requirements first."
            print(red(f"  {session.pipeline_error}"))
            _hold_error()
            return

    from src.usage_meter import pom_allowed, pom_refusal

    pom_mode = bool(session.pom_mode) and pom_allowed()
    if session.pom_mode and not pom_mode:
        session.pom_mode = False
        print(yellow(f"  {pom_refusal()} Running flat."))

    preflight = _preflight_model(session)
    if preflight:
        session.pipeline_error = preflight
        print(red(f"  {preflight}"))
        _hold_error()
        return

    conditions = _select_conditions_for_generation(session)

    def on_stage(stage: str) -> None:
        print(cyan(f"  Running pipeline: {stage}"))

    try:
        ui_session = PipelineSessionState()
        await ui_run_pipeline(
            user_story=user_story,
            criteria=criteria,
            provider=session.provider,
            provider_base_url=session.provider_base_url,
            model_name=session.model_name,
            target_urls=target_urls,
            consent_mode=session.consent_mode,
            reviewed_conditions=conditions,
            session=ui_session,
            credential_profile=session.credential_profile,
            journey_steps=session.journey_steps if session.journey_steps else None,
            pom_mode=pom_mode,
            prebuilt_skeleton=prebuilt_skeleton,
            on_stage=on_stage,
        )
    except Exception as exc:
        session.pipeline_error = str(exc)

    if session.pipeline_error:
        print(red(f"  Pipeline failed: {session.pipeline_error}"))
        _hold_error()
        return

    session.pipeline_results = ui_session.get("pipeline_results")
    session.pipeline_skeleton = ui_session.get("pipeline_skeleton") or ""
    session.pipeline_urls = ui_session.get("pipeline_urls") or []
    session.pipeline_scraped_pages = ui_session.get("pipeline_scraped_pages") or {}
    session.pipeline_unresolved = ui_session.get("pipeline_unresolved") or []
    session.pipeline_selector_reuses = ui_session.get("pipeline_selector_reuses") or []
    session.pipeline_criteria = ui_session.get("pipeline_criteria") or criteria
    session.pipeline_verification_verdicts = ui_session.get("pipeline_verification_verdicts") or []
    session.pipeline_saved_path = ui_session.get("pipeline_saved_path") or ""
    session.pipeline_manifest_path = ui_session.get("pipeline_manifest_path") or ""

    if session.pipeline_saved_path:
        print(green(f"  ✓ Tests saved to: {session.pipeline_saved_path}"))
        if session.test_table is not None:
            package_dir = Path(str(session.pipeline_saved_path))
            if package_dir.is_file():
                package_dir = package_dir.parent
            try:
                write_table_record(session.test_table, package_dir)
            except OSError as exc:
                print(yellow(f"  ⚠ Could not write the test-table review record: {exc}"))
    else:
        print(yellow("  ⚠ Pipeline completed, but no test artifact path was produced."))

    if session.pipeline_unresolved:
        print(yellow(f"  ⚠ {len(session.pipeline_unresolved)} unresolved placeholder(s) — converted to skips."))
    else:
        print(green("  ✓ All placeholders resolved."))

    # t-1656: a field bound to several criteria is reported here, beside the
    # resolution counts. It changes nothing - the tester decides what it means.
    for line in session.pipeline_selector_reuses:
        print(yellow(f"  ⚠ {line}"))

    # Surface scraper warnings and errors
    scraper_warnings = ui_session.get("pipeline_scraper_warnings") or []
    scraper_errors = ui_session.get("pipeline_scraper_errors") or []
    for w in scraper_warnings:
        print(yellow(f"  ⚠ Scraper: {w}"))
    for e in scraper_errors:
        print(red(f"  ✗ Scraper: {e}"))

    journey_count = ui_session.get("pipeline_journey_captured_count")
    if journey_count:
        print(green(f"  ✓ Captured context from {journey_count} pages"))


# ── URL parsing ───────────────────────────────────────────────────────────


def parse_target_urls(base_url: str, urls_input: str) -> list[str]:
    urls = [u.strip() for u in urls_input.splitlines() if u.strip()]
    if base_url.strip() and base_url.strip() not in urls:
        urls.insert(0, base_url.strip())
    return urls


# ── Run generated tests ───────────────────────────────────────────────────


def run_generated_tests(session: Any, rerun_failed: bool = False) -> None:
    """Execute generated tests with pytest."""
    if not session.pipeline_saved_path:
        print(yellow("  No generated tests to run. Run the pipeline first."))
        return

    try:
        print(cyan("  Running generated tests with pytest..."))
        exec_result = PipelineRunService().run_saved_test(
            session.pipeline_saved_path,
            rerun_failed_only=rerun_failed,
            previous_run=session.pipeline_run_result if rerun_failed else None,
        )
        session.pipeline_run_result = exec_result.run_result
        session.pipeline_run_output = exec_result.display_output
        session.pipeline_run_command = " ".join(exec_result.command)
        session.pipeline_run_return_code = exec_result.return_code

        if session.pipeline_run_return_code == 0:
            print(green("  All tests passed!"))
        else:
            print(yellow(f"  Tests completed with return code {session.pipeline_run_return_code}"))
    except Exception as exc:
        session.pipeline_error = f"Failed to run generated tests: {exc}"


def display_run_results(session: Any) -> None:
    """Display pytest results using structured run results view.

    After displaying the current run results, appends the run history
    summary showing recent trends, flaky tests, and run comparison.
    """
    run_result = session.pipeline_run_result
    if not is_run_result(run_result):
        print(yellow("  No test results to display."))
        return

    print()
    if session.pipeline_run_command:
        print(f"  Command: {session.pipeline_run_command}")
    print()

    render_run_results(run_result, show_raw=False)

    # Run history summary (AI-011 Phase 4)
    render_run_history_summary()


# ── Reports ───────────────────────────────────────────────────────────────


def _export_holds_rows(key: str, path: Path) -> bool:
    """True when an export holds at least one ROW, not merely bytes (j-0286).

    Byte size is not evidence of content: a header-only CSV is ~126 bytes and a
    JUnit suite with no cases is ~160, so a size check let two of the three
    formats print a good-looking path over nothing. Count what each format
    counts instead: CSV needs a data line under its header, NDJSON needs a line,
    JUnit needs a ``<testcase>``.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return False
    if key == "csv":
        return len([line for line in text.splitlines() if line.strip()]) > 1
    if key == "ndjson":
        return any(line.strip() for line in text.splitlines())
    if key == "junit":
        return "<testcase" in text
    return bool(text.strip())


def _export_evidence_formats(package_dir: Path, index: Any | None = None) -> dict[str, str]:
    """Write the CSV / NDJSON / JUnit exports the Streamlit page offers (j-0286).

    Reuses ``src.evidence_export``'s writers - no second implementation - scoped
    to this run's package so one leg's evidence does not land in another's file.
    Nothing about the formats changes; only which rows go in the file.

    The index is REFRESHED before writing (j-0286 blocker): ``EvidenceIndex()``
    only opens the database, so on a run made from the terminal alone the table
    held no rows and these three files came out empty - header-only CSV, an empty
    NDJSON, a JUnit with 0 tests - and their paths were printed as if they were
    good. ``build_or_refresh`` is what the Streamlit page and ``evidence_cli``
    already call. An injected *index* is the caller's to build (tests use this).
    """
    from src.evidence_export import export_evidence
    from src.evidence_index import EvidenceIndex
    from src.paths import evidence_dir_for_package, run_id_for_package

    evidence_dir = evidence_dir_for_package(package_dir)
    if not evidence_dir.exists():
        print(yellow("  CSV / NDJSON / JUnit: not produced - no evidence yet (run the generated tests first)"))
        return {}

    if index is None:
        index = EvidenceIndex()
        indexed = index.build_or_refresh()
        if indexed:
            print(green(f"  Indexed {indexed} new/updated evidence sidecar(s)"))

    # t-1965: the evidence index labels a run package by its run id, not the
    # literal folder name "package", so the export filter matches the rows.
    package = run_id_for_package(package_dir) or package_dir.name
    written: dict[str, str] = {}
    for key, filename in (
        ("csv", "report_evidence.csv"),
        ("ndjson", "report_evidence.ndjson"),
        ("junit", "report_evidence.xml"),
    ):
        target = package_dir / filename
        try:
            export_evidence(index, key, test_package=package, output=target)
        except Exception as exc:
            print(yellow(f"  {key.upper()} export: not produced - {exc}"))
            continue
        if not _export_holds_rows(key, target):
            # An export with no rows is a lie with a path on it (j-0286). It is
            # NOT recorded, so the viewer cannot list an empty file as a report.
            print(yellow(f"  {key.upper()} export: written but holds no rows for this package, not listed - {target}"))
            continue
        written[key] = str(target.absolute())
        print(green(f"  {key.upper()} export: {written[key]}"))
    return written


def generate_reports(session: Any) -> None:
    """Generate local, Jira, and HTML reports."""
    if not session.pipeline_results or not session.pipeline_saved_path:
        print(yellow("  No pipeline results to generate reports for."))
        return

    try:
        bundle = PipelineReportService().build_reports(
            criteria_text=session.pipeline_criteria,
            generated_code=session.pipeline_results,
            run_result=session.pipeline_run_result if is_run_result(session.pipeline_run_result) else RunResult(),
            package_dir=str(Path(session.pipeline_saved_path).resolve().parent),
            jira_project_key=getattr(session, "jira_project_key", "") or "",
        )
        session.pipeline_local_report = bundle.local_report
        session.pipeline_jira_report = bundle.jira_report
        session.pipeline_html_report = bundle.html_report
        session.pipeline_local_report_path = bundle.local_report_path
        session.pipeline_jira_report_path = bundle.jira_report_path
        session.pipeline_html_report_path = bundle.html_report_path
        session.pipeline_local_json_path = bundle.local_json_path
        # j-0286: the same three evidence formats Streamlit offers, written by
        # the same writers. The menu used to stop at HTML/JSON/Jira.
        session.pipeline_export_paths = _export_evidence_formats(
            Path(str(session.pipeline_saved_path)).resolve().parent
        )

        print(green(f"  Local report:  {bundle.local_report_path}"))
        if bundle.jira_blocked:
            print(yellow(f"  Jira-ready Markdown: not produced - {bundle.jira_blocked}"))
        else:
            print(green(f"  Jira-ready Markdown: {bundle.jira_report_path}"))
        print(green(f"  HTML report:   {bundle.html_report_path}"))
        if bundle.local_json_path:
            print(green(f"  JSON report:   {bundle.local_json_path}"))
    except Exception as exc:
        print(red(f"  Report generation failed: {exc}"))


def view_reports(session: Any) -> None:
    """Let user view/download reports."""
    if (
        not session.pipeline_local_report_path
        and not session.pipeline_jira_report_path
        and not session.pipeline_html_report_path
    ):
        generate_reports(session)

    options: list[str] = []
    paths: list[str] = []
    if session.pipeline_local_report_path:
        options.append(f"Local report ({session.pipeline_local_report_path})")
        paths.append(session.pipeline_local_report_path)
    if session.pipeline_jira_report_path:
        options.append(f"Jira-ready Markdown ({session.pipeline_jira_report_path})")
        paths.append(session.pipeline_jira_report_path)
    if session.pipeline_html_report_path:
        options.append(f"HTML report ({session.pipeline_html_report_path})")
        paths.append(session.pipeline_html_report_path)
    if session.pipeline_local_json_path:
        options.append(f"JSON report ({session.pipeline_local_json_path})")
        paths.append(session.pipeline_local_json_path)
    for key in sorted(session.pipeline_export_paths):
        path = session.pipeline_export_paths[key]
        options.append(f"{key.upper()} export ({path})")
        paths.append(path)
    if not options:
        print(yellow("  No reports available."))
        return

    idx = print_menu(options, "Select report to view", back=BACK_MAIN)
    report_path = paths[idx]
    try:
        print()
        print(cyan(f"  Opening report: {report_path}"))
        print(yellow("  (If the viewer doesn't open, open the file manually)"))
        print()
        _open_file(report_path)
        content = Path(report_path).read_text(encoding="utf-8")
        print("  --- Preview (first 30 lines) ---")
        for line in content.splitlines()[:30]:
            print(f"  {line}")
        if len(content.splitlines()) > 30:
            print(f"  ... ({len(content.splitlines()) - 30} more lines — see opened file for full report)")
        print("  --- End preview ---")
        print()
    except Exception as exc:
        print(red(f"  Error opening report: {exc}"))
        print(yellow(f"  File location: {report_path}"))


def _open_file(path: str) -> None:
    """Open a file using the system's default application."""
    import subprocess

    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[name-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", path], check=True)
        else:
            subprocess.run(["xdg-open", path], check=True)
    except Exception:
        pass


# ── Failure diagnostics viewer ────────────────────────────────────────────


def view_failure_diagnostics(session: Any) -> None:
    """Display per-failure diagnostic information from evidence JSON files."""
    print_header("Failure Diagnostics")

    if not session.pipeline_saved_path:
        print(yellow("  No generated tests yet. Run the pipeline first."))
        return

    package_dir = str(Path(session.pipeline_saved_path).resolve().parent)
    evidence_map = load_evidence_for_package(package_dir)

    if not evidence_map:
        print(yellow("  No evidence files found. Run the generated tests first."))
        return

    failed_count = 0
    for test_name, evidence in evidence_map.items():
        diag = get_failure_diagnostics(evidence)
        if not diag.get("failed_steps"):
            continue

        failed_count += 1
        print(red(f"\n  [{failed_count}] {test_name}"))
        print(f"      Condition: {diag.get('condition_ref', '?')}")
        print(f"      Duration:  {diag.get('test_duration_s', 0):.2f}s")
        print(f"      Page:      {diag.get('page_url', 'N/A')}")
        if diag.get("page_title"):
            print(f"      Title:     {diag['page_title']}")

        for step in diag["failed_steps"]:
            print()
            print(red(f"      Step {step.get('step_number', '?')} ({step.get('step_type', '?')}) FAILED"))
            if step.get("label"):
                print(f"         Label:   {step['label']}")
            if step.get("locator"):
                print(f"         Locator: {step['locator']}")
            error_summary = step.get("error_summary", "")
            if error_summary:
                if len(error_summary) > 300:
                    error_summary = error_summary[:297] + "..."
                print(f"         Error:   {error_summary}")

            suggestions = step.get("suggested_locators", [])
            if suggestions:
                top = suggestions[:3]
                locs = ", ".join(f"`{s.get('locator', '?')}`" for s in top)
                print(yellow(f"         Suggested alternatives: {locs}"))

            elements = step.get("available_elements", [])
            if elements:
                roles: dict[str, int] = {}
                for elem in elements[:20]:
                    role = elem.get("role", elem.get("tag", "unknown"))
                    roles[role] = roles.get(role, 0) + 1
                summary = ", ".join(f"[{r}]x{c}" for r, c in sorted(roles.items()))
                print(f"         Available elements: {summary}")

    if failed_count == 0:
        print(green("  No failures found — all tests passed!"))
    else:
        print()
        print(yellow(f"  Total failed tests: {failed_count}"))


# ── Bug report ────────────────────────────────────────────────────────────


def generate_bug_report(session: Any) -> None:
    """Generate a bug report from the last test run's failures."""
    from src.cli.evidence_generator import BugEvidenceGenerator

    run_result = session.pipeline_run_result
    if not is_run_result(run_result) or not run_result.results:
        print(yellow("  No test results to generate a bug report for. Run tests first."))
        return

    failed = [r for r in run_result.results if r.status in ("failed", "error")]
    if not failed:
        print(green("  No failures — nothing to report."))
        return

    print(cyan(f"  Generating bug report for {len(failed)} failure(s)..."))

    generator = BugEvidenceGenerator()
    generator.process_run_result(run_result)

    output_dir = get_storage().generated_tests_dir()
    output_dir.mkdir(exist_ok=True)
    output_path = str(output_dir / "bug_report.txt")

    report_path = generator.generate_bug_report(output_path)
    session.pipeline_bug_report = Path(report_path).read_text(encoding="utf-8")
    session.pipeline_bug_report_path = report_path

    print(green(f"  Bug report saved to: {report_path}"))
    print(session.pipeline_bug_report)


# ── Locator repair (CLI) ─────────────────────────────────────────────────


def repair_locator_cli(session: Any) -> None:
    """Interactive locator repair from the CLI.

    Lists failed tests classified as locator failures and lets the user
    pick one to repair via headed Playwright codegen.
    """
    from src.locator_repair import apply_fix_from_codegen, repair_step_context, run_codegen_session

    run_result = session.pipeline_run_result
    if not is_run_result(run_result) or not run_result.results:
        print(yellow("  No test results available. Run tests first."))
        return

    # Find locator-classified failures
    locator_failures: list[tuple[Any, Any]] = []
    for result in run_result.results:
        if result.status in ("failed", "error") and result.error_message:
            detail = classify_failure(result.error_message)
            if detail.category in (
                FailureCategory.LOCATOR_TIMEOUT,
                FailureCategory.STRICT_VIOLATION,
            ):
                locator_failures.append((result, detail))

    if not locator_failures:
        print(green("  No locator failures found — nothing to repair."))
        print(yellow("  Tip: run 'Generate Bug Report' for a full breakdown."))
        return

    print(cyan(f"  Found {len(locator_failures)} locator failure(s):"))
    print()

    for idx, (result, detail) in enumerate(locator_failures, 1):
        loc_str = detail.raw_locator or "(unknown)"
        url_str = detail.failure_url or "(no URL)"
        print(f"    [{idx}] {result.name}")
        print(f"        Locator: {loc_str}")
        print(f"        URL:     {url_str}")
        print(f"        File:    {result.file_path}")
        print()

    render_nav(BACK_MAIN)
    choice = nav_input("  Which failure to repair? ").strip().lower()

    try:
        idx = int(choice) - 1
        if idx < 0 or idx >= len(locator_failures):
            print(yellow("  Invalid selection."))
            return
    except ValueError:
        print(yellow("  Invalid input."))
        return

    result, detail = locator_failures[idx]

    # Determine the URL to open
    failure_url = detail.failure_url
    if not failure_url:
        failure_url = session.starting_url
    if not failure_url:
        print(red("  No URL available — cannot open browser."))
        return

    print()
    print(cyan(f"  Opening browser at {failure_url}"))
    print(yellow("  Click the element you want to use as the locator."))
    print(yellow("  Press Ctrl+C to cancel."))
    print()

    replacement = run_codegen_session(failure_url, timeout_seconds=120)
    if replacement.status == "cannot_replay":
        print(red(f"  This step cannot be replayed: {replacement.reason}"))
        return
    if replacement.status == "failed":
        print(red(f"  Codegen failed: {replacement.reason}"))
        return
    if not replacement.captured or not replacement.locator:
        print(yellow("  No locator captured — the browser was closed or nothing was clicked."))
        return

    # Apply the patch, verify it by re-running the failed test, and teach the
    # library only when the test passes (j-0248, t-2243). The UI repair button
    # goes through the same call.
    test_file = result.file_path
    step_label, step_url, step_type = repair_step_context(
        getattr(session, "pipeline_saved_path", "") or test_file,
        result.name,
    )
    outcome = apply_fix_from_codegen(
        replacement,
        original_locator=detail.raw_locator or "",
        line_number=detail.line_number or 1,
        test_file=test_file,
        step_label=step_label,
        step_type=step_type,
        page_url=step_url or failure_url,
        test_name=result.name,
    )

    if not outcome.applied:
        if outcome.reverted:
            print(red(f"  Patch reverted: {outcome.reason}"))
            print(yellow("  The test did not pass, so the original file was restored."))
        else:
            print(red(f"  Patch failed: {outcome.reason}"))
        return

    print(green(f"  Patched `{replacement.locator}` into {test_file}"))
    print(green(f"  Verified by re-running `{result.name}` - the test passed."))
    learned = outcome.learned or {}
    if learned.get("inserted") or learned.get("exists"):
        verb = "Learned" if learned.get("inserted") else "Already known, reinforced"
        print(green(f"  {verb} for this site only - the next run on {step_url or failure_url} can use it."))
    else:
        print(yellow(f"  Learning skipped: {learned.get('reason', 'unknown reason')}"))


def self_heal_cli(session: Any) -> None:
    """Automated self-healing — runs the LLM-driven repair loop on failed tests."""
    from src.self_healing import SelfHealingRunner

    saved_path = getattr(session, "pipeline_saved_path", "")
    if not saved_path:
        print(yellow("  No test file saved. Run the pipeline first."))
        return

    run_result = getattr(session, "pipeline_run_result", None)
    if is_run_result(run_result):
        failed_count = sum(1 for r in run_result.results if r.status == "failed")
        raw_low = (run_result.raw_output or "").lower()
        run_problem = (
            run_result.errors > 0
            or not run_result.results
            or "timed out" in raw_low
            or "error collecting" in raw_low
            or "errors during collection" in raw_low
        )
        if failed_count == 0 and not run_problem:
            print(green("  All tests pass — nothing to heal."))
            return
        if failed_count:
            print(cyan(f"  Found {failed_count} failed test(s). Starting self-healing..."))
        else:
            print(yellow("  The last run had no results (timeout or collection error). Starting self-healing..."))
    else:
        print(yellow("  No test results available. Running self-healing on all tests..."))

    print()
    runner = SelfHealingRunner(max_iterations=3)

    print(yellow("  This may take a minute — the LLM is analyzing each failure..."))
    print()

    try:
        report = runner.heal(saved_path)
    except Exception as exc:
        print(red(f"  Self-healing failed: {exc}"))
        return

    # Display results
    print_header("Self-Healing Results")
    print(f"  Failures found : {report.total_failures}")
    print(f"  Fixed          : {green(str(report.fixed))}")
    print(f"  Reverted       : {yellow(str(report.reverted)) if report.reverted > 0 else '0'}")
    print(f"  Learned        : {green(str(report.learned)) if report.learned > 0 else str(report.learned)}")
    print(f"  Remaining      : {red(str(report.remaining)) if report.remaining > 0 else green('0')}")
    print(f"  Unfixable      : {yellow(str(report.unfixable)) if report.unfixable > 0 else '0'}")
    print(f"  Iterations     : {report.iterations}")
    if report.run_error:
        print(red(f"  Run error      : {report.run_error}"))
    print()

    if report.patches:
        print(cyan("  Patches applied:"))
        for p in report.patches:
            print(f"    [{p.strategy}] {p.test_name}")
            print(f"      {p.diagnosis[:100]}")
            print(f"      - {p.old_text[:80]}")
            print(f"      + {p.new_text[:80]}")
            print()

    if report.all_fixed:
        print(green("  All failures fixed and verified! Run 'Run Generated Tests' to re-check."))
        print()
        render_nav(BACK_MAIN)
        choice = nav_input("  Run tests now? [Y/n] ").strip().lower()
        if choice != "n":
            run_generated_tests(session, rerun_failed=False)
    elif report.remaining > 0:
        print(
            yellow(
                f"  {report.fixed} fixed, {report.remaining} test(s) still failing, "
                f"{report.reverted} patch(es) reverted."
            )
        )
        print()
        print("  Options:")
        print("    [1] Re-run tests to see current state")
        print("    [2] Try interactive locator repair for remaining failures")
        print("    [Enter] Return to menu")
        render_nav(BACK_MAIN)
        choice = nav_input("  Choice: ").strip()
        if choice == "1":
            run_generated_tests(session, rerun_failed=False)
        elif choice == "2":
            repair_locator_cli(session)


# ── Skeleton viewer ───────────────────────────────────────────────────────


def show_skeleton(session: Any) -> None:
    """Display the generated skeleton (pre-resolution)."""
    print_header("Generated Skeleton (pre-resolution)")
    if session.pipeline_skeleton:
        print(session.pipeline_skeleton[:4000])
        if len(session.pipeline_skeleton) > 4000:
            print("  ... (truncated)")
    else:
        print("  No skeleton available.")


# ── Scrape summary ────────────────────────────────────────────────────────


def show_scrape_summary(session: Any) -> None:
    """Display summary of scraped URLs and their elements.

    t-1656: the reused fields are a property of the scrape (six address fields, one
    plan meaning) so they are reported here too, in the same words as the run
    summary and the artifacts.
    """
    print_header("Scrape Summary")
    if session.pipeline_urls:
        for url in session.pipeline_urls:
            elem_count = len(session.pipeline_scraped_pages.get(url, []))
            print(f"  - {url} ({elem_count} elements)")
    else:
        print("  No URLs were scraped.")

    reuses = list(getattr(session, "pipeline_selector_reuses", []) or [])
    if reuses:
        print()
        for line in reuses:
            print(yellow(f"  {line}"))


# ── AI-026: view failure diagnostics for loaded packages ───────────────────


def view_saved_package_diagnostics(package_dir: str | Path) -> None:
    """View failure diagnostics for a loaded saved package (AI-026 Step 6).

    Loads evidence JSON from the package's evidence directory and displays
    failure diagnostics along with report paths from the package manifest.
    This extends view_failure_diagnostics() to work with persisted packages
    rather than only the current session.
    """
    from src.evidence_loader import (
        get_failure_diagnostics,
        load_evidence_for_package,
    )
    from src.pipeline_artifact_manager import load_package_manifest

    print_header("Failure Diagnostics (Saved Package)")

    pkg_path = Path(package_dir)
    manifest = load_package_manifest(pkg_path, reconstruct=True)

    # Show report paths from manifest
    if manifest.reports:
        print(cyan("  Reports:"))
        for report in manifest.reports:
            fmt = report.get("format", "unknown")
            path = report.get("path", "")
            generated = report.get("generated_at", "")
            print(f"    [{fmt}] {path}")
            if generated:
                print(f"           Generated: {generated}")
    else:
        print(yellow("  No reports recorded for this package."))

    # Show evidence paths from manifest
    if manifest.evidence_paths:
        print(cyan("  Evidence paths:"))
        for ev_path in manifest.evidence_paths:
            print(f"    {ev_path}")
    else:
        print(yellow("  No evidence paths recorded in manifest."))

    print()

    # Load evidence JSON files
    evidence_map = load_evidence_for_package(str(pkg_path))
    if not evidence_map:
        print(yellow("  No evidence files found in the package evidence directory."))
        return

    print(green(f"  Found {len(evidence_map)} evidence file(s)"))
    print()

    # Display diagnostics per test
    failed_count = 0
    for test_name, evidence in evidence_map.items():
        diag = get_failure_diagnostics(evidence)
        if not diag["failed_steps"]:
            continue

        failed_count += 1
        print(red(f"  Test: {test_name}"))
        print(f"    Status: {diag['test_status']}")
        print(f"    URL: {diag['page_url']}")
        if diag.get("page_title"):
            print(f"    Title: {diag['page_title']}")

        for step in diag["failed_steps"]:
            print(f"    Step {step.get('step_number', '?')}: {step.get('step_type', '?')}")
            print(f"      Label: {step.get('label', 'N/A')}")
            print(f"      Locator: {step.get('locator', 'N/A')}")
            print(f"      Error: {step.get('error_summary', 'N/A')[:200]}")
            if step.get("failure_note"):
                print(f"      Note: {step['failure_note']}")
            if step.get("suggested_locators"):
                print("      Suggested alternatives:")
                for loc in step["suggested_locators"][:5]:
                    print(f"        - {loc}")
            if step.get("available_elements"):
                roles: dict[str, int] = {}
                for elem in step["available_elements"]:
                    role = elem.get("role", "unknown")
                    roles[role] = roles.get(role, 0) + 1
                summary = ", ".join(f"[{r}]x{c}" for r, c in sorted(roles.items()))
                print(f"      Available elements: {summary}")

        print()

    if failed_count == 0:
        print(green("  No failures found in evidence — all tests passed!"))
    else:
        print(yellow(f"  Total failed tests with diagnostics: {failed_count}"))


# ── AI-026: re-run saved package ──────────────────────────────────────────


def run_saved_test_from_package(
    package_dir: str | Path,
    session: Any,
    rerun_failed: bool = False,
) -> None:
    """Run tests from a loaded saved package (AI-026).

    Sets up session state with the loaded package path, then runs the tests
    and displays structured results.
    """
    print_header(f"Running: {Path(package_dir).name}")

    # Set pipeline_saved_path to the package directory so downstream tools work
    session.pipeline_saved_path = package_dir

    try:
        print(cyan("  Running tests with pytest..."))
        exec_result = PipelineRunService().run_saved_test(
            str(package_dir),
            rerun_failed_only=rerun_failed,
            previous_run=session.pipeline_run_result if rerun_failed else None,
        )
        session.pipeline_run_result = exec_result.run_result
        session.pipeline_run_output = exec_result.display_output
        session.pipeline_run_command = " ".join(exec_result.command)
        session.pipeline_run_return_code = exec_result.return_code

        # Display structured results
        print()
        if session.pipeline_run_command:
            print(f"  Command: {session.pipeline_run_command}")
        print()

        if is_run_result(session.pipeline_run_result):
            render_run_results(session.pipeline_run_result, show_raw=False)

            # Run history summary (AI-011 Phase 4)
            render_run_history_summary()

        if session.pipeline_run_return_code == 0:
            print()
            print(green("  All tests passed!"))
        else:
            print()
            print(yellow(f"  Tests completed with return code {session.pipeline_run_return_code}"))

        # t-2158: manifest/report counts are updated once by the service
        # (full/merged runs) or the conftest refresh; no second manual bump here.

    except Exception as exc:
        session.pipeline_error = f"Failed to run saved package: {exc}"
        print(red(f"  ✗ {session.pipeline_error}"))


# ── Evidence HTML reports ────────────────────────────────────────────────


def generate_evidence_html(session: Any) -> None:
    """Generate static Gantt & heatmap HTML reports from evidence data."""
    from pathlib import Path

    from src.gantt_utils import build_gantt_chart, load_gantt_entries
    from src.heatmap_utils import build_confidence_heatmap, build_story_confidence

    print_header("Generate Evidence HTML Reports")

    if not session.pipeline_saved_path:
        print(yellow("  No generated test package found. Run the pipeline first."))
        pause_nav()
        return

    from src.paths import evidence_dir_for_package

    pkg_dir = Path(str(session.pipeline_saved_path))
    if pkg_dir.is_file():
        # A fresh generation stores the test FILE path; the package is its folder.
        pkg_dir = pkg_dir.parent
    # t-1965: sibling runs/<id>/evidence for a run package, <package>/evidence otherwise.
    evidence_dir = evidence_dir_for_package(pkg_dir)
    if not evidence_dir.exists():
        print(yellow("  No evidence directory found. Run generated tests first to produce evidence."))
        pause_nav()
        return

    generated: list[str] = []

    # 1. Gantt chart
    try:
        entries = load_gantt_entries(evidence_dir)
        if entries:
            fig = build_gantt_chart(entries, grouping_mode="condition_type")
            gantt_path = str(evidence_dir / "gantt.html")
            fig.write_html(gantt_path, full_html=True, include_plotlyjs="cdn")
            generated.append(f"Gantt chart: {gantt_path}")
        else:
            print(yellow("  No Gantt entries — skipping Gantt chart."))
    except Exception as exc:
        print(yellow(f"  Gantt chart generation failed: {exc}"))

    # 2. Confidence heatmap
    try:
        stories = build_story_confidence(evidence_dir)
        if stories:
            fig = build_confidence_heatmap(stories)
            heatmap_path = str(evidence_dir / "heatmap.html")
            fig.write_html(heatmap_path, full_html=True, include_plotlyjs="cdn")
            generated.append(f"Confidence heatmap: {heatmap_path}")
        else:
            print(yellow("  No confidence data — skipping heatmap."))
    except Exception as exc:
        print(yellow(f"  Heatmap generation failed: {exc}"))

    if generated:
        print(green("  ✓ Generated evidence reports:"))
        for line in generated:
            print(f"    {line}")
    else:
        print(yellow("  No evidence reports could be generated."))

    pause_nav()


# ── Evidence bundle ─────────────────────────────────────────────────────


def bundle_evidence_zip(session: Any) -> None:
    """Zip the package's evidence folder - the same bundle the CLI writes (t-1804)."""
    from pathlib import Path

    from src.evidence_bundle import EvidenceBundleError, create_evidence_bundle

    print_header("Bundle Evidence (Zip)")

    if not session.pipeline_saved_path:
        print(yellow("  No generated test package found. Run the pipeline first."))
        pause_nav()
        return

    pkg_dir = Path(session.pipeline_saved_path)
    if pkg_dir.is_file():
        # A fresh generation stores the test FILE path; the bundle takes the package dir.
        pkg_dir = pkg_dir.parent

    try:
        zip_path, files = create_evidence_bundle(pkg_dir)
        print(green(f"  ✓ Evidence bundle created: {zip_path} ({files} file(s))"))
    except EvidenceBundleError as exc:
        # One sentence naming the missing piece, never a traceback (A15, t-1804).
        print(yellow(f"  {exc}"))

    pause_nav()


# ── AI-026: load existing packages ────────────────────────────────────────


def load_existing_packages(session: Any) -> None:
    """Discover and load an existing generated test package (AI-026)."""

    print_header("Load Existing Generated Tests")

    packages_dir = get_storage().generated_tests_dir()
    if not packages_dir.exists():
        print(yellow(f"  No generated tests folder found at {packages_dir}."))
        return

    packages = find_existing_packages(packages_dir)  # type: ignore[misc]
    if not packages:
        print(yellow(f"  No existing packages found in {packages_dir}."))
        return

    print(f"\n  {'#':<4} {'Package':<45} {'Created':<12} {'Tests':<6} {'Runs':<6}")
    print("  " + "-" * 80)
    for i, pkg in enumerate(packages):
        test_count = len(pkg.generated_test_files)
        run_count = pkg.run_results_count
        created_str = pkg.created_at[:16] if pkg.created_at else "unknown"
        print(f"  {i + 1:<4} {pkg.package_name:<45} {created_str:<12} {test_count:<6} {run_count:<6}")
    print()

    # Prompt user to select
    render_nav(BACK_MAIN)
    try:
        choice_input = nav_input(f"  Select package (1-{len(packages)}), or Enter to cancel: ").strip()
    except EOFError, KeyboardInterrupt:
        print()
        return

    if not choice_input:
        print(yellow("  Cancelled."))
        return

    try:
        choice_index = int(choice_input) - 1
        if choice_index < 0 or choice_index >= len(packages):
            print(yellow("  Invalid selection."))
            return
    except ValueError:
        print(yellow("  Invalid input."))
        return

    selected = packages[choice_index]
    package_dir = packages_dir / selected.package_name

    # Load run history
    run_results = []
    try:
        run_results = load_all_run_results(package_dir)
    except Exception:
        pass  # No run results yet, which is fine

    # Populate session
    session.loaded_package_manifest = selected
    session.loaded_package_path = str(package_dir)
    session.loaded_package_run_results = run_results
    session.pipeline_saved_path = str(package_dir)

    test_count = len(selected.generated_test_files)
    run_count = len(run_results)
    print(green(f"\n  ✓ Loaded: {selected.package_name} ({test_count} tests, {run_count} runs)"))
    if selected.source_story:
        print(f"  Story : {selected.source_story[:80]}{'...' if len(selected.source_story) > 80 else ''}")
    if selected.starting_url:
        print(f"  URL   : {selected.starting_url}")
    print()
