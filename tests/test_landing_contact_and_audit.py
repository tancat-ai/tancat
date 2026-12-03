"""t-1613: a way to ask a question on the home page, and the audit's home.

Two copy decisions from the live review that are easy to undo by accident:

1. A visitor can write to a person from the home page. The address used to live only on
   ``/pricing``, so a reader with a question before buying had nowhere to click.
2. The egress audit's diagram and caveats live on ``/trust``, not on the home page. The
   home page keeps the claim, the one-line result and the link, because the panel had
   grown to a diagram plus four caveats in the prime slot under the security cards.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LANDING = REPO_ROOT / "landing"
INDEX = LANDING / "index.html"
TRUST = LANDING / "trust.html"

MAILTO = 'href="mailto:hello@tancat.dev"'


def test_the_home_page_footer_offers_a_way_to_ask() -> None:
    """The footer link is a mailto in plain words, not a "contact us" form."""
    html = INDEX.read_text(encoding="utf-8")
    footer = html[html.index("<footer") : html.index("</footer>")]
    assert MAILTO in footer, "the home page footer has no email link"
    assert "Ask a question" in footer, "the footer link does not say what it is for"
    assert "Contact us" not in footer, "the footer uses the corporate form instead of plain words"


def test_a_hesitant_reader_meets_the_address_before_the_plans() -> None:
    """One mailto sits in the page body, ahead of the pricing section."""
    html = INDEX.read_text(encoding="utf-8")
    body_before_pricing = html[: html.index('id="pricing"')]
    assert 'href="mailto:hello@tancat.dev"' in body_before_pricing, (
        "nothing before the pricing link lets a reader ask a question"
    )


def test_the_home_page_keeps_the_claim_and_the_trust_page_carries_the_detail() -> None:
    """The claim and the result stay; the topology and the caveats live on /trust."""
    html = INDEX.read_text(encoding="utf-8")
    assert "outbound calls only to" in html, "the home page no longer states the claim"
    assert "A scan in CI fails the build on any new outbound call site" in html
    assert 'href="trust.html#egress"' in html, "the home page does not link the detail"
    for moved in ("BOUNDED EGRESS TOPOLOGY", "No background calls to PyPI"):
        assert moved not in html, f"{moved!r} is back on the home page; it belongs on trust.html"

    trust = TRUST.read_text(encoding="utf-8")
    assert 'id="egress"' in trust, "the trust page has no anchor for the home page link"
    assert "No background calls to PyPI" in trust, "the caveats were lost in the move"
    assert re.search(r"Egress-audited / localhost / private IP", trust), "the topology was lost in the move"


def test_every_relative_link_on_the_trust_page_resolves() -> None:
    """The page a buyer reads before purchase must not carry a dead link."""
    trust = TRUST.read_text(encoding="utf-8")
    hrefs = re.findall(r'href="([^"]+)"', trust)
    relative = [h for h in hrefs if not h.startswith(("http://", "https://", "mailto:", "#"))]
    assert relative, "the trust page has no relative links to check"
    missing = [h for h in relative if not (LANDING / h.split("#")[0]).exists()]
    assert missing == [], f"dead links on the trust page: {missing}"
