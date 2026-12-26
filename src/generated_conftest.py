"""The generated-test conftest: the fixture a generated package needs to run.

**This module is the template, and it travels inside the wheel** (t-1769, d-0251, d-0256). A
generated package is self-contained: without this file beside it, every test errors at setup with
``fixture 'evidence_tracker' not found``, and the package's page bounds (5 s per action, 30 s per
navigation) are missing too. The tracker's own bounds travel with the tracker; the package's did
not.

Two callers write it, both through :func:`install_into`:

* :class:`src.pipeline_writer.PipelineArtifactWriter` - at the generated_tests level of whatever
  storage root the run writes to, so every package below it has one;
* ``scripts/eval/eval_runner.py`` - for a custom ``--test-output`` directory.

The repository's own ``generated_tests/conftest.py`` imports this module, so the file a buyer gets
and the file this repo's generated suites use are the same code and cannot drift.

Evidence is written to <test_file_directory>/evidence/ so each test package
gets its own evidence folder alongside its tests.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page

from src.browser_utils import normalize_consent_mode
from src.evidence_tracker import JOURNEY_PROTOCOL, EvidenceTracker

# t-1063: the tracker carries on after a failed step and the conftest fails the
# test once, at its end. Both halves are needed, so both declare the same marker.
# A package with a new tracker and an old conftest would carry on and NEVER fail
# the test - a silent success. The fixture refuses to run when they disagree, and
# it registers ``tracker.journey_hooked`` - the hand-shake that lets the tracker
# carry on at all. A new tracker under a conftest that never registers therefore
# raises at the failed step instead of passing silently (t-1066). What the marker
# catches: drift between two versions that both carry the check, and a new
# conftest with an old tracker (which fails even earlier, at import).
CONFTEST_JOURNEY_PROTOCOL = "carry-on-2"

#: The bound every action and expectation in a generated test gets (t-1764, d-0252).
#:
#: Playwright's default is 30 s per call, so one generated step on a locator that no
#: longer matches could spend minutes before it failed - and a suite of ten of those
#: never finished. A generated test must fail in seconds and leave junit behind. Five
#: seconds is the number the tracker already uses for its own actions; navigation keeps
#: Playwright's 30 s because a slow first load is real, not a hang.
GENERATED_ACTION_TIMEOUT_MS = 5_000
GENERATED_NAVIGATION_TIMEOUT_MS = 30_000


def _bound_every_action(page: Page) -> None:
    """Give a page the package's default bounds, so no generated call is unbounded.

    This is the belt to the tracker's braces: the tracker bounds its own calls, and this
    bounds anything else the generated file (or the model that wrote it) calls directly -
    ``page.click(...)`` with no timeout, ``expect(...)`` with no timeout, a ``wait_for``
    with none. Called from the fixture, so every generated test gets it. A test double
    without these methods is left alone: a real Playwright ``Page`` always has both.
    """
    set_action = getattr(page, "set_default_timeout", None)
    set_navigation = getattr(page, "set_default_navigation_timeout", None)
    if callable(set_action):
        set_action(GENERATED_ACTION_TIMEOUT_MS)
    if callable(set_navigation):
        set_navigation(GENERATED_NAVIGATION_TIMEOUT_MS)


def _check_journey_protocol() -> None:
    """Fail loudly when the tracker and this conftest do not belong together."""
    if JOURNEY_PROTOCOL != CONFTEST_JOURNEY_PROTOCOL:
        raise RuntimeError(
            "evidence_tracker and conftest.py disagree about the journey protocol: "
            f"tracker={JOURNEY_PROTOCOL!r}, conftest={CONFTEST_JOURNEY_PROTOCOL!r}. "
            "A failed step would carry on and the test would never fail. "
            "Re-copy generated_tests/conftest.py from the same version as the tracker."
        )


@dataclass(frozen=True)
class _EvidenceRefs:
    condition_ref: str
    story_ref: str
    criterion: str = ""
    expected: str = ""


def _get_consent_mode(request: pytest.FixtureRequest) -> str:
    """Return the consent mode for this test: marker, module constant, env, default.

    ``normalise_generated_code`` writes ``CONSENT_MODE = "leave-as-is"`` into a
    generated test when the user chose leave-as-is. A test may also carry
    ``@pytest.mark.evidence(..., consent_mode="leave-as-is")`` or the runner may
    set ``TANCAT_CONSENT_MODE``. Anything missing or unknown falls back to
    auto-dismiss, the historical default.
    """
    mode: Any = None
    get_marker = getattr(getattr(request, "node", None), "get_closest_marker", None)
    if callable(get_marker):
        marker = get_marker("evidence")
        if marker is not None:
            mode = marker.kwargs.get("consent_mode")
    if not mode:
        mode = getattr(getattr(request, "module", None), "CONSENT_MODE", None)
    if not mode:
        mode = os.environ.get("TANCAT_CONSENT_MODE")
    return normalize_consent_mode(str(mode) if mode else None)


def _get_evidence_refs(request: pytest.FixtureRequest) -> _EvidenceRefs:
    """The test's evidence refs, plus the criterion it was generated for (t-1908).

    The criterion text and expected result come from the module-level
    ``EVIDENCE_CRITERIA`` mapping (written by the pipeline beside the test) for
    this condition_ref, or from decorator kwargs when present.
    """
    marker = request.node.get_closest_marker("evidence")
    if marker is None:
        condition_ref = "unknown"
        story_ref = "unknown"
        criterion = ""
        expected = ""
    else:
        condition_ref = str(marker.kwargs.get("condition_ref", "unknown"))
        story_ref = str(marker.kwargs.get("story_ref", "unknown"))
        criterion = str(marker.kwargs.get("criterion", "") or "")
        expected = str(marker.kwargs.get("expected", "") or "")
    module = getattr(request, "module", None)
    criteria_map = getattr(module, "EVIDENCE_CRITERIA", None) if module is not None else None
    if isinstance(criteria_map, dict):
        entry = criteria_map.get(condition_ref)
        if isinstance(entry, dict):
            criterion = criterion or str(entry.get("criterion", "") or "")
            expected = expected or str(entry.get("expected", "") or "")
    return _EvidenceRefs(
        condition_ref=condition_ref,
        story_ref=story_ref,
        criterion=criterion,
        expected=expected,
    )


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item: Any, call: Any) -> Any:
    """Attach per-phase reports on the node so fixtures can read pass/fail.

    t-1057: a failed step no longer ends its test. The tracker records the failed
    step and the journey carries on; this hook fails the test ONCE, at the end,
    with ``journey_summary()`` - the failed step, what it expected, what the
    browser reached, and what the later steps did. A raise in fixture teardown
    would be reported as an ERROR instead of a FAILED test, so the report is what
    carries it.
    """
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)

    if rep.when != "call":
        return
    tracker = getattr(item, "_evidence_tracker", None)
    if tracker is None or not _has_failed_step(tracker):
        return
    summary = tracker.journey_summary()
    if not summary:
        return
    if getattr(rep, "skipped", False):
        # d-0304: a skip over a failed step is not a clean skip - the test failed.
        summary = "Skipped by the test, but a step had already failed:\n" + summary
        rep.outcome = "failed"
        rep.longrepr = summary
    elif getattr(rep, "passed", False):
        rep.outcome = "failed"
        rep.longrepr = summary


def _has_failed_step(tracker: Any) -> bool:
    """True when the tracker recorded any failed step (d-0304)."""
    try:
        return bool(tracker.journey_failures())
    except Exception:
        return False


def _test_status(tracker: Any, rep_call: Any) -> str:
    """The status a test really earned: a failed step beats skipped and passed (d-0304)."""
    if _has_failed_step(tracker):
        return "failed"
    if rep_call is not None and getattr(rep_call, "skipped", False):
        return "skipped"
    if rep_call is not None and getattr(rep_call, "passed", False):
        return "passed"
    return "failed"


@pytest.fixture
def evidence_tracker(page: Page, request: pytest.FixtureRequest) -> Iterator[EvidenceTracker]:
    """Provide an EvidenceTracker instance for generated tests.

    Evidence is written to <test_file_directory>/evidence/ so each test package
    gets its own evidence folder alongside its tests.

    The test_package_dir is determined from the test file's location (not this
    conftest's location) so that each subdirectory under generated_tests/ that
    contains a test file gets its own isolated evidence folder.
    """
    _check_journey_protocol()
    _bound_every_action(page)
    refs = _get_evidence_refs(request)
    consent_mode = _get_consent_mode(request)

    # Determine the test file's directory (not this conftest's directory).
    # request.fspath is the path to the test file being run.
    # ``path`` is the test module's file as a ``pathlib.Path``; ``fspath`` is the same file in
    # pytest's older form, and is what this fixture used before. Read through ``getattr`` because
    # the stubs declare only ``path``.
    test_file = getattr(request, "path", None) or getattr(request, "fspath", "")
    test_package_dir = Path(str(test_file)).parent

    tracker = EvidenceTracker(
        page=page,
        test_name=request.node.name,
        condition_ref=refs.condition_ref,
        story_ref=refs.story_ref,
        test_package_dir=test_package_dir,
        criterion=refs.criterion,
        criterion_expected=refs.expected,
        consent_mode=consent_mode,
    )
    # t-1057: the report hook needs the tracker to fail the test once, at the end,
    # with what failed and what the later steps did.
    setattr(request.node, "_evidence_tracker", tracker)  # noqa: B010 - a pytest Item has no declared slot
    # t-1066: the hand-shake. The tracker only swallows a failed step when
    # something promises to fail the test afterwards; this hook is that promise.
    tracker.journey_hooked = True
    yield tracker

    rep_call = getattr(request.node, "rep_call", None)
    status = _test_status(tracker, rep_call)
    skip_reason = _skip_reason(rep_call) if status == "skipped" else ""
    tracker.write(status=status, skip_reason=skip_reason)

    # B-036 Phase 3 (AI-035): learn from a fully-passing run. The resolved
    # (action, description, locator, site) pairs are verified by execution —
    # feed them to the local RAG store (dedup'd, site-scoped) so the next
    # generation for the same site resolves faster. Guarded: learning must
    # never break the test run, and a repeat is a no-op hit bump.
    # ``RAG_ENABLED=0`` opts out of the RAG write leg. AI-059's explicit
    # ``AI059_DISABLE_AUTO_LEARN=1`` gate opts out of BOTH write legs while
    # preserving RAG reads for warm measurement legs.
    if (
        status == "passed"
        and os.environ.get("AI059_DISABLE_AUTO_LEARN", "0") != "1"
        and os.environ.get("RAG_ENABLED", "1") != "0"
    ):
        try:
            from src.rag_learn import learn_from_evidence

            learn_from_evidence(tracker.steps)
        except Exception:
            # learning is best-effort — never fail a passing test on it.
            # A repeat (dedup) is a silent hit bump; a failure means the
            # next run retries. See docs/plans/AI-035_B036_P3_plan.md §7.
            pass
    # AI-042: learn cross-site flow transitions from the same passing run
    # (login → dashboard → cart → checkout navigation shape generalizes
    # across sites even though locators don't). Same best-effort contract;
    # AI-059 disables this write leg explicitly to keep comparison legs
    # independent.
    if status == "passed" and os.environ.get("AI059_DISABLE_AUTO_LEARN", "0") != "1":
        try:
            from src.flow_memory import FlowMemoryStore

            FlowMemoryStore().learn_from_evidence(tracker.steps)
        except Exception:
            pass


def _skip_reason(rep: Any) -> str:
    """The pytest skip reason from a call report, as plain text."""
    longrepr = getattr(rep, "longrepr", None)
    if isinstance(longrepr, tuple) and len(longrepr) >= 3:
        reason = str(longrepr[2]).strip()
    else:
        reason = str(getattr(rep, "longreprtext", "") or longrepr or "")
        lines = [line.strip() for line in reason.splitlines() if line.strip()]
        reason = lines[-1] if lines else ""
    if reason.startswith("Skipped:"):
        reason = reason.split("Skipped:", 1)[1].strip()
    return reason


def _item_outcome(item: Any) -> tuple[str, float, str, str]:
    """(status, duration, error text, skip reason) for one pytest item."""
    reps = {when: getattr(item, f"rep_{when}", None) for when in ("setup", "call", "teardown")}
    duration = sum(float(getattr(rep, "duration", 0.0) or 0.0) for rep in reps.values() if rep is not None)
    error = ""
    for when in ("setup", "call", "teardown"):
        rep = reps[when]
        if rep is not None and getattr(rep, "failed", False):
            error = str(getattr(rep, "longrepr", ""))[:2000]
            break
    setup, call, teardown = reps["setup"], reps["call"], reps["teardown"]
    if setup is not None and getattr(setup, "failed", False):
        return "error", duration, error, ""
    if call is not None and getattr(call, "skipped", False):
        return "skipped", duration, error, _skip_reason(call)
    if call is not None and getattr(call, "failed", False):
        return "failed", duration, error, ""
    if teardown is not None and getattr(teardown, "failed", False):
        return "error", duration, error, ""
    return "passed", duration, error, ""


_SESSION_STARTED_AT: float | None = None


def pytest_sessionstart(session: Any) -> None:
    """Wall-clock start of this pytest run, for one duration convention."""
    global _SESSION_STARTED_AT
    _SESSION_STARTED_AT = time.monotonic()


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    """j-0439: after a run, the package's report and manifest tell the truth.

    A generated package used to keep its generation-time report for ever - a run of 3 failed /
    9 skipped still showed 12 Unknown, Duration 0.00s and COVERED, and the manifest still said
    run_results_count 0 (d-0303). This refreshes report.html and package_manifest.json from the
    run's own results. Best effort: a reporting problem never turns a finished run into a failed
    one; a directory with no package_manifest.json is left alone.
    """
    _ = exitstatus  # pytest's hook argument; the refresh does not depend on the exit code
    if os.environ.get("AITEST_SKIP_PACKAGE_REFRESH", "") == "1":
        # t-2158: a filtered / failed-only / self-heal iteration must not rewrite
        # the package's full snapshot; the service or heal records the full
        # merged result after the subprocess.
        return
    try:
        items = list(getattr(session, "items", []) or [])
        if not items:
            return
        first_path = getattr(items[0], "path", None)
        if first_path is None:
            return
        package_dir = Path(str(first_path)).resolve().parent
        if not (package_dir / "package_manifest.json").is_file():
            return
        results = []
        for item in items:
            status, duration, error, skip_reason = _item_outcome(item)
            file_path = getattr(getattr(item, "path", None), "name", "") or ""
            results.append(
                {
                    "name": item.name,
                    "status": status,
                    "duration": duration,
                    "error_message": error,
                    "file_path": file_path,
                    "skip_reason": skip_reason,
                }
            )
        from src.package_report import refresh_package_after_run

        wall_duration = time.monotonic() - _SESSION_STARTED_AT if _SESSION_STARTED_AT is not None else None
        refresh_package_after_run(package_dir, results, wall_duration_s=wall_duration)
    except Exception:
        # The report is a courtesy after the run; the run's own result is what counts.
        pass


# ---------------------------------------------------------------------------
# Writing it into a package
# ---------------------------------------------------------------------------

#: The name a package needs. Pytest discovers ``conftest.py`` beside the tests.
CONFTEST_NAME = "conftest.py"


def install_into(directory: str | Path, *, source: str | None = None) -> str:
    """Write this template into *directory* unless a conftest is already there.

    Returns what happened, so a caller can log it:

    ``"written"``
        there was no conftest and the template is now in place;
    ``"kept"``
        a conftest already existed and was **left alone** - a buyer's own file is not ours to
        overwrite, and neither is a repo's;
    ``"failed"``
        the directory could not be written; the caller's run continues (a missing conftest is
        reported when the tests run, not raised here).

    *source* is the file to copy from; by default this module's own source, which is what makes the
    written file the same template the repository uses.
    """
    target = Path(directory) / CONFTEST_NAME
    if target.exists():
        return "kept"
    origin = Path(source) if source else Path(__file__)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(origin.read_text(encoding="utf-8"), encoding="utf-8")
    except OSError:
        return "failed"
    return "written"


__all__ = [
    "CONFTEST_JOURNEY_PROTOCOL",
    "CONFTEST_NAME",
    "GENERATED_ACTION_TIMEOUT_MS",
    "GENERATED_NAVIGATION_TIMEOUT_MS",
    "evidence_tracker",
    "install_into",
    "pytest_runtest_makereport",
    "pytest_sessionfinish",
    "pytest_sessionstart",
]
