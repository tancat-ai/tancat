"""t-1929: three generator faults the three-pass verdict measurement exposed.

Fault 1 - the expected value was the label. eval-006 test_05 (all 3 passes)
emitted ``evidence_tracker.assert_section_has_price('visible', label='price
visible')`` because the section was cut from the placeholder label, not from the
criterion ("Verify the cart page displays the added product with its name and
price"). The searched value now comes from the criterion; where the criterion
gives no expected text, no check is invented.

Fault 2 - a generated call missing a required argument. eval-003 test_04 (passes
1 and 3) emitted ``evidence_tracker.assert_value('#userEmail', label=...)``
without ``expected``. Every assertion template now binds to the
EvidenceTracker helper signature, and asserts the expected argument.

Fault 3 - lv_insurance 10 of 10 failed clicking a hidden '#quoteSubmit'. The
walk forced hidden SPA sections visible before every scrape and click
(``_reveal_hidden_sections``); it now sees true visibility, and generation
refuses a CLICK/FILL whose target the scrape recorded hidden or disabled and
says so.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import socket
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from src.code_postprocessor import (
    _ASSERTION_TO_ET_METHOD,
    replace_token_in_line,
)
from src.evidence_tracker import EvidenceTracker
from src.pipeline_models import (
    GeneratedPageObject,
    PageRequirement,
    PlaceholderUse,
    TestJourney,
    TestResolutionCounts,
    TestStep,
    VerificationStatus,
)
from src.placeholder_orchestrator import PlaceholderOrchestrator
from src.spec_analyzer import TestCondition
from src.verification_strength import ResolvedAssertion, compute_test_verification_verdicts


def _emit_assert(
    description: str,
    resolved: str = "'#el'",
    *,
    assertion_type: str = "toBeVisible",
    criterion: str = "",
    expected_value: object | None = None,
    element_visible: bool | None = None,
    element_disabled: bool | None = None,
) -> str:
    token = f"{{{{ASSERT:{description}}}}}"
    return replace_token_in_line(
        f"    {token}",
        "ASSERT",
        token,
        resolved,
        set(),
        description,
        assertion_type=assertion_type,
        criterion=criterion,
        expected_value=expected_value,
        element_visible=element_visible,
        element_disabled=element_disabled,
    ).strip()


def _emit_action(
    action: str,
    description: str,
    resolved: str,
    *,
    element_visible: bool | None = None,
    element_disabled: bool | None = None,
) -> str:
    token = f"{{{{{action}:{description}}}}}"
    return replace_token_in_line(
        f"    {token}",
        action,
        token,
        resolved,
        set(),
        description,
        fill_value="value",
        element_visible=element_visible,
        element_disabled=element_disabled,
    ).strip()


def _bind_emitted(emitted: str) -> None:
    """Parse one emitted call and bind it to the EvidenceTracker helper's signature."""
    node = ast.parse(emitted.strip(), mode="eval").body
    assert isinstance(node, ast.Call), emitted
    func = node.func
    assert isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name), emitted
    assert func.value.id == "evidence_tracker", emitted
    helper = getattr(EvidenceTracker, func.attr)
    args = [ast.literal_eval(arg) for arg in node.args]
    kwargs: dict[str, Any] = {}
    for keyword in node.keywords:
        assert keyword.arg is not None, emitted
        kwargs[keyword.arg] = ast.literal_eval(keyword.value)
    inspect.signature(helper).bind(None, *args, **kwargs)


# ---------------------------------------------------------------------------
# Fault 1 - the expected value comes from the criterion, never the label
# ---------------------------------------------------------------------------


