"""Pure code-string transformation helpers extracted from TestOrchestrator.

Orchestrates normalization by delegating to specialised sub-modules:
- :mod:`src.llm_reasoning_filter` — detects and strips LLM reasoning text
- :mod:`src.code_normalizer` — deterministic normalization transforms
"""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial

from .assertion_alignment import alignment_decision
from .code_normalizer import (
    convert_standalone_placeholders,
    dedent_indented_test_blocks,
    deduplicate_skip_calls,
    ensure_test_navigation,
    fix_indentation,
    fix_module_scope_indentation,
    normalize_whitespace,
    replace_bare_ellipsis,
    replace_remaining_placeholders,
    strip_pages_needed_block,
)
from .llm_reasoning_filter import strip_llm_reasoning

logger = logging.getLogger(__name__)

# A raw ``page.goto(...)`` / ``self.page.goto(...)`` call. The argument list is
# read with a paren scanner, not a regex: a nested call of any depth is still
# routed to the tracker (it just cannot name the expected page - see below).
_GOTO_START_RE = re.compile(r"(?<![\w.])(?:self\.)?page\.goto\(")

# The keywords the tracker's navigate() accepts. Anything else a model passes to
# page.goto (...) -> timeout=5000, wait_until="load") would be a TypeError at run
# time, so it is dropped rather than forwarded.
_TRACKER_NAVIGATE_KEYWORDS = frozenset({"url", "label", "expected_page"})


def _split_top_level_arguments(args: str) -> list[str]:
    """Split a call's argument text at top-level commas (quote and bracket aware)."""
    parts: list[str] = []
    depth = 0
    quote = ""
    current: list[str] = []
    for char in args:
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _keyword_name(argument: str) -> str:
    """Return the keyword name of ``name=value``, or "" for a positional argument."""
    head, sep, _ = argument.partition("=")
    if not sep or not head.strip().isidentifier():
        return ""
    return head.strip()


def _goto_arguments_for_tracker(args: str) -> str:
    """Return the argument list a raw ``page.goto(...)`` becomes for the tracker.

    - keywords the tracker cannot accept are dropped (``timeout=``,
      ``wait_until=``, ...): forwarding them is a TypeError at run time.
    - the expected page is named when the address is simple - a literal, a name,
      or ``url=<literal/name>`` - so a redirect elsewhere fails honestly.
    - a computed address (a call of any depth) is kept and NOT judged: splitting
      it to find the address would guess, and a wrong check is worse than none.
    - an argument list the tracker cannot express is still routed, so the step
      keeps its navigation evidence.
    """
    arguments = _split_top_level_arguments(args)
    kept: list[str] = []
    expected = ""
    for index, argument in enumerate(arguments):
        keyword = _keyword_name(argument)
        if keyword and keyword not in _TRACKER_NAVIGATE_KEYWORDS:
            continue
        kept.append(argument)
        if index != 0:
            continue
        value = argument.partition("=")[2].strip() if keyword else argument
        if not value:
            continue
        if keyword == "expected_page":
            expected = value  # already named by the caller
        elif keyword in ("", "url") and not re.search(r"[()]", value):
            expected = value
    if not kept:
        return ""
    if expected and not any(_keyword_name(item) == "expected_page" for item in kept):
        kept.append(f"expected_page={expected}")
    return ", ".join(kept)


def _matching_paren(code: str, open_index: int) -> int | None:
    """Return the index of the ``)`` matching the ``(`` at *open_index*."""
    depth = 0
    quote = ""
    index = open_index
    while index < len(code):
        char = code[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _rewrite_raw_gotos(code: str) -> str:
    """Rewrite every raw ``page.goto(...)`` call to the tracker.

    A paren scanner, not a regex: a nested call of any depth keeps its evidence
    (t-1049 review, item 2). An argument list the tracker cannot express is
    rewritten only if it has one, so nothing is ever left half-replaced.
    """
    pieces: list[str] = []
    position = 0
    while True:
        match = _GOTO_START_RE.search(code, position)
        if match is None:
            pieces.append(code[position:])
            break
        open_index = match.end() - 1
        close_index = _matching_paren(code, open_index)
        if close_index is None:
            pieces.append(code[position:])
            break
        arguments = _goto_arguments_for_tracker(code[open_index + 1 : close_index])
        if not arguments:
            # Nothing the tracker can express (every argument was a keyword it
            # does not take). Keep the call verbatim and keep scanning, so one
            # odd line cannot stop the rest of the file being rewritten.
            pieces.append(code[position : close_index + 1])
            position = close_index + 1
            continue
        pieces.append(code[position : match.start()])
        pieces.append(f"evidence_tracker.navigate({arguments})")
        position = close_index + 1
    return "".join(pieces)


def normalise_generated_code(code: str, consent_mode: str = "auto-dismiss", target_url: str = "") -> str:
    """Apply small deterministic fixes to common skeleton-generation mistakes.

    ``consent_mode`` is ``"auto-dismiss"`` (default) or ``"leave-as-is"``.
    Auto-dismiss injects consent dismissal after unrewritten bare page.goto
    calls; leave-as-is records the mode in the test module for the conftest's
    EvidenceTracker so navigation and clicks leave consent banners alone.
    """
    from src.browser_utils import CONSENT_MODE_AUTO_DISMISS, normalize_consent_mode

    mode = normalize_consent_mode(consent_mode)
    fixed_code = code

    # Sanitise test function names: replace dots and other invalid characters with underscores.
    # LLMs sometimes generate names like 'def test_TC01.02_click_dress(...)' where dots
    # are taken from criterion IDs (TC01.02) and produce 'invalid decimal literal' syntax errors.
    fixed_code = re.sub(
        r"(def\s+test_)([A-Za-z_][A-Za-z0-9_.]*)",
        lambda m: m.group(1) + m.group(2).replace(".", "_"),
        fixed_code,
    )

    # Normalise test function names to include their condition_ref number.
    # LLMs generate inconsistent names: 'test_view_cart_link_shows_cart_table' vs 'test_tc01_05'.
    # This ensures every test function name starts with the numbered ref from its decorator.
    fixed_code = _normalize_test_function_names(fixed_code)

    # First: normalize whitespace (tabs → spaces, \r\n → \n) to ensure consistent
    # indentation before any other transforms are applied.
    fixed_code = normalize_whitespace(fixed_code)

    # Second: strip LLM reasoning text that may have leaked into the code block
    fixed_code = strip_llm_reasoning(fixed_code)

    # Convert standalone placeholder lines and unwrap evidence_tracker-wrapped placeholders.
    fixed_code = convert_standalone_placeholders(fixed_code)

    # Strip stray module-level executable statements (LLM leaks).
    # LLMs sometimes emit bare calls like ``home_page.click('Categories')`` or
    # ``evidence_tracker.assert_visible('h2')`` OUTSIDE any test function.
    # They reference fixtures that don't exist at module scope and crash pytest
    # at COLLECTION time — before any test runs. Imports, constants, decorators
    # and def/class blocks are preserved.
    fixed_code = _strip_module_level_statements(fixed_code)

    # Clean up malformed decorators if the LLM added spaces
    fixed_code = re.sub(r"@\s*pytest\s*\.\s*mark\s*\.\s*evidence", "@pytest.mark.evidence", fixed_code)

    # Always inject pytest at module level when the code uses any pytest constructs.
    if "pytest.skip(" in fixed_code or "pytest.mark." in fixed_code:
        fixed_code = inject_import(fixed_code, "import pytest")
    if re.search(r"\bPage\b", fixed_code) or "expect(" in fixed_code:
        fixed_code = inject_import(fixed_code, "from playwright.sync_api import Page, expect")

    # The tool ships an `evidence_tracker` fixture for generated tests.
    # Some LLMs hallucinate a non-existent `evidence_launcher` fixture name.
    fixed_code = re.sub(r"\bevidence_launcher\b", "evidence_tracker", fixed_code)
    fixed_code = _ensure_evidence_tracker_fixture(fixed_code)

    # Ensure evidence_tracker is used for common methods even if LLM forgot.
    # t-1049: the goto states the page it expects, so a redirect elsewhere fails
    # honestly instead of passing quietly. The keyword is only added when the
    # address is simple; a computed address is still routed, just not judged.
    fixed_code = _rewrite_raw_gotos(fixed_code)

    # Some models hallucinate a slash between `pytest.mark` and the marker name.
    fixed_code = re.sub(r"(?m)^\s*@pytest\.mark\s*/\s*([A-Za-z_][A-Za-z0-9_]*)", r"@pytest.mark.\1", fixed_code)

    # Some models hallucinate special constructor names (e.g. `__larry`)
    fixed_code = re.sub(
        r"(?m)(^\s*)def\s+__larry\s*\(\s*self\s*,\s*page\s*:\s*Page\s*\)\s*:\s*$",
        r"\1def __init__(self, page: Page) -> None:",
        fixed_code,
    )

    # Some models emit invalid keyword arguments when instantiating page objects.
    fixed_code = re.sub(
        r"(\b[A-Za-z_][A-Za-z0-9_]*Page)\(\s*project\s*=\s*page\s*\)",
        r"\1(page)",
        fixed_code,
    )

    # Guardrail: strip invalid decorator assignment lines
    fixed_code = re.sub(r"(?m)^\s*@pytest\.mark\w*\s*=\s*.*\n?", "", fixed_code)

    fixed_code = re.sub(r"(def __init__\(self,\s*page:\s*)([A-Za-z_][A-Za-z0-9_]*)", r"\1Page", fixed_code)
    fixed_code = re.sub(r"(def test_[A-Za-z0-9_]*\(page:\s*)([A-Za-z_][A-Za-z0-9_]*)", r"\1Page", fixed_code)
    fixed_code = re.sub(r"(?<=:\s)(?:Plan|Payable|Note)\b", "Page", fixed_code)
    fixed_code = re.sub(r"(?<=->\s)(?:Plan|Payable|Note)\b", "Page", fixed_code)

    if mode == CONSENT_MODE_AUTO_DISMISS:
        fixed_code = _inject_consent_helper(fixed_code)
    else:
        fixed_code = _inject_consent_mode_constant(fixed_code, mode)

    fixed_code = rewrite_page_references_in_class_methods(fixed_code)

    # Hallucination guard: record_condition(...) -> strip
    fixed_code = re.sub(r"(?m)^\s*evidence_tracker\.record_condition\(.*?\)\s*$", "", fixed_code)

    # Fix misplaced closing parenthesis in evidence_tracker method calls.
    fixed_code = re.sub(
        r"(evidence_tracker\.\w+\([^)]*)\)'\)(\s*,\s*\w+=)",
        r"\1)'\2",
        fixed_code,
    )

    # Ensure every test starts with a navigation if none present.
    fixed_code = ensure_test_navigation(fixed_code, target_url=target_url or None)

    # Dedent module-level constructs that the LLM accidentally indented
    fixed_code = fix_module_scope_indentation(fixed_code)

    # Safety net: replace any remaining unresolved placeholders with pytest.skip()
    fixed_code = replace_remaining_placeholders(fixed_code)
    fixed_code = strip_pages_needed_block(fixed_code)

    # Some models indent entire top-level test blocks after helper functions
    fixed_code = dedent_indented_test_blocks(fixed_code)

    # Fix inconsistent indentation inside test functions and class methods
    fixed_code = fix_indentation(fixed_code)

    # Deduplicate consecutive pytest.skip() calls in the same test block
    fixed_code = deduplicate_skip_calls(fixed_code)

    # Replace bare `...` (ellipsis) in test functions with pytest.skip()
    fixed_code = replace_bare_ellipsis(fixed_code)

    # FINAL safety net: run fix_indentation one more time after all transformations
    # This catches any indentation issues introduced by later steps
    fixed_code = fix_indentation(fixed_code)

    return fixed_code


# B-020: Map assertion types to evidence_tracker method names.
_ASSERTION_TO_ET_METHOD: dict[str, str] = {
    "toBeVisible": "assert_visible",
    "toHaveText": "assert_text",
    "toContainText": "assert_text_contains",
    "toBeDisabled": "assert_disabled",
    "toBeEnabled": "assert_enabled",
    "toBeChecked": "assert_checked",
    "toBeEmpty": "assert_empty",
    "toHaveValue": "assert_value",
    "toHaveCount": "assert_count",
    "toHaveClass": "assert_visible",  # no dedicated method yet, fall back
    "toHaveAttribute": "assert_attribute",  # B-069: read attribute, not visibility
    "toBeHidden": "assert_hidden",  # polarity: "popup closed" / "item removed"
}


# B-069 part b — attribute predicates and page-level count assertions.
# A green test must have actually checked the condition: "href does not
# contain TBD" checked by assert_visible() is a false green; the emitted
# check must read the attribute and test the predicate in the description.

#: Placeholder tokens that must never appear in a "live" attribute value.
_PLACEHOLDER_FORBIDDEN: tuple[str, ...] = ("tbd", "your_", "lorem", "placeholder", "todo")

#: Words that cannot be the forbidden word of a "no <word> in ..." check.
_NOT_FORBIDDEN_WORDS: frozenset[str] = frozenset({"longer", "more", "less", "horizontal", "visible", "broken", "long"})

#: Element-kind vocabulary for page-level count checks (singular key →
#: (css selector, attribute to inspect — None means text content)).
_COUNT_ELEMENT_KINDS: dict[str, tuple[str, str | None]] = {
    "link": ("a", "href"),
    "image": ("img", "alt"),
    "button": ("button", None),
    "heading": ("h1, h2, h3, h4, h5, h6", None),
}


@dataclass(frozen=True)
class CountAssertion:
    """A page-level assertion that needs no element resolution (B-069 part b).

    "no TBD in links" → no ``<a>`` href may contain "tbd".
    "all images have alt" → every ``<img>`` has a non-empty alt.
    "all anchor links valid" → every ``<a>`` href is non-empty and not a
    placeholder.

    B-088: ``tokens`` carries a multi-token forbidden set ("no link, button or
    heading anywhere contains placeholder text"), and ``also_text`` widens a
    single-attribute scan to the element's text too ("in no href and in no
    visible copy").
    """

    method: str  # "assert_no_forbidden" or "assert_attribute_all"
    selector: str  # CSS selector for the element class
    argument: str  # forbidden word (no_forbidden) or attribute name (attribute_all)
    attribute: str | None = None  # attribute to inspect (None = text content)
    forbidden: tuple[str, ...] = ()  # additional placeholder substrings to reject
    must_be_url: bool = False
    tokens: tuple[str, ...] = ()  # B-088: multi-token forbidden set
    also_text: bool = False  # B-088: inspect text in addition to the attribute


#: Words that ask for a non-http scheme, so ``must_be_url`` must not apply.
#: B-087: a criterion naming a ``mailto:`` link failed a correct page because
#: the emitter asserted http(s).
_SCHEME_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("mailto",), "mailto:"),
    (("tel:", "telephone link", "phone link"), "tel:"),
)


