"""Run results display, failure classification, and locator repair panel."""

from __future__ import annotations

import json
import re
from pathlib import Path

import streamlit as st

from src.browser_utils import CONSENT_MODE_AUTO_DISMISS, normalize_consent_mode
from src.coverage_utils import build_coverage_analysis, build_coverage_display_rows
from src.evidence_loader import humanize_error
from src.failure_classifier import classify_failure
from src.locator_repair import (
    SetupScriptResult,
    pick_repair_step,
    repair_step_context,
    run_codegen_session,
    translate_setup_step_to_python,
)
from src.pytest_output_parser import RunResult, TestResult
from src.self_healing import HealingReport, SelfHealingRunner
from src.settings_store import load_setting
from src.ui.ui_results import _handle_run_tests
from src.ui.ui_sidebar import SETTING_CONSENT_MODE
from src.url_utils import is_stateful_cart_checkout_path, normalize_url_path


def _plural_tests(count: int) -> str:
    """Return '1 test' or 'N tests' for customer-facing counts."""
    return f"{count} test" if count == 1 else f"{count} tests"


def _loaded_suite_start_url() -> str:
    """Return the loaded suite's starting URL, for repairing a skipped test."""
    manifest = st.session_state.get("loaded_package_manifest")
    if isinstance(manifest, dict):
        url = str(manifest.get("starting_url") or "").strip()
        if url and url != "unknown":
            return url
    for raw in (st.session_state.get("loaded_package_root", ""), st.session_state.get("pipeline_saved_path", "")):
        if not raw:
            continue
        path = Path(str(raw))
        if path.is_file():
            path = path.parent
        for manifest_file in (path / "package_manifest.json", path.parent / "package_manifest.json"):
            if not manifest_file.is_file():
                continue
            try:
                data = json.loads(manifest_file.read_text(encoding="utf-8"))
            except OSError, ValueError:
                continue
            url = str(data.get("starting_url") or "").strip()
            if url and url != "unknown":
                return url
    return ""


_PLACEHOLDER_SKIP_RE = re.compile(
    r"unresolved placeholders for:\s*(.+?)\.\s*(\d+)\s+of\s+(\d+)\s+placeholders resolved",
    re.IGNORECASE,
)


def _skip_display_copy(reason: str) -> tuple[str, str, str]:
    """Return (reason sentence, unresolved-step line, resolved-count line)."""
    cleaned = str(reason or "").strip()
    if cleaned.lower().startswith("skipping:"):
        cleaned = cleaned.split(":", 1)[1].strip()
    match = _PLACEHOLDER_SKIP_RE.search(cleaned)
    if match:
        step = match.group(1).strip().strip("'\"")
        resolved, total = match.group(2), match.group(3)
        return (
            f'TanCat could not match {resolved} of {total} steps: "{step}".',
            f"Unresolved step: {step}",
            f"Steps resolved: {resolved} of {total}.",
        )
    if "unresolved" in cleaned.lower():
        return ("TanCat could not match a step on the page.", "", "")
    return cleaned, "", ""


def _plain_repair_error(error_message: str) -> str:
    """Turn a raw failure string into one short customer-facing sentence."""
    raw = str(error_message or "").strip()
    if not raw:
        return "Unknown"
    if "TimeoutError" in raw or "Timeout 30000ms" in raw or "Timeout " in raw:
        return "Timed out after 30 seconds waiting for the missing element."
    cleaned = re.sub(r"^(?:E\s+)?(?:[A-Za-z_][A-Za-z0-9_.]*Error:\s*)+", "", raw).strip()
    return humanize_error(cleaned)[:300] or "Unknown"


def _parse_condition_refs_from_source(source: str) -> dict[str, str]:
    """Extract condition_ref mappings from @pytest.mark.evidence decorators.

    Returns a dict mapping test function name → condition_ref (e.g. 'TC01.05').
    """
    mapping: dict[str, str] = {}
    pattern = re.compile(
        r"@pytest\.mark\.evidence\(condition_ref=[\"']([^\"']+)[\"'].*?\)\s*\n\s*def (test_\w+)",
        re.MULTILINE,
    )
    for match in pattern.finditer(source):
        condition_ref = match.group(1)
        test_name = match.group(2)
        mapping[test_name] = condition_ref
    return mapping


def _extract_error_from_raw_output(raw_output: str, test_name: str) -> str:
    """Extract the error message for a specific test from raw pytest output.

    Searches the FAILURES block for the test's error details when the
    TestResult.error_message is empty (common for timeout/locator failures).
    """
    if not raw_output or not test_name:
        return ""
    failures_start = raw_output.find("FAILURES")
    if failures_start == -1:
        short_pattern = re.compile(rf"FAILED\s+\S+::{re.escape(test_name)}\s*-\s*(.+)")
        short_match = short_pattern.search(raw_output)
        return short_match.group(1).strip() if short_match else ""
    failures_section = raw_output[failures_start:]
    name_pattern = re.compile(rf"_+\s*{re.escape(test_name)}\s*_+")
    name_match = name_pattern.search(failures_section)
    if not name_match:
        short_pattern = re.compile(rf"FAILED\s+\S+::{re.escape(test_name)}\s*-\s*(.+)")
        short_match = short_pattern.search(raw_output)
        return short_match.group(1).strip() if short_match else ""
    pos = name_match.end()
    next_boundary = re.search(r"_+\s+test_\w+\s*_+|^=+", failures_section[pos:], re.MULTILINE)
    if next_boundary:
        error_block = failures_section[pos : pos + next_boundary.start()]
    else:
        error_block = failures_section[pos:]
    lines = error_block.strip().split("\n")
    meaningful: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("E   ") or "Error" in stripped:
            meaningful.append(stripped)
        elif meaningful:
            meaningful.append(stripped)
    return "\n".join(meaningful) if meaningful else error_block.strip()


def _extract_last_steps_before_failure(source: str, test_name: str) -> list[str]:
    """Extract the last completed action steps before a test failure.

    Parses the test source to find evidence_tracker / page object method calls
    showing what completed before the failure point.
    """
    if not source or not test_name:
        return []
    escaped = re.escape(test_name)
    func_pattern = re.compile(rf"def {escaped}\(.*?\):\s*\n", re.MULTILINE)
    func_match = func_pattern.search(source)
    if not func_match:
        return []
    body_start = func_match.end()
    next_def = re.search(r"^def \w+", source[body_start:], re.MULTILINE)
    body_end = body_start + next_def.start() if next_def else len(source)
    body = source[body_start:body_end]
    step_pattern = re.compile(
        r"(?:evidence_tracker|\w+_page|\w+Page)\.(\w+)\((.+?)\)",
        re.MULTILINE,
    )
    steps: list[str] = []
    for sm in step_pattern.finditer(body):
        method = sm.group(1)
        args_raw = sm.group(2).strip()
        first_arg = args_raw.split(",")[0].strip().strip("'\"")
        if len(first_arg) > 50:
            first_arg = first_arg[:47] + "..."
        if method in ("navigate", "goto"):
            steps.append(f"Navigate to {first_arg}")
        elif method == "click":
            steps.append(f"Click '{first_arg}'")
        elif method in ("fill", "type"):
            steps.append(f"Fill '{first_arg}'")
        elif method in ("assert_visible", "assert_text", "assert_text_contains"):
            steps.append(f"Assert '{first_arg}'")
        elif method == "select_option":
            steps.append(f"Select '{first_arg}'")
    return steps[-6:]


def _get_generated_code_for_coverage() -> str:
    """Get generated test code for coverage analysis.

    Prefers reading the actual saved test file(s) over session state,
    because pipeline_results may be stale (e.g., from a previous run
    or empty when loading a saved package).
    """
    # First try session state (normal flow — just generated)
    code = st.session_state.get("pipeline_results") or ""
    if code.strip():
        return code
    # Fallback: read from the saved test file(s)
    saved_path = st.session_state.get("pipeline_saved_path", "")
    if saved_path:
        return _read_test_code_from_path(saved_path)
    return ""