class TestFault1ExpectedValueFromCriterion:
    CART = "5. Verify the cart page displays the added product with its name and price"

    def test_the_eval_006_label_does_not_make_a_section_check(self) -> None:
        out = _emit_assert("price visible", "'h4.cart_description'", criterion=self.CART)
        assert "assert_section_has_price" not in out, out
        assert "'visible'" not in out, out
        assert "evidence_tracker.assert_visible('h4.cart_description'" in out, out

    def test_the_section_name_is_cut_from_the_criterion_not_the_label(self) -> None:
        out = _emit_assert("price visible", "'#price'", criterion="Pro Deployment tier is shown with a price")
        assert out == "evidence_tracker.assert_section_has_price('Pro Deployment', label='price visible')"

    def test_a_criterion_with_no_expected_text_emits_no_invented_check(self) -> None:
        for criterion in (
            "Verify the cart page shows the price",
            "the price is visible",
            "the total is checked against the price",
        ):
            out = _emit_assert("price visible", "'#price'", criterion=criterion)
            assert "assert_section_has_price" not in out, (criterion, out)

    def test_quoted_expected_text_comes_from_the_criterion(self) -> None:
        out = _emit_assert(
            "welcome banner visible",
            "'.banner'",
            assertion_type="toContainText",
            criterion="the welcome banner contains 'Welcome back'",
        )
        assert out == (
            "evidence_tracker.assert_text_contains('.banner', 'Welcome back', label='welcome banner visible')"
        )

    def test_a_label_quote_is_not_the_searched_text_when_a_criterion_is_known(self) -> None:
        out = _emit_assert(
            "welcome banner contains 'Stale label'",
            "'.banner'",
            assertion_type="toContainText",
            criterion="the welcome banner is shown on the home page",
        )
        assert "assert_text_contains" not in out, out
        assert out.startswith("evidence_tracker.assert_visible('.banner'"), out

    def test_a_direct_caller_without_a_criterion_keeps_the_label_as_its_only_text(self) -> None:
        """Back-compat: no criterion supplied means the description is all there is."""
        out = _emit_assert("Pro Deployment price", "'#price'")
        assert out == "evidence_tracker.assert_section_has_price('Pro Deployment', label='Pro Deployment price')"


# ---------------------------------------------------------------------------
# Fault 2 - every generated call binds to the helper's signature
# ---------------------------------------------------------------------------


