"""Utilities for building Gantt-style timelines from EvidenceTracker sidecars."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from src.evidence_loader import effective_test_status
from src.report_builder import EVIDENCE_FONT_FAMILY


@dataclass(frozen=True)
class GanttEntry:
    test_name: str
    condition_ref: str
    story_ref: str
    status: str
    duration_s: float


GroupingMode = Literal["condition_type", "sprint", "source"]


def safe_read_sidecar(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_gantt_entries(evidence_dir: Path) -> list[GanttEntry]:
    """Load all `.evidence.json` sidecars from a directory into typed entries."""
    if not evidence_dir.exists():
        return []

    entries: list[GanttEntry] = []
    for path in sorted(evidence_dir.glob("*.evidence.json")):
        sidecar = safe_read_sidecar(path)
        if not sidecar:
            continue
        test_block = sidecar.get("test", {})
        if not isinstance(test_block, dict):
            continue

        test_name = str(test_block.get("name", path.stem))
        condition_ref = str(test_block.get("condition_ref", "unknown"))
        story_ref = str(test_block.get("story_ref", "unknown"))
        steps = sidecar.get("steps", [])
        status = effective_test_status(test_block, steps if isinstance(steps, list) else [])
        duration_raw = test_block.get("duration_s", 0.0)
        try:
            duration_s = float(duration_raw)
        except Exception:
            duration_s = 0.0

        entries.append(
            GanttEntry(
                test_name=test_name,
                condition_ref=condition_ref,
                story_ref=story_ref,
                status=status,
                duration_s=duration_s,
            )
        )
    return entries


def build_gantt_summary_sentences(
    entries: list[GanttEntry], *, total_expected: int | None = None
) -> tuple[str, str, str]:
    """Return (fastest, slowest, coverage) summary sentences.

    t-1951: a skipped test is not a run's fastest test - skipped entries are
    left out of the fastest/slowest pick (they are still drawn as bars). The
    coverage sentence drops the "total expected unknown" clause when no
    expected count is known, and reports N/total when the test plan supplies one.
    """
    if not entries:
        return (
            "Fastest test: n/a (no evidence sidecars found).",
            "Slowest test: n/a (no evidence sidecars found).",
            "Automation coverage: n/a (no evidence sidecars found).",
        )

    executed = [e for e in entries if e.status != "skipped"] or entries
    fastest = min(executed, key=lambda e: e.duration_s)
    slowest = max(executed, key=lambda e: e.duration_s)

    fastest_sentence = f"Fastest test: {fastest.condition_ref} ({fastest.duration_s:.2f}s)."
    slowest_sentence = f"Slowest test: {slowest.condition_ref} ({slowest.duration_s:.2f}s)."

    if total_expected is None or total_expected <= 0:
        coverage_sentence = f"Tests in this run: {len(entries)}."
    else:
        pct = (len(entries) / total_expected) * 100
        coverage_sentence = f"Coverage: {len(entries)}/{total_expected} tests ({pct:.0f}%)."

    return fastest_sentence, slowest_sentence, coverage_sentence


def group_gantt_entries(
    entries: list[GanttEntry],
    mode: GroupingMode,
    *,
    condition_meta: dict[str, dict[str, str]] | None = None,
) -> dict[str, list[GanttEntry]]:
    """Group entries by a selected mode, using optional metadata where available.

    `condition_meta` is keyed by condition_ref, values may include:
    - type
    - sprint
    - source
    """
    grouped: dict[str, list[GanttEntry]] = {}
    for entry in entries:
        meta = (condition_meta or {}).get(entry.condition_ref, {})
        if mode == "condition_type":
            key = str(meta.get("type", "unknown"))
        elif mode == "sprint":
            key = str(meta.get("sprint", "unknown"))
        else:
            key = str(meta.get("source", "unknown"))
        grouped.setdefault(key, []).append(entry)

    # t-1951: order inside a group by recorded duration, longest first (there
    # is no start timestamp recorded, so no order can be called "real start").
    for key in list(grouped.keys()):
        grouped[key] = sorted(grouped[key], key=lambda e: (-e.duration_s, e.condition_ref))
    return grouped


def build_gantt_rows(
    entries: list[GanttEntry],
    grouping_mode: GroupingMode = "condition_type",
    condition_meta: dict[str, dict[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Return (ordered bar rows, chart title) for the duration chart (t-1951).

    One bar per condition, x = that test's recorded call duration (the sidecar
    ``duration_s``); every bar starts at zero. The sidecar records no start
    time and no setup/teardown, so the chart is NOT a wall-clock timeline and
    does not invent starts or a total. Order: longest first, or grouped by the
    test plan's metadata when a plan is present.
    """
    if condition_meta:
        grouped = group_gantt_entries(entries, grouping_mode, condition_meta=condition_meta)
        title = f"Test durations - grouped by {grouping_mode.replace('_', ' ')}"
        ordered = [(group_name, entry) for group_name, items in grouped.items() for entry in items]
    else:
        title = "Test durations"
        ordered = [("All tests", entry) for entry in sorted(entries, key=lambda e: (-e.duration_s, e.condition_ref))]

    rows: list[dict[str, Any]] = []
    for group_name, entry in ordered:
        rows.append(
            {
                "Task": entry.condition_ref,
                "Duration_Numeric": entry.duration_s,
                "Status": entry.status,
                "Group": group_name,
                "Duration": f"{entry.duration_s:.2f}s",
                "Story": entry.story_ref,
                "Test": entry.test_name,
            }
        )
    return rows, title


