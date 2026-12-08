"""The buyer copy must state the licensing moments, and no other (2026-11-26).

A licence is a key from the store: activated **once** when it is entered, checked
**again** when a new version is installed, and read from this machine's cache at
every other moment. The product also makes a version check at most once a day that
can be switched off.

These tests hold every buyer document - pages, the PDF source, the order PDF itself
and the user docs - to that truth, and fail on any document that claims licensing
never calls out, that leaves the update check out, or that describes the deleted
signed-file mechanism.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LANDING = REPO_ROOT / "landing"
DOCS = REPO_ROOT / "docs" / "user"

#: Claims that are false once ``src/licensing/activation.py`` exists.
FALSE_CLAIMS = (
    "no vendor call",
    "zero outbound traffic",
    "and to nowhere else",
    "makes no call to a vendor server",
    "no call to a vendor server",
    "no vendor server call",
)

#: The check phrase, in every form a denial uses: noun, plural and verb.
CHECK_WORD = re.compile(r"check(ed|s|ing)?(?![a-z])", re.IGNORECASE)
CHECK_TOPIC = re.compile(r"(update|version)s?(?![a-z])", re.IGNORECASE)

#: Negations and DISABLING verbs. "are never performed", "is disabled", "avoids",
#: "free of" and "switched off" are all denials a positional-before rule missed.
DENIAL_CUES = re.compile(
    r"(?<![a-z])(no|never|not|none|without|free of|zero|disabled|disable|avoids?|avoided|"
    r"omits?|omitted|skips?|suppressed|removed)(?![a-z])",
    re.IGNORECASE,
)
SWITCHED_OFF = re.compile(r"(switched|turned) off(?![a-z])", re.IGNORECASE)

#: Benign shapes that contain a cue word but say the OPPOSITE. Each is here for a
#: reason, and the test below asserts every one still passes:
#:  - "two kinds of call and no others ... a version check": "no others" counts the
#:    KINDS of call; it does not deny the check;
#:  - "the version check sends nothing about you": that is what the check sends,
#:    not whether it happens;
#:  - "can be turned off in settings": the CUSTOMER may switch it off; the product
#:    still checks unless told not to.
BENIGN = (
    "no others",
    "two kinds of call",
    "sends nothing about you",
    "nothing about you is sent",
    "carries nothing about you",
    "can be turned off",
    "turned off in settings",
    "settings turns it off",
    "turn the update check off",
    "if you leave the update check on",
    # The accepted trade: the licence is checked at the next update, and the copy
    # says "not before" to mean "not sooner" - not that checking never happens.
    "next update, not before",
)

#: How far either side of the check phrase a cue counts. A short window, not the
#: whole clause: "no others: ... a version check" is far enough away to be a list,
#: while "checks are never performed" is inside it.
WINDOW_CHARS = 60

SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def denies_a_check(sentence: str) -> bool:
    """True when *sentence* mentions an update/version check and denies one.

    A RULE, not a phrase list. A denial counts when a negation or a disabling verb
    sits within ``WINDOW_CHARS`` on EITHER side of the check phrase - the earlier
    version looked only backwards, so "Update checks are never performed" and "The
    version check is disabled" slipped through. The vocabulary carries the passive
    and disabling forms ("are never performed", "is disabled", "avoids", "free of",
    "switched off") and "checked" as a verb.

    Residual risk: any rule over English has gaps. These are the shapes we know
    about; a reviewer who finds a new one adds it as a test here, and the rule grows
    rather than being re-listed.
    """
    if not CHECK_TOPIC.search(sentence):
        return False
    low = sentence.lower()
    if any(marker in low for marker in BENIGN):
        return False
    match = CHECK_WORD.search(low)
    if match is None:
        return False
    window = low[max(0, match.start() - WINDOW_CHARS) : match.end() + WINDOW_CHARS]
    return bool(DENIAL_CUES.search(window) or SWITCHED_OFF.search(window))


#: The order PDF ships with every purchase, and its source is docs/implementation.
ORDER_PDF = LANDING / "tancat-pro-install-and-licence.pdf"
IMPLEMENTATION = REPO_ROOT / "docs" / "implementation"

#: Documents that must now say the activation call happens.
MUST_SAY = {
    LANDING / "privacy.html": "version check",
    LANDING / "install.html": "version check a day",
    LANDING / "terms.html": "version check at most once a day",
    DOCS / "reference" / "licensing.md": "version check at most once a day",
    DOCS / "getting-started" / "install.md": "version check at most once a day",
    IMPLEMENTATION / "tancat-pro-install-and-licence.html": "one version check a day",
}


def _flat(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def _user_docs() -> list[Path]:
    return sorted(DOCS.rglob("*.md"))


def test_the_signed_file_mechanism_is_gone() -> None:
    """2026-11-26: the key from the store replaced the file we signed."""
    assert (REPO_ROOT / "src" / "licensing" / "activation.py").exists(), "the activation module is missing"
    assert not (REPO_ROOT / "src" / "licensing" / "signed_file.py").exists(), "the signed-file module is still here"
    assert not (REPO_ROOT / "scripts" / "maintenance" / "issue_licence.py").exists(), "the signer is still here"
    source = " ".join(p.read_text(encoding="utf-8", errors="replace") for p in (REPO_ROOT / "src").rglob("*.py"))
    assert "VENDORED_PUBLIC_KEY" not in source, "a vendored trust root survived the deletion"
    assert "ed25519" not in source.lower(), "signature code survived the deletion"


def _pdf_text(path: Path) -> str:
    """The PDF as one line, so a shipped document is scanned like a page."""
    pdfplumber = pytest.importorskip("pdfplumber", reason="pdfplumber is used elsewhere in the suite")
    with pdfplumber.open(str(path)) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    return " ".join(text.split())


def _scanned_documents() -> list[tuple[str, str]]:
    """Every document a buyer can read: pages, the implementation source, the PDFs."""
    docs: list[tuple[str, str]] = []
    for path in sorted(LANDING.glob("*.html")):
        docs.append((path.name, _flat(path)))
    for path in sorted(IMPLEMENTATION.glob("*.html")):
        docs.append((f"docs/implementation/{path.name}", _flat(path)))
    for path in sorted(LANDING.glob("*.pdf")):
        docs.append((path.name, _pdf_text(path)))
    for path in _user_docs():
        docs.append((str(path.relative_to(REPO_ROOT)), _flat(path)))
    return docs


def test_no_document_denies_an_update_check() -> None:
    """Every sentence on every buyer document, through the rule."""
    offenders: dict[str, list[str]] = {}
    for name, text in _scanned_documents():
        bad = [sentence for sentence in SENTENCE_END.split(text) if denies_a_check(sentence)]
        if bad:
            offenders[name] = bad[:3]
    assert offenders == {}, f"document(s) that deny an update check while one exists: {offenders}"


def test_the_denial_rule_catches_the_four_that_slipped_and_three_more() -> None:
    """Proof the rule, not a list. The first four are the review's slipped shapes."""
    denied = [
        "Update checks are never performed.",
        "The version check is disabled.",
        "TanCat avoids any update check.",
        "Updates are never checked.",
        # Three more of the same family, none of them on any list.
        "The product performs no update checks.",
        "TanCat never performs an update check.",
        "Update checking is switched off by the application.",
    ]
    for sentence in denied:
        assert denies_a_check(sentence), sentence