def _read_test_code_from_path(saved_path: str) -> str:
    """Read test code from a saved test file or package directory.

    Handles both flat mode (single .py file) and POM mode (directory with
    multiple test files).
    """
    path = Path(saved_path)
    if path.is_file():
        return path.read_text(encoding="utf-8")
    if path.is_dir():
        # POM mode: concatenate all .py test files (skip __init__.py, conftest.py)
        parts: list[str] = []
        for py_file in sorted(path.rglob("*.py")):
            if py_file.name in ("__init__.py", "conftest.py"):
                continue
            parts.append(py_file.read_text(encoding="utf-8"))
        return "\n".join(parts)
    return ""


def _find_skip_line_number(source: str, test_name: str) -> int | None:
    """Find the line number (1-based) of the pytest.skip() in a test function."""
    lines = source.splitlines()
    in_test = False
    test_def_pattern = re.compile(rf"^def\s+{re.escape(test_name)}\b")

    for i, line in enumerate(lines):
        stripped = line.strip()
        if test_def_pattern.match(stripped):
            in_test = True
            continue
        if in_test:
            if stripped.startswith("def ") and not test_def_pattern.match(stripped):
                break
            if "pytest.skip(" in stripped:
                return i + 1  # 1-based
    return None


def _find_url_before_skip(source: str, test_name: str, skip_line: int) -> str | None:
    """Find the URL the test navigates to before the pytest.skip() line.

    Looks for evidence_tracker.navigate('url') or page.goto('url') calls
    before the skip line within the test function. Returns the *last*
    navigation URL before the skip (a test may navigate multiple times).
    """
    lines = source.splitlines()
    in_test = False
    last_url: str | None = None
    navigate_pattern = re.compile(r"(?:evidence_tracker\.navigate\(|page\.goto\()\s*['\"]([^'\"]+)['\"]")
    test_def_pattern = re.compile(rf"^def\s+{re.escape(test_name)}\b")

    for line in lines:
        stripped = line.strip()
        if test_def_pattern.match(stripped):
            in_test = True
            continue
        if in_test:
            if stripped.startswith("def ") and not test_def_pattern.match(stripped):
                break
            # Check if we've reached the skip line
            if "pytest.skip(" in stripped:
                break
            # Look for navigate calls before the skip — keep the *last* one
            match = navigate_pattern.search(line)
            if match:
                last_url = match.group(1)

    return last_url


def _extract_steps_before_skip(source: str, test_name: str, skip_line: int) -> list[str]:
    """Extract the action steps (clicks, fills, etc.) before the pytest.skip() line.

    Returns a list of raw python code lines that the user needs to
    execute manually before capturing the missing locator.
    """
    lines = source.splitlines()
    in_test = False
    steps: list[str] = []
    action_pattern = re.compile(
        r"(?:evidence_tracker\.(?:navigate|click|fill|select|check|uncheck)\(|"
        r"page\.goto\(|"
        r"(?:home_page|category_product_page|cart_page|products_page|generated_page)\.(?:click|fill|select)\(|"
        r"page\.locator\([^)]+\)\.(?:click|fill|select)\()"
    )
    test_def_pattern = re.compile(rf"^def\s+{re.escape(test_name)}\b")

    for line in lines:
        stripped = line.strip()
        if test_def_pattern.match(stripped):
            in_test = True
            continue
        if in_test:
            if stripped.startswith("def ") and not test_def_pattern.match(stripped):
                break
            # Check if we've reached the skip line
            if "pytest.skip(" in stripped:
                break
            # Look for action calls before the skip
            if action_pattern.search(line):
                steps.append(stripped)

    return steps


def _extract_code_lines_before_skip(source: str, test_name: str, skip_line: int) -> list[str]:
    """Extract the actual code lines before the pytest.skip() line for display.

    Unlike _extract_steps_before_skip (which only returns action lines that
    can be automated), this returns ALL code lines so the user can see the
    full context of what the test does before the skip point.

    Returns a list of code lines (empty lines and comments excluded).
    """
    lines = source.splitlines()
    in_test = False
    code_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith(f"def {test_name}("):
            in_test = True
            continue
        if in_test:
            if stripped.startswith("def ") and not stripped.startswith(f"def {test_name}("):
                break
            # Check if we've reached the skip line
            if "pytest.skip(" in stripped:
                break
            # Collect code lines (skip empty lines and comments)
            if stripped and not stripped.startswith("#"):
                code_lines.append(stripped)

    return code_lines


def _extract_all_steps_before_test(source: str, test_name: str) -> list[str]:
    """Extract all action steps from all tests before the given test.

    This is used to set up the page state for a test that depends on
    previous tests (e.g., adding items to cart before checkout).
    Includes navigation calls (page.goto, evidence_tracker.navigate) so
    the prerequisite script actually navigates to the right pages.

    Returns a list of raw python code lines.
    """
    lines = source.splitlines()
    in_test = False
    steps: list[str] = []
    action_pattern = re.compile(
        r"(?:evidence_tracker\.(?:navigate|click|fill|select|check|uncheck)\(|"
        r"page\.goto\(|"
        r"(?:home_page|category_product_page|cart_page|products_page|generated_page)\.(?:click|fill|select)\(|"
        r"page\.locator\([^)]+\)\.(?:click|fill|select)\()"
    )
    test_def_pattern = re.compile(rf"^def\s+{re.escape(test_name)}\b")

    for line in lines:
        stripped = line.strip()
        if test_def_pattern.match(stripped):
            break

        if stripped.startswith("def test_"):
            in_test = True
            continue

        if in_test:
            if stripped.startswith("def "):
                in_test = False
                continue

            if action_pattern.search(line):
                steps.append(stripped)

    return steps


def _skip_step_type_from_reason(reason: str) -> str:
    """Derive the skipped step's action from a placeholder token when present."""
    match = re.search(r"\{\{([A-Z_]+):", reason or "")
    if match:
        return match.group(1).lower()
    return ""


