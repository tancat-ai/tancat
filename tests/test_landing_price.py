"""d-0151, d-0167: the price, the currency and the update policy, held to one source.

The same drift the free export cap had: a number typed in two places. The owner's
settled position (2026-11-06, currency set 2026-11-12) is in
``src/licensing/pricing.py``; these tests hold the pricing card, the terms, the
install page and the docs to it, and forbid the claims he rejected.

**The currency is a decision, not a default** (owner, 2026-11-24): the product is
sold in US dollars at $499 with a $125 renewal. So a price line that carries a
pound sign is a wrong price even when the number is right, and a dollar price whose
digits are not 0, 499 or 125 is wrong too. The scan reads amounts with either
symbol, fails on the pound one, and holds every amount to the three the constant
allows - the same shape as before, pointed the other way.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

from src.licensing import pricing
from src.licensing.pricing import (
    CURRENCY,
    CURRENCY_SYMBOL,
    PRICE_PER_DEPLOYMENT,
    RENEWAL_PER_YEAR,
    UPDATES_INCLUDED_MONTHS,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX = REPO_ROOT / "landing" / "index.html"
#: t-1601: the two cards, the footnote, the update policy and the contact block moved
#: off the home page onto their own pricing page; the card assertions follow them.
PRICING_PAGE = REPO_ROOT / "landing" / "pricing.html"
TERMS = REPO_ROOT / "landing" / "terms.html"
INSTALL = REPO_ROOT / "landing" / "install.html"
LANDING = REPO_ROOT / "landing"
DOCS_LICENSING = REPO_ROOT / "docs" / "user" / "reference" / "licensing.md"

#: The sentences the owner settled, compared WHOLE - a page or the order PDF that
#: paraphrases them is a different document from the terms.
#: The unit the owner settled on 2026-12-01: one purchase, one machine (t-1576, d-0189).
MACHINE_DEFINITION = "One licence, one machine."

SETTLED_SENTENCES = (
    "This licence is perpetual for the version you receive. It does not expire.",
    f"It includes all updates released within {UPDATES_INCLUDED_MONTHS} months of purchase.",
    "Updates released after that are not included and can be bought separately if you want them.",
    "Nothing renews automatically. You will not be charged again unless you choose to buy.",
    "Security fixes and bug fixes for the version you hold are provided at no charge.",
)

#: Every amount any landing page may show: the free tier, the price, the renewal.
ALLOWED_AMOUNTS = {0, PRICE_PER_DEPLOYMENT, RENEWAL_PER_YEAR}

#: The currency the store does NOT charge in. A price in this currency is wrong even
#: when the digits are right, so the scan looks for it by name rather than assuming
#: the symbol cannot appear.
WRONG_CURRENCY_SYMBOL = "\N{POUND SIGN}"

#: A price with either symbol, in a page a buyer reads.
MONEY = re.compile(r"([" + re.escape(CURRENCY_SYMBOL) + re.escape(WRONG_CURRENCY_SYMBOL) + r"])\s?([\d][\d,]*)")

#: A pound sign in front of a number: a price in the currency we left behind.
POUND_PRICE = re.compile(re.escape(WRONG_CURRENCY_SYMBOL) + r"\s?\d")

#: Claims the owner refused: an introductory price with no honest end date, a
#: list price he never charged, and a launch offer.
FORBIDDEN_CLAIMS = (
    "introductory",
    "was $",
    "limited time",
    "launch offer",
    "special price",
    # j-0297: the install page said "billed monthly or yearly", which contradicts
    # a one-off price and "nothing renews automatically". The old test missed the
    # words that would have caught it.
    "monthly",
    "yearly",
    "billed",
)

#: The PDF that ships with an order, rendered from the source HTML.
INSTALL_PDF = REPO_ROOT / "landing" / "tancat-pro-install-and-licence.pdf"


def _pdf_text(path: Path = INSTALL_PDF) -> str:
    """The PDF's text as one line, so a phrase check reads what a buyer reads.

    pypdfium2 lives in the ``[pdf]`` extra, so a contributor on a plain
    ``uv sync`` does not have it. The house convention is importorskip.
    """
    pdfium = pytest.importorskip("pypdfium2", reason="pypdfium2 is in the [pdf] extra")

    pdf = pdfium.PdfDocument(str(path))
    try:
        text = "\n".join(page.get_textpage().get_text_range() for page in pdf)
    finally:
        pdf.close()
    return " ".join(text.split())


def _flat(path: Path) -> str:
    """The page as one line of collapsed whitespace, entities decoded.

    Decoded, because the HTML may write a symbol as an entity and the buyer reads
    the character. A check on the raw source would pass a page that renders wrong.
    """
    return " ".join(html.unescape(path.read_text(encoding="utf-8")).split())


def _amounts(text: str) -> dict[str, set[int]]:
    """Every amount in *text*, grouped by the symbol in front of it."""
    found: dict[str, set[int]] = {}
    for symbol, digits in MONEY.findall(text):
        found.setdefault(symbol, set()).add(int(digits.replace(",", "")))
    return found


def test_the_currency_is_stated_once_and_no_name_carries_it() -> None:
    """The symbol cannot be left behind: the constant names are currency-neutral.

    The currency is a decision, not a default (owner, 2026-11-24): US dollars, $499
    a deployment, $125 a year. If this assertion fails the decision changed - move
    every surface with it, do not edit this line alone.
    """
    assert CURRENCY == "USD", "the store charges in US dollars"
    assert CURRENCY_SYMBOL == "$", "the symbol a page prints must be the dollar sign"

    offenders = [name for name in vars(pricing) if re.search(r"usd|gbp|dollar|pound", name, re.IGNORECASE)]
    assert offenders == [], (
        f"a currency in a constant name is the symbol left behind: rename it and read CURRENCY instead - {offenders}"
    )


def test_the_card_carries_the_price_from_the_one_source() -> None:
    page = _flat(PRICING_PAGE)
    assert f"{CURRENCY_SYMBOL}{PRICE_PER_DEPLOYMENT}" in page, "the Pro card does not show the settled price"
    assert "Pricing announced at launch" not in page, "the placeholder price is still on the page"


def test_the_terms_carry_the_price_from_the_one_source() -> None:
    page = _flat(TERMS)
    assert f"{CURRENCY_SYMBOL}{PRICE_PER_DEPLOYMENT} per machine" in page, "the terms do not state the settled price"
    # And no second number that could pass for a price.
    prices = _amounts(page).get(CURRENCY_SYMBOL, set())
    assert prices == {PRICE_PER_DEPLOYMENT}, f"the terms quote more than one price: {sorted(prices)}"


def test_the_card_states_the_machine_rule() -> None:
    """One licence, one machine (owner, 2026-12-01) - the rule, and it is the whole rule.

    t-1590: the terms' definition sentence ("One machine is one installation of
    TanCat ...") was removed on the owner's instruction - he called it filler - so
    the terms half of this assertion went with it. The card's line stays pinned.
    """
    assert MACHINE_DEFINITION in _flat(PRICING_PAGE), "the Pro card does not state the machine licence"


def test_every_page_that_states_a_price_states_the_settled_one() -> None:
    """The install page once shipped the price unguarded - changing the number passed.

    Any amount on any landing page must be the free tier's zero, the settled
    price, or the renewal, **in US dollars**; and the page that ships with the
    order must state the price itself, not merely avoid a wrong one. The free
    tier's ``$0`` is an amount, not an exception: it is in ALLOWED_AMOUNTS.
    """
    wrong: dict[str, dict[str, set[int]]] = {}
    pounds: dict[str, str] = {}
    for path in sorted(LANDING.glob("*.html")):
        page = _flat(path)
        found = _amounts(page)
        unexpected = {symbol: amounts - ALLOWED_AMOUNTS for symbol, amounts in found.items()}
        unexpected = {symbol: amounts for symbol, amounts in unexpected.items() if amounts}
        if unexpected:
            wrong[path.name] = unexpected
        if POUND_PRICE.search(page):
            pounds[path.name] = POUND_PRICE.search(page).group(0)  # type: ignore[union-attr]

    assert wrong == {}, f"page(s) quoting a price the constant does not hold: {wrong}"
    assert pounds == {}, f"page(s) pricing in pounds, but the store charges in {CURRENCY}: {pounds}"

    assert f"{CURRENCY_SYMBOL}{PRICE_PER_DEPLOYMENT} per machine" in _flat(INSTALL), (
        "the install page does not state the settled price"
    )


def test_the_docs_state_the_price_in_dollars() -> None:
    """The reference page is the one docs surface that prints the number."""
    page = _flat(DOCS_LICENSING)
    assert f"{CURRENCY_SYMBOL}{PRICE_PER_DEPLOYMENT} per machine" in page, (
        "the licensing reference does not state the settled price"
    )
    assert not POUND_PRICE.search(page), "the licensing reference still prices in pounds"


def test_the_card_states_the_update_window_from_the_one_source() -> None:
    page = _flat(PRICING_PAGE)
    assert f"{UPDATES_INCLUDED_MONTHS} months of purchase" in page


def test_the_renewal_price_is_on_the_pricing_page_and_not_in_the_terms() -> None:
    """Owner's decision: the renewal price is a page figure, not a contract term."""
    assert f"{CURRENCY_SYMBOL}{RENEWAL_PER_YEAR} a year" in _flat(PRICING_PAGE), (
        "the pricing page does not state the renewal"
    )
    terms = _flat(TERMS)
    assert f"{CURRENCY_SYMBOL}{RENEWAL_PER_YEAR}" not in terms, "the renewal price leaked into the terms"
    assert "a year" not in terms, "the terms talk about a yearly figure"


