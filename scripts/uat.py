#!/usr/bin/env python3
"""Unified UAT runner for tancat-ai/tancat.

End-to-end pipeline validation against real websites. Produces human-readable
output and machine-readable JSON for CI/regression comparison.

POM mode is the default — use --flat to run standard mode.

Usage:
    # Single site (POM mode default)
    python scripts/uat.py saucedemo
    python scripts/uat.py automationexercise

    # Both sites
    python scripts/uat.py --all-sites

    # Flat mode (non-POM)
    python scripts/uat.py saucedemo --flat

    # With test execution
    python scripts/uat.py saucedemo --run

    # Save baseline for regression comparison
    python scripts/uat.py --all-sites --save baseline.json

    # Compare against baseline
    python scripts/uat.py --all-sites --compare baseline.json

    # LLM provider override
    python scripts/uat.py saucedemo --provider lm-studio --model qwen3.6-27b

    # Headed mode (show browser)
    python scripts/uat.py saucedemo --headed
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.storage import get_storage

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ---------------------------------------------------------------------------
# Site configurations
# ---------------------------------------------------------------------------


@dataclass
class SiteConfig:
    """Configuration for a UAT target site."""

    name: str
    url: str
    user_story: str
    conditions: str
    expected_min_tests: int = 1
    expected_min_criteria: int = 1


# NOTE: "tancat" targets a LOCAL serve of the landing page (landing/) by default —
# we develop UAT against a target we control. To test the live site instead, change
# url to "https://tancat.dev" (start the serve first: cd landing && python -m http.server 8079).
SITES: dict[str, SiteConfig] = {
    "tancat": SiteConfig(
        name="tancat.dev (landing page, local serve)",
        url="http://localhost:8079/",
        user_story=(
            "As a prospective customer, I want to browse the TanCat landing page — the "
            "public website for our AI Playwright test generator software — so that I can "
            "understand what the product is, how it works, and how to buy or install it."
        ),
        conditions=(
            "1. Navigate to the TanCat landing page and verify the headline "
            "'Testing that keeps up with AI-written code.' is visible\n"
            "2. Verify the label 'For testers who do not write automation' is visible above the headline\n"
            "3. Click the 'See it work' button in the hero and verify the 'See it work' heading is visible\n"
            "4. Verify the first demo caption reads 'The requirement' and names 'Generate tests'\n"
            "5. Verify the 'You review the requirements and test cases before anything runs.' heading in the plan gate section is visible\n"
            "6. Click the 'How It Works' link in the header navigation and verify the "
            "'Where the derived tests come from' heading is visible\n"
            "7. Verify the evidence section heading 'Every run leaves the evidence behind.' is visible\n"
            "8. Verify the 'What the evidence does not prove' caveat is visible below the evidence cards\n"
            "9. Scroll back to the top and click the 'CLI' tab in the demo panel\n"
            "10. Verify the terminal demo frame and its 'Step 1 of 3' caption are visible\n"
            "11. Click the 'Copy Command' button and verify the visible install command contains "
            "'git clone https://github.com/tancat-ai/tancat'\n"
            "12. Click the 'Why us' link in the header navigation and verify the "
            "'Why a team picks this over a cloud test tool.' heading is visible\n"
            "13. Click the 'Pricing' link in the header navigation and verify the "
            "'One licence, one machine.' heading is visible on the pricing page\n"
            "14. Verify the 'Buy Pro' button on the pricing page links to a real purchase URL: "
            "assert its href attribute does NOT contain 'TBD'\n"
            "15. Click the 'Start free' button in the hero and verify the 'Clone + uv sync + run' heading is visible\n"
            "16. Return to the pricing page and verify the Free Community card says "
            "'5 runs and 3 exports per 30 days - enough to try it on a feature or two'\n"
            "(Total: 16 criteria)\n"
        ),
        expected_min_criteria=16,
    ),
    "automationexercise": SiteConfig(
        name="automationexercise.com",
        url="https://automationexercise.com",
        user_story=(
            "As a customer, I want to browse products on the website and add them "
            "to my cart so that I can purchase them later."
        ),
        conditions=(
            "1. Navigate to the automationexercise.com home page\n"
            "2. Click the 'Products' link in the header navigation\n"
            "3. On the products page, click 'Add to cart' next to a product\n"
            "4. Verify a confirmation message appears\n"
            "5. Click the 'Cart' link in the header\n"
            "6. Verify the cart page displays the added product\n"
        ),
        expected_min_criteria=6,
    ),
    "saucedemo": SiteConfig(
        name="saucedemo.com",
        url="https://www.saucedemo.com",
        user_story=(
            "As a user, I want to log in to the shopping site, add items to my cart, "
            "proceed to checkout, and complete the checkout process."
        ),
        conditions=(
            "1. Log in with username standard_user and password secret_sauce\n"
            "2. Add at least one item (e.g. Sauce Labs Backpack) to the cart\n"
            "3. Navigate to the shopping cart page\n"
            "4. Verify the added item appears correctly in the cart\n"
            "5. Navigate to the checkout page\n"
            "6. Complete the checkout process and verify success\n"
        ),
        expected_min_criteria=6,
    ),
}


# ---------------------------------------------------------------------------
# Result tracking
# ---------------------------------------------------------------------------


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class SiteResult:
    site_id: str
    site_name: str
    pom_mode: bool
    checks: list[CheckResult] = field(default_factory=list)
    generated_code: str = ""
    generation_duration: float = 0.0
    run_duration: float = 0.0
    run_pass: bool | None = None
    error: str = ""
    # RAG state for this run, from the product's own gate (B-036: unset ==
    # enabled; only RAG_ENABLED=0 opts out). ``rag_contribution`` is the
    # per-run usage summary when the pipeline was instrumented, else None.
    rag_enabled: bool = False
    rag_contribution: dict[str, Any] | None = None

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.passed)

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if not c.passed)

    @property
    def total(self) -> int:
        return len(self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "site_id": self.site_id,
            "site_name": self.site_name,
            "pom_mode": self.pom_mode,
            "rag_enabled": self.rag_enabled,
            "rag_contribution": self.rag_contribution,
            "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in self.checks],
            "generation_duration_s": round(self.generation_duration, 2),
            "run_duration_s": round(self.run_duration, 2),
            "run_pass": self.run_pass,
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# Conftest template
# ---------------------------------------------------------------------------

CONFTEST_TEMPLATE = '''"""Conftest for generated tests — provides evidence_tracker fixture."""
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

import pytest
from src.evidence_tracker import EvidenceTracker


@pytest.fixture()
def evidence_tracker(page: Page, request: Any) -> EvidenceTracker:
    """Create an EvidenceTracker bound to the Playwright page fixture."""
    test_name = getattr(request.node, "name", "unknown_test")
    condition_ref = ""
    story_ref = ""
    for mark in request.node.iter_markers("evidence"):
        condition_ref = mark.kwargs.get("condition_ref", condition_ref)
        story_ref = mark.kwargs.get("story_ref", story_ref)
    tracker = EvidenceTracker(
        page=page,
        test_name=test_name,
        condition_ref=condition_ref or "unknown",
        story_ref=story_ref or "unknown",
    )
    yield tracker
    if tracker.steps:
        tracker.write(status="passed")
'''


# ---------------------------------------------------------------------------
# RAG state + contribution recording (t-0488)
# ---------------------------------------------------------------------------


def _rag_diagnostic_line_count() -> int:
    """Lines already in the AI-059 RAG diagnostics file (0 when unset/missing).

    The pipeline writes per-placeholder RAG usage only when a caller sets
    ``AI059_RAG_DIAGNOSTICS_PATH`` (the AI-059 lab runner). UAT does not set it,
    so this is usually 0; when it is set, the pre-run count lets us report only
    the records this run appended.
    """
    path_text = os.environ.get("AI059_RAG_DIAGNOSTICS_PATH", "").strip()
    if not path_text:
        return 0
    try:
        with Path(path_text).open(encoding="utf-8") as stream:
            return sum(1 for _ in stream)
    except OSError:
        return 0


def _rag_contribution_since(start_line: int) -> dict[str, Any] | None:
    """Summarise the RAG usage this run appended, or None when uninstrumented.

    Returns counts of placeholder resolutions the RAG gate scored, how many of
    them the RAG bonus actually decided (``decisive``), and the bonus points it
    contributed. ``None`` means the pipeline exposed no contribution for this
    run (``AI059_RAG_DIAGNOSTICS_PATH`` was not set).
    """
    path_text = os.environ.get("AI059_RAG_DIAGNOSTICS_PATH", "").strip()
    if not path_text:
        return None
    path = Path(path_text)
    if not path.exists():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    records = decisive = matched = bonus = 0
    for line in lines[start_line:]:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError, ValueError:
            continue
        usage = payload.get("usage") or []
        if not usage:
            continue
        records += 1
        if payload.get("decisive") is True:
            decisive += 1
        for record in usage:
            if record.get("matched"):
                matched += 1
                bonus += int(record.get("bonus", 0) or 0)
    return {
        "source": path_text,
        "records": records,
        "decisive": decisive,
        "matched": matched,
        "bonus": bonus,
    }


# ---------------------------------------------------------------------------
# Pipeline runner
# ---------------------------------------------------------------------------


async def run_site_uat(
    site_id: str,
    config: SiteConfig,
    pom_mode: bool,
    run_tests: bool = False,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> SiteResult:
    """Run the full pipeline UAT for one site."""
    from src.llm_client import LLMClient
    from src.orchestrator import TestOrchestrator, rag_enabled_by_config
    from src.test_generator import TestGenerator

    result = SiteResult(site_id=site_id, site_name=config.name, pom_mode=pom_mode)
    # Record the product's own RAG gate, not a re-derived env check, so the UAT
    # number and the pipeline agree (t-0488).
    result.rag_enabled = rag_enabled_by_config()

    mode_label = "POM" if pom_mode else "Flat"
    print(f"\n{'=' * 70}")
    print(f"UAT: {config.name} ({mode_label} mode)")
    print(f"{'=' * 70}")
    print()

    if provider:
        LLMClient.set_session_provider(provider, base_url=base_url, model=model)

    try:
        client = LLMClient()
        result.checks.append(
            CheckResult(
                f"LLM client ({client.provider_name} / {client.model})",
                True,
            )
        )
    except Exception as e:
        result.error = f"LLMClient failed: {e}"
        result.checks.append(CheckResult("LLM client", False, str(e)))
        return result

    generator = TestGenerator(client=client)
    orchestrator = TestOrchestrator(generator, pom_mode=pom_mode)

    # Phase 1: Pipeline
    rag_diag_start = _rag_diagnostic_line_count()
    try:
        start = time.time()
        final_code = await orchestrator.run_pipeline(
            user_story=config.user_story,
            conditions=config.conditions,
            target_urls=[config.url],
        )
        result.generation_duration = time.time() - start
        result.generated_code = final_code
        result.rag_contribution = _rag_contribution_since(rag_diag_start)

        result.checks.append(
            CheckResult(
                f"Pipeline generation ({result.generation_duration:.1f}s)",
                len(final_code) > 100,
                f"{len(final_code)} chars",
            )
        )
    except Exception as e:
        result.error = f"Pipeline failed: {e}"
        result.checks.append(CheckResult("Pipeline generation", False, str(e)))
        return result

    # Validation checks
    # 1. Code length
    result.checks.append(
        CheckResult(
            "Generated code substantive",
            len(final_code) > 200,
            f"{len(final_code)} chars",
        )
    )

    # 2. No unresolved placeholders
    ph_tokens = re.findall(r"\{\{\{\{(\w+):", final_code)
    result.checks.append(
        CheckResult(
            "No unresolved placeholder tokens",
            len(ph_tokens) == 0,
            f"{len(ph_tokens)} remaining tokens" if ph_tokens else "clean",
        )
    )

    # 3. pytest.skip count
    skip_lines = [line.strip() for line in final_code.splitlines() if "pytest.skip(" in line]
    result.checks.append(
        CheckResult(
            "Minimal pytest.skip usage",
            len(skip_lines) <= 2,  # Allow some skips for edge cases
            f"{len(skip_lines)} skip lines" if skip_lines else "no skips",
        )
    )

    # 4. Evidence tracker
    result.checks.append(
        CheckResult(
            "Evidence tracker calls present",
            "evidence_tracker." in final_code,
            str(final_code.count("evidence_tracker.")) + " calls",
        )
    )

    # 5. pytest.mark.evidence
    result.checks.append(
        CheckResult(
            "@pytest.mark.evidence decorators",
            "@pytest.mark.evidence" in final_code,
            str(final_code.count("@pytest.mark.evidence")) + " decorators",
        )
    )

    # 6. Test count
    criteria_count = len(re.findall(r"^\d+\.", config.conditions, re.M))
    test_funcs = re.findall(r"^def\s+test_\w+", final_code, re.M)
    result.checks.append(
        CheckResult(
            f"Test functions generated ({len(test_funcs)})",
            len(test_funcs) >= criteria_count - 1,  # Allow 1 missing
            f"{len(test_funcs)} tests vs {criteria_count} criteria",
        )
    )

    # 7. POM-specific checks
    if pom_mode:
        # In POM mode the test file imports page objects — classes live in pages/ directory.
        has_pom_usage = "from pages." in final_code or "import pages" in final_code
        result.checks.append(
            CheckResult(
                "POM page objects used in tests",
                has_pom_usage,
                "found" if has_pom_usage else "missing",
            )
        )

    # Pipeline result metadata
    pipeline_result = orchestrator.last_result
    if pipeline_result:
        result.checks.append(
            CheckResult(
                f"Pages scraped ({len(pipeline_result.scraped_pages)})",
                len(pipeline_result.scraped_pages) > 0,
                ", ".join(p[-40:] for p in pipeline_result.scraped_pages.keys()),
            )
        )

        if pom_mode:
            result.checks.append(
                CheckResult(
                    f"POM classes generated ({len(pipeline_result.generated_page_objects)})",
                    len(pipeline_result.generated_page_objects) > 0,
                    ", ".join(p.class_name for p in pipeline_result.generated_page_objects),
                )
            )

        result.checks.append(
            CheckResult(
                f"Unresolved placeholders ({len(pipeline_result.unresolved_placeholders)})",
                len(pipeline_result.unresolved_placeholders) <= 2,
                json.dumps(pipeline_result.unresolved_placeholders[:5]),
            )
        )

    # Phase 2: Run tests (optional)
    if run_tests:
        try:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_dir = get_storage().generated_tests_dir() / f"uat_{site_id}_{timestamp}"
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "conftest.py").write_text(CONFTEST_TEMPLATE, encoding="utf-8")
            (output_dir / f"test_{site_id}.py").write_text(final_code, encoding="utf-8")

            # t-1663: the reuse report reads verification_strength.json, and the UAT
            # package did not write it, so a UAT run could never show a reuse. The file is
            # written here with the pipeline writer's own builder - one format, not a second.
            if pipeline_result:
                from src.pipeline_writer import PipelineArtifactWriter

                (output_dir / "verification_strength.json").write_text(
                    json.dumps(
                        PipelineArtifactWriter._build_verification_strength_dict(pipeline_result),
                        indent=2,
                    ),
                    encoding="utf-8",
                )

            # Write POM pages/ directory so tests can import from pages.*
            if pom_mode and pipeline_result and pipeline_result.generated_page_objects:
                pages_dir = output_dir / "pages"
                pages_dir.mkdir(parents=True, exist_ok=True)
                (pages_dir / "__init__.py").write_text("", encoding="utf-8")
                for page_obj in pipeline_result.generated_page_objects:
                    (pages_dir / f"{page_obj.module_name}.py").write_text(page_obj.module_source, encoding="utf-8")

            print(f"\n  [Run] Executing tests against {config.name}...")
            run_start = time.time()
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    str(output_dir),
                    "-o",
                    "addopts=",
                    "-o",
                    "norecursedirs=.git .venv",
                    "-o",
                    f"pythonpath={output_dir}",
                    "--browser=chromium",
                    "--screenshot=only-on-failure",
                    "--timeout=120",
                    "-v",
                    "--tb=short",
                    "--no-header",
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            result.run_duration = time.time() - run_start
            result.run_pass = proc.returncode == 0

            # Parse pytest output for pass/fail counts
            passed_match = re.search(r"(\d+) passed", proc.stdout)
            failed_match = re.search(r"(\d+) failed", proc.stdout)
            skipped_match = re.search(r"(\d+) skipped", proc.stdout)

            detail_parts = []
            if passed_match:
                detail_parts.append(f"{passed_match.group(1)} passed")
            if failed_match:
                detail_parts.append(f"{failed_match.group(1)} failed")
            if skipped_match:
                detail_parts.append(f"{skipped_match.group(1)} skipped")

            result.checks.append(
                CheckResult(
                    f"Test execution ({result.run_duration:.1f}s)",
                    proc.returncode == 0,
                    ", ".join(detail_parts) if detail_parts else f"exit code {proc.returncode}",
                )
            )

            # Keep output dir for debugging — don't delete
            # import shutil
            # shutil.rmtree(output_dir, ignore_errors=True)

        except subprocess.TimeoutExpired:
            result.checks.append(
                CheckResult(
                    "Test execution",
                    False,
                    "timeout after 120s",
                )
            )
        except Exception as e:
            result.checks.append(
                CheckResult(
                    "Test execution",
                    False,
                    str(e),
                )
            )

    # Summary
    p = result.passed
    f = result.failed
    print(f"\n  Summary: {p} passed, {f} failed ({result.total} checks)")
    if pom_mode:
        print("  Mode: POM")
    else:
        print("  Mode: Flat")
    print(f"  RAG: {'ENABLED' if result.rag_enabled else 'DISABLED (RAG_ENABLED=0)'}")
    if result.rag_enabled:
        contribution = result.rag_contribution
        if contribution:
            print(
                "  RAG contribution: "
                f"{contribution['records']} placeholder(s) scored, "
                f"{contribution['decisive']} decided by RAG, "
                f"bonus {contribution['bonus']}"
            )
        else:
            print("  RAG contribution: not recorded (set AI059_RAG_DIAGNOSTICS_PATH to instrument)")

    return result


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


def compare_results(baseline: dict[str, Any], current: dict[str, Any]) -> None:
    """Compare current results against a saved baseline."""
    print(f"\n{'=' * 70}")
    print("REGRESSION COMPARISON")
    print(f"{'=' * 70}")
    print(f"  Baseline: {baseline.get('timestamp', 'unknown')}")
    print(f"  Current:  {current.get('timestamp', 'unknown')}")
    print()

    baseline_sites = {s["site_id"]: s for s in baseline.get("sites", [])}
    current_sites = {s["site_id"]: s for s in current.get("sites", [])}

    all_site_ids = sorted(set(list(baseline_sites.keys()) + list(current_sites.keys())))

    for site_id in all_site_ids:
        b_site = baseline_sites.get(site_id, {})
        c_site = current_sites.get(site_id, {})

        b_checks = {c["name"]: c["passed"] for c in b_site.get("checks", [])}
        c_checks = {c["name"]: c["passed"] for c in c_site.get("checks", [])}

        all_check_names = sorted(set(list(b_checks.keys()) + list(c_checks.keys())))

        print(f"  [{site_id}]")
        for name in all_check_names:
            b_val = b_checks.get(name)
            c_val = c_checks.get(name)

            if b_val is None:
                status = "NEW"
            elif c_val is None:
                status = "REMOVED"
            elif b_val == c_val:
                status = "SAME"
            elif c_val and not b_val:
                status = "IMPROVED"
            else:
                status = "REGRESSED"

            icon = {"NEW": "?", "REMOVED": "-", "SAME": "=", "IMPROVED": "^", "REGRESSED": "v"}.get(status, "?")
            print(f"    [{icon}] {name}: {b_val} -> {c_val} ({status})")

        # Generation time comparison
        b_time = b_site.get("generation_duration_s", 0)
        c_time = c_site.get("generation_duration_s", 0)
        if b_time and c_time:
            diff = c_time - b_time
            pct = diff / b_time * 100 if b_time else 0
            print(f"    [time] {b_time:.1f}s -> {c_time:.1f}s ({'+' if diff > 0 else ''}{pct:+.0f}%)")

        print()


def summarize_results(results: list[SiteResult]) -> tuple[int, int, int]:
    """Aggregate per-site check counts across ALL sites (not just the last)."""
    total_passed = sum(r.passed for r in results)
    total_failed = sum(r.failed for r in results)
    total_checks = sum(r.total for r in results)
    return total_passed, total_failed, total_checks


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Unified UAT runner for tancat-ai/tancat",
    )

    parser.add_argument(
        "site",
        nargs="?",
        choices=list(SITES.keys()),
        default=None,
        help="Site to validate (omit for --all-sites)",
    )
    parser.add_argument(
        "--all-sites",
        action="store_true",
        help="Run UAT against all configured sites",
    )
    parser.add_argument(
        "--flat",
        action="store_true",
        help="Run in Flat mode (default: POM mode)",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Execute generated tests against the real site",
    )
    parser.add_argument(
        "--provider",
        choices=["ollama", "lm-studio", "openai", "openai-local"],
        default=None,
        help="LLM provider (default: from .env)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model name override",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Provider base URL override",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run browser in headed mode",
    )
    parser.add_argument(
        "--save",
        metavar="FILE",
        default=None,
        help="Save results to JSON file for later comparison",
    )
    parser.add_argument(
        "--compare",
        metavar="FILE",
        default=None,
        help="Load results JSON and compare against current run",
    )

    return parser.parse_args()


def _dist_version(name: str) -> str:
    """Return a distribution's version, or 'missing' when it is not installed."""
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:
        return "missing"