def _render_skipped_tests_info(results: list[TestResult]) -> None:
    """Render information about skipped tests, showing why they were skipped."""
    skipped = [r for r in results if r.status == "skipped"]
    if not skipped:
        return

    st.subheader("Skipped tests", icon=":material/skip_next:")
    opener = "it" if len(skipped) == 1 else "one"
    st.caption(f"{_plural_tests(len(skipped))} skipped. Open {opener} to see why and record the missing element.")

    # Try to extract skip reasons from the test file source
    saved_path = st.session_state.get("pipeline_saved_path", "")
    skip_reasons: dict[str, str] = {}
    skip_lines: dict[str, int] = {}
    skip_urls: dict[str, str] = {}
    skip_step_types: dict[str, str] = {}
    if saved_path:
        try:
            source = _read_test_code_from_path(saved_path)
            for test in skipped:
                # Find pytest.skip() inside this test function
                pattern = re.compile(
                    rf"def {re.escape(test.name)}\(.*?\).*?pytest\.skip\((.*?)\)",
                    re.DOTALL,
                )
                match = pattern.search(source)
                if match:
                    reason = match.group(1).strip().strip("'\"")
                    skip_reasons[test.name] = reason
                    skip_step_types[test.name] = _skip_step_type_from_reason(reason)
                # Track line number too
                ln = _find_skip_line_number(source, test.name)
                if ln:
                    skip_lines[test.name] = ln
                    # Find the URL before the skip
                    url = _find_url_before_skip(source, test.name, ln)
                    if url:
                        skip_urls[test.name] = normalize_url_path(url)
        except Exception:
            pass

    fallback_url = _loaded_suite_start_url()
    for test in skipped:
        reason = skip_reasons.get(test.name, "Unresolved placeholder — element could not be located on the page")
        reason_line, unresolved_step, resolved_line = _skip_display_copy(reason)
        is_unresolved = "unresolved" in reason.lower()
        test_url = skip_urls.get(test.name, "") or fallback_url
        if test_url:
            skip_urls[test.name] = test_url
        with st.expander(test.name, icon=":material/skip_next:", expanded=False):
            st.write(f"Reason: {reason_line}")
            if resolved_line:
                st.write(resolved_line)
            if is_unresolved:
                st.info(
                    "This test contains steps that could not be mapped to elements on the page. "
                    "To fix this, you can:\n"
                    "1. Check that the target website matches the requirement description\n"
                    "2. Ensure the site is loaded correctly (check the base URL)\n"
                    "3. Re-run the pipeline with a more specific description for the unresolved steps",
                    icon=":material/info:",
                )
            if is_unresolved and saved_path:
                # Extract steps before the skip point AND all steps from previous tests
                source = _read_test_code_from_path(saved_path)
                line_num = skip_lines.get(test.name, 1)
                steps_before = _extract_steps_before_skip(source, test.name, line_num)
                # Also get steps from all previous tests to set up state
                all_previous_steps = _extract_all_steps_before_test(source, test.name)
                # Combine: previous test steps + current test steps before skip
                setup_steps = all_previous_steps + steps_before
                # Display ONLY the current test's steps as context
                if steps_before:
                    st.write("**Steps in this test before the skip point:**")
                    for step in steps_before:
                        st.write(f"  - {step}")
                else:
                    # Fallback: show the full code context so the user can see what the test does
                    code_context = _extract_code_lines_before_skip(source, test.name, line_num)
                    if code_context:
                        st.write("**Test code before the skip point (for reference):**")
                        st.code("\n".join(code_context), language="python")
                # Show the unresolved step explicitly so the user knows what to record
                if unresolved_step:
                    st.write(unresolved_step)
                if all_previous_steps:
                    st.caption("Prior test steps will be replayed automatically to set up page state.")
                if st.button(
                    "Record the missing element",
                    key=f"fix_skip_{test.name}",
                    type="primary",
                    icon=":material/ads_click:",
                ):
                    st.session_state.skip_repair_test_name = test.name
                    st.session_state.skip_repair_line = line_num
                    st.session_state.skip_repair_file = saved_path
                    st.session_state.skip_repair_url = test_url
                    st.session_state.skip_repair_steps = setup_steps
                    st.session_state.skip_repair_step_type = skip_step_types.get(test.name, "")
                    st.session_state.skip_repair_status = "browser_opening"
                    st.rerun()


def _render_skip_repair_panel() -> None:
    """Render the skip repair panel — opens codegen and replaces pytest.skip() with a real action."""
    repair_status = st.session_state.get("skip_repair_status")
    if repair_status is None:
        return

    if repair_status == "waiting":
        _render_skip_repair_waiting()
    elif repair_status == "browser_opening":
        _render_skip_repair_capture()
    elif repair_status in ("patched", "error"):
        _render_skip_repair_result()


def _render_skip_repair_waiting() -> None:
    """Show explanation before opening the browser for skipped test fix."""
    test_name = st.session_state.get("skip_repair_test_name", "unknown")
    target_url = (
        st.session_state.get("skip_repair_url", "")
        or st.session_state.get("starting_url", "")
        or st.session_state.get("last_starting_url", "")
        or _loaded_suite_start_url()
    )
    steps_before = st.session_state.get("skip_repair_steps", [])
    st.subheader("Record the missing element for skipped test", icon=":material/ads_click:")

    st.write(f"**Test:** `{test_name}`")

    if steps_before:
        st.info(
            "The browser will open and automatically execute the prerequisite steps to set up the page state. "
            "Then you can click the element that was missing from the page. "
            "The `pytest.skip()` line will be replaced with that element.\n\n"
            f"**Target URL:** {target_url}\n\n"
            "**Steps to be executed:**",
            icon=":material/info:",
        )
        st.code("\n".join(steps_before), language="python")
    else:
        st.info(
            "The browser will open at the page where this test got stuck. "
            "Click the element that was missing from the page. "
            "The `pytest.skip()` line will be replaced with that element.\n\n"
            f"**Target URL:** {target_url}",
            icon=":material/info:",
        )

    fix_col, cancel_col = st.columns([1, 1])
    with fix_col:
        if st.button("Open browser and pick the element", type="primary", icon=":material/open_in_new:"):
            st.session_state.skip_repair_status = "browser_opening"
            st.rerun()
    with cancel_col:
        if st.button("Cancel", icon=":material/close:"):
            st.session_state.skip_repair_status = None
            st.rerun()


def _render_skip_repair_capture() -> None:
    """Run codegen and capture the locator, then replace pytest.skip() in the test file."""
    raw_target_url = (
        st.session_state.get("skip_repair_url", "")
        or st.session_state.get("starting_url", "")
        or st.session_state.get("last_starting_url", "")
        or _loaded_suite_start_url()
    )
    target_url = normalize_url_path(raw_target_url)
    test_file = st.session_state.get("skip_repair_file", "")
    test_name = st.session_state.get("skip_repair_test_name", "")
    line_number = st.session_state.get("skip_repair_line", 1)
    steps_before = st.session_state.get("skip_repair_steps", [])

    if not target_url:
        st.session_state.skip_repair_status = "error"
        st.session_state.skip_repair_message = (
            "No page URL is recorded for this test yet. Open the suite from Test Generator or add its "
            "starting URL, then try again."
        )
        st.rerun()
    if not test_file or not test_name:
        st.session_state.skip_repair_status = "error"
        st.session_state.skip_repair_message = (
            "This test file is not loaded yet. Load the saved suite again, then try again."
        )
        st.rerun()

    state_file = None
    codegen_url = target_url
    setup_warnings: list[str] = []
    consent_mode = normalize_consent_mode(
        str(st.session_state.get(SETTING_CONSENT_MODE) or load_setting(SETTING_CONSENT_MODE, "") or "")
    )
    if steps_before:
        base_url = st.session_state.get("starting_url", "") or st.session_state.get("last_starting_url", "")
        with st.spinner("Running prerequisite steps to set up page state..."):
            setup_result = _run_setup_script(base_url, target_url, steps_before, consent_mode=consent_mode)
        state_file = setup_result.state_file
        if setup_result.page_url:
            codegen_url = setup_result.page_url
        if not state_file:
            setup_warnings.append(
                "Could not save browser state — the cart may be empty. "
                "You may need to manually add an item to the cart before picking the missing element."
            )
        elif state_file and Path(state_file).exists():
            import os

            state_size = os.path.getsize(state_file)
            if state_size < 100:
                setup_warnings.append(
                    f"Saved state file is very small ({state_size} bytes) — cart state may not have been captured."
                )

    if setup_warnings:
        for warning in setup_warnings:
            st.warning(warning, icon=":material/warning:")

    spinner_text = (
        f"Browser is opening at `{codegen_url}` — "
        "close the browser window after clicking the element you want to use..."
    )
    with st.spinner(spinner_text):
        outcome = run_codegen_session(codegen_url, timeout_seconds=180, state_file=state_file)

    if outcome.status == "cannot_replay":
        st.session_state.skip_repair_status = "error"
        st.session_state.skip_repair_message = f"This step cannot be replayed: {outcome.reason}"
    elif outcome.status == "failed":
        st.session_state.skip_repair_status = "error"
        st.session_state.skip_repair_message = f"Codegen failed: {outcome.reason}"
    elif not outcome.captured or not outcome.locator:
        st.session_state.skip_repair_status = "error"
        st.session_state.skip_repair_message = (
            "No element was captured. The browser may have been closed without a click."
        )
    else:
        replacement = outcome.locator
        step_type = st.session_state.get("skip_repair_step_type", "")
        if not step_type:
            try:
                lines = Path(test_file).read_text(encoding="utf-8").splitlines()
                idx = int(line_number) - 1
                if 0 <= idx < len(lines):
                    step_type = _skip_step_type_from_reason(lines[idx])
            except Exception:
                step_type = ""
        try:
            from src.locator_repair import apply_skip_repair

            result = apply_skip_repair(
                test_file,
                line_number=int(line_number),
                locator=replacement,
                step_type=step_type,
                test_name=test_name,
            )
        except Exception as exc:
            st.session_state.skip_repair_status = "error"
            st.session_state.skip_repair_message = f"Could not apply fix: {exc}"
        else:
            if result.applied:
                if (
                    st.session_state.get("pipeline_results")
                    and not Path(st.session_state.get("pipeline_saved_path", "")).is_dir()
                ):
                    st.session_state.pipeline_results = Path(test_file).read_text(encoding="utf-8")
                st.session_state.skip_repair_revert_file = str(test_file)
                st.session_state.skip_repair_revert_text = result.original_text
                st.session_state.skip_repair_status = "patched"
                st.session_state.skip_repair_message = (
                    f"`pytest.skip()` replaced with `{result.new_line.strip()}` "
                    f"and verified by re-running `{test_name}`.\n\n"
                    "The test passed after the change."
                )
            else:
                st.session_state.skip_repair_status = "error"
                if result.reverted:
                    st.session_state.skip_repair_message = (
                        f"Patch reverted: {result.reason}\nThe test did not pass, so the original file was restored."
                    )
                else:
                    st.session_state.skip_repair_message = f"No change made: {result.reason}"

    st.rerun()


