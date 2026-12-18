"""eval_metrics.py — Metric computation for the Phase 5 evaluation harness.

Pure functions — no browser, no LLM, no I/O. Consumes structured results
from golden_validator.py and produces metric scores.

Metrics:
  - Placeholder resolution accuracy
  - Generated test pass rate
  - False positive rate
  - Skeleton generation completeness
  - Generation duration (wall-clock, per story)
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ResolutionResult:
    """Single placeholder resolution outcome."""

    action: str
    description: str
    expected_locator: str
    tolerance_selectors: list[str]
    generated_locator: str | None  # None = skip/unresolved
    matched: bool  # True if generated_locator is in [expected, *tolerances]
    # Gate 2 (B-093): the criterion this placeholder belongs to, so the
    # runner can attribute a false green to the test function of its own
    # criterion instead of the whole story.
    criterion_index: int | None = None
    # How strongly the criterion's own test verified this ASSERT, when
    # measured on the emitted code. From B-100 part 3 this is the pipeline's
    # own verdict mapped onto the harness vocabulary
    # (see golden_validator._STATUS_TO_VERIFICATION):
    # "golden" | "subject" (verified_by_element) | "page"
    # (verified_by_page_arrival) | "unverified" | None (non-ASSERT rows).
    verification: str | None = None
    # Why the criterion is unverified; empty when it was verified. A missing
    # product verdict always fills this (B-100: never say unverified silently).
    verification_reason: str = ""
    # t-1183 (owner's word, 2026-11-02: "2 go for truth"): what GATE 2 counts as
    # verified. Deliberately stricter than `verification`, which stays the
    # product's own view (B-100). True only when the element the tool says it
    # checked IS the golden or a declared tolerance, or when the key marks the
    # criterion ``criterion_kind: page`` and the tool verified it by page arrival.
    # A "verified by element" verdict for some other element is the tool marking
    # its own homework; gate 2 must be able to see it.
    gate2_verified: bool = False
    #: What the pipeline's verdict says it checked (for the record and the report).
    checked_element: str = ""


@dataclass
class StoryResult:
    """Complete evaluation result for one story."""

    story_id: str
    site: str
    total_criteria: int
    criteria_with_skeletons: int
    resolutions: list[ResolutionResult] = field(default_factory=list)
    tests_executed: int = 0
    tests_passed: int = 0
    # t-1240: checks the tool could not verify because it had no evidence. A
    # skip is an outcome, and the report says it out loud - a pass rate that
    # ignored them would read as if every check had run.
    tests_skipped: int = 0
    tests_false_positive: int = 0
    # d-0050: which source produced the counts above - "junit" (the XML the
    # runner receives), "log" (pytest's final summary line only), or "none".
    # A zero without this cannot be told apart from a parse miss.
    tests_count_source: str = ""
    generation_duration_s: float = 0.0
    # B-061: True when the pytest subprocess was killed by its timeout. A
    # timed-out run must never render as "Tests: 0" — that is indistinguishable
    # from "no test files persisted".
    tests_timed_out: bool = False
    # d-0084: a killed run is evidence, not absence. These four carry what the
    # kill actually left behind, so "killed after 4 of 10" cannot read as "zero
    # tests ran": tests_failed is the count the record used to lose, tests_not_run
    # is everything the file carried that never got to report, and the clock pair
    # names WHICH limit fired and for how long (746 s against 730 s, sayable).
    # t-1163: None means "the run did not record this", which is not the same as
    # zero - a re-score on older evidence must say absent, never invent a clean 0.
    tests_failed: int | None = None
    tests_not_run: int | None = None
    tests_collected: int | None = None
    tests_kill_clock: str = ""
    tests_kill_limit_s: float | None = None
    tests_kill_elapsed_s: float | None = None
    # B-097: per-test resolved/unresolved placeholder counts for tests that were
    # skipped as a whole. Each entry: {"test_name", "resolved", "unresolved",
    # "total"}. Empty when every test fully resolved.
    test_resolution_counts: list[dict[str, Any]] = field(default_factory=list)
    # e2e (j-0480): results from the buyer product path. Existing modes leave
    # these at their defaults; the to_dict/from_dict round-trip keeps them.
    conditions_total: int = 0
    conditions_covered: int = 0
    conditions: list[dict[str, Any]] = field(default_factory=list)
    criterion_test_names: list[str] = field(default_factory=list)
    criterion_outcomes: list[str] = field(default_factory=list)
    conditions_aligned: bool = True
    tests_generated: int = 0
    tests_errors: int = 0
    execution_duration_s: float = 0.0
    total_wall_s: float = 0.0
    e2e_status: str = ""
    e2e_error: str = ""


@dataclass
class HarnessReport:
    """Aggregated report across all stories."""

    stories: list[StoryResult] = field(default_factory=list)
    # B-101 scout t-0316: step/expected-result ALIGNMENT, a report/warn figure
    # (never pass/fail). Serialized dict from eval_alignment.AlignmentReport;
    # None when a run did not compute it (older reports). See eval_alignment.
    alignment: dict[str, Any] | None = None

    @property
    def total_placeholders(self) -> int:
        return sum(len(s.resolutions) for s in self.stories)

    @property
    def correct_resolutions(self) -> int:
        return sum(r.matched for s in self.stories for r in s.resolutions)

    @property
    def total_tests_executed(self) -> int:
        return sum(s.tests_executed for s in self.stories)

    @property
    def total_tests_passed(self) -> int:
        return sum(s.tests_passed for s in self.stories)

    @property
    def total_skipped(self) -> int:
        """t-1240: checks not run for want of evidence, across every story."""
        return sum(s.tests_skipped for s in self.stories)

    @property
    def total_false_positives(self) -> int:
        return sum(s.tests_false_positive for s in self.stories)

    @property
    def total_conditions(self) -> int:
        return sum(s.conditions_total for s in self.stories)

    @property
    def total_conditions_covered(self) -> int:
        return sum(s.conditions_covered for s in self.stories)

    def conditions_coverage(self) -> float:
        """% of product-path conditions that have at least one generated test."""
        if not self.total_conditions:
            return 0.0
        return self.total_conditions_covered / self.total_conditions * 100

    @property
    def total_tests_generated(self) -> int:
        return sum(s.tests_generated for s in self.stories)

    @property
    def total_tests_failed(self) -> int:
        return sum(int(s.tests_failed or 0) for s in self.stories)

    @property
    def total_tests_errors(self) -> int:
        return sum(s.tests_errors for s in self.stories)

    def mean_execution_duration(self) -> float:
        if not self.stories:
            return 0.0
        return sum(s.execution_duration_s for s in self.stories) / len(self.stories)

    @property
    def tests_count_source(self) -> str:
        """d-0050: which source produced the test counts, across every story.

        The per-story values are "junit" (the XML the runner received), "log"
        (pytest's final summary line only) or "none". A report whose stories
        recorded no source - an older baseline, say - reads "none" rather than
        raising: the count is still shown, and the absence of a source is said
        beside it instead of a bare zero passing for data.
        """
        sources = sorted({s.tests_count_source for s in self.stories if s.tests_count_source})
        if not sources:
            return "none"
        if len(sources) == 1:
            return sources[0]
        return "mixed (" + ", ".join(sources) + ")"

    def resolution_accuracy(self) -> float:
        """% of placeholders that resolved to the correct locator."""
        if not self.total_placeholders:
            return 0.0
        return self.correct_resolutions / self.total_placeholders * 100

    def test_pass_rate(self) -> float:
        """% of generated tests that passed when executed."""
        if not self.total_tests_executed:
            return 0.0
        return self.total_tests_passed / self.total_tests_executed * 100

    def false_positive_rate(self) -> float:
        """% of tests that passed but verified nothing (B-093 gate 2)."""
        if not self.total_tests_executed:
            return 0.0
        return self.total_false_positives / self.total_tests_executed * 100

    def _verification_counts(self) -> dict[str, int]:
        """ASSERT placeholders by how strongly the generated test verified them."""
        counts = {"golden": 0, "subject": 0, "page": 0, "unverified": 0}
        for s in self.stories:
            for r in s.resolutions:
                if r.action != "ASSERT":
                    continue
                key = r.verification or "unverified"
                counts[key] = counts.get(key, 0) + 1
        return counts

    @property
    def verified_by_element(self) -> int:
        """ASSERTs matched to the golden element or to a distinctive element."""
        c = self._verification_counts()
        return c["golden"] + c["subject"]

    @property
    def verified_by_page(self) -> int:
        """ASSERTs verified by reaching the expected page (URL assertion)."""
        return self._verification_counts()["page"]

    @property
    def unverified_asserts(self) -> int:
        """ASSERTs the generated test did not provably verify."""
        return self._verification_counts()["unverified"]

    def skeleton_completeness(self) -> float:
        """% of criteria that produced a skeleton test function."""
        total = sum(s.total_criteria for s in self.stories)
        if not total:
            return 0.0
        return sum(s.criteria_with_skeletons for s in self.stories) / total * 100

    def mean_generation_duration(self) -> float:
        """Mean pipeline wall-clock time per story in seconds."""
        if not self.stories:
            return 0.0
        return sum(s.generation_duration_s for s in self.stories) / len(self.stories)

    def to_summary(self) -> str:
        """Human-readable summary table."""
        vc = self._verification_counts()
        lines = [
            "=" * 70,
            "EVALUATION HARNESS REPORT",
            "=" * 70,
            "",
            f"  Stories evaluated:        {len(self.stories)}",
            f"  Total placeholders:       {self.total_placeholders}",
            f"  Correct resolutions:      {self.correct_resolutions}",
            f"  Resolution accuracy:      {self.resolution_accuracy():.1f}%",
            "",
            "  ASSERT verification (B-093 gate 2):",
            f"    by element (golden)              {vc['golden']}",
            f"    by element (pipeline verdict)    {vc['subject']}",
            f"    by page arrival (URL assertion)  {vc['page']}",
            f"    unverified                       {vc['unverified']}",
            "",
            f"  Tests executed:           {self.total_tests_executed} (count source: {self.tests_count_source})",
            f"  Tests passed:             {self.total_tests_passed}",
        ]
        timed_out = [s for s in self.stories if s.tests_timed_out]
        if timed_out:
            # B-061/d-0084: a timeout is NOT "zero tests ran". Say so explicitly,
            # and say how much of the story the kill cut off - the tests that ran
            # are real outcomes and they ARE in the totals above.
            ids = ", ".join(s.story_id for s in timed_out)
            ran = sum(s.tests_executed for s in timed_out)
            failed_ran = sum(s.tests_failed or 0 for s in timed_out)
            never_ran = sum(s.tests_not_run or 0 for s in timed_out)
            recorded = all(s.tests_failed is not None and s.tests_not_run is not None for s in timed_out)
            detail = (
                f"{ran} test(s) ran ({failed_ran} failed), {never_ran} not run"
                if recorded
                else f"{ran} test(s) ran; failed/not-run counts not recorded in this run"
            )
            clocks = {s.tests_kill_clock for s in timed_out if s.tests_kill_clock}
            clock_text = f"the {'/'.join(sorted(clocks))} clock" if clocks else "a pytest clock (not recorded)"
            lines.append(
                f"  Tests killed:             {len(timed_out)} story run(s) killed by "
                f"{clock_text}: {ids} - {detail}; the ones that ran ARE counted in the totals above"
            )
        if self.alignment:
            # B-101: report/warn only - a rate, never a verdict.
            lines.append("")
            lines.append("  Step/expected-result alignment (report only):")
            lines.append(
                f"    {self.alignment.get('mismatched', 0)} of {self.alignment.get('assert_steps', 0)} ASSERT steps are specificity-misaligned"
            )
            lines.append(
                f"      (OPEN+DIRECT {self.alignment.get('open_direct', 0)}, "
                f"FIXED+PROPERTY {self.alignment.get('fixed_property', 0)}, "
                f"{self.alignment.get('rate_pct', 0.0)}%)"
            )
        lines += [f"  Checks skipped (no evidence): {self.total_skipped}"]
        if self.total_conditions or self.total_tests_generated:
            lines += [
                "",
                "  E2E product path:",
                f"    Conditions covered:       {self.total_conditions_covered}/{self.total_conditions} ({self.conditions_coverage():.1f}%)",
                f"    Tests generated:          {self.total_tests_generated}",
                f"    Tests failed/errors:      {self.total_tests_failed}/{self.total_tests_errors}",
                f"    Mean execution duration:  {self.mean_execution_duration():.1f}s",
            ]
        if self.total_skipped:
            # t-1240: a pass rate printed alone over a set that included skips
            # reads as the whole story. Say what the figure covers.
            lines += [
                f"  Test pass rate:           {self.test_pass_rate():.1f}% of the tests that RAN"
                f" - {self.total_skipped} check(s) were not run for want of evidence and are not in that figure",
            ]
        else:
            lines += [f"  Test pass rate:           {self.test_pass_rate():.1f}%"]
        lines += [
            "  Pass-rate note:           page-arrival mismatches now fail honestly; expected: gate 1 unchanged (not measured in this run); gate 2 stays clean because a failing test cannot be a hollow pass (a false green requires the test to pass).",
            f"  False positives:          {self.total_false_positives}",
            f"  False positive rate:      {self.false_positive_rate():.1f}%",
            "",
            f"  Skeleton completeness:    {self.skeleton_completeness():.1f}%",
            f"  Mean gen. duration:       {self.mean_generation_duration():.1f}s",
            "",
            "-" * 70,
            "PER-STORY BREAKDOWN",
            "-" * 70,
        ]
        for s in self.stories:
            acc = sum(r.matched for r in s.resolutions) / len(s.resolutions) * 100 if s.resolutions else 0.0
            lines.append(f"  {s.story_id} ({s.site}):")
            lines.append(
                f"    Placeholders: {len(s.resolutions)} correct={sum(r.matched for r in s.resolutions)}/{len(s.resolutions)} ({acc:.0f}%)"
            )
            if s.tests_timed_out:
                elapsed = f" at {s.tests_kill_elapsed_s:g}s" if s.tests_kill_elapsed_s is not None else ""
                limit = f" (limit {s.tests_kill_limit_s:g}s)" if s.tests_kill_limit_s is not None else ""
                if s.tests_failed is None or s.tests_not_run is None:
                    # t-1163: absent is said, never rendered as a clean zero.
                    counts = f"{s.tests_executed} ran, failed/not-run not recorded"
                else:
                    counts = f"{s.tests_executed} ran, {s.tests_failed} failed, {s.tests_not_run} not run"
                head = (
                    f"KILLED by the {s.tests_kill_clock} clock" if s.tests_kill_clock else "KILLED (clock not recorded)"
                )
                lines.append(f"    Tests:        {head}{elapsed}{limit} - {counts}")
            else:
                lines.append(
                    f"    Tests:        {s.tests_executed} passed={s.tests_passed} "
                    f"skipped={s.tests_skipped} false_pos={s.tests_false_positive} "
                    f"count_source={s.tests_count_source or 'none'}"
                )
            # B-097: a skipped test hides all its resolved steps; name the split.
            partial = [c for c in s.test_resolution_counts if c.get("unresolved")]
            if partial:
                rendered = "; ".join(f"{c['test_name']} {c['resolved']}/{c['total']} resolved" for c in partial)
                lines.append(f"    Partial:      {rendered}")
            # B-100: a count hides why a criterion is unverified; name the
            # reason in the human summary, not only in the JSON.
            seen_reasons: set[tuple[str, str]] = set()
            for r in s.resolutions:
                if r.action != "ASSERT" or (r.verification or "unverified") != "unverified":
                    continue
                key = (r.description, r.verification_reason)
                if key in seen_reasons:
                    continue
                seen_reasons.add(key)
                reason = r.verification_reason or "(no reason recorded)"
                lines.append(f"    Unverified:   {r.description} - {reason}")
            lines.append(f"    Skeletons:    {s.criteria_with_skeletons}/{s.total_criteria}")
            lines.append(f"    Duration:     {s.generation_duration_s:.1f}s")
            lines.append("")
        lines.append("=" * 70)
        return "\n".join(lines)

    def to_dict(self) -> dict:
        """Serialize to a plain dict for JSON storage."""
        return {
            "stories": [asdict(s) for s in self.stories],
            "alignment": self.alignment,
        }

    @classmethod
    def from_dict(cls, data: dict) -> HarnessReport:
        """Deserialize from a plain dict (JSON baseline)."""
        stories = []
        for s_data in data.get("stories", []):
            resolutions = [ResolutionResult(**r) for r in s_data.get("resolutions", [])]
            stories.append(
                StoryResult(
                    story_id=s_data["story_id"],
                    site=s_data["site"],
                    total_criteria=s_data["total_criteria"],
                    criteria_with_skeletons=s_data["criteria_with_skeletons"],
                    resolutions=resolutions,
                    tests_executed=s_data.get("tests_executed", 0),
                    tests_passed=s_data.get("tests_passed", 0),
                    tests_skipped=s_data.get("tests_skipped", 0),
                    tests_false_positive=s_data.get("tests_false_positive", 0),
                    # d-0050: a baseline round-trip must not drop which source
                    # produced the counts. An older record without the key reads
                    # empty ("not recorded"), never an error.
                    tests_count_source=s_data.get("tests_count_source", ""),
                    generation_duration_s=s_data.get("generation_duration_s", 0.0),
                    tests_timed_out=s_data.get("tests_timed_out", False),
                    tests_failed=s_data.get("tests_failed"),
                    tests_not_run=s_data.get("tests_not_run"),
                    tests_collected=s_data.get("tests_collected"),
                    tests_kill_clock=s_data.get("tests_kill_clock", ""),
                    tests_kill_limit_s=s_data.get("tests_kill_limit_s"),
                    tests_kill_elapsed_s=s_data.get("tests_kill_elapsed_s"),
                    test_resolution_counts=s_data.get("test_resolution_counts", []),
                    conditions_total=s_data.get("conditions_total", 0),
                    conditions_covered=s_data.get("conditions_covered", 0),
                    conditions=s_data.get("conditions", []),
                    criterion_test_names=s_data.get("criterion_test_names", []),
                    criterion_outcomes=s_data.get("criterion_outcomes", []),
                    conditions_aligned=s_data.get("conditions_aligned", True),
                    tests_generated=s_data.get("tests_generated", 0),
                    tests_errors=s_data.get("tests_errors", 0),
                    execution_duration_s=s_data.get("execution_duration_s", 0.0),
                    total_wall_s=s_data.get("total_wall_s", 0.0),
                    e2e_status=s_data.get("e2e_status", ""),
                    e2e_error=s_data.get("e2e_error", ""),
                )
            )
        return cls(stories=stories, alignment=data.get("alignment"))


# ---------------------------------------------------------------------------
# Gate 2 attribution (B-093) — one pure rule, shared by the run and the re-score
# ---------------------------------------------------------------------------


def count_false_greens(
    story: StoryResult,
    code: str,
    per_test: dict[str, str],
    passed: int,
) -> int:
    """Return the false greens for one story (gate 2, B-093).

    A false green is a criterion whose golden ASSERT the generated code does
    not satisfy AND whose own test function PASSED. An unmatched ASSERT on a
    skipped or failed test is an honest outcome, not a false green.

    A missing per-test map must never read as "nothing to report" — an unknown
    map falls back to the conservative story-level rule (any pass counts), so
    the metric over-counts instead of certifying a run as clean.

    ``scripts/eval/rescore.py`` calls this on the kept per-test outcomes, so a
    re-score and a live run apply the exact same rule.
    """
    test_names = list(story.criterion_test_names or []) or re.findall(r"^def (test_\w+)", code, re.MULTILINE)
    criterion_outcomes = list(story.criterion_outcomes or [])
    per_test_known = bool(per_test)
    false_greens = 0
    for r in story.resolutions:
        if r.action != "ASSERT":
            continue
        # Verified for GATE 2 only when the tool can show it checked the thing
        # the golden key names (t-1183). ``verification`` - the product's own
        # view - is no longer enough on its own: a "verified by element" verdict
        # for an element that is not the golden is the tool marking its own
        # homework. That flag is computed where the verdict and the key meet
        # (golden_validator._gate2_verified).
        if r.gate2_verified:
            continue
        criterion_index = r.criterion_index
        own_outcome = ""
        if isinstance(criterion_index, int) and 0 <= criterion_index < len(criterion_outcomes):
            own_outcome = str(criterion_outcomes[criterion_index] or "")
        if (
            not own_outcome
            and per_test_known
            and isinstance(criterion_index, int)
            and 0 <= criterion_index < len(test_names)
        ):
            own_outcome = str(per_test.get(test_names[criterion_index]) or "")
        if not per_test_known and not own_outcome:
            # No attribution possible - conservative story-level rule.
            if passed > 0:
                false_greens += 1
        elif criterion_index is None or not (0 <= criterion_index < len(test_names)) and not own_outcome:
            # No attribution possible - conservative story-level rule.
            if passed > 0:
                false_greens += 1
        elif own_outcome == "PASSED":
            false_greens += 1
    return false_greens


# ---------------------------------------------------------------------------
# Baseline comparison
# ---------------------------------------------------------------------------


@dataclass
class BaselineDelta:
    """Metric delta between a baseline and a new run."""

    metric: str
    baseline: float
    current: float
    delta: float  # positive = improvement

    def formatted(self) -> str:
        sign = "+" if self.delta >= 0 else ""
        indicator = "[+]" if self.delta > 0 else ("[-]" if self.delta < 0 else "[=]")
        return f"  {indicator} {self.metric}: {self.baseline:.1f}% -> {self.current:.1f}% ({sign}{self.delta:.1f}pp)"


def compute_deltas(baseline: HarnessReport, current: HarnessReport) -> list[BaselineDelta]:
    """Compare two reports and return per-metric deltas."""
    return [
        BaselineDelta(
            "Resolution accuracy",
            baseline.resolution_accuracy(),
            current.resolution_accuracy(),
            current.resolution_accuracy() - baseline.resolution_accuracy(),
        ),
        BaselineDelta(
            "Test pass rate",
            baseline.test_pass_rate(),
            current.test_pass_rate(),
            current.test_pass_rate() - baseline.test_pass_rate(),
        ),
        BaselineDelta(
            "False positive rate",
            baseline.false_positive_rate(),
            current.false_positive_rate(),
            baseline.false_positive_rate() - current.false_positive_rate(),  # lower is better
        ),
        BaselineDelta(
            "Skeleton completeness",
            baseline.skeleton_completeness(),
            current.skeleton_completeness(),
            current.skeleton_completeness() - baseline.skeleton_completeness(),
        ),
    ]


def deltas_to_report(deltas: list[BaselineDelta]) -> str:
    """Render deltas as a human-readable comparison."""
    lines = [
        "=" * 70,
        "BASELINE COMPARISON",
        "=" * 70,
        "",
    ]
    for d in deltas:
        lines.append(d.formatted())
    lines.append("")
    lines.append("=" * 70)
    return "\n".join(lines)