def test_no_claim_the_owner_rejected_appears_on_the_site() -> None:
    for path in sorted((REPO_ROOT / "landing").glob("*.html")):
        page = _flat(path).lower()
        for claim in FORBIDDEN_CLAIMS:
            assert claim not in page, f"{path.name} carries a claim the owner rejected: {claim!r}"


def test_the_terms_state_the_four_settled_sentences_and_the_security_line() -> None:
    page = _flat(TERMS)
    for sentence in SETTLED_SENTENCES:
        assert sentence in page, f"the terms do not carry the settled sentence: {sentence!r}"


def test_the_terms_promise_nothing_about_future_years() -> None:
    page = _flat(TERMS).lower()
    for phrase in ("grandfathered", "price held", "prices will", "future price", "will not increase"):
        assert phrase not in page, f"the terms promise something about future pricing: {phrase!r}"


def test_the_order_pdf_carries_the_settled_sentences_verbatim() -> None:
    """Whole sentences, not fragments: the order document is kept by the buyer."""
    text = _pdf_text()

    for sentence in SETTLED_SENTENCES:
        assert sentence in text, f"the shipped PDF paraphrases or omits: {sentence!r}"

    for stale in (
        "perpetual for the version you buy",
        "Updates after the first 12 months are paid",
        # The two paraphrases the review found: same meaning, different words.
        "A perpetual licence for the version you receive; it does not expire",
        "All updates released within 12 months of purchase are included",
    ):
        assert stale not in text, f"the shipped PDF still carries the old wording: {stale!r}"

    lowered = text.lower()
    for claim in FORBIDDEN_CLAIMS:
        assert claim not in lowered, f"the shipped PDF carries a claim the owner rejected: {claim!r}"