def attribute_scheme(description: str) -> str | None:
    """Return the URL scheme a criterion names (``mailto:``/``tel:``), else None.

    B-087: when a criterion asks for a specific scheme, the predicate is
    "starts with that scheme", not "is an http(s) URL".
    """
    lowered = description.lower()
    for keywords, scheme in _SCHEME_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return scheme
    return None


def _normalised_text(value: object) -> str:
    """Lower-case, whitespace-collapsed text with a trailing full stop removed."""
    return " ".join(str(value or "").lower().split()).rstrip(".")


#: Shapes that mark a string as data a field could hold - a number, a count, a
#: currency, a date, an email, a phone or an id - rather than a requirement
#: sentence. A sentence fails all of them; a value matches one.
_DATA_SHAPES: tuple[re.Pattern[str], ...] = (
    re.compile(r"^[-+]?\d+(?:[.,]\d+)?$"),  # number / count
    re.compile(r"^[$\u20ac\u00a3\u00a5]\s?[-+]?\d[\d, ]*(?:\.\d+)?$"),  # currency
    re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ].*)?$"),  # ISO date
    re.compile(r"^\d{1,2}[/.]\d{1,2}[/.]\d{2,4}$"),  # day-first date
    re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]+$"),  # email
    re.compile(r"^\+?[\d ()\-.]{7,}$"),  # phone
    re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*\d[A-Za-z0-9_\-]*$"),  # id-like (has a digit)
)
_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
_DATE_WORDS = re.compile(
    rf"^(?:\d{{1,2}}\s+{_MONTHS}(?:,?\s+\d{{4}})?|{_MONTHS}\.?\s+\d{{1,2}}(?:,?\s+\d{{4}})?)$", re.I
)


def is_data_value(value: object, known_values: Sequence[str] = ()) -> bool:
    """True when *value* looks like data, not a requirement sentence.

    The test is structural, not one sentence compared to another: a value is
    data when it is a number, currency, date, email, phone or id-like token,
    or when it equals a value already typed in this test. A prose criterion
    ("the first name field should hold the entered value") matches none of
    them, so a paraphrase is refused the same way the exact sentence is.
    """
    raw = str(value or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return True  # an explicitly quoted literal is data
    text = raw.strip("'\"")
    if not text:
        return False
    if any(_normalised_text(text) == _normalised_text(known) for known in known_values if str(known or "").strip()):
        return True
    if len(text) > 60:
        return False
    return any(shape.fullmatch(text) for shape in _DATA_SHAPES) or bool(_DATE_WORDS.fullmatch(text))


def _known_assert_value(
    expected_value: object | None,
    filled_values: Sequence[str],
    criterion: str,
    description: str,
) -> str:
    """Return the data value an exact-value check may assert, or "".

    Sources, in order: the resolver's expected value when it is data-like, the
    value typed earlier in this test for the same locator, and a quoted
    literal in the story/criterion. The criterion sentence itself is never a
    value; when nothing data-like is known the caller falls back to a visible
    check instead of inventing one.
    """
    typed = [str(v) for v in filled_values if str(v or "").strip()]
    if expected_value not in (None, ""):
        candidate = str(expected_value).strip()
        if is_data_value(candidate, known_values=typed):
            return candidate
    if typed:
        # What was typed is data by construction; the last value is what the
        # field holds now.
        return typed[-1]
    quoted = _quoted_expected_text(criterion or description)
    if quoted:
        return quoted
    return ""


def _quoted_expected_text(description: str) -> str:
    """Return the expected text quoted in *description*, or "" when none is.

    A text-check criterion quotes what it checks: "the install command contains
    'git clone ...'" / "'Per deployment, not per seat' pricing section". When a
    description quotes more than once (a section name and the heading), the
    longest phrase is the specific target. Returns "" when nothing is quoted, so
    the caller can keep the visible-only fallback.
    """
    quoted = [m.strip() for m in re.findall(r"['\"]([^'\"]{2,300})['\"]", description) if m.strip()]
    return max(quoted, key=len) if quoted else ""


def attribute_predicate(description: str, attribute: str) -> tuple[bool, tuple[str, ...]]:
    """Derive ``(must_be_url, forbidden)`` for a per-element attribute assertion.

    - ``must_be_url``: the value must be an http(s) URL — when the attribute
      is href and the description says live/valid/url/resolves.
    - ``forbidden``: lowercase substrings that must NOT appear in the value —
      taken from the description ("does not contain TBD") and, when the value
      must be live, from the placeholder vocabulary.
    """
    lowered = description.lower()
    forbidden: list[str] = []
    m = re.search(r"\b(?:does not contain|without|no)\s+([a-z0-9_\-\.]+)", lowered)
    if m:
        word = m.group(1)
        if word not in _NOT_FORBIDDEN_WORDS:
            forbidden.append(word)
    if any(term in lowered for term in ("live", "valid", "resolv")):
        for token in _PLACEHOLDER_FORBIDDEN:
            if token not in forbidden:
                forbidden.append(token)
    # B-087: a scheme-naming criterion (mailto/tel) is not an http(s) check.
    scheme_keywords = any(keyword in lowered for keywords, _scheme in _SCHEME_KEYWORDS for keyword in keywords)
    must_be_url = (
        attribute == "href"
        and not scheme_keywords
        and any(term in lowered for term in ("url", "live", "valid", "resolv"))
    )
    return must_be_url, tuple(forbidden)


def count_assertion_from_description(description: str) -> CountAssertion | None:
    """Classify page-level count assertions that need no element resolution.

    - "no TBD in links" → every ``<a>`` href must not contain "tbd".
    - "no lorem ipsum in buttons" → no button text may contain "lorem".
    - "all images have alt" → every ``<img>`` has a non-empty alt.
    - "all anchor links valid" → every ``<a>`` href is non-empty and not a
      placeholder.

    Returns ``None`` when the description is not a page-level count check —
    the normal element-resolution path applies.
    """
    lowered = description.lower()
    m = re.search(
        r"\bno\s+([a-z0-9_\-\.]+(?:\s+[a-z0-9_\-\.]+)?)\s+in\s+"
        r"(links?|images?|buttons?|headings?|hrefs?)\b",
        lowered,
    )
    if m:
        word = m.group(1).split()[0]  # "lorem ipsum" → "lorem" (substring check)
        kind = m.group(2).rstrip("s")
        if word in _NOT_FORBIDDEN_WORDS:
            return None
        if kind == "href":
            # B-088: "no TBD in hrefs" — every element carrying an href
            # attribute, not just anchors (a preview image can carry one too).
            return CountAssertion("assert_no_forbidden", "[href]", word, "href")
        selector, attribute = _COUNT_ELEMENT_KINDS[kind]
        return CountAssertion("assert_no_forbidden", selector, word, attribute)
    # B-088: "no TBD in visible copy" / "... in the page text" — a page-level
    # text scan. The resolver cannot check this (it resolves one element), so
    # without the classifier it emitted a weakened assert_attribute on whatever
    # element ranked first (Session 7: the hero paragraph).
    m = re.search(
        r"\bno\s+([a-z0-9_\-\.]+(?:\s+[a-z0-9_\-\.]+)?)\s+in\s+"
        r"(?:the\s+)?(?:visible\s+|page\s+|body\s+)?(copy|text|copytext)\b",
        lowered,
    )
    if m:
        word = m.group(1).split()[0]
        if word in _NOT_FORBIDDEN_WORDS:
            return None
        return CountAssertion("assert_no_forbidden", "body", word)
    # B-088: the combined criterion shape — "No link, button or heading anywhere
    # on the page contains placeholder text — the strings "TBD",
    # "YOUR_VIDEO_ID_HERE" and "lorem ipsum" appear in no href and in no visible
    # copy". Scan links, buttons and headings for every named placeholder token
    # in BOTH href and text.
    if "placeholder text" in lowered and re.search(
        r"\blinks?\b[^.]*\bbuttons?\b|\bbuttons?\b[^.]*\bheadings?\b|\blinks?\b[^.]*\bheadings?\b",
        lowered,
    ):
        quoted = tuple(dict.fromkeys(re.findall(r'"([^"]+)"', description)))
        tokens = quoted or _PLACEHOLDER_FORBIDDEN
        selector = "a, button, h1, h2, h3, h4, h5, h6"
        return CountAssertion(
            "assert_no_forbidden",
            selector,
            tokens[0],
            "href",
            tokens=tokens,
            also_text=True,
        )
    m = re.search(
        r"\b(?:all|every)\s+(?:anchor\s+|external\s+)?(links?|images?|buttons?|headings?)\s+(?:have|has)\s+(?:a\s+)?(?:non-?empty\s+)?([a-z_]+)",
        lowered,
    )
    if m:
        kind = m.group(1).rstrip("s")
        attr = m.group(2)
        if kind not in _COUNT_ELEMENT_KINDS or attr not in ("alt", "href", "src", "title", "value", "content"):
            return None
        selector, _ = _COUNT_ELEMENT_KINDS[kind]
        return CountAssertion("assert_attribute_all", selector, attr, attr)
    if re.search(r"\b(?:all|every)\s+(?:anchor\s+|external\s+)?(links?)\s+(?:are\s+|is\s+)?valid\b", lowered):
        return CountAssertion("assert_attribute_all", "a", "href", "href", forbidden=_PLACEHOLDER_FORBIDDEN)
    return None


def _emit_count_assertion(indent: str, check: CountAssertion, description: str) -> str:
    """Emit the page-level count-assertion tracker call (B-069 part b)."""
    label = repr(description)
    if check.method == "assert_no_forbidden":
        tokens = check.tokens or (check.argument,)
        argument = repr(tokens[0]) if len(tokens) == 1 else repr(tokens)
        call = f"{indent}evidence_tracker.assert_no_forbidden({check.selector!r}, {argument}, label={label}"
        if check.attribute:
            call += f", attribute={check.attribute!r}"
        if check.also_text:
            call += ", also_text=True"
        return call + ")"
    call = f"{indent}evidence_tracker.assert_attribute_all({check.selector!r}, {check.argument!r}, label={label}"
    if check.forbidden:
        call += f", forbidden={check.forbidden!r}"
    if check.must_be_url:
        call += ", must_be_url=True"
    return call + ")"


# ---------------------------------------------------------------------------
# B-086 — document-level (`<head>`) assertions.
#
# The scraper collects only interactive and display tags plus elements with an
# id (src/scraper.py), so <meta>/<link>/<title> are NEVER in the candidate
# pool. A criterion about them therefore resolves to the nearest *visible*
# element and the assertion is weakened to something that element can satisfy —
# a green that checked nothing (measured 2026-09-24: the canonical-URL test
# "passed" by asserting visibility of a styled div).
#
# The fix: these targets have stable, well-known selectors, so no resolution is
# needed. Emit the attribute read against the real element. assert_attribute
# waits for state="attached", so a <meta> in <head> works and a MISSING tag
# fails honestly instead of passing.
#
# Scope note (deliberate): the href check validates that the tag exists and the
# attribute is non-empty. It does NOT HTTP-probe the destination's status — the
# same boundary B-072 drew for the resolve/404 criteria.
# ---------------------------------------------------------------------------

#: (keywords that identify the criterion, CSS selector, attribute to read).
#: First match wins, so put more specific phrases before more general ones.
_DOCUMENT_TARGETS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("open graph title", "og:title", "og title"), 'meta[property="og:title"]', "content"),
    (("open graph image", "og:image", "og image"), 'meta[property="og:image"]', "content"),
    (("open graph description", "og:description"), 'meta[property="og:description"]', "content"),
    (("open graph type", "og:type"), 'meta[property="og:type"]', "content"),
    (("open graph url", "og:url"), 'meta[property="og:url"]', "content"),
    (("twitter card",), 'meta[name="twitter:card"]', "content"),
    (("meta description", "meta tag description", "description meta tag"), 'meta[name="description"]', "content"),
    (("canonical",), 'link[rel="canonical"]', "href"),
    (("favicon", "fav icon", "site icon"), 'link[rel="icon"]', "href"),
    (("viewport meta", "meta viewport", "viewport tag"), 'meta[name="viewport"]', "content"),
    (("lang attribute", "html lang", "document language"), "html", "lang"),
)


