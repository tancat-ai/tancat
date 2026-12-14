"""Report when one field has been bound to several criteria (t-1656).

The Qwen4 eval lost 9 of 18 placeholders to one habit: ``#addressLine1`` answering
the postcode, the scheme, the NCD years and the overnight location. A person would
meet the page, see six address fields, let the test fail, learn, and add the steps.
The product must imitate that - **tell them**, and let them decide. It must never
guess the field count: the skeleton has not seen the DOM, so a plan that names four
address meanings is not wrong, it is incomplete.

This module is that telling, and nothing else:

- after resolution, every use already carries its **final selector**. Group the
  field uses (``FILL``) by that selector **and the page it resolved on**; when one
  field on one page serves two or more uses whose criterion text differs materially,
  it is a reuse. ``#email`` on two pages is two ordinary fields, not one reused one;
- the criterion is the **text**, not the placeholder id. Two steps that say the same
  thing on the same field are a repeat, not a reuse;
- a repeated ``CLICK`` or two ``ASSERT``\\ s on one element are not reported: a button
  pressed for two criteria and two checks on one element are ordinary, and reporting
  them would bury the case that matters;
- it is a **report**. The emitted code, the skips, the counts and the outcome are
  exactly what they were without it. No gate, no auto-added condition, no splitting.

The words live here once, so the CLI, the Scrape Summary, the UI, the artifacts and
the evidence sidecar cannot drift apart.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "FIELD_ACTIONS",
    "REUSE_ADVICE",
    "SelectorReuse",
    "find_selector_reuses",
    "report_lines",
    "selector_of",
]

#: The actions that put a value into a field. A repeated ``CLICK`` or two ``ASSERT``
#: uses on one element are ordinary and are deliberately not reported.
FIELD_ACTIONS = frozenset({"FILL"})

#: The one sentence a tester reads after the per-selector lines. It names both
#: continuations and the reason, and it decides nothing for them.
REUSE_ADVICE = (
    "The page may ask for more fields than this plan has: add the missing fields as "
    "steps at the plan gate, or split this into its own requirement."
)

#: How many criteria a single line names before it summarises the rest.
_NAMED_CRITERIA = 3


@dataclass(frozen=True)
class SelectorReuse:
    """One field, on one page, that answers more than one criterion."""

    selector: str
    criteria: tuple[str, ...]
    tests: tuple[str, ...] = ()
    page: str = ""

    @property
    def count(self) -> int:
        """How many different criteria this one field is bound to."""
        return len(self.criteria)

    def line(self) -> str:
        """The one line a tester reads: the count, the field, the page, the criteria."""
        named = "; ".join(self.criteria[:_NAMED_CRITERIA])
        if self.count > _NAMED_CRITERIA:
            named += f"; and {self.count - _NAMED_CRITERIA} more"
        where = f" on {self.page}" if self.page else ""
        return f"Reused field: '{self.selector}'{where} answers {self.count} different criteria ({named})."

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-friendly form, sentences included, for an artifact."""
        return {
            "selector": self.selector,
            "page": self.page,
            "count": self.count,
            "criteria": list(self.criteria),
            "tests": list(self.tests),
            "line": self.line(),
            "advice": REUSE_ADVICE,
        }


def selector_of(resolved_value: str) -> str | None:
    """Return the final selector behind a resolved value, or ``None`` when it is not one.

    A resolved element value is ``repr(selector)``. A skip, a URL, an empty value and
    anything that does not parse as a string are not selectors.
    """
    text = (resolved_value or "").strip()
    if not text or text.startswith("pytest.skip"):
        return None
    try:
        value = ast.literal_eval(text)
    except ValueError, SyntaxError, MemoryError, RecursionError:
        return None
    if not isinstance(value, str):
        return None
    selector = value.strip()
    if not selector or "://" in selector:
        return None
    return selector


def _criterion_key(description: str) -> str:
    """Normalise a criterion's text for comparison: case, spacing, trailing stops.

    Two uses that differ only in case or whitespace are the same criterion; two that
    say different things are not, whatever their placeholder ids happen to be.
    """
    return " ".join((description or "").split()).strip(" .;,").casefold()


def find_selector_reuses(
    line_resolutions: Mapping[int, Sequence[tuple[Any, ...]]],
    owner_of_line: Callable[[int], str | None],
    *,
    field_actions: frozenset[str] = FIELD_ACTIONS,
) -> list[SelectorReuse]:
    """Group the resolved field uses by (page, final selector) and return the reused ones.

    Args:
        line_resolutions: Line number -> the resolved uses on it. Each entry is
            ``(token, action, resolved_value, description, fill_value, page_url,
            assertion_type)``, the shape the resolver already keeps.
        owner_of_line: The test that owns a line, so a report can say where the
            reuse sits. ``None`` is tolerated - the reuse is still real.
        field_actions: Which actions count as binding a field.

    Returns:
        One :class:`SelectorReuse` per field on one page serving two or more
        materially different criteria, in the order each pair first appeared. Empty
        when nothing is reused.
    """
    order: list[tuple[str, str]] = []
    criteria: dict[tuple[str, str], dict[str, str]] = {}
    tests: dict[tuple[str, str], list[str]] = {}

    for line_number in sorted(line_resolutions):
        for entry in line_resolutions[line_number]:
            action = str(entry[1] if len(entry) > 1 else "")
            if action not in field_actions:
                continue
            resolved_value = str(entry[2] if len(entry) > 2 else "")
            description = str(entry[3] if len(entry) > 3 else "")
            page = str(entry[5] if len(entry) > 5 else "").strip()
            selector = selector_of(resolved_value)
            if selector is None:
                continue
            key = _criterion_key(description)
            if not key:
                continue
            reuse_key = (page, selector)
            if reuse_key not in criteria:
                order.append(reuse_key)
                criteria[reuse_key] = {}
                tests[reuse_key] = []
            criteria[reuse_key].setdefault(key, " ".join(description.split()))
            owner = owner_of_line(line_number)
            if owner and owner not in tests[reuse_key]:
                tests[reuse_key].append(owner)

    reuses: list[SelectorReuse] = []
    for page, selector in order:
        named = list(criteria[(page, selector)].values())
        if len(named) < 2:
            continue
        reuses.append(
            SelectorReuse(
                selector=selector,
                criteria=tuple(named),
                tests=tuple(tests[(page, selector)]),
                page=page,
            )
        )
    return reuses


def report_lines(reuses: Sequence[SelectorReuse]) -> list[str]:
    """Return the lines a tester reads: one per reused selector, then the advice."""
    if not reuses:
        return []
    return [reuse.line() for reuse in reuses] + [REUSE_ADVICE]
