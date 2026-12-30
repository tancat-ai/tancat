"""Coverage confidence heat map aggregation from EvidenceTracker sidecars.

This module also houses the Tier 3 per-URL suite heatmap rendering logic
(moved from ``src/evidence_report.py``).
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import plotly.graph_objects as go

from src.evidence_image import embed_preview_data_uri
from src.evidence_loader import effective_test_status, is_failed_step
from src.report_builder import PAGE_FONT_FAMILY, escape_html, json_for_script


def _normalise_url(url: str) -> str:
    """Normalise URLs for matching across redirects and trailing slashes."""
    from urllib.parse import urlsplit, urlunsplit

    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = parts.scheme.lower() or "https"
    netloc = parts.netloc.lower()
    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((scheme, netloc, path, "", ""))


# ---------------------------------------------------------------------------
# Constants (copied from evidence_report.py so heatmap_utils is self-contained)
# ---------------------------------------------------------------------------

_CONFIDENCE_COLORS: dict[ConfidenceLevel, str] = {  # noqa: SIM909 (exported alias below)
    "tester_confirmed": "#1D9E75",
    "ai_covered_unreviewed": "#9FE1CB",
    "partial_pending": "#FAC775",
    "gap_open_question": "#F09595",
    "skipped_not_covered": "#6B7280",
    "not_in_scope": "var(--color-background-secondary)",
}

CONFIDENCE_COLORS: dict[ConfidenceLevel, str] = _CONFIDENCE_COLORS

# Tier 3 status colors
_STATUS_COLORS: dict[str, str] = {
    "passed": "#1D9E75",  # Green
    "partial_pass": "#FAC775",  # Yellow
    "failed": "#F09595",  # Red
    "skipped": "#6B7280",  # Gray
    "after_failure": "#D97706",  # Amber - ran after an earlier failed step
}

# Step type colors for heatmap overlay
_EVIDENCE_STEP_COLORS: dict[str, str] = {
    "navigate": "#993556",
    "fill": "#0F6E56",
    "click": "#185FA5",
    "assertion": "#854F0B",
}

ConfidenceLevel = Literal[
    "tester_confirmed",
    "ai_covered_unreviewed",
    "partial_pending",
    "gap_open_question",
    "skipped_not_covered",
    "not_in_scope",
]


@dataclass(frozen=True)
class StoryConfidence:
    story_ref: str
    level: ConfidenceLevel
    color: str
    total_conditions_with_evidence: int
    passed_conditions: int
    failed_conditions: int
    skipped_conditions: int
    #: (condition_ref, test_name, status) for each test in this story, so the
    #: Coverage Heatmap can list readable test names instead of one blank block.
    tests: tuple[tuple[str, str, str], ...] = ()


def _safe_read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _safe_embed_image_data_uri(image_path: Path) -> str | None:
    if not image_path.exists():
        return None
    try:
        content = image_path.read_bytes()
        ext = image_path.suffix.lower()
        mime_type = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
        }.get(ext)
        if not mime_type:
            return None
        return f"data:{mime_type};base64,{base64.b64encode(content).decode('utf-8')}"
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Story confidence aggregation (existing)
# ---------------------------------------------------------------------------


def _extract_confirmed_ids(test_plan_state: dict[str, Any] | None, story_ref: str) -> set[str]:
    if not test_plan_state:
        return set()

    # Accept either a global `confirmed_ids` set/list, or mapping by story_ref.
    confirmed_any = test_plan_state.get("confirmed_ids")
    if isinstance(confirmed_any, list | set | tuple):
        return {str(x) for x in confirmed_any}

    confirmed_by_story = test_plan_state.get("confirmed_ids_by_story")
    if isinstance(confirmed_by_story, dict):
        raw = confirmed_by_story.get(story_ref, [])
        if isinstance(raw, list | set | tuple):
            return {str(x) for x in raw}

    return set()


def build_story_confidence(
    evidence_dir: Path,
    *,
    test_plan_state: dict[str, Any] | None = None,
) -> list[StoryConfidence]:
    """Aggregate evidence sidecars into the ONE story the run belongs to (t-1951).

    One evidence directory is one run of one story. The per-test ``story_ref``
    tag does not split it: the marker injector used to tag each condition
    S01, S02, ... and this grouped them as four stories.

    - If any test failed -> gap_open_question
    - Else if only skipped tests were recorded (none passed) -> skipped_not_covered
    - Else if all seen condition refs are confirmed in test_plan -> tester_confirmed
    - Else -> ai_covered_unreviewed
    """
    if not evidence_dir.exists():
        return []

    sidecars: list[dict[str, Any]] = []
    for path in evidence_dir.glob("*.evidence.json"):
        sidecar = _safe_read_json(path)
        if not sidecar:
            continue
        if isinstance(sidecar.get("test", {}), dict):
            sidecars.append(sidecar)
    if not sidecars:
        return []

    passed = 0
    failed = 0
    skipped = 0
    condition_refs: set[str] = set()
    story_refs: set[str] = set()
    tests: list[tuple[str, str, str]] = []
    for sc in sidecars:
        test_block = sc.get("test", {})
        condition_refs.add(str(test_block.get("condition_ref", "unknown")))
        story_refs.add(str(test_block.get("story_ref", "unknown")))
        status = effective_test_status(test_block, sc.get("steps", []) if isinstance(sc.get("steps"), list) else [])
        tests.append(
            (
                str(test_block.get("condition_ref", "")),
                str(test_block.get("name", "")),
                status,
            )
        )
        if status == "passed":
            passed += 1
        elif status == "skipped":
            skipped += 1
        elif status == "failed":
            failed += 1

    # One run is one story: use the shared tag when the sidecars agree,
    # otherwise the run is still one story (labelled S01, the canonical one).
    story_ref = next(iter(story_refs)) if len(story_refs) == 1 else "S01"

    confirmed_ids = _extract_confirmed_ids(test_plan_state, story_ref)
    if failed > 0:
        level: ConfidenceLevel = "gap_open_question"
    elif passed == 0 and skipped > 0:
        level = "skipped_not_covered"
    elif confirmed_ids and condition_refs.issubset(confirmed_ids):
        level = "tester_confirmed"
    else:
        level = "ai_covered_unreviewed"

    tests.sort(key=lambda row: (row[0], row[1]))
    return [
        StoryConfidence(
            story_ref=story_ref,
            level=level,
            color=CONFIDENCE_COLORS[level],
            total_conditions_with_evidence=len(sidecars),
            passed_conditions=passed,
            failed_conditions=failed,
            skipped_conditions=skipped,
            tests=tuple(tests),
        )
    ]


def story_level_counts(stories: list[StoryConfidence]) -> dict[str, int]:
    """Count stories by meaning: confirmed, passed-unreviewed, gaps, skipped (t-1951).

    The dashboard ring and the coverage tab read the same split so their labels
    and numbers cannot disagree.
    """
    return {
        "confirmed": len([s for s in stories if s.level == "tester_confirmed"]),
        "unreviewed": len([s for s in stories if s.level == "ai_covered_unreviewed"]),
        "gaps": len([s for s in stories if s.level == "gap_open_question"]),
        "skipped": len([s for s in stories if s.level == "skipped_not_covered"]),
        "pending": len([s for s in stories if s.level == "partial_pending"]),
    }


def story_level_label(level: str) -> str:
    """Plain words for a story's confidence level (shared by chart and table)."""
    return _CONFIDENCE_LEVEL_LABELS.get(level, level.replace("_", " ").title())