@dataclass(frozen=True)
class DocumentAssertion:
    """A criterion about a `<head>`/document-level element (B-086).

    Carries the deterministic selector and attribute, so the emitter never has
    to resolve — and therefore can never resolve to a visible wrong element.
    """

    selector: str
    attribute: str


def document_assertion_from_description(description: str) -> DocumentAssertion | None:
    """Classify a criterion about a document-level (`<head>`) element.

    Returns the fixed selector + attribute to read, or ``None`` when the
    criterion is about an ordinary page element.
    """
    lowered = description.lower()
    for keywords, selector, attribute in _DOCUMENT_TARGETS:
        if any(keyword in lowered for keyword in keywords):
            return DocumentAssertion(selector=selector, attribute=attribute)
    return None


def _emit_document_assertion(indent: str, check: DocumentAssertion, description: str) -> str:
    """Emit the tracker call for a document-level assertion (B-086)."""
    return f"{indent}evidence_tracker.assert_attribute({check.selector!r}, {check.attribute!r}, label={description!r})"


# ---------------------------------------------------------------------------
# B-088 — section-containment assertions.
#
# A criterion the shape "the <section> tier tells the buyer how to start a
# conversation — a contact link or the email address appears inside that tier"
# is about a section CONTAINING a child, not about the visibility of two
# headings. Session 7 emitted two ``assert_visible`` calls (the tier heading and
# the "Contact us" heading) — a green that checked neither. When the skeleton
# keeps that shape (prompt rule: "X inside Y" is ONE assert), this classifier
# emits a scoped check with teeth: the child must exist inside the section.
# ---------------------------------------------------------------------------

#: Child kind → CSS selector for the element that must be inside the section.
_SECTION_CHILD_SELECTORS: dict[str, str] = {
    "contact link": 'a[href^="mailto:"], a[href*="contact"]',
    "email address": 'a[href^="mailto:"]',
    "email": 'a[href^="mailto:"]',
    "link": "a[href]",
    "button": "button",
    "image": "img",
}

_SECTION_WORDS = r"(?:tier|section|card|panel|area|region|banner|block)"

#: Section references that name no real heading — reject them so the emitted
#: check cannot fail on an unresolvable pronoun ("email inside that tier").
_SECTION_PRONOUNS: frozenset[str] = frozenset({"that", "this", "the", "it", "a", "an", "same", "above"})


@dataclass(frozen=True)
class SectionContainsAssertion:
    """A criterion about a child element appearing inside a named section (B-088)."""

    section: str  # heading text of the section, e.g. "Air-Gap / Defense"
    child: str  # CSS selector the section must contain


def section_contains_from_description(description: str) -> SectionContainsAssertion | None:
    """Classify a section-containment criterion.

    Recognises "<child> inside <section> [tier|section]" and
    "<section> [tier|section] contains|has|shows a <child>".
    """
    lowered = description.strip().lower()
    child_kinds = "|".join(re.escape(kind) for kind in _SECTION_CHILD_SELECTORS)
    m = re.search(
        rf"^(?P<child>{child_kinds})\s+(?:appears\s+|is\s+)?inside\s+(?:the\s+)?"
        rf"(?P<section>.+?)(?:\s+{_SECTION_WORDS})?[.!]?$",
        lowered,
    )
    if m is None:
        m = re.search(
            rf"^(?P<section>.+?)\s+{_SECTION_WORDS}\s+(?:contains|has|shows|displays)\s+(?:a\s+|an\s+)?"
            rf"(?P<child>{child_kinds})[.!]?$",
            lowered,
        )
    if m is None:
        return None
    section = m.group("section").strip().strip("'\"")
    child = _SECTION_CHILD_SELECTORS.get(m.group("child"))
    if not section or section in _SECTION_PRONOUNS or child is None:
        return None
    return SectionContainsAssertion(section=section, child=child)


def _emit_section_contains(indent: str, check: SectionContainsAssertion, description: str) -> str:
    """Emit the tracker call for a section-containment assertion (B-088)."""
    return f"{indent}evidence_tracker.assert_contains({check.section!r}, {check.child!r}, label={description!r})"


# ---------------------------------------------------------------------------
# B-090 / B-092 — page-fact and content assertions.
#
# A criterion about a page-wide fact ("no image is broken", "no horizontal
# scroll at 375px"), a counted set ("at least four capability cards"), an
# in-page anchor scan ("every same-page anchor link points at an element that
# exists") or a named content string (the install command, a price) must emit a
# real check. Session 7 measured all of these emitting
# ``assert_visible(<one nearby element>)`` — a green that checked nothing.
#
# These targets need either no element (page-wide scans) or a content read, so
# the emitter owns them before element resolution can weaken the check.
# ---------------------------------------------------------------------------

#: Plural noun in "at least N <noun>" → CSS selector for the counted elements.
#: First matching noun wins. Card selectors require an ``<h3>`` descendant so a
#: bare ``bg-cardbg`` wrapper is not counted as a card.
_COUNT_NOUN_SELECTORS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("card", "cards", "tile", "tiles"), '[class*="card"]:has(h3), [class*="tile"]'),
    (("image", "images", "photo", "photos", "picture", "pictures", "img", "imgs"), "img"),
    (("link", "links", "anchor", "anchors"), "a[href]"),
    (("button", "buttons"), "button"),
    (("heading", "headings"), "h1, h2, h3, h4, h5, h6"),
)

#: Shell-command prefixes that mark an install/run criterion.
_COMMAND_PREFIXES: tuple[str, ...] = (
    "git clone",
    "npm install",
    "npm ci",
    "pip install",
    "uv sync",
    "uv add",
    "docker run",
    "docker compose",
    "curl ",
    "bash ",
)

#: Currency symbols used to recognise a literal price in a criterion.
_CURRENCY_RE = re.compile(r"[$\u20ac\u00a3]\s?\d")

#: Generic content words that mark a "...price" criterion as a content check
#: ("cart shows the product name and price"), not a pricing-tier check. A
#: section name built from these is not a real heading, so
#: ``assert_section_has_price`` would fail on a page that is fine.
_PRICE_SECTION_GENERIC: frozenset[str] = frozenset(
    {
        "name",
        "product",
        "products",
        "item",
        "items",
        "cart",
        "basket",
        "order",
        "total",
        "subtotal",
        "quantity",
        "description",
        "detail",
        "details",
        "and",
        "or",
        "table",
        "row",
        "rows",
        "page",
        "list",
    }
)

#: Number words accepted in "at least <n> <noun>".
_NUMBER_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


@dataclass(frozen=True)
class PageFactAssertion:
    """A page-wide, counted or content assertion that needs no resolution (B-090/B-092)."""

    method: str  # tracker method name
    selector: str = ""  # CSS selector (count / natural width / anchor scan)
    minimum: int = 0  # count lower bound
    width: int = 0  # viewport width for the scroll check
    expected: str = ""  # expected substring for a text check
    section: str = ""  # section heading for the price check


def _count_selector_for_noun(noun: str) -> str:
    """Map the noun of "at least N <noun>" to a CSS selector, else ""."""
    lowered = noun.lower()
    for nouns, selector in _COUNT_NOUN_SELECTORS:
        if any(re.search(rf"\b{re.escape(n)}\b", lowered) for n in nouns):
            return selector
    return ""