def build_gantt_chart(
    entries: list[GanttEntry],
    grouping_mode: GroupingMode = "condition_type",
    condition_meta: dict[str, dict[str, str]] | None = None,
) -> go.Figure:
    """Build the duration-bar chart from entries (t-1951: no fabricated timeline)."""
    if not entries:
        fig = go.Figure()
        fig.update_layout(title="No Gantt data available")
        return fig

    rows, title = build_gantt_rows(entries, grouping_mode, condition_meta)
    df = pd.DataFrame(rows)

    # Color mapping
    colors = {
        "passed": "#28a745",
        "failed": "#dc3545",
        "skipped": "#ffc107",
        "pending": "#6c757d",
        "unknown": "#17a2b8",
    }

    # Horizontal bars from zero: width = duration. No ``base`` - the old chart
    # stacked the bars cumulatively in the wrong order and presented the sum
    # as an "execution timeline".
    fig = px.bar(
        df,
        x="Duration_Numeric",
        y="Task",
        color="Status",
        orientation="h",
        hover_data=["Duration", "Group", "Story", "Test"],
        color_discrete_map=colors,
        category_orders={"Task": df["Task"].tolist()},
        title=title,
    )

    fig.update_layout(
        xaxis_title="Test duration (seconds)",
        yaxis_title="Test",
        showlegend=True,
        height=min(800, 300 + (len(entries) * 25)),
        font={"family": EVIDENCE_FONT_FAMILY, "color": "#e2e8f0"},
        title_font_family=EVIDENCE_FONT_FAMILY,
    )

    return fig


def build_durations_csv(entries: list[GanttEntry]) -> str:
    """Plain CSV of the Test Durations chart plus its fastest/slowest summary.

    d-0345: a tester may need to send the chart to a test manager. The CSV is
    simple enough to open in a spreadsheet or paste into a message; it carries
    the same summary lines the page shows, then one row per test.
    """
    fastest, slowest, coverage = build_gantt_summary_sentences(entries)
    lines = [
        "Summary",
        f"Fastest test,{fastest.removeprefix('Fastest test: ')}",
        f"Slowest test,{slowest.removeprefix('Slowest test: ')}",
        f"Coverage,{coverage}",
        "",
        "Condition,Test name,Status,Duration (seconds)",
    ]
    for entry in sorted(entries, key=lambda e: (-e.duration_s, e.condition_ref)):
        lines.append(
            f"{entry.condition_ref},{entry.test_name.replace('[chromium]', '')},{entry.status},{entry.duration_s:.2f}"
        )
    return "\n".join(lines) + "\n"
