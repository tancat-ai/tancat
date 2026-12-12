"""t-1764 (d-0252): every tracker action and probe carries a bound.

Measured on 2026-12-11: one generated fill on a locator that matched nothing spent 30 s
on each of the five credential probes, then 30 s more reading the tag and the label,
then 30 s on the fill - minutes for one step. A suite of ten never finished and wrote no
junit. These tests hold the caps in place by recording what the tracker passes to
Playwright: a stub page records the ``timeout`` of every call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from src import credential_redaction as cr
from src.evidence_tracker import ACTION_TIMEOUT_MS, NAVIGATION_TIMEOUT_MS, PROBE_TIMEOUT_MS, EvidenceTracker


def _timeout_of(call: Any) -> int:
    return int((call.kwargs or {}).get("timeout") or 0)


def test_the_credential_probe_is_bounded() -> None:
    """The measured hang: five 30 s attribute reads before the fill even started."""
    page = MagicMock()
    page.locator.return_value.first.get_attribute.side_effect = TimeoutError("Timeout 1000ms exceeded")

    assert cr.is_sensitive_field(page, "#email") is False

    probe_calls = page.locator.return_value.first.get_attribute.call_args_list
    assert len(probe_calls) == 1, "one missed probe means the element is not there; the rest are wasted"
    assert _timeout_of(probe_calls[0]) == cr._PROBE_TIMEOUT_MS
    assert cr._PROBE_TIMEOUT_MS <= 1_000


def test_a_present_field_is_still_classified_after_the_bound() -> None:
    page = MagicMock()
    locator = page.locator.return_value.first
    locator.get_attribute.side_effect = lambda name, **kw: "password" if name == "type" else ""
    locator.evaluate.return_value = ""

    assert cr.is_sensitive_field(page, "#secret") is True
    assert all(_timeout_of(call) == cr._PROBE_TIMEOUT_MS for call in locator.get_attribute.call_args_list)


def test_a_fill_carries_the_action_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = MagicMock()
    tracker = EvidenceTracker(page, "probe", evidence_root=tmp_path)
    monkeypatch.setattr("src.evidence_tracker.is_sensitive_field", lambda p, loc: False)
    page.locator.return_value.fill.side_effect = TimeoutError("Timeout 5000ms exceeded")

    with pytest.raises(TimeoutError):
        tracker.fill("#email", "visitor@example.com", label="newsletter email")

    fill_calls = page.locator.return_value.fill.call_args_list
    assert fill_calls, "the fill was never attempted"
    assert _timeout_of(fill_calls[0]) == ACTION_TIMEOUT_MS == 5_000


def test_a_navigation_carries_the_navigation_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = MagicMock()
    tracker = EvidenceTracker(page, "probe", evidence_root=tmp_path)
    page.goto.side_effect = TimeoutError("navigating")

    with pytest.raises(TimeoutError):
        tracker.navigate("http://127.0.0.1:8123/", expected_page="http://127.0.0.1:8123/")

    assert page.goto.call_args_list
    assert _timeout_of(page.goto.call_args_list[0]) == NAVIGATION_TIMEOUT_MS == 30_000


def test_the_tag_probe_carries_the_probe_bound(tmp_path: Path) -> None:
    page = MagicMock()
    tracker = EvidenceTracker(page, "probe", evidence_root=tmp_path)
    page.locator.return_value.evaluate.side_effect = TimeoutError("Timeout 1000ms exceeded")

    assert tracker._locator_tag("#email") == ""

    assert page.locator.return_value.evaluate.call_args_list
    assert _timeout_of(page.locator.return_value.evaluate.call_args_list[0]) == PROBE_TIMEOUT_MS