class TestFault2EveryGeneratedCallBinds:
    #: Every assertion type the emitter maps (src.code_postprocessor._ASSERTION_TO_ET_METHOD).
    EXPECTED: dict[str, object | None] = {
        "toBeVisible": None,
        "toHaveText": "Welcome",
        "toContainText": "Welcome",
        "toBeDisabled": None,
        "toBeEnabled": None,
        "toBeChecked": None,
        "toBeEmpty": None,
        "toHaveValue": "saved@example.com",
        "toHaveCount": 3,
        "toHaveClass": None,
        "toHaveAttribute": None,
        "toBeHidden": None,
    }

    #: One emitted call for EVERY EvidenceTracker assert_* helper (t-1936):
    #: helper name -> (description, resolved value, _emit_assert kwargs).
    HELPER_TEMPLATES: dict[str, tuple[str, str, dict[str, Any]]] = {
        "assert_visible": ("the field shows the value", "'#field'", {}),
        "assert_hidden": ("popup closed", "'#field'", {"assertion_type": "toBeHidden"}),
        "assert_text": (
            "the field shows the value",
            "'#field'",
            {"assertion_type": "toHaveText", "expected_value": "Welcome"},
        ),
        "assert_text_contains": (
            "the field shows the value",
            "'#field'",
            {"assertion_type": "toContainText", "expected_value": "Welcome"},
        ),
        "assert_disabled": ("the field shows the value", "'#field'", {"assertion_type": "toBeDisabled"}),
        "assert_enabled": ("the field shows the value", "'#field'", {"assertion_type": "toBeEnabled"}),
        "assert_checked": ("the field shows the value", "'#field'", {"assertion_type": "toBeChecked"}),
        "assert_empty": ("the field shows the value", "'#field'", {"assertion_type": "toBeEmpty"}),
        "assert_count": (
            "the field shows the value",
            "'#field'",
            {"assertion_type": "toHaveCount", "expected_value": 3},
        ),
        "assert_count_at_least": ("at least four capability cards", "'#field'", {}),
        "assert_value": (
            "the field shows the value",
            "'#field'",
            {"assertion_type": "toHaveValue", "expected_value": "saved@example.com"},
        ),
        "assert_attribute": ("the field shows the value", "'#field'", {"assertion_type": "toHaveAttribute"}),
        "assert_no_forbidden": ("no TBD in links", "'#field'", {}),
        "assert_attribute_all": ("all images have alt", "'#field'", {}),
        "assert_contains": ("contact link inside Air-Gap tier", "'#field'", {}),
        "assert_no_broken_images": ("no broken images", "'#field'", {}),
        "assert_natural_width": ("hero product screenshot natural width", "'#view-product-ui img'", {}),
        "assert_no_horizontal_scroll": ("no horizontal scroll at 375px", "'#field'", {}),
        "assert_anchor_targets_exist": ("anchor links resolve", "'#field'", {}),
        "assert_section_has_price": ("Pro Deployment price", "'#field'", {}),
    }

    def test_the_template_table_covers_every_assertion_type(self) -> None:
        assert set(self.EXPECTED) == set(_ASSERTION_TO_ET_METHOD)

    def test_the_template_table_covers_every_evidence_tracker_assert_helper(self) -> None:
        helpers = {name for name in dir(EvidenceTracker) if name.startswith("assert_")}
        assert helpers, "no assert_* helpers found on EvidenceTracker"
        assert set(self.HELPER_TEMPLATES) == helpers

    def test_every_assert_helper_template_binds_to_the_evidence_tracker_signature(self) -> None:
        for helper, (description, resolved, kwargs) in self.HELPER_TEMPLATES.items():
            out = _emit_assert(description, resolved, **kwargs)
            assert out.startswith(f"evidence_tracker.{helper}("), (helper, out)
            _bind_emitted(out)

    def test_every_assertion_type_emits_a_call_that_binds(self) -> None:
        for assertion_type, expected_value in self.EXPECTED.items():
            out = _emit_assert(
                "the field shows the value",
                "'#field'",
                assertion_type=assertion_type,
                criterion="the field shows 'Welcome'",
                expected_value=expected_value,
            )
            _bind_emitted(out)

    def test_assert_value_passes_the_resolvers_expected_value(self) -> None:
        out = _emit_assert(
            "email field filled",
            "'#userEmail'",
            assertion_type="toHaveValue",
            expected_value="john.doe@example.com",
        )
        assert out == (
            "evidence_tracker.assert_value('#userEmail', 'john.doe@example.com', label='email field filled')"
        )

    def test_assert_value_without_an_expected_value_falls_back_to_visible(self) -> None:
        out = _emit_assert(
            "email field filled",
            "'#userEmail'",
            assertion_type="toHaveValue",
            criterion="Fill in the email address field with a value",
        )
        assert "assert_value" not in out, out
        assert "evidence_tracker.assert_visible('#userEmail'" in out, out
        _bind_emitted(out)

    def test_assert_value_takes_a_quoted_expected_text_from_the_criterion(self) -> None:
        out = _emit_assert(
            "email field filled",
            "'#userEmail'",
            assertion_type="toHaveValue",
            criterion="the email field shows 'john.doe@example.com'",
        )
        assert "evidence_tracker.assert_value('#userEmail', 'john.doe@example.com'" in out, out

    def test_assert_count_uses_the_expected_number(self) -> None:
        out = _emit_assert("rows", "'#rows'", assertion_type="toHaveCount", expected_value=3)
        assert out == "evidence_tracker.assert_count('#rows', 3, label='rows')"

    def test_assert_count_without_a_number_falls_back_to_visible(self) -> None:
        out = _emit_assert("rows", "'#rows'", assertion_type="toHaveCount")
        assert "assert_count" not in out, out
        assert "evidence_tracker.assert_visible('#rows'" in out, out
        _bind_emitted(out)


# ---------------------------------------------------------------------------
# Fault 3 - a hidden or disabled target is refused with a reason
# ---------------------------------------------------------------------------


