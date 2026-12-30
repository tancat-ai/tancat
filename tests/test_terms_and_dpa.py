"""The terms say what the market says and what is true; the DPA exists (j-0301).

Each assertion here is a sentence the owner settled on 2026-11-12, or the
guardrail around it:

- the free-tier limits are **not** described as switchable (no comparator writes
  that, and it advertises that the paid tier is optional);
- updates are **installable packages** with no runtime call - "delivered as files
  on Lemon Squeezy" was true of an older build and is now false;
- the signed store (Creem) is named **once**, in the payment clause, linked, as
  merchant of record and seller of record; no other provider is named;
- support is the company's, answered by the developer;
- the perpetual licence is stated as a feature: nothing switches off;
- the business/consumer sentence is present;
- ``landing/dpa.html`` exists, says we are not a processor of test data, and names
  the providers.

The refund window, the price, the liability cap and the governing law are pinned
only to stop an edit to this page from moving them by accident.
"""

from __future__ import annotations

import re
from html import unescape
from pathlib import Path

from src.licensing.pricing import CURRENCY_SYMBOL, PRICE_PER_DEPLOYMENT

ROOT = Path(__file__).resolve().parent.parent
LANDING = ROOT / "landing"
TERMS = LANDING / "terms.html"
PRIVACY = LANDING / "privacy.html"
DPA = LANDING / "dpa.html"


def _text(path: Path) -> str:
    """The page as one line, entities decoded - what a buyer reads."""
    return " ".join(unescape(path.read_text(encoding="utf-8")).split())


def test_the_terms_do_not_advertise_that_the_limits_can_be_switched_off() -> None:
    page = _text(TERMS).lower()
    assert "nudge, not a lock" not in page, "the sentence that advertises a turned-off limit is back"
    assert "can turn them off" not in page, "the terms say the paid tier is optional again"
    assert "enforced locally" not in page, "the terms describe the local enforcement again"
    # The rule that follows it stays.
    assert "do not reset a limit to avoid paying" in page, "the rule against resetting a limit was lost"


def test_the_updates_clause_describes_installable_packages_and_no_runtime_call() -> None:
    page = _text(TERMS)
    assert "installable Python packages" in page, "the updates clause does not say how updates arrive"
    assert "upgrade the way you upgrade any Python tool" in page, "the clause does not say how a customer upgrades"
    assert "delivered as files" not in page, "the clause still describes the old file delivery"
    # 2026-11-26: the licence key is activated once and checked once per update. The
    # clause must say both, and the version check, and must not claim licensing is
    # offline-only (it is offline *between* those moments).
    assert "activate it once" in page.lower(), "the clause does not say the key is activated once"
    assert "only when you install a new version" in page.lower(), "the clause does not say when it is checked"
    assert "version check at most once a day" in page, "the clause does not state the daily version check"
    assert "licensing never touches the network" not in page.lower(), "the clause claims licensing never calls out"
    assert "next update, not before" in page.lower(), "the clause does not state the accepted trade"
    assert "choose when to install" in page, "the clause does not say the buyer chooses when to install"


#: The store signed on 2026-12-07, so Creem may be named. Every other provider
#: still promises a route that does not exist.
SIGNED_PROVIDER = "Creem"
SIGNED_PROVIDER_HOST = re.compile(r"https?://(?:www\.)?creem\.io\b", re.IGNORECASE)
UNSIGNED_PROVIDERS = ("Lemon Squeezy", "Paddle", "Polar", "Stripe", "Gumroad", "FastSpring")
UNBACKED_PROVIDER_CLAIM = re.compile(
    r"\b(guarantee|guarantees|guaranteed|promise|promises|will always|ensures?)\b",
    re.IGNORECASE,
)


def _provider_offenders(text: str) -> list[str]:
    """Problems with a provider name: unsigned, unlinked, or an unbacked promise."""
    prose = re.sub(r"https?://\S+", "", text)
    low = prose.lower()
    problems = [provider for provider in UNSIGNED_PROVIDERS if provider.lower() in low]
    if "creem" in low:
        if not SIGNED_PROVIDER_HOST.search(text):
            problems.append("Creem is named without a creem.io link")
        for sentence in re.split(r"(?<=[.!?])\s+", prose):
            if "creem" in sentence.lower() and UNBACKED_PROVIDER_CLAIM.search(sentence):
                problems.append("Creem carries a claim we cannot back")
    return sorted(set(problems))


