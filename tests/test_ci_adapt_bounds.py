"""t-1763 / d-0254: a repair must end, and must leave the tree as it found it when it cannot prove itself.

The real run on 2026-12-11 patched the right locator, then hung: the repaired test never returned,
no receipt was written and nothing was reverted, so the patch stayed on disk until a human restored
it. `subprocess.run(timeout=300)` was the only bound, and it does not release while the hung
pytest's browser children hold the pipes.

One test per rule:

1. a re-run that hangs is killed at the bound;
2. the file comes back byte for byte when verification cannot prove the patch;
3. ``adaptation.json`` records the timeout and the restore;
4. an unclassified selector-table line is left alone;
5. the re-run carries a per-test bound as well as the wall clock;
6. a passing re-run still keeps its patch, and a red one still reverts.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from action.adapt import (
    TIMED_OUT,
    VERIFY_TEST_TIMEOUT_S,
    VERIFY_TIMEOUT_S,
    AdaptationReport,
    adapt_package,
    failure_excerpt,
    main,
    pytest_command,
    run_bounded,
    write_receipt,
)

NEW = 'a[href="/products.html"]'
OLD = 'a[href="/nope"]'


def _junit(tmp_path: Path, test: str = "test_01") -> Path:
    path = tmp_path / "junit.xml"
    suite = ET.Element("testsuite", {"tests": "1"})
    case = ET.SubElement(suite, "testcase", {"name": test, "classname": "pkg"})
    ET.SubElement(case, "failure", {"message": f"waiting for locator('{OLD}')"}).text = "log"
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=False)
    return path


def _package(tmp_path: Path, *, crlf: bool = False) -> Path:
    """A package whose failing locator appears on a classified line and in a selector table."""
    pkg = tmp_path / "test_pkg"
    (pkg / "pages").mkdir(parents=True)
    classified = (
        f"class HomePage:\n    def click_products(self):\n        self.tracker.click('{OLD}', label='products')\n"
    )
    if crlf:
        classified = classified.replace("\n", "\r\n")
    (pkg / "pages" / "home_page.py").write_bytes(classified.encode("utf-8"))
    # The line the engine never classified: a selector table, not a step.
    (pkg / "pages" / "selectors.py").write_bytes(f'SELECTOR_MAP = {{"{OLD}": "products"}}\n'.encode())
    (pkg / "test_main.py").write_text("def test_01(page):\n    pass\n", encoding="utf-8")
    (pkg / "package_manifest.json").write_text(
        json.dumps({"starting_url": "http://127.0.0.1:9999/index.html"}), encoding="utf-8"
    )
    return pkg


def _elements() -> list[dict[str, object]]:
    return [
        {"selector": NEW, "role": "link", "text": "products", "tag": "a", "is_visible": True},
        {"selector": "h2", "role": "heading", "text": "Product category listing page", "tag": "h2", "is_visible": True},
    ]


# ---------------------------------------------------------------------------
# Rule 1: the re-run always ends
# ---------------------------------------------------------------------------


#: A child that starts a grandchild holding the same stdout pipe, then waits. Killing only the
#: direct child leaves the grandchild holding the pipe - the shape that made the 2026-12-11 run
#: never return.
_HANG_SCRIPT = (
    "import subprocess, sys, time\n"
    "subprocess.run([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
    "time.sleep(600)\n"
)


def test_a_hung_child_tree_is_killed_at_the_bound() -> None:
    """Rule 1: a sleeping process tree must not hold the engine - it is killed at the bound."""
    started = time.monotonic()
    rc, tail = run_bounded([sys.executable, "-c", _HANG_SCRIPT], timeout=5)
    elapsed = time.monotonic() - started

    assert rc == TIMED_OUT, f"a hung re-run answered {rc} instead of timing out: {tail}"
    assert elapsed < 60, f"the bound did not end the run: {elapsed:.1f}s"
    assert "killed at the 5s bound" in tail


def test_a_child_that_finishes_reports_its_own_exit_code() -> None:
    """The bound must not change an ordinary answer."""
    rc, _tail = run_bounded([sys.executable, "-c", "print('fine')"], timeout=60)
    assert rc == 0

    rc, _tail = run_bounded([sys.executable, "-c", "raise SystemExit(3)"], timeout=60)
    assert rc == 3


def test_the_rerun_carries_a_per_test_timeout() -> None:
    """Rule 5: an ordinary slow test must fail rather than hang, before the wall clock matters."""
    cmd = pytest_command(Path("pkg"), "test_01", Path("."))

    assert f"--timeout={VERIFY_TEST_TIMEOUT_S}" in cmd
    assert 30 <= VERIFY_TEST_TIMEOUT_S <= 600, "the per-test bound must be a sane number of seconds"
    assert VERIFY_TIMEOUT_S > VERIFY_TEST_TIMEOUT_S, "the wall bound must outlast a single test's bound"


# ---------------------------------------------------------------------------
# Rules 2 and 3: revert byte for byte, and record it
# ---------------------------------------------------------------------------


def test_the_file_is_restored_byte_for_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = _package(tmp_path, crlf=True)
    source = pkg / "pages" / "home_page.py"
    before = source.read_bytes()
    monkeypatch.setattr("action.adapt.scrape_elements", lambda url: _elements())
    monkeypatch.setattr("action.adapt.run_single_test", lambda pkg, test, root: (TIMED_OUT, "killed"))

    adapt_package(pkg, _junit(tmp_path))

    assert source.read_bytes() == before, "the file did not come back byte for byte"


def test_the_receipt_records_the_timeout_and_the_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = _package(tmp_path)
    source = pkg / "pages" / "home_page.py"
    before = source.read_bytes()
    monkeypatch.setattr("action.adapt.scrape_elements", lambda url: _elements())
    monkeypatch.setattr("action.adapt.run_single_test", lambda pkg, test, root: (TIMED_OUT, "killed"))

    rc = main(["--package", str(pkg), "--junit", str(_junit(tmp_path)), "--repo-root", str(tmp_path)])

    receipt = json.loads((pkg / "adaptation.json").read_text(encoding="utf-8"))
    entry = receipt["candidates"][0]

    assert rc == 1, "a timed-out repair must not report success"
    assert entry["status"] == "timed-out"
    assert entry["verification"] == "timed out"
    assert OLD in entry["failure"], "the receipt does not carry the failure it worked from"
    assert entry["why"]["tier_meaning"], "the receipt does not say why this candidate was chosen"
    assert entry["patch"]["before"] == OLD and entry["patch"]["after"] == NEW
    assert entry["restored_sha256"] == hashlib.sha256(before).hexdigest()
    assert entry["restored_matches_original"] is True
    assert receipt["summary"]["timed_out"] == 1
    assert receipt["bounds"]["wall_seconds"] == VERIFY_TIMEOUT_S
    assert source.read_bytes() == before


# ---------------------------------------------------------------------------
# Rule 4: the unclassified line is left alone
# ---------------------------------------------------------------------------


def test_the_unclassified_selector_table_line_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """d-0254 patched a selector-table line it had not classified. It is now untouched."""
    pkg = _package(tmp_path)
    table = pkg / "pages" / "selectors.py"
    table_before = table.read_bytes()
    monkeypatch.setattr("action.adapt.scrape_elements", lambda url: _elements())
    monkeypatch.setattr("action.adapt.run_single_test", lambda pkg, test, root: (0, "1 passed"))

    report = adapt_package(pkg, _junit(tmp_path))

    assert report.summary["adapted"] == 1
    assert NEW in (pkg / "pages" / "home_page.py").read_text(encoding="utf-8")
    assert table.read_bytes() == table_before, "a line the repair never classified was edited"
    assert report.candidates[0]["patch"]["scope"] == "the classified line only"


# ---------------------------------------------------------------------------
# Rule 6: the two ordinary endings still behave
# ---------------------------------------------------------------------------


def test_a_successful_repair_keeps_the_patch_and_records_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = _package(tmp_path)
    source = pkg / "pages" / "home_page.py"
    monkeypatch.setattr("action.adapt.scrape_elements", lambda url: _elements())
    monkeypatch.setattr("action.adapt.run_single_test", lambda pkg, test, root: (0, "1 passed"))

    adapt_package(pkg, _junit(tmp_path), receipt_path=pkg / "adaptation.json")

    entry = json.loads((pkg / "adaptation.json").read_text(encoding="utf-8"))["candidates"][0]
    assert entry["verification"] == "kept"
    assert "restored_sha256" not in entry
    assert entry["patched_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert NEW in source.read_text(encoding="utf-8")


def test_a_failing_rerun_reverts_and_records_the_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = _package(tmp_path)
    source = pkg / "pages" / "home_page.py"
    before = source.read_bytes()
    monkeypatch.setattr("action.adapt.scrape_elements", lambda url: _elements())
    monkeypatch.setattr("action.adapt.run_single_test", lambda pkg, test, root: (1, "AssertionError: wrong page"))

    adapt_package(pkg, _junit(tmp_path), receipt_path=pkg / "adaptation.json")

    entry = json.loads((pkg / "adaptation.json").read_text(encoding="utf-8"))["candidates"][0]
    assert entry["verification"] == "reverted"
    assert entry["restored_sha256"] == hashlib.sha256(before).hexdigest()
    assert source.read_bytes() == before


# ---------------------------------------------------------------------------
# The receipt exists because it is written, not because the run finished
# ---------------------------------------------------------------------------


def test_a_receipt_written_after_each_candidate_survives_an_interruption(
    tmp_path: Path,
) -> None:
    """The 2026-12-11 run left no receipt at all. A receipt written per candidate cannot be lost."""
    receipt = tmp_path / "adaptation.json"
    report = AdaptationReport(package="p", url="", generated_at="now")
    report.candidates.append({"test": "test_01", "status": "adapted"})

    write_receipt(report, receipt)

    assert json.loads(receipt.read_text(encoding="utf-8"))["candidates"][0]["test"] == "test_01"


# ---------------------------------------------------------------------------
# A revert says why (t-1787, A20 re-run 2026-12-12)
# ---------------------------------------------------------------------------

#: The shape the A20 re-run produced: the failure detail, then pytest's warnings summary,
#: then the short summary. Keeping the last lines of the whole stream kept the warnings.
_PYTEST_FAILURE_WITH_WARNINGS = """\
=========================== FAILURES ===========================
________________________ test_01 ________________________
    def test_01(page):
