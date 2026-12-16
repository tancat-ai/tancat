"""B-100: what each generated test proved, decided where the resolver knows it.

The eval harness (B-093 gate 2) has to *infer* verification strength from the
emitted code alone, because that is all it sees. The emitter knows more: it saw
which page a locator was resolved against, and whether the emitted check is an
element check or a page arrival. This module turns those resolution facts into
one verdict per test -- ``verified by element`` / ``verified by page arrival`` /
``unverified`` plus a reason -- so the evidence bundle can carry the verdict
instead of leaving a reader (or the harness) to guess it.

Pure functions, no I/O. The orchestrator calls :func:`compute_test_verification_verdicts`
once at the emit chokepoint and carries the result into the evidence bundle.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from src.pipeline_models import (
    TestJourney,
    TestResolutionCounts,
    TestVerificationVerdict,
    VerificationStatus,
)

# Page-level containers: an assertion against one of these passes on any page
# of a broken app, so it can never prove a criterion (B-093 gate 2). This guard
# used to live in the harness; when the harness stopped guessing (B-100 part 3)
# it moved here, to the place that decides the verdict, because the evidence
# bundle and every report read this result. Page-specific containers
# (``#cart_contents_container``) are NOT in this list -- those are legitimate
# page markers.
_GLOBAL_CONTAINERS: tuple[str, ...] = (
    "body",
    "html",
    "main",
    "#content",
    "#root",
    "#app",
    "#page",
    ".container",
)


def _unwrap_selector(resolved_value: str) -> str:
    """Return the bare selector from an emitted value (``'#x'`` -> ``#x``)."""
    return resolved_value.strip().strip("'\"").strip()


def is_global_container(locator: str) -> bool:
    """True when a locator targets a page-level container (B-093 gate 2).

    ``body``, ``main``, ``#content`` and friends pass on any page of a broken
    app, so an assertion against one proves nothing about the criterion it was
    resolved for. App chrome (``#page-footer``, ``main-content``) is the same
    shape: t-0547 showed ``#page-footer`` winning an ASSERT, so a hyphen or
    underscore after a container name now also matches. A descendant selector
    (``body > section > h2``) names the CHILD, not the container, so space and
    ``>`` are not boundaries.
    """
    if not locator:
        return False
    low = locator.strip().lower()
    for container in _GLOBAL_CONTAINERS:
        if low == container:
            return True
        if low.startswith(container) and len(low) > len(container) and low[len(container)] in ":[.#-_":
            return True
    return False


@dataclass(frozen=True)
class ResolvedAssertion:
    """One ASSERT placeholder and what the emitter wrote for it.

    ``resolved_value`` is the emitted expression (a selector, a
    ``to_have_url`` call, or a skip), ``assertion_type`` is ``"url"`` for a
    page-arrival assertion, and ``is_page_level`` marks the B-069/B-086/B-088
    page-level families whose skip VALUE the emitter overrides into a real
    structural check.
    """

    description: str
    resolved_value: str
    assertion_type: str | None = None
    page_url: str | None = None
    is_page_level: bool = False
    # t-1908: the criterion the test was generated for, and the facts of the
    # element the resolver chose. When criterion is set, a chosen element that
    # shares no term with the claim is a suspect, not a verification.
    criterion: str = ""
    expected: str = ""
    element_text: str = ""
    element_id: str = ""
    element_label: str = ""
    element_tag: str = ""
    element_section: str = ""
    element_visible: bool | None = None
    #: j-0440: the nearest section heading the element sits under, and the action that preceded
    #: this check in the same test ("CLICK Add to cart"), so the gate compares the criterion
    #: with the element's neighbourhood and not only with its own name.
    element_heading: str = ""
    element_action: str = ""

    @property
    def is_skip(self) -> bool:
        """True when the emitted replacement is a ``pytest.skip`` (no check)."""
        return "pytest.skip" in self.resolved_value

    @property
    def is_page_arrival(self) -> bool:
        """True when the check proves arrival at a page (a URL assertion)."""
        return self.assertion_type == "url" and not self.is_skip

    @property
    def is_global_container_check(self) -> bool:
        """True when the emitted check targets a page-level container.

        The page-level families (count/document/section) are real structural
        checks and are exempt -- only a plain element assertion can target a
        raw container.
        """
        if self.is_page_level:
            return False
        return is_global_container(_unwrap_selector(self.resolved_value))

    @property
    def is_element_check(self) -> bool:
        """True when the emitter wrote a real check against a specific element."""
        if self.is_page_arrival:
            return False
        if self.is_skip and not self.is_page_level:
            return False
        if self.is_global_container_check:
            return False
        return True


#: Words that carry no claim (instruction verbs, articles, skeleton verbs). A
#: criterion and an element "share a term" only on words outside this list.
_CRITERION_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "to",
        "of",
        "and",
        "or",
        "in",
        "on",
        "at",
        "for",
        "with",
        "that",
        "this",
        "it",
        "as",
        "by",
        "from",
        "has",
        "have",
        "had",
        "will",
        "would",
        "should",
        "can",
        "could",
        "may",
        "might",
        "must",
        "not",
        "no",
        "if",
        "then",
        "than",
        "so",
        "such",
        "when",
        "after",
        "before",
        "while",
        "page",
        "screen",
        "user",
        "test",
        "verify",
        "check",
        "checks",
        "checking",
        "ensure",
        "shows",
        "show",
        "shown",
        "displays",
        "display",
        "displayed",
        "visible",
        "appears",
        "appear",
        "present",
        "correct",
        "correctly",
        "successfully",
        "able",
        "site",
        "website",
    }
)