def _price_section_from_description(description: str) -> str:
    """Extract the tier/section name from a "<tier> price" criterion (B-092)."""
    text = re.sub(r"\(.*?\)", " ", description)
    text = re.sub(
        r"\b(?:the|a|an|tier|section|card|panel|inside|within|is|are|shown|shows|show|displayed|displays|display|with|has|have|its|price|pricing|of|on|page|verify|confirm|check|ensure|see|view|visible|appears|appear|contains|contain|reads|read|states|state|says|say|must|should|be|been|being|it|this|that|their|your|our|then|when|after|before|can|will|does|do)\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[^A-Za-z0-9/\- ]+", " ", text)
    return " ".join(text.split()).strip()


def page_fact_from_description(
    description: str,
    resolved_selector: str = "",
    criterion: str = "",
) -> PageFactAssertion | None:
    """Classify a page-fact / content / count assertion (B-090, B-092).

    Returns ``None`` when the description is an ordinary element assertion —
    the normal resolution path applies.

    t-1929: the searched value a content check asks the page for (a command, a
    literal price, a tier/section name) is read from *criterion* - the
    requirement the check must prove - never from the placeholder's label
    ``description``. The label is the model's compressed phrase ("price
    visible"); a value derived from it invents a check for the word "visible".
    Where the criterion gives no expected text, no check is emitted and the
    normal element path applies. A direct caller that passes no criterion keeps
    the label as its only text.
    """
    lowered = description.replace("_", " ").strip().lower()
    if not lowered:
        return None
    expected_source = (criterion or description).replace("_", " ").strip()
    expected_lowered = expected_source.lower()

    # B-090: page-wide broken-image scan.
    if "broken image" in lowered or re.search(
        r"\b(?:no|every|all)\b[^.]*\bimages?\b[^.]*\b(?:broken|natural width|non-?zero|loaded)",
        lowered,
    ):
        return PageFactAssertion("assert_no_broken_images")

    # B-090: natural width of a resolved image. "Loaded" on an image criterion
    # is the same fact — an <img> can be visible while broken.
    image_word = re.search(r"\b(?:image|images|screenshot|screenshots|artwork|photo|picture)\b", lowered)
    loaded_word = re.search(r"\bload(?:ed|s|ing)?\b", lowered)
    if "natural width" in lowered or "finished loading" in lowered or (image_word and loaded_word):
        if resolved_selector and not is_outcome_statement(resolved_selector):
            return PageFactAssertion("assert_natural_width", selector=resolved_selector)
        return None

    # B-090: viewport-scoped horizontal scroll.
    if "horizontal scroll" in lowered or "scroll horizontally" in lowered:
        width = 375
        m = re.search(r"(\d{3,4})\s*(?:px|pixels?)", lowered)
        if m:
            width = int(m.group(1))
        return PageFactAssertion("assert_no_horizontal_scroll", width=width)

    # B-090: "at least N <noun>" — count the set.
    m = re.search(r"at least\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+([a-z][a-z\- ]+)", lowered)
    if m:
        raw_count = m.group(1)
        minimum = int(raw_count) if raw_count.isdigit() else _NUMBER_WORDS[raw_count]
        selector = _count_selector_for_noun(m.group(2).strip())
        if selector:
            return PageFactAssertion("assert_count_at_least", selector=selector, minimum=minimum)

    # B-092: in-page anchor scan — "every same-page anchor link points at an
    # element that exists" / "anchor links resolve" / "header navigation link
    # scrolls to a section that exists".
    if re.search(r"\banchors?\b", lowered) and re.search(r"\b(?:resolve|exist|point|scroll|target)\w*\b", lowered):
        return PageFactAssertion("assert_anchor_targets_exist")
    if "same-page" in lowered and "link" in lowered:
        return PageFactAssertion("assert_anchor_targets_exist")
    if "navigation link" in lowered and re.search(r"\b(?:exist|scroll)\w*\b", lowered):
        return PageFactAssertion("assert_anchor_targets_exist")

    # B-092: install/run command — the command string must appear in the copy.
    # Only a real command counts: at the start of the criterion, or followed by
    # a URL / shell chain. A section heading like "Clone + uv sync + run" must
    # not be mistaken for the install command.
    for prefix in _COMMAND_PREFIXES:
        idx = expected_lowered.find(prefix)
        if idx == -1:
            continue
        tail = expected_source[idx:]
        if idx == 0 or "://" in tail or "&&" in tail:
            command = tail.strip().strip("\"'").rstrip(".")
            for quote in ("'", '"'):
                if quote in command:
                    command = command.split(quote, 1)[0]
            return PageFactAssertion("assert_text_contains", selector="body", expected=command)

    # B-092: a literal price string must appear in the copy.
    if _CURRENCY_RE.search(expected_source):
        m = re.search(r"[$\u20ac\u00a3]\s?\d[\d,.]*(?:\s*/\s*[A-Za-z]+)?", expected_source)
        expected = m.group(0).strip() if m else expected_source.strip()
        return PageFactAssertion("assert_text_contains", selector="body", expected=expected)

    # B-092: "<tier> price" — the named section must show a currency amount.
    # Reject generic content names ("product name and price") so a cart-content
    # criterion does not emit a section check against a heading that does not
    # exist.
    if re.search(r"\bprices?\b", expected_lowered):
        section = _price_section_from_description(expected_source)
        if section and not _PRICE_SECTION_GENERIC.intersection(section.lower().split()):
            return PageFactAssertion("assert_section_has_price", section=section)

    return None


def _emit_page_fact_assertion(indent: str, check: PageFactAssertion, description: str) -> str:
    """Emit the tracker call for a page-fact / content assertion (B-090, B-092)."""
    label = repr(description)
    if check.method == "assert_no_broken_images":
        return f"{indent}evidence_tracker.assert_no_broken_images(label={label})"
    if check.method == "assert_natural_width":
        return f"{indent}evidence_tracker.assert_natural_width({check.selector!r}, label={label})"
    if check.method == "assert_count_at_least":
        return f"{indent}evidence_tracker.assert_count_at_least({check.selector!r}, {check.minimum}, label={label})"
    if check.method == "assert_no_horizontal_scroll":
        return f"{indent}evidence_tracker.assert_no_horizontal_scroll(width={check.width}, label={label})"
    if check.method == "assert_anchor_targets_exist":
        return f"{indent}evidence_tracker.assert_anchor_targets_exist(label={label})"
    if check.method == "assert_text_contains":
        return f"{indent}evidence_tracker.assert_text_contains({check.selector!r}, {check.expected!r}, label={label})"
    if check.method == "assert_section_has_price":
        return f"{indent}evidence_tracker.assert_section_has_price({check.section!r}, label={label})"
    return f"{indent}evidence_tracker.assert_visible({check.selector!r}, label={label})"


def _strip_module_level_statements(code: str) -> str:
    """Remove stray executable statements at module scope (LLM leaks).

    LLMs sometimes emit bare calls like ``home_page.click('Categories')`` or
    ``evidence_tracker.assert_visible('h2')`` outside any test function.
    They reference fixtures/variables that don't exist at module scope and
    crash pytest at COLLECTION time — before any test runs.

    Preserved: imports, comments, blank lines, module-level constants
    (``NAME = value``), decorators, and ``def``/``class`` blocks.
    """
    output_lines: list[str] = []
    for line in code.splitlines():
        stripped = line.strip()
        if not stripped:
            output_lines.append(line)
            continue
        if line[:1] in (" ", "	"):
            # Indented — inside a function/class body; leave untouched.
            output_lines.append(line)
            continue
        if stripped.startswith(("#", "def ", "class ", "from ", "import ", "@")):
            output_lines.append(line)
            continue
        # Module-level constant assignment (no call in the target): keep.
        lhs = stripped.split("=")[0].strip()
        if "=" in stripped and "(" not in lhs:
            output_lines.append(line)
            continue
        # Any remaining module-level line containing a call is a leak.
        if "(" in stripped and ")" in stripped:
            continue
        output_lines.append(line)
    return "\n".join(output_lines)


def _normalize_test_function_names(code: str) -> str:
    """Rename test functions to include their condition_ref number.

    The LLM generates inconsistent test names: some are numbered
    ('test_tc01_01'), others are purely descriptive
    ('test_view_cart_link_shows_cart_table'). This ensures every test
    function name is prefixed with the numbered ref from its decorator,
    preserving any descriptive suffix the LLM added.

    Example:
        @pytest.mark.evidence(condition_ref="TC01.05", ...)
        def test_view_cart_link_shows_cart_table(...):

    Becomes:
        @pytest.mark.evidence(condition_ref="TC01.05", ...)
        def test_tc01_05_view_cart_link_shows_cart_table(...):
    """
    # Match: @pytest.mark.evidence(condition_ref="TC01.05", ...) ... def test_some_name(
    pattern = re.compile(
        r"@pytest\.mark\.evidence\(condition_ref=[\"']([^\"']+)[\"'].*?\)"
        r"[\s\S]*?"
        r"def (test_\w+)\(",
        re.MULTILINE,
    )

    def _replacer(match: re.Match[str]) -> str:
        condition_ref = match.group(1).lower().replace(".", "_").replace("-", "_")
        original_name = match.group(2)

        # If the test name already starts with the condition_ref, preserve it as-is
        expected_prefix = f"test_{condition_ref}"
        if original_name == expected_prefix or original_name.startswith(expected_prefix + "_"):
            return match.group(0)  # Already correct — no change

        # If the test name already has a number (test_01_*, test_02_*, test_tc01_05_* etc.),
        # it's already numbered — keep the LLM's numbering to avoid breaking existing tests.
        # Only rename purely descriptive names like 'test_view_cart_link_shows_cart_table'.
        name_after_test = original_name[len("test_") :]
        has_number_prefix = bool(
            re.match(r"\d+", name_after_test.split("_")[0] if "_" in name_after_test else name_after_test)
        )
        has_tc_prefix = name_after_test.lower().startswith("tc")
        if has_number_prefix or has_tc_prefix:
            return match.group(0)  # Already numbered — leave as-is

        # Purely descriptive name — prepend the condition_ref
        pass_name = f"{expected_prefix}_{name_after_test}"

        # Reconstruct the full matched text with the new name
        return match.group(0).replace(original_name, pass_name)

    return pattern.sub(_replacer, code)


def _assertion_type_to_et_method(assertion_type: str) -> str:
    """Map a Playwright assertion type to the corresponding evidence_tracker method."""
    base_type = assertion_type.split(":", 1)[0]
    return _ASSERTION_TO_ET_METHOD.get(base_type, "assert_visible")


#: Tracker methods that accept ``expected_page``. The emitted call must match,
#: or the generated test raises TypeError at run time. Kept in step with
#: EvidenceTracker: click / fill / assert_visible / assert_hidden are the only
#: ones this pipeline emits (toHaveText is remapped to assert_visible).
_EXPECTED_PAGE_METHODS = frozenset({"click", "fill", "assert_visible", "assert_hidden"})


#: t-1243: a resolved value that is an OUTCOME STATEMENT - the whole line the
#: resolver decided on. ``pytest.skip`` means "no evidence, do not run";
#: ``pytest.fail`` means "interference or a wrong page". Both are emitted as-is
#: and never become an assertion's locator (which used to turn a fail into
#: ``assert_visible('pytest.fail(...)')`` - valid Python, but the user read
#: Playwright's invalid-selector error instead of the reason).
_OUTCOME_PREFIXES = ("pytest.skip(", "pytest.fail(")


