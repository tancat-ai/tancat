"""j-0440: the correspondence gate reads the element's section and the action before the check.

t-1908 compared the criterion's words with the element's own words only, so an id or class
that echoed one word ("success", "message") could pass a check that a person rejects at a
glance - a newsletter box is not a cart confirmation.

The gate now compares STRUCTURED facts, deterministically:

1. the section the element sits in (container text + nearest heading);
2. the element's own words, its section and the action that preceded the check (click Add to
   cart -> cart count / cart page / toast);
3. presentation words (message / success / confirmation / toast) are set aside, so only the
   subject words decide whether a section contradicts the criterion.

Each planted case below is refused, unverified, with a reason a person can read.
"""

from __future__ import annotations

from typing import Any

from src.pipeline_models import PlaceholderUse, TestJourney, TestResolutionCounts, TestStep, VerificationStatus
from src.placeholder_orchestrator import _preceding_action_text
from src.verification_strength import (
    ResolvedAssertion,
    compute_test_verification_verdicts,
    criterion_mismatch_reason,
)

ADDED_TO_CART = "Verify a confirmation message appears indicating the product was added to cart"
ADDED_TO_CART_EXPECTED = "Confirmation message visible"


def _reason(**kwargs: Any) -> str | None:
    base: dict[str, Any] = {
        "description": "success message",
        "resolved_value": "'#success-subscribe'",
        "criterion": ADDED_TO_CART,
        "expected": ADDED_TO_CART_EXPECTED,
    }
    base.update(kwargs)
    return criterion_mismatch_reason(ResolvedAssertion(**base))


def test_a_newsletter_box_under_a_newsletter_heading_is_refused_however_it_is_named() -> None:
    """Planted #success-subscribe: shares 'success' and 'message' and still is not a cart check."""
    reason = _reason(
        resolved_value="'#success-message-subscribe'",
        element_text="You have been successfully subscribed!",
        element_id="success-message-subscribe",
        element_label="newsletter message",
        element_tag="div",
        element_section="Newsletter signup",
        element_heading="Newsletter",
        element_visible=True,
        element_action="CLICK Add to cart",
    )
    assert reason is not None, "a newsletter box passed an 'added to cart' criterion"
    assert "section" in reason and "may not match the criterion" in reason


def test_a_genuinely_matching_cart_toast_passes() -> None:
    reason = _reason(
        resolved_value="'#cartModal'",
        element_text="Added to cart",
        element_id="cartModal",
        element_label="Confirmation",
        element_tag="div",
        element_section="Your product was added to cart",
        element_heading="Shopping cart",
        element_visible=True,
        element_action="CLICK Add to cart",
    )
    assert reason is None


def test_a_section_that_contradicts_the_criterion_is_refused_even_when_a_word_overlaps() -> None:
    """The element says 'confirmation' and 'message' - the words overlap; the section does not."""
    reason = _reason(
        resolved_value="'#confirmation-message'",
        element_text="Sign up to our newsletter and get a confirmation message",
        element_id="confirmation-message",
        element_label="confirmation",
        element_tag="div",
        element_section="Newsletter signup",
        element_heading="Newsletter",
        element_visible=True,
    )
    assert reason is not None
    assert "does not match the criterion" in reason and "section" in reason


def test_a_heading_alone_can_contradict_the_criterion() -> None:
    reason = _reason(
        resolved_value="'#message-7'",
        element_text="Message",
        element_id="message-7",
        element_section="",
        element_heading="Newsletter",
        element_visible=True,
    )
    assert reason is not None and "match the criterion" in reason


def test_the_preceding_action_counts_as_the_element_s_neighbourhood() -> None:
    """A bare '2' inside the cart page header only means something after 'click Add to cart'."""
    bare = {
        "resolved_value": "'#counter-badge'",
        "element_text": "2",
        "element_id": "counter-badge",
        "element_label": "",
        "element_tag": "span",
        "element_section": "",
        "element_visible": True,
    }
    # without the preceding action nothing ties the element to the cart claim
    assert _reason(criterion="Verify the cart count shows 2", expected="Cart count is 2", **bare) is not None
    # with the action that changed it (CLICK Add to cart) the neighbourhood carries 'cart'
    assert (
        _reason(
            criterion="Verify the cart count shows 2",
            expected="Cart count is 2",
            element_action="CLICK Add to cart",
            **bare,
        )
        is None
    )


def _journey() -> TestJourney:
    click_token = "{{CLICK:Add to cart}}"
    assert_token = "{{ASSERT:cart count}}"
    click = PlaceholderUse(
        action="CLICK", description="Add to cart", token=click_token, line_number=2, raw_line=click_token
    )
    assertion = PlaceholderUse(
        action="ASSERT", description="cart count", token=assert_token, line_number=3, raw_line=assert_token
    )
    return TestJourney(
        test_name="test_tc01_01_add_to_cart",
        start_line=1,
        end_line=4,
        steps=[
            TestStep(line_number=2, raw_line=click.token, placeholders=[click]),
            TestStep(line_number=3, raw_line=assertion.token, placeholders=[assertion]),
        ],
    )


def test_the_orchestrator_reads_the_preceding_action_before_an_assertion() -> None:
    journey = _journey()
    assert _preceding_action_text(journey, 3) == "CLICK Add to cart"
    assert _preceding_action_text(journey, 2) == ""  # nothing before the click itself


def test_the_verdict_is_unverified_with_a_readable_reason_never_a_silent_green() -> None:
    journey = _journey()
    assertion = ResolvedAssertion(
        description="success message",
        resolved_value="'#success-subscribe'",
        page_url="https://example.com/products",
        criterion=ADDED_TO_CART,
        expected=ADDED_TO_CART_EXPECTED,
        element_text="You have been successfully subscribed!",
        element_id="success-subscribe",
        element_label="newsletter",
        element_tag="div",
        element_section="Newsletter signup",
        element_heading="Newsletter",
        element_visible=True,
        element_action="CLICK Add to cart",
    )
    verdicts = compute_test_verification_verdicts(
        [journey],
        {journey.test_name: [assertion]},
        {},
        {journey.test_name: TestResolutionCounts(test_name=journey.test_name, resolved=1, unresolved=0)},
    )
    assert verdicts[0].status == VerificationStatus.UNVERIFIED
    assert "may not match the criterion" in verdicts[0].reason
    assert verdicts[0].checked