class TestFault3HiddenOrDisabledActionRefused:
    def test_a_click_on_a_recorded_hidden_element_is_refused_and_says_so(self) -> None:
        out = _emit_action("CLICK", "Submit", "'#quoteSubmit'", element_visible=False)
        assert out.startswith('pytest.skip("action not emitted:'), out
        assert "hidden" in out, out
        assert "#quoteSubmit" in out, out
        assert "evidence_tracker.click" not in out, out

    def test_a_fill_on_a_recorded_hidden_element_is_refused(self) -> None:
        out = _emit_action("FILL", "email", "'#email'", element_visible=False)
        assert out.startswith('pytest.skip("action not emitted:'), out
        assert "fill" in out and "hidden" in out, out
        assert "evidence_tracker.fill" not in out, out

    def test_a_click_on_a_recorded_disabled_element_is_refused(self) -> None:
        out = _emit_action("CLICK", "Submit", "'#quoteSubmit'", element_disabled=True)
        assert out.startswith('pytest.skip("action not emitted:'), out
        assert "disabled" in out, out
        assert "evidence_tracker.click" not in out, out

    def test_a_visible_or_unknown_target_still_emits_the_action(self) -> None:
        known = _emit_action("CLICK", "Submit", "'#quoteSubmit'", element_visible=True)
        assert known == "evidence_tracker.click('#quoteSubmit', label='Submit')"
        unknown = _emit_action("CLICK", "Submit", "'#quoteSubmit'")
        assert unknown == "evidence_tracker.click('#quoteSubmit', label='Submit')"


# ---------------------------------------------------------------------------
# End to end through the resolution loop: the criterion and visibility travel
# ---------------------------------------------------------------------------


def _journey(test_name: str, descriptions: list[tuple[str, str]]) -> TestJourney:
    steps = []
    for index, (action, description) in enumerate(descriptions):
        token = f"{{{{{action}:{description}}}}}"
        placeholder = PlaceholderUse(
            action=action,
            description=description,
            token=token,
            line_number=index + 2,
            raw_line=token,
        )
        steps.append(TestStep(line_number=index + 2, raw_line=token, placeholders=[placeholder]))
    return TestJourney(test_name=test_name, start_line=1, end_line=len(steps) + 2, steps=steps)


def _condition(text: str) -> TestCondition:
    return TestCondition(
        id="TC01",
        type="happy_path",
        text=text,
        expected="Meets acceptance criteria.",
        source="Condition 1",
    )


def _orchestrator(matched: dict[str, Any]) -> PlaceholderOrchestrator:
    orch = PlaceholderOrchestrator(starting_url="https://example.com/")
    orch._element_matcher.find_best_element_for_current_page = AsyncMock(  # type: ignore[method-assign]
        return_value=matched
    )
    orch._element_matcher.find_best_elements_batch = AsyncMock(  # type: ignore[method-assign]
        return_value=[matched]
    )
    return orch


URL = "https://example.com/"


def test_e2e_the_criterion_reaches_the_price_section_check() -> None:
    """The bug: ASSERT 'price visible' resolved to a section check for 'visible'."""
    skeleton = "def test_cart(page):\n    page.assert_visible('{{ASSERT:price visible}}')\n"
    element: dict[str, Any] = {
        "selector": "#cart_total",
        "tag": "div",
        "role": "div",
        "text": "Blue Top $27.00",
        "is_visible": True,
    }
    orch = _orchestrator(element)
    emitted = asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=[_journey("test_cart", [("ASSERT", "price visible")])],
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=[URL],
            scraped_data={URL: [element]},
            scraped_errors={},
            conditions=[_condition("5. Verify the cart page displays the added product with its name and price")],
        )
    )
    assert "assert_section_has_price" not in emitted, emitted
    assert "'visible'" not in emitted, emitted


def test_e2e_a_click_on_a_recorded_hidden_element_is_not_emitted() -> None:
    skeleton = "def test_submit(page):\n    page.click('{{CLICK:Submit}}')\n"
    element: dict[str, Any] = {
        "selector": "#quoteSubmit",
        "tag": "button",
        "role": "button",
        "text": "Submit & Get Quote",
        "is_visible": False,
    }
    orch = _orchestrator(element)
    emitted = asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=[_journey("test_submit", [("CLICK", "Submit")])],
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=[URL],
            scraped_data={URL: [element]},
            scraped_errors={},
        )
    )
    assert "evidence_tracker.click(" not in emitted, emitted
    assert 'pytest.skip("action not emitted:' in emitted, emitted
    assert "#quoteSubmit" in emitted and "hidden" in emitted, emitted
    # t-1936: the verdict carries the same skip reason, never verified_by_element.
    verdict = orch.test_verification_verdicts[0]
    assert verdict.status == VerificationStatus.UNVERIFIED, verdict
    assert verdict.reason.startswith("action not emitted: click on 'Submit'"), verdict.reason
    assert "hidden" in verdict.reason and "#quoteSubmit" in verdict.reason, verdict.reason


