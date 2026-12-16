from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Page

from src.evidence_tracker import ACTION_TIMEOUT_MS, EvidenceTracker, _same_page


def test_evidence_tracker_records_navigation(tmp_path: Any) -> None:
    page_mock = MagicMock()
    tracker = EvidenceTracker(page_mock, "test_foo", "C01", "S01", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.navigate("https://example.com")

    assert len(tracker.steps) == 1
    step = tracker.steps[0]
    assert step["type"] == "navigate"
    assert step["value"] == "https://example.com"
    assert step["screenshot"] is not None
    assert step["result"]["status"] == "passed"

    # Check history merge defaults
    assert tracker.run_history == {"total_runs": 0, "passed_runs": 0, "failed_runs": 0}


def test_evidence_tracker_records_failure(tmp_path: Any) -> None:
    page_mock = MagicMock()
    page_mock.goto.side_effect = Exception("Network Error")
    tracker = EvidenceTracker(page_mock, "test_foo", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    try:
        tracker.navigate("https://fail.com")
    except Exception:
        pass

    assert len(tracker.steps) == 1
    assert tracker.steps[0]["result"]["status"] == "failed"
    assert tracker.steps[0]["result"]["error"] == "Network Error"


def test_evidence_tracker_click_failure_takes_screenshot(tmp_path: Any) -> None:
    page_mock = MagicMock()
    # Make click throw
    page_mock.locator.return_value.first.click.side_effect = Exception("Click Error")
    tracker = EvidenceTracker(page_mock, "test_click", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    # t-1057: a failed step no longer ends the test - it is recorded and the
    # journey carries on. The failure reaches the report at the end.
    tracker.click("#does-not-exist")

    assert tracker.steps[-1]["type"] == "click"
    assert tracker.steps[-1]["result"]["status"] == "failed"
    assert tracker.steps[-1]["screenshot"] is not None


# ---------------------------------------------------------------------------
# A5 — adaptive encoder probe cache
# ---------------------------------------------------------------------------


def _tiny_png() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (50, 30), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_a5_probe_skipped_when_webp_already_lost_on_page(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A5: once a capture on a URL finds WebP would not shrink the file, later
    captures on the same URL skip the method=0 probe (the ~330 ms pure waste)."""
    calls: list[bytes] = []

    def fake_encode(data: bytes, image_format: str | None = None) -> tuple[bytes, str]:
        calls.append(data)
        return data, "png"  # WebP "lost" — keep PNG

    monkeypatch.setattr("src.evidence_tracker.encode_evidence_image", fake_encode)

    page_mock = MagicMock()
    page_mock.screenshot.return_value = _tiny_png()
    page_mock.url = "https://example.com/flat-page"
    tracker = EvidenceTracker(page_mock, "test_a5", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker._record_step("assert_visible", "step one", locator="h1", take_screenshot=True)
    tracker._record_step("assert_visible", "step two", locator="h2", take_screenshot=True)

    assert len(calls) == 1, "second capture on the same URL must skip the probe"
    assert tracker._encode_png_won == {"https://example.com/flat-page"}
    assert all(s["screenshot"].endswith(".png") for s in tracker.steps)


def test_a5_webp_win_is_not_cached(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A5: when WebP wins the encode IS the work — the cache must not swallow
    it, and a 'webp' result must not be recorded as a png hint."""
    calls: list[bytes] = []
    webp = b"RIFF....WEBP-loser-marker"

    def fake_encode(data: bytes, image_format: str | None = None) -> tuple[bytes, str]:
        calls.append(data)
        return webp, "webp"

    monkeypatch.setattr("src.evidence_tracker.encode_evidence_image", fake_encode)

    page_mock = MagicMock()
    page_mock.screenshot.return_value = _tiny_png()
    page_mock.url = "https://example.com/photographic-page"
    tracker = EvidenceTracker(page_mock, "test_a5w", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker._record_step("assert_visible", "step one", locator="h1", take_screenshot=True)
    tracker._record_step("assert_visible", "step two", locator="h2", take_screenshot=True)

    assert len(calls) == 2, "webp winners must always be encoded (the cache only skips losing probes)"
    assert tracker._encode_png_won == set()
    assert all(s["screenshot"].endswith(".webp") for s in tracker.steps)


def test_failed_step_skips_metadata_capture(tmp_path: Any) -> None:
    """B-041: failed steps must not run the un-timed locator metadata capture.

    A failing locator (e.g. an assertion on an element that never appears) made
    _get_element_metadata's un-timed evaluate/get_attribute/bounding_box calls
    wait the full 30s default each (~120s) — pytest-timeout then killed the
    whole suite, leaving later tests unrecorded. Failed steps now record {}.
    """
    page_mock = MagicMock()
    page_mock.locator.return_value.first.wait_for.side_effect = TimeoutError("element not visible")
    tracker = EvidenceTracker(page_mock, "test_assert_fail", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.assert_visible("h2.heading")  # t-1057: recorded, not raised

    step = tracker.steps[-1]
    assert step["result"]["status"] == "failed"
    assert step["result"]["error"] == "element not visible"
    # Metadata capture must be skipped — no locator-level calls beyond wait_for.
    loc = page_mock.locator.return_value.first
    assert loc.evaluate.call_count == 0
    assert loc.get_attribute.call_count == 0
    assert loc.bounding_box.call_count == 0


def test_evidence_tracker_click_attempts_scroll_into_view_before_click(tmp_path: Any) -> None:
    page_mock = MagicMock()
    # First count() call = the click target (exists); subsequent calls are the
    # proactive modal-dismissal probes (no visible modals -> no-op).
    page_mock.locator.return_value.first.count.side_effect = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    tracker = EvidenceTracker(page_mock, "test_click_scroll", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.click("div#thing")

    loc = page_mock.locator.return_value.first
    # Metadata collection may also scroll; require at least one attempt.
    assert loc.scroll_into_view_if_needed.call_count >= 1
    assert loc.click.call_count == 1


def test_evidence_tracker_increment_history(tmp_path: Any, monkeypatch: Any) -> None:
    page_mock = MagicMock()
    page_mock.url = "http://localhost"
    tracker = EvidenceTracker(page_mock, "test_write", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    tracker.write("passed")

    # A passed write should increment totals
    assert tracker.run_history["total_runs"] == 1
    assert tracker.run_history["passed_runs"] == 1
    assert tracker.run_history["failed_runs"] == 0


def test_evidence_tracker_skipped_is_not_counted_failed(tmp_path: Any) -> None:
    page_mock = MagicMock()
    page_mock.url = "http://localhost"
    tracker = EvidenceTracker(page_mock, "test_skip", evidence_root=Path(tmp_path))
    tracker.write("skipped", skip_reason="no page recorded")

    assert tracker.run_history["total_runs"] == 1
    assert tracker.run_history["failed_runs"] == 0
    assert tracker.run_history["skipped_runs"] == 1
    payload = tracker.sidecar_path.read_text(encoding="utf-8")
    assert "no page recorded" in payload
    assert '"verdict"' in payload
    assert '"run_id"' in payload


def test_evidence_tracker_assert_visible_uses_first_locator(tmp_path: Any) -> None:
    page_mock = MagicMock()
    tracker = EvidenceTracker(page_mock, "test_assert", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.assert_visible(".thing")

    loc = page_mock.locator.return_value.first
    assert loc.wait_for.call_count == 1


def test_evidence_tracker_cleans_placeholder_labels(tmp_path: Any) -> None:
    page_mock = MagicMock()
    tracker = EvidenceTracker(page_mock, "test_label", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.click("#thing", label="{{CLICK:view cart link}}")

    assert tracker.steps[-1]["label"] == "Click: view cart link"


class TestLocatorFallback:
    """Tier 2: Locator scoring + controlled fallback tests.

    NOTE: These tests verify the _record_step integration with fallback_used
    and fallback_chain parameters. Full end-to-end fallback testing requires
    real browser interactions which are beyond unit test scope.
    """

    def test_record_step_sets_partial_pass_when_fallback_used(self, tmp_path: Any) -> None:
        """_record_step should set status='partial_pass' when fallback_used=True."""
        page_mock = MagicMock()
        tracker = EvidenceTracker(page_mock, "test_partial", evidence_root=Path(tmp_path))
        tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

        # Directly call _record_step with fallback_used=True
        tracker._record_step(
            "click",
            "Click button",
            locator=".btn",
            fallback_used=True,
            fallback_chain=[
                {
                    "locator": ".btn",
                    "type": "css-class",
                    "score": 35,
                    "confidence": "medium-low",
                    "result": "failed",
                },
                {
                    "locator": "#addToCart",
                    "type": "id",
                    "score": 85,
                    "confidence": "high",
                    "result": "success",
                },
            ],
        )

        assert tracker.steps[-1]["type"] == "click"
        assert tracker.steps[-1]["result"]["status"] == "partial_pass"
        assert tracker.steps[-1]["result"]["fallback_used"] is True
        assert len(tracker.steps[-1]["result"]["fallback_chain"]) == 2

    def test_record_step_sets_passed_when_no_fallback(self, tmp_path: Any) -> None:
        """_record_step should set status='passed' when no error and no fallback."""
        page_mock = MagicMock()
        tracker = EvidenceTracker(page_mock, "test_passed", evidence_root=Path(tmp_path))
        tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

        tracker._record_step("click", "Click button", locator="#btn")

        assert tracker.steps[-1]["result"]["status"] == "passed"
        assert "fallback_used" not in tracker.steps[-1]["result"]

    def test_record_step_sets_failed_when_error_no_fallback(self, tmp_path: Any) -> None:
        """_record_step should set status='failed' when there's an error."""
        page_mock = MagicMock()
        tracker = EvidenceTracker(page_mock, "test_failed", evidence_root=Path(tmp_path))
        tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

        tracker._record_step("click", "Click button", locator="#btn", error="timeout")

        assert tracker.steps[-1]["result"]["status"] == "failed"
        assert "fallback_used" not in tracker.steps[-1]["result"]

    def test_fallback_chain_structure(self, tmp_path: Any) -> None:
        """Fallback chain entries should contain locator, type, score, confidence, result."""
        page_mock = MagicMock()
        tracker = EvidenceTracker(page_mock, "test_chain", evidence_root=Path(tmp_path))
        tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

        fallback_chain = [
            {"locator": ".btn", "type": "css-class", "score": 35, "confidence": "medium-low", "result": "failed"},
            {"locator": "#addToCart", "type": "id", "score": 85, "confidence": "high", "result": "success"},
        ]

        tracker._record_step(
            "click",
            "Click button",
            locator=".btn",
            fallback_used=True,
            fallback_chain=fallback_chain,
        )

        chain = tracker.steps[-1]["result"]["fallback_chain"]
        assert len(chain) == 2
        for entry in chain:
            assert "locator" in entry
            assert "type" in entry
            assert "score" in entry
            assert "confidence" in entry
            assert "result" in entry
        assert chain[0]["result"] == "failed"
        assert chain[1]["result"] == "success"


def test_click_fast_fails_when_locator_missing_on_page(tmp_path: Any) -> None:
    """B-028 follow-up: a click on a locator that does not exist on the current
    page must fail immediately (no fallback marathon). B-033: fast-fail steps
    now DO capture a screenshot + failure note — the missing-element error is
    self-diagnosing, but the visual artifact is the most useful evidence."""
    page_mock = MagicMock()
    # Element not on the page: count() == 0
    page_mock.locator.return_value.first.count.return_value = 0
    page_mock.url = "https://example.com/products"
    tracker = EvidenceTracker(page_mock, "test_fastfail", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.click("button.btn.cart")  # t-1057: recorded, not raised

    assert len(tracker.steps) == 1
    step = tracker.steps[0]
    assert step["type"] == "click"
    assert step["result"]["status"] == "failed"
    assert "not found on current page" in step["result"]["error"]
    # B-033: failed steps must carry a screenshot and a failure note.
    assert step["screenshot"] is not None
    assert step["result"]["failure_note"] is not None
    assert step["url"] == "https://example.com/products"
    # The 5s click must never have been attempted.
    page_mock.locator.return_value.first.click.assert_not_called()


def test_click_missing_locator_does_not_run_fallback(tmp_path: Any) -> None:
    """The fallback chain (hover/locator-scoring) must not run for a locator
    that does not exist — it builds candidates from the same DOM and cannot
    recover a non-existent element."""
    from unittest.mock import patch

    page_mock = MagicMock()
    page_mock.locator.return_value.first.count.return_value = 0
    page_mock.url = "https://example.com"
    tracker = EvidenceTracker(page_mock, "test_fallback", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    with (
        patch("src.evidence_tracker.try_hover_and_click") as mock_hover,
        patch("src.evidence_tracker.LocatorFallback") as mock_fallback,
    ):
        tracker.click("button.btn.cart")  # t-1057: recorded, not raised

    mock_hover.assert_not_called()
    mock_fallback.try_fallback.assert_not_called()


# ── B-029: post-click navigation verification ───────────────────────────────


class _UrlFlipPage:
    """Minimal stub page: URL flips from start to /cart on the second read.

    Simulates a link click that DOES navigate. All other Playwright surface
    (locators, evaluate, keyboard) is a permissive MagicMock.
    """

    def __init__(self) -> None:
        self._n = 0

    @property
    def url(self) -> str:
        self._n += 1
        return "https://example.com/start" if self._n == 1 else "https://example.com/cart"

    def locator(self, *args: Any, **kwargs: Any) -> Any:
        return MagicMock()

    evaluate = MagicMock()
    keyboard = MagicMock()


class _StaticPage:
    """Stub page whose URL never changes — simulates an overlay-swallowed click."""

    url = "https://example.com/start"

    def locator(self, *args: Any, **kwargs: Any) -> Any:
        return MagicMock()

    evaluate = MagicMock()
    keyboard = MagicMock()


def test_b029_navigation_verified_when_url_changes(tmp_path: Any) -> None:

    tracker = EvidenceTracker(cast(Page, _UrlFlipPage()), "t", evidence_root=Path(tmp_path))
    # href on a different path + URL changes → no raise, step stays passed.
    tracker._record_step("click", "Cart", locator='a[href="/cart"]')
    tracker._verify_click_navigation('a[href="/cart"]', "Cart", {"href": "/cart"}, "https://example.com/start")
    assert tracker.steps[-1]["result"]["status"] == "passed"


def test_b029_same_page_and_non_link_hrefs_skipped(tmp_path: Any) -> None:
    tracker = EvidenceTracker(cast(Page, _StaticPage()), "t", evidence_root=Path(tmp_path))
    # Anchor / javascript: / no-href links never require navigation.
    for href in (None, "", "#section", "javascript:void(0)", "/start"):
        tracker._verify_click_navigation("x", "Click", {"href": href}, "https://example.com/start")


def test_b029_swallowed_click_amended_to_failure(tmp_path: Any) -> None:
    from src.evidence_tracker import _LocatorNotFoundError

    tracker = EvidenceTracker(cast(Page, _StaticPage()), "t", evidence_root=Path(tmp_path))
    tracker._record_step("click", "Cart", locator='a[href="/cart"]')
    with pytest.raises(_LocatorNotFoundError, match="did not navigate"):
        tracker._verify_click_navigation('a[href="/cart"]', "Cart", {"href": "/cart"}, "https://example.com/start")
    # The recorded step must be flipped from a false pass to a truthful failure.
    last = tracker.steps[-1]
    assert last["result"]["status"] == "failed"
    assert "did not navigate" in last["result"]["error"]
    assert last["result"]["failure_note"] is not None


def test_fill_select_uses_select_option_when_tag_is_select(tmp_path: Any) -> None:
    """B-044: a native <select> rejects .fill(); the tracker must route to
    .select_option(). Regression: banking mock payee/from-account selects
    made the generated tests fail at runtime (Playwright "Element is not an
    <input>, <textarea> or [contenteditable]")."""
    page_mock = MagicMock()
    locator_mock = MagicMock()
    locator_mock.evaluate.return_value = "SELECT"
    page_mock.locator.return_value = locator_mock
    tracker = EvidenceTracker(page_mock, "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.fill("#payee", "Electric Company")

    locator_mock.select_option.assert_called_once_with("Electric Company", timeout=ACTION_TIMEOUT_MS)
    locator_mock.fill.assert_not_called()
    assert tracker.steps[-1]["type"] == "fill"
    assert tracker.steps[-1]["result"]["status"] == "passed"


def test_fill_select_falls_back_to_substring_option_label(tmp_path: Any) -> None:
    """B-044: when the fill value matches no option value/label exactly, select
    the first option whose label contains the requested text ("Electric
    Company" vs option "City Electric Company")."""
    page_mock = MagicMock()
    locator_mock = MagicMock()
    # tag=SELECT; exact value fails; exact label fails; substring matches
    # option with value="electric".
    locator_mock.evaluate.side_effect = ["SELECT", "electric"]
    locator_mock.select_option.side_effect = [Exception("no exact value"), Exception("no exact label"), None]
    page_mock.locator.return_value = locator_mock
    tracker = EvidenceTracker(page_mock, "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.fill("#payee", "Electric Company")

    assert locator_mock.select_option.call_count == 3
    # Substring pass selected by resolved value.
    last_args, last_kwargs = locator_mock.select_option.call_args
    assert last_args == ("electric",)
    assert last_kwargs == {"timeout": ACTION_TIMEOUT_MS}


def test_fill_plain_input_uses_fill_not_select_option(tmp_path: Any) -> None:
    """B-044: non-select elements must keep using .fill() (no behavior change)."""
    page_mock = MagicMock()
    locator_mock = MagicMock()
    locator_mock.evaluate.return_value = "INPUT"
    page_mock.locator.return_value = locator_mock
    tracker = EvidenceTracker(page_mock, "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.fill("#amount", "100")

    locator_mock.fill.assert_called_once_with("100", timeout=ACTION_TIMEOUT_MS)
    locator_mock.select_option.assert_not_called()


def test_fill_select_evaluate_failure_falls_back_to_fill(tmp_path: Any) -> None:
    """B-044: if the tag probe fails (element not present yet), fall back to
    plain .fill() so the original error path is unchanged."""
    page_mock = MagicMock()
    locator_mock = MagicMock()
    locator_mock.evaluate.side_effect = Exception("no element")
    page_mock.locator.return_value = locator_mock
    tracker = EvidenceTracker(page_mock, "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.fill("#maybe-late", "x")

    locator_mock.fill.assert_called_once_with("x", timeout=ACTION_TIMEOUT_MS)
    locator_mock.select_option.assert_not_called()


def _mock_metadata_page(*, doc_size: tuple[float, float], scroll: tuple[float, float], bbox: dict[str, float]) -> Any:
    """Build a mock page whose evaluate() serves doc-size then scroll offsets."""
    page_mock = MagicMock()
    locator_mock = MagicMock()
    page_mock.locator.return_value = locator_mock
    locator_mock.first = locator_mock  # .first returns itself
    locator_mock.evaluate.return_value = "button"
    locator_mock.get_attribute.side_effect = ["btn-id", None, None]

    def fake_evaluate(expr: str) -> dict[str, float]:
        if "scrollWidth" in expr:
            return {"width": doc_size[0], "height": doc_size[1]}
        return {"x": scroll[0], "y": scroll[1]}

    page_mock.evaluate.side_effect = fake_evaluate
    locator_mock.bounding_box.return_value = bbox
    return page_mock


def test_metadata_viewport_pct_is_document_relative(tmp_path: Any) -> None:
    """AI-043: viewport_pct must be % of the FULL DOCUMENT (full-page screenshot).

    bbox is viewport-relative (element scrolled 800px down); without the scroll
    correction the recorded y% would be ~7% instead of the true ~34%."""
    page_mock = _mock_metadata_page(
        doc_size=(1000.0, 3000.0),
        scroll=(0.0, 800.0),
        bbox={"x": 100.0, "y": 200.0, "width": 50.0, "height": 30.0},
    )
    tracker = EvidenceTracker(page_mock, "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    meta = tracker._get_element_metadata("#btn")

    pct = meta["viewport_pct"]
    # doc center: x=125, y=1015 → 12.5% / 33.83%
    assert abs(pct["x"] - 12.5) < 0.01
    assert abs(pct["y"] - 33.833) < 0.01


def test_metadata_clamps_negative_y_to_zero(tmp_path: Any) -> None:
    """AI-043: an element above the viewport (negative bbox y) must not paint an
    off-page marker — the % is clamped into [0, 100]."""
    page_mock = _mock_metadata_page(
        doc_size=(1000.0, 3000.0),
        scroll=(0.0, 0.0),
        bbox={"x": 100.0, "y": -100.0, "width": 50.0, "height": 30.0},
    )
    tracker = EvidenceTracker(page_mock, "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    meta = tracker._get_element_metadata("#btn")

    pct = meta["viewport_pct"]
    assert pct["y"] == 0.0
    assert 0.0 <= pct["x"] <= 100.0


def test_metadata_scroll_probe_failure_falls_back_to_bbox(tmp_path: Any) -> None:
    """If the scroll probe fails, degrade gracefully (no scroll correction)."""
    page_mock = _mock_metadata_page(
        doc_size=(1000.0, 3000.0),
        scroll=(0.0, 0.0),
        bbox={"x": 100.0, "y": 200.0, "width": 50.0, "height": 30.0},
    )

    def fake_evaluate(expr: str) -> dict[str, float]:
        if "scrollWidth" in expr:
            return {"width": 1000.0, "height": 3000.0}
        raise Exception("page gone")

    page_mock.evaluate.side_effect = fake_evaluate
    tracker = EvidenceTracker(page_mock, "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    meta = tracker._get_element_metadata("#btn")
    assert 0.0 <= meta["viewport_pct"]["x"] <= 100.0
    assert 0.0 <= meta["viewport_pct"]["y"] <= 100.0


# ── AI-067: page-mismatch detection ──────────────────────────────────────


class TestSamePage:
    """``_same_page`` compares scheme+host+path, ignoring query and fragment."""

    def test_ignores_query_and_trailing_slash(self) -> None:
        assert _same_page("http://a/cart.html?item=1", "http://a/cart.html")
        assert _same_page("http://a/cart.html/", "http://a/cart.html")
        # scheme and host are case-insensitive; the path is not.
        assert _same_page("HTTP://A/cart.html", "http://a/cart.html")
        assert not _same_page("http://a/Cart.html", "http://a/cart.html")

    def test_different_path_is_a_mismatch(self) -> None:
        assert not _same_page("http://a/dashboard.html", "http://a/index.html")

    def test_different_host_is_a_mismatch(self) -> None:
        assert not _same_page("http://a/x", "http://b/x")

    def test_unparseable_counts_as_match(self) -> None:
        """A degenerate or unparseable value must never raise a false alarm."""
        assert _same_page(None, "http://a/x")  # type: ignore[arg-type]
        assert _same_page("", "http://a/x")
        assert _same_page("not-a-url", "http://a/x")


def test_step_on_expected_page_records_no_mismatch(tmp_path: Any) -> None:
    page_mock = MagicMock()
    page_mock.url = "https://example.com/dashboard.html"
    tracker = EvidenceTracker(page_mock, "t_ok", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.assert_visible("#acct", label="dashboard loaded", expected_page="https://example.com/dashboard.html")

    assert "page_mismatch" not in tracker.steps[-1]["result"]


def test_step_on_other_page_fails(tmp_path: Any) -> None:
    """Gate 2 (B-093): a step that runs on the wrong page FAILS.

    A check that "passed" on a different page than the one its locator was
    resolved against verified nothing — the false-green class. The mismatch
    is still recorded in the evidence (AI-067) before the step fails.
    """
    page_mock = MagicMock()
    page_mock.url = "https://example.com/success.html"
    tracker = EvidenceTracker(page_mock, "t_bad", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    # t-1057: the mismatch fails the step and the test at its end; the journey
    # carries on. It no longer interrupts the test here.
    tracker.assert_visible("#acct", label="order page", expected_page="https://example.com/index.html")

    result = tracker.steps[-1]["result"]
    assert result["status"] == "failed"
    assert result["failure_note"]
    assert result["page_mismatch"] == {
        "expected": "https://example.com/index.html",
        "actual": "https://example.com/success.html",
    }


def test_mismatch_does_not_mask_an_earlier_error(tmp_path: Any) -> None:
    """A step that fails on its own keeps its original error.

    The mismatch stays recorded but must not replace the real cause (the
    step was already going to fail — surfacing the locator error is the
    useful diagnosis).
    """
    page_mock = MagicMock()
    page_mock.url = "https://example.com/success.html"
    page_mock.locator.return_value.first.wait_for.side_effect = TimeoutError("element timed out")
    tracker = EvidenceTracker(page_mock, "t_err", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.assert_visible("#missing", label="x", expected_page="https://example.com/index.html")

    result = tracker.steps[-1]["result"]
    assert result["status"] == "failed"
    assert "timed out" in (result["error"] or "")
    assert result["page_mismatch"]["expected"].endswith("index.html")
    # single record — the except path must not re-record the failure
    assert len(tracker.steps) == 1


def test_no_expected_page_records_no_mismatch(tmp_path: Any) -> None:
    """Empty expectation means "not checked" — no field at all."""
    page_mock = MagicMock()
    page_mock.url = "https://example.com/anything.html"
    tracker = EvidenceTracker(page_mock, "t_skip", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.assert_visible("#x", label="whatever")

    assert "page_mismatch" not in tracker.steps[-1]["result"]


def test_click_on_other_page_fails(tmp_path: Any) -> None:
    page_mock = MagicMock()
    page_mock.url = "https://example.com/checkout.html"
    # First count() call = the click target (exists); subsequent calls are the
    # proactive modal-dismissal probes (no visible modals -> no-op).
    page_mock.locator.return_value.first.count.side_effect = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    tracker = EvidenceTracker(page_mock, "t_click", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    tracker.click("#pay", label="pay", expected_page="https://example.com/cart.html")

    assert tracker.steps[-1]["result"]["status"] == "failed"
    assert tracker.steps[-1]["result"]["page_mismatch"]["actual"].endswith("checkout.html")


def test_page_is_compared_before_the_action(tmp_path: Any) -> None:
    """The step RUNS on the page it starts on.

    A click that navigates would otherwise look like a wrong-page step, because
    the URL after the action is the landing page. The expectation is therefore
    compared against the page captured before the action.
    """
    page_mock = MagicMock()
    page_mock.url = "https://example.com/index.html"
    tracker = EvidenceTracker(page_mock, "t_before", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)

    def _redirect(*_args: Any, **_kwargs: Any) -> None:
        page_mock.url = "https://example.com/dashboard.html"

    page_mock.locator.return_value.first.wait_for.side_effect = _redirect
    tracker.assert_visible("#x", label="loaded", expected_page="https://example.com/index.html")

    assert "page_mismatch" not in tracker.steps[-1]["result"]
    # ...and the landing page is still recorded on the step for the report.
    assert tracker.steps[-1]["url"] == "https://example.com/dashboard.html"


# ── B-072: target="_blank" clicks open a NEW tab ───────────────────────────


class _NewTabStub:
    """A page opened in a new tab: records load waits and close."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.closed = False
        self.load_waits: list[str] = []

    def wait_for_load_state(self, state: str = "load", timeout: float = 30000) -> None:
        self.load_waits.append(state)

    def close(self) -> None:
        self.closed = True


class _NewTabPage:
    """Stub page whose URL never changes (like _StaticPage) but whose context
    can hold a second (new-tab) page — the target="_blank" shape (B-072)."""

    url = "https://example.com/start"

    def __init__(self) -> None:
        self.new_tab: _NewTabStub | None = None
        self._context = _NewTabContext(self)

    @property
    def context(self) -> _NewTabContext:
        return self._context

    def locator(self, *args: Any, **kwargs: Any) -> Any:
        return MagicMock()

    evaluate = MagicMock()
    keyboard = MagicMock()


class _NewTabContext:
    def __init__(self, owner: _NewTabPage) -> None:
        self._owner = owner

    @property
    def pages(self) -> list[Any]:
        pages: list[Any] = [self._owner]
        if self._owner.new_tab is not None:
            pages.append(self._owner.new_tab)
        return pages


def test_b072_new_tab_click_is_verified_not_failed(tmp_path: Any) -> None:
    """A target="_blank" link opens a new tab: the click must PASS, the new
    tab's URL must be recorded on the step, and the tab must be closed so the
    suite continues on the original page."""
    page = _NewTabPage()
    page.new_tab = _NewTabStub("https://github.com/tancat-ai/tancat")
    tracker = EvidenceTracker(cast(Page, page), "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    tracker._record_step(
        "click",
        "GitHub",
        locator='a[href="https://github.com/tancat-ai/tancat"]',
        element_metadata={"href": "https://github.com/tancat-ai/tancat"},
    )
    tracker._verify_click_navigation(
        'a[href="https://github.com/tancat-ai/tancat"]',
        "GitHub",
        {"href": "https://github.com/tancat-ai/tancat"},
        "https://example.com/start",
        pages_before=(cast("Page", page),),
    )
    last = tracker.steps[-1]
    assert last["result"]["status"] == "passed"
    assert last["element"]["new_tab"]["url"] == "https://github.com/tancat-ai/tancat"
    assert last["element"]["new_tab"]["matched_href"] is True
    assert page.new_tab.load_waits == ["domcontentloaded"]
    assert page.new_tab.closed is True


def test_b072_new_tab_url_mismatch_recorded_not_raised(tmp_path: Any) -> None:
    """The new tab landing somewhere else (redirect/rewrite) is recorded as a
    mismatch, not a hard failure — the click still navigated in a new tab."""
    page = _NewTabPage()
    page.new_tab = _NewTabStub("https://github.com/other/repo")
    tracker = EvidenceTracker(cast(Page, page), "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    tracker._record_step(
        "click",
        "GitHub",
        locator="a",
        element_metadata={"href": "https://github.com/tancat-ai/tancat"},
    )
    tracker._verify_click_navigation(
        "a",
        "GitHub",
        {"href": "https://github.com/tancat-ai/tancat"},
        "https://example.com/start",
        pages_before=(cast("Page", page),),
    )
    assert tracker.steps[-1]["result"]["status"] == "passed"
    assert tracker.steps[-1]["element"]["new_tab"]["matched_href"] is False
    assert page.new_tab.closed is True


def test_b072_new_tab_relative_href_matched_against_original_url(tmp_path: Any) -> None:
    """A relative href is resolved against the original page before comparing."""
    page = _NewTabPage()
    page.new_tab = _NewTabStub("https://example.com/about")
    tracker = EvidenceTracker(cast(Page, page), "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    tracker._record_step(
        "click",
        "About",
        locator="a",
        element_metadata={"href": "/about"},
    )
    tracker._verify_click_navigation(
        "a",
        "About",
        {"href": "/about"},
        "https://example.com/start",
        pages_before=(cast("Page", page),),
    )
    assert tracker.steps[-1]["element"]["new_tab"]["matched_href"] is True


def test_b072_no_new_tab_still_fails(tmp_path: Any) -> None:
    """No new tab and no URL change — the B-029 swallowed-click failure is
    preserved (a dead target="_blank" link must not pass silently)."""
    from src.evidence_tracker import _LocatorNotFoundError

    page = _NewTabPage()  # no new tab created
    tracker = EvidenceTracker(cast(Page, page), "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    tracker._record_step(
        "click",
        "Cart",
        locator='a[href="/cart"]',
        element_metadata={"href": "/cart"},
    )
    with pytest.raises(_LocatorNotFoundError, match="did not navigate"):
        tracker._verify_click_navigation(
            'a[href="/cart"]',
            "Cart",
            {"href": "/cart"},
            "https://example.com/start",
            pages_before=(cast("Page", page),),
        )
    assert tracker.steps[-1]["result"]["status"] == "failed"


def test_b072_blank_target_failure_is_actionable(tmp_path: Any) -> None:
    """A target="_blank" link that opens no tab (headless Chromium drops
    new-tab anchor navigation) must fail with an actionable message — not
    the overlay-swallow guess."""
    from src.evidence_tracker import _LocatorNotFoundError

    page = _NewTabPage()  # no new tab created
    tracker = EvidenceTracker(cast(Page, page), "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    tracker._record_step(
        "click",
        "GitHub",
        locator="a",
        element_metadata={"href": "https://github.com/tancat-ai/tancat", "target": "_blank"},
    )
    with pytest.raises(_LocatorNotFoundError, match=r'target="_blank".*href'):
        tracker._verify_click_navigation(
            "a",
            "GitHub",
            {"href": "https://github.com/tancat-ai/tancat", "target": "_blank"},
            "https://example.com/start",
            pages_before=(cast("Page", page),),
        )
    assert tracker.steps[-1]["result"]["status"] == "failed"
    assert 'target="_blank"' in tracker.steps[-1]["result"]["error"]


def test_b072_window_open_link_new_tab_recorded(tmp_path: Any) -> None:
    """A window.open link (href=javascript:) that opens a new tab is a
    verified success: the tab is recorded (no href to match → None) and
    closed, despite the javascript: href early-return of the old code."""
    page = _NewTabPage()
    page.new_tab = _NewTabStub("https://example.com/")
    tracker = EvidenceTracker(cast(Page, page), "t", evidence_root=Path(tmp_path))
    tracker.journey_hooked = True  # the conftest's hand-shake (t-1066)
    tracker._record_step(
        "click",
        "Popup",
        locator="a",
        element_metadata={"href": "javascript:void(0)"},
    )
    tracker._verify_click_navigation(
        "a",
        "Popup",
        {"href": "javascript:void(0)"},
        "https://example.com/start",
        pages_before=(cast("Page", page),),
    )
    assert tracker.steps[-1]["result"]["status"] == "passed"
    assert tracker.steps[-1]["element"]["new_tab"] == {"url": "https://example.com/", "matched_href": None}
    assert page.new_tab.closed is True
