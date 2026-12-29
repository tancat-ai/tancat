"""Spec Analyzer module to derive TestConditions from a test specification."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from src.llm_client import LLMClient

ConditionType = Literal["happy_path", "boundary", "negative", "exploratory", "regression", "ambiguity"]

# B-062: a wrapped prose story rarely contains the quantity hints below; these
# describe its common shape (a long blob of several distinct checks) so the
# deterministic 1:1 path lets it through to the LLM splitter instead.
MULTI_CONCERN_MIN_CHARS = 200
MULTI_CONCERN_TEST_VERBS = ("check", "verify", "should", "shows", "links", "can be")

# B-063: how many consecutive non-numbered, non-empty, non-bullet lines a
# numbered criteria list may be interrupted by (group headings, an isolated
# sentence) before the interruption is treated as a genuine new section.
NUMBERED_LIST_BREAK_STREAK = 3
ConditionSrc = Literal["ai", "manual", "automation"]
ConditionIntent = Literal[
    "element_presence",
    "element_behavior",
    "state_assertion",
    "journey_step",
    "journey_outcome",
]


def infer_condition_intent(text: str) -> ConditionIntent:
    """Infer the best-fit generation intent for a test condition."""
    lowered = " ".join(part for part in text.lower().replace("_", " ").split() if part)

    if any(phrase in lowered for phrase in ("go to checkout", "go to cart", "open cart", "open checkout")):
        return "journey_step"
    if any(phrase in lowered for phrase in ("check out", "checkout successfully", "place order", "complete purchase")):
        return "journey_outcome"
    if any(
        phrase in lowered
        for phrase in ("added correctly", "is added", "is in cart", "updated correctly", "contains", "summary")
    ):
        return "state_assertion"
    if any(word in lowered for word in ("visible", "displayed", "shown", "present")):
        return "element_presence"
    if any(word in lowered for word in ("click", "select", "choose", "open", "navigate", "add to cart", "remove")):
        return "element_behavior"
    return "journey_step"


def single_condition_warning(spec_text: str, conditions: list[TestCondition]) -> str | None:
    """B-062 option C: warn when a long story collapses to a single condition.

    Returns a short user-facing warning so a "one test for a whole page" result
    is not mistaken for a correct one, or None when no warning is warranted
    (several conditions were derived, or the story is short enough that one
    condition is plausible).
    """
    if len(conditions) != 1:
        return None
    if len((spec_text or "").strip()) <= MULTI_CONCERN_MIN_CHARS:
        return None
    return (
        "Only 1 requirement was derived from this story. If it describes several distinct "
        "checks, list them as numbered acceptance criteria (1. ..., 2. ..., plus a "
        "(Total: N criteria) line) so each one becomes its own requirement."
    )


# Action steps: the criterion tells the user what to do. Expected must state a
# clean, visible result after the step - never garbage and never an invented
# page navigation for a button click. When no reliable outcome can be derived,
# return None and keep the criterion text.
_ACTION_VERB_PATTERN = (
    r"click|tap|press|select|choose|open|navigate(?:\s+to)?|go\s+to|visit|"
    r"enter|type|fill(?:\s+in)?|submit|save|search(?:\s+for)?|upload|toggle|expand|"
    r"collapse|add|remove|log\s*in|login|sign\s*in|hover"
)
_ACTION_CLAUSE_RE = re.compile(
    rf"(?:^|[,;]\s*|\b(?:and|then)\s+)(?P<verb>{_ACTION_VERB_PATTERN})\b",
    re.IGNORECASE,
)
_ACTION_VERB_RE = re.compile(rf"\b({_ACTION_VERB_PATTERN})\b", re.IGNORECASE)
_OUTCOME_CLAUSE_RE = re.compile(
    r"\b(?:verify|check|ensure|confirm)\s+(?:that\s+)?(.+)$",
    re.IGNORECASE,
)
_JOINED_ACTION_RE = re.compile(
    rf"\b(?:and|then)\s+(?:{_ACTION_VERB_PATTERN})\b",
    re.IGNORECASE,
)
_LOCATION_SPLIT_RE = re.compile(
    r"\s+(?:in|on|at|under|inside|from|for|with)\s+the\s+",
    re.IGNORECASE,
)
_ARTICLE_RE = re.compile(r"^(?:the|a|an|your)\s+", re.IGNORECASE)
_PREPOSITION_RE = re.compile(
    r"^(?:over|on|onto|into|to|at|in|from|for|with|up|down)\s+",
    re.IGNORECASE,
)
_FIELD_TARGET_RE = re.compile(r"\b(?:in|into|on)\s+(?:the\s+)?(.+)$", re.IGNORECASE)
_CLAUSE_BREAK_RE = re.compile(r"\s+(?:and|then)\s+|\s*[,;]\s*", re.IGNORECASE)
_KIND_WORDS = (
    "menu item",
    "link",
    "button",
    "tab",
    "option",
    "checkbox",
    "field",
    "input",
    "box",
    "item",
    "page",
    "section",
)
_NAVIGATION_ACTION_VERBS = {"navigate", "navigate to", "go to", "visit", "open"}
_PRESS_ACTION_VERBS = {"click", "tap", "press"}
_INPUT_ACTION_VERBS = {"enter", "type", "fill", "fill in", "search", "search for", "upload"}
_SAVE_ACTION_VERBS = {"submit"}
_SELECT_ACTION_VERBS = {"select", "choose"}
_LOGIN_ACTION_VERBS = {"log in", "login", "sign in"}


def _normalise_verb(raw: str) -> str:
    return " ".join(raw.lower().split())


def _strip_kind(phrase: str) -> tuple[str, str]:
    """Split a trailing widget/kind word off an object phrase."""
    cleaned = phrase.strip()
    for kind in _KIND_WORDS:
        suffix = " " + kind
        if cleaned.casefold().endswith(suffix) and len(cleaned) > len(suffix) + 1:
            return cleaned[: -len(suffix)].strip(), kind
    return cleaned, ""


def _clean_object(phrase: str, *, keep_location: bool = False) -> tuple[str, str]:
    """Return (object noun phrase, kind word) with articles/prepositions removed."""
    text = _CLAUSE_BREAK_RE.split(phrase.strip(), maxsplit=1)[0]
    text = text.strip().strip(",;:!?").rstrip(".").strip()
    if not keep_location:
        text = _LOCATION_SPLIT_RE.split(text, maxsplit=1)[0].strip()
    while True:
        updated = _ARTICLE_RE.sub("", text, count=1).strip()
        updated = _PREPOSITION_RE.sub("", updated, count=1).strip()
        if updated == text:
            break
        text = updated
    obj, kind = _strip_kind(text)
    return obj.strip(), kind


def _action_clauses(text: str) -> list[tuple[str, str]]:
    """Return (verb, trailing phrase) for every clause-leading action verb.

    Only verbs at the start of the text or after a comma/semicolon/and/then
    count, so words inside a noun ("search box") or a URL ("login") are not
    mistaken for actions.
    """
    matches = list(_ACTION_CLAUSE_RE.finditer(text))
    clauses: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        rest = text[match.end() : end]
        rest = re.split(r"\s*[;!?]\s*|\.(?=\s|$)", rest, maxsplit=1)[0]
        clauses.append((_normalise_verb(match.group("verb")), rest))
    return clauses


def _verify_clause_outcome(text: str) -> str | None:
    """Return the outcome stated by a verify/check/ensure/confirm clause, else None."""
    match = _OUTCOME_CLAUSE_RE.search(text)
    if not match:
        return None
    outcome = match.group(1).strip().rstrip(".").strip()
    if not outcome:
        return None
    # "check the cart page and click checkout" is still an action list, not an outcome.
    if _JOINED_ACTION_RE.search(outcome):
        return None
    return outcome


def _action_outcome(text: str) -> str | None:
    """Derive a clean observable outcome for an action-step criterion, else None."""
    verify_outcome = _verify_clause_outcome(text)
    if verify_outcome:
        return verify_outcome
    clauses = _action_clauses(text)
    if len(clauses) != 1:
        # Zero or several actions: no single reliable outcome; keep the text.
        return None
    verb, rest = clauses[0]
    if verb in _LOGIN_ACTION_VERBS:
        return "The user is signed in and the account content is visible"

    if verb in _INPUT_ACTION_VERBS:
        field_match = _FIELD_TARGET_RE.search(rest)
        raw_target = field_match.group(1) if field_match else rest
        obj, kind = _clean_object(raw_target, keep_location=field_match is not None)
        if not obj or kind not in {"field", "input", "box"}:
            return None
        return f"The {obj} {kind} accepts the input and shows the entered value"

    obj, kind = _clean_object(rest)
    if not obj:
        return None
    if obj.casefold().startswith(("http://", "https://")):
        # Keep URL-navigation criteria as written rather than baking a URL into copy.
        return None

    if verb in _NAVIGATION_ACTION_VERBS:
        if kind == "page":
            return f"The {obj} page opens and its content is visible"
        if verb == "open":
            return f"The {obj} opens and its content is visible"
        return f"The {obj} page opens and its content is visible"

    if verb in _PRESS_ACTION_VERBS:
        if kind in {"link", "tab", "menu item"}:
            return f"The {obj} page opens and its content is visible"
        if kind == "button":
            # Do not invent a page for a button; say only that it responds.
            return f"The {obj} button responds"
        return None

    if verb in _SELECT_ACTION_VERBS:
        if kind == "checkbox":
            return f"The {obj} checkbox is selected and its value is shown"
        return f"The {obj} option is selected and its value is shown"

    if verb in _SAVE_ACTION_VERBS:
        return f"The {obj} is submitted"

    if verb == "expand":
        if kind == "section":
            return f"The {obj} section opens and its content is visible"
        return f"The {obj} opens and its content is visible"

    if verb == "collapse":
        if kind == "section":
            return f"The {obj} section closes"
        return f"The {obj} closes"

    if verb == "hover":
        return f"The {obj} responds to hover"

    return None


def expected_from_criterion(text: str) -> str:
    """Return the criterion's expected result, never the generic placeholder."""
    raw = re.sub(r"^\d+[.)]\s*", "", str(text or "")).strip()
    if not raw:
        return ""
    match = re.search(r"(?:->\s*)?expected\s*[:\-]\s*(.+)$", raw, re.IGNORECASE)
    if match:
        return match.group(1).strip().rstrip(".")
    outcome = _action_outcome(raw)
    if outcome:
        return outcome
    return raw.rstrip(".")