def test_e2e_a_visible_click_is_emitted_as_before() -> None:
    skeleton = "def test_submit(page):\n    page.click('{{CLICK:Submit}}')\n"
    element: dict[str, Any] = {
        "selector": "#quoteSubmit",
        "tag": "button",
        "role": "button",
        "text": "Submit & Get Quote",
        "is_visible": True,
    }
    orch = _orchestrator(element)
    emitted = asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=[_journey("test_submit", [("CLICK", "Submit")])],
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=[URL],
            scraped_data={URL: [element]},
            scraped_errors={},
        )
    )
    assert "evidence_tracker.click('#quoteSubmit'" in emitted, emitted


# ---------------------------------------------------------------------------
# Fault 3 - the walk sees the page's true visibility (no reveal)
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_the_walk_records_a_hidden_spa_section_as_hidden(tmp_path: Path) -> None:
    """A `.page { display:none }` section (lv_insurance): the walk used to reveal it.

    Before t-1929 the scrape forced every `.page` visible, so #quoteSubmit read
    is_visible=True and the walk clicked it. The record now says hidden and
    discovery cannot pick it.
    """
    from playwright.sync_api import sync_playwright

    from scripts.mock_server import MockServer
    from src.journey_scraper import JourneyScraper

    (tmp_path / "spa.html").write_text(
        """<!doctype html><html><head><style>
        .page { display: none; } .page.active { display: block; }
        </style></head><body>
        <div class="page active"><button id="accountNext">Next</button></div>
        <div class="page"><button id="quoteSubmit">Submit &amp; Get Quote</button></div>
        </body></html>""",
        encoding="utf-8",
    )
    port = _free_port()
    with MockServer.start(port=port, directory=tmp_path):
        url = f"http://localhost:{port}/spa.html"
        scraper = JourneyScraper(starting_url=url)
        scraper._url_guard_patched = True  # type: ignore[attr-defined]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.goto(url, wait_until="networkidle")
            elements = scraper._scrape_current_page(page, url)
            by_selector = {str(e.get("selector", "")): e for e in elements}
            assert by_selector["#quoteSubmit"]["is_visible"] is False
            # discovery skips hidden candidates, so the hidden submit can never be picked
            assert scraper._discover_selector(page, "click", "Submit") != "#quoteSubmit"
            browser.close()


# ---------------------------------------------------------------------------
# t-1936 review fixes: POM path, disabled recording, verdict reason
# ---------------------------------------------------------------------------


def _pom_orchestrator(matched: dict[str, Any]) -> PlaceholderOrchestrator:
    orch = _orchestrator(matched)
    orch._pom_mode = True
    orch._generated_page_objects = [
        GeneratedPageObject(
            class_name="HomePage",
            module_name="home_page",
            file_path="home_page.py",
            url=URL,
        )
    ]
    return orch


def test_e2e_pom_mode_also_refuses_a_recorded_hidden_click() -> None:
    """Review 1: the POM emit path must not bypass the hidden/disabled refusal."""
    skeleton = "def test_submit(page):\n    page.click('{{CLICK:Submit}}')\n"
    element: dict[str, Any] = {
        "selector": "#quoteSubmit",
        "tag": "button",
        "role": "button",
        "text": "Submit & Get Quote",
        "is_visible": False,
    }
    orch = _pom_orchestrator(element)
    emitted = asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=[_journey("test_submit", [("CLICK", "Submit")])],
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=[URL],
            scraped_data={URL: [element]},
            scraped_errors={},
        )
    )
    assert "home_page.click(" not in emitted, emitted
    assert "evidence_tracker.click(" not in emitted, emitted
    assert 'pytest.skip("action not emitted:' in emitted, emitted
    assert "hidden" in emitted and "#quoteSubmit" in emitted, emitted
    verdict = orch.test_verification_verdicts[0]
    assert verdict.status == VerificationStatus.UNVERIFIED, verdict
    assert "action not emitted" in verdict.reason and "hidden" in verdict.reason, verdict.reason