def test_the_order_pdf_price_matches_the_one_source() -> None:
    """If the order PDF states a price, it states the settled one in US dollars."""
    text = _pdf_text()
    if not MONEY.search(text):
        return  # this document carries no price at all, so it cannot carry a wrong one

    found = _amounts(text)
    assert set(found) == {CURRENCY_SYMBOL}, f"the shipped PDF prices in another currency: {sorted(found)}"
    assert found[CURRENCY_SYMBOL] <= {PRICE_PER_DEPLOYMENT}, (
        f"the PDF states a price that is not the settled one: {sorted(found[CURRENCY_SYMBOL])}"
    )


# --- the Buy button reaches the live store (t-1623) -------------------------

#: The store's product id, as the owner set it up: TanCat Pro Deployment, 49900 cents USD,
#: one-time, licence delivery on. The payment link is the product's shareable checkout.
PRODUCT_ID = "prod_2JKKKU4U8kXS0cwTkVs06m"
CHECKOUT_URL = f"https://www.creem.io/payment/{PRODUCT_ID}"


def test_the_buy_button_points_at_the_live_checkout() -> None:
    """The markup carries the URL, so the button is a plain link with JavaScript off."""
    page = PRICING_PAGE.read_text(encoding="utf-8")
    button = re.search(r"<a[^>]*id=\"buy-pro\"[^>]*>", page)
    assert button is not None, "the pricing page has no Buy Pro button"
    tag = button.group(0)
    assert f'href="{CHECKOUT_URL}"' in tag, f"the button does not link to the live checkout: {tag[:200]}"
    assert 'target="_blank"' in tag, "the checkout opens in the same tab, losing the page behind it"
    assert "noopener" in tag, "the new tab keeps a live window handle on our page"
    assert 'data-checkout-state="configured"' in tag, "the button still renders in its not-configured state"
    assert 'href="#contact"' not in tag, "the button still points at the contact block"