def _rag_stack_versions() -> str:
    """RAG-relevant dependency versions, printed so a bisect is self-evidencing.

    t-0685: the RAG keepalive GOAWAY regression tracked pymilvus, but the run
    output recorded no versions, so the comparison table had to be reconstructed
    by hand. Print them at startup instead.
    """
    return " ".join(
        f"{name}={_dist_version(name)}" for name in ("grpcio", "pymilvus", "milvus-lite", "sentence-transformers")
    )


_RAG_FAILURE_MARKER = 'details = "Too many pings"'
_RAG_GOAWAY_MARKER = "Received a GOAWAY"


def count_rag_symptoms(text: str) -> tuple[int, int]:
    """Count ``(failed operations, GOAWAYs received)`` in captured run output.

    Both are gRPC "Too many pings" symptoms, but two different log strings - the
    keepalive record asks a reader to keep both visible:

    * failure - the gRPC symptom line ``details = "Too many pings"`` (spaces):
      the operation raised. Deliberately NOT ``_InactiveRpcError`` - that class
      name appears twice per failure and also on unrelated RPC errors such as
      DEADLINE_EXCEEDED (t-0698);
    * GOAWAY - the C-core transport line ``Received a GOAWAY`` /
      ``too_many_pings`` (underscore): the server throttled and the client
      recovers. Counted on the ``Received a GOAWAY`` line alone, because the
      same throttle also logs a ``Got goaway`` line that would double-count.
    """
    failures = goaways = 0
    for line in text.splitlines():
        if _RAG_FAILURE_MARKER in line:
            failures += 1
        if _RAG_GOAWAY_MARKER in line:
            goaways += 1
    return failures, goaways


