"""t-2099: journey visibility capture must not wait 30 s for an absent element.

On demoqa the ad slots are removed from the DOM between HTML extraction and the
visibility pass. Playwright's ``locator.is_disabled()`` waits its default 30 s
timeout for an element that is not attached; three removed slots added 90 s to
each scrape and pushed the 120 s journey subprocess bound in the first e2e run
(eval-003 generation_error).

The static scraper already guarded this (d-0363); the shared journey helper kept
the unbounded call. These tests pin both the absent-element guard and the
bounded timeout on the present-element check.
"""

from __future__ import annotations

from typing import Any

from src.journey_enrichment import capture_element_visibility_sync


class _FakePage:
    def __init__(self, locator: Any) -> None:
        self._locator = locator

    def evaluate(self, _script: str, args: Any) -> Any:
        selectors = args[0] if args else []
        return [{"key": None, "kind": None} for _ in selectors]

    def locator(self, _selector: str) -> Any:
        return self._locator


class _MissingLocator:
    """A selector removed from the page: count() is 0, no child exists."""

    def __init__(self) -> None:
        self.visible_calls = 0
        self.disabled_calls: list[float | None] = []

    @property
    def first(self) -> _MissingLocator:
        return self

    def count(self) -> int:
        return 0

    def is_visible(self, timeout: float | None = None) -> bool:
        self.visible_calls += 1
        return False

    def is_disabled(self, timeout: float | None = None) -> bool:
        self.disabled_calls.append(timeout)
        raise AssertionError("is_disabled must not wait for an absent selector")


class _PresentLocator:
    def __init__(self, *, visible: bool, disabled: bool, error: Exception | None = None) -> None:
        self._visible = visible
        self._disabled = disabled
        self._error = error
        self.disabled_timeouts: list[float | None] = []

    @property
    def first(self) -> _PresentLocator:
        return self

    def count(self) -> int:
        return 1

    def is_visible(self, timeout: float | None = None) -> bool:
        return self._visible

    def is_disabled(self, timeout: float | None = None) -> bool:
        self.disabled_timeouts.append(timeout)
        if self._error is not None:
            raise self._error
        return self._disabled


def test_absent_selector_is_not_waited_on_for_disabled_state() -> None:
    locator = _MissingLocator()
    elements: list[dict[str, Any]] = [{"selector": "#Ad.Plus-970x250-2", "text": "", "is_visible": True}]

    enriched = capture_element_visibility_sync(_FakePage(locator), elements)

    assert locator.disabled_calls == [], "is_disabled() was called for an absent element"
    assert enriched[0]["disabled"] is False
    assert enriched[0]["is_visible"] is True


def test_present_control_checks_disabled_with_a_short_timeout() -> None:
    locator = _PresentLocator(visible=True, disabled=True)
    elements: list[dict[str, Any]] = [{"selector": "#go", "text": "Go"}]

    enriched = capture_element_visibility_sync(_FakePage(locator), elements)

    assert enriched[0]["is_visible"] is True
    assert enriched[0]["disabled"] is True
    assert len(locator.disabled_timeouts) == 1
    timeout = locator.disabled_timeouts[0]
    assert timeout is not None and timeout <= 1000, f"is_disabled timeout must be bounded, got {timeout!r}"


def test_disabled_probe_failure_falls_back_false_not_raise() -> None:
    locator = _PresentLocator(visible=True, disabled=False, error=RuntimeError("detached mid-probe"))
    elements: list[dict[str, Any]] = [{"selector": "#go", "text": "Go"}]

    enriched = capture_element_visibility_sync(_FakePage(locator), elements)

    assert enriched[0]["is_visible"] is True
    assert enriched[0]["disabled"] is False