def test_the_page_config_holds_the_same_url() -> None:
    """The script's override and the markup cannot disagree about where the money goes."""
    page = PRICING_PAGE.read_text(encoding="utf-8")
    value = re.search(r'checkoutUrl:\s*"([^"]*)"', page)
    assert value is not None, "the pricing page has no checkoutUrl"
    assert value.group(1) == CHECKOUT_URL, f"the config points somewhere else: {value.group(1)!r}"
    assert not re.search(r'checkoutUrl:\s*""', page), "the config is still the empty placeholder"

    home = INDEX.read_text(encoding="utf-8")
    # The page carries the documentation example in an HTML comment and a JS comment,
    # both above the live value, so strip comments before reading it.
    without_html_comments = re.sub(r"<!--.*?-->", "", home, flags=re.DOTALL)
    live_lines = [line for line in without_html_comments.splitlines() if not line.strip().startswith("//")]
    home_value = re.search(r'checkoutUrl:\s*"([^"]*)"', "\n".join(live_lines))
    assert home_value is not None, "the home page has no checkoutUrl"
    assert home_value.group(1) == CHECKOUT_URL, "the home page config disagrees with the pricing page"


def test_the_checkout_url_is_https_and_at_the_store() -> None:
    """A payment link is https, on the merchant's host, and names a product id."""
    page = PRICING_PAGE.read_text(encoding="utf-8")
    match = re.search(r'checkoutUrl:\s*"([^"]*)"', page)
    assert match is not None, "the pricing page has no checkoutUrl"
    value = match.group(1)
    assert value.startswith("https://"), f"the checkout URL is not HTTPS: {value!r}"
    assert value.startswith("https://www.creem.io/"), f"the checkout URL is not on the store's host: {value!r}"
    assert PRODUCT_ID in value, "the checkout URL does not name the live product"
    assert "example.com" not in value, "the checkout URL is still the documentation example"
    assert "test" not in value.lower(), "the checkout URL looks like a test-mode link"


# ---------------------------------------------------------------------------
# q-0399: the launch checklist states the same price, and names the right store
# ---------------------------------------------------------------------------