#: Plain-English labels for the internal confidence levels. The label says what
#: the level means: "Tester Confirmed" is a sign-off in the Living Test Plan,
#: not "all tests passing".
_CONFIDENCE_LEVEL_LABELS: dict[str, str] = {
    "tester_confirmed": "Tester Confirmed",
    "ai_covered_unreviewed": "Passed, not yet reviewed",
    "partial_pending": "Partially Covered",
    "gap_open_question": "Has Failures / Gaps",
    "skipped_not_covered": "Skipped (Not Covered)",
    "not_in_scope": "Out of Scope",
}

_CONFIDENCE_LEVEL_EXPLANATIONS: dict[str, str] = {
    "tester_confirmed": "A tester signed this story off in the test plan.",
    "ai_covered_unreviewed": "The tests passed but a tester has not reviewed this story yet.",
    "partial_pending": "Some of this story's tests ran and some did not.",
    "gap_open_question": "At least one of this story's tests failed.",
    "skipped_not_covered": "Only skipped tests were recorded for this story.",
    "not_in_scope": "This story is out of scope.",
}


def _text_color_on(background: str) -> str:
    """Return a readable text colour for a confidence block fill.

    The block fills are light pastel or medium green; white on pale green is
    unreadable (j-0589). Pick dark ink or near-white by WCAG contrast so every
    block label stays readable.
    """
    raw = str(background or "").strip()
    if not raw.startswith("#") or len(raw) not in (4, 7):
        return "#f8fafc"

    def _luminance(value: str) -> float:
        digits = value[1:]
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        try:
            r, g, b = (int(digits[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
        except ValueError:
            return 0.0

        def channel(part: float) -> float:
            return part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4

        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)

    def _contrast(a: str, b: str) -> float:
        high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    candidates = ("#0b1220", "#f8fafc")
    return max(candidates, key=lambda colour: _contrast(raw, colour))


def build_confidence_heatmap(stories: list[StoryConfidence], *, show_guide: bool = True) -> go.Figure:
    """Build a flat Plotly treemap for story confidence (one block per story).

    j-0589: the old two-level treemap put a white parent label on pale green
    and overlapped the title with light annotation text. Now each story is one
    flat readable block; its status and test counts are part of the block, the
    text colour is chosen by contrast, and the explanation sits in its own
    space above the block. Empty input shows a plain readable message.
    """
    if not stories:
        fig = go.Figure()
        fig.add_annotation(
            text="No story coverage data yet.",
            xref="paper",
            yref="paper",
            x=0.5,
            y=0.5,
            xanchor="center",
            yanchor="middle",
            showarrow=False,
            font={"size": 15, "color": "#e6edf5", "family": PAGE_FONT_FAMILY},
        )
        fig.update_layout(
            margin={"t": 25, "l": 25, "r": 25, "b": 25},
            height=200,
            font={"family": PAGE_FONT_FAMILY, "color": "#e6edf5"},
            paper_bgcolor="#0b0f14",
            plot_bgcolor="#0b0f14",
        )
        return fig

    labels: list[str] = []
    ids: list[str] = []
    parents: list[str] = []
    values: list[float] = []
    colors: list[str] = []
    texts: list[str] = []
    text_colors: list[str] = []
    customdata: list[list[str]] = []

    for index, story in enumerate(stories):
        status_label = story_level_label(story.level)
        story_ref = story.story_ref if story.story_ref != "unknown" else "(No story ref)"
        counts_text = (
            f"{story.passed_conditions} passed, {story.failed_conditions} failed, {story.skipped_conditions} skipped"
        )
        labels.append(f"{story_ref} - {status_label}")
        ids.append(f"story-{index}")
        parents.append("")
        values.append(1.0)
        colors.append(story.color)
        texts.append(f"<b>{escape_html(story_ref)}</b><br>{escape_html(counts_text)}<br>{escape_html(status_label)}")
        text_colors.append(_text_color_on(story.color))
        customdata.append(
            [
                f"Story {story_ref} - {status_label}",
                f"{story.total_conditions_with_evidence} tests: {counts_text}. "
                + _CONFIDENCE_LEVEL_EXPLANATIONS.get(story.level, ""),
            ]
        )

    fig = go.Figure(
        go.Treemap(
            labels=labels,
            ids=ids,
            parents=parents,
            values=values,
            text=texts,
            texttemplate="%{text}",
            customdata=customdata,
            hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]}<extra></extra>",
            branchvalues="total",
            marker={"colors": colors, "line": {"width": 1, "color": "#334155"}},
            tiling={"pad": 3},
            textposition="middle center",
            textfont={"family": PAGE_FONT_FAMILY, "size": 16, "color": text_colors},
        )
    )

    fig.update_layout(
        margin={"t": 145 if show_guide else 20, "l": 20, "r": 20, "b": 20},
        height=340 if show_guide else 260,
        font={"family": PAGE_FONT_FAMILY, "color": "#e6edf5"},
        paper_bgcolor="#0b0f14",
        plot_bgcolor="#0b0f14",
        hoverlabel={
            "bgcolor": "#111827",
            "bordercolor": "#4b5563",
            "font": {"size": 13, "color": "#F9FAFB", "family": PAGE_FONT_FAMILY},
        },
    )

    if show_guide:
        fig.add_annotation(
            text=(
                "<b>Story Coverage Overview</b><br>"
                "How to read: one coloured block = one user story. "
                "Pale green = passed, not yet reviewed. "
                "Dark green = confirmed by a tester in the test plan.<br>"
                "Pink = has failures. Grey = only skipped. Amber = partly covered."
            ),
            xref="paper",
            yref="paper",
            x=0,
            y=1.04,
            yanchor="bottom",
            showarrow=False,
            font={"size": 13, "color": "#e6edf5", "family": PAGE_FONT_FAMILY},
            align="left",
        )
    return fig


# ---------------------------------------------------------------------------
# Tier 3: Per-URL Suite Heatmap (moved from evidence_report.py)
# ---------------------------------------------------------------------------


_WIDE_TEXT_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "label", "caption", "legend", "td", "th"})


def _clamp_pct(value: float) -> float:
    return max(0.0, min(100.0, value))