#: An assertion that asks for absence is allowed to target a hidden element.
_ABSENCE_TERMS: tuple[str, ...] = (
    "hidden",
    "not visible",
    "gone",
    "absent",
    "removed",
    "disappear",
    "no longer",
    "closed",
    "close",
    "dismiss",
    "empty",
    "not shown",
    "invisible",
)


def _words(text: str) -> frozenset[str]:
    """Lower-case content words of *text* (3+ chars, no stopwords).

    Camel-case identifiers (``#premiumPrice``, ``successMessage``) are split the
    way ``SemanticMatcher`` splits them, so an id contributes the words it names.
    """
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    split = split.replace("_", " ").replace("-", " ")
    return frozenset(
        word
        for word in re.findall(r"[a-z0-9]+", split.lower())
        if len(word) >= 3 and word not in _CRITERION_STOPWORDS and not word.isdigit()
    )


#: Presentation words: they name the KIND of UI evidence (a message, a toast, the word
#: "success"), not its subject. The gate compares SUBJECTS: a "success message" about a
#: newsletter and one about a cart share every one of these and nothing that matters.
_EVIDENCE_KIND_WORDS: frozenset[str] = frozenset(
    {
        "success",
        "successful",
        "successfully",
        "message",
        "messages",
        "confirmation",
        "confirm",
        "notice",
        "alert",
        "toast",
        "banner",
        "text",
        "label",
        "visible",
        "displayed",
        "appears",
        "appear",
        "present",
        "added",
    }
)


def _own_words(element: ResolvedAssertion) -> frozenset[str]:
    """Words from the element itself: its text, id, aria label, tag and selector."""
    parts = [
        element.element_text,
        element.element_id,
        element.element_label,
        element.element_tag,
        _unwrap_selector(element.resolved_value),
    ]
    return _words(" ".join(str(part or "") for part in parts))


def _section_words(element: ResolvedAssertion) -> frozenset[str]:
    """Words from the section the element sits in: its container text and nearest heading."""
    return _words(" ".join(str(part or "") for part in (element.element_section, element.element_heading)))


def _action_words(element: ResolvedAssertion) -> frozenset[str]:
    """Words from the action that preceded the check ("click Add to cart")."""
    return _words(element.element_action)