def test_the_denial_rule_still_passes_the_three_known_good_shapes() -> None:
    """Why each passes: the cue word is about something else, or the customer acts."""
    allowed = [
        # "no others" counts the kinds of call, not the check.
        "TanCat makes exactly one automatic call and no others: a version check at most once a day.",
        # This is what the check sends, not whether it happens.
        "The version check sends nothing about you.",
        # The customer may switch it off; the product still checks unless told not to.
        "It can be turned off in settings.",
        "It makes at most one version check a day.",
    ]
    for sentence in allowed:
        assert not denies_a_check(sentence), sentence


def test_no_page_claims_no_outbound_traffic() -> None:
    """Pages, the PDF source and the PDFs themselves - a shipped document counts."""
    offenders: dict[str, list[str]] = {}
    for name, text in _scanned_documents():
        found = [claim for claim in FALSE_CLAIMS if claim in text.lower()]
        if found:
            offenders[name] = found
    assert offenders == {}, f"document(s) still claim no vendor traffic while activation calls out: {offenders}"


def test_the_order_pdf_carries_the_licensing_truth() -> None:
    """The PDF is regenerated from its source; the shipped text must say so too."""
    text = _pdf_text(ORDER_PDF)
    lowered = text.lower()
    assert "activate your licence key" in lowered, "the shipped PDF does not tell the buyer to activate a key"
    assert "only when you install a new version" in lowered, "the shipped PDF does not say when the check happens"
    assert "works offline" in lowered, "the shipped PDF does not say it works offline between checks"
    assert "not before" in lowered, "the shipped PDF does not state the accepted trade"
    assert "one version check a day" in lowered, "the shipped PDF does not state the daily version check"
    assert "signed" not in lowered, "the shipped PDF still describes the deleted signed file"
    assert "installable python packages" in lowered, "the shipped PDF describes update delivery the old way"