LAUNCH_CHECKLIST = REPO_ROOT / "docs" / "launch" / "launch-checklist.html"


def test_the_launch_checklist_price_is_the_pricing_constant() -> None:
    """Derived from the one source, not typed into the checklist (q-0399).

    Every figure below is built from ``src/licensing/pricing.py``, so a price change
    fails this test instead of leaving the launch artefact quoting an old number.
    """
    text = LAUNCH_CHECKLIST.read_text(encoding="utf-8")

    assert f"USD {PRICE_PER_DEPLOYMENT:.2f}" in text, "the one-off price in the checklist"
    assert str(PRICE_PER_DEPLOYMENT * 100) in text, "the same price in the store's cents"
    assert f"${RENEWAL_PER_YEAR} a year" in text, "the optional renewal"
    assert CURRENCY_SYMBOL in text
    assert "£" not in text


def test_the_launch_checklist_names_the_merchant_of_record() -> None:
    """The store is Creem; the artefact must not name a store that is gone."""
    text = LAUNCH_CHECKLIST.read_text(encoding="utf-8")
    lowered = text.lower()

    assert "creem" in lowered
    assert "lemon squeezy" not in lowered and "lemonsqueezy" not in lowered
    assert "not approved" not in lowered, "the store was approved on 2026-12-03 (t-1614)"


def test_the_launch_checklist_names_the_relay_key_not_a_line_number() -> None:
    """A line number in prose goes stale; the key does not (review of PR 256)."""
    text = LAUNCH_CHECKLIST.read_text(encoding="utf-8")
    relay_config = REPO_ROOT / "services" / "licence-relay" / "wrangler.toml"
    config = relay_config.read_text(encoding="utf-8")

    assert "line 23" not in text
    assert "API_BASE" in text
    # The key the checklist names is really in the file it names.
    assert any(line.startswith("API_BASE") for line in config.splitlines())


# ---------------------------------------------------------------------------
# t-1736: one licence is one machine, and every surface says so
# ---------------------------------------------------------------------------

ORDER_PDF_SOURCE = REPO_ROOT / "docs" / "implementation" / "tancat-pro-install-and-licence.html"


def _visible(path: Path) -> str:
    """The page's text with tags removed, so a phrase split by markup still matches."""
    return " ".join(re.sub(r"<[^>]+>", " ", html.unescape(path.read_text(encoding="utf-8"))).split())


def test_every_surface_states_the_unit_as_one_machine() -> None:
    """Owner, 2026-12-10: "per machine... per seat isn't feasible".

    Each surface keeps its own phrase; this pins that all of them name the same unit
    and none of them slips back to a per-deployment or per-seat reading. The order
    PDF is checked at its source, which is what the binary is rendered from.
    """
    site = _visible(INDEX)
    card = _visible(PRICING_PAGE)
    terms = _visible(TERMS)
    order = _visible(ORDER_PDF_SOURCE)

    assert MACHINE_DEFINITION in site, "the site's pricing section lost the machine rule"
    assert f"{CURRENCY} {PRICE_PER_DEPLOYMENT:.2f} per machine" in site, "the site's price line lost the unit"
    assert MACHINE_DEFINITION in card, "the pricing card lost the machine rule"
    assert f"{CURRENCY_SYMBOL}{PRICE_PER_DEPLOYMENT} per machine" in terms, "the terms lost the unit"
    assert "Unlimited runs for one machine" in terms
    assert "Install and licence, for one machine" in order, "the order PDF's source lost the unit"
    assert "one licence covers one machine" in order

    for name, text in (("site", site), ("pricing", card), ("terms", terms), ("order PDF source", order)):
        lowered = text.lower()
        assert "per seat" not in lowered and "per-seat" not in lowered, f"{name} says per seat"
        assert "per deployment" not in lowered and "per-deployment" not in lowered, f"{name} says per deployment"
