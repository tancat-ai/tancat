"""Self-healing reflection loop — automated test repair after failures.

Phase 2 of the ML Engineering roadmap. Runs failed tests, feeds errors
to an LLM reviewer, applies suggested patches, and re-runs until tests
pass or max iterations are exhausted.

Design:
  - Classifier routes failures to repair strategies
  - LLM reviewer suggests concrete code patches
  - Patches are applied surgically (single-line replacement)
  - Loop tracks what was fixed vs. what remains
"""

from __future__ import annotations

import glob
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.failure_classifier import FailureCategory, FailureDetail, classify_failure
from src.llm_client import LLMClient
from src.pytest_output_parser import RunResult, TestResult, parse_pytest_output

logger = logging.getLogger(__name__)

# t-0929 (owner's decision, 2026-10-25): no healing pass may change an
# expectation. A failed expectation is a capture defect to expose, not a code
# defect to rewrite. This is enforced at the pre-screen, before any LLM call.
_EXPECTATION_FAILURE_CATEGORIES: frozenset[FailureCategory] = frozenset({FailureCategory.ASSERTION_FAILURE})


def _is_expectation_failure(detail: FailureDetail) -> bool:
    """True when the failure is a failed expectation the healer must not touch."""
    return detail.category in _EXPECTATION_FAILURE_CATEGORIES


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass
class AppliedPatch:
    """Record of a single code change applied during healing."""

    test_name: str
    line_number: int
    old_text: str
    new_text: str
    diagnosis: str
    strategy: str  # "replace_locator" | "add_navigation" | "add_wait" | "skip_test"


@dataclass
class HealingReport:
    """Result of a self-healing run."""

    total_failures: int = 0
    fixed: int = 0
    remaining: int = 0
    unfixable: int = 0
    iterations: int = 0
    patches: list[AppliedPatch] = field(default_factory=list)
    final_results: list[TestResult] = field(default_factory=list)
    # Locator corrections written back to the RAG store (AI-035 self-healing
    # write-back). Never breaks healing if learning fails.
    learned: int = 0
    # Failures that are locator-type but couldn't be auto-fixed — candidates
    # for interactive repair (opens browser, user clicks correct element).
    interactive_repair_candidates: list[dict[str, Any]] = field(default_factory=list)
    # Per-test attempt history: test_name -> list of {strategy, old_text, new_text,
    # outcome} records. Drives the reflection loop so the LLM knows what was tried.
    attempt_history: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    # Total LLM calls made (for cost monitoring across iterations).
    total_llm_calls: int = 0
    # Set when the self-heal test run produced no results (timeout or
    # collection failure) — distinct from "all tests passed".
    run_error: str = ""

    @property
    def all_fixed(self) -> bool:
        return self.remaining == 0 and self.total_failures > 0


# ---------------------------------------------------------------------------
# Reviewer prompt
# ---------------------------------------------------------------------------

REVIEWER_SYSTEM_PROMPT = """You are an expert test automation engineer. Your job is to analyze
a failing Playwright test and suggest a specific code fix.

You will receive:
1. The test function source code
2. The exact error message from pytest
3. Scraped page elements (selectors, text, roles) from the page where it failed
4. Optionally: PREVIOUS FIX ATTEMPTS — what was already tried and why it failed

Output ONLY a valid JSON object with these fields:
{
  "fixable": true or false,
  "diagnosis": "brief explanation of what went wrong",
  "strategy": "replace_locator" | "add_navigation" | "add_wait" | "skip_test",
  "old_line": "the exact line to replace (copy-pasted from the source code)",
  "new_line": "the replacement line",
  "confidence": 0.0 to 1.0
}

RULES:
- "replace_locator": the locator string is wrong or ambiguous. Replace it with a
  more specific one from the scraped elements. Use data-test, id, or aria-label
  selectors over generic class/text selectors.
- "add_navigation": the test navigated to the wrong URL or needs a page.goto()
  before this step. Insert a navigation line BEFORE the failing line.
- "add_wait": the test needs a wait for an element or page state. Use
  page.wait_for_selector() or page.wait_for_load_state().
- "skip_test": the failure cannot be fixed automatically (logic error, missing
  prerequisite state, site issue). The test should be skipped.
- Set "fixable": false only for truly unfixable failures (logic errors, site down).
- For locator replacements, prefer selectors with data-test, id, or aria-label.
- Do NOT change the test logic — only fix the technical issue.
- old_line must match the source code exactly (character-for-character).
- If confidence < 0.5, set "fixable": false.

REFLECTION RULES (when PREVIOUS FIX ATTEMPTS are provided):
- Do NOT repeat a strategy that already failed. If replace_locator failed, try
  add_wait or a different selector approach.
- If the same locator keeps timing out, the element may not exist on this page —
  consider add_navigation to ensure the test is on the correct page first.
- If two different locator replacements both failed, the real issue may be page
  load timing — try add_wait (page.wait_for_load_state or wait_for_selector).
- Mention in your diagnosis WHY the previous attempt failed and how your new
  approach differs."""