def is_outcome_statement(value: str) -> bool:
    """True when the resolved value is a whole outcome statement, not a selector."""
    return value.lstrip().startswith(_OUTCOME_PREFIXES)


def hidden_action_reason(action: str, description: str, resolved_value: str, state: str) -> str:
    """Why a CLICK/FILL was refused: its target was recorded hidden/disabled (t-1929).

    Shared by the emitted skip line and the test verdict, so both say the same.
    """
    shown = resolved_value.strip("'\"")
    label = description or shown
    verb = "click" if action == "CLICK" else "fill"
    return (
        f"action not emitted: {verb} on '{label}' targets '{shown}', "
        f"which the scrape recorded {state} - a hidden or disabled control is not actionable"
    ).replace('"', "'")


def hidden_action_refusal(action: str, description: str, resolved_value: str, state: str) -> str:
    """The emitted line for a CLICK/FILL whose target the scrape recorded hidden/disabled (t-1929).

    Generation refuses the action and says so. A hidden or disabled control is
    not clickable on the real page; emitting the action made the generated test
    wait 5 s and fail at a step the page never offered (lv_insurance 10 of 10).
    """
    return f'pytest.skip("{hidden_action_reason(action, description, resolved_value, state)}")'


def replace_token_in_line(
    line: str,
    action: str,
    token: str,
    resolved_value: str,
    duplicate_selectors: set[str],
    description: str = "",
    fill_value: str = "",
    assertion_type: str = "toBeVisible",
    expected_page: str = "",
    must_move: bool = False,
    criterion: str = "",
    expected_value: object | None = None,
    element_visible: bool | None = None,
    element_disabled: bool | None = None,
    filled_values: Sequence[str] = (),
) -> str:
    """Replace a single placeholder token within a code line.

    Args:
        assertion_type: B-020 assertion type for ASSERT actions
            (e.g. "toBeVisible", "toHaveText", "toContainText").
            Default is "toBeVisible" for backward compatibility.
        expected_page: The page this placeholder was resolved against, emitted
            as ``expected_page=`` so the evidence sidecar can flag a step that
            runs somewhere else (AI-067). Empty means "do not check".
        must_move: True only when the observed scrape trail shows that THIS
            click changed the page (j-0259). Emitted as ``must_move=True`` so
            the tracker's carry-on rule stops the journey when the click does
            not move the browser. Off means "no fact", never "known not to
            move".
        criterion: the criterion sentence this check must prove (t-1929). The
            searched value a content check asks the page for is read from it,
            never from the placeholder label ``description``.
        expected_value: the expected value the resolver chose for this check
            (B-020, from the ranker) - the expected argument of assert_value /
            assert_count / assert_text*.
        element_visible: the resolved element's recorded visibility (t-1929).
            False means the scrape recorded it hidden; a CLICK/FILL on it is
            refused with a reason, not emitted.
        element_disabled: the resolved element's recorded disabled state; True
            refuses a CLICK/FILL the same way.
        filled_values: values typed earlier in the same test for this
            locator, oldest first (t-2175). An exact-value check may assert
            one of them, never a requirement sentence.
    """
    emitted = _replace_token_in_line_impl(
        line,
        action,
        token,
        resolved_value,
        duplicate_selectors,
        description,
        fill_value=fill_value,
        assertion_type=assertion_type,
        criterion=criterion,
        expected_value=expected_value,
        element_visible=element_visible,
        element_disabled=element_disabled,
        filled_values=filled_values,
    )
    return _annotate_click_must_move(_annotate_expected_page(emitted, expected_page), must_move)


def _annotate_expected_page(emitted: str, expected_page: str) -> str:
    """Attach ``expected_page`` to an emitted tracker call when it is supported.

    Only tracker calls are annotated. ``pytest.skip(...)`` lines and plain
    locator lines are returned untouched, as are methods that do not accept the
    argument, so the emitted test can never fail on an unexpected keyword.
    """
    if not expected_page:
        return emitted
    stripped = emitted.strip()
    if not stripped.startswith("evidence_tracker.") or not stripped.endswith(")"):
        return emitted
    method = stripped[len("evidence_tracker.") :].split("(", 1)[0].strip()
    if method not in _EXPECTED_PAGE_METHODS:
        return emitted
    return f"{emitted.rstrip()[:-1]}, expected_page={expected_page!r})"


def _annotate_click_must_move(emitted: str, must_move: bool) -> str:
    """Attach ``must_move=True`` to an emitted click the trail proved moved.

    j-0259: the carry-on rules (j-0240) stop a journey when a step whose job is
    to change page does not change it. Only ``click`` can arm that stop, and
    only the observed trail can say the click really moved - so the flag is
    attached to a ``click`` call and nothing else. Leaving it off is the safe
    direction: a click with no trail entry keeps the old behaviour.
    """
    if not must_move:
        return emitted
    stripped = emitted.strip()
    if not stripped.startswith("evidence_tracker.click(") or not stripped.endswith(")"):
        return emitted
    return f"{emitted.rstrip()[:-1]}, must_move=True)"


def _replace_token_in_line_impl(
    line: str,
    action: str,
    token: str,
    resolved_value: str,
    duplicate_selectors: set[str],
    description: str = "",
    fill_value: str = "",
    assertion_type: str = "toBeVisible",
    criterion: str = "",
    expected_value: object | None = None,
    element_visible: bool | None = None,
    element_disabled: bool | None = None,
    filled_values: Sequence[str] = (),
) -> str:
    """Replace a single placeholder token within a code line.

    Args:
        assertion_type: B-020 assertion type for ASSERT actions
            (e.g. "toBeVisible", "toHaveText", "toContainText").
            Default is "toBeVisible" for backward compatibility.
        criterion: the criterion sentence the check must prove (t-1929).
            Searched values come from the criterion, never from the label.
        expected_value: the resolver's expected value for this check.
        element_visible: recorded visibility of the resolved element; False
            refuses a CLICK/FILL.
        element_disabled: recorded disabled state; True refuses a CLICK/FILL.
    """
    stripped = line.strip()
    indent = line[: len(line) - len(line.lstrip())]

    # t-0929: a page-arrival check emits an evidence record immediately before
    # the literal ``to_have_url`` assertion. Indent every emitted line, and keep
    # the assertion itself literal (golden_validator gate 1 reads its text).
    if "\n" in resolved_value and "evidence_tracker.record_page_expectation(" in resolved_value:
        return "\n".join(
            f"{indent}{emitted}" if emitted.strip() else emitted for emitted in resolved_value.splitlines()
        )

    # B-069 part b: page-level count assertions ("no TBD in links",
    # "all images have alt") need no element — emit the structural check
    # directly, before the unverified-skip path can replace the line.
    if action == "ASSERT":
        count_check = count_assertion_from_description(description)
        if count_check is not None:
            return _emit_count_assertion(indent, count_check, description)

    # B-086: document-level (`<head>`) criteria have no scraped candidate —
    # emit the attribute read against the real element instead of letting the
    # resolver pick a visible lookalike and weaken the check to assert_visible.
    if action == "ASSERT":
        document_check = document_assertion_from_description(description)
        if document_check is not None:
            return _emit_document_assertion(indent, document_check, description)

    # B-088: a section-containment criterion ("contact link inside Air-Gap
    # tier") is a scoped structural check — emit it before element resolution
    # can weaken it to two unrelated visibility asserts.
    if action == "ASSERT":
        section_check = section_contains_from_description(description)
        if section_check is not None:
            return _emit_section_contains(indent, section_check, description)

    # B-090 / B-092: page-fact, counted, anchor-scan and content assertions emit
    # their own check — never a weakened assert_visible on a nearby element.
    if action == "ASSERT":
        raw_selector = resolved_value
        if len(raw_selector) >= 2 and raw_selector[0] in "'\"" and raw_selector[-1] == raw_selector[0]:
            raw_selector = raw_selector[1:-1]
        page_fact = page_fact_from_description(description, raw_selector, criterion=criterion)
        if page_fact is not None:
            return _emit_page_fact_assertion(indent, page_fact, description)

    if is_outcome_statement(resolved_value) or "pytest.skip" in resolved_value:
        # t-1243: skip and fail are both complete statements.
        return f"{indent}{resolved_value}"

    # B-021: URL assertions are already complete Playwright expressions
    # (e.g., 'expect(page).to_have_url("...")') — return as-is.
    if resolved_value.strip().startswith("expect("):
        return f"{indent}{resolved_value}"

    step_label = description if description else token

    if (is_outcome_statement(resolved_value) or "pytest.skip" in resolved_value) and "label=" in stripped:
        return f"{indent}{resolved_value}"

    if action in {"CLICK", "FILL"} and (element_visible is False or element_disabled is True):
        # t-1929: generation refuses to emit an action on a control the scrape
        # recorded hidden or disabled, and says so. The walk could not have
        # clicked it on the real page either; emitting it made the test wait
        # 5 s and fail at a step the page never offered.
        state = "hidden" if element_visible is False else "disabled"
        return f"{indent}{hidden_action_refusal(action, description, resolved_value, state)}"

    if action == "CLICK":
        selector_literal = resolved_value
        if not (resolved_value.startswith("'") or resolved_value.startswith('"')):
            selector_literal = repr(resolved_value)
        if stripped == token:
            return f"{indent}evidence_tracker.click({selector_literal}, label={repr(step_label)})"
        if stripped == f"{token}.click()":
            return f"{indent}evidence_tracker.click({selector_literal}, label={repr(step_label)})"
        locator_only_patterns = {
            f"page.locator({token})",
            f"self.page.locator({token})",
            f"page.locator({token}).first",
            f"self.page.locator({token}).first",
        }
        locator_click_patterns = {
            f"page.locator({token}).click()",
            f"self.page.locator({token}).click()",
            f"page.locator({token}).first.click()",
            f"self.page.locator({token}).first.click()",
        }
        if stripped in locator_only_patterns or stripped in locator_click_patterns:
            return f"{indent}evidence_tracker.click({selector_literal}, label={repr(step_label)})"
        return f"{indent}evidence_tracker.click({selector_literal}, label={repr(step_label)})"

    if action == "ASSERT":
        assert_value = resolved_value
        if not (resolved_value.startswith("'") or resolved_value.startswith('"')):
            assert_value = repr(resolved_value)

        # B-020: route to correct evidence_tracker method by assertion_type
        et_method = _assertion_type_to_et_method(assertion_type)
        # A text assertion needs the expected string. t-1929: the expected
        # value comes from the criterion (or the resolver's chosen
        # expected_value), never from the placeholder label; with no expected
        # value there is nothing to check and the visible-only fallback stays.
        expected_text = ""
        expected_literal = ""
        if et_method in ("assert_text", "assert_text_contains"):
            # Text checks may fall back to the criterion; a value check does
            # not (d-0373): its sources are real data only, below.
            expected_text = str(expected_value) if expected_value not in (None, "") else ""
            if not expected_text:
                expected_text = _quoted_expected_text(criterion or description)
            if expected_text:
                expected_literal = repr(expected_text)
            else:
                et_method = "assert_visible"
        elif et_method == "assert_value":
            # t-2175 (d-0374): an exact-value check may only carry real data -
            # a data-like expected value, a value typed earlier in this test,
            # or a quoted literal. The criterion sentence is a requirement,
            # never a value, so a paraphrase is refused like the exact sentence.
            expected_text = _known_assert_value(expected_value, filled_values, criterion, description)
            if expected_text:
                expected_literal = repr(expected_text)
            else:
                et_method = "assert_visible"
        elif et_method == "assert_count":
            # A count needs a number: the resolver's value, a typed value, or a
            # quoted literal - never a sentence.
            count_candidates = [expected_value]
            if filled_values:
                count_candidates.append(filled_values[-1])
            count_candidates.append(_quoted_expected_text(criterion or description))
            expected_number = ""
            for candidate in count_candidates:
                text = str(candidate).strip() if candidate not in (None, "") else ""
                if text.isdigit():
                    expected_number = text
                    break
            if expected_number:
                expected_literal = expected_number
            else:
                et_method = "assert_visible"
        # t-0354: deterministic specificity guard. The prompt asks for this
        # shape; here, where the criterion's openness cue survives into the
        # description, the emitter enforces it. OPEN + instance-pinned check ->
        # honest skip (it would false-negative on a different legitimate
        # outcome). FIXED + generic check -> logged, never guessed.
        _decision = alignment_decision(description, et_method, assert_value)
        if _decision.action == "refuse":
            return f'{indent}pytest.skip("specificity guard: {_decision.reason}")'
        if _decision.action == "flag":
            logger.warning("specificity guard: %s", _decision.reason)
        # B-069 part b: attribute assertions (href/alt/meta) must pass the
        # attribute name + predicate to assert_attribute — extract the name
        # from assertion_type (e.g., "toHaveAttribute:href") or fall back to
        # parsing the description; the predicate (must_be_url / forbidden)
        # comes from the description so "does not contain TBD" cannot pass.
        attr_call = None
        if et_method == "assert_attribute":
            if ":" in assertion_type:
                attr_name = assertion_type.split(":", 1)[1]
            else:
                # Derive from description keywords as fallback
                lowered = description.lower()
                attr_name = (
                    "href"
                    if "href" in lowered
                    else ("alt" if "alt" in lowered else ("content" if "meta" in lowered else ""))
                )
            must_be_url, forbidden = attribute_predicate(description, attr_name)
            scheme = attribute_scheme(description)
            extra = ""
            if must_be_url:
                extra += ", must_be_url=True"
            if scheme:
                extra += f", required_scheme={scheme!r}"
            if forbidden:
                extra += f", forbidden={forbidden!r}"
            attr_call = (
                f"evidence_tracker.assert_attribute({assert_value}, {attr_name!r}, label={repr(step_label)}{extra})"
            )
        text_call = None
        if et_method in ("assert_text", "assert_text_contains", "assert_value", "assert_count") and expected_literal:
            text_call = f"evidence_tracker.{et_method}({assert_value}, {expected_literal}, label={repr(step_label)})"
        if stripped == token:
            if et_method == "assert_attribute":
                return f"{indent}{attr_call}"
            if text_call is not None:
                return f"{indent}{text_call}"
            return f"{indent}evidence_tracker.{et_method}({assert_value}, label={repr(step_label)})"
        if re.search(r"expect\((?:self\.)?page\.locator\(.*?\)\)\.to_\w+\(.*\)", stripped):
            if et_method == "assert_attribute":
                return f"{indent}{attr_call}"
            if text_call is not None:
                return f"{indent}{text_call}"
            return f"{indent}evidence_tracker.{et_method}({assert_value}, label={repr(step_label)})"
        locator_only_patterns = {
            f"page.locator({token})",
            f"self.page.locator({token})",
        }
        if stripped in locator_only_patterns:
            if et_method == "assert_attribute":
                return f"{indent}{attr_call}"
            if text_call is not None:
                return f"{indent}{text_call}"
            return f"{indent}evidence_tracker.{et_method}({assert_value}, label={repr(step_label)})"
        return line.replace(token, resolved_value)

    if action == "FILL":
        if stripped == token:
            return f"{indent}evidence_tracker.fill({resolved_value}, {repr(fill_value)}, label={repr(step_label)})"
        locator_only_patterns = {
            f"page.locator({token})",
            f"self.page.locator({token})",
        }
        locator_fill_patterns = {
            f'page.locator({token}).fill("")',
            f'self.page.locator({token}).fill("")',
            f"page.locator({token}).fill('')",
            f"self.page.locator({token}).fill('')",
        }
        if stripped in locator_only_patterns or stripped in locator_fill_patterns:
            return f"{indent}evidence_tracker.fill({resolved_value}, {repr(fill_value)}, label={repr(step_label)})"
        fill_no_value = re.match(
            r"(evidence_tracker\.fill\()(" + re.escape(token) + r")(\s*,\s*label=)",
            stripped,
        )
        if fill_no_value:
            return f"{indent}{fill_no_value.group(1)}{resolved_value}, {repr(fill_value)}{fill_no_value.group(3)}{repr(step_label)})"
        return line.replace(token, resolved_value)

    if action in {"GOTO", "URL"}:
        # t-1049: a goto states the page it expects. Without it, a redirect to
        # somewhere else (a login wall, a bounce home) was recorded and still
        # passed. The expected page is the address the pipeline just chose -
        # the same value the step navigates to, so the check is "did the
        # browser end up on the page we asked for". The tracker compares page
        # identity (scheme + host + path), not the whole string.
        expected_kw = f", expected_page={resolved_value}"
        if stripped == token:
            return f"{indent}evidence_tracker.navigate({resolved_value}{expected_kw})"
        goto_patterns = {
            f"page.goto({token})",
            f"self.page.goto({token})",
            f"evidence_tracker.navigate({token})",
            f'page.goto("{token}")',
            f"page.goto('{token}')",
            f'self.page.goto("{token}")',
            f"self.page.goto('{token}')",
            f'evidence_tracker.navigate("{token}")',
            f"evidence_tracker.navigate('{token}')",
        }
        if stripped in goto_patterns:
            return f"{indent}evidence_tracker.navigate({resolved_value}{expected_kw})"
        if f'"{token}"' in line:
            return line.replace(f'"{token}"', resolved_value)
        if f"'{token}'" in line:
            return line.replace(f"'{token}'", resolved_value)
        return line.replace(token, resolved_value)

    return line.replace(token, resolved_value)