>       assert page.url.endswith("/products.html")
E       AssertionError: landed on the home page
E       assert False

test_main.py:5: AssertionError
=============================== warnings summary ===============================
..\\..\\site-packages\\pytest_asyncio\\plugin.py:14
  PytestDeprecationWarning: the asyncio fixture loop scope is unset
  The event loop scope for asynchronous fixtures will default to the fixture scope.
    warnings.warn(PytestDeprecationWarning(_DEFAULT_FIXTURE_LOOP_SCOPE_UNSET))
-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
=========================== short test summary info ===========================
FAILED test_main.py::test_01 - AssertionError: landed on the home page
========================= 1 failed in 0.12s =========================
"""


def test_the_excerpt_drops_the_warnings_block_and_keeps_the_failure() -> None:
    excerpt = failure_excerpt(_PYTEST_FAILURE_WITH_WARNINGS)

    assert "FAILED test_main.py::test_01" in excerpt
    assert "AssertionError: landed on the home page" in excerpt
    assert "warnings summary" not in excerpt
    assert "PytestDeprecationWarning" not in excerpt
    assert "-- Docs:" not in excerpt


def test_a_reverted_repair_names_the_failing_test_and_its_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A20, 2026-12-12: the receipt's tail was 300 characters of warnings and no reason."""
    pkg = _package(tmp_path)
    monkeypatch.setattr("action.adapt.scrape_elements", lambda url: _elements())
    monkeypatch.setattr(
        "action.adapt.run_single_test",
        lambda package, test, root: (1, _PYTEST_FAILURE_WITH_WARNINGS),
    )

    adapt_package(pkg, _junit(tmp_path), receipt_path=pkg / "adaptation.json")

    entry = json.loads((pkg / "adaptation.json").read_text(encoding="utf-8"))["candidates"][0]
    why = entry["why_reverted"]
    assert entry["verification"] == "reverted"
    assert why["test"], "the receipt must name the failing test"
    assert "test_01" in why["test"]
    assert "AssertionError: landed on the home page" in why["message"]
    assert why["test"] in entry["message"], "the reader of message alone must see the test too"
    assert "warnings summary" not in entry["re_run"]["tail"]
    assert "PytestDeprecationWarning" not in entry["re_run"]["tail"]