def _marker_pct_for_step(
    step: dict[str, Any],
    element: dict[str, Any],
    viewport_pct: dict[str, Any],
) -> dict[str, float]:
    """Return the percentage point to draw a step marker on.

    A block-level heading or paragraph spans the full page width, so its box
    centre is blank space far from the text. A check on the order-confirmation
    heading was drawn at the middle of the page instead of on the words
    (j-0589). For a wide text element, place the marker on the estimated text
    run; when the sidecar recorded the exact text rectangle (``text_pct``),
    use that. Buttons, links, fields and compact elements keep their measured
    centre.

    The returned point stays inside the element's own box, so the live
    alignment check still hits the claimed element.
    """
    x_raw = viewport_pct.get("x")
    y_raw = viewport_pct.get("y")
    if not isinstance(x_raw, (int, float)) or not isinstance(y_raw, (int, float)):
        return {"x": float(x_raw or 0.0), "y": float(y_raw or 0.0)}
    # Keep the recorded value untouched for the common case: legacy pixel
    # payloads must stay out of range so the artifact validator flags them.
    base = {"x": float(x_raw), "y": float(y_raw)}

    raw_text_pct = element.get("text_pct")
    if isinstance(raw_text_pct, dict):
        tx = raw_text_pct.get("x")
        ty = raw_text_pct.get("y")
        if isinstance(tx, (int, float)) and isinstance(ty, (int, float)):
            return {"x": _clamp_pct(float(tx)), "y": _clamp_pct(float(ty))}

    tag = str(element.get("tag") or "").strip().lower()
    if tag not in _WIDE_TEXT_TAGS:
        return base
    bbox = element.get("bbox")
    if not isinstance(bbox, dict):
        return base
    width = bbox.get("width")
    height = bbox.get("height")
    doc_width = element.get("doc_width")
    if not (
        isinstance(width, (int, float))
        and isinstance(height, (int, float))
        and isinstance(doc_width, (int, float))
        and float(width) > 0
        and float(height) > 0
        and float(doc_width) > 0
    ):
        return base
    bw, bh, dw = float(width), float(height), float(doc_width)
    # Only a wide, text-height element has the full-width-centre problem.
    if bw < 0.5 * dw or bw < 4.0 * bh:
        return base
    raw_result = step.get("result")
    result: dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}
    raw_text = result.get("matched_text") or element.get("text") or ""
    text = " ".join(str(raw_text).split()) if isinstance(raw_text, str) else ""
    if not text:
        return base
    left_px = (base["x"] / 100.0 * dw) - (bw / 2.0)
    # A glyph is roughly 0.42 of the line height wide; clamp to the box.
    text_px = min(bw, max(bh, len(text) * bh * 0.42))
    cx_px = max(0.0, min(dw, left_px + (text_px / 2.0)))
    return {"x": _clamp_pct(cx_px / dw * 100.0), "y": base["y"]}


def _sidecar_touched_urls(sidecar: dict[str, Any]) -> set[str]:
    """Return every normalised URL a test sidecar shows the test reached."""
    urls: set[str] = set()
    page_block = sidecar.get("page")
    if isinstance(page_block, dict):
        page_url = _normalise_url(str(page_block.get("url") or ""))
        if page_url:
            urls.add(page_url)
    steps = sidecar.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict):
                continue
            for key in ("url", "frame_url"):
                value = _normalise_url(str(step.get(key) or ""))
                if value:
                    urls.add(value)
            element = step.get("element")
            if isinstance(element, dict):
                value = _normalise_url(str(element.get("measured_url") or ""))
                if value:
                    urls.add(value)
            if "navigate" in str(step.get("type") or "").lower():
                value = _normalise_url(str(step.get("value") or ""))
                if value:
                    urls.add(value)
    return urls


def tests_reaching_url(
    evidence_dir: Path,
    page_url: str,
    sidecar_paths: Sequence[Path] | None = None,
) -> dict[str, str]:
    """Map each test that reached *page_url* to its honest test status."""
    target = _normalise_url(page_url)
    reached: dict[str, str] = {}
    if not target or not evidence_dir.exists():
        return reached
    for sidecar_path in _scoped_sidecar_paths(evidence_dir, sidecar_paths):
        sidecar = _safe_read_json(sidecar_path)
        if not sidecar:
            continue
        if target not in _sidecar_touched_urls(sidecar):
            continue
        test_block = sidecar.get("test")
        test: dict[str, Any] = test_block if isinstance(test_block, dict) else {}
        name = str(test.get("name") or "")
        if not name:
            continue
        steps = sidecar.get("steps")
        reached[name] = effective_test_status(test, steps if isinstance(steps, list) else [])
    return reached