def _ensure_evidence_tracker_fixture(code: str) -> str:
    """Add the evidence_tracker and page pytest fixture arguments to tests that use evidence_tracker.

    The evidence_tracker fixture depends on the page fixture from Playwright,
    so both must be present in the function signature. Additionally, page is
    needed for dismiss_consent_overlays(page) and POM instantiation.

    CRITICAL: Any test that uses evidence_tracker OR references a POM class
    (e.g., HomePage(page, evidence_tracker)) MUST have both `page: Page` and
    `evidence_tracker` parameters, even if the body only uses the POM.
    """
    lines = code.splitlines()
    updated_lines: list[str] = []
    index = 0

    while index < len(lines):
        line = lines[index]
        match = re.match(r"^(\s*)def\s+(test_\w+)\(([^)]*)\)(.*):\s*$", line)
        if not match:
            updated_lines.append(line)
            index += 1
            continue

        block_lines: list[str] = []
        lookahead = index + 1
        while lookahead < len(lines):
            next_line = lines[lookahead]
            if next_line and not next_line[0].isspace() and re.match(r"^(?:@|def |class |import |from )", next_line):
                break
            block_lines.append(next_line)
            lookahead += 1

        body = "\n".join(block_lines)

        # Detect evidence_tracker usage
        needs_evidence_tracker = "evidence_tracker." in body

        # Detect patterns that require the 'page' fixture:
        # - POM instantiation: HomePage(page, ...) or any *Page(page, ...)
        # - dismiss_consent_overlays(page) — injected AFTER this function, so always assume needed
        # - Any bare 'page.' reference that's not self.page.
        pom_pattern = re.search(r"=\s*\w+Page\(page", body)
        bare_page_reference = re.search(r"(?<!self\.)page\.(goto|locator|click|fill|wait_for|deselect|select)", body)
        dismiss_consent_usage = "dismiss_consent_overlays(" in body

        # CRITICAL FIX: If evidence_tracker is used, page is ALWAYS needed
        # because dismiss_consent_overlays(page) is injected after navigation steps,
        # and POM instantiation requires page.
        needs_page = bool(pom_pattern) or bool(bare_page_reference) or needs_evidence_tracker or dismiss_consent_usage

        # If a POM class is instantiated (e.g., HomePage(page, evidence_tracker)),
        # both page and evidence_tracker are needed regardless of body content
        pom_instantiation = re.search(r"=\s*\w+Page\(", body)
        if pom_instantiation:
            needs_page = True
            needs_evidence_tracker = True

        if not needs_evidence_tracker and not needs_page:
            updated_lines.append(line)
            index += 1
            continue

        params = [param.strip() for param in match.group(3).split(",") if param.strip()]
        param_names = [param.split(":", 1)[0].split("=", 1)[0].strip() for param in params]

        # 'page' must always be present when evidence_tracker is used (fixture dependency)
        # and when POM instantiation uses page
        if "page" not in param_names:
            params.insert(0, "page: Page")
        else:
            # Ensure page is first since evidence_tracker depends on it
            params = [p for p in params if p.split(":", 1)[0].split("=", 1)[0].strip() != "page"]
            params.insert(0, "page: Page")

        if needs_evidence_tracker and "evidence_tracker" not in param_names:
            params.append("evidence_tracker")

        line = f"{match.group(1)}def {match.group(2)}({', '.join(params)}){match.group(4)}:"

        updated_lines.append(line)
        index += 1

    return "\n".join(updated_lines)


def inject_import(code: str, import_line: str) -> str:
    """Inject an import line at the top of the file (after any docstring)."""
    lines = code.splitlines(keepends=True)
    insert_at = 0
    # Skip module docstring
    if lines and lines[0].strip().startswith('"""'):
        for i, line in enumerate(lines):
            insert_at = i + 1
            if '"""' in line and i > 0:
                break
    # Don't duplicate - check for exact import match (normalized whitespace)
    normalized_new = " ".join(import_line.split())
    if any(normalized_new in " ".join(line.split()) for line in lines):
        return code
    lines.insert(insert_at, import_line + "\n")
    return "".join(lines)


# B-031: EvidenceTracker assert methods added after the original strip was
# written (B-020 polarity/state family). Map each to its Playwright assertion.
_SINGLE_ARG_ASSERTS: dict[str, str] = {
    "assert_hidden": "to_be_hidden",
    "assert_disabled": "to_be_disabled",
    "assert_enabled": "to_be_enabled",
    "assert_checked": "to_be_checked",
    "assert_empty": "to_be_empty",
}

_DOUBLE_ARG_ASSERTS: dict[str, str] = {
    "assert_text": "to_have_text",
    "assert_text_contains": "to_contain_text",
    "assert_value": "to_have_value",
    "assert_count": "to_have_count",
}


