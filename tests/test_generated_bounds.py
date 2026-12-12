"""t-1764 (d-0252): a generated test is bounded, and its failure still leaves junit.

Two halves of the same promise:

- the package's conftest gives every page a default action bound, so a generated call
  the model wrote without a timeout - `page.click(...)`, `expect(...)` - cannot wait for
  Playwright's 30 s default per call;
- a test that hits the bound fails normally, which means junit and the evidence sidecar
  are written. The run is complete evidence, not nothing.
"""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from src.code_validator import validate_generated_locator_quality

# t-1769: the conftest's code lives in the shipped template (the wheel carries it), and
# generated_tests/conftest.py imports it. The guard reads the file that ships.
CONFTEST = Path(__file__).resolve().parent.parent / "src" / "generated_conftest.py"


def test_the_generated_package_bounds_every_action() -> None:
    text = CONFTEST.read_text(encoding="utf-8")

    assert "GENERATED_ACTION_TIMEOUT_MS = 5_000" in text
    assert "GENERATED_NAVIGATION_TIMEOUT_MS = 30_000" in text
    assert "set_action(GENERATED_ACTION_TIMEOUT_MS)" in text
    assert "set_navigation(GENERATED_NAVIGATION_TIMEOUT_MS)" in text
    assert "_bound_every_action(page)" in text, "the fixture must call it, or no generated page is bounded"

    repo_conftest = (Path(__file__).resolve().parent.parent / "generated_tests" / "conftest.py").read_text(
        encoding="utf-8"
    )
    assert "from src.generated_conftest import *" in repo_conftest, (
        "this repository's own generated suite must import the same template"
    )


def test_an_unbounded_wait_in_generated_code_is_refused() -> None:
    """Playwright reads `timeout=0` as wait forever, and `time.sleep` blocks the thread."""
    forever = validate_generated_locator_quality('page.fill("#email", "x", timeout=0)')
    assert forever is not None and "timeout=0" in forever

    sleeping = validate_generated_locator_quality("import time\ntime.sleep(5)")
    assert sleeping is not None and "time.sleep" in sleeping

    bounded = validate_generated_locator_quality('page.click("#go", timeout=5000)')
    assert bounded is None


def test_a_timed_out_test_still_writes_junit(tmp_path: Path) -> None:
    """A bound that fires is a normal failure: junit records it, so the run is evidence."""
    test_file = tmp_path / "test_bound.py"
    test_file.write_text(
        "import pytest\n"
        "from playwright.sync_api import TimeoutError as PlaywrightTimeout\n"
        "\n"
        "def test_it_hits_the_bound():\n"
        "    raise PlaywrightTimeout('Locator.fill: Timeout 5000ms exceeded.')\n",
        encoding="utf-8",
    )
    junit = tmp_path / "junit.xml"

    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q", "-p", "no:cacheprovider", f"--junitxml={junit}"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert junit.is_file(), "a bounded failure wrote no junit - the run left no evidence"
    root = ET.parse(junit).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "1"
    assert suite.get("failures") == "1"
    case = suite.find("testcase")
    assert case is not None
    failure = case.find("failure")
    assert failure is not None
    message = failure.get("message") or ""
    assert "Timeout 5000ms exceeded" in message, "the junit must name the bound that fired"
