"""golden_validator.py — Validate generated code against golden answer keys.

Parses Python test code to extract locators used in evidence_tracker.* calls,
then compares each against the expected locators from golden JSON files.

Pure logic — no browser, no LLM, no I/O beyond reading the provided strings.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from eval_metrics import ResolutionResult, StoryResult

# The product owns the page-identity rule (src/page_identity.py). Eval must use
# the same comparator, not a second copy: two comparators that disagree is how a
# gate number drifts from the product. sys.path[0] is scripts/eval when this
# module is run from there, so add the project root explicitly.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.page_identity import same_page as _same_page  # noqa: E402

# ---------------------------------------------------------------------------
# Code parsing
# ---------------------------------------------------------------------------

_METHODS = "|".join(
    [
        "navigate",
        "fill",
        "click",
        "assert_visible",
        "assert_text",
        "assert_text_contains",
        "assert_value",
        "assert_checked",
        "assert_disabled",
        "assert_enabled",
        "assert_count",
        "assert_empty",
    ]
)

# Captures: group(1)=method, group(2)=locator
# Handles both single and double quoted arguments
_EVIDENCE_CALL_RE = re.compile(
    r"evidence_tracker\.(" + _METHODS + r")"
    r"\s*\(\s*"
    r"""(['"])(.*?)\2""",
)

_SKIP_RE = re.compile(
    r"""pytest\.skip\s*\(\s*['"]Skipping: unresolved placeholders for:\s*['"]([^'"]*?)['"]""",
)

# B-097: per-test counts appended to the consolidated skip message, e.g.
#   pytest.skip("Skipping: unresolved placeholders for: 'a'; 'b'. 3 of 5 placeholders resolved")
_SKIP_COUNT_RE = re.compile(r"\.\s*(\d+) of (\d+) placeholders resolved")

# Any test function name (the numeric criterion form is a subset).
_ANY_TEST_FUNC_RE = re.compile(r"^def\s+(test_\w+)", re.MULTILINE)

# B-021: URL assertions — expect(page).to_have_url("...")
_TO_HAVE_URL_RE = re.compile(
    r"""expect\(page\)\.to_have_url\(\s*['"]([^'"]*)['"]\s*\)""",
)

_TEST_FUNC_RE = re.compile(r"^def\s+(test_\w+)", re.MULTILINE)

#: Product-path tests carry their condition at the evidence marker; generated
#: eval tests use the numeric test_01_... form. Both are mapped by
#: :func:`map_product_tests_to_conditions`.
_CONDITION_REF_RE = re.compile(r"""condition_ref\s*=\s*[\"']([^\"']+)[\"']""")

# POM calls: xxx_page.method("description", ...)

# POM calls: xxx_page.method("description", ...)
_POM_CALL_RE = re.compile(
    r"(\w+_page)\.(" + _METHODS + r")\s*\(\s*['\"]([^'\"]+)['\"]",
)


def _action_from_method(method: str) -> str:
    """Map evidence_tracker method name to placeholder action."""
    if method == "navigate":
        return "GOTO"
    if method == "fill":
        return "FILL"
    if method == "click":
        return "CLICK"
    return "ASSERT"


def _extract_locators_from_chunk(chunk: str) -> list[dict[str, str]]:
    """Extract tracker/POM/URL-assert locators from one chunk of code.

    Shared by the whole-file and per-test extractors so the two never
    drift apart in what counts as a locator.

    GOTO handling (eval-008 GOTO pair, t-0831): a resolved GOTO placeholder
    is emitted as a navigation the test actually performs — a
    ``navigate(url)`` call, or (when the journey replays navigation via
    clicks) the ``to_have_url(url)`` arrival assertion. Both forms are
    extracted with action GOTO so a bare-URL GOTO golden can match them;
    URL assertions are additionally kept as ASSERT for page-arrival
    goldens.
    """
    results: list[dict[str, str]] = []
    for match in _EVIDENCE_CALL_RE.finditer(chunk):
        method = match.group(1)
        locator = match.group(3)
        if method == "navigate":
            results.append(
                {
                    "method": "navigate",
                    "action": "GOTO",
                    "locator": locator,
                }
            )
            continue
        results.append(
            {
                "method": method,
                "action": _action_from_method(method),
                "locator": locator,
            }
        )
    # B-021: Also extract URL assertions (expect(page).to_have_url(...)).
    # One entry per action they prove: ASSERT (page-arrival goldens) and
    # GOTO (the emitted form of a resolved GOTO placeholder — the journey
    # reaches the page via clicks and asserts arrival).
    for match in _TO_HAVE_URL_RE.finditer(chunk):
        url = match.group(1)
        full_expr = f'expect(page).to_have_url("{url}")'
        for action in ("ASSERT", "GOTO"):
            results.append(
                {
                    "method": "to_have_url",
                    "action": action,
                    "locator": full_expr,
                }
            )
    # POM calls: inventory_page.click('Add to cart')
    for match in _POM_CALL_RE.finditer(chunk):
        method = match.group(2)
        desc = match.group(3)
        if method == "navigate":
            results.append(
                {
                    "method": "navigate",
                    "action": "GOTO",
                    "locator": desc,
                }
            )
            continue
        results.append(
            {
                "method": method,
                "action": _action_from_method(method),
                "locator": desc,
            }
        )
    return results


def extract_locators_from_code(code: str) -> list[dict[str, str]]:
    """Extract all evidence_tracker calls with their locators from generated code.

    Returns a list of dicts:
        [{"method": "fill", "action": "FILL", "locator": "#user-name"}, ...]
    """
    return _extract_locators_from_chunk(code)


def extract_locators_per_test(code: str) -> list[tuple[str, list[dict[str, str]]]]:
    """Extract locators per test function, in file order.

    The skeleton pipeline emits one test function per criterion, in
    criterion order, so the position of a function in this list is the
    criterion index it belongs to. Gate 2 (B-093) uses this to attribute
    each golden placeholder's resolution to its own test: a locator that
    only matches in a different test does not verify this criterion.
    Supports both the historical ``test_01_...`` names and the product-path
    ``test_tc01_01_...`` names; e2e maps product tests by condition_ref.
    """
    per_test: list[tuple[str, list[dict[str, str]]]] = []
    starts: list[tuple[str, int]] = []
    for m in _TEST_FUNC_RE.finditer(code):
        starts.append((m.group(1), m.start()))
    for i, (name, start) in enumerate(starts):
        end = starts[i + 1][1] if i + 1 < len(starts) else len(code)
        per_test.append((name, _extract_locators_from_chunk(code[start:end])))
    return per_test


def extract_test_function_blocks(code: str) -> list[dict[str, Any]]:
    """Return one block per test function: name, decorators/body and condition_ref."""
    starts = [(m.group(1), m.start()) for m in _TEST_FUNC_RE.finditer(code)]
    blocks: list[dict[str, Any]] = []
    lines = code.splitlines(keepends=True)
    offsets: list[int] = []
    running = 0
    for line in lines:
        offsets.append(running)
        running += len(line)
    for i, (name, start) in enumerate(starts):
        # Include decorator lines immediately above the ``def`` so the evidence
        # marker belongs to this test, not the previous function's chunk.
        block_start = start
        line_index = next((idx for idx, off in enumerate(offsets) if off == start), None)
        if line_index is not None:
            header_start = line_index
            probe = line_index - 1
            while probe >= 0 and lines[probe].lstrip().startswith("@"):
                header_start = probe
                probe -= 1
            block_start = offsets[header_start]
        end = starts[i + 1][1] if i + 1 < len(starts) else len(code)
        # The next test's decorators start before its def; keep them with it.
        if i + 1 < len(starts):
            next_line_index = next((idx for idx, off in enumerate(offsets) if off == starts[i + 1][1]), None)
            if next_line_index is not None:
                probe = next_line_index - 1
                while probe >= 0 and lines[probe].lstrip().startswith("@"):
                    probe -= 1
                end = offsets[probe + 1] if probe + 1 < next_line_index else starts[i + 1][1]
        chunk = code[block_start:end]
        marker = _CONDITION_REF_RE.search(chunk)
        blocks.append(
            {
                "name": name,
                "condition_ref": marker.group(1) if marker else "",
                "start": start,
                "end": end,
                "chunk": chunk,
            }
        )
    return blocks


def _condition_token(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def map_product_tests_to_conditions(
    code: str, conditions: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, list[str]]]:
    """Map emitted product tests to product conditions by condition_ref.

    Preferred order: the ``@pytest.mark.evidence(condition_ref="TC01.01")``
    marker; then the condition id embedded in the test name (``test_tc01_01_``
    for condition ``TC01.01``); a positional assignment is used only when the
    code has no markers/name matches and the counts are equal. A test that
    cannot be mapped stays unmapped; no silent index guess.
    """
    blocks = extract_test_function_blocks(code)
    by_id = {str(condition.get("id") or ""): condition for condition in conditions}
    token_to_id = {
        _condition_token(str(condition.get("id") or "")): str(condition.get("id") or "") for condition in conditions
    }
    test_refs: dict[str, str] = {}
    condition_tests: dict[str, list[str]] = {cid: [] for cid in by_id}
    any_ref = False
    for block in blocks:
        name = str(block["name"])
        ref = str(block.get("condition_ref") or "")
        if not ref:
            for token, cid in sorted(token_to_id.items(), key=lambda pair: len(pair[0]), reverse=True):
                if token and (name == f"test_{token}" or name.startswith(f"test_{token}_")):
                    ref = cid
                    break
        if ref:
            any_ref = True
        test_refs[name] = ref
        if ref in condition_tests:
            condition_tests[ref].append(name)
    if not any_ref and len(blocks) == len(conditions):
        # Legacy numeric style with no markers: order is the only mapping.
        for index, block in enumerate(blocks):
            ref = str(conditions[index].get("id") or "")
            test_refs[str(block["name"])] = ref
            condition_tests.setdefault(ref, []).append(str(block["name"]))
    return blocks, test_refs, condition_tests


def extract_skipped_descriptions(code: str) -> list[str]:
    """Extract descriptions from pytest.skip() calls."""
    return _SKIP_RE.findall(code)


def extract_test_resolution_counts(code: str) -> list[dict[str, Any]]:
    """Return B-097 per-test resolved/unresolved counts from skip messages.

    Only tests whose consolidated ``pytest.skip()`` carries the count suffix
    are returned. A test with no unresolved placeholder has ``unresolved == 0``
    and needs no explanation. Older captures without the suffix are skipped.

    Returns:
        One dict per partially resolved test, in file order:
        ``{"test_name", "resolved", "unresolved", "total"}``.
    """
    counts: list[dict[str, Any]] = []
    starts = [(m.group(1), m.start()) for m in _ANY_TEST_FUNC_RE.finditer(code)]
    for i, (name, start) in enumerate(starts):
        end = starts[i + 1][1] if i + 1 < len(starts) else len(code)
        match = _SKIP_COUNT_RE.search(code[start:end])
        if not match:
            continue
        resolved = int(match.group(1))
        total = int(match.group(2))
        counts.append(
            {
                "test_name": name,
                "resolved": resolved,
                "unresolved": total - resolved,
                "total": total,
            }
        )
    return counts


def extract_test_function_count(code: str) -> int:
    """Count test functions (def test_XX_...) in generated code."""
    return len(_TEST_FUNC_RE.findall(code))


# ---------------------------------------------------------------------------
# Golden key loading
# ---------------------------------------------------------------------------


def load_golden_key(path: Path) -> dict[str, Any]:
    """Load and validate a golden key JSON file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    required_keys = {"id", "site", "base_url", "conditions", "golden_resolutions"}
    missing = required_keys - set(data.keys())
    if missing:
        raise ValueError(f"Golden key {path.name} missing keys: {missing}")
    return data


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _build_golden_lookup(golden: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten golden_resolutions into a flat list of placeholder dicts."""
    flat: list[dict[str, Any]] = []
    for crit in golden.get("golden_resolutions", []):
        for ph in crit.get("placeholders", []):
            flat.append(
                {
                    "criterion_index": crit.get("criterion_index", 0),
                    "action": ph["action"],
                    "description": ph["description"],
                    "expected_locator": ph["expected_locator"],
                    "tolerance_selectors": ph.get("tolerance_selectors", []),
                    # t-1303: one field held two facts. target_page is the page
                    # whose DOM holds the element (d-0149); outcome_page is the
                    # page the step must REACH, and it is what an arrival proves.
                    "target_page": ph.get("target_page", ""),
                    "outcome_page": ph.get("outcome_page", ""),
                    # B-093 gate 2: "page" = reaching the expected page is the
                    # verification; "element" = content must be proven.
                    "criterion_kind": crit.get("criterion_kind", "element"),
                }
            )
    return flat


def _normalize_locator(locator: str) -> str:
    """Normalize a locator string for comparison.

    Handles equivalent CSS selector forms:
    - ``#foo`` and ``[id="foo"]`` normalize to ``[id="foo"]``
    - ``.class[data-test="bar"]`` and ``[data-test="bar"]`` normalize to the bare attribute
    - ``input[name="x"]`` and ``[name="x"]`` normalize to ``[name="x"]``
    - single vs double quote style is normalized (AI-037: ``input[name='usageType'][value='SDP']``)

    Returns the normalized form, or the original if no normalization applies.
    """
    if not locator:
        return locator

    # Canonicalize ID: #foo → [id="foo"]
    id_match = re.match(r"^#([\w-]+)$", locator)
    if id_match:
        return f'[id="{id_match.group(1)}"]'

    # B-044: strip a leading tag prefix from class selectors — the resolver
    # emits tag-prefixed robust locators (``p.account_balance``, ``button.btn``)
    # while goldens hold the bare class (``.account_balance``). Both target the
    # same element; the banking mock surfaced the mismatch (eval-007).
    class_match = re.match(r"^[a-zA-Z][\w-]*((?:\.[\w-]+)+)$", locator)
    if class_match and locator.count(".") >= 1:
        return class_match.group(1)

    # Quote-agnostic attribute extraction (normalize ' to " first).
    locator = locator.replace("'", '"')
    attr_matches = re.findall(r'\[([\w-]+)="([^"]+)"\]', locator)
    if attr_matches:
        # Rebuild from just the attributes (strip tag/class prefix)
        parts = []
        for attr, val in attr_matches:
            parts.append(f'[{attr}="{val}"]')
        return "".join(parts)

    return locator


def _has_text_content(locator: str) -> str | None:
    """Return the ``:has-text(...)`` needle if the locator uses it, else None.

    AI-037 Phase 3: Playwright ``has-text`` is substring semantics —
    ``h2:has-text("✅ Quote Generated Successfully!")`` and
    ``h2:has-text("Quote Generated")`` target the same element. The golden
    validator must treat them as equivalent when one needle contains the other.
    """
    m = re.search(r':has-text\((["\'])(.*?)\1\)', locator)
    if not m:
        return None
    return m.group(2)


def _to_have_url_arg(expr: str) -> str | None:
    """Return the URL a locator targets.

    Parses the URL argument of an ``expect(page).to_have_url(...)`` expr, and
    also accepts a bare http(s) URL — GOTO goldens hold the bare form while
    the generated code holds the assertion (or navigate) form, so the URL
    comparison branch needs both sides reduced to their URL.

    Returns None for element locators or partial tolerance strings.
    """
    m = _TO_HAVE_URL_RE.match(expr)
    if m:
        return m.group(1)
    stripped = expr.strip()
    if stripped.lower().startswith(("http://", "https://")):
        return stripped
    return None


def accepts_page_arrival(placeholder: dict[str, Any]) -> bool:
    """True when this golden placeholder is satisfied by arriving at its page.

    A criterion that says only "go to the page" (``criterion_kind: "page"``)
    is proved by the browser being on that page. The key says so when its
    expected locator - or one of its tolerances - is a ``to_have_url``
    expression: the matcher then compares page identity, not an element, so an
    arrival at the right page passes and an arrival at any other page does not
    (``_locators_match``).

    A page criterion keyed only to an element cannot accept arrival at all.
    ``eval_harness.py dataset --validate`` names those keys instead of leaving
    them silent, so the defect this function answers (t-1014) cannot return.
    """
    locators = [str(placeholder.get("expected_locator") or "")]
    locators.extend(str(item) for item in placeholder.get("tolerance_selectors") or [])
    return any(_to_have_url_arg(locator) for locator in locators)


def _same_url_identity(a: str, b: str) -> bool:
    """True when two URLs name the same page: scheme + host + path.

    Delegates to the product's rule in ``src/page_identity.py``. Query and
    fragment are ignored, trailing slashes are ignored, and a URL with no host
    fails open exactly as the product does. Product ``normalize_url``
    canonicalizes root URLs to ``https://host/`` while goldens may hold the
    no-slash form; identity treats those as equal too.
    """
    return _same_page(a, b)


def _same_url_without_slash(a: str, b: str) -> bool:
    """Backward-compatible name; now compares page identity (t-0934)."""
    return _same_url_identity(a, b)


# B-100 part 3: verification strength comes from the pipeline's own emit-time
# verdict, not from a harness guess. The harness used to re-derive "is this
# element distinctive enough?" from the emitted selector; the resolver already
# knows what it resolved and why. The golden-match leg is kept: if the
# criterion's own test asserts the human-approved locator, that is the
# strongest result regardless of the verdict.
#
# Harness vocabulary (unchanged): golden / subject / page / unverified.
# ``subject`` now means "the pipeline reported verified_by_element" instead of
# "a distinctive word happened to appear in the emitted selector".
_STATUS_TO_VERIFICATION: dict[str, str] = {
    "verified_by_element": "subject",
    "verified_by_page_arrival": "page",
    "unverified": "unverified",
}

# Shown when a criterion has no product verdict. Never leave the reason blank:
# a reader would assume the criterion was checked.
_NO_VERDICT_REASON = "no verification verdict was emitted for this criterion"


def _classify_verification(matched: bool, verdict: dict[str, Any] | None) -> str:
    """Verification strength for one criterion, from the product verdict.

    golden     - the criterion's own test asserts the human-approved locator.
    subject    - the pipeline reported ``verified_by_element``.
    page       - the pipeline reported ``verified_by_page_arrival``.
    unverified - the pipeline reported ``unverified``, or no verdict exists
                 (a missing verdict never assumes the best case).
    """
    if matched:
        return "golden"
    if not verdict:
        return "unverified"
    return _STATUS_TO_VERIFICATION.get(str(verdict.get("status") or ""), "unverified")


def _verification_reason(matched: bool, verdict: dict[str, Any] | None) -> str:
    """Why a criterion is unverified; empty when it was verified."""
    if matched:
        return ""
    if not verdict:
        return _NO_VERDICT_REASON
    if str(verdict.get("status") or "") != "unverified":
        return ""
    reason = str(verdict.get("reason") or "").strip()
    return reason or "the pipeline reported this criterion unverified"


#: ``expect(page).to_have_url("...")`` - the URL a page-kind key names.
_URL_IN_ASSERT_RE = re.compile(r"""to_have_url\(\s*['\"]([^'\"]+)['\"]""")

#: A quoted value inside a verdict's ``checked`` text.
_QUOTED_VALUE_RE = re.compile(r"""['\"]([^'\"]+)['\"]""")


def _normalise_url(url: str) -> str:
    """Compare URLs the way the arrival check does: case and a trailing / are noise."""
    return url.strip().rstrip("/").lower()


def _arrival_checked_url(checked: str, expected_url: str) -> bool:
    """True when a page-arrival verdict compared *expected_url* (t-1188, t-1190).

    The verdict's ``checked`` text carries the URLs it compared, so the check is
    "is the expected page among them", with the same normalisation the arrival
    check uses (case and a trailing slash are noise).
    """
    want = _normalise_url(expected_url)
    if not want:
        return False
    seen = {_normalise_url(value) for value in _QUOTED_VALUE_RE.findall(checked)}
    return want in seen


def _arrival_checked_the_golden_url(checked: str, expected_locator: str) -> bool:
    """Fallback when the key names no ``outcome_page``: the URL its golden is."""
    match = _URL_IN_ASSERT_RE.search(expected_locator)
    if not match:
        return False
    return _arrival_checked_url(checked, match.group(1))


def _gate2_verified(
    own_golden: bool,
    verdict: dict[str, Any] | None,
    golden_placeholder: dict[str, Any],
    tolerances: list[str],
) -> bool:
    """Whether GATE 2 may count this criterion as verified (t-1183, t-1188, t-1190).

    Stricter than :func:`_classify_verification`, which stays the product's own
    view (B-100). A criterion is verified for gate 2 only when the tool can show
    it checked the thing the key says belongs to that criterion:

      * element verdict - BOTH: the element the tool says it checked IS the golden
        (or a declared tolerance) AND the check is in the criterion's OWN test
        (``own_golden``). A checked golden sitting in another test is not proof
        (t-1188 hole 1).
      * page-arrival verdict - the key marks the criterion ``criterion_kind: page``
        AND the arrival was at the criterion's own ``outcome_page``. For a page
        criterion the element is the extra; the PAGE is the thing being checked
        (t-1190). An arrival never verifies an element-kind criterion.
    """
    if own_golden:
        # The criterion's OWN test asserts the golden (or a declared tolerance).
        # That is both halves of the element rule at once, and no verdict can
        # weaken it, nor is the tool's own `checked` string needed to confirm it.
        return True
    if not verdict:
        return False
    status = str(verdict.get("status") or "")
    checked = str(verdict.get("checked") or "").strip()
    expected = str(golden_placeholder.get("expected_locator") or "")
    if status == "verified_by_page_arrival":
        if str(golden_placeholder.get("criterion_kind") or "") != "page":
            # t-1190: an arrival proves a page, not the element an element-kind
            # criterion names - so it is not verification for that criterion.
            return False
        outcome_page = str(golden_placeholder.get("outcome_page") or "").strip()
        if outcome_page:
            return _arrival_checked_url(checked, outcome_page)
        # No page recorded in the key: fall back to the URL its golden names.
        return _arrival_checked_the_golden_url(checked, expected)
    if status == "verified_by_element":
        # t-1188 hole 1: BOTH halves are required, and the second one is
        # `own_golden` - the check must sit in the criterion's own test. We only
        # reach this line when it does not, so the answer is no: the tool checking
        # the golden SOMEWHERE ELSE in the file does not make this criterion's own
        # test prove it. A matching `checked` element is therefore never enough
        # on its own, which is exactly the hole.
        return False
    return False


def _locators_match(resolved: str, expected: str, tolerances: list[str]) -> bool:
    """Check if resolved locator matches expected, with normalization.

    Uses exact match first, then tolerance list, then normalized comparison
    that handles equivalent CSS selector forms.
    """
    if resolved == expected or resolved in tolerances:
        return True
    # B-026: Normalize both locators to handle equivalent forms
    if _normalize_locator(resolved) == _normalize_locator(expected):
        return True
    for t in tolerances:
        if _normalize_locator(resolved) == _normalize_locator(t):
            return True
    # URL targets: to_have_url assertions (page-arrival ASSERT goldens, and
    # the emitted form of a resolved GOTO) vs bare-URL GOTO goldens.
    # Trailing-slash-insensitive (normalize_url emits the "/" form; goldens
    # may hold the bare form).
    resolved_url = _to_have_url_arg(resolved)
    expected_url = _to_have_url_arg(expected)
    if resolved_url and expected_url and _same_url_identity(resolved_url, expected_url):
        return True
    for t in tolerances:
        t_url = _to_have_url_arg(t)
        if resolved_url and t_url and _same_url_identity(resolved_url, t_url):
            return True
    # AI-037 Phase 3: has-text substring equivalence (Playwright semantics).
    # Both locators must use :has-text() and the tag must match; then the
    # needle containment either direction is a match.
    resolved_needle = _has_text_content(resolved)
    expected_needle = _has_text_content(expected)
    if resolved_needle and expected_needle:
        resolved_tag = resolved.split(":has-text(")[0].strip()
        expected_tag = expected.split(":has-text(")[0].strip()
        if resolved_tag == expected_tag or not resolved_tag or not expected_tag:
            if resolved_needle in expected_needle or expected_needle in resolved_needle:
                return True
    for t in tolerances:
        t_needle = _has_text_content(t)
        if resolved_needle and t_needle:
            resolved_tag = resolved.split(":has-text(")[0].strip()
            t_tag = t.split(":has-text(")[0].strip()
            if resolved_tag == t_tag or not resolved_tag or not t_tag:
                if resolved_needle in t_needle or t_needle in resolved_needle:
                    return True
    return False


def _match_generated_to_golden(
    generated_locators: list[dict[str, str]],
    golden_placeholders: list[dict[str, Any]],
    per_test_locators: list[list[dict[str, str]]] | None = None,
    verdicts: list[dict[str, Any]] | None = None,
) -> list[ResolutionResult]:
    """Match each golden placeholder against generated locators.

    Gate 2 (B-093): the candidate pool for a placeholder is the test
    function of its own criterion (one skeleton test per criterion, in
    order). A locator that only matches in a DIFFERENT test does not
    verify this criterion, so it must not count as resolved. Falls back
    to the whole file when the criterion has no test function. Within a
    pool, prefer an exact locator match; otherwise the first non-matching
    candidate wins (stable, readable reports — the old code kept the LAST
    non-match, so unrelated goldens all displayed one far-away locator).
    """
    results: list[ResolutionResult] = []
    used_by_pool: dict[int, set[int]] = {}

    for gp in golden_placeholders:
        idx = gp.get("criterion_index")

        # Gate 1 (resolver precision) is measured over the WHOLE file: if the
        # golden locator appears anywhere in the generated code, the resolver
        # found the right element — where the skeleton placed the call is a
        # different question. Scoping this to one test would silently mix
        # resolver quality with skeleton placement.
        pool = generated_locators
        used = used_by_pool.setdefault(id(generated_locators), set())

        # Gate 2 (verification) IS per criterion: only a check inside this
        # criterion's own test proves this criterion.
        own_pool = pool
        if per_test_locators is not None and isinstance(idx, int) and 0 <= idx < len(per_test_locators):
            own_pool = per_test_locators[idx]

        best: ResolutionResult | None = None

        for i, gl in enumerate(pool):
            if i in used:
                continue
            if gl["action"] != gp["action"]:
                continue

            locator = gl["locator"]
            expected = gp["expected_locator"]
            tolerances = gp.get("tolerance_selectors", [])

            matched = _locators_match(locator, expected, tolerances)

            candidate = ResolutionResult(
                action=gp["action"],
                description=gp["description"],
                expected_locator=expected,
                tolerance_selectors=tolerances,
                generated_locator=locator,
                matched=matched,
                criterion_index=idx,
            )

            if candidate.matched:
                best = candidate
                used.add(i)
                break
            if best is None:
                best = candidate

        # "golden" for gate 2 means the golden answer is asserted IN THIS
        # criterion's own test — not merely present somewhere in the file.
        tolerances = gp.get("tolerance_selectors", [])
        own_golden = any(
            gl["action"] == gp["action"] and _locators_match(gl["locator"], gp["expected_locator"], tolerances)
            for gl in own_pool
        )
        # B-100 part 3: the pipeline's own verdict for this criterion (if the
        # harness has one) decides element / page-arrival / unverified. A
        # missing verdict is unverified with a reason, never a best-case guess.
        verdict: dict[str, Any] | None = None
        if verdicts is not None and isinstance(idx, int) and 0 <= idx < len(verdicts):
            verdict = verdicts[idx]
        verification = _classify_verification(own_golden, verdict)
        verification_reason = _verification_reason(own_golden, verdict)
        # t-1183: gate 2 uses a stricter test than the product's own view, and the
        # element the tool says it checked travels with the row so the record can
        # show exactly what was - or was not - verified.
        gate2_verified = _gate2_verified(own_golden, verdict, gp, tolerances)
        checked_element = str((verdict or {}).get("checked") or "")

        if best is None:
            results.append(
                ResolutionResult(
                    action=gp["action"],
                    description=gp["description"],
                    expected_locator=gp["expected_locator"],
                    tolerance_selectors=gp.get("tolerance_selectors", []),
                    generated_locator=None,
                    matched=False,
                    criterion_index=idx,
                    verification=verification,
                    verification_reason=verification_reason,
                    gate2_verified=gate2_verified,
                    checked_element=checked_element,
                )
            )
        else:
            best.verification = verification
            best.verification_reason = verification_reason
            best.gate2_verified = gate2_verified
            best.checked_element = checked_element
            results.append(best)

    return results


def validate_story(
    code: str,
    golden: dict[str, Any],
    generation_duration_s: float = 0.0,
    verdicts: list[dict[str, Any]] | None = None,
    *,
    conditions: list[dict[str, Any]] | None = None,
    per_test_outcomes: dict[str, str] | None = None,
) -> StoryResult:
    """Validate a single story's generated code against its golden key.

    ``verdicts`` is the pipeline's per-criterion verification verdict (B-100),
    in criterion order. When absent, gate 2 reports every non-golden criterion
    as unverified with a reason instead of guessing.

    For the product-path e2e mode, pass ``conditions`` (the SpecAnalyzer
    conditions recorded in the session) and ``per_test_outcomes`` (JUnit
    outcomes by product test name). Product test functions are mapped to
    golden criteria by condition_ref/name, not by a numeric-name regex.

    Returns a StoryResult with all resolution outcomes.
    """
    generated = extract_locators_from_code(code)
    golden_ph = _build_golden_lookup(golden)
    golden_conditions = [str(item) for item in golden.get("conditions", [])]
    if conditions is None:
        generated_per_test = [locs for _, locs in extract_locators_per_test(code)]
        resolutions = _match_generated_to_golden(generated, golden_ph, generated_per_test, verdicts)
        return StoryResult(
            story_id=golden["id"],
            site=golden["site"],
            total_criteria=len(golden_conditions),
            criteria_with_skeletons=extract_test_function_count(code),
            resolutions=resolutions,
            generation_duration_s=generation_duration_s,
            test_resolution_counts=extract_test_resolution_counts(code),
        )

    product_conditions = [
        dict(item.to_dict()) if hasattr(item, "to_dict") else dict(item)
        for item in conditions
        if isinstance(item, dict) or hasattr(item, "to_dict")
    ]
    blocks, test_refs, condition_tests = map_product_tests_to_conditions(code, product_conditions)
    locators_by_test = dict(extract_locators_per_test(code))
    outcomes = {str(k): str(v) for k, v in (per_test_outcomes or {}).items()}

    # Map each golden criterion to its product condition and tests. Prefer an
    # exact text match; fall back to the condition id expected by position
    # only when the product condition at that index matches by token.
    def _norm_text(value: str) -> str:
        cleaned = re.sub(r"^\d+[.)]\s*", "", str(value or "").strip())
        return re.sub(r"\s+", " ", cleaned).strip().lower()

    condition_by_text = {_norm_text(str(c.get("text") or "")): c for c in product_conditions}
    criterion_test_names: list[str] = []
    criterion_outcomes: list[str] = []
    per_test_locators: list[list[dict[str, str]]] = []
    conditions_covered = 0
    for index, condition_text in enumerate(golden_conditions):
        key = _norm_text(condition_text)
        product_condition = condition_by_text.get(key)
        if product_condition is None and index < len(product_conditions):
            candidate = product_conditions[index]
            if _condition_token(str(candidate.get("id") or ".")) == f"tc01_{index + 1:02d}":
                product_condition = candidate
        cid = str(product_condition.get("id") or "") if product_condition else ""
        names = list(condition_tests.get(cid, [])) if cid else []
        if names:
            conditions_covered += 1
        criterion_test_names.append(names[0] if names else "")
        test_outcome = ""
        if names:
            values = [outcomes.get(name, "") for name in names]
            if any(value in ("FAILED", "ERROR") for value in values):
                test_outcome = "FAILED"
            elif any(value == "SKIPPED" for value in values):
                test_outcome = "SKIPPED"
            elif all(value == "PASSED" for value in values):
                test_outcome = "PASSED"
            else:
                test_outcome = next((value for value in values if value), "")
        criterion_outcomes.append(test_outcome)
        criterion_locators: list[dict[str, str]] = []
        for name in names:
            criterion_locators.extend(locators_by_test.get(name, []))
        per_test_locators.append(criterion_locators)

    # Product verdicts are per test; place each on its golden criterion index.
    verdict_map: dict[str, dict[str, Any]] = {
        str(item.get("test_name") or ""): item for item in (verdicts or []) if isinstance(item, dict)
    }
    max_index = max((int(gp.get("criterion_index") or 0) for gp in golden_ph), default=-1)
    verdicts_by_index: list[dict[str, Any] | None] = [None] * (max_index + 1)
    for index, name in enumerate(criterion_test_names):
        if name and name in verdict_map and index < len(verdicts_by_index):
            verdicts_by_index[index] = verdict_map[name]
    ordered_verdicts: list[dict[str, Any]] = [item or {} for item in verdicts_by_index]
    resolutions = _match_generated_to_golden(generated, golden_ph, per_test_locators, ordered_verdicts)

    conditions_info: list[dict[str, Any]] = []
    for condition in product_conditions:
        cid = str(condition.get("id") or "")
        names = list(condition_tests.get(cid, []))
        item = dict(condition)
        item["test_names"] = names
        item["covered"] = bool(names)
        item["outcomes"] = {name: outcomes.get(name, "") for name in names}
        conditions_info.append(item)

    return StoryResult(
        story_id=golden["id"],
        site=golden["site"],
        total_criteria=len(product_conditions) or len(golden_conditions),
        criteria_with_skeletons=conditions_covered,
        resolutions=resolutions,
        generation_duration_s=generation_duration_s,
        test_resolution_counts=extract_test_resolution_counts(code),
        conditions_total=len(product_conditions) or len(golden_conditions),
        conditions_covered=conditions_covered,
        conditions=conditions_info,
        criterion_test_names=criterion_test_names,
        criterion_outcomes=criterion_outcomes,
        conditions_aligned=len(product_conditions) == len(golden_conditions),
        tests_generated=len(blocks),
    )


def load_verdict_map(path: Path) -> dict[str, list[dict[str, Any]]]:
    """Load the harness verification verdicts written beside the tests (B-100).

    The harness writes one file per run:
    ``{"generated_at": ..., "stories": {"eval-001": [verdict, ...]}}``. A
    missing or malformed file returns ``{}`` -- every story then reports
    ``unverified`` with a reason, which is the honest answer.
    """
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError, OSError:
        return {}
    stories = payload.get("stories")
    if not isinstance(stories, dict):
        return {}
    return {
        str(story_id): [verdict for verdict in verdicts if isinstance(verdict, dict)]
        for story_id, verdicts in stories.items()
        if isinstance(verdicts, list)
    }


def validate_dataset(
    dataset_dir: Path,
    code_map: dict[str, str],
    durations: dict[str, float] | None = None,
    verdict_map: dict[str, list[dict[str, Any]]] | None = None,
) -> list[StoryResult]:
    """Validate all stories in a dataset directory against captured code.

    Args:
        dataset_dir: Path to scripts/eval/dataset/
        code_map: dict mapping story_id (e.g. 'eval-001') to generated code string
        durations: optional dict mapping story_id to generation duration in seconds
        verdict_map: optional dict mapping story_id to its per-criterion
            verification verdicts (B-100). Missing stories report unverified.

    Returns:
        List of StoryResult, one per story.
    """
    results: list[StoryResult] = []
    durations = durations or {}
    verdict_map = verdict_map or {}

    for golden_file in sorted(dataset_dir.glob("*.json")):
        golden = load_golden_key(golden_file)
        story_id = golden["id"]
        code = code_map.get(story_id)
        if code is None:
            results.append(
                StoryResult(
                    story_id=story_id,
                    site=golden["site"],
                    total_criteria=len(golden.get("conditions", [])),
                    criteria_with_skeletons=0,
                )
            )
            continue

        results.append(
            validate_story(
                code=code,
                golden=golden,
                generation_duration_s=durations.get(story_id, 0.0),
                verdicts=verdict_map.get(story_id),
            )
        )

    return results


# ---------------------------------------------------------------------------
# The two-page schema (t-1303, d-0149)
# ---------------------------------------------------------------------------

#: Actions whose placeholder has no element to select, so they carry no target.
_NO_TARGET_ACTIONS = ("GOTO", "URL")


def _locator_url(placeholder: dict[str, Any]) -> str:
    """The URL a URL-shaped placeholder names, from its locator ("" when none).

    A GOTO's locator IS the URL; a URL assertion wraps it in
    ``expect(page).to_have_url("...")``. Both are read here so the gate can
    compare the locator with ``outcome_page`` without a second field.
    """
    locator = str(placeholder.get("expected_locator") or "")
    match = _URL_IN_ASSERT_RE.search(locator)
    return match.group(1) if match else locator.strip()


def check_page_schema(golden: dict[str, Any]) -> list[str]:
    """Every way one golden file can break the target/outcome split.

    ``target_page`` is the page whose DOM holds the element (the resolver pool).
    ``outcome_page`` is the page the step must reach (the arrival check). One
    field used to carry both, and each consumer read it the other way (t-1303),
    so the rules below are the schema that keeps the two facts apart:

    * every placeholder carries both keys, and never the old single one;
    * a GOTO or a URL assertion has no element: ``target_page`` is empty, and
      ``outcome_page`` must be the same URL its locator names;
    * a FILL, CLICK or ASSERT has an element: ``target_page`` is required;
    * a page-kind ASSERT is proved by arriving, so its ``outcome_page`` is
      required; an element-kind ASSERT may leave it equal to the target.

    Messages are named by story, criterion and description so a failure reads as
    "eval-008 c3 go to the transfer page: ..." rather than "invalid file".
    """
    problems: list[str] = []
    story = str(golden.get("id") or "?")
    for crit in golden.get("golden_resolutions") or []:
        index = crit.get("criterion_index")
        kind = str(crit.get("criterion_kind") or "element")
        for ph in crit.get("placeholders") or []:
            action = str(ph.get("action") or "")
            label = f"{story} c{index} {ph.get('description') or '(no description)'}"
            if "expected_page" in ph:
                problems.append(
                    f"{label}: carries the retired field 'expected_page' instead of target_page/outcome_page"
                )
            has_target = "target_page" in ph
            has_outcome = "outcome_page" in ph
            if not (has_target and has_outcome):
                problems.append(f"{label}: missing {'target_page' if not has_target else 'outcome_page'}")
                continue
            target = str(ph.get("target_page") or "").strip()
            outcome = str(ph.get("outcome_page") or "").strip()
            # A URL assertion is recognised by its classification OR by its
            # locator: a golden that names `to_have_url(...)` but forgets the
            # expected_type is still asserting a URL, and must not be told it
            # needs an element target.
            url_kind = (
                str(ph.get("expected_type") or "") == "url_assertion"
                or action in _NO_TARGET_ACTIONS
                or str(ph.get("expected_locator") or "").strip().startswith("expect(page).to_have_url")
            )

            if action in _NO_TARGET_ACTIONS or url_kind:
                if target:
                    problems.append(
                        f"{label}: {action or 'URL assertion'} has no element to select, so target_page must be empty (got {target})"
                    )
                if not outcome:
                    problems.append(
                        f"{label}: {action or 'URL assertion'} must name outcome_page - the URL it must reach"
                    )
                    continue
                named = _locator_url(ph)
                if named and _normalise_url(named) != _normalise_url(outcome):
                    problems.append(f"{label}: outcome_page {outcome} is not the URL its locator names ({named})")
                continue

            if not target:
                problems.append(f"{label}: {action or 'placeholder'} has an element, so target_page is required")
            if action == "ASSERT" and kind == "page" and not outcome:
                problems.append(f"{label}: a page-kind ASSERT is proved by arriving, so outcome_page is required")
    return problems