# ---------------------------------------------------------------------------
# Scrape manifest loading (B-068)
# ---------------------------------------------------------------------------


def _normalize_url(url: str) -> str:
    """Normalise a URL for scraped-page lookup.

    Strips the fragment (``#pricing`` variants are the same DOM), the query
    string, and trailing slashes, so ``http://x:8080/`` matches
    ``http://x:8080`` and ``http://x:8080/#pricing``.
    """
    return url.split("#", 1)[0].split("?", 1)[0].rstrip("/")


def load_scraped_manifest(package_dir: str | Path) -> dict[str, list[dict[str, Any]]]:
    """Load ``url -> elements`` from a package's ``scrape_manifest.json``.

    The manifest records every page the pipeline scraped with full element
    records (selector, text, role, href, classes, aria, accessible name).
    The self-heal reviewer can only propose real selectors when its prompt
    carries these candidates (B-068). Keys are normalised via
    :func:`_normalize_url`; the first page wins per URL (fragment variants
    share the DOM and the plain URL is the goto target). Returns an empty
    dict when the manifest is missing or unreadable — healing must never
    break because of a stale or half-written manifest.
    """
    manifest_path = Path(package_dir) / "scrape_manifest.json"
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    pages = data.get("pages_scraped")
    if not isinstance(pages, list):
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for page in pages:
        if not isinstance(page, dict):
            continue
        url = str(page.get("url", "") or "")
        elements = page.get("elements")
        if not url or not isinstance(elements, list):
            continue
        result.setdefault(_normalize_url(url), [e for e in elements if isinstance(e, dict)])
    return result


# ---------------------------------------------------------------------------
# Self-Healing Runner
# ---------------------------------------------------------------------------