def _element_words(element: ResolvedAssertion) -> frozenset[str]:
    """Every word the element's neighbourhood offers for comparison with the criterion."""
    return _own_words(element) | _section_words(element) | _action_words(element)


def criterion_mismatch_reason(element: ResolvedAssertion) -> str | None:
    """Return why a chosen element may not match its criterion, or ``None``.

    t-1908: text overlap is blunt, so this is a suspect state (unverified, with
    the reason), never a hard failure of the test. An empty criterion - an
    older package or a direct caller that passed no condition - skips the check.

    j-0440: the comparison is STRUCTURED, not only the element's own name:

    1. **Section contradiction** - when the element's section (container text and heading)
       names its own subject, and that subject shares none of the criterion's subject words
       (presentation words like "message" or "success" excluded), the element is refused
       even if its own id or label echoes such a word: a newsletter box under a newsletter
       heading never satisfies "added to cart", whatever its class name says.
    2. **Neighbourhood overlap** - the criterion's words are looked for across the element's
       own words, its section, and the action that preceded the check (click Add to cart ->
       cart count / cart page / toast). A term found there satisfies the gate.
    3. **No overlap at all** - refused with the old reason (and "recorded hidden" when it
       is hidden), never a silent green.

    A model judgement is never called here: every input is a recorded fact.
    """
    criterion_words = _words(element.criterion + " " + element.expected)
    if not criterion_words:
        return None
    own = _own_words(element)
    section = _section_words(element)
    action = _action_words(element)
    neighbourhood = own | section | action
    if not neighbourhood:
        return None
    shown = _unwrap_selector(element.resolved_value)
    topics = criterion_words - _EVIDENCE_KIND_WORDS

    # 1. The section names its own subject, and it is not the criterion's.
    if section and topics and not (section & topics) and not (own & topics):
        return (
            f"element may not match the criterion: '{shown}' sits in a section that does not "
            f"match the criterion ({element.criterion!r}): section words "
            f"{sorted(section - _EVIDENCE_KIND_WORDS) or sorted(section)} share nothing with "
            f"{sorted(topics)}"
        )
    # 2. The criterion's words, anywhere in the neighbourhood or the preceding action.
    if criterion_words & neighbourhood:
        return None
    if element.element_visible is False and not any(
        term in (element.criterion + " " + element.description).lower() for term in _ABSENCE_TERMS
    ):
        return (
            f"element may not match the criterion: '{shown}' is recorded hidden and shares "
            f"no term with the criterion ({element.criterion!r})"
        )
    return f"element may not match the criterion: '{shown}' shares no term with the criterion ({element.criterion!r})"


def _global_container_reason(locator: str) -> str:
    """Name the container and why the check proves nothing."""
    return (
        f"assertion targets a global container ('{locator}'), which passes on "
        "any page and proves nothing about this criterion"
    )


def _unresolved_reason(descriptions: Sequence[str], unresolved: int, total: int) -> str:
    """Name the unresolved placeholders and the count -- never return silence."""
    unique = list(dict.fromkeys(description for description in descriptions if description))
    if not unique:
        return f"{unresolved} of {total} placeholders unresolved"
    named = "; ".join(f"'{description}'" for description in unique)
    return f"{unresolved} of {total} placeholders unresolved: {named}"