@contextlib.contextmanager
def capture_stderr_to_file() -> Iterator[Path]:
    """Copy this process's stderr to a temp file while the block runs.

    grpc's C core writes its GOAWAY lines straight to fd 2, so a Python-level
    capture would miss them. Duplicate fd 2 through a pipe and copy each chunk
    to both the real stderr and the temp file: the run's live output is
    unchanged, and the file can be counted once the run has finished.
    """
    tmp = tempfile.NamedTemporaryFile("wb", suffix=".uat-stderr.log", delete=False)
    read_fd, write_fd = os.pipe()
    saved_fd = os.dup(2)
    sys.stderr.flush()
    os.dup2(write_fd, 2)
    os.close(write_fd)

    def _pump() -> None:
        while True:
            try:
                chunk = os.read(read_fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            try:
                os.write(saved_fd, chunk)
            except OSError:
                break
            tmp.write(chunk)

    pump = threading.Thread(target=_pump, daemon=True)
    pump.start()
    try:
        yield Path(tmp.name)
    finally:
        sys.stderr.flush()
        # Point fd 2 back at the real stderr first: that closes the pipe's write
        # end, so the pump drains, and saved_fd stays open until it has finished.
        os.dup2(saved_fd, 2)
        pump.join(timeout=5)
        with contextlib.suppress(OSError):
            os.close(saved_fd)
        with contextlib.suppress(OSError):
            os.close(read_fd)
        tmp.close()


async def main() -> int:
    args = parse_args()
    load_dotenv()

    if args.headed:
        os.environ["PLAYWRIGHT_HEADLESS"] = "0"

    pom_mode = not args.flat

    # Determine sites
    if args.all_sites:
        site_ids = list(SITES.keys())
    elif args.site:
        site_ids = [args.site]
    else:
        # Default: run default site
        site_ids = ["automationexercise"]

    print("=" * 70)
    print(f"UAT Runner — {'POM' if pom_mode else 'Flat'} mode")
    print(f"Sites: {', '.join(site_ids)}")
    print(f"Run tests: {'yes' if args.run else 'no'}")
    print(f"RAG stack: {_rag_stack_versions()}")
    print("=" * 70)

    results: list[SiteResult] = []
    with capture_stderr_to_file() as stderr_log:
        for site_id in site_ids:
            config = SITES[site_id]
            site_result = await run_site_uat(
                site_id=site_id,
                config=config,
                pom_mode=pom_mode,
                run_tests=args.run,
                provider=args.provider,
                model=args.model,
                base_url=args.base_url,
            )
            results.append(site_result)

    # Overall summary (aggregated across all sites)
    total_passed, total_failed, total_checks = summarize_results(results)

    print(f"\n{'=' * 70}")
    print(f"OVERALL: {total_passed} passed, {total_failed} failed ({total_checks} total)")
    print(f"{'=' * 70}")

    # t-0695: the two counts the keepalive record asks a reader to watch, so the
    # run log does not have to be grepped for them.
    failed_ops, goaways = count_rag_symptoms(stderr_log.read_text(encoding="utf-8", errors="replace"))
    stderr_log.unlink(missing_ok=True)
    print(f"RAG symptoms: failed operations={failed_ops}, GOAWAYs received={goaways}")

    # Save / Compare
    output_data = {
        "timestamp": datetime.now().isoformat(),
        "pom_mode": pom_mode,
        "sites": [r.to_dict() for r in results],
    }

    if args.compare:
        try:
            baseline = json.loads(Path(args.compare).read_text(encoding="utf-8"))
            compare_results(baseline, output_data)
        except Exception as e:
            print(f"\n[ERROR] Failed to load baseline: {e}")
            return 1

    if args.save:
        Path(args.save).write_text(json.dumps(output_data, indent=2), encoding="utf-8")
        print(f"\nResults saved to: {args.save}")

    return 1 if total_failed else 0


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")
    sys.exit(asyncio.run(main()))
