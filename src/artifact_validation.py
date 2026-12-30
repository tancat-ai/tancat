"""Output artifact validation — AI-043 Layer 1 (deterministic invariants).

Report artifacts (heatmap overlays, Gantt timelines, Plotly charts) must be
truthful to the run that produced them. Unit tests validate the chart
*builders*; this module validates the **rendered artifacts and their source
data** against deterministic invariants:

- Heatmap points are viewport-percentages of the full document (0..100) —
  legacy sidecars recorded raw pixels (e.g. ``x: 273.5``), which the overlay
  treats as 273% and paints off-page.
- Payloads embedded in the shipped HTML must be parseable, finite, and
  internally consistent (aggregated counts == status counts).
- Gantt durations must be finite and non-negative — a single NaN/negative
  ``duration_s`` propagates through the sequential timeline and collapses the
  chart.
- Plotly figures must carry no NaN/None/empty series.

Every function returns ``list[ArtifactIssue]``; an artifact passes when it has
no ``severity == "error"`` issues (warnings are tolerated).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.gantt_utils import GanttEntry, build_gantt_chart, build_gantt_rows, load_gantt_entries
from src.heatmap_utils import (
    _extract_step_points_by_url,
    _normalise_url,
    build_story_confidence,
    generate_suite_heatmap,
    tests_reaching_url,
)

#: Statuses the heatmap / gantt colour maps understand.
KNOWN_STATUSES: frozenset[str] = frozenset(
    {"passed", "partial_pass", "failed", "skipped", "after_failure", "pending", "unknown"}
)

_POINT_RANGE = (0.0, 100.0)


@dataclass(frozen=True)
class ArtifactIssue:
    """One violation of an output-artifact invariant."""

    artifact: str  # e.g. "heatmap" / "gantt" / "chart"
    severity: str  # "error" | "warning"
    message: str
    context: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ArtifactValidationResult:
    """Aggregate result of validating a set of artifacts."""

    issues: list[ArtifactIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[ArtifactIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ArtifactIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def passed(self) -> bool:
        return not self.errors


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _in_range(value: Any, lo: float, hi: float) -> bool:
    return _finite(value) and lo <= float(value) <= hi


# ---------------------------------------------------------------------------
# Heatmap invariants
# ---------------------------------------------------------------------------


def validate_step_points(points_by_url: dict[str, list[dict[str, Any]]]) -> list[ArtifactIssue]:
    """Validate extracted step points (the data the overlay renders).

    Invariants (I1/I5/I6):
    - coordinates are finite percentages of the full document in [0, 100]
    - ``status`` is a known status (colour map can render it)
    - ``run_count`` is a positive number
    """
    issues: list[ArtifactIssue] = []
    for url, points in points_by_url.items():
        for idx, point in enumerate(points):
            if point.get("located") is False:
                # t-1951: an unlocated outcome point (a failed/skipped check with
                # no measurable element) has no coordinates by design.
                continue
            x, y = point.get("x"), point.get("y")
            if x is None and y is None:
                continue
            if not _in_range(x, *_POINT_RANGE):
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="error",
                        message=f"point {idx} on {url!r} has out-of-range x={x!r} (expected % of document in [0, 100])",
                        context={"url": url, "point_index": idx, "x": x, "y": y},
                    )
                )
            if not _in_range(y, *_POINT_RANGE):
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="error",
                        message=f"point {idx} on {url!r} has out-of-range y={y!r} (expected % of document in [0, 100])",
                        context={"url": url, "point_index": idx, "y": y},
                    )
                )
            status = point.get("status")
            if status is not None and status not in KNOWN_STATUSES:
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="warning",
                        message=f"point {idx} on {url!r} has unknown status {status!r}",
                        context={"url": url, "point_index": idx, "status": status},
                    )
                )
            run_count = point.get("run_count", 1)
            if not (isinstance(run_count, (int, float)) and run_count >= 1):
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="warning",
                        message=f"point {idx} on {url!r} has invalid run_count={run_count!r}",
                        context={"url": url, "point_index": idx, "run_count": run_count},
                    )
                )
    return issues


def _extract_js_payload(html: str, var_name: str) -> Any | None:
    """Extract a JSON payload embedded as ``const <var> = ...;`` in the heatmap HTML."""
    match = re.search(rf"const {re.escape(var_name)} = (.*?);\n", html, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except Exception:
        return None


def _count_statuses(statuses: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for s in statuses:
        key = str(s)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _sidecar_points_for_page(evidence_dir: Path, page_url: str) -> list[dict[str, Any]]:
    """The truth from the sidecars: every point (located or not) for one page (t-1951)."""
    target = _normalise_url(page_url)
    points: list[dict[str, Any]] = []
    for path in sorted(evidence_dir.glob("*.evidence.json")):
        try:
            sidecar = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(sidecar, dict):
            continue
        points_by_url, _frames = _extract_step_points_by_url(sidecar)
        points.extend(points_by_url.get(target, []))
    return points


def validate_suite_heatmap(evidence_dir: Path, page_url: str) -> list[ArtifactIssue]:
    """Render the suite heatmap for one URL and validate it end-to-end (t-1951 extended).

    Checks, against the sidecars themselves:
    - payloads are present and parseable; coordinates finite and in range
    - NO non-passing check is missing: every failed/skipped/partial step (and a
      failed/skipped test's outcome) the sidecars record for this page is in the
      payload and counted in the rendered summary (the old heatmap showed
      Failed 0 for two failed tests because a failed assertion had no bbox)
    - NO layout is dropped: every located point is drawn, each layout has its
      own block, and the aggregated counts cover every drawn point
    - the rendered Total / Passed / Partial / Failed / Skipped / Tests-on-page
      numbers equal the payload
    - unlocated points are listed in the visible outcome box
    - a background screenshot is embedded when located points exist (warning)
    """
    issues: list[ArtifactIssue] = []
    if not evidence_dir.exists():
        return [
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=f"evidence directory not found: {evidence_dir}",
            )
        ]

    html = generate_suite_heatmap(evidence_dir=evidence_dir, page_url=page_url)

    # Legitimately-empty render (no sidecars for this URL) is valid.
    if "No evidence points" in html:
        return issues

    points = _extract_js_payload(html, "allPoints")
    plotted = _extract_js_payload(html, "plottedPoints")
    if not isinstance(points, list):
        return [
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=f"allPoints payload unparseable for {page_url!r}",
                context={"url": page_url},
            )
        ]
    if plotted is None or not isinstance(plotted, list):
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=f"plottedPoints payload unparseable for {page_url!r}",
                context={"url": page_url},
            )
        )
        plotted = []

    # Block payloads: one ``const aggregated = ...`` per layout block.
    blocks: list[list[dict[str, Any]]] = []
    raw_blocks = re.findall(r"const aggregated = (.*?);\n", html, re.DOTALL)
    for raw in raw_blocks:
        try:
            parsed = json.loads(raw)
        except Exception:
            issues.append(
                ArtifactIssue(
                    artifact="heatmap",
                    severity="error",
                    message=f"aggregated payload unparseable for {page_url!r}",
                    context={"url": page_url},
                )
            )
            continue
        if isinstance(parsed, list):
            blocks.append([e for e in parsed if isinstance(e, dict)])

    issues.extend(validate_step_points({"<html payload>": points}))

    if len(plotted) > len(points):
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=f"{len(plotted)} plotted points exceed the {len(points)} recorded points for {page_url!r}",
                context={"url": page_url},
            )
        )

    # I5: payload numbers must be finite (json.dumps emits NaN literals -> broken JS).
    for p in points:
        for value in (p.get("x"), p.get("y"), p.get("run_count", 1)):
            if value is not None and not _finite(value):
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="error",
                        message=f"non-finite number in allPoints payload for {page_url!r}",
                        context={"url": page_url},
                    )
                )
                break

    non_arrival = [p for p in points if not p.get("arrival")]
    located_payload = [p for p in non_arrival if p.get("located") is not False and p.get("x") is not None]
    unlocated_payload = [p for p in non_arrival if p not in located_payload]

    # --- Truth check: no failed/skipped/partial check may be missing ---------
    truth_points = _sidecar_points_for_page(evidence_dir, page_url)
    truth_counts = _count_statuses([p.get("status", "passed") for p in truth_points if not p.get("arrival")])
    payload_counts = _count_statuses([p.get("status", "passed") for p in non_arrival])
    for status in ("failed", "partial_pass", "skipped", "after_failure"):
        expected = truth_counts.get(status, 0)
        got = payload_counts.get(status, 0)
        if got < expected:
            issues.append(
                ArtifactIssue(
                    artifact="heatmap",
                    severity="error",
                    message=(
                        f"missing {status} point(s) for {page_url!r}: the sidecars record {expected}, "
                        f"the rendered heatmap carries {got}"
                    ),
                    context={"url": page_url, "status": status, "expected": expected, "got": got},
                )
            )

    # --- Truth check: no located point (and so no layout) may be dropped -----
    if len(plotted) != len(located_payload):
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=(
                    f"dropped points for {page_url!r}: {len(located_payload)} located points exist, "
                    f"{len(plotted)} are drawn (a layout was dropped)"
                ),
                context={"url": page_url, "located": len(located_payload), "plotted": len(plotted)},
            )
        )
    expected_layouts = {
        (int(p["doc_width"]), int(p["doc_height"]))
        for p in located_payload
        if isinstance(p.get("doc_width"), (int, float)) and isinstance(p.get("doc_height"), (int, float))
    }
    layout_blocks = html.count('class="suite-heatmap-layout"')
    expected_blocks = max(1, len(expected_layouts)) if located_payload else 0
    if layout_blocks < expected_blocks:
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=(
                    f"a layout block is missing for {page_url!r}: {len(expected_layouts)} document "
                    f"layout(s) among the points, {layout_blocks} block(s) rendered"
                ),
                context={"url": page_url},
            )
        )

    # Aggregated-element internal consistency, across every block.
    aggregated_total = 0
    for block in blocks:
        for elem in block:
            statuses: list[Any] = elem.get("statuses", [])
            total = elem.get("total")
            counts = _count_statuses(statuses)
            aggregated_total += len(statuses)
            if total != len(statuses):
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="error",
                        message=(
                            f"aggregated element at {elem.get('x')},{elem.get('y')} "
                            f"total={total} != {len(statuses)} statuses"
                        ),
                    )
                )
            if counts.get("passed", 0) + counts.get("partial_pass", 0) + counts.get("failed", 0) + counts.get(
                "skipped", 0
            ) + counts.get("after_failure", 0) != len(statuses):
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="error",
                        message=(
                            f"aggregated element at {elem.get('x')},{elem.get('y')} status counts do not sum to total"
                        ),
                    )
                )
            if not _in_range(elem.get("x"), *_POINT_RANGE) or not _in_range(elem.get("y"), *_POINT_RANGE):
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="error",
                        message=f"aggregated element position out of range: x={elem.get('x')!r} y={elem.get('y')!r}",
                    )
                )
            if int(elem.get("test_count", 1) or 0) < 1:
                issues.append(
                    ArtifactIssue(
                        artifact="heatmap",
                        severity="error",
                        message=f"aggregated element at {elem.get('x')},{elem.get('y')} counts no test",
                    )
                )

    if aggregated_total != len(plotted):
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=(
                    f"aggregated elements count {aggregated_total} points but {len(plotted)} points are drawn "
                    f"for {page_url!r} - the element aggregation dropped points"
                ),
                context={"url": page_url, "aggregated": aggregated_total, "plotted": len(plotted)},
            )
        )

    # --- Rendered summary numbers must match the payload ----------------------
    rendered_counts = {
        "passed": re.search(r"Passed: (\d+)", html),
        "partial_pass": re.search(r"Partial pass: (\d+)", html),
        "failed": re.search(r"Failed: (\d+)", html),
        "skipped": re.search(r"Skipped: (\d+)", html),
        "after_failure": re.search(r"After failure: (\d+)", html),
    }
    for status, match in rendered_counts.items():
        expected = payload_counts.get(status, 0)
        if match and int(match.group(1)) != expected:
            issues.append(
                ArtifactIssue(
                    artifact="heatmap",
                    severity="error",
                    message=(
                        f"rendered {status} count {match.group(1)} != {expected} recorded points for {page_url!r}"
                    ),
                    context={"url": page_url, "status": status},
                )
            )

    total_match = re.search(
        r"<strong>Click, fill and check steps:</strong> (\d+) \((\d+) shown as circles, (\d+) with no circle\)",
        html,
    )
    if total_match and int(total_match.group(1)) != len(non_arrival):
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=f"rendered click, fill and check steps {total_match.group(1)} != payload steps {len(non_arrival)}",
            )
        )
    if total_match and int(total_match.group(2)) != len(plotted):
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=f"rendered drawn count {total_match.group(2)} != plotted points {len(plotted)}",
            )
        )
    if total_match and int(total_match.group(3)) != len(unlocated_payload):
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="error",
                message=f"rendered unlocated count {total_match.group(3)} != payload points {len(unlocated_payload)}",
            )
        )

    tests_summary = re.search(
        r"Tests that reached this page:</strong> (\d+) \(passed (\d+), failed (\d+), skipped (\d+)\)", html
    )
    if tests_summary:
        reached = tests_reaching_url(evidence_dir, page_url)
        expected_tests = (
            len(reached),
            sum(1 for v in reached.values() if v == "passed"),
            sum(1 for v in reached.values() if v == "failed"),
            sum(1 for v in reached.values() if v == "skipped"),
        )
        got_tests = tuple(int(tests_summary.group(i)) for i in range(1, 5))
        if got_tests != expected_tests:
            issues.append(
                ArtifactIssue(
                    artifact="heatmap",
                    severity="error",
                    message=f"rendered reached tests {got_tests} != sidecar tests {expected_tests} for {page_url!r}",
                    context={"url": page_url},
                )
            )

    direct_match = re.search(r"Direct page opens:</strong> (\d+)", html)
    if direct_match:
        expected_direct = sum(1 for p in points if p.get("arrival"))
        if int(direct_match.group(1)) != expected_direct:
            issues.append(
                ArtifactIssue(
                    artifact="heatmap",
                    severity="error",
                    message=(
                        f"rendered direct page open count {direct_match.group(1)} != payload arrivals "
                        f"{expected_direct} for {page_url!r}"
                    ),
                    context={"url": page_url},
                )
            )

    # Unlocated points must be visible in the outcome list, not silently counted.
    if unlocated_payload:
        header = f"Steps with no position on the screenshot ({len(unlocated_payload)})"
        if header not in html:
            issues.append(
                ArtifactIssue(
                    artifact="heatmap",
                    severity="error",
                    message=(
                        f"{len(unlocated_payload)} failed/skipped/failed-to-locate step(s) for {page_url!r} "
                        "are not listed in the outcome box"
                    ),
                    context={"url": page_url},
                )
            )

    # Background screenshot: points without a background render on a placeholder
    # box - misleading (markers positioned against an imaginary 16:9 frame).
    if located_payload and "No screenshot available" in html:
        issues.append(
            ArtifactIssue(
                artifact="heatmap",
                severity="warning",
                message=f"points rendered without a background screenshot for {page_url!r}",
                context={"url": page_url},
            )
        )

    return issues


# ---------------------------------------------------------------------------
# Gantt invariants
# ---------------------------------------------------------------------------


def validate_gantt_entries(entries: Iterable[GanttEntry]) -> list[ArtifactIssue]:
    """Validate loaded Gantt entries.

    Invariants (G1/G3):
    - ``duration_s`` is finite and >= 0 (NaN/negative collapses the timeline)
    - status is a known status (colour map can render it)
    """
    issues: list[ArtifactIssue] = []
    for entry in entries:
        if not _finite(entry.duration_s) or entry.duration_s < 0:
            issues.append(
                ArtifactIssue(
                    artifact="gantt",
                    severity="error",
                    message=f"{entry.condition_ref} has invalid duration_s={entry.duration_s!r}",
                    context={"condition_ref": entry.condition_ref, "duration_s": entry.duration_s},
                )
            )
        if entry.status not in KNOWN_STATUSES:
            issues.append(
                ArtifactIssue(
                    artifact="gantt",
                    severity="warning",
                    message=f"{entry.condition_ref} has unknown status {entry.status!r}",
                    context={"condition_ref": entry.condition_ref, "status": entry.status},
                )
            )
    return issues


def validate_gantt_chart(entries: list[GanttEntry]) -> list[ArtifactIssue]:
    """Build the real duration chart and validate its rendered data (t-1951 extended).

    Checks:
    - every bar's ``x`` (duration) is finite and non-negative, and no trace
      carries a non-zero ``base`` (the old chart stacked bars cumulatively in a
      fabricated order and called the sum an execution timeline)
    - the chart does not claim to be a timeline: no "timeline" / "Relative
      Execution Time" in the title or x-axis (sum of call durations != the run's
      wall time, so such a claim is a total-vs-run-duration lie)
    - bars are ordered by recorded duration, longest first (in each group)
    - the bars carry every entry's duration exactly once (no dropped or
      duplicated test)
    """
    issues: list[ArtifactIssue] = []
    if not entries:
        return issues
    fig = build_gantt_chart(entries)
    title_text = str(getattr(fig.layout.title, "text", "") or "")
    xaxis = getattr(fig.layout, "xaxis", None)
    xaxis_title = getattr(xaxis, "title", None) if xaxis is not None else None
    x_title = str(getattr(xaxis_title, "text", "") or "") if xaxis_title is not None else ""
    combined_label = (title_text + " " + x_title).lower()
    if "timeline" in combined_label or "relative execution time" in combined_label:
        issues.append(
            ArtifactIssue(
                artifact="gantt",
                severity="error",
                message=(
                    "the chart claims an execution timeline, but no start time is recorded: "
                    f"title={title_text!r} x={x_title!r}"
                ),
            )
        )

    rendered_durations: list[float] = []
    for trace in fig.data:
        base_raw = getattr(trace, "base", None)
        x_raw = getattr(trace, "x", None)
        base = list(base_raw) if base_raw is not None else []
        x = list(x_raw) if x_raw is not None else []
        for b in base:
            if not _finite(b) or abs(float(b)) > 1e-9:
                issues.append(
                    ArtifactIssue(
                        artifact="gantt",
                        severity="error",
                        message=f"bar has an invented start (base={b!r}); bars must start at zero",
                    )
                )
        for v in x:
            if not _finite(v) or v < 0:
                issues.append(
                    ArtifactIssue(
                        artifact="gantt",
                        severity="error",
                        message=f"bar duration out of range: {v!r}",
                    )
                )
            else:
                rendered_durations.append(float(v))
        if not x:
            issues.append(
                ArtifactIssue(
                    artifact="gantt",
                    severity="error",
                    message="gantt trace has an empty duration array",
                )
            )

    expected_durations = sorted(float(e.duration_s) for e in entries)
    if sorted(rendered_durations) != expected_durations:
        issues.append(
            ArtifactIssue(
                artifact="gantt",
                severity="error",
                message=(
                    f"rendered durations {sorted(rendered_durations)} do not match the entries "
                    f"{expected_durations} (a test was dropped or duplicated)"
                ),
            )
        )

    rows, _title = build_gantt_rows(entries)
    durations_in_order = [float(row["Duration_Numeric"]) for row in rows]
    if durations_in_order != sorted(durations_in_order, reverse=True):
        issues.append(
            ArtifactIssue(
                artifact="gantt",
                severity="error",
                message=f"gantt rows are not ordered by recorded duration, longest first: {durations_in_order}",
            )
        )
    return issues


# ---------------------------------------------------------------------------
# Story-confidence + history-chart invariants (t-1951)
# ---------------------------------------------------------------------------


def validate_story_confidence(evidence_dir: Path) -> list[ArtifactIssue]:
    """The coverage claim must match the run: ONE story, a skip is not covered.

    t-1951: the marker injector tagged each condition S01, S02, ... and the old
    coverage heatmap reported four stories for one run, with a skipped-only
    story shown as "Covered (Not Yet Reviewed)".
    """
    issues: list[ArtifactIssue] = []
    stories = build_story_confidence(evidence_dir)
    if not stories:
        return issues
    if len(stories) != 1:
        issues.append(
            ArtifactIssue(
                artifact="coverage",
                severity="error",
                message=f"one run is one story, but coverage reported {len(stories)} stories: "
                f"{[s.story_ref for s in stories]}",
            )
        )
    for story in stories:
        skipped_only = story.passed_conditions == 0 and story.skipped_conditions > 0
        if skipped_only and story.level in ("ai_covered_unreviewed", "tester_confirmed"):
            issues.append(
                ArtifactIssue(
                    artifact="coverage",
                    severity="error",
                    message=(
                        f"story {story.story_ref} has only skipped test(s) ({story.skipped_conditions}) "
                        f"yet reads {story.level!r} - a skipped test is not covered"
                    ),
                )
            )
    return issues


def _luminance(color: Any) -> float | None:
    """Rough relative luminance (0 dark .. 1 light) of a CSS colour, or None."""
    text = str(color or "").strip().lower()
    if not text or text in ("transparent", "none"):
        return None
    rgb: tuple[int, int, int] | None = None
    if text.startswith("#"):
        hex_part = text[1:]
        if len(hex_part) == 3:
            hex_part = "".join(ch * 2 for ch in hex_part)
        if len(hex_part) >= 6:
            try:
                rgb = (int(hex_part[0:2], 16), int(hex_part[2:4], 16), int(hex_part[4:6], 16))
            except ValueError:
                rgb = None
    else:
        match = re.match(r"rgba?\(([^)]+)\)", text)
        if match:
            bits = [b.strip() for b in match.group(1).split(",")]
            if len(bits) >= 3:
                try:
                    rgb = (int(float(bits[0])), int(float(bits[1])), int(float(bits[2])))
                except ValueError:
                    rgb = None
    if rgb is None:
        if text in ("white", "#fff", "#ffffff"):
            return 1.0
        if text == "black":
            return 0.0
        return None
    red, green, blue = (c / 255.0 for c in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def validate_run_history_chart_theme(fig: Any) -> list[ArtifactIssue]:
    """d-0188 (t-1951): the Health Trend must read on the dark Evidence page.

    The chart used to force white plot/paper backgrounds with 10 px ticks, and
    the UI shrank it to 280 px with zero left/right margins, clipping the
    right-hand Pass Rate axis. Checks:
    - no forced white (light) plot/paper background on the dark page
    - left and right margins leave room for the dual axes (>= 20 each)
    - tick label font >= 12 px
    - text colour is light enough to read on the dark surface
    """
    issues: list[ArtifactIssue] = []
    layout = fig.layout
    for attr in ("plot_bgcolor", "paper_bgcolor"):
        colour = getattr(layout, attr, None)
        lum = _luminance(colour)
        if lum is not None and lum > 0.85:
            issues.append(
                ArtifactIssue(
                    artifact="history-trend",
                    severity="error",
                    message=f"{attr}={colour!r} is near-white: the chart renders as a white card on the dark page (d-0188)",
                )
            )
    margin = getattr(layout, "margin", None)
    if margin is not None:
        left = getattr(margin, "l", None)
        right = getattr(margin, "r", None)
        if left is not None and int(left) < 20 or right is not None and int(right) < 20:
            issues.append(
                ArtifactIssue(
                    artifact="history-trend",
                    severity="error",
                    message=f"margin l={left} r={right}: the right-hand axis is clipped without side margins (d-0188)",
                )
            )
    for axis_name in ("xaxis", "yaxis", "yaxis2"):
        axis = getattr(layout, axis_name, None)
        if axis is None:
            continue
        tick_font = getattr(axis, "tickfont", None)
        size = getattr(tick_font, "size", None) if tick_font is not None else None
        if size is not None and float(size) < 12:
            issues.append(
                ArtifactIssue(
                    artifact="history-trend",
                    severity="error",
                    message=f"{axis_name} tick font is {size}px - tick labels must be at least 12px",
                )
            )
        colour = getattr(tick_font, "color", None) if tick_font is not None else None
        lum = _luminance(colour)
        if lum is not None and lum < 0.35:
            issues.append(
                ArtifactIssue(
                    artifact="history-trend",
                    severity="error",
                    message=f"{axis_name} tick colour {colour!r} is dark: no contrast on the dark Evidence page",
                )
            )
    title_font = getattr(getattr(layout, "title", None), "font", None)
    title_colour = getattr(title_font, "color", None) if title_font is not None else None
    title_lum = _luminance(title_colour)
    if title_lum is not None and title_lum < 0.35:
        issues.append(
            ArtifactIssue(
                artifact="history-trend",
                severity="error",
                message=f"title colour {title_colour!r} is dark: no contrast on the dark Evidence page",
            )
        )
    return issues


# ---------------------------------------------------------------------------
# Generic Plotly figure invariants
# ---------------------------------------------------------------------------


def validate_plotly_figure(fig: Any, artifact: str) -> list[ArtifactIssue]:
    """Generic chart sanity: no NaN/None/empty series in any trace."""
    issues: list[ArtifactIssue] = []
    try:
        traces = list(fig.data)
    except Exception as exc:
        return [
            ArtifactIssue(
                artifact=artifact,
                severity="error",
                message=f"figure has no readable data: {exc}",
            )
        ]
    if not traces:
        issues.append(
            ArtifactIssue(
                artifact=artifact,
                severity="error",
                message="figure contains no traces",
            )
        )
        return issues
    for idx, trace in enumerate(traces):
        for attr in ("x", "y", "base", "values", "labels"):
            raw = getattr(trace, attr, None)
            values = list(raw) if raw is not None else []
            for v in values:
                if v is None:
                    issues.append(
                        ArtifactIssue(
                            artifact=artifact,
                            severity="error",
                            message=f"trace {idx} has None in {attr}",
                            context={"trace_index": idx, "attr": attr},
                        )
                    )
                elif isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isfinite(v):
                    issues.append(
                        ArtifactIssue(
                            artifact=artifact,
                            severity="error",
                            message=f"trace {idx} has non-finite value in {attr}: {v!r}",
                            context={"trace_index": idx, "attr": attr},
                        )
                    )
    return issues


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def validate_evidence_artifacts(evidence_dir: Path, page_urls: list[str]) -> ArtifactValidationResult:
    """Run every Layer-1 invariant against one evidence directory."""
    issues: list[ArtifactIssue] = []

    for url in page_urls:
        issues.extend(validate_suite_heatmap(evidence_dir, url))

    entries = load_gantt_entries(evidence_dir)
    issues.extend(validate_gantt_entries(entries))
    issues.extend(validate_gantt_chart(entries))
    issues.extend(validate_story_confidence(evidence_dir))

    return ArtifactValidationResult(issues=issues)