def _strip_tracker_asserts(code: str, *, tracker: str, page_expr: str) -> str:
    """Convert ``tracker.assert_*`` calls to Playwright ``expect()`` assertions.

    Handles the one-arg (locator, label=...) and two-arg (locator, expected,
    label=...) forms used by the EvidenceTracker assert family that the
    original strip predates. ``assert_visible`` is handled separately by the
    callers.

    Args:
        tracker: callable prefix, e.g. ``"evidence_tracker"`` or
            ``"self.tracker"``.
        page_expr: locator receiver, e.g. ``"page"`` or ``"self.page"``.
    """
    for method, pw_assert in _SINGLE_ARG_ASSERTS.items():
        code = re.sub(
            rf"{re.escape(tracker)}\.{method}\(([^,]+),\s*label=[^\)]*\)",
            rf"expect({page_expr}.locator(\1)).{pw_assert}()",
            code,
        )
        code = re.sub(
            rf"{re.escape(tracker)}\.{method}\(([^,)]+)\s*\)",
            rf"expect({page_expr}.locator(\1)).{pw_assert}()",
            code,
        )
    for method, pw_assert in _DOUBLE_ARG_ASSERTS.items():
        # Quoted expected value: assert_text(sel, 'Welcome', label=...)
        code = re.sub(
            rf"{re.escape(tracker)}\.{method}\(([^,]+),\s*(['\"])(.*?)\2,\s*label=[^\)]*\)",
            rf"expect({page_expr}.locator(\1)).{pw_assert}(\2\3\2)",
            code,
        )
        # Bare expected value: assert_count(sel, 3, label=...)
        code = re.sub(
            rf"{re.escape(tracker)}\.{method}\(([^,]+),\s*([^,'\"]+),\s*label=[^\)]*\)",
            rf"expect({page_expr}.locator(\1)).{pw_assert}(\2)",
            code,
        )
    return code


def _strip_page_expectation_calls(code: str) -> str:
    """Remove ``evidence_tracker.record_page_expectation(...)`` lines.

    t-0929 emits this record immediately before the literal
    ``expect(page).to_have_url(...)``. It has no Playwright equivalent, so the
    clean export must drop it. The call is normally one line, but consume
    continuation lines too so a wrapped call cannot leave a dangling `)`.
    """
    lines = code.splitlines(keepends=True)
    output: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if re.search(r"\bevidence_tracker\.record_page_expectation\s*\(", line):
            depth = line.count("(") - line.count(")")
            index += 1
            while depth > 0 and index < len(lines):
                depth += lines[index].count("(") - lines[index].count(")")
                index += 1
            continue
        output.append(line)
        index += 1
    return "".join(output)


def _remove_evidence_tracker_param_from_signature(line: str) -> str:
    """Drop the ``evidence_tracker`` parameter from one def line.

    Handles the bare form, a type annotation, a middle position, and a return
    annotation (``-> None:``), which the old regexes (matching only ``):``)
    missed.
    """
    line = re.sub(
        r",\s*evidence_tracker(?:\s*:\s*[^,)]+)?(?=\s*[,)])",
        "",
        line,
        count=1,
    )
    line = re.sub(
        r"\(\s*evidence_tracker(?:\s*:\s*[^,)]+)?\s*,\s*",
        "(",
        line,
        count=1,
    )
    return re.sub(
        r"\(\s*evidence_tracker(?:\s*:\s*[^,)]+)?\s*\)",
        "()",
        line,
        count=1,
    )