def _run_setup_script(
    base_url: str,
    target_url: str,
    steps: list[str],
    *,
    consent_mode: str = "auto-dismiss",
) -> SetupScriptResult:
    """Run a setup script to execute prerequisite steps, and save the browser state.

    This creates a temporary script that navigates to the base URL, executes the
    given steps (from all previous tests), and saves the context storage state
    (cookies, localStorage) to a temporary JSON file.

    ``consent_mode`` is honored in the generated script: auto-dismiss closes
    consent banners and confirmation modals; leave-as-is leaves them alone.

    Returns:
        SetupScriptResult with the saved state file path and final page URL.
    """
    import os
    import subprocess
    import sys
    import tempfile
    from urllib.parse import urljoin, urlparse

    normalized_base = normalize_url_path(base_url)
    normalized_target = normalize_url_path(target_url)
    mode = normalize_consent_mode(consent_mode)
    auto_dismiss = mode == CONSENT_MODE_AUTO_DISMISS

    def _dismiss_line(indent: str = "        ") -> list[str]:
        return [f"{indent}_dismiss_banners(page)"] if auto_dismiss else []

    state_file = os.path.join(tempfile.gettempdir(), f"repair_state_{os.urandom(4).hex()}.json")
    page_url_file = f"{state_file}.url"

    # Detect if we need cart seeding — when we navigate to a cart/checkout page
    # but no prior steps add items, the cart will be empty.
    _target_path = urlparse(normalized_target).path.rstrip("/")
    _needs_cart_seeding = is_stateful_cart_checkout_path(_target_path)

    if auto_dismiss:
        helper_lines = [
            "def _dismiss_banners(page, timeout=2000):",
            "    '''Best-effort dismissal of cookie/consent banners.'''",
            "    try: page.keyboard.press('Escape'); page.wait_for_timeout(300)",
            "    except Exception: pass",
            "    # Common consent button patterns",
            "    _btn_texts = [",
            "        'Consent', 'Accept', 'Accept All', 'OK', 'Got it',",
            "        'Got It', 'I Agree', 'Agree', 'Allow', 'Allow All',",
            "    ]",
            "    for btn_text in _btn_texts:",
            "        try:",
            "            btn = page.locator(f'button:has-text(\"{btn_text}\")').first",
            "            if btn.count() > 0 and btn.is_visible(timeout=500):",
            "                btn.click(timeout=2000)",
            "                page.wait_for_timeout(500)",
            "                break",
            "        except Exception: continue",
            "    # Remove Google Consent TVM via JS",
            "    try:",
            "        page.evaluate('''",
            "            () => {",
            "                const el = document.querySelector('.fc-consent-root');",
            "                if (el) el.remove();",
            "                const overlay = document.querySelector('.fc-dialog-overlay');",
            "                if (overlay) overlay.remove();",
            "            }''');",
            "        page.wait_for_timeout(300)",
            "    except Exception: pass",
            "",
        ]
    else:
        helper_lines = [
            "def _dismiss_banners(page, timeout=2000):",
            "    '''Consent handling is leave-as-is: leave banners and modals alone.'''",
            "    return None",
            "",
        ]

    script_lines = [
        "from playwright.sync_api import sync_playwright",
        "import re as _re",
        "from urllib.parse import urljoin",
        "",
        *helper_lines,
        "try:",
        "    with sync_playwright() as p:",
        "        browser = p.chromium.launch(headless=True)",
        "        context = browser.new_context()",
        "        page = context.new_page()",
        f"        page.goto({normalized_base!r})",
        "        page.wait_for_timeout(1500)",
        *_dismiss_line(),
    ]

    # Cart-seeding: add an item to the cart before navigating to a cart/checkout page.
    # Without this, the cart page will be empty and "Proceed to checkout" etc. won't exist.
    if _needs_cart_seeding:
        modal_block_lines = [
            (
                "        # Dismiss the confirmation modal / added-to-cart popup"
                if auto_dismiss
                else "        # Leave confirmation modal / overlays as-is"
            ),
            "        if added_to_cart:",
            (
                "            print('[setup] Product added to cart, dismissing modal')"
                if auto_dismiss
                else "            print('[setup] Product added to cart; leaving overlays as-is')"
            ),
            "            page.wait_for_timeout(1000)",
        ]
        if auto_dismiss:
            modal_block_lines.extend(
                [
                    "            # B-015 lesson: scope dismissal to modal containers - a",
                    "            # visible 'Continue Shopping' button on the cart page itself",
                    "            # (saucedemo) must not be clicked here.",
                    "            _modal_sel = \"#cartModal, .modal, [role='dialog'], .modal-content\"",
                    "            continue_btn = page.locator(f\"{_modal_sel} button:has-text('Continue Shopping'), {_modal_sel} .close-modal, {_modal_sel} .modal-footer button\").first",
                    "            if continue_btn.count() > 0 and continue_btn.is_visible(timeout=2000):",
                    "                continue_btn.click()",
                    "                page.wait_for_timeout(1000)",
                    "            else:",
                    "                # Modal might have auto-dismissed or used a different pattern",
                    "                page.wait_for_timeout(1500)",
                ]
            )
        else:
            modal_block_lines.append("            page.wait_for_timeout(500)")
        modal_block_lines.extend(
            [
                "        else:",
                "            print('[setup] WARNING: Could not add any product to cart!')",
            ]
        )

        _product_urls: list[str] = [urljoin(normalized_base, p) for p in ("/products", "/inventory.html")]
        script_lines.extend(
            [
                # Best-effort login for auth-gated demo sites (saucedemo's demo
                # credentials are printed on its own login page).
                "        # Best-effort login for auth-gated demo sites (saucedemo)",
                "        try:",
                "            _user = page.locator('#user-name, input[name=\"username\"]').first",
                "            if _user.count() > 0 and _user.is_visible(timeout=500):",
                "                page.locator('#user-name').fill('standard_user')",
                "                page.locator('#password').fill('secret_sauce')",
                "                page.locator('#login-button').first.click()",
                "                page.wait_for_load_state('networkidle')",
                "                page.wait_for_timeout(1000)",
                "        except Exception:",
                "            pass",
                "        # Prefer a product route that actually exists (site-agnostic)",
                f"        _product_urls = {_product_urls!r}",
                "        _products_url = _product_urls[0]",
                "        for _cand in _product_urls[1:]:",
                "            try:",
                "                _r = page.request.get(_cand)",
                "                if _r.status < 400:",
                "                    _products_url = _cand",
                "                    break",
                "            except Exception:",
                "                continue",
                "        print(f'[setup] Cart seeding: navigating to {_products_url}')",
                "        page.goto(_products_url)",
                "        page.wait_for_load_state('networkidle')",
                "        page.wait_for_timeout(1000)",
                *_dismiss_line(),
                "        page.wait_for_timeout(500)",
                # Try two strategies: (A) hover to reveal overlay Add-to-cart, (B) click into product detail
                "        added_to_cart = False",
                "        # Strategy A: hover over a product card to reveal the overlay Add to cart button",
                "        _card_sel = '.product-image-wrapper, .single-products, .productinfo, .product-overlay'",
                "        product_cards = page.locator(_card_sel)",
                "        print(f'[setup] Found {product_cards.count()} product cards')",
                "        for i in range(min(product_cards.count(), 4)):",
                "            try:",
                "                card = product_cards.nth(i)",
                "                if not card.is_visible(timeout=500):",
                "                    continue",
                "                card.hover()",
                "                page.wait_for_timeout(800)",
                "                # Try multiple selector patterns for Add to cart",
                '                _add_sel = \'a:has-text("Add to cart"), button:has-text("Add to cart"), a.add-to-cart, .overlay-content a\'',
                "                add_btn = card.locator(_add_sel).first",
                "                if add_btn.count() > 0 and add_btn.is_visible(timeout=500):",
                "                    print(f'[setup] Clicking Add to cart via hover on card {i}')",
                "                    add_btn.click(force=True)",
                "                    page.wait_for_timeout(1500)",
                "                    added_to_cart = True",
                "                    break",
                "            except Exception as e:",
                "                print(f'[setup] Strategy A card {i} failed: {{e}}')",
                "                continue",
                "        # Strategy B: fallback — click first product link, then Add to cart on detail page",
                "        if not added_to_cart:",
                "            print('[setup] Strategy A failed, trying Strategy B')",
                "            product_link = page.locator(\"a[href*='/product_details/']\").first",
                "            if product_link.count() > 0:",
                "                product_link.click()",
                "                page.wait_for_load_state('networkidle')",
                "                page.wait_for_timeout(1000)",
                *_dismiss_line("                "),
                "                page.wait_for_timeout(500)",
                '                add_btn = page.locator(\'button:has-text("Add to cart"), a:has-text("Add to cart")\').first',
                "                if add_btn.count() > 0 and add_btn.is_visible(timeout=1000):",
                "                    print('[setup] Clicking Add to cart on product detail page')",
                "                    add_btn.click()",
                "                    page.wait_for_timeout(1500)",
                "                    added_to_cart = True",
                "        # Strategy C: direct Add-to-cart on the inventory grid (saucedemo-style)",
                "        if not added_to_cart:",
                '            _direct_btn = page.locator(\'button:has-text("Add to cart"), [data-test^="add-to-cart"], .btn_inventory\').first',
                "            if _direct_btn.count() > 0 and _direct_btn.is_visible(timeout=1000):",
                "                print('[setup] Strategy C: clicking direct Add to cart')",
                "                _direct_btn.click()",
                "                page.wait_for_timeout(1500)",
                "                added_to_cart = True",
                *modal_block_lines,
                "        # Navigate to the TARGET page (view_cart/checkout) to verify cart has items",
                "        # and to establish the correct page context for codegen.",
                f'        print("[setup] Navigating to target: {normalized_target!r}")',
                f"        page.goto({normalized_target!r})",
                "        page.wait_for_load_state('networkidle')",
                "        page.wait_for_timeout(1500)",
                *_dismiss_line(),
                "        page.wait_for_timeout(500)",
                "        # Verify cart is not empty — log a warning if it appears empty",
                "        _empty_cart_el = page.locator('#empty_cart, .cart_empty, [id*=\"empty\"]').first",
                "        if _empty_cart_el.count() > 0 and _empty_cart_el.is_visible(timeout=1000):",
                "            print('[setup] WARNING: Cart appears to be empty — Proceed to checkout may not be visible')",
                "        else:",
                "            print('[setup] Cart has items — ready for checkout')",
                "        # Now navigate BACK to base URL so replay steps have a clean starting point",
                f'        print("[setup] Returning to base URL for step replay: {normalized_base!r}")',
                f"        page.goto({normalized_base!r})",
                "        page.wait_for_timeout(1000)",
                *_dismiss_line(),
                "        page.wait_for_timeout(500)",
            ]
        )

    for step in steps:
        # Short wait between replay steps for page stability
        script_lines.append("        page.wait_for_timeout(300)")
        translated = translate_setup_step_to_python(step)
        if translated:
            if not auto_dismiss:
                translated = [line for line in translated if "_dismiss_banners(" not in line]
            if translated:
                script_lines.extend(translated)
            continue

        label_match = re.search(r"label=['\"]([^'\"]+)['\"]", step)
        if label_match:
            label = label_match.group(1).replace("'", "\\'")
            script_lines.append(f"        try: page.get_by_text('{label}').first.click(timeout=3000)")
            script_lines.append(
                f"        except Exception as _e: print(f'[setup] WARNING: label click \"{label}\" failed: {{_e}}')"
            )
            continue

        # Unrecognised step patterns — log and skip rather than silently ignoring
        if step and not step.startswith(("def ", "import ", "from ", "@", "#", "class ")):
            script_lines.append(f"        print(f'[setup] WARNING: skipping unrecognised step: {step[:120]}')")

    if not steps and normalized_target and normalized_target != normalized_base:
        script_lines.append(f"        page.goto({normalized_target!r})")
        script_lines.append("        page.wait_for_timeout(1000)")

    # Ensure we end on the target URL by navigating to it after all replay steps.
    # This guarantees the codegen session opens on the correct page with state intact.
    if steps:
        script_lines.extend(
            [
                f'        print("[setup] All steps replayed. Navigating to target: {normalized_target!r}")',
                f"        page.goto({normalized_target!r})",
                "        page.wait_for_load_state('networkidle')",
                "        page.wait_for_timeout(1500)",
                *_dismiss_line(),
                "        page.wait_for_timeout(500)",
            ]
        )

    script_lines.extend(
        [
            "        page.wait_for_timeout(1000)",
            "        print(f'[setup] Saving page URL: {page.url}')",
            f"        open(r'{page_url_file}', 'w', encoding='utf-8').write(page.url)",
            f"        print('[setup] Saving storage state to: {state_file}')",
            f"        context.storage_state(path=r'{state_file}')",
            "        print('[setup] Storage state saved, closing browser')",
            "        browser.close()",
            "except Exception as e:",
            "    import traceback",
            "    print(f'[setup] ERROR: {e}')",
            "    traceback.print_exc()",
        ]
    )

    script_content = "\n".join(script_lines)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(script_content)
        temp_path = f.name

    try:
        result = subprocess.run(
            [sys.executable, temp_path],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode != 0 or result.stderr.strip():
            import logging

            _log = logging.getLogger(__name__)
            _log.warning("Setup script errors: rc=%s stderr=%s", result.returncode, result.stderr.strip()[:500])
        page_url = None
        if os.path.exists(page_url_file):
            page_url = Path(page_url_file).read_text(encoding="utf-8").strip()
            try:
                os.unlink(page_url_file)
            except OSError:
                pass
        if os.path.exists(state_file):
            return SetupScriptResult(state_file=state_file, page_url=page_url)
        return SetupScriptResult(state_file=None, page_url=page_url)
    except Exception:
        return SetupScriptResult(state_file=None, page_url=None)
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass


def _render_skip_repair_result() -> None:
    """Show the skip repair result."""
    st.subheader("Missing element result", icon=":material/ads_click:")

    message = st.session_state.get("skip_repair_message", "")
    status = st.session_state.get("skip_repair_status")

    if status == "patched":
        st.success(message, icon=":material/check_circle:")
        re_run_col, reset_col = st.columns([1, 1])
        with re_run_col:
            if st.button("Run Generated Tests", type="primary", icon=":material/play_arrow:"):
                st.session_state.skip_repair_status = None
                _handle_run_tests()
        with reset_col:
            if st.button("Done", icon=":material/done:"):
                st.session_state.skip_repair_status = None
                st.rerun()
        revert_file = st.session_state.get("skip_repair_revert_file")
        revert_text = st.session_state.get("skip_repair_revert_text")
        if revert_file and revert_text is not None:
            if st.button("Revert fix", icon=":material/undo:"):
                try:
                    Path(revert_file).write_text(revert_text, encoding="utf-8")
                    if (
                        st.session_state.get("pipeline_results")
                        and not Path(st.session_state.get("pipeline_saved_path", "")).is_dir()
                    ):
                        st.session_state.pipeline_results = revert_text
                    st.session_state.skip_repair_status = None
                    st.session_state.skip_repair_message = None
                    st.session_state.skip_repair_revert_file = None
                    st.session_state.skip_repair_revert_text = None
                except OSError as exc:
                    st.session_state.skip_repair_message = f"Could not revert: {exc}"
                st.rerun()
    else:
        st.error(message, icon=":material/error:")
        if st.button("Done", icon=":material/done:"):
            st.session_state.skip_repair_status = None
            st.rerun()


class RunResultsDisplay:
    """Renders the test run results with failure classification and repair buttons."""

    _STATUS_LABELS = {
        "passed": "Passed",
        "failed": "Failed",
        "skipped": "Skipped",
        "error": "Error",
        "partial_pass": "Partial pass",
    }

    @classmethod
    def _status_label(cls, status: str) -> str:
        return cls._STATUS_LABELS.get(status, status.replace("_", " ").title())

    @staticmethod
    def render(run_result: RunResult) -> None:
        """Display run metrics, coverage, results table with repair buttons, and downloads."""
        command = st.session_state.get("pipeline_run_command")
        if command:
            with st.expander("Pytest command", icon=":material/terminal:", expanded=False):
                st.code(command, language="text", wrap_lines=True)

        if run_result.errors > 0:
            st.error(
                "Pytest hit a collection or import error before the generated tests could run.",
                icon=":material/error:",
            )

        with st.grid("auto", min_column_width=130, gap="small"):
            st.metric("Total", run_result.total, border=True)
            st.metric("Passed", run_result.passed, border=True)
            st.metric("Failed", run_result.failed, border=True)
            st.metric("Skipped", run_result.skipped, border=True)
            st.metric("Errors", run_result.errors, border=True)

        if run_result.total == 0 and not run_result.results:
            st.info(
                "No tests ran. Check the generated suite and run it again.",
                icon=":material/info:",
            )

        # ── Test run results table (one row per test) ──
        if run_result.results:
            st.subheader("Test results", icon=":material/science:")

            # Parse condition_ref mapping from generated test source
            saved_path = st.session_state.get("pipeline_saved_path", "")
            condition_refs: dict[str, str] = {}
            if saved_path:
                try:
                    source = _read_test_code_from_path(saved_path)
                    condition_refs = _parse_condition_refs_from_source(source)
                except Exception:
                    pass

            test_rows: list[dict[str, str]] = []
            for tr in run_result.results:
                runtime = f"{tr.duration:.2f}s" if tr.duration > 0 else "—"
                ref = condition_refs.get(tr.name, "")
                test_rows.append(
                    {
                        "Status": RunResultsDisplay._status_label(tr.status),
                        "Ref": ref,
                        "Test": tr.name,
                        "Runtime": runtime,
                    }
                )
            st.dataframe(
                test_rows,
                width="stretch",
                hide_index=True,
                alt="Test run results",
                column_config={
                    "Status": st.column_config.TextColumn("Status", width="small"),
                    "Ref": st.column_config.TextColumn("Ref", width="small"),
                    "Test": st.column_config.TextColumn("Test", width="large"),
                    "Runtime": st.column_config.TextColumn("Runtime", width="small"),
                },
            )

        # Failed tests repair section
        _render_failed_tests_repair(run_result.results, run_result)

        # Repair panel (shown after user clicks repair button)
        _render_repair_panel()

        # Skipped tests info section
        _render_skipped_tests_info(run_result.results)

        # Skip repair panel (shown after user clicks capture locator for skipped test)
        _render_skip_repair_panel()

        # ── Coverage traceability table (requirement → tests mapping) ──
        criteria_lines = [line.strip() for line in st.session_state.pipeline_criteria.splitlines() if line.strip()]
        generated_code = _get_generated_code_for_coverage()
        coverage_analysis = build_coverage_analysis(criteria_lines, generated_code)
        coverage_rows = build_coverage_display_rows(coverage_analysis["requirements"], run_result.results)
        if coverage_rows:
            st.subheader("Coverage traceability", icon=":material/table_chart:")
            coverage_dicts: list[dict[str, str]] = []
            for row in coverage_rows:
                row_id = row.id_cell.partition(" ")[2] or row.id_cell
                coverage_dicts.append(
                    {
                        "ID": row_id,
                        "Requirement": row.requirement,
                        "Coverage": row.status.title(),
                        "Tests": row.tests,
                    }
                )
            st.dataframe(
                coverage_dicts,
                width="stretch",
                hide_index=True,
                alt="Requirement coverage traceability",
                column_config={
                    "ID": st.column_config.TextColumn("ID", width="small"),
                    "Requirement": st.column_config.TextColumn("Requirement", width="large"),
                    "Coverage": st.column_config.TextColumn("Coverage", width="small"),
                    "Tests": st.column_config.TextColumn("Tests", width="medium"),
                },
            )

        # Pytest output
        if st.session_state.get("pipeline_run_output"):
            with st.expander(
                "Pytest output",
                icon=":material/terminal:",
                expanded=False,
            ):
                st.code(st.session_state.pipeline_run_output, language="text")

        # Download buttons
        from src.ui.ui_downloads import RenderDownloads

        RenderDownloads.render()


def _self_heal_toast(report: HealingReport) -> tuple[str, str]:
    """One honest toast line for a self-heal result (t-2243)."""
    if report.run_error:
        return f"Self-heal did not complete: {report.run_error}", ":material/error:"
    if report.total_failures == 0:
        return "All tests already pass - nothing to heal!", ":material/check_circle:"
    if report.fixed > 0:
        message = f"Fixed {report.fixed}/{report.total_failures} failures"
        if report.reverted:
            message += f"; {report.reverted} reverted"
        if report.remaining:
            message += f"; {report.remaining} still failing"
        return message, ":material/healing:"
    if report.reverted > 0:
        return (
            f"No fix kept: {report.reverted} patch(es) reverted; {report.remaining} still failing",
            ":material/warning:",
        )
    return f"Could not auto-fix {report.total_failures} failure(s)", ":material/warning:"


def _render_self_healing_results(report: HealingReport) -> None:
    """Render the self-healing report - what was fixed, reverted and remains."""
    st.subheader("Self-healing results", icon=":material/healing:")

    with st.grid("auto", min_column_width=110, gap="small"):
        st.metric("Failures", report.total_failures, border=True)
        st.metric("Fixed", report.fixed, delta=f"+{report.fixed}" if report.fixed > 0 else None, border=True)
        st.metric("Reverted", report.reverted, border=True)
        st.metric(
            "Remaining",
            report.remaining,
            delta=f"-{report.remaining}" if report.remaining > 0 else "0",
            delta_color="inverse",
            border=True,
        )
        st.metric("Iterations", report.iterations, border=True)

    if report.run_error:
        st.error(report.run_error, icon=":material/error:")
        if st.button("Clear", key="heal_clear_error", icon=":material/cleaning_services:"):
            st.session_state.self_healing_report = None
            st.rerun()
        return

    if report.unfixable > 0:
        st.caption(f"{report.unfixable} failure(s) could not be automatically fixed.")
    if report.reverted > 0:
        st.caption(f"{report.reverted} patch(es) reverted because verification did not pass.")
    if report.learned > 0:
        st.caption(f"{report.learned} corrected element(s) saved for next time.")

    if report.patches:
        st.write("**Applied patches**")
        for p in report.patches:
            with st.expander(f"{p.test_name} — {p.strategy}", icon=":material/build:"):
                st.caption(f"**Diagnosis:** {p.diagnosis}")
                st.code(f"- {p.old_text}\n+ {p.new_text}", language="diff")

    if report.total_failures == 0:
        st.success("All tests pass — no failures to heal.", icon=":material/check_circle:")
        if st.button("Clear", key="heal_clear_zero", icon=":material/cleaning_services:"):
            st.session_state.self_healing_report = None
            st.rerun()
    elif report.all_fixed:
        st.success("All failures fixed! Re-run tests to verify.", icon=":material/check_circle:")
        if st.button("Re-run tests now", key="heal_rerun", icon=":material/refresh:"):
            _handle_run_tests()
            st.rerun()
    elif report.remaining > 0:
        st.warning(
            f"{report.fixed} fixed, {report.remaining} test(s) still failing, "
            f"{report.reverted} reverted. Re-run tests to see current state, then use "
            "'Fix the missing element' for any remaining missing elements.",
            icon=":material/warning:",
        )
        col1, col2 = st.columns(2)
        with col1:
            if st.button("Re-run tests", key="heal_rerun_remaining", type="primary", icon=":material/refresh:"):
                _handle_run_tests()
                st.rerun()
        with col2:
            if st.button("Clear healing results", key="heal_clear", icon=":material/cleaning_services:"):
                st.session_state.self_healing_report = None
                st.rerun()


# j-0248: the picker and the sidecar read live in ``src.locator_repair`` so the
# CLI repair surface and this one cannot drift apart. Re-exported under the name
# this module (and its tests) already use.
_pick_repair_step = pick_repair_step


def _failure_context(
    saved_path: str,
    test_name: str,
    run_result: RunResult | None,
) -> tuple[str, str, int | None, str]:
    """Best-effort failure context for the repair flow (B-041).

    Returns (step_label, page_url, line_number, step_type):
    - step_label: the label of the failed step from the evidence sidecar
    - page_url:   the URL of that step (so the repair browser opens there,
                  not at the starting URL)
    - line_number: the failing source line from the pytest raw output
      (``test_x.py:NN: in test_name``) so the patch lands on the right line
      instead of line 1 (where ``apply_patch``'s search window missed it).
    - step_type:  the step's own type (``click`` / ``fill`` / ...). j-0248:
                  a hand fix is learned with the action the step really used,
                  so the lesson answers the same kind of placeholder next time.
    """
    line_no: int | None = None
    step_label, page_url, step_type = repair_step_context(saved_path, test_name)

    if run_result and run_result.raw_output:
        match = re.search(
            rf"(\S+\.py):(\d+): in {re.escape(test_name)}(?:\[[^\]]+\])?",
            run_result.raw_output,
        )
        if match:
            line_no = int(match.group(2))

    return step_label, page_url, line_no, step_type


def _render_failed_tests_repair(results: list[TestResult], run_result: RunResult | None = None) -> None:
    """Render repair buttons for failed tests with locator issues.

    Also shows failure details for tests that failed for non-locator reasons
    (assertion failures, timeouts, etc.) so the user can see what went wrong.
    Shows the last completed step before failure to help pinpoint the failure point.
    """
    failed = [r for r in results if r.status == "failed"]
    if not failed:
        return

    st.subheader("Failed tests", icon=":material/error:")

    # Parse test source for step extraction
    saved_path = st.session_state.get("pipeline_saved_path", "")

    # Self-healing button — runs automated repair on all failed tests
    if saved_path and st.button(
        "Self-heal failed tests",
        type="secondary",
        icon=":material/healing:",
        help="Automatically analyze and fix failures using AI",
    ):
        with st.spinner("Running tests to identify failures..."):
            try:
                status_container = st.empty()

                def _update_status(msg: str) -> None:
                    status_container.caption(msg)

                runner = SelfHealingRunner(max_iterations=3)
                report = runner.heal(saved_path, on_progress=_update_status)
                st.session_state.self_healing_report = report
                message, icon = _self_heal_toast(report)
                st.toast(message, icon=icon)
            except Exception as e:
                st.error(f"Self-healing failed: {e}", icon=":material/error:")
                st.session_state.self_healing_report = None
        st.rerun()

    # Show healing results if available
    healing_report: HealingReport | None = st.session_state.get("self_healing_report")
    if healing_report is not None:
        _render_self_healing_results(healing_report)

    test_source = ""
    if saved_path:
        try:
            test_source = _read_test_code_from_path(saved_path)
        except Exception:
            pass

    for result in failed:
        detail = classify_failure(result.error_message) if result.error_message else None
        has_locator_repair = detail is not None and detail.raw_locator

        # Extract error from multiple sources
        error_preview = ""
        full_error = result.error_message or ""
        if not full_error and run_result:
            full_error = _extract_error_from_raw_output(run_result.raw_output, result.name)

        if full_error:
            lines = full_error.strip().split("\n")
            for line in lines:
                stripped = line.strip()
                if stripped and not stripped.startswith("File ") and not stripped.startswith("E   "):
                    error_preview = stripped[:300]
                    break
            if not error_preview and lines:
                error_preview = lines[-1].strip()[:300]
            error_preview = re.sub(r"^E\s+", "", error_preview).strip()
            error_preview = humanize_error(error_preview)

        # Extract the last completed step before the failure
        last_steps = _extract_last_steps_before_failure(test_source, result.name)

        with st.container(border=True):
            st.write(f"**{result.name}**")
            if result.duration > 0:
                st.caption(f"Runtime: {result.duration:.2f}s")

            if error_preview:
                st.error(error_preview, icon=":material/error:")
            else:
                st.warning(
                    "No error details captured. Check the Pytest output section below for the full traceback.",
                    icon=":material/warning:",
                )

            # Show completed steps before failure
            if last_steps:
                st.write("**Steps completed before failure**")
                for step in last_steps:
                    st.write(f"- {step}")
                st.info(
                    "The test failed AFTER completing these steps. "
                    "Investigate the next expected action — common causes include: "
                    "element not found (wrong page state after navigation), "
                    "timeout waiting for element, or assertion on incorrect element.",
                    icon=":material/info:",
                )

            if full_error:
                with st.expander("Full error output", icon=":material/terminal:"):
                    st.code(full_error, language="text")

            if has_locator_repair and detail is not None:
                locator_col, action_col = st.columns([2, 1], vertical_alignment="bottom")
                with locator_col:
                    st.write(f"**Missing element:** `{detail.raw_locator}`")
                with action_col:
                    if st.button(
                        "Fix the missing element",
                        key=f"repair_{result.name}",
                        type="primary",
                        icon=":material/build:",
                    ):
                        st.session_state.repair_target = detail
                        st.session_state.repair_status = "waiting"
                        st.session_state.repair_test_name = result.name
                        st.session_state.repair_test_file = result.file_path
                        st.session_state.repair_revert_file = None
                        st.session_state.repair_revert_text = None
                        # B-041: the classifier never fills in failure_url /
                        # line_number (both stay None), so the repair browser
                        # used to open at the starting URL and the patch search
                        # window missed the failing line. Capture the context
                        # from the evidence sidecar + pytest output here.
                        step_label, step_url, line_no, step_type = _failure_context(saved_path, result.name, run_result)
                        st.session_state.repair_step_label = step_label
                        st.session_state.repair_step_type = step_type
                        st.session_state.repair_failure_url = step_url
                        st.session_state.repair_line_number = line_no
                        if step_url:
                            detail.failure_url = step_url
                        if line_no:
                            detail.line_number = line_no
                        st.rerun()


def _render_repair_panel() -> None:
    """Render the locator repair panel when in repair mode."""
    repair_status = st.session_state.get("repair_status")

    if repair_status == "waiting":
        _render_repair_waiting_panel()
    elif repair_status == "browser_requested":
        _render_repair_browser_session()
    elif repair_status in ("patched", "error", "reverted"):
        _render_repair_result_panel()


def _render_repair_waiting_panel() -> None:
    """Show the 'waiting' repair panel with explanation and action buttons."""
    detail = st.session_state.get("repair_target")
    test_file = st.session_state.get("repair_test_file", "unknown")
    test_name = st.session_state.get("repair_test_name", "unknown")
    step_label = st.session_state.get("repair_step_label", "")
    failure_url = st.session_state.get("repair_failure_url", "")

    st.subheader("Fix the missing element", icon=":material/build:")

    locator_label = detail.raw_locator if detail and detail.raw_locator else "unknown"
    # B-041: show which test + which step is being repaired (previously the
    # panel only showed the locator + file, so the user had no idea where in
    # the test they were).
    file_name = Path(str(test_file)).name or "unknown"
    st.write(f"**Test:** `{test_name}`")
    st.write(f"**Missing element:** `{locator_label}`")
    if step_label:
        st.write(f"**Failed step:** `{step_label}`")
    st.write(f"**Test file:** `{file_name}` (in this suite)")
    st.write(f"**Error:** {_plain_repair_error(detail.error_message if detail else '')}")
    if failure_url:
        st.info(
            f"The browser will open at the page where this step got stuck: `{failure_url}`",
            icon=":material/info:",
        )
    else:
        st.info(
            "The browser will open at the test's starting page. Click the element you want TanCat to use instead. "
            "The test file will be updated automatically.",
            icon=":material/info:",
        )

    fix_col, cancel_col = st.columns([1, 1])
    with fix_col:
        if st.button("Open browser and pick the element", type="primary", icon=":material/open_in_new:"):
            st.session_state.repair_status = "browser_requested"
            st.rerun()
    with cancel_col:
        if st.button("Cancel", icon=":material/close:"):
            st.session_state.repair_status = None
            st.session_state.repair_target = None
            st.rerun()


def _render_repair_browser_session() -> None:
    """Run the headed browser codegen session and apply the patch."""
    from src.locator_repair import apply_fix_from_codegen

    detail = st.session_state.get("repair_target")
    base_url = st.session_state.get("starting_url", "") or st.session_state.get("last_starting_url", "")
    # B-041: prefer the failing step's page URL (captured from the evidence
    # sidecar when Fix Locator was clicked) over the starting URL, so the
    # codegen browser opens where the test actually got stuck.
    failure_url = st.session_state.get("repair_failure_url") or (detail.failure_url if detail else "") or base_url

    if not failure_url:
        st.session_state.repair_status = "error"
        st.session_state.repair_message = "No URL available for browser session."
        st.rerun()

    with st.spinner(f"Browser is opening at `{failure_url}` — click the element you want to use..."):
        outcome = run_codegen_session(failure_url, timeout_seconds=120)

    if outcome.status == "cannot_replay":
        st.session_state.repair_status = "error"
        st.session_state.repair_message = f"This step cannot be replayed: {outcome.reason}"
    elif outcome.status == "failed":
        st.session_state.repair_status = "error"
        st.session_state.repair_message = f"Codegen failed: {outcome.reason}"
    elif not outcome.captured or not outcome.locator:
        st.session_state.repair_status = "error"
        st.session_state.repair_message = "No element was captured. The browser may have been closed without a click."
    else:
        replacement = outcome.locator
        # B-041: use the real failing line when known so apply_patch's search
        # window (line_number ± ~10) actually contains the failing locator.
        # Previously line_number was always 1 (classifier never set it), so the
        # window missed the call and patches silently failed.
        line_number = st.session_state.get("repair_line_number") or (detail.line_number if detail else None) or 1
        # j-0248 / t-2243: apply the human's choice, verify it by re-running
        # the failed test, and teach the library only when the test passes.
        result = apply_fix_from_codegen(
            outcome,
            original_locator=detail.raw_locator if detail and detail.raw_locator else "",
            line_number=line_number,
            test_file=st.session_state.get("repair_test_file", st.session_state.get("pipeline_saved_path", "")),
            step_label=st.session_state.get("repair_step_label", ""),
            step_type=st.session_state.get("repair_step_type", ""),
            page_url=failure_url,
            test_name=st.session_state.get("repair_test_name", ""),
        )
        if result.applied and result.patch is not None:
            if (
                st.session_state.get("pipeline_results")
                and not Path(st.session_state.get("pipeline_saved_path", "")).is_dir()
            ):
                st.session_state.pipeline_results = Path(result.patch.test_file).read_text(encoding="utf-8")

            learned = result.learned or {}
            if learned.get("inserted") or learned.get("exists"):
                learned_line = (
                    f"Learned for this site only - the next run on `{failure_url}` can use it.\n"
                    if learned.get("inserted")
                    else "Already known for this site - reinforced.\n"
                )
            else:
                learned_line = f"Learning skipped: {learned.get('reason', 'unknown reason')}\n"

            st.session_state.repair_revert_file = str(result.patch.test_file)
            st.session_state.repair_revert_text = result.original_text
            st.session_state.repair_status = "patched"
            st.session_state.repair_message = (
                f"Element updated: `{replacement}`\n"
                f"Changed line(s) in `{Path(str(result.patch.test_file)).name}`\n"
                f"Verified by re-running `{st.session_state.get('repair_test_name', 'the test')}` - the test passed.\n"
                f"{learned_line}"
            )
        else:
            st.session_state.repair_revert_file = None
            st.session_state.repair_revert_text = None
            st.session_state.repair_status = "error"
            if result.reverted:
                st.session_state.repair_message = (
                    f"Patch reverted: {result.reason}\nThe test did not pass, so the original file was restored."
                )
            else:
                st.session_state.repair_message = f"Could not patch: {result.reason}"

    st.rerun()


def _render_repair_result_panel() -> None:
    """Show the repair result (success or error) with actions."""
    st.subheader("Fix the missing element result", icon=":material/build:")

    message = st.session_state.get("repair_message", "")
    status = st.session_state.get("repair_status")

    if status == "patched":
        st.success(message, icon=":material/check_circle:")
    elif status == "reverted":
        st.info(message, icon=":material/undo:")
    else:
        st.error(message, icon=":material/error:")

    # Show updated test code if patched
    if status == "patched":
        test_file = st.session_state.get("repair_test_file", "")
        if test_file and Path(test_file).exists():
            with st.expander("Updated test file", icon=":material/code:", expanded=True):
                st.code(Path(test_file).read_text(encoding="utf-8"), language="python")

    re_run_col, reset_col = st.columns([1, 1])
    with re_run_col:
        if st.button(
            "Run Generated Tests",
            disabled=(status != "patched"),
            type="primary",
            icon=":material/play_arrow:",
        ):
            st.session_state.repair_status = None
            st.session_state.repair_target = None
            _handle_run_tests()
    with reset_col:
        if status == "patched" and st.session_state.get("repair_revert_text") is not None:
            if st.button("Revert fix", icon=":material/undo:"):
                revert_file = st.session_state.get("repair_revert_file", "")
                revert_text = st.session_state.get("repair_revert_text", "")
                try:
                    if revert_file:
                        Path(revert_file).write_text(revert_text, encoding="utf-8")
                        if (
                            st.session_state.get("pipeline_results")
                            and not Path(st.session_state.get("pipeline_saved_path", "")).is_dir()
                        ):
                            st.session_state.pipeline_results = revert_text
                    st.session_state.repair_status = "reverted"
                    st.session_state.repair_message = "Fix reverted - original test file restored."
                    st.session_state.repair_revert_file = None
                    st.session_state.repair_revert_text = None
                except OSError as exc:
                    st.session_state.repair_status = "error"
                    st.session_state.repair_message = f"Could not revert: {exc}"
                st.rerun()
        if st.button("Done", icon=":material/done:"):
            st.session_state.repair_status = None
            st.session_state.repair_target = None
            st.session_state.repair_message = None
            st.session_state.repair_revert_file = None
            st.session_state.repair_revert_text = None
            st.rerun()