def _extract_step_points_by_url(
    sidecar: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Return (points_by_url, frames_by_url) from one sidecar.

    Every step is attributed to the page it RAN on, not to the page it ended
    on: a click is measured before it runs, so a link that navigates would
    otherwise move its own marker to the destination page (B-105). The page a
    step ran on is the page the previous step left us on; a step that records
    its own measurement URL (``element.measured_url``) states it outright.

    ``frames_by_url`` lists the screenshots captured on each page, with the
    size of the document each captured, so a marker can be matched to the
    frame it was measured in.

    t-1951: a non-passing step with no measurable element (a failed assertion
    whose target could not be located, a skipped control) is kept as an
    UNLOCATED point (``located=False``, no x/y) on the page it ran on, so the
    summary and outcome list tell the truth instead of showing Failed 0. A
    failed or skipped test with no matching step keeps one unlocated
    test-outcome point for the same reason. Each point also carries its test's
    name and outcome, so a circle can count TESTS rather than hits.
    """
    steps = sidecar.get("steps", [])
    if not isinstance(steps, list):
        return {}, {}

    test_block = sidecar.get("test", {})
    if not isinstance(test_block, dict):
        test_block = {}
    test_name = str(test_block.get("name", "") or "")
    test_status = effective_test_status(test_block, steps)

    points_by_url: dict[str, list[dict[str, Any]]] = {}
    frames_by_url: dict[str, list[dict[str, Any]]] = {}

    page_block = sidecar.get("page", {})
    fallback_url = _normalise_url(str(page_block.get("url", ""))) if isinstance(page_block, dict) else ""

    current_segment_url = ""  # the last navigate's destination (legacy sidecars)
    prev_url = ""  # the page the previous step left us on
    test_pages: list[str] = []

    def _add_point(page_url: str, point: dict[str, Any]) -> None:
        points_by_url.setdefault(page_url, []).append(point)
        if page_url not in test_pages:
            test_pages.append(page_url)

    for step in steps:
        if not isinstance(step, dict):
            continue
        step_type = str(step.get("type", "")).lower()
        raw_element = step.get("element")
        element: dict[str, Any] = raw_element if isinstance(raw_element, dict) else {}
        step_url = str(step.get("url") or "")
        shot = str(step.get("screenshot") or "")

        # The page this step RAN on.
        if "navigate" in step_type:
            page_url = _normalise_url(str(step.get("value") or step_url or current_segment_url))
            if page_url:
                current_segment_url = page_url
        else:
            measured_url = str(element.get("measured_url") or "")
            if measured_url:
                page_url = _normalise_url(measured_url)
            elif step_url:
                page_url = prev_url or _normalise_url(step_url)
            else:
                page_url = current_segment_url or fallback_url

        # The frame the step captured shows the page the step ENDED on.
        frame_url = _normalise_url(str(step.get("frame_url") or step_url or current_segment_url))
        if shot and frame_url:
            frames_by_url.setdefault(frame_url, []).append(
                {
                    "rel": shot,
                    "doc_width": step.get("frame_doc_width"),
                    "doc_height": step.get("frame_doc_height"),
                }
            )

        raw_result = step.get("result")
        result: dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}
        raw_run_count = result.get("run_count")
        run_count = int(raw_run_count) if isinstance(raw_run_count, (int, float)) else 1
        status = str(result.get("status") or "passed").strip().lower()
        if result.get("off_course"):
            # Every later step after the first failure is off-course: it ran,
            # but is not clean evidence and must not count as Passed (d-0377).
            status = "after_failure"
        elif is_failed_step(step):
            status = "failed"
        elif status not in ("passed", "partial_pass", "failed", "skipped"):
            status = "passed"

        common: dict[str, Any] = {
            "test_name": test_name,
            "test_status": test_status,
            "step_number": step.get("step"),
        }

        if "navigate" in step_type:
            if page_url:
                _add_point(
                    page_url,
                    {
                        "type": "navigate",
                        "x": 50.0,
                        "y": 50.0,
                        "run_count": run_count,
                        "status": status,
                        "locator": "",
                        "label": str(step.get("label") or ""),
                        "element_id": "",
                        "tag": "",
                        "arrival": True,
                        "located": True,
                        "doc_width": None,
                        "doc_height": None,
                        **common,
                    },
                )
            prev_url = frame_url or prev_url
            continue

        viewport_pct = element.get("viewport_pct")
        placed = False
        if isinstance(viewport_pct, dict) and page_url:
            x = viewport_pct.get("x")
            y = viewport_pct.get("y")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                placed = True
                marker_pct = _marker_pct_for_step(step, element, viewport_pct)
                _add_point(
                    page_url,
                    {
                        "type": step_type,
                        "x": marker_pct["x"],
                        "y": marker_pct["y"],
                        "run_count": run_count,
                        "status": status,
                        "locator": str(step.get("locator") or ""),
                        "label": str(step.get("label") or ""),
                        "element_id": str(element.get("element_id") or ""),
                        "tag": str(element.get("tag") or ""),
                        "arrival": False,
                        "located": True,
                        "doc_width": element.get("doc_width"),
                        "doc_height": element.get("doc_height"),
                        **common,
                    },
                )
        if not placed and page_url and status in ("failed", "partial_pass", "skipped", "after_failure"):
            # No measurable element: keep the claim on the page it ran on.
            _add_point(
                page_url,
                {
                    "type": step_type or "assertion",
                    "x": None,
                    "y": None,
                    "run_count": run_count,
                    "status": status,
                    "locator": str(step.get("locator") or ""),
                    "label": str(step.get("label") or ""),
                    "element_id": str(element.get("element_id") or ""),
                    "tag": str(element.get("tag") or ""),
                    "arrival": False,
                    "located": False,
                    "doc_width": None,
                    "doc_height": None,
                    **common,
                },
            )

        prev_url = frame_url or prev_url

    # A failed or skipped test with no matching step point still happened: keep
    # one unlocated outcome point on the page it touched, so its page cannot
    # read Failed 0 / Skipped 0 for it.
    if test_status in ("failed", "skipped"):
        pages = list(test_pages) or ([fallback_url] if fallback_url else [])
        already = any(
            point.get("test_name") == test_name and point.get("status") == test_status
            for page in pages
            for point in points_by_url.get(page, [])
        )
        if pages and not already:
            _add_point(
                pages[0],
                {
                    "type": "test",
                    "x": None,
                    "y": None,
                    "run_count": 1,
                    "status": test_status,
                    "locator": "",
                    "label": "test outcome",
                    "element_id": "",
                    "tag": "",
                    "arrival": False,
                    "located": False,
                    "doc_width": None,
                    "doc_height": None,
                    "test_name": test_name,
                    "test_status": test_status,
                    "step_number": None,
                },
            )

    return points_by_url, frames_by_url


def _point_matches_frame(point: dict[str, Any], frame: dict[str, Any]) -> bool:
    """Return True when *point* may be drawn on *frame*.

    A marker's percentage is only meaningful against the document it was
    measured in, so the document sizes must match. A sidecar or a frame that
    does not record its size cannot be checked — the match is accepted and
    reported as unverified, which is the legacy behaviour.
    """
    point_w = point.get("doc_width")
    point_h = point.get("doc_height")
    if not isinstance(point_w, (int, float)) or not isinstance(point_h, (int, float)):
        return True
    frame_w = frame.get("doc_width")
    frame_h = frame.get("doc_height")
    if not isinstance(frame_w, (int, float)) or not isinstance(frame_h, (int, float)):
        return True
    return int(point_w) == int(frame_w) and int(point_h) == int(frame_h)


def _dominant_status(status_counts: dict[str, int]) -> str:
    """Return the status that best describes an element.

    The most common status wins. On a tie the worse status wins: an element
    that failed once out of two attempts did fail.
    """
    if not status_counts:
        return "passed"
    severity = {"failed": 4, "partial_pass": 3, "after_failure": 2, "skipped": 1, "passed": 0}
    return max(status_counts.items(), key=lambda kv: (kv[1], severity.get(kv[0], 0)))[0]


def _scoped_sidecar_paths(evidence_dir: Path, sidecar_paths: Sequence[Path] | None) -> list[Path]:
    """The sidecars for this report: an explicit filtered set, else all on disk."""
    if sidecar_paths is not None:
        return sorted(sidecar_paths)
    return sorted(evidence_dir.glob("*.evidence.json"))


def list_evidence_urls(
    evidence_dir: Path,
    *,
    sidecar_paths: Sequence[Path] | None = None,
) -> list[str]:
    """Return the page URLs that have evidence points, most-covered first.

    Each URL is one page of the product under test; the suite heatmap is
    rendered per URL, so this is the list of pages a report can show.
    t-2165: ``sidecar_paths`` scopes the list to the same sidecars a partial
    report shows, so a stale sidecar's URL cannot leak into the report.
    """
    if not evidence_dir.exists():
        return []
    counts: dict[str, int] = {}
    for sidecar_path in _scoped_sidecar_paths(evidence_dir, sidecar_paths):
        sidecar = _safe_read_json(sidecar_path)
        if not sidecar:
            continue
        points_by_url, _frames = _extract_step_points_by_url(sidecar)
        for url, points in points_by_url.items():
            counts[url] = counts.get(url, 0) + len(points)
    return [url for url, _count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def _is_located_point(point: dict[str, Any]) -> bool:
    """True when a point has a drawable position (not an unlocated outcome)."""
    if point.get("arrival"):
        return False
    if point.get("located") is False:
        return False
    return isinstance(point.get("x"), (int, float)) and isinstance(point.get("y"), (int, float))


def _layout_key_for(point: dict[str, Any]) -> tuple[int, int] | None:
    """The document layout (width, height) a point was measured on, if known."""
    width = point.get("doc_width")
    height = point.get("doc_height")
    if isinstance(width, (int, float)) and isinstance(height, (int, float)) and width > 0 and height > 0:
        return (int(width), int(height))
    return None


def _aggregate_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate a layout's drawn points per element (t-1951).

    Two points are the same element when they name the same locator, or (with
    no locator) the same exact position. The old 2%-of-document tolerance was
    156 px vertical on a 7813 px page, so distinct nearby elements could merge.
    ``test_count`` is the number of distinct TESTS that hit the element; the
    circle shows that, not the raw hit count.
    """
    aggregated: dict[str, dict[str, Any]] = {}
    for point in points:
        locator = str(point.get("locator") or "")
        if locator:
            key = f"loc:{locator}"
        else:
            key = f"pos:{float(point['x']):.2f}_{float(point['y']):.2f}"
        elem = aggregated.get(key)
        if elem is None:
            elem = {
                "x": point["x"],
                "y": point["y"],
                "statuses": [],
                "types": set(),
                "locators": set(),
                "labels": set(),
                "element_ids": set(),
                "tags": set(),
                "tests": set(),
                "hits": 0,
            }
            aggregated[key] = elem
        elem["statuses"].append(point.get("status", "passed"))
        if point.get("type"):
            elem["types"].add(str(point.get("type")))
        if locator:
            elem["locators"].add(locator)
        if point.get("label"):
            elem["labels"].add(point["label"])
        if point.get("element_id"):
            elem["element_ids"].add(point["element_id"])
        if point.get("tag"):
            elem["tags"].add(point["tag"])
        elem["tests"].add(str(point.get("test_name") or ""))
        elem["hits"] += 1

    out: list[dict[str, Any]] = []
    for elem in aggregated.values():
        status_counts: dict[str, int] = {}
        for status in elem["statuses"]:
            status_counts[status] = status_counts.get(status, 0) + 1
        total = len(elem["statuses"])
        tests = sorted(t for t in elem["tests"] if t)
        test_count = len(tests) if tests else 1
        out.append(
            {
                "x": elem["x"],
                "y": elem["y"],
                "statuses": list(elem["statuses"]),
                "types": sorted(str(kind) for kind in elem["types"]),
                "locators": list(elem["locators"])[:3],
                "labels": list(elem["labels"])[:3],
                "element_ids": list(elem["element_ids"]),
                "tags": list(elem["tags"]),
                "total": total,
                "hits": int(elem["hits"]),
                "tests": tests,
                "test_count": test_count,
                "run_count": test_count,
                "passed": status_counts.get("passed", 0),
                "failed": status_counts.get("failed", 0),
                "partial_pass": status_counts.get("partial_pass", 0),
                "skipped": status_counts.get("skipped", 0),
                "after_failure": status_counts.get("after_failure", 0),
                "dominant_status": _dominant_status(status_counts),
            }
        )
    return out


def _layout_blocks(
    located: list[dict[str, Any]],
    frames: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One block per document layout (t-1951): each drawn on its own frame.

    The old code picked ONE frame for the whole page and dropped every point
    measured on another layout ("not drawn"). Each layout now gets its own
    frame and its own points; a point is never dropped because another test
    had a different page height.
    """
    order: list[tuple[int, int] | None] = []
    grouped: dict[tuple[int, int] | None, list[dict[str, Any]]] = {}
    for point in located:
        key = _layout_key_for(point)
        if key not in grouped:
            order.append(key)
            grouped[key] = []
        grouped[key].append(point)

    def _frame_for(key: tuple[int, int] | None) -> dict[str, Any] | None:
        if not frames:
            return None
        if key is not None:
            for frame in frames:
                fw, fh = frame.get("doc_width"), frame.get("doc_height")
                if isinstance(fw, (int, float)) and isinstance(fh, (int, float)) and (int(fw), int(fh)) == key:
                    return frame
        for frame in frames:
            fw, fh = frame.get("doc_width"), frame.get("doc_height")
            if not isinstance(fw, (int, float)) or not isinstance(fh, (int, float)):
                return frame  # legacy frame with no recorded size
        return None

    sized = [key for key in order if key is not None]
    unsized = grouped.get(None, [])
    blocks: list[dict[str, Any]] = []
    for key in sized:
        blocks.append({"layout": key, "frame": _frame_for(key), "points": list(grouped[key])})
    if unsized:
        if blocks:
            # Points with no recorded document size are legacy: draw them on the
            # first layout's frame (the old behaviour for sizeless points).
            blocks[0]["points"].extend(unsized)
        else:
            blocks.append({"layout": None, "frame": _frame_for(None), "points": list(unsized)})
    if not blocks and located:
        blocks.append({"layout": None, "frame": _frame_for(None), "points": list(located)})
    return blocks


def _outcome_list_html(unlocated: list[dict[str, Any]]) -> str:
    """The visible list of failed/skipped checks that have no element position."""
    if not unlocated:
        return ""
    items: list[str] = []
    status_words = {
        "passed": "Passed",
        "failed": "Failed",
        "error": "Error",
        "skipped": "Skipped",
        "partial_pass": "Partial pass",
        "after_failure": "After failure",
    }
    for point in unlocated:
        status = str(point.get("status", ""))
        status_word = status_words.get(status, status.replace("_", " ").title())
        colour = _STATUS_COLORS.get(status, "#6B7280")
        label = escape_html(str(point.get("label") or point.get("type") or "check"))
        test_name = escape_html(str(point.get("test_name") or ""))
        locator = str(point.get("locator") or "")
        locator_html = f" <code>{escape_html(locator)}</code>" if locator else ""
        if label == "test outcome":
            detail = "test outcome"
        else:
            detail = f"{label}{locator_html}"
        items.append(
            f"<li><span style='color:{colour};font-weight:700;'>{escape_html(status_word)}</span>"
            f" - <strong>{test_name}</strong> {detail}</li>"
        )
    return (
        "<div class='heatmap-outcomes' style='border:1px solid #fecaca;background:#fef2f2;"
        "border-radius:8px;padding:8px 12px;margin-bottom:10px;color:#7f1d1d;'>"
        "<div style='font-weight:600;margin-bottom:2px;'>"
        f"Steps with no position on the screenshot ({len(unlocated)})</div>"
        "<div style='font-size:11px;color:#7f1d1d;margin-bottom:4px;'>"
        "These steps failed or were skipped before an element could be found, so they cannot be "
        "drawn as a circle on the screenshot:</div>"
        "<ul style='margin:0 0 0 18px;padding:0;font-size:12px;'>" + "".join(items) + "</ul></div>"
    )


_HEATMAP_BLOCK_JS = """
(() => {{
  const COLORS = {colors_json};
  const STATUS_COLORS = {status_colors_json};
  const aggregated = {aggregated_json};
  const WRAPPER = document.getElementById("suite-heat-{instance}");
  const ROOT = document.getElementById("suite-layout-{block_id}");
  if (!WRAPPER || !ROOT) {{ return; }}
  const wrap = ROOT.querySelector(".suite-wrap");
  const svg = ROOT.querySelector("svg.suite-svg");
  const img = ROOT.querySelector(".suite-img");
  const tableBody = ROOT.querySelector(".element-table-body");

  let currentFilter = "all";

  function escapeHtml(v) {{
    return String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }}

  function baseRadius(testCount) {{
    const tc = Number(testCount || 1);
    return 18 + Math.min(tc * 3, 40);
  }}

  function getDominantColor(status) {{
    return STATUS_COLORS[status] || "#999";
  }}

  function actionLabel(kind) {{
    const labels = {{ click: "Click", fill: "Fill", assertion: "Check", navigate: "Navigate", wait: "Wait" }};
    const key = String(kind || "").toLowerCase();
    return labels[key] || String(kind || "Step");
  }}

  function renderTable() {{
    const filtered = currentFilter === "all"
      ? aggregated
      : aggregated.filter(e => e.dominant_status === currentFilter);
    tableBody.innerHTML = filtered.map((elem, idx) => {{
      const dominantColor = getDominantColor(elem.dominant_status);
      const locator = elem.locators[0] || "-";
      const element = `${{elem.tags[0] || 'element'}}${{elem.element_ids[0] ? '#' + elem.element_ids[0] : ''}}`;
      const labels = (elem.labels || []).join(", ") || "-";
      const actions = (elem.types || []).map(actionLabel).join(", ") || "Step";
      const testsTitle = (elem.tests || []).join(", ");
      return `
        <tr style="border-bottom:1px solid #f0f0f0;cursor:pointer;" data-element-idx="${{idx}}" title="${{escapeHtml(testsTitle)}}">
          <td style="padding:6px;">${{Number(elem.x).toFixed(1)}}%, ${{Number(elem.y).toFixed(1)}}%</td>
          <td style="padding:6px;color:${{dominantColor}};font-weight:600;">${{element}}</td>
          <td style="padding:6px;font-size:11px;">${{escapeHtml(locator)}}</td>
          <td style="padding:6px;">${{escapeHtml(actions)}}</td>
          <td style="padding:6px;">${{escapeHtml(labels)}}</td>
          <td style="padding:6px;text-align:center;">${{elem.test_count}}</td>
          <td style="padding:6px;text-align:center;">${{elem.total}}</td>
          <td style="padding:6px;text-align:center;color:${{STATUS_COLORS.passed}};">${{elem.passed}}</td>
          <td style="padding:6px;text-align:center;color:${{STATUS_COLORS.after_failure}};">${{elem.after_failure}}</td>
          <td style="padding:6px;text-align:center;color:${{STATUS_COLORS.partial_pass}};">${{elem.partial_pass}}</td>
          <td style="padding:6px;text-align:center;color:${{STATUS_COLORS.failed}};">${{elem.failed}}</td>
          <td style="padding:6px;text-align:center;color:${{STATUS_COLORS.skipped}};">${{elem.skipped}}</td>
        </tr>
      `;
    }}).join("");
  }}

  function highlightRow(idx) {{
    tableBody.querySelectorAll("tr").forEach(row => {{
      const rowIdx = Number(row.getAttribute("data-element-idx"));
      row.style.background = rowIdx === idx ? "#fef3c7" : "";
    }});
    const target = tableBody.querySelector(`tr[data-element-idx="${{idx}}"]`);
    if (target && target.scrollIntoView) target.scrollIntoView({{ block: "nearest" }});
  }}

  function render() {{
    let w = 0;
    let h = 0;
    if (img && img.getBoundingClientRect) {{
      const r = img.getBoundingClientRect();
      w = r.width;
      h = r.height;
    }}
    if (!w || !h) {{
      const r = wrap.getBoundingClientRect();
      w = r.width;
      h = r.height;
    }}
    svg.setAttribute("width", String(w));
    svg.setAttribute("height", String(h));
    svg.setAttribute("viewBox", `0 0 ${{w}} ${{h}}`);

    const filtered = currentFilter === "all"
      ? aggregated
      : aggregated.filter(e => e.dominant_status === currentFilter);

    const out = [];
    filtered.forEach((elem, idx) => {{
      const color = getDominantColor(elem.dominant_status);
      const r = baseRadius(elem.test_count);
      const cx = (Number(elem.x) / 100) * w;
      const cy = (Number(elem.y) / 100) * h;
      const opacity = Math.min(0.3 + (Number(elem.test_count || 1) * 0.1), 0.9);

      const locator = elem.locators[0] || "N/A";
      const labels = elem.labels.join(", ") || "N/A";
      const actions = (elem.types || []).map(actionLabel).join(", ") || "N/A";
      const tests = (elem.tests || []).join(", ") || "N/A";
      const tooltip = `Circle for ${{escapeHtml(locator)}}\nAction: ${{escapeHtml(actions)}}\nStep label: ${{escapeHtml(labels)}}\nTests that used it: ${{elem.test_count}}\nSteps on it: ${{elem.total}} (passed ${{elem.passed}}, after failure ${{elem.after_failure}}, failed ${{elem.failed}}, partial ${{elem.partial_pass}}, skipped ${{elem.skipped}})\nTest names: ${{escapeHtml(tests)}}`;

      out.push(`
        <g class="point-group" style="cursor:pointer;pointer-events:auto;" data-element-idx="${{idx}}">
          <circle cx="${{cx}}" cy="${{cy}}" r="${{r}}" fill="none" stroke="white" stroke-width="4" opacity="${{opacity}}" />
          <circle cx="${{cx}}" cy="${{cy}}" r="${{r}}" fill="none" stroke="${{color}}" stroke-width="3" opacity="${{opacity}}" />
          <circle cx="${{cx}}" cy="${{cy}}" r="${{Math.max(10, r - 12)}}" fill="none" stroke="${{color}}" stroke-width="2" opacity="${{opacity}}" />
          <text x="${{cx}}" y="${{cy + 5}}" font-size="14" font-weight="bold" fill="${{color}}" text-anchor="middle" style="pointer-events:none;">${{elem.test_count}}</text>
          <title>${{tooltip}}</title>
        </g>
      `);
    }});
    svg.innerHTML = out.join("");
    svg.querySelectorAll(".point-group").forEach(group => {{
      group.addEventListener("click", () => highlightRow(Number(group.getAttribute("data-element-idx"))));
    }});

    const rows = tableBody.querySelectorAll("tr");
    rows.forEach((row, idx) => {{
      row.addEventListener("mouseenter", () => {{
        const circles = svg.querySelectorAll(`[data-element-idx="${{idx}}"] circle`);
        circles.forEach(c => {{
          c.setAttribute("stroke-width", "5");
          c.setAttribute("opacity", "1");
        }});
      }});
      row.addEventListener("mouseleave", () => {{
        render();
      }});
      row.addEventListener("click", () => highlightRow(idx));
    }});
  }}

  ROOT.querySelectorAll(".heatmap-filter-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      currentFilter = btn.dataset.filter;
      render();
      renderTable();
    }});
  }});

  const ro = new ResizeObserver(() => render());
  ro.observe(wrap);
  if (img && img.addEventListener) {{
    img.addEventListener("load", () => render());
  }}
  render();
  renderTable();
}})();
"""


def _background_html(
    *,
    evidence_dir: Path,
    frame: dict[str, Any] | None,
    block_id: str,
    max_width: int,
) -> str:
    """The background image tag for one layout block (placeholder when no frame)."""
    if frame is not None:
        background_rel = str(frame.get("rel") or "")
        image_path = (
            (evidence_dir.parent / background_rel).resolve()
            if background_rel.startswith("evidence/")
            else (evidence_dir / background_rel).resolve()
        )
        image_data_uri = _safe_embed_image_data_uri(image_path)
        if max_width > 0:
            preview_uri = embed_preview_data_uri(image_path, max_width=max_width)
            if preview_uri:
                image_data_uri = preview_uri
        if image_data_uri:
            return (
                f'<img class="suite-img" id="suite-img-{block_id}" src="{image_data_uri}" '
                f'alt="suite screenshot" style="display:block;width:100%;max-width:{max_width or 1100}px;height:auto;" />'
            )
    return (
        f'<div class="suite-img" id="suite-img-{block_id}" style="width:100%;aspect-ratio:16/9;border-radius:8px;'
        'border:1px dashed #ddd;display:flex;align-items:center;justify-content:center;color:#666;">'
        "No screenshot available for this page. Rendering points only.</div>"
    )


def generate_suite_heatmap(
    *,
    evidence_dir: Path,
    page_url: str,
    max_width: int = 0,
    instance: str = "",
    sidecar_paths: Sequence[Path] | None = None,
) -> str:
    """Render a suite-level heatmap for one page URL across all sidecars.

    t-1951 redesign:
    - Points are drawn on the frame of the layout they were measured on; a page
      whose tests saw two document layouts gets one block per layout, so no
      layout is dropped.
    - Failed/skipped element steps with no measurable element are an UNLOCATED point
      on the page they ran on: they are counted in the summary and listed in a
      visible "Steps with no position on the screenshot" box, so Failed/Skipped cannot
      read 0 for a failed or skipped run.
    - A circle's number is the number of TESTS that hit the element (not raw
      hits); its colour is the dominant outcome.
    - Points merge by element identity (locator) or exact position, never by a
      percentage tolerance of the whole document.

    Args:
        evidence_dir: The package's ``evidence/`` directory.
        page_url: The page to render.
        max_width: Cap on the embedded background width in pixels. Above 0 the
            background is embedded as a downscaled preview; 0 embeds the
            full-resolution capture.
        instance: Unique id for this heatmap inside the page. A report can
            carry one heatmap per page, and each heatmap's script must scope
            itself to its own block. Defaults to a hash of the page URL.
    """
    if not evidence_dir.exists():
        return "<div style='padding:12px;border:1px solid #eee;border-radius:8px;'>Evidence directory not found.</div>"

    target_norm = _normalise_url(page_url)
    all_points: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    reached_outcomes: dict[str, str] = {}

    for sidecar_path in _scoped_sidecar_paths(evidence_dir, sidecar_paths):
        sidecar = _safe_read_json(sidecar_path)
        if not sidecar:
            continue
        points_by_url, frames_by_url = _extract_step_points_by_url(sidecar)
        touched = (
            target_norm in _sidecar_touched_urls(sidecar)
            or target_norm in points_by_url
            or target_norm in frames_by_url
        )
        if touched:
            test_block = sidecar.get("test")
            test: dict[str, Any] = test_block if isinstance(test_block, dict) else {}
            name = str(test.get("name") or "")
            if name and name not in reached_outcomes:
                steps_raw = sidecar.get("steps")
                steps_list = steps_raw if isinstance(steps_raw, list) else []
                reached_outcomes[name] = effective_test_status(test, steps_list)
        current_points = points_by_url.get(target_norm, [])
        if not current_points:
            continue
        all_points.extend(current_points)
        frames.extend(frames_by_url.get(target_norm, []))

    if not all_points:
        escaped = escape_html(page_url)
        return (
            f"<div style='padding:12px;border:1px solid #eee;border-radius:8px;'>"
            f"No evidence points found for <code>{escaped}</code>.</div>"
        )

    arrivals = [p for p in all_points if p.get("arrival")]
    non_arrival = [p for p in all_points if not p.get("arrival")]
    located = [p for p in non_arrival if _is_located_point(p)]
    unlocated = [p for p in non_arrival if not _is_located_point(p)]

    status_counts: dict[str, int] = {}
    for point in non_arrival:
        status = str(point.get("status", "passed"))
        status_counts[status] = status_counts.get(status, 0) + 1

    # Test outcomes for every test that reached this page (by step URL, frame
    # URL, click navigation or page URL), not only tests with a circle here.
    test_outcomes = reached_outcomes
    tp = sum(1 for s in test_outcomes.values() if s == "passed")
    tf = sum(1 for s in test_outcomes.values() if s == "failed")
    ts = sum(1 for s in test_outcomes.values() if s == "skipped")

    blocks = _layout_blocks(located, frames)
    instance = instance or hashlib.sha1(page_url.encode("utf-8")).hexdigest()[:10]
    safe_url = escape_html(page_url)
    colors_json = json_for_script(_EVIDENCE_STEP_COLORS)
    status_colors_json = json_for_script(_STATUS_COLORS)

    block_parts: list[str] = []
    for idx, block in enumerate(blocks):
        block_id = f"{instance}-{idx}"
        layout = block["layout"]
        layout_label = f"{layout[0]}x{layout[1]}" if layout is not None else "unspecified"
        aggregated = _aggregate_points(block["points"])
        aggregated_json = json_for_script(aggregated)
        bg_html = _background_html(
            evidence_dir=evidence_dir,
            frame=block["frame"],
            block_id=block_id,
            max_width=max_width,
        )
        script = _HEATMAP_BLOCK_JS.format(
            colors_json=colors_json,
            status_colors_json=status_colors_json,
            aggregated_json=aggregated_json,
            instance=instance,
            block_id=block_id,
        )
        height_text = f"page height {layout[1]} px" if layout is not None else "page height not recorded"
        circle_word = "circle" if len(aggregated) == 1 else "circles"
        block_parts.append(
            f"""
  <div class="suite-heatmap-layout" id="suite-layout-{block_id}" data-layout="{escape_html(layout_label)}" style="margin-top:12px;">
    <div style="font-weight:600;font-size:13px;margin-bottom:6px;">Screenshot {idx + 1} of {len(blocks)} - {escape_html(height_text)} - {len(block["points"])} click, fill and check steps, {len(aggregated)} {circle_word} shown</div>
    <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap;">
      <button class="heatmap-filter-btn" data-filter="all" style="padding:4px 12px;border:1px solid #ddd;border-radius:16px;background:#fff;cursor:pointer;font-size:12px;">All</button>
      <button class="heatmap-filter-btn" data-filter="passed" style="padding:4px 12px;border:1px solid #1D9E75;border-radius:16px;background:#1D9E75;color:#fff;cursor:pointer;font-size:12px;">Passed</button>
      <button class="heatmap-filter-btn" data-filter="partial_pass" style="padding:4px 12px;border:1px solid #FAC775;border-radius:16px;background:#FAC775;color:#333;cursor:pointer;font-size:12px;">Partial pass</button>
      <button class="heatmap-filter-btn" data-filter="failed" style="padding:4px 12px;border:1px solid #F09595;border-radius:16px;background:#F09595;color:#333;cursor:pointer;font-size:12px;">Failed</button>
      <button class="heatmap-filter-btn" data-filter="after_failure" style="padding:4px 12px;border:1px solid #D97706;border-radius:16px;background:#D97706;color:#fff;cursor:pointer;font-size:12px;">After failure</button>
    </div>
    <div class="suite-wrap" style="position:relative;width:100%;max-width:{max_width or 1100}px;max-height:640px;overflow:auto;border:1px solid #eee;border-radius:8px;background:#fafafa;">
      {bg_html}
      <svg class="suite-svg" id="suite-svg-{block_id}" style="position:absolute;left:0;top:0;pointer-events:none;z-index:5;"></svg>
    </div>
    <div id="element-details-{block_id}" style="margin-top:12px;border-top:1px solid #eee;padding-top:10px;">
      <div style="font-weight:600;margin-bottom:2px;">Elements on this screenshot (click a circle to highlight its row; hover a row to highlight its circle)</div>
      <div style="font-size:11px;color:#6b7280;margin-bottom:8px;">A step is one action or check in one test. Each row is one element. Action = Click, Fill or Check. Tests = how many different tests used the element. Steps = how many steps used it.</div>
      <table style="width:100%;border-collapse:collapse;font-size:12px;">
        <thead>
          <tr style="border-bottom:2px solid #eee;text-align:left;">
            <th style="padding:6px;">Position on page</th>
            <th style="padding:6px;">Element</th>
            <th style="padding:6px;">Locator</th>
            <th style="padding:6px;">Action</th>
            <th style="padding:6px;">Step label</th>
            <th style="padding:6px;">Tests</th>
            <th style="padding:6px;">Steps</th>
            <th style="padding:6px;">Passed</th>
            <th style="padding:6px;">After failure</th>
            <th style="padding:6px;">Partial pass</th>
            <th style="padding:6px;">Failed</th>
            <th style="padding:6px;">Skipped</th>
          </tr>
        </thead>
        <tbody class="element-table-body" id="element-table-body-{block_id}">
        </tbody>
      </table>
    </div>
    <script>{script}</script>
  </div>"""
        )

    arrivals_html = f"<span><strong>Direct page opens:</strong> {len(arrivals)}</span>"
    unlocated_html = _outcome_list_html(unlocated)
    blocks_html = "".join(block_parts)
    payload_script = (
        "\n<script>\n(() => {{\n"
        f"  const allPoints = {json_for_script(all_points)};\n"
        f"  const plottedPoints = {json_for_script(located)};\n"
        "}})();\n</script>"
    )

    return f"""