def test_the_merchant_of_record_is_named_by_role_and_signed_provider() -> None:
    """The role wording stays; any company named must be Creem, linked, with no promise.

    The store is signed now, so the old blanket ban would be a false failure. The
    rule still refuses an unsigned provider, Creem without a creem.io link, and a
    Creem sentence that guarantees something we cannot back.
    """
    raw = TERMS.read_text(encoding="utf-8")
    payment = _text(TERMS).split("Payment and refunds", 1)[1].split("Ending the licence", 1)[0]
    assert "merchant of record" in payment, "the payment clause does not name the merchant of record"
    assert "seller of record" in payment, "the payment clause does not say who sells the transaction"
    assert _provider_offenders(raw) == [], f"the terms name a provider without a link: {_provider_offenders(raw)}"


def test_an_unsigned_provider_in_the_terms_is_refused() -> None:
    sample = _text(TERMS).replace(SIGNED_PROVIDER, "Polar")
    problems = _provider_offenders(sample)
    assert "Polar" in problems, problems


def test_creem_without_a_link_in_the_terms_is_refused() -> None:
    sample = re.sub(r"https?://(?:www\.)?creem\.io", "https://example.com", _text(TERMS))
    assert any("without a creem.io link" in problem for problem in _provider_offenders(sample))


def test_a_creem_guarantee_in_the_terms_is_refused() -> None:
    sample = _text(TERMS).replace("handles payment", "guarantees payment")
    assert any("claim we cannot back" in problem for problem in _provider_offenders(sample))


def test_the_company_provides_support_and_the_developer_answers_it() -> None:
    page = _text(TERMS)
    assert "Support is provided by Cat Tan Operations Ltd" in page, "support is not the company's"
    assert "the developer who builds TanCat answers it" in page, "the developer's part is gone"
    assert "within two working days" in page, "the two-working-day aim was lost"


def test_the_perpetual_licence_is_stated_as_a_feature() -> None:
    page = _text(TERMS)
    assert "nothing switches off if we stop trading" in page, "the perpetual licence is not stated as a feature"
    assert "the version you hold keeps running" in page, "the sentence does not say what keeps running"


def test_the_terms_state_who_buys_and_keep_consumer_rights() -> None:
    page = _text(TERMS)
    assert "sold to businesses" in page, "the terms do not say who the sale is for"
    assert "if you buy as a consumer" in page.lower(), "there is no consumer sentence"
    assert "do not remove" in page.lower() and "consumer" in page.lower(), "statutory rights are not preserved"


def test_the_dpa_is_linked_from_both_legal_pages() -> None:
    for page, name in ((TERMS, "terms"), (PRIVACY, "privacy")):
        html = page.read_text(encoding="utf-8")
        assert 'href="dpa.html"' in html, f"{name}.html does not link the data processing statement"


def test_the_page_title_matches_what_it_says() -> None:
    """It says we are not a processor, so it must not be titled an "agreement"."""
    html = DPA.read_text(encoding="utf-8")
    assert "<h1>Data processing statement</h1>" in html, "the page title no longer matches its content"
    assert "data processing agreement" not in html.lower(), "the page calls itself an agreement again"


def test_the_dpa_states_our_role_and_the_only_personal_data_we_handle() -> None:
    page = _text(DPA)
    assert "you are the controller and we are not a processor" in page, "the roles are not stated"
    assert "runs on your own machine and we never receive that data" in page, "the reason for the role is missing"
    assert "our licence service when you activate a key or install an update" in page
    assert "the optional daily version check" in page
    assert "name, email address and licence details" in page, "the purchase record is not listed"
    assert "content of an email you send us" in page, "the support email is not listed"
    assert "no telemetry" in page, "the page does not rule out telemetry"