def observable_expected(text: str, expected: str) -> str:
    """Return an Expected value that does not merely repeat the Condition text.

    When an action-step criterion carries a copied Expected, derive the visible
    outcome after the action instead. A literal Expected that already differs
    from the Condition is always preserved.
    """
    txt = str(text or "").strip()
    exp = str(expected or "").strip().rstrip(".")
    if not txt:
        return exp
    if not exp:
        return _action_outcome(txt) or ""
    if exp.casefold() == txt.rstrip(".").casefold():
        return expected_from_criterion(txt)
    return exp


@dataclass
class TestCondition:
    """A single verifiable condition derived from spec analysis."""

    __test__ = False

    id: str  # e.g., BC01.02
    type: ConditionType
    text: str
    expected: str
    source: str
    flagged: bool = False
    src: ConditionSrc = "ai"
    intent: ConditionIntent = "journey_step"

    def to_dict(self) -> dict:
        """Return dict representation."""
        return {
            "id": self.id,
            "type": self.type,
            "text": self.text,
            "expected": self.expected,
            "source": self.source,
            "flagged": self.flagged,
            "src": self.src,
            "intent": self.intent,
        }


class SpecAnalyzer:
    """Analyzes specifications to derive explicit test conditions."""

    SYSTEM_PROMPT = """You are an expert QA Test Analyst.
Your task is to analyze the provided feature specification and derive a comprehensive list of test conditions.
You must perform four analysis steps mentally, then output a JSON array of test conditions:
1. Extract business rules (logic statements, thresholds, constraints).
2. Map boundary values (at-limit, below-limit, above-limit).
3. Surface ambiguities (spec gaps where behaviour is undefined).
4. Derive specific test conditions.

SPLITTING RULES (CRITICAL):
- If the requirement expresses MULTIPLE DISTINCT CONCERNS — a main journey PLUS separate
  questions or limits ("how many items can I add", "maximum quantity"), comma-separated or
  "and"-joined concern lists, or multiple sentences each stating a different goal — generate
  ONE condition PER CONCERN.
- Do NOT collapse distinct concerns into a single happy_path condition.
- A main journey (browse -> add to cart -> review cart -> checkout -> purchase) is ONE
  happy_path condition; separate limit questions become their own boundary conditions.
- Use "boundary" for limit/threshold questions (max items, max quantity, minimums, limits).
- DO NOT skip, merge, or omit any concern. Enumerate them all with distinct ids.

The condition types are:
- `happy_path` (valid input, all rules pass)
- `boundary` (value at exactly the rule limit and +/-1 unit either side)
- `negative` (invalid input, error path)
- `exploratory` (tester-added, not spec-derivable, e.g. stress test)
- `regression` (parameterised automation, cross-boundary combinations)
- `ambiguity` (spec gap requiring product owner clarification before sign-off)

Output ONLY valid JSON matching this schema:
[
  {
    "id": "A unique ID string like 'TC01.01'",
    "type": "happy_path|boundary|negative|exploratory|regression|ambiguity",
    "text": "Plain English description of the test condition (the action or check)",
    "expected": "Plain English observable outcome/state you can see AFTER the action (for example 'Menu page opens with items visible') - NEVER repeat the text value",
    "source": "The specific spec clause that drove this condition",
    "flagged": boolean (true if type is ambiguity, false otherwise),
    "src": "ai",
    "intent": "element_presence|element_behavior|state_assertion|journey_step|journey_outcome"
  }
]
No markdown fences around the JSON. No conversational text.
- "text" states the action or check; "expected" states the visible result after it (e.g. "Menu page opens with items visible"). NEVER copy "text" into "expected".
- "source" must be a SHORT plain label (e.g. "User Story", "AC 1"). NEVER quote the spec text verbatim.
- Do NOT use double-quote characters inside any string value — paraphrase instead of quoting.
CRITICAL: Do NOT output trailing commas. The JSON must be strictly valid."""

    def __init__(self, llm_client: LLMClient | None = None) -> None:
        """Initialize with an LLM client."""
        self.llm_client = llm_client or LLMClient()

    def analyze(self, spec_text: str) -> list[TestCondition]:
        """Analyze spec text and return list of test conditions."""
        if not spec_text or not spec_text.strip():
            return []

        # If the user already provided explicit, numbered acceptance criteria, prefer
        # a deterministic mapping (one condition per criterion) over speculative LLM
        # expansion. This keeps the generator aligned with user intent/baselines.
        explicit_criteria, _criteria_source = self._extract_numbered_criteria(spec_text)
        # B-027 regression: ``parse_requirements_text`` wraps unstructured input as a
        # single numbered item ("1. <whole story>"). A single item carrying
        # multi-concern signals is almost certainly that wrapping — route it to the
        # LLM path (SPLITTING RULES prompt) so distinct concerns become separate
        # conditions instead of a deterministic 1:1 mapping.
        # B-062: a wrapped multi-line story extracts only its FIRST line as the
        # single item, and that line may carry no signal on its own — so when
        # exactly one item was extracted, also check the full spec text (the
        # wrapped blob appears in it in full).
        if len(explicit_criteria) == 1 and (
            self._has_multi_concern_signal(explicit_criteria[0]) or self._has_multi_concern_signal(spec_text)
        ):
            explicit_criteria = []
        if explicit_criteria:
            conditions: list[TestCondition] = []
            for idx, text in enumerate(explicit_criteria, start=1):
                conditions.append(
                    TestCondition(
                        id=f"TC01.{idx:02d}",
                        type="happy_path",
                        text=text,
                        expected=expected_from_criterion(text),
                        source=f"Acceptance Criteria {idx}",
                        flagged=False,
                        src="manual",
                        intent=infer_condition_intent(text),
                    )
                )
            return conditions

        prompt = f"Analyze the following specification:\n\n{spec_text}"

        try:
            # We use generate_test (or direct generation) to get the response string.
            response = self.llm_client.generate_test(prompt=prompt, system_prompt=self.SYSTEM_PROMPT, timeout=300)
            conditions = self._parse_response(response)
        except Exception as e:
            # Retry once with a JSON-correctness correction. LLMs commonly embed
            # unescaped quotes when quoting story text verbatim inside a value.
            correction = (
                prompt
                + "\n\nCORRECTION: Your previous answer was not valid JSON. "
                + "Do NOT embed double-quote characters inside any string value — paraphrase, do not quote verbatim. "
                + 'Keep "source" short. Output ONLY valid JSON.'
            )
            try:
                response = self.llm_client.generate_test(
                    prompt=correction,
                    system_prompt=self.SYSTEM_PROMPT,
                    timeout=300,
                )
                conditions = self._parse_response(response)
            except Exception as retry_exc:
                raise RuntimeError(f"Spec analysis failed: {str(retry_exc)}") from e

        # Safety net: if the LLM collapsed a multi-concern requirement into a single
        # happy_path condition, split conservatively on sentence boundaries so the
        # tester still gets distinct concerns to review (B-027 — naive comma-splitting
        # was reverted as too aggressive; this never splits mid-sentence).
        if self._collapsed_multi_concern(conditions, spec_text):
            fallback = self._conservative_sentence_split(spec_text)
            if fallback:
                return self._fallback_conditions(fallback)
        return conditions

    @staticmethod
    def _has_multi_concern_signal(text: str) -> bool:
        """Return True when the text hints at multiple distinct test concerns."""
        lowered = (text or "").lower()
        if any(
            hint in lowered
            for hint in (
                "maximum",
                "max quantity",
                "max items",
                "how many",
                " max ",
                "limit",
                " at least ",
                " at most ",
            )
        ):
            return True
        # B-062: the default customer shape — a long wrapped prose story listing
        # several checks — carries no quantity words at all. A long blob, or a
        # coordinating list carrying several test verbs, is multi-concern too.
        if len(lowered) > MULTI_CONCERN_MIN_CHARS:
            return True
        if lowered.count(",") >= 2 and sum(1 for verb in MULTI_CONCERN_TEST_VERBS if verb in lowered) >= 2:
            return True
        return False

    @staticmethod
    def _conservative_sentence_split(text: str) -> list[str] | None:
        """Split a single-blob requirement into distinct concern sentences.

        Conservative by design: splits on sentence boundaries only (never
        mid-sentence commas), so narrative journeys stay whole. Returns None
        when the text is atomic, already structured, or has no multi-concern
        signal. This is a fallback for LLM collapse — the LLM is the primary
        splitter (the naive comma-splitter of B-027 was reverted as too
        aggressive for exactly this reason).
        """
        text = (text or "").strip()
        if not text:
            return None
        # Structured input (numbered/bulleted) is handled by the numbered path.
        if re.search(r"^\s*(\d+[.)]|[-*])\s+", text, re.M):
            return None
        if not SpecAnalyzer._has_multi_concern_signal(text):
            return None
        # Strip the wrapper labels build_test_plan prepends ("User Story:" etc.).
        cleaned = re.sub(r"(?im)^\s*(?:user story|acceptance criteria)\s*:?\s*$", "", text)
        sentences = [
            sentence.strip()
            for sentence in re.split(r"(?<=[.!?])\s+|\n+", cleaned)
            if sentence.strip() and len(sentence.strip()) > 2
        ]
        if len(sentences) <= 1:
            return None
        return sentences

    @staticmethod
    def _collapsed_multi_concern(conditions: list[TestCondition], spec_text: str) -> bool:
        """Return True when the LLM collapsed a multi-concern requirement to one condition."""
        return (
            len(conditions) == 1
            and conditions[0].type == "happy_path"
            and SpecAnalyzer._has_multi_concern_signal(spec_text)
        )

    @classmethod
    def _fallback_conditions(cls, sentences: list[str]) -> list[TestCondition]:
        """Build conditions from a conservative sentence split."""
        conditions: list[TestCondition] = []
        for idx, sentence in enumerate(sentences, start=1):
            ctype: ConditionType = "boundary" if SpecAnalyzer._has_multi_concern_signal(sentence) else "happy_path"
            conditions.append(
                TestCondition(
                    id=f"TC01.{idx:02d}",
                    type=ctype,
                    text=sentence,
                    expected=expected_from_criterion(sentence),
                    source=f"Concern {idx}",
                    flagged=False,
                    src="manual",
                    intent=infer_condition_intent(sentence),
                )
            )
        return conditions

    @staticmethod
    def _extract_numbered_criteria(spec_text: str) -> tuple[list[str], str]:
        """Extract numbered acceptance criteria lines from spec_text.

        Returns (items, source) where source is "numbered" (explicit list),
        "unstructured" (split from vague input), or "none" (no items found).
        """
        text = (spec_text or "").strip()
        if not text:
            return [], "none"

        # Try to isolate the acceptance criteria section if present.
        # Handles common headings:
        # - "## Acceptance Criteria"
        # - "Acceptance Criteria:"
        ac_match = re.search(r"(?im)^\s*(?:##\s*)?acceptance criteria\s*:?\s*$", text)
        if ac_match:
            section = text[ac_match.end() :]
        else:
            section = text

        criteria: list[str] = []
        streak = 0  # consecutive prose lines since the last numbered line
        for line in section.splitlines():
            m = re.match(r"^\s*(\d+)\.\s+(.*\S)\s*$", line)
            if m:
                criteria.append(m.group(2).strip())
                streak = 0
                continue
            if criteria and line.strip() and not line.lstrip().startswith("-"):
                # B-063: a single heading or prose line between numbered criteria
                # (group headings like "IMAGES", an isolated sentence) must not
                # end the list — that silently truncated headed criteria sets. Only
                # a genuine new section (several consecutive prose lines) does.
                # Blank lines and bullets are list-structural: they neither
                # interrupt nor extend the streak.
                streak += 1
                if streak >= NUMBERED_LIST_BREAK_STREAK:
                    break

        # Return criteria as-is — no comma splitting.
        # Criteria should match what the user wrote exactly.
        return criteria, "numbered" if criteria else "none"

    def _parse_response(self, response: str) -> list[TestCondition]:
        """Parse LLM JSON response into TestCondition objects."""
        json_str = self._extract_json_array_text(response)
        json_str = self._repair_common_json_issues(json_str)

        if not json_str:
            raise RuntimeError("LLM returned empty or whitespace response")

        try:
            data = json.loads(json_str)
            if not isinstance(data, list):
                raise ValueError("Expected a JSON array of conditions")

            conditions = []
            for i, item in enumerate(data):
                item_dict: dict[str, Any] = item if isinstance(item, dict) else {}
                ctype = item_dict.get("type", "happy_path")
                # Ensure type is valid
                if ctype not in ["happy_path", "boundary", "negative", "exploratory", "regression", "ambiguity"]:
                    ctype = "happy_path"

                raw_text = str(item_dict.get("text", "Unknown condition"))
                conditions.append(
                    TestCondition(
                        id=str(item_dict.get("id", f"COND.{i + 1:02d}")),
                        type=ctype,  # type: ignore
                        text=raw_text,
                        expected=observable_expected(raw_text, str(item_dict.get("expected", "Pass"))),
                        source=str(item_dict.get("source", "Implicit")),
                        flagged=bool(item_dict.get("flagged", ctype in ("ambiguity", "exploratory"))),
                        src=str(item_dict.get("src", "ai")),  # type: ignore[arg-type]
                        intent=self._normalise_intent(item_dict.get("intent"), str(item_dict.get("text", ""))),
                    )
                )
            return conditions
        except json.JSONDecodeError as e:
            # Fallback: try to salvage individual objects even if the array is malformed.
            salvaged = self._try_parse_objects_from_array(json_str)
            # Only accept salvage when every detected object block was recovered —
            # partial salvage silently drops conditions (an LLM embedding quotes in
            # one value corrupts that object). Prefer raising so the caller's retry
            # produces a clean response.
            object_block_count = len(re.findall(r"\{[\s\S]*?\}", json_str))
            if salvaged and len(salvaged) == object_block_count:
                return salvaged

            preview = json_str[:600].replace("\n", "\\n")
            raise RuntimeError(f"Failed to parse LLM response as JSON: {e}\nResponse was: {preview}...") from e

    @staticmethod
    def _extract_json_array_text(raw: str) -> str:
        """Return the best-effort JSON array substring from the LLM response."""
        if not raw:
            return ""

        # Prefer fenced JSON blocks if present.
        match = re.search(r"```(?:json)?\s*([\s\S]+?)\s*```", raw)
        text = match.group(1) if match else raw
        text = text.strip()
        if not text:
            return ""

        # If the model added preamble/epilogue, extract the first [...] region.
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            return text[start : end + 1].strip()
        return text

    @staticmethod
    def _repair_common_json_issues(text: str) -> str:
        """Attempt to repair common JSON mistakes from LLM output.

        Repairs:
        - Trailing commas before } or ]
        - Unquoted object keys: { id: "TC01" } -> { "id": "TC01" }
        - Single quotes in simple cases
        - Raw newlines inside quoted strings
        """
        cleaned = (text or "").strip()
        if not cleaned:
            return ""

        # Remove trailing commas (most common).
        cleaned = re.sub(r",\s*([\]}])", r"\1", cleaned)

        # Quote unquoted keys in objects.
        cleaned = re.sub(r"([{\[,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*):", r'\1"\2"\3:', cleaned)

        # Replace single-quoted keys/strings when it looks safe (no embedded quotes).
        cleaned = re.sub(r"(?<!\\)'([^'\\]*)'", r'"\1"', cleaned)

        # Escape raw newlines within JSON strings (invalid in strict JSON).
        cleaned = SpecAnalyzer._escape_newlines_inside_strings(cleaned)

        return cleaned

    @staticmethod
    def _escape_newlines_inside_strings(text: str) -> str:
        out: list[str] = []
        in_string = False
        escape = False
        for ch in text:
            if escape:
                out.append(ch)
                escape = False
                continue
            if ch == "\\":
                out.append(ch)
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                out.append(ch)
                continue
            if in_string and ch in {"\n", "\r"}:
                out.append("\\n")
                continue
            out.append(ch)
        return "".join(out)

    @staticmethod
    def _normalise_intent(raw_intent: Any, text: str) -> ConditionIntent:
        """Return a validated condition intent, falling back to heuristic inference."""
        valid_intents: set[str] = {
            "element_presence",
            "element_behavior",
            "state_assertion",
            "journey_step",
            "journey_outcome",
        }
        intent = str(raw_intent or "").strip()
        if intent in valid_intents:
            return intent  # type: ignore[return-value]
        return infer_condition_intent(text)

    def _try_parse_objects_from_array(self, array_text: str) -> list[TestCondition]:
        """Best-effort parse when the overall JSON array is malformed.

        Extract `{...}` blocks and parse them individually.
        """
        blob = (array_text or "").strip()
        if not blob:
            return []

        # Find candidate object blocks. This is heuristic, but works well for common LLM output.
        object_blocks = re.findall(r"\{[\s\S]*?\}", blob)
        if not object_blocks:
            return []

        parsed_items: list[dict[str, Any]] = []
        for block in object_blocks:
            repaired = self._repair_common_json_issues(block)
            try:
                obj = json.loads(repaired)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                parsed_items.append(obj)

        if not parsed_items:
            return []

        # Reuse the normal item->TestCondition conversion path by encoding as a JSON array.
        repaired_array = json.dumps(parsed_items)
        data = json.loads(repaired_array)
        if not isinstance(data, list):
            return []

        conditions: list[TestCondition] = []
        for i, item in enumerate(data):
            item_dict: dict[str, Any] = item if isinstance(item, dict) else {}
            ctype = item_dict.get("type", "happy_path")
            if ctype not in ["happy_path", "boundary", "negative", "exploratory", "regression", "ambiguity"]:
                ctype = "happy_path"
            raw_text = str(item_dict.get("text", "Unknown condition"))
            conditions.append(
                TestCondition(
                    id=str(item_dict.get("id", f"COND.{i + 1:02d}")),
                    type=ctype,  # type: ignore
                    text=raw_text,
                    expected=observable_expected(raw_text, str(item_dict.get("expected", "Pass"))),
                    source=str(item_dict.get("source", "Implicit")),
                    flagged=bool(item_dict.get("flagged", ctype == "ambiguity")),
                    src=str(item_dict.get("src", "ai")),  # type: ignore[arg-type]
                )
            )
        return conditions
