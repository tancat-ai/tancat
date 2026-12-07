"""t-1622: the page a buyer lands on after paying confirms the payment.

The store's success redirect carries ``?paid=1``. That is the only fact the page has, so
the confirmation says the payment was received and where the key is; it must not claim the
key is activated or the software installed, and it must not appear at all for a visitor
who has not bought.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL = REPO_ROOT / "landing" / "install.html"


def _html() -> str:
    return INSTALL.read_text(encoding="utf-8")


def _banner() -> str:
    html = _html()
    match = re.search(r'<section[^>]*id="paid-banner".*?</section>', html, re.DOTALL)
    assert match is not None, "the install page has no payment confirmation block"
    return match.group(0)


def test_the_confirmation_is_hidden_until_the_page_is_told() -> None:
    """Hidden in the markup, so a visitor who has not bought sees the page as before."""
    banner = _banner()
    assert re.search(r"<section[^>]*\bhidden\b", banner), "the confirmation is not hidden by default"
    assert "Payment received" in banner


def test_only_the_paid_parameter_reveals_it() -> None:
    html = _html()
    assert 'params.get("paid") !== "1"' in html, "the script does not gate on paid=1"
    assert 'getElementById("paid-banner")' in html
    assert "banner.hidden = false" in html


def test_the_copy_says_where_the_key_is_and_what_to_do() -> None:
    banner = _banner()
    text = re.sub(r"<[^>]+>", " ", banner)
    assert "order email" in text, "the confirmation does not say where the key is"
    assert "step 2" in text, "the confirmation does not point at the activation step"
    assert "spam folder" in text, "the confirmation has no path for a missing email"
    assert "hello@tancat.dev" in banner, "the confirmation has no address to write to"
    assert "order reference" in text, "the fallback does not say what to send"


def test_it_claims_only_what_the_page_can_know() -> None:
    """The redirect proves a payment, not an activation and not an install."""
    text = re.sub(r"<[^>]+>", " ", _banner()).lower()
    for overreach in ("activated", "installed", "ready to use", "is active"):
        assert overreach not in text, f"the confirmation claims {overreach!r}, which the page cannot know"