def test_the_dpa_names_the_providers_and_where_they_sit() -> None:
    page = _text(DPA)
    assert "merchant of record" in page, "the DPA does not name the merchant of record"
    assert "Zoho" in page, "the email provider is not named"
    assert "EU data centre" in page, "the email provider's data centre is not stated"
    assert "GitHub Pages" in page, "the site host is not named"


def test_the_dpa_keeps_the_retention_and_the_contact_the_privacy_notice_gives() -> None:
    page = _text(DPA)
    assert "six years" in page, "the tax retention period differs from the privacy notice"
    assert "24 months" in page, "the support retention period differs from the privacy notice"
    assert "hello@tancat.dev" in page, "the DPA gives no contact"
    assert "ico.org.uk" in page, "the DPA does not mention the regulator"


# The four guardrails the brief said not to move, one test each. Four tests, not
# one: a single function stops at its first failure, so a stale price assert hid
# the law and the licence behind it (t-1414).


def test_the_price_is_the_settled_one() -> None:
    # Symbol and number come from src/licensing/pricing.py. A literal "$399" was
    # the bug: the store moved to pounds and this pin went stale.
    assert f"{CURRENCY_SYMBOL}{PRICE_PER_DEPLOYMENT} per machine" in _text(TERMS), "the price moved"


def test_the_refund_window_is_thirty_days() -> None:
    assert "within 30 days of purchase" in _text(TERMS), "the refund window moved"


def test_the_governing_law_is_england_and_wales() -> None:
    assert "law of England and Wales" in _text(TERMS), "the governing law moved"


def test_the_liability_cap_is_twelve_months_of_fees() -> None:
    assert "12 months before the claim" in _text(TERMS), "the liability cap moved"


def test_the_licence_is_the_business_source_licence() -> None:
    assert "Business Source License 1.1" in _text(TERMS), "the licence changed"


# --- the update truth, as a rule over every page (t-1416) --------------------

#: Every page a buyer can read. A glob, not a list: the reviewer defeated a fixed
#: list by putting the old sentence on a fifth page.
PAGE_GLOBS = (
    (LANDING, "*.html"),
    (ROOT / "docs" / "user", "**/*.md"),
)

#: A sentence speaks of updates if it carries one of these forms. "Last updated" is
#: a date stamp, not a delivery claim, so it is excluded.
UPDATE_WORD = re.compile(r"\bupdates?\b|\bupdating\b|(?<!last )\bupdated\b", re.IGNORECASE)

#: The one delivery the owner settled. A sentence carrying it is the settled claim.
SETTLED_DELIVERY = "released as installable Python packages"

#: How an update could be described as reaching a buyer. This is a RULE, not the old
#: phrasing: the reviewer defeated a phrase list twice, so the test asks what an
#: update sentence says rather than whether it contains one known string.
DELIVERY_WORDS = (
    "download",
    "downloads",
    "downloaded",
    "downloading",
    "deliver",
    "delivers",
    "delivered",
    "delivery",
    "arrive",
    "arrives",
    "arrived",
    "arriving",
    "file",
    "files",
    "store",
    "stores",
    "shop",
    "shops",
    "send",
    "sends",
    "sent",
    # "we email you the update" is the same claim as "we send it to you": an early
    # version of this list had only "emailed"/"emails" and my own attack walked past
    # it (t-1416).
    "email",
    "emails",
    "emailed",
    "post",
    "posted",
    "courier",
)

#: Where a buyer could be told to go and fetch one.
STORE_NAMES = ("lemon squeezy", "lemonsqueezy", "app store", "play store")

#: An HTML tag that ends a block. Without this, whole tables flatten into one
#: "sentence" and every block-level word lands in it.
BLOCK_END = re.compile(
    r"</(?:p|li|tr|td|th|h[1-6]|div|section|footer|title)>|<br\s*/?>",
    re.IGNORECASE,
)


def buyer_pages() -> list[Path]:
    """Every page a buyer can read, from the two globs."""
    found: set[Path] = set()
    for base, pattern in PAGE_GLOBS:
        found.update(path for path in base.glob(pattern) if path.is_file())
    return sorted(found)