def test_e2e_pom_mode_still_emits_a_visible_click_through_the_page_object() -> None:
    skeleton = "def test_submit(page):\n    page.click('{{CLICK:Submit}}')\n"
    element: dict[str, Any] = {
        "selector": "#quoteSubmit",
        "tag": "button",
        "role": "button",
        "text": "Submit & Get Quote",
        "is_visible": True,
    }
    orch = _pom_orchestrator(element)
    emitted = asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=[_journey("test_submit", [("CLICK", "Submit")])],
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=[URL],
            scraped_data={URL: [element]},
            scraped_errors={},
        )
    )
    assert "home_page.click(" in emitted, emitted


def test_e2e_a_click_on_a_recorded_disabled_element_is_refused_with_its_reason() -> None:
    """Review 2/3: a disabled target is refused, and the verdict names that reason."""
    skeleton = "def test_submit(page):\n    page.click('{{CLICK:Submit}}')\n"
    element: dict[str, Any] = {
        "selector": "#quoteSubmit",
        "tag": "button",
        "role": "button",
        "text": "Submit & Get Quote",
        "is_visible": True,
        "disabled": True,
    }
    orch = _orchestrator(element)
    emitted = asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=[_journey("test_submit", [("CLICK", "Submit")])],
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=[URL],
            scraped_data={URL: [element]},
            scraped_errors={},
        )
    )
    assert "evidence_tracker.click(" not in emitted, emitted
    assert 'pytest.skip("action not emitted:' in emitted, emitted
    assert "disabled" in emitted, emitted
    verdict = orch.test_verification_verdicts[0]
    assert verdict.status == VerificationStatus.UNVERIFIED, verdict
    assert "recorded disabled" in verdict.reason, verdict.reason


def test_the_journey_scrape_records_the_disabled_state() -> None:
    """Review 2: the scrape reads disabled via Playwright's locator.is_disabled()."""
    from playwright.sync_api import sync_playwright

    from src.journey_enrichment import capture_element_visibility_sync

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_content('<button id="go" disabled>Go</button><button id="ok">OK</button><div id="box">x</div>')
        elements: list[dict[str, Any]] = [
            {"selector": "#go"},
            {"selector": "#ok"},
            {"selector": "#box"},
        ]
        enriched = capture_element_visibility_sync(page, elements)
        by_selector = {str(e.get("selector", "")): e for e in enriched}
        assert by_selector["#go"]["disabled"] is True
        assert by_selector["#ok"]["disabled"] is False
        assert by_selector["#box"]["disabled"] is False
        browser.close()


def test_the_static_scrape_records_the_disabled_state() -> None:
    from unittest.mock import MagicMock

    from src.scraper import PageScraper

    page = MagicMock()
    loc = MagicMock()
    loc.is_visible.return_value = True
    loc.is_disabled.return_value = True
    page.locator.return_value.first = loc
    out = PageScraper()._capture_element_visibility(page, [{"selector": "#go"}])
    assert out[0]["is_visible"] is True
    assert out[0]["disabled"] is True


def test_a_refused_action_makes_the_verdict_unverified_with_that_reason() -> None:
    """Review 3: a check after a refused action never ran - the verdict says so."""
    reason = (
        "action not emitted: click on 'Submit' targets '#quoteSubmit', "
        "which the scrape recorded hidden - a hidden or disabled control is not actionable"
    )
    journey = _journey("test_submit", [("CLICK", "Submit"), ("ASSERT", "confirmation")])
    assertions = {
        "test_submit": [
            ResolvedAssertion(
                description="confirmation",
                resolved_value="'#quoteSuccess'",
                page_url=URL,
            )
        ]
    }
    counts = {"test_submit": TestResolutionCounts(test_name="test_submit", resolved=2, unresolved=0)}

    plain = compute_test_verification_verdicts([journey], assertions, {}, counts)
    assert plain[0].status == VerificationStatus.VERIFIED_BY_ELEMENT

    with_refusal = compute_test_verification_verdicts(
        [journey], assertions, {}, counts, refused_actions={"test_submit": [reason]}
    )
    assert with_refusal[0].status == VerificationStatus.UNVERIFIED
    assert with_refusal[0].reason == reason