<div class="suite-heatmap" id="suite-heat-{instance}" style="border:1px solid #e6e6e6;border-radius:10px;padding:14px;background:#fff;color:#111827;font-family:{PAGE_FONT_FAMILY};">
  <div style="font-weight:600;margin-bottom:10px;">Suite Heatmap - Steps on This Page</div>
  <div style="color:#6b7280;font-size:12px;margin:-6px 0 10px 0;">{safe_url}</div>
{payload_script}

  <div class="heatmap-summary" style="display:flex;gap:15px;margin-bottom:12px;font-size:13px;flex-wrap:wrap;align-items:center;">
    <span><strong>Click, fill and check steps:</strong> {len(non_arrival)} ({len(located)} shown as circles, {len(unlocated)} with no circle)</span>
    <span>Steps by result:
      <span style="color:{_STATUS_COLORS["passed"]};font-weight:700;">Passed: {status_counts.get("passed", 0)}</span>
      <span style="color:{_STATUS_COLORS["partial_pass"]};font-weight:700;">Partial pass: {status_counts.get("partial_pass", 0)}</span>
      <span style="color:{_STATUS_COLORS["failed"]};font-weight:700;">Failed: {status_counts.get("failed", 0)}</span>
      <span style="color:{_STATUS_COLORS["skipped"]};font-weight:700;">Skipped: {status_counts.get("skipped", 0)}</span>
      <span style="color:{_STATUS_COLORS["after_failure"]};font-weight:700;">After failure: {status_counts.get("after_failure", 0)}</span>
    </span>
    {arrivals_html}
    <span><strong>Tests that reached this page:</strong> {len(test_outcomes)} (passed {tp}, failed {tf}, skipped {ts})</span>
  </div>

  {unlocated_html}

  {blocks_html}

  <div style="margin-top:12px;padding-top:10px;border-top:1px solid #eee;display:flex;gap:15px;font-size:12px;color:#666;flex-wrap:wrap;">
    <strong>Legend</strong>:
    <span style="color:{_STATUS_COLORS["passed"]};font-weight:700;">● Passed</span>
    <span style="color:{_STATUS_COLORS["partial_pass"]};font-weight:700;">● Partial pass</span>
    <span style="color:{_STATUS_COLORS["failed"]};font-weight:700;">● Failed</span>
    <span style="color:{_STATUS_COLORS["after_failure"]};font-weight:700;">● After failure</span>
    <span style="color:{_STATUS_COLORS["skipped"]};font-weight:700;">&#9679; Skipped</span>
    <span><strong>A circle</strong> marks one element used by a click, fill, or check. <strong>The number</strong> is how many different tests used it; <strong>the colour</strong> is the result. Direct page opens are counted above and are not drawn as circles.</span>
  </div>
</div>
"""