def compute_test_verification_verdicts(
    journeys: Sequence[TestJourney],
    assertions_by_test: Mapping[str, Sequence[ResolvedAssertion]],
    unresolved_descriptions: Mapping[str, Sequence[str]],
    counts_by_test: Mapping[str, TestResolutionCounts],
    omitted_checks: Mapping[str, Sequence[str]] | None = None,
    refused_actions: Mapping[str, Sequence[str]] | None = None,
) -> list[TestVerificationVerdict]:
    """Return one verdict per journey, in journey order.

    Args:
        journeys: Parsed test functions, one per criterion.
        assertions_by_test: Test name -> resolved ASSERT placeholders.
        unresolved_descriptions: Test name -> descriptions the emitter skipped.
        counts_by_test: Test name -> resolved/unresolved counts (B-097), so the
            reason names the same split the report already shows.
        omitted_checks: t-1915 (d-0305) - test name -> why an ASSERT check was
            not emitted at all (its landing page was never observed). The test
            still runs its observed steps; the verdict says unverified and names
            the reason, instead of skipping the whole test.
        refused_actions: t-1936 - test name -> why a CLICK/FILL was refused
            because its control was recorded hidden or disabled. The emitted
            test skips at that step, so the check after it never ran: the
            verdict is ``unverified`` with that reason, never ``verified``.

    Returns:
        One :class:`TestVerificationVerdict` per journey. An ``unverified``
        verdict always carries a non-empty reason.
    """
    verdicts: list[TestVerificationVerdict] = []
    for journey in journeys:
        name = journey.test_name
        counts = counts_by_test.get(name)
        unresolved = counts.unresolved if counts is not None else 0
        total = counts.total if counts is not None else len(journey.placeholders)
        omitted = [str(reason) for reason in (omitted_checks or {}).get(name, ()) if str(reason).strip()]
        refused = [str(reason) for reason in (refused_actions or {}).get(name, ()) if str(reason).strip()]

        if refused:
            # t-1936: the check after a refused action never runs. Name that
            # reason instead of reading verified_by_element off a dead check.
            verdicts.append(
                TestVerificationVerdict(
                    test_name=name,
                    status=VerificationStatus.UNVERIFIED,
                    reason="; ".join(dict.fromkeys(refused)),
                )
            )
            continue

        if unresolved > 0:
            reason_text = (
                "check not emitted: " + "; ".join(dict.fromkeys(omitted))
                if omitted
                else _unresolved_reason(unresolved_descriptions.get(name, ()), unresolved, total)
            )
            verdicts.append(
                TestVerificationVerdict(
                    test_name=name,
                    status=VerificationStatus.UNVERIFIED,
                    reason=reason_text,
                )
            )
            continue

        assertions = assertions_by_test.get(name, ())
        element = next((a for a in assertions if a.is_element_check), None)
        if element is not None:
            mismatch = criterion_mismatch_reason(element)
            if mismatch is not None:
                verdicts.append(
                    TestVerificationVerdict(
                        test_name=name,
                        status=VerificationStatus.UNVERIFIED,
                        checked=element.resolved_value,
                        page_url=element.page_url or "",
                        reason=mismatch,
                    )
                )
                continue
            verdicts.append(
                TestVerificationVerdict(
                    test_name=name,
                    status=VerificationStatus.VERIFIED_BY_ELEMENT,
                    checked=element.resolved_value,
                    page_url=element.page_url or "",
                )
            )
            continue

        page = next((a for a in assertions if a.is_page_arrival), None)
        if page is not None:
            verdicts.append(
                TestVerificationVerdict(
                    test_name=name,
                    status=VerificationStatus.VERIFIED_BY_PAGE_ARRIVAL,
                    checked=page.resolved_value,
                    page_url=page.page_url or "",
                )
            )
            continue

        # A check that only asserts a global container proves nothing, so it
        # must not read as verified -- and it must say why (B-093 gate 2).
        container = next((a for a in assertions if a.is_global_container_check), None)
        if container is not None:
            verdicts.append(
                TestVerificationVerdict(
                    test_name=name,
                    status=VerificationStatus.UNVERIFIED,
                    reason=_global_container_reason(_unwrap_selector(container.resolved_value)),
                )
            )
            continue

        verdicts.append(
            TestVerificationVerdict(
                test_name=name,
                status=VerificationStatus.UNVERIFIED,
                reason="no element or page-arrival assertion was emitted for this criterion",
            )
        )
    return verdicts


__all__ = [
    "ResolvedAssertion",
    "compute_test_verification_verdicts",
    "criterion_mismatch_reason",
]