class SelfHealingRunner:
    """Automated test repair loop.

    Runs failed tests, feeds errors to an LLM reviewer, applies suggested
    patches, and re-runs until tests pass or max iterations are exhausted.
    """

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        max_iterations: int = 3,
        scraped_data: dict[str, list[dict[str, Any]]] | None = None,
        rag_store: Any | None = None,
    ) -> None:
        self._llm = llm_client or LLMClient()
        self.max_iterations = max_iterations
        self._scraped_data = scraped_data or {}
        # Tests whose LLM reviewer call failed (e.g. provider not configured)
        # — surfaced on the report instead of silently counting as unfixable.
        self._llm_failures: list[str] = []
        # AI-035: injectable RAG store for the self-healing write-back (tests
        # pass an in-memory store; production defaults to the real store).
        self._rag_store = rag_store

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def heal(
        self,
        test_file: str | Path,
        *,
        test_names: list[str] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> HealingReport:
        """Run the self-healing loop on a test file.

        Args:
            test_file: Path to the generated test file.
            test_names: Optional list of specific test names to heal.
            on_progress: Optional callback for progress messages (e.g., Streamlit status).

        Returns:
            HealingReport with fix counts, patches applied, and final results.
        """

        def _progress(msg: str) -> None:
            logger.info(msg)
            if on_progress:
                on_progress(msg)

        test_path = Path(test_file)
        if test_path.is_dir():
            # saved_path may be a package DIRECTORY (sidebar package load /
            # Run Generated Tests set pipeline_saved_path to the package root).
            # Resolve to the package's test file; read_text on a directory
            # raises PermissionError on Windows.
            candidates = sorted(test_path.glob("test_*.py"))
            if not candidates:
                raise FileNotFoundError(f"No test_*.py files in package: {test_file}")
            test_path = candidates[0]
        if not test_path.exists():
            raise FileNotFoundError(f"Test file not found: {test_file}")

        package_dir = test_path.parent
        has_package_manifest = (package_dir / "package_manifest.json").is_file()
        snapshot = None
        if has_package_manifest:
            from src.pipeline_run_service import _capture_package_snapshot

            snapshot = _capture_package_snapshot(package_dir, include_evidence=False)
        initial_test_names = None if test_names is None else list(test_names)
        baseline_run: RunResult | None = None

        def _previous_persisted_run() -> RunResult | None:
            try:
                from src.paths import run_id_for_package
                from src.run_result_persistence import _get_db

                run_id = run_id_for_package(package_dir)
                if not run_id:
                    return None
                persisted = _get_db().load_run_result(run_id)
                if persisted is None or not persisted.results:
                    return None
                return RunResult(
                    results=[
                        TestResult(r.name, r.status, r.duration, r.error_message, r.file_path)
                        for r in persisted.results
                    ],
                    total=persisted.total,
                    passed=persisted.passed,
                    failed=persisted.failed,
                    skipped=persisted.skipped,
                    errors=persisted.errors,
                    duration=persisted.duration,
                    raw_output=persisted.raw_output,
                )
            except Exception:
                return None

        def _finalize_package(final_run: RunResult) -> RunResult:
            """Persist/report the full merged suite (t-2158); never only a subset."""
            if snapshot is None:
                return final_run
            from src.pipeline_run_service import (
                PipelineRunService,
                _restore_package_snapshot,
                merge_rerun_results,
            )

            if not final_run.results and final_run.total == 0:
                _restore_package_snapshot(snapshot)
                return final_run
            if initial_test_names is None:
                full_base = baseline_run
            else:
                full_base = _previous_persisted_run()
                if full_base is None:
                    _restore_package_snapshot(snapshot)
                    if final_run.results:
                        try:
                            PipelineRunService().record_package_execution(package_dir, final_run)
                        except Exception:
                            pass
                    return final_run
            merged = merge_rerun_results(full_base, final_run) if full_base is not None else final_run
            _restore_package_snapshot(snapshot)
            try:
                PipelineRunService().save_package_result(package_dir, merged)
            except Exception:
                pass
            return merged

        # B-068: the UI/CLI construct the runner with no scraped_data, so the
        # reviewer prompt always said "(no scraped data available)". Load the
        # package's own scrape manifest when nothing was injected (tests and
        # callers can still inject their own via the constructor).
        if not self._scraped_data:
            self._scraped_data = load_scraped_manifest(test_path.parent)
            if self._scraped_data:
                _progress(f"Loaded scraped elements for {len(self._scraped_data)} page(s) for reviewer context")

        report = HealingReport()
        current_test_names = test_names  # None means "all tests"
        # Track per-test attempt history across iterations for reflection
        per_test_attempts: dict[str, list[dict[str, str]]] = {}
        last_run: RunResult | None = None  # B-070: reused when no patch was applied

        for iteration in range(1, self.max_iterations + 1):
            _progress(f"Healing iteration {iteration}/{self.max_iterations} — running tests...")

            # 1. Run tests
            run_result = self._run_pytest(test_path, current_test_names)
            if iteration == 1:
                baseline_run = run_result
            last_run = run_result
            failed = [r for r in run_result.results if r.status == "failed"]

            if not failed:
                if not run_result.results:
                    # No results at all — pytest timed out or failed to
                    # collect. This is NOT "all tests pass"; report it.
                    # Keep any failure count already recorded in earlier
                    # iterations; only first-iteration empty runs have 0.
                    _progress("Test run produced no results (timeout or collection error).")
                    report.iterations = iteration
                    report.final_results = _finalize_package(run_result).results
                    report.attempt_history = dict(per_test_attempts)
                    # Honesty: patches applied earlier in this heal were never
                    # verified by a collecting re-run, so none of them may be
                    # counted as fixed. A dedented patch makes the file fail to
                    # import - this used to report "fixed 1 / remaining 0" on a
                    # suite that no longer collects.
                    if report.patches:
                        report.fixed = 0
                        report.remaining = report.total_failures
                    report.run_error = f"Self-heal test run produced no results — {run_result.raw_output[:200]}"
                    return report
                _progress("All tests pass — healing complete!")
                report.total_failures = report.total_failures or 0
                report.iterations = iteration
                report.final_results = _finalize_package(run_result).results
                report.attempt_history = dict(per_test_attempts)
                return report

            # Track initial failure count on first iteration
            if iteration == 1:
                report.total_failures = len(failed)
                _progress(f"Found {len(failed)} failed test(s). Analyzing with LLM reviewer...")

            # 2. Read test source once
            test_source = test_path.read_text(encoding="utf-8")

            # 3. Process each failure
            fixed_this_iteration = 0
            for result in failed:
                _progress(f"Reviewing: {result.name}...")
                detail = classify_failure(result.error_message)

                # Pre-screen: skip LLM for clearly unfixable failures
                if not self._pre_screen_failure(detail):
                    _progress(f"  ⏭ Pre-screened as unfixable ({detail.category})")
                    report.unfixable += 1
                    self._maybe_add_interactive_candidate(report, result, detail)
                    continue

                # Get prior attempts for this test (reflection context)
                prior = per_test_attempts.get(result.name, [])
                patch = self._review_and_suggest(result, detail, test_source, test_path=test_path, prior_attempts=prior)
                report.total_llm_calls += 1  # Count each LLM reviewer call

                if patch is None:
                    report.unfixable += 1
                    self._maybe_add_interactive_candidate(report, result, detail)
                    continue

                # Apply the patch
                if self._apply_patch(test_path, test_source, patch):
                    report.patches.append(patch)
                    fixed_this_iteration += 1
                    # AI-035: a verified locator replacement writes back to the
                    # RAG store (guarded — learning never breaks healing).
                    if patch.strategy == "replace_locator" and self._learn_from_patch(test_path, result, patch):
                        report.learned += 1
                    # Record the attempt for reflection if it fails again
                    per_test_attempts.setdefault(result.name, []).append(
                        {
                            "strategy": patch.strategy,
                            "old_text": patch.old_text[:120],
                            "new_text": patch.new_text[:120],
                            "diagnosis": patch.diagnosis,
                        }
                    )
                    # Refresh source after patch
                    test_source = test_path.read_text(encoding="utf-8")
                else:
                    report.unfixable += 1
                    per_test_attempts.setdefault(result.name, []).append(
                        {
                            "strategy": patch.strategy,
                            "old_text": patch.old_text[:120],
                            "new_text": patch.new_text[:120],
                            "diagnosis": f"PATCH FAILED: {patch.diagnosis}",
                        }
                    )

            report.fixed += fixed_this_iteration

            # 4. Scope the next pass (and the final re-check) to the tests
            # that failed in THIS iteration — even when nothing was fixed,
            # so a no-op heal never re-runs the whole suite (B-070).
            current_test_names = [r.name for r in failed]

            if fixed_this_iteration == 0:
                logger.info("No fixable failures — stopping")
                break

        # Final state (B-070): when no patch was applied the test file is
        # unchanged since the last run — reuse those results instead of
        # burning another full-suite pass (~11 min on a 48-test suite).
        if report.patches:
            final_run = self._run_pytest(test_path, current_test_names)
        elif last_run is not None:
            final_run = last_run
            _progress("No patches applied — reusing last run results (no extra test pass)")
        else:
            final_run = self._run_pytest(test_path, current_test_names)
        if report.patches and not final_run.results:
            # Honesty: the verification re-run could not collect (or timed
            # out). The patches were never proven to fix anything, so they
            # must not be reported as fixed.
            report.fixed = 0
            report.remaining = report.total_failures
            report.run_error = (
                "Patched re-run produced no results (collection error or "
                f"timeout) - {report.total_failures} failure(s) unverified; "
                "the patch may have broken collection."
            )
        else:
            report.remaining = len([r for r in final_run.results if r.status == "failed"])
        report.iterations = iteration
        report.final_results = _finalize_package(final_run).results
        report.attempt_history = dict(per_test_attempts)
        if self._llm_failures:
            llm_note = (
                f"LLM reviewer unavailable for {len(self._llm_failures)} failure(s) "
                f"({', '.join(self._llm_failures)}) — check the LLM Provider / Base URL in the sidebar."
            )
            # Never clobber a more severe collection-error message.
            report.run_error = f"{report.run_error} {llm_note}".strip() if report.run_error else llm_note
        return report

    # ------------------------------------------------------------------
    # Internal: test execution
    # ------------------------------------------------------------------

    @staticmethod
    def _run_pytest(
        test_path: Path,
        test_names: list[str] | None = None,
    ) -> RunResult:
        """Run pytest on a test file (optionally specific tests) and return parsed results."""
        import os
        import subprocess
        import sys

        # Mirror PipelineRunService's timeout. A hardcoded 300s here silently
        # timed out suites that take longer, which then masqueraded as "no
        # failures" (empty RunResult). Scales with the suite; PIPELINE_TEST_TIMEOUT
        # overrides.
        from src.pipeline_run_service import resolve_test_timeout

        timeout_secs = resolve_test_timeout(test_path)

        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            "--tb=short",
            "--no-header",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",  # Override pytest.ini addopts (disables xdist parallel mode outside uv)
        ]
        if test_names:
            # Exact nodeid selection (B-070): one -k flag per name is wrong —
            # pytest keeps only the LAST -k flag, and -k matching is
            # substring-based, so a subset re-run could silently run the
            # wrong tests. `file::name` selects exactly that test (all of
            # its browser parametrisations). The bare file arg must NOT also
            # be passed — pytest would run the union (the whole file).
            for name in test_names:
                cmd.append(f"{test_path.absolute()}::{name.split('[', 1)[0]}")
        else:
            cmd.append(str(test_path.absolute()))

        env: dict[str, str] | None = None
        if (test_path.parent / "package_manifest.json").is_file():
            # t-2158: intermediate heal iterations must not rewrite report/
            # manifest counts; the final merged result is recorded below.
            env = os.environ.copy()
            env["AITEST_SKIP_PACKAGE_REFRESH"] = "1"
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                env=env,
                # pytest output is UTF-8. On Windows the default ``text=True``
                # codec is the locale (cp1252), and a byte outside it (0x81 in
                # a failure traceback) raised UnicodeDecodeError - the same
                # crash j-0141 fixed in PipelineRunService, reached here by the
                # "Self-Heal Failed Tests" button. Decode explicitly.
                encoding="utf-8",
                errors="replace",
                timeout=timeout_secs,
                cwd=str(test_path.parent.parent),  # repo root
            )
            output = proc.stdout + "\n" + proc.stderr
        except subprocess.TimeoutExpired:
            return RunResult(results=[], raw_output=f"pytest timed out after {timeout_secs}s")

        return parse_pytest_output(output)

    # ------------------------------------------------------------------
    # Internal: pre-screening
    # ------------------------------------------------------------------

    @staticmethod
    def _pre_screen_failure(detail: FailureDetail) -> bool:
        """Pre-screen: return True if failure is worth sending to the LLM.

        Skips the LLM call for failures that cannot be fixed by code changes:
        - ASSERTION_FAILURE: a failed expectation. No healing pass may change
          an expectation (t-0929) - the capture is wrong, not the assertion.
        - NAVIGATION_ERROR: site down, connection refused — nothing to fix
        - OTHER: unknown error with no actionable locator signal

        LOCATOR_TIMEOUT and STRICT_VIOLATION are worth LLM review — the LLM
        can suggest better selectors or disambiguation strategies.
        """
        # Enforced by name, before any other classification: an expectation is
        # never healed, so a failed one never reaches the reviewer prompt.
        if _is_expectation_failure(detail):
            return False
        if detail.category == FailureCategory.NAVIGATION_ERROR:
            return False
        if detail.category == FailureCategory.OTHER:
            return False
        # LOCATOR_TIMEOUT and STRICT_VIOLATION are worth LLM review
        return True

    @staticmethod
    def _maybe_add_interactive_candidate(
        report: HealingReport,
        result: TestResult,
        detail: FailureDetail,
    ) -> None:
        """Add failure to interactive repair candidates if it's a locator-type failure.

        Only LOCATOR_TIMEOUT and STRICT_VIOLATION failures can benefit from
        interactive repair (open browser → user clicks correct element → capture locator).
        """
        if detail.category in (
            FailureCategory.LOCATOR_TIMEOUT,
            FailureCategory.STRICT_VIOLATION,
        ):
            report.interactive_repair_candidates.append(
                {
                    "test_name": result.name,
                    "raw_locator": detail.raw_locator,
                    "error_message": detail.error_message,
                    "failure_url": detail.failure_url,
                }
            )

    # ------------------------------------------------------------------
    # Internal: LLM reviewer
    # ------------------------------------------------------------------

    def _review_and_suggest(
        self,
        result: TestResult,
        detail: FailureDetail,
        test_source: str,
        test_path: Path | None = None,
        prior_attempts: list[dict[str, str]] | None = None,
    ) -> AppliedPatch | None:
        """Send failure context to the LLM reviewer and parse the suggested patch.

        Args:
            result: The failed test result.
            detail: Classified failure details.
            test_source: Full test file source code.
            test_path: Path of the test file — used to derive the failure
                URL from the evidence sidecar / package manifest (B-068).
                Optional for direct-call compatibility; without it only the
                test's own ``page.goto`` is considered.
            prior_attempts: Previous fix attempts for this test (for reflection).
                Each entry: {strategy, old_text, new_text, diagnosis}.
        """
        # Extract the failing test function from source
        test_func = self._extract_test_function(test_source, result.name)
        if not test_func:
            logger.warning("Could not extract test function '%s' from source", result.name)
            return None

        # Get scraped elements for the failure URL if available (B-068).
        # classify_failure only sees the error text, so detail.failure_url is
        # usually None — derive the URL from the evidence sidecar, the
        # package manifest, or the test's own page.goto.
        failure_url = detail.failure_url or self._derive_failure_url(test_path, result.name, test_func)
        elements = self._elements_for_url(failure_url)
        elements_context = self._format_elements_for_prompt(elements) if elements else ""
        elements_header = (
            f"SCRAPED PAGE ELEMENTS for {failure_url} (selectors, text, roles):"
            if elements
            else "SCRAPED PAGE ELEMENTS (selectors, text, roles):"
        )

        # Build prior attempts section for reflection
        prior_section = ""
        if prior_attempts:
            lines = ["PREVIOUS FIX ATTEMPTS (all failed):"]
            for i, attempt in enumerate(prior_attempts, 1):
                lines.append(
                    f"  {i}. {attempt['strategy']}: '{attempt['old_text'][:80]}' -> '{attempt['new_text'][:80]}'"
                )
                if attempt.get("diagnosis"):
                    lines.append(f"     Diagnosis: {attempt['diagnosis'][:120]}")
            lines.append("")
            lines.append("Do NOT repeat any strategy that already failed. Try a different approach.")
            prior_section = "\n".join(lines) + "\n\n"

        prompt = f"""FAILING TEST:
```python
{test_func}
```

ERROR MESSAGE:
{result.error_message or detail.error_message}

{prior_section}{elements_header}
{elements_context or "(no scraped data available for this page)"}

Analyze this failure and suggest a fix."""

        try:
            response = self._llm.generate_test(
                prompt=prompt,
                timeout=60,
                system_prompt=REVIEWER_SYSTEM_PROMPT,
            )
            return self._parse_reviewer_response(response, result.name, test_func)
        except Exception as e:
            logger.warning("LLM reviewer failed: %s", e)
            self._llm_failures.append(result.name)
            return None

    def _derive_failure_url(
        self,
        test_path: Path | None,
        result_name: str,
        test_func: str,
    ) -> str:
        """Best-effort URL of the page a test failed on (B-068).

        ``classify_failure`` only sees the error text, so its
        ``failure_url`` is always None. The evidence sidecar records the
        real ``page.url`` at failure time; the package manifest's
        ``starting_url`` and the test's own ``page.goto`` are fallbacks
        (``_evidence_context`` already chains sidecar -> manifest).
        Returns "" when no source yields a URL.
        """
        if test_path is not None:
            try:
                _, url = self._evidence_context(test_path, result_name)
                if url:
                    return url
            except Exception:
                pass
        match = re.search(r"page\.goto\(\s*['\"]([^'\"]+)['\"]", test_func)
        if match:
            return match.group(1)
        return ""

    def _elements_for_url(self, url: str) -> list[dict[str, Any]]:
        """Scraped element candidates for a URL (B-068).

        Tolerates fragment / query / trailing-slash differences: manifest
        keys are normalised by :func:`load_scraped_manifest`, while
        explicitly injected ``scraped_data`` may use raw URLs, so the raw
        key is tried first.
        """
        if not url:
            return []
        if url in self._scraped_data:
            return self._scraped_data[url]
        return self._scraped_data.get(_normalize_url(url), [])

    @staticmethod
    def _extract_test_function(source: str, test_name: str) -> str | None:
        """Extract a single test function from the test file source.

        ``test_name`` arrives as a pytest node id, so it may carry pytest's
        parametrisation suffix — pytest-playwright runs every test once per
        browser, giving ``test_t01_hero[chromium]``. The source only ever says
        ``def test_t01_hero(...)``, so the suffix must be stripped or the match
        fails and self-healing silently does nothing for every test.
        """
        base_name = test_name.split("[", 1)[0].strip()
        if not base_name:
            return None
        escaped = re.escape(base_name)
        pattern = re.compile(rf"(def {escaped}\(.*?\).*?)(?=\ndef \w|\Z)", re.DOTALL)
        match = pattern.search(source)
        if not match:
            return None
        return match.group(1).strip()

    @staticmethod
    def _format_elements_for_prompt(elements: list[dict[str, Any]]) -> str:
        """Format scraped elements into a compact, LLM-friendly representation."""
        lines: list[str] = []
        for elem in elements[:30]:
            selector = elem.get("selector", "")
            text = elem.get("text", "")
            role = elem.get("role", "")
            tag = elem.get("tag", "")
            element_id = elem.get("id", "")
            data_test = elem.get("data_test", "")
            aria_label = elem.get("aria_label", "")

            parts = [f"selector={selector}"]
            if text:
                parts.append(f"text='{text[:60]}'")
            if role:
                parts.append(f"role={role}")
            if tag:
                parts.append(f"tag={tag}")
            if element_id:
                parts.append(f"id={element_id}")
            if data_test:
                parts.append(f"data-test={data_test}")
            if aria_label:
                parts.append(f"aria-label='{aria_label[:60]}'")
            lines.append(", ".join(parts))

        return "\n".join(lines)

    @staticmethod
    def _parse_reviewer_response(
        response: str,
        test_name: str,
        test_func: str,
    ) -> AppliedPatch | None:
        """Parse the LLM reviewer's JSON response into an AppliedPatch."""
        # Extract JSON from response
        json_str = response.strip()
        # Remove markdown fences if present
        json_match = re.search(r"```(?:json)?\s*([\s\S]+?)\s*```", json_str)
        if json_match:
            json_str = json_match.group(1)
        # Find first { ... } block
        brace_match = re.search(r"\{[\s\S]*\}", json_str)
        if brace_match:
            json_str = brace_match.group(0)

        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            logger.warning("Failed to parse reviewer response as JSON: %s", e)
            return None

        if not data.get("fixable", False):
            return None

        old_line = data.get("old_line", "")
        new_line = data.get("new_line", "")
        strategy = data.get("strategy", "replace_locator")
        diagnosis = data.get("diagnosis", "No diagnosis provided")
        confidence = data.get("confidence", 0.0)

        if confidence < 0.5:
            logger.info("Reviewer confidence %.2f below threshold for '%s'", confidence, test_name)
            return None

        if not old_line or not new_line:
            return None

        # Verify old_line exists in the test function.
        # Normalise quotes: LLMs often return single-quoted strings while
        # Python source uses double quotes (or vice versa).
        old_normalised = old_line.strip().replace('"', "'").replace("'", "'")
        func_normalised = test_func.replace('"', "'").replace("'", "'")
        if old_normalised not in func_normalised:
            logger.warning("old_line not found in test function '%s'", test_name)
            return None

        # Find line number in full source
        line_number = old_line.strip().count("\n") + 1  # approximate

        return AppliedPatch(
            test_name=test_name,
            line_number=line_number,
            old_text=old_line.strip(),
            new_text=new_line.strip(),
            diagnosis=diagnosis,
            strategy=strategy,
        )

    # ------------------------------------------------------------------
    # Internal: AI-035 self-healing → RAG write-back
    # ------------------------------------------------------------------

    @staticmethod
    def _evidence_context(
        test_path: Path,
        test_name: str,
    ) -> tuple[list[dict[str, Any]], str]:
        """Recover (evidence_steps, base_url) for a failing test, best-effort.

        The evidence sidecar (``<package>/evidence/<test>.evidence.json``)
        records the resolved steps — labels carry the placeholder descriptions
        the resolver looks up by, and ``page.url`` scopes the learned pattern
        to the site domain. Falls back to the package manifest's
        ``starting_url`` when no sidecar exists. Never raises.
        """
        from src.paths import evidence_dir_for_package

        package_dir = test_path.parent
        # t-1965: runs/<id>/evidence for a run package, <package>/evidence otherwise.
        evidence_dir = evidence_dir_for_package(package_dir)

        def _try_read(sidecar: Path) -> tuple[list[dict[str, Any]], str] | None:
            try:
                if not sidecar.exists():
                    return None
                data = json.loads(sidecar.read_text(encoding="utf-8"))
                steps = data.get("steps") if isinstance(data, dict) else None
                page = data.get("page") if isinstance(data, dict) else None
                url = str((page or {}).get("url", "") or "") if isinstance(page, dict) else ""
                return (steps if isinstance(steps, list) else []), url
            except Exception:
                return None

        # Exact name first (non-parametrized tests), then the [param] suffix
        # variant — the sidecar keeps the FULL pytest node name while
        # ``result.name`` has the suffix stripped by the output parser.
        stripped = test_name.split("[", 1)[0]
        for name in (f"{test_name}.evidence.json", f"{stripped}.evidence.json"):
            for sidecar in (evidence_dir / name, package_dir / name):
                found = _try_read(sidecar)
                if found is not None:
                    return found

        # Glob fallback: test_04_click -> test_04_click[chromium].evidence.json
        # (escape the prefix — "[chromium]" in a node name would otherwise be
        # interpreted as a glob character class).
        for sidecar in sorted(evidence_dir.glob(glob.escape(stripped) + "*.evidence.json")):
            found = _try_read(sidecar)
            if found is not None:
                return found

        # Fallback: package scrape/package manifest carries starting_url.
        for manifest_name in ("scrape_manifest.json", "package_manifest.json"):
            try:
                manifest_path = package_dir / manifest_name
                if not manifest_path.exists():
                    continue
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                url = str(data.get("starting_url", "") or data.get("base_url", "") or "")
                if url:
                    return [], url
            except Exception:
                continue
        return [], ""

    def _learn_from_patch(
        self,
        test_path: Path,
        result: TestResult,
        patch: AppliedPatch,
    ) -> bool:
        """Write a self-healing-corrected locator to the RAG store.

        Returns True when the pattern was upserted (new or dedup'd hit).
        Best-effort and guarded: a learning failure never breaks healing.
        Only ``replace_locator`` patches carry a usable corrected selector.
        """
        if patch.strategy != "replace_locator":
            return False
        try:
            from src.rag_learn import learn_from_patch as _learn

            evidence_steps, base_url = self._evidence_context(test_path, result.name)
            outcome = _learn(
                old_text=patch.old_text,
                new_text=patch.new_text,
                base_url=base_url,
                evidence_steps=evidence_steps,
                store=self._rag_store,
            )
            learned = outcome.get("inserted", 0) + outcome.get("exists", 0) > 0
            if learned:
                logger.info("Self-healing wrote pattern for '%s' to RAG store", result.name)
            return learned
        except Exception as exc:
            logger.warning("Self-healing learn-back failed (non-fatal): %s", exc)
            return False

    # ------------------------------------------------------------------
    # Internal: patch application
    # ------------------------------------------------------------------

    @staticmethod
    def _reindent_replacement(text: str, indent: str) -> str:
        """Re-apply the source line's leading whitespace to a replacement.

        B-042 class: the reviewer's replacement is stored stripped (no leading
        whitespace), so writing it back verbatim dedents a patched line inside
        a test function to module scope. The module then fails to import
        (IndentationError) and pytest collects 0 tests. Prefix every non-empty
        line with the original line's indent; leave lines that already start
        with it untouched so an already-indented replacement is not doubled.
        """
        if not indent:
            return text
        return "\n".join(
            line if (not line.strip() or line.startswith(indent)) else indent + line for line in text.split("\n")
        )

    @staticmethod
    def _apply_patch(
        test_path: Path,
        test_source: str,
        patch: AppliedPatch,
    ) -> bool:
        """Apply a single patch to the test file. Returns True on success."""
        try:
            # Normalise quotes for matching (LLM returns single quotes, source may use double)
            old_norm = patch.old_text.replace('"', "'")
            src_norm = test_source.replace('"', "'")
            if old_norm not in src_norm:
                logger.warning(
                    "Patch old_text not found in source for '%s': %s",
                    patch.test_name,
                    patch.old_text[:80],
                )
                return False

            # Find the actual line in source to replace (preserving original quotes)
            old_lines = patch.old_text.split("\n")
            src_lines = test_source.split("\n")
            actual_old = patch.old_text  # fallback
            indent = ""
            for i, line in enumerate(src_lines):
                if line.strip().replace('"', "'") == old_norm.split("\n")[0].strip():
                    actual_old = "\n".join(src_lines[i : i + len(old_lines)])
                    # Carry the matched line's leading whitespace into the
                    # replacement (B-042 class) so the patched line keeps its
                    # column and the module still collects.
                    indent = line[: len(line) - len(line.lstrip())]
                    break

            replacement = SelfHealingRunner._reindent_replacement(patch.new_text, indent)
            new_source = test_source.replace(actual_old, replacement, 1)
            test_path.write_text(new_source, encoding="utf-8")
            logger.info(
                "Applied patch for '%s' (%s): %s",
                patch.test_name,
                patch.strategy,
                patch.diagnosis[:80],
            )
            return True
        except Exception as e:
            logger.warning("Failed to apply patch: %s", e)
            return False


__all__ = ["AppliedPatch", "HealingReport", "SelfHealingRunner", "load_scraped_manifest"]