def _blocks(path: Path) -> list[str]:
    """The page as block-level text: tags removed, entities decoded, blocks split."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".html":
        raw = BLOCK_END.sub("\n", raw)
    raw = re.sub(r"<[^>]+>", " ", raw)
    text = unescape(raw)
    blocks = [" ".join(chunk.split()) for chunk in text.split("\n")]
    return [block for block in blocks if block]


def _sentences(path: Path) -> list[str]:
    sentences: list[str] = []
    for block in _blocks(path):
        sentences.extend(part.strip() for part in re.split(r"(?<=[.!?])\s+", block) if part.strip())
    return sentences


def _is_version_check_sentence(sentence: str) -> bool:
    """Sentences about the version check or the licence check are not DELIVERY claims."""
    low = sentence.lower()
    return "version check" in low or "licence service" in low or "licence key" in low or "not before" in low


def _delivery_hits(sentence: str) -> list[str]:
    low = sentence.lower()
    hits = [word.strip() for word in DELIVERY_WORDS if re.search(rf"\b{re.escape(word.strip())}\b", low)]
    hits.extend(name for name in STORE_NAMES if name in low)
    return sorted(set(hits))


def test_no_update_sentence_delivers_an_update_any_other_way() -> None:
    """Ask what each update sentence says, on every page, not a phrase list."""
    pages = buyer_pages()
    assert len(pages) >= 15, f"the page globs found only {len(pages)} pages - the scan is not seeing the site"

    problems: list[str] = []
    seen = 0
    for path in pages:
        for sentence in _sentences(path):
            if not UPDATE_WORD.search(sentence):
                continue
            if _is_version_check_sentence(sentence):
                continue  # speaking of the version check is not claiming a delivery channel
            seen += 1
            if SETTLED_DELIVERY.lower() in sentence.lower():
                continue  # this IS the settled claim
            hits = _delivery_hits(sentence)
            if hits:
                problems.append(
                    f"{path.relative_to(ROOT)}: update sentence claims delivery by {hits}: {sentence[:180]!r}"
                )

    assert seen >= 20, f"only {seen} update sentences scanned - the sentence splitter is not working"
    assert problems == [], (
        "a page describes update delivery in words the terms do not use:" + "\n" + "  " + ("\n" + "  ").join(problems)
    )


def test_every_page_that_speaks_of_updates_states_the_settled_delivery() -> None:
    """Derived from the text: a new page that mentions updates inherits the rule."""
    problems = [
        f"{path.relative_to(ROOT)}: speaks of updates but does not carry {SETTLED_DELIVERY!r}"
        for path in buyer_pages()
        if (
            any(
                UPDATE_WORD.search(sentence) and not _is_version_check_sentence(sentence)
                for sentence in _sentences(path)
            )
            and SETTLED_DELIVERY not in _text(path)
        )
    ]
    assert problems == [], (
        "a page speaks of updates without stating how they arrive:" + "\n" + "  " + ("\n" + "  ".join(problems))
    )


def test_every_page_that_states_the_delivery_also_rules_out_both_shortcuts() -> None:
    """The settled sentence is followed by its guarantees; they cannot be dropped."""
    problems: list[str] = []
    for path in buyer_pages():
        page = _text(path)
        if SETTLED_DELIVERY not in page:
            continue
        # 2026-11-26: the guarantees are "activated once", "checked when you install
        # an update" and "a version check at most once a day". A page that leaves
        # either out is the false one.
        low = page.lower()
        if "activate" not in low or "licence key" not in low:
            problems.append(f"{path.relative_to(ROOT)}: states the delivery but not the licence key")
        if "version check" not in low:
            problems.append(f"{path.relative_to(ROOT)}: states the delivery but not the daily version check")
        if "automatic" not in page.lower():
            problems.append(f"{path.relative_to(ROOT)}: states the delivery but not the automatic-call policy")
    assert problems == [], (
        "a page leaves the product's update behaviour open:" + "\n" + "  " + ("\n" + "  ".join(problems))
    )