def test_each_document_names_the_one_automatic_call() -> None:
    missing = [str(path.relative_to(REPO_ROOT)) for path, phrase in MUST_SAY.items() if phrase not in _flat(path)]
    assert missing == [], f"document(s) that do not mention the one automatic call: {missing}"


def test_every_licensing_document_names_the_key_flow() -> None:
    """A document that discusses licensing says what a licence is, and when it is checked."""
    offenders: dict[str, list[str]] = {}
    for path in LICENSING_DOCUMENTS:
        low = _flat(path).lower()
        missing = [phrase for phrase in (KEY_PHRASE, "activate") if phrase not in low]
        if "licence service" not in low and "offline" not in low:
            missing.append("neither the service nor offline")
        if missing:
            offenders[str(path.relative_to(REPO_ROOT))] = missing
    assert offenders == {}, f"document(s) that do not describe the key flow: {offenders}"


def test_the_privacy_notice_names_the_one_automatic_call() -> None:
    """The version check is the only thing the product asks US for."""
    page = _flat(LANDING / "privacy.html")
    assert "version" in page.lower() and "check" in page.lower(), "the notice does not mention the check"
    assert "sends nothing about you" in page or "carries nothing about you" in page, "the notice does not draw the line"
    assert "Lemon Squeezy" not in page, "the notice still names a merchant as a runtime recipient"


def test_the_install_footer_says_paid_once() -> None:
    page = _flat(LANDING / "install.html")
    assert "paid once" in page
    # t-1495: the price is the one in src/licensing/pricing.py, and this footer must
    # not add a second claim beside it ("one price" style offers live on the card).
    assert "one price" not in page.lower()


def test_the_terms_state_the_two_moments_and_the_version_check() -> None:
    page = _flat(LANDING / "terms.html")
    low = page.lower()
    assert "activate it once" in low, "the terms do not say the key is activated once"
    assert "only when you install a new version" in low, "the terms do not say when the check happens"
    assert "version check at most once a day" in low, "the terms dropped the daily version check"
    assert "licensing never touches the network" not in low, "the terms still claim licensing never calls out"
    assert "next update, not before" in low, "the terms do not state the accepted trade"


# ---------------------------------------------------------------------------
# t-1466: the dead key flow, as a CLASS of words, and every provider name
# ---------------------------------------------------------------------------

#: Words that belong to the deleted signed-file mechanism. A buyer document may
#: contain none of them: they describe a route the product no longer has.
DEAD_KEY_WORDS = (
    "signed licence",
    "signed file",
    "licence.signed.json",
    "public key",
    "ed25519",
    "AITEST_LICENSE_KEY",
    "AITEST_LICENSE_FILE",
    "issue_licence",
)

#: The truth every buyer document must state instead.
KEY_PHRASE = "licence key"


