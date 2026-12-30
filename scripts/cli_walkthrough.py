#!/usr/bin/env python
# ruff: noqa: C408  # dict() with keyword args is the readable form for step tables
"""Drive the interactive CLI through every menu option (walkthrough).

Spawns ``python -m cli.main`` as a subprocess with a piped stdin/stdout and
feeds input only when the expected prompt marker appears on stdout, then
verifies each menu action produced its expected output marker. This makes
the walkthrough robust to slow LLM calls: an input is never sent before the
prompt it belongs to is actually on screen.

Usage:
    python scripts/cli_walkthrough.py --pass nav    # menu navigation only (fast, no LLM)
    python scripts/cli_walkthrough.py --pass full   # full LLM pipeline walkthrough (slow)
    python scripts/cli_walkthrough.py --pass all    # both (default)

Requires an LLM on :8080 (or :1234) for the ``full`` pass and a reachable
``https://automationexercise.com/``. Exit code is non-zero if any step fails.

Full output is logged to scripts/archive/cli_snapshots/cli_walkthrough_<ts>.log
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = REPO_ROOT / "scripts" / "archive" / "cli_snapshots"
CLI_CMD = [sys.executable, "-u", "-m", "cli.main"]

# ── User story used by the full pass (2 criteria → fast LLM calls) ─────────
# NOTE: no blank lines — the CLI paste reader terminates on the first empty
# line, so any blank line would truncate the story mid-way. The trailing
# newline provides that terminating empty line when the story is pasted.

STORY = (
    "## User Story\n"
    "As a shopper I want to view product details on the store\n"
    "## Acceptance Criteria\n"
    "1. [navigate] From the home page, click on a product name link\n"
    "2. [assert] The product detail page shows the product name and price\n"
    "(Total: 2 criteria)\n"
)


class CliDriver:
    """Spawn the CLI and drive it marker-by-marker."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.buffer = ""
        self.cursor = 0
        self.lock = threading.Lock()
        self.proc: subprocess.Popen[Any] | None = None
        self.failures: list[str] = []

    def _reader(self, stream: Any) -> None:
        # buffering=1 → line-buffered so the snapshot log is written live
        with open(self.log_path, "a", encoding="utf-8", buffering=1) as log:
            # NOTE: read1() is critical on Windows — BufferedReader.read()
            # blocks until its buffer fills or EOF, so pipe output would only
            # arrive when the child exits. read1() returns what is available
            # immediately, which is what an interactive driver needs.
            while True:
                try:
                    chunk = stream.read1(4096)
                except ValueError:
                    break  # closed
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                with self.lock:
                    self.buffer += text
                log.write(text)

    def start(self) -> None:
        env = dict(os.environ)
        env["MSYSTEM"] = "MINGW64"  # force line-based (Git Bash) input path
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        # The walkthrough drives the Free contract. Point the licence cache at a
        # path that does not exist so a developer's Pro key cannot unlock POM.
        env["TANCAT_LICENCE_FILE"] = str(self.log_path) + ".no-licence"
        env.pop("AITEST_LICENSE_KEY", None)
        env.pop("AITEST_LICENSE_FILE", None)
        self.log_path.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(
            CLI_CMD,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(REPO_ROOT),
            env=env,
        )
        threading.Thread(target=self._reader, args=(self.proc.stdout,), daemon=True).start()

    def send(self, text: str) -> None:
        assert self.proc and self.proc.stdin, "driver not started"
        # Windows quirk: the child's input() treats each pipe write as one line
        # even when the write contains embedded newlines, so multi-line content
        # (e.g. the pasted user story) must be written one line per write call.
        for line in text.split("\n"):
            self.proc.stdin.write((line + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _scan(self, marker: str) -> str | None:
        """Return text since last scan up to *marker*; advance cursor on match."""
        with self.lock:
            idx = self.buffer.find(marker, self.cursor)
            if idx == -1:
                return None
            chunk = self.buffer[self.cursor : idx]
            self.cursor = idx + len(marker)
            return chunk

    def buffer_length(self) -> int:
        """Length of all output received so far (thread-safe)."""
        with self.lock:
            return len(self.buffer)

    def choose(self, label: str) -> str | None:
        """Return the number of the current menu item whose label contains *label*.

        The menu is the block before the most recent "Enter selection:" prompt.
        Searching from the end makes a repeated label use the current menu.
        """
        with self.lock:
            text = self.buffer
        prompt_at = text.rfind("Enter selection:")
        menu = text[:prompt_at] if prompt_at != -1 else text
        for number, item in reversed(re.findall(r"\[(\d+)\]\s+([^\n]+)", menu)):
            if label.lower() in item.lower():
                return number
        return None

    def has_seen(self, text: str, since: int) -> bool:
        """True if *text* appears in output received after index *since*."""
        with self.lock:
            return text in self.buffer[since:]

    def wait_for(self, marker: str, timeout: float) -> str | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            chunk = self._scan(marker)
            if chunk is not None:
                return chunk
            if self.proc and self.proc.poll() is not None and self.cursor >= len(self.buffer):
                return None  # process exited with no more output
            time.sleep(0.2)
        return None

    def wait_for_any(self, markers: list[str], timeout: float) -> tuple[str, str] | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for m in markers:
                chunk = self._scan(m)
                if chunk is not None:
                    return m, chunk
            if self.proc and self.proc.poll() is not None and self.cursor >= len(self.buffer):
                return None
            time.sleep(0.2)
        return None

    def stop(self) -> None:
        if self.proc:
            try:
                self.proc.terminate()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass


# ── Step definitions ──────────────────────────────────────────────────────

# Each step: dict(prompt=marker_to_wait_before_sending, send=text, expect=marker,
#                expect_any=[...], timeout=seconds)
# When `send` is None, the step only waits for `expect` (no input consumed).

NAV_STEPS: list[dict[str, Any]] = [
    # 1. Configure LLM -> OpenAI-Compatible (local) -> default URL + model
    dict(prompt="Enter selection:", choice="Configure LLM", expect="Model settings", timeout=30),
    dict(prompt="Enter selection:", choice="OpenAI-Compatible (local)", expect="Model address", timeout=30),
    # With a model server the next prompt is "Select model"; without one it is
    # "Model name". Either is the product's model step, so accept both.
    dict(send="", expect_any=["Select model", "Model name"], timeout=60),
    dict(send="", expect="Saved: OpenAI-Compatible (local),", timeout=30),
    # 2. Load Existing Generated Tests -> first package
    dict(prompt="Enter selection:", choice="Load Existing Generated Tests", expect="Saved Test Packages", timeout=30),
    dict(prompt="Enter selection:", send="1", expect="✓ Loaded package:", timeout=60),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # 3. Show Package Metadata
    dict(prompt="Enter selection:", choice="Show Package Metadata", expect="Press Enter to continue...", timeout=30),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # 4. View Saved Package Diagnostics
    dict(
        prompt="Enter selection:",
        choice="View Saved Package Diagnostics",
        expect="Press Enter to continue...",
        timeout=60,
    ),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # 5. Clear Loaded Package
    dict(prompt="Enter selection:", choice="Clear Loaded Package", expect="Press Enter to continue...", timeout=30),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # 6. Enter User Story (paste)
    dict(prompt="Enter selection:", choice="Enter User Story", expect="User Story Input", timeout=30),
    dict(prompt="Enter selection:", choice="Paste Text", expect="Paste your user story", timeout=30),
    dict(prompt="Paste your user story", send=STORY, expect="Enter selection:", timeout=60),
    # 7. Enter Target URLs -> Starting URL prompt directly
    dict(prompt="Enter selection:", choice="Target URL", expect="Target URLs", timeout=30),
    dict(
        prompt="Starting URL",
        send="https://automationexercise.com/\nhttps://automationexercise.com/\n",
        expect="Enter selection:",
        timeout=30,
    ),
    # 8. Cookie banners -> close them automatically
    dict(prompt="Enter selection:", choice="Cookie banners", expect="Enter selection:", timeout=30),
    dict(send="1", expect="Cookie banners: close them automatically.", timeout=30),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # 9. Page Object Model mode (Pro) -> refused on Free (Pro feature, locked off)
    dict(
        prompt="Enter selection:",
        choice="Page Object Model mode (Pro)",
        expect="Page Object Model mode is a Pro feature",
        timeout=30,
    ),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # 10. Sign-in details (credentials)
    dict(prompt="Enter selection:", choice="Sign-in details", expect="Sign-in details (optional)", timeout=30),
    dict(prompt="Enter selection:", choice="Enter sign-in details", expect="Name for this sign-in", timeout=30),
    dict(prompt="Name for this sign-in", send="Test user", expect="Username:", timeout=30),
    dict(prompt="Username:", send="demo", expect="Password (typing is hidden):", timeout=30),
    dict(
        prompt="Password (typing is hidden):",
        send="secret",
        expect="Sign-in details saved for this session only.",
        timeout=30,
    ),
    # 11. Extra steps (navigate + scrape steps)
    dict(
        prompt="Enter selection:",
        choice="Extra steps",
        expect="Extra steps before reading the page (optional)",
        timeout=30,
    ),
    dict(prompt="Enter selection:", choice="Add extra steps", expect="Define the steps", timeout=30),
    dict(prompt="Enter selection:", choice="Add step", expect="navigate", timeout=30),
    dict(prompt="Enter selection:", choice="navigate", expect="Description for this navigate step", timeout=30),
    dict(prompt="Description for this navigate step", send="Go to home", expect="URL to navigate to:", timeout=30),
    dict(
        prompt="URL to navigate to:",
        send="https://automationexercise.com/",
        expect="✓ Added navigate step",
        timeout=30,
    ),
    dict(prompt="Enter selection:", choice="Add step", expect="scrape", timeout=30),
    dict(prompt="Enter selection:", choice="scrape", expect="Description for this scrape step", timeout=30),
    dict(prompt="Description for this scrape step", send="Capture products", expect="✓ Added scrape step", timeout=30),
    dict(prompt="Enter selection:", choice="Done building", expect="Extra steps configured with 2 step(s)", timeout=30),
    # 12. Quit
    dict(
        prompt="Enter selection:",
        send="Q",
        expect=(
            "Your story, URL and requirements are not saved between runs; your LLM settings, consent mode and POM mode are."
        ),
        timeout=30,
    ),
]

FULL_STEPS: list[dict[str, Any]] = [
    # LLM config
    dict(prompt="Enter selection:", choice="Configure LLM", expect="Model settings", timeout=30),
    dict(prompt="Enter selection:", choice="OpenAI-Compatible (local)", expect="Model address", timeout=30),
    dict(send="", expect_any=["Select model", "Model name"], timeout=60),
    dict(send="", expect="Saved: OpenAI-Compatible (local),", timeout=30),
    # Story
    dict(prompt="Enter selection:", choice="Enter User Story", expect="User Story Input", timeout=30),
    dict(prompt="Enter selection:", choice="Paste Text", expect="Paste your user story", timeout=30),
    dict(prompt="Paste your user story", send=STORY, expect="Enter selection:", timeout=60),
    # URLs -> Starting URL prompt directly
    dict(prompt="Enter selection:", choice="Target URL", expect="Target URLs", timeout=30),
    dict(
        prompt="Starting URL",
        send="https://automationexercise.com/\nhttps://automationexercise.com/\n",
        expect="Enter selection:",
        timeout=30,
    ),
    # Cookie banners / Page Object Model mode
    dict(prompt="Enter selection:", choice="Cookie banners", expect="Enter selection:", timeout=30),
    dict(send="1", expect="Cookie banners: close them automatically.", timeout=30),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    dict(
        prompt="Enter selection:",
        choice="Page Object Model mode (Pro)",
        expect="Page Object Model mode is a Pro feature",
        timeout=30,
    ),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # Sign-in details skip / Extra steps skip
    dict(prompt="Enter selection:", choice="Sign-in details", expect="Sign-in details (optional)", timeout=30),
    dict(
        prompt="Enter selection:",
        choice="Skip (no sign-in needed)",
        expect="Skipping sign-in details.",
        timeout=30,
    ),
    dict(
        prompt="Enter selection:",
        choice="Extra steps",
        expect="Extra steps before reading the page (optional)",
        timeout=30,
    ),
    dict(
        prompt="Enter selection:",
        choice="Skip (just read the URL)",
        expect="Skipped extra steps",
        timeout=30,
    ),
    # Requirements to test -> approve
    dict(prompt="Enter selection:", choice="Requirements to test", expect="Requirements to Test", timeout=900),
    dict(prompt="Enter selection:", choice="Approve requirements", expect="Tester name:", timeout=30),
    dict(prompt="Tester name:", send="", expect="Sign-off notes", timeout=30),
    dict(prompt="Sign-off notes", send="", expect="Requirements approved.", timeout=30),
    # Test cases -> confirm
    dict(prompt="Enter selection:", choice="Test cases", expect="Confirm all test cases", timeout=900),
    dict(
        prompt="Enter selection:",
        choice="Confirm all test cases",
        expect="All test cases confirmed in bulk. Generation unlocked.",
        timeout=30,
    ),
    # Generate tests (LLM + scrape + generation)
    dict(
        prompt="Enter selection:",
        choice="Generate tests",
        expect_any=["✓ Tests saved to:", "✗ Pipeline failed", "Pipeline failed", "All placeholders resolved"],
        timeout=1800,
    ),
    # Post-pipeline views
    dict(prompt="Enter selection:", choice="View Generated Code", expect="Generated Code", timeout=30),
    dict(prompt="Enter selection:", choice="View Skeleton", expect="Generated Skeleton", timeout=30),
    dict(prompt="Enter selection:", choice="View Scrape Summary", expect="Scrape Summary", timeout=30),
    # Run Generated Tests + Re-run Failed Only
    dict(
        prompt="Enter selection:",
        choice="Run Generated Tests",
        expect_any=["All tests passed!", "Tests completed with return code"],
        timeout=900,
    ),
    dict(
        prompt="Enter selection:",
        choice="Re-run Failed Only",
        expect_any=["All tests passed!", "Tests completed with return code"],
        timeout=600,
    ),
    # Reports
    dict(prompt="Enter selection:", choice="Generate Reports", expect="Local report:", timeout=120),
    dict(prompt="Enter selection:", choice="View Reports", expect="Local report (", timeout=30),
    dict(prompt="Enter selection:", choice="Local report", expect="Opening report", timeout=30),
    dict(send=None, expect="Enter selection:", timeout=30),  # preview ends, no input
    # Diagnostics / bug report / repair / self-heal
    dict(prompt="Enter selection:", choice="View Failure Diagnostics", expect="Failure Diagnostics", timeout=30),
    dict(
        prompt="Enter selection:",
        choice="Generate Bug Report",
        expect_any=["No failures — nothing to report.", "Bug report saved to:"],
        timeout=900,
    ),
    dict(
        prompt="Enter selection:",
        choice="Fix the missing element",
        expect_any=["No locator failures found", "Which failure to repair?"],
        timeout=60,
    ),
    dict(prompt="Which failure to repair?", send="b", expect="Enter selection:", timeout=15, optional=True),
    dict(
        prompt="Enter selection:",
        choice="Self-Heal Failed Tests",
        expect_any=["nothing to heal", "Run tests now?", "still failing", "All failures fixed!"],
        timeout=1200,
    ),
    dict(prompt="Run tests now?", send="n", expect="Enter selection:", timeout=15, optional=True),
    # Heal-with-remaining-failures outcome: the CLI shows a "Choice:" prompt
    # (re-run / interactive repair / return). Enter returns to the menu.
    dict(prompt="Choice:", send="", expect="Enter selection:", timeout=15, optional=True),
    # Export / bundle / evidence
    dict(prompt="Enter selection:", choice="Export Clean Package", expect="Flat (inline locators)", timeout=30),
    dict(
        prompt="Enter selection:",
        choice="Flat (inline locators)",
        expect="Press Enter to continue...",
        reject="Export failed",
        timeout=120,
    ),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    dict(
        prompt="Enter selection:",
        choice="Bundle Evidence (Zip)",
        expect="Press Enter to continue...",
        reject="Export failed",
        timeout=120,
    ),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    dict(
        prompt="Enter selection:",
        choice="Generate Evidence HTML",
        expect="Press Enter to continue...",
        reject="Export failed",
        timeout=120,
    ),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # Load existing package (the one just created)
    dict(prompt="Enter selection:", choice="Load Existing Generated Tests", expect="Saved Test Packages", timeout=30),
    dict(prompt="Enter selection:", send="1", expect="✓ Loaded package:", timeout=60),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # Package commands
    dict(prompt="Enter selection:", choice="Show Package Metadata", expect="Press Enter to continue...", timeout=30),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    dict(
        prompt="Enter selection:",
        choice="Re-run Saved Suite",
        expect_any=["Show raw pytest output?", "All tests passed!", "Tests completed with return code"],
        timeout=900,
    ),
    dict(prompt="Show raw pytest output?", send="n", expect="Enter selection:", timeout=15, optional=True),
    dict(
        prompt="Enter selection:",
        choice="View Saved Package Diagnostics",
        expect="Press Enter to continue...",
        timeout=60,
    ),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    dict(prompt="Enter selection:", choice="Clear Loaded Package", expect="Press Enter to continue...", timeout=30),
    dict(prompt="Press Enter to continue...", send="", expect="Enter selection:", timeout=30),
    # Quit - Q is the single leave shortcut; the numbered list carries actions only.
    dict(
        prompt="Enter selection:",
        send="q",
        expect=(
            "Your story, URL and requirements are not saved between runs; your LLM settings, consent mode and POM mode are."
        ),
        timeout=30,
    ),
]


# ── Runner ────────────────────────────────────────────────────────────────


def run_steps(driver: CliDriver, steps: list[dict[str, Any]], label: str) -> int:
    """Execute steps; returns number of failures.

    Marker semantics: a step's ``prompt`` is the marker that tells us it is OK
    to send now. If the previous step's ``expect`` already consumed that exact
    marker, the prompt is already on screen and we send immediately (no wait).
    """
    print(f"\n=== {label}: {len(steps)} steps ===", flush=True)
    failed = 0
    last_marker: str | None = None
    for i, step in enumerate(steps, 1):
        prompt = step.get("prompt")
        send_text = step.get("send")
        choice_label = step.get("choice")
        expect = step.get("expect")
        expect_any = step.get("expect_any")
        reject = step.get("reject")
        timeout = float(step.get("timeout", 60))
        name = f"{i:02d}"
        step_start = driver.buffer_length()

        ok = True
        detail = ""
        if prompt:
            if prompt != last_marker:
                if not driver.wait_for(prompt, timeout):
                    if step.get("optional"):
                        print(f"  [SKIP] {name}  (optional prompt '{prompt}' never appeared)", flush=True)
                        continue
                    ok = False
                    detail = f"prompt '{prompt}' not seen (timeout {timeout:.0f}s)"
            if ok:
                if choice_label:
                    number = driver.choose(choice_label)
                    if number is None:
                        ok = False
                        detail = f"menu item '{choice_label}' not found"
                    else:
                        driver.send(number)
                elif send_text is not None:
                    driver.send(send_text)
        elif send_text is not None:
            driver.send(send_text)
        elif choice_label:
            number = driver.choose(choice_label)
            if number is None:
                ok = False
                detail = f"menu item '{choice_label}' not found"
            else:
                driver.send(number)

        if ok and expect_any:
            hit, _ = driver.wait_for_any(expect_any, timeout) or (None, "")
            if hit is None:
                ok = False
                detail = f"none of {expect_any} seen (timeout {timeout:.0f}s)"
            else:
                last_marker = hit
        elif ok and expect:
            if not driver.wait_for(expect, timeout):
                ok = False
                detail = f"expected '{expect}' not seen (timeout {timeout:.0f}s)"
            else:
                last_marker = expect

        if not ok:
            last_marker = None  # state unknown — force prompt waits again
        # Reject check: after a successful expect, the step's output must NOT
        # contain the rejected text (e.g. "Export failed"). Catches errors the
        # loose "Press Enter" markers otherwise swallow silently.
        elif reject and driver.has_seen(reject, step_start):
            ok = False
            detail = f"rejected text '{reject}' appeared in output"

        if ok:
            print(f"  [PASS] {name}", flush=True)
        else:
            failed += 1
            print(f"  [FAIL] {name}  {detail}", flush=True)
            if prompt:
                print(f"         sent: {send_text!r}")

    return failed


def _create_nav_fixture() -> Path:
    """Seed one saved package so the nav pass can exercise the package screens.

    The pass runs in a clean checkout, where generated_tests/ holds no package.
    The fixture is removed in the finally block, whether the pass passes or not.
    """
    sys.path.insert(0, str(REPO_ROOT))
    from src.storage import get_storage

    package = get_storage().generated_tests_dir() / "_walkthrough_fixture"
    package.mkdir(parents=True, exist_ok=True)
    (package / "test_01_walkthrough.py").write_text("def test_01():\n    pass\n", encoding="utf-8")
    manifest = {
        "package_name": "_walkthrough_fixture",
        "created_at": "2026-12-02T00:00:00",
        "source_story": "Walkthrough fixture",
        "starting_url": "https://automationexercise.com/",
        "additional_urls": [],
        "provider": "openai-local",
        "model": "llama",
        "generated_test_files": ["test_01_walkthrough.py"],
        "page_object_files": [],
        "scrape_manifest_path": "",
        "reports": [],
        "evidence_paths": [],
        "run_results_count": 0,
        "last_run_at": "",
    }
    (package / "package_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return package


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pass",
        dest="pass_name",
        choices=["nav", "full", "all"],
        default="all",
        help="which walkthrough to run (default: all)",
    )
    args = parser.parse_args()

    # Driver's own stdout may be cp1252 on Windows — force UTF-8 so expected
    # markers (✓, —) can be echoed in FAIL/PASS lines.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = SNAPSHOT_DIR / f"cli_walkthrough_{ts}.log"
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

    passes = ["nav", "full"] if args.pass_name == "all" else [args.pass_name]
    total_failed = 0

    for pass_name in passes:
        steps = NAV_STEPS if pass_name == "nav" else FULL_STEPS
        fixture = _create_nav_fixture() if pass_name == "nav" else None
        driver = CliDriver(log_path)
        driver.start()
        try:
            total_failed += run_steps(driver, steps, f"PASS {pass_name.upper()}")
            if driver.proc and driver.proc.poll() is None:
                driver.stop()
        finally:
            driver.stop()
            if fixture is not None:
                shutil.rmtree(fixture, ignore_errors=True)

    print(f"\n===== Walkthrough complete: {total_failed} failed step(s) =====", flush=True)
    print(f"Full log: {log_path}", flush=True)
    if total_failed:
        print("Tip: check the log for the last prompts before the failure.")
    return 1 if total_failed else 0


if __name__ == "__main__":
    sys.exit(main())