def _strip_unused_evidence_tracker_param(code: str) -> str:
    """Drop each test's ``evidence_tracker`` parameter only when its body is clean.

    The clean export has no ``evidence_tracker`` fixture. Dropping the
    parameter from a test that still calls the tracker would turn the import
    into a ``NameError`` at run time. Keeping the parameter makes the missing
    fixture fail loudly instead, so the condition is per test body: only drop it
    when no ``evidence_tracker.`` call remains there.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code

    lines = code.splitlines(keepends=True)
    changed = False
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_"):
            continue
        params = [arg.arg for arg in (*node.args.args, *node.args.kwonlyargs)]
        if "evidence_tracker" not in params:
            continue
        body_start = min(stmt.lineno for stmt in node.body)
        body_end = node.end_lineno or len(lines)
        body_text = "".join(lines[body_start - 1 : body_end])
        if "evidence_tracker." in body_text:
            continue
        def_index = node.lineno - 1
        new_line = _remove_evidence_tracker_param_from_signature(lines[def_index])
        if new_line != lines[def_index]:
            lines[def_index] = new_line
            changed = True
    return "".join(lines) if changed else code


def _strip_navigate_to_goto(match: re.Match[str], page_expr: str = "page") -> str:
    """Turn ``evidence_tracker.navigate(<simple args>)`` into ``<page_expr>.goto(<url>)``.

    Keeps the first argument (the address) and drops every keyword: the export
    removes the tracker, so a leftover keyword would be a TypeError - and a
    leftover tracker call a NameError (d-0042) or an AttributeError on None
    (d-0043). Only a simple argument list reaches this function; a nested call is
    not matched at all, so its text is never truncated (t-1049 review, item 3).

    ``page_expr`` is ``page`` for a flat test and ``self.page`` for a page object,
    so both strips drop keywords by the same rule rather than by two regexes.
    """
    arguments = _split_top_level_arguments(match.group(1))
    return f"{page_expr}.goto({arguments[0]})" if arguments else f"{page_expr}.goto()"


def strip_evidence_from_test_code(code: str, *, preserve_pom_calls: bool = False) -> str:
    """Convert evidence-aware test code to clean Playwright test code.

    Before: evidence_tracker.click("#button", label="button")
    After:  page.locator("#button").click()

    Before: evidence_tracker.fill("#input", "value", label="input")
    After:  page.locator("#input").fill("value")

    Before: def test_x(page, evidence_tracker: EvidenceTracker):
    After:  def test_x(page):

    Args:
        preserve_pom_calls: When True (POM-mode export), keep page-object
            imports, instantiations and method calls intact (only the
            ``evidence_tracker`` argument is dropped from instantiations).
            When False (flat export), POM calls are inlined as direct
            Playwright locator calls (the POM methods carry the resolved
            selector).
    """
    result = code

    # evidence_tracker.click(selector, label=...) -> page.locator(selector).click()
    result = re.sub(
        r"evidence_tracker\.click\(([^,]+),\s*label=[^\)]*\)",
        r"page.locator(\1).click()",
        result,
    )

    # evidence_tracker.fill(selector, value, label=...) -> page.locator(selector).fill(value)
    result = re.sub(
        r"evidence_tracker\.fill\(([^,]+),\s*([^,]+),\s*label=[^\)]*\)",
        r"page.locator(\1).fill(\2)",
        result,
    )

    # evidence_tracker.navigate(url) / (url, label=...) / (url, expected_page=...)
    # -> page.goto(url). t-1049 added the expected_page keyword; the strip drops
    # every keyword, or the flat export keeps a tracker call whose fixture is gone
    # from the signature. Only a SIMPLE argument list is stripped: a nested call
    # (navigate(get_url(a, b))) is left intact, because a regex that split it would
    # truncate the arguments - a broken call at import instead of one failed test
    # at run time (t-1049 review, item 3).
    result = re.sub(
        r"evidence_tracker\.navigate\(([^()]*)\)",
        _strip_navigate_to_goto,
        result,
    )

    # evidence_tracker.assert_visible(selector, label=...) -> expect(page.locator(selector)).to_be_visible()
    result = re.sub(
        r"evidence_tracker\.assert_visible\(([^,]+),\s*label=[^\)]*\)",
        r"expect(page.locator(\1)).to_be_visible()",
        result,
    )

    # evidence_tracker.assert_visible(selector) without label= -> expect(page.locator(selector)).to_be_visible()
    result = re.sub(
        r"evidence_tracker\.assert_visible\(([^,)]+)\s*\)",
        r"expect(page.locator(\1)).to_be_visible()",
        result,
    )

    # Remaining evidence_tracker.assert_* family (B-020 polarity/state
    # methods added after the original strip was written — assert_hidden was
    # the live gap: it survived exports and NameError'd at runtime).
    result = _strip_tracker_asserts(result, tracker="evidence_tracker", page_expr="page")

    # evidence_tracker.select(selector, value, label=...) -> page.locator(selector).select_option(value)
    result = re.sub(
        r"evidence_tracker\.select\(([^,]+),\s*([^,]+),\s*label=[^\)]*\)",
        r"page.locator(\1).select_option(\2)",
        result,
    )

    # evidence_tracker.get_text(selector, label=...) -> page.locator(selector).text_content()
    result = re.sub(
        r"evidence_tracker\.get_text\(([^,]+),\s*label=[^\)]*\)",
        r"page.locator(\1).text_content()",
        result,
    )

    # t-0929: the page-expectation record has no Playwright equivalent. Strip
    # it with the other evidence calls so a clean export never sees it.
    result = _strip_page_expectation_calls(result)

    # Remove dismiss_consent_overlays import
    result = re.sub(
        r"^from src\.browser_utils import dismiss_consent_overlays\s*$",
        "",
        result,
        flags=re.MULTILINE,
    )

    # Remove @pytest.mark.evidence decorators (bare, arg-carrying, multi-line).
    # B-031: the old regex only matched the bare form, so generated tests'
    # `@pytest.mark.evidence(condition_ref="T01", story_ref="S01")` survived
    # into exports and produced PytestUnknownMarkWarning at collection.
    result = _strip_evidence_decorators(result)

    # Ensure playwright import includes expect
    if "expect(" in result:
        result = re.sub(
            r"from playwright\.sync_api import Page\b(?!, expect)",
            "from playwright.sync_api import Page, expect",
            result,
        )
        # Ensure the import exists
        if "from playwright.sync_api import Page" not in result:
            result = inject_import(result, "from playwright.sync_api import Page, expect")
    elif "page." in result:
        if "from playwright.sync_api import Page" not in result:
            result = inject_import(result, "from playwright.sync_api import Page, expect")

    # Remove dismiss_consent_overlays(page) calls
    result = re.sub(r"^\s*dismiss_consent_overlays\(page\)\s*$", "", result, flags=re.MULTILINE)
    result = re.sub(r"^\s*dismiss_consent_overlays\(self\.page\)\s*$", "", result, flags=re.MULTILINE)

    if preserve_pom_calls:
        # --- POM-mode export: keep POM structure, drop the tracker argument ---
        # home_page = HomePage(page, evidence_tracker) -> home_page = HomePage(page)
        result = re.sub(
            r"(\w+_page)\s*=\s*(\w+Page)\((?:self\.)?page,\s*evidence_tracker\s*\)",
            r"\1 = \2(page)",
            result,
        )
    else:
        # --- POM → flat conversion (export of POM-mode packages) ---
        # POM-mode tests reference page objects that a flat export does not
        # carry: imports, instantiations, and method calls must be converted to
        # direct Playwright calls (the POM methods carry the resolved selector).
        # Remove POM imports:  from pages.home_page import HomePage
        result = re.sub(r"^from pages\.[\w.]* import .*$", "", result, flags=re.MULTILINE)
        # Remove POM instantiations:  home_page = HomePage(page, evidence_tracker)
        result = re.sub(
            r"^\s*(\w+_page)\s*=\s*\w+\((?:self\.)?page,\s*evidence_tracker\s*\)\s*$",
            "",
            result,
            flags=re.MULTILINE,
        )
        # home_page.click('label', selector='sel'[, must_move=True]) ->
        # page.locator('sel').click().
        # t-1208: the armed form (j-0259) ended with must_move=True, which the old
        # pattern refused, so the call survived while its import and instantiation
        # were dropped - a NameError in the exported test. A flat test has no
        # tracker to arm, so the keyword is dropped with the call.
        result = re.sub(
            r"\w+_page\.click\(\s*(['\"])([^'\"]*)\1\s*,\s*selector=\s*(['\"])(.*?)\3(?:\s*,\s*must_move\s*=\s*(?:True|False))?\s*\)",
            r"page.locator('\4').click()",
            result,
        )
        # home_page.click('label'[, must_move=True]) ->
        # page.get_by_text('label').first.click() (best effort). Same armed form.
        result = re.sub(
            r"\w+_page\.click\(\s*(['\"])([^'\"]*)\1(?:\s*,\s*must_move\s*=\s*(?:True|False))?\s*\)",
            r"page.get_by_text('\2').first.click()",
            result,
        )
        # home_page.fill('label', 'value', selector='sel') -> page.locator('sel').fill('value')
        result = re.sub(
            r"\w+_page\.fill\(\s*(['\"])([^'\"]*)\1\s*,\s*(['\"])(.*?)\3\s*,\s*selector=\s*(['\"])(.*?)\5\s*\)",
            r"page.locator('\6').fill('\4')",
            result,
        )
        # home_page.fill('label', 'value') -> page.get_by_label('label').fill('value') (best effort)
        result = re.sub(
            r"\w+_page\.fill\(\s*(['\"])([^'\"]*)\1\s*,\s*(['\"])(.*?)\3\s*\)",
            r"page.get_by_label('\2').fill('\4')",
            result,
        )

    # t-0929: drop each test's ``evidence_tracker`` parameter only when its
    # body no longer calls the tracker. Keep the import for a surviving call so
    # a clean export fails on the missing fixture (loud) instead of a NameError
    # from a stale annotation.
    result = _strip_unused_evidence_tracker_param(result)
    import_line = r"^from src\.evidence_tracker import EvidenceTracker\s*$"
    without_import = re.sub(import_line, "", result, flags=re.MULTILINE)
    if "evidence_tracker" not in without_import:
        result = without_import

    # Remove blank lines that were left behind (collapse multiple blank lines to one)
    result = re.sub(r"\n{3,}", "\n\n", result)

    return result


def _strip_evidence_decorators(code: str) -> str:
    """Remove ``@pytest.mark.evidence`` decorators in all emitted forms.

    Generated tests carry arg-carrying decorators:

        @pytest.mark.evidence(condition_ref="T01", story_ref="S01")

    Older exports stripped only the bare form, so the arg-carrying form
    survived into exports and raised ``PytestUnknownMarkWarning`` at
    collection time. Handles bare, single-line-arg and multi-line-arg forms
    (a decorator whose argument list spans several lines is consumed whole).
    """
    output_lines: list[str] = []
    lines = code.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if re.match(r"^@\s*pytest\s*\.\s*mark\s*\.\s*evidence\s*(?:\(|$)", stripped):
            # Consume the decorator line(s) until parentheses balance.
            depth = 0
            while index < len(lines):
                depth += lines[index].count("(") - lines[index].count(")")
                index += 1
                if depth <= 0:
                    break
            continue
        output_lines.append(lines[index])
        index += 1
    return "".join(output_lines)


def strip_evidence_from_pom(code: str) -> str:
    """Convert evidence-aware POM to clean POM for export.

    Before: self.tracker.click("#button", label="button")
    After:  self.page.locator("#button").click()

    Before: def __init__(self, page: Page, tracker: EvidenceTracker) -> None:
    After:  def __init__(self, page: Page) -> None:
    """
    result = code

    # Remove @pytest.mark.evidence decorators if any (bare / arg-carrying)
    result = _strip_evidence_decorators(result)

    # Remove EvidenceTracker import
    result = re.sub(r"^from src\.evidence_tracker import EvidenceTracker\s*$", "", result, flags=re.MULTILINE)

    # Replace __init__ signature: remove tracker parameter
    result = re.sub(
        r"def __init__\(self, page: Page, tracker: EvidenceTracker\) -> None:",
        "def __init__(self, page: Page) -> None:",
        result,
    )

    # Replace self.tracker = tracker with self.tracker = None (or remove)
    result = re.sub(r"^\s*self\.tracker = tracker\s*$", "", result, flags=re.MULTILINE)

    # self.tracker.click(selector, label=...) -> self.page.locator(selector).click()
    result = re.sub(
        r"self\.tracker\.click\(([^,]+),\s*label=[^\)]*\)",
        r"self.page.locator(\1).click()",
        result,
    )

    # self.tracker.fill(selector, value, label=...) -> self.page.locator(selector).fill(value)
    result = re.sub(
        r"self\.tracker\.fill\(([^,]+),\s*([^,]+),\s*label=[^\)]*\)",
        r"self.page.locator(\1).fill(\2)",
        result,
    )

    # self.tracker.assert_visible(selector, label=...) -> expect(self.page.locator(selector)).to_be_visible()
    result = re.sub(
        r"self\.tracker\.assert_visible\(([^,]+),\s*label=[^\)]*\)",
        r"expect(self.page.locator(\1)).to_be_visible()",
        result,
    )

    # Remaining self.tracker.assert_* family (same as the test-code strip).
    result = _strip_tracker_asserts(result, tracker="self.tracker", page_expr="self.page")

    # self.tracker.get_text(selector, label=...) -> self.page.locator(selector).text_content()
    result = re.sub(
        r"self\.tracker\.get_text\(([^,]+),\s*label=[^\)]*\)",
        r"self.page.locator(\1).text_content()",
        result,
    )

    # self.tracker.select(selector, value, label=...) -> self.page.locator(selector).select_option(value)
    result = re.sub(
        r"self\.tracker\.select\(([^,]+),\s*([^,]+),\s*label=[^\)]*\)",
        r"self.page.locator(\1).select_option(\2)",
        result,
    )

    # self.tracker.navigate(url[, label=...][, expected_page=...]) -> self.page.goto(url)
    # Same rule as the flat strip (d-0043): keep the address, drop every keyword.
    # The POM export also removes the tracker, so a surviving keyword or tracker
    # call is an AttributeError/TypeError in the exported page object.
    result = re.sub(
        r"self\.tracker\.navigate\(([^()]*)\)",
        partial(_strip_navigate_to_goto, page_expr="self.page"),
        result,
    )

    # Ensure expect import if needed
    if "expect(" in result:
        result = re.sub(
            r"from playwright\.sync_api import Page\b",
            "from playwright.sync_api import Page, expect",
            result,
        )
        if "from playwright.sync_api import Page" not in result:
            result = inject_import(result, "from playwright.sync_api import Page, expect")

    # Remove blank lines that were left behind
    result = re.sub(r"\n{3,}", "\n\n", result)

    return result
    return result


def rewrite_page_references_in_class_methods(code: str) -> str:
    """Replace bare `page.` references with `self.page.` inside instance methods."""
    rewritten_lines: list[str] = []
    inside_class = False
    is_test_class = False
    class_indent = 0
    inside_instance_method = False
    method_indent = 0

    for line in code.splitlines():
        stripped = line.lstrip()
        indent = len(line) - len(stripped)

        if stripped.startswith("class "):
            inside_class = True
            class_indent = indent
            inside_instance_method = False
            class_name = stripped[6:].split(":", 1)[0].split("(", 1)[0].strip()
            is_test_class = class_name.startswith("Test") or class_name.endswith("Test")
        elif inside_class and stripped and indent <= class_indent and not stripped.startswith("#"):
            inside_class = False
            is_test_class = False
            inside_instance_method = False

        if inside_class and not is_test_class and stripped.startswith("def "):
            signature = stripped.split("(", maxsplit=1)[1] if "(" in stripped else ""
            inside_instance_method = signature.startswith("self,") or signature.startswith("self)")
            method_indent = indent
        elif inside_instance_method and stripped and indent <= method_indent and not stripped.startswith("#"):
            inside_instance_method = False

        if inside_instance_method and "page." in line and "self.page." not in line:
            line = re.sub(r"\bpage\.", "self.page.", line)

        if inside_instance_method:
            method_sig = ""
            if "(" in stripped and ")" in stripped:
                method_sig = stripped.split("(", 1)[1].split(")")[0]
            has_evidence_tracker_param = "evidence_tracker" in method_sig

            if not has_evidence_tracker_param:
                line = re.sub(r"\bevidence_tracker\.", "self.evidence_tracker.", line)

            line = re.sub(
                r"\bdismiss_consent_overlays\(\s*page\s*\)",
                "dismiss_consent_overlays(self.page)",
                line,
            )
            line = line.replace("(page)", "(self.page)")
            line = line.replace("Page(", "self.page(")

        rewritten_lines.append(line)

    return "\n".join(rewritten_lines)


def _inject_consent_mode_constant(code: str, consent_mode: str) -> str:
    """Write ``CONSENT_MODE = "<mode>"`` at module level in the header.

    The generated conftest reads this module constant and passes it to
    EvidenceTracker, so leave-as-is travels with the generated test file.
    Place it after the module docstring and imports (never inside a class
    body, even when the tests are methods of a ``class Test...``).
    """
    line = f'CONSENT_MODE = "{consent_mode}"'
    lines = [existing for existing in code.splitlines() if not re.match(r"^CONSENT_MODE\s*=", existing)]

    insert_at = 0
    first_code = next((index for index, existing in enumerate(lines) if existing.strip()), None)
    if first_code is not None:
        stripped = lines[first_code].lstrip()
        quote = stripped[:3]
        if quote in ('"""', "'''"):
            rest = stripped[3:]
            if quote in rest:
                insert_at = first_code + 1
            else:
                for index in range(first_code + 1, len(lines)):
                    if quote in lines[index]:
                        insert_at = index + 1
                        break

    last_import = -1
    for index, existing in enumerate(lines):
        if existing.startswith(("import ", "from ")):
            last_import = index
    if last_import >= 0:
        insert_at = max(insert_at, last_import + 1)

    before = lines[:insert_at]
    after = lines[insert_at:]
    while before and not before[-1].strip():
        before.pop()
    while after and not after[0].strip():
        after.pop(0)
    output = before + ([""] if before else []) + [line, ""] + after
    return "\n".join(output) + ("\n" if code.endswith("\n") else "")


def _inject_consent_helper(code: str) -> str:
    """Inject the dismiss_consent_overlays import and calls into the code.

    NOTE: evidence_tracker.navigate() already calls dismiss_consent_overlays()
    internally, so we only inject after bare page.goto() calls to avoid
    double-dismissal (which doubles the time spent on every test navigation).
    """
    helper_name = "dismiss_consent_overlays"
    import_line = "from src.browser_utils import dismiss_consent_overlays"

    # Inject import if dismiss_consent_overlays is used anywhere in the code.
    # (code_normalizer may inject the call alongside evidence_tracker.navigate(),
    #  so we need the import even without bare page.goto().)
    has_helper_call = f"{helper_name}(" in code
    has_bare_goto = "page.goto(" in code

    if not has_helper_call and not has_bare_goto:
        return code

    if import_line not in code:
        insert_after = "from playwright.sync_api import Page, expect"
        if insert_after in code:
            code = code.replace(insert_after, insert_after + "\n" + import_line, 1)
        else:
            code = import_line + "\n" + code

    lines = code.splitlines()
    updated_lines: list[str] = []
    for line in lines:
        updated_lines.append(line)
        stripped = line.strip()
        indent = line[: len(line) - len(line.lstrip())]

        if f"{helper_name}(" in stripped:
            continue

        # Only inject after bare page.goto() — NOT after evidence_tracker.navigate()
        # because evidence_tracker.navigate() already calls dismiss_consent_overlays()
        # internally, so injecting there would double the consent-dismissal work.
        if stripped.startswith("page.goto("):
            updated_lines.append(f"{indent}{helper_name}(page)")

    return "\n".join(updated_lines)