def _buyer_documents() -> list[tuple[str, str]]:
    """Pages, the implementation source, the shipped PDFs and the user docs."""
    return _scanned_documents()


def test_no_buyer_document_teaches_the_deleted_signed_file_flow() -> None:
    offenders: dict[str, list[str]] = {}
    for name, text in _buyer_documents():
        low = text.lower()
        found = [word for word in DEAD_KEY_WORDS if word.lower() in low]
        if found:
            offenders[name] = found
    assert offenders == {}, f"document(s) still teach the deleted signed-file flow: {offenders}"


#: The documents that discuss licensing, and so must describe the real flow.
LICENSING_DOCUMENTS = (
    LANDING / "terms.html",
    LANDING / "privacy.html",
    LANDING / "install.html",
    LANDING / "index.html",
    DOCS / "reference" / "licensing.md",
    DOCS / "getting-started" / "install.md",
    IMPLEMENTATION / "tancat-pro-install-and-licence.html",
)


def test_every_licensing_document_states_the_key() -> None:
    """A page that talks about the licence must say what a licence is."""
    missing = [
        str(path.relative_to(REPO_ROOT)) for path in LICENSING_DOCUMENTS if KEY_PHRASE not in _flat(path).lower()
    ]
    assert missing == [], f"document(s) that do not mention the licence key: {missing}"
    assert KEY_PHRASE in _pdf_text(ORDER_PDF).lower(), "the shipped PDF does not say the licence is a key"


def test_a_planted_signed_file_sentence_is_caught() -> None:
    """Prove the rule on the real document: plant the deleted mechanism, watch it fail.

    The PDF source is the one a buyer follows step by step, so it is where a stale
    instruction does the most damage.
    """
    target = IMPLEMENTATION / "tancat-pro-install-and-licence.html"
    original = target.read_text(encoding="utf-8")
    try:
        target.write_text(
            original.replace(
                "Your licence is a <strong>key issued with your order</strong>.",
                "Your licence arrives as a <strong>signed licence file</strong>.",
                1,
            ),
            encoding="utf-8",
        )
        found = [word for word in DEAD_KEY_WORDS if word.lower() in _flat(target).lower()]
        assert found, "the plant did not land - the test would pass vacuously"
        assert "signed licence" in found
    finally:
        target.write_text(original, encoding="utf-8")


#: The store is signed now (Creem, 2026-12-07, t-1623). A buyer document may name
#: Creem in prose when the same document links creem.io; the link is what makes the
#: name a route a buyer can follow. Any other provider, Creem with no link, or a Creem
#: sentence that claims a guarantee we cannot back still fails. The checkout URL on
#: the pricing page is separately pinned by
#: ``tests/test_landing_price.py::test_the_checkout_url_is_https_and_at_the_store``.
PROVIDER_NAMES = ("lemon squeezy", "lemonsqueezy", "paddle", "polar", "creem", "fastspring", "gumroad", "stripe")

#: The only provider that may be named in prose, and the host that must be linked.
PROVIDER_HOSTS = {"creem": re.compile(r"https?://(?:www\.)?creem\.io\b", re.IGNORECASE)}

#: Things we cannot promise on Creem's behalf. "Handles payment, tax and refunds"
#: is allowed; "guarantees" is not.
UNBACKED_PROVIDER_CLAIM = re.compile(
    r"\b(guarantee|guarantees|guaranteed|promise|promises|will always|ensures?)\b",
    re.IGNORECASE,
)


def _provider_problems(text: str) -> list[str]:
    """Problems with a buyer document's provider prose, with URLs removed first."""
    prose = re.sub(r"https?://\S+", "", text).lower()
    names = [provider for provider in PROVIDER_NAMES if provider in prose]
    problems: list[str] = []
    if "creem" in names and not PROVIDER_HOSTS["creem"].search(text):
        problems.append("creem is named without a creem.io link")
    for sentence in SENTENCE_END.split(prose):
        low = sentence.lower()
        for provider in names:
            if provider not in low:
                continue
            if provider != "creem":
                problems.append(f"{provider} is not the signed provider")
            elif UNBACKED_PROVIDER_CLAIM.search(low):
                problems.append("creem carries a claim we cannot back")
    return sorted(set(problems))


#: Copy in the product that a buyer can read: string literals, not docstrings.
def _product_copy_strings() -> list[tuple[str, str]]:
    import ast

    found: list[tuple[str, str]] = []
    for path in sorted((REPO_ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                found.append((path.relative_to(REPO_ROOT).as_posix(), node.value))
    return found


def test_no_buyer_document_names_an_unbacked_provider() -> None:
    """Name Creem only with a creem.io link, and never with a guarantee claim.

    The name is allowed now because the store exists. The rule still protects the
    buyer from an unsigned provider, a name with no route to follow, and a promise
    made on Creem's behalf that we cannot back.
    """
    offenders: dict[str, list[str]] = {}
    for name, text in _buyer_documents():
        problems = _provider_problems(text)
        if problems:
            offenders[name] = problems
    assert offenders == {}, f"document(s) with unbacked provider prose: {offenders}"


def test_a_linked_creem_sentence_is_allowed() -> None:
    assert _provider_problems("Payments are handled by Creem, our merchant of record. See https://creem.io.") == []


def test_creem_without_a_link_is_caught() -> None:
    assert _provider_problems("Payments are handled by Creem, our merchant of record.")


def test_creem_with_a_claim_we_cannot_back_is_caught() -> None:
    assert _provider_problems("Creem guarantees every refund. https://creem.io")


def test_an_unsigned_provider_with_a_link_is_still_caught() -> None:
    assert _provider_problems("Polar handles payments. https://polar.sh")


@pytest.mark.parametrize(
    "page,phrases",
    [
        (
            "terms.html",
            ("Creem", "seller of record", "payment, tax and refunds", "under its own terms", "https://creem.io"),
        ),
        (
            "privacy.html",
            (
                "Creem",
                "payment is processed by",
                "merchant of record",
                "card details never reach us",
                "https://creem.io",
            ),
        ),
        (
            "trust.html",
            ("Who handles what", "Creem", "payment, tax and refunds", "https://creem.io"),
        ),
        (
            "pricing.html",
            ("Payments and tax are handled by", "Creem", "our merchant of record", "https://creem.io"),
        ),
    ],
)
def test_the_signed_store_is_named_on_each_page(page: str, phrases: tuple[str, ...]) -> None:
    text = _flat(LANDING / page)
    missing = [phrase for phrase in phrases if phrase not in text]
    assert missing == [], f"{page} is missing the signed-store wording: {missing}"


def test_no_product_copy_names_a_provider() -> None:
    """The same rule over what the CLI and the UI print (docstrings excluded)."""
    offenders: dict[str, list[str]] = {}
    for path, value in _product_copy_strings():
        low = value.lower()
        found = [provider for provider in PROVIDER_NAMES if provider in low]
        if found:
            offenders[path] = found
    assert offenders == {}, f"product copy names a provider that is not signed: {offenders}"


def test_a_planted_provider_name_is_caught() -> None:
    """Two plants: 'Polar' in privacy.html, 'Creem' in an install-page string."""
    privacy = LANDING / "privacy.html"
    install = LANDING / "install.html"
    original_privacy = privacy.read_text(encoding="utf-8")
    original_install = install.read_text(encoding="utf-8")
    try:
        privacy.write_text(
            original_privacy.replace("our host (GitHub Pages)", "Polar (our store)", 1), encoding="utf-8"
        )
        install.write_text(
            original_install.replace("Install and add your licence", "Creem checkout", 1), encoding="utf-8"
        )

        page_offenders = [
            provider
            for provider in PROVIDER_NAMES
            if provider in _flat(privacy).lower() or provider in _flat(install).lower()
        ]
        assert "polar" in page_offenders, "the privacy plant did not land"
        assert "creem" in page_offenders, "the install plant did not land"
    finally:
        privacy.write_text(original_privacy, encoding="utf-8")
        install.write_text(original_install, encoding="utf-8")
