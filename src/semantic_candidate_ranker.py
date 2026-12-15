"""Constrained LLM ranking for shortlisted placeholder candidates.

B-020: Extended to support assertion-type selection for ASSERT actions.
When action is ASSERT, the LLM returns both the best candidate and the
Playwright assertion type (toBeVisible, toHaveText, toContainText, etc.).
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)

#: Default hard limit (seconds) for a resolution LLM call. Previously the
#: limit was hard-coded at 45s, which is too short on a loaded server and
#: silently produced flat-0% eval scores (`generated_locator=None`).
#: See docs/sessions/2026-08-18_llm_model_ab_investigation.md §10.
#: Configurable via AITEST_RESOLUTION_TIMEOUT so a thinking-ON A/B leg can
#: raise it fairly (thinking models are ~2-3x slower per resolution call;
#: a too-short timeout silently re-introduces the None->0% confound it was
#: raised to 120s to fix). Default 120.0 — constant in code unless overridden.
DEFAULT_RESOLUTION_TIMEOUT: float = float(os.getenv("AITEST_RESOLUTION_TIMEOUT", "120.0"))


def _is_timeout_error(exc: BaseException) -> bool:
    """True if ``exc`` (or anything in its cause chain) is a timeout.

    ``LLMClient.generate`` wraps provider errors in ``RuntimeError``, so the
    underlying httpx timeout may sit one level down the cause chain.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (TimeoutError, httpx.TimeoutException)):
            return True
        current = current.__cause__ or current.__context__
    return False


class AsyncGeneratorLike(Protocol):
    """Minimal protocol for async text generation used by the ranker."""

    async def generate(
        self,
        prompt: str,
        timeout: int = 300,
        system_prompt: str | None = None,
        *,
        enable_thinking: bool | None = None,
    ) -> str:
        """Generate text from a prompt."""
        ...


# B-020: Valid assertion types the LLM can return.
ASSERTION_TYPES = frozenset(
    {
        "toBeVisible",
        "toHaveText",
        "toContainText",
        "toHaveCount",
        "toBeDisabled",
        "toBeEnabled",
        "toBeChecked",
        "toBeEmpty",
        "toHaveValue",
        "toHaveClass",
        "toHaveAttribute",
    }
)


class SemanticCandidateRanker:
    """Use an LLM to rank a tiny candidate list without inventing selectors.

    B-020: For ASSERT actions, the LLM also selects the assertion type
    and optional expected value, enabling the code postprocessor to
    generate the correct Playwright assertion.
    """

    SYSTEM_PROMPT = (
        "You are ranking already-scraped UI candidates for Playwright test generation. "
        "Never invent selectors, URLs, or new candidates. "
        "Choose only from the numbered candidates provided. "
        "Return compact JSON only."
    )

    def __init__(
        self,
        generator: AsyncGeneratorLike | None = None,
        *,
        timeout: float = DEFAULT_RESOLUTION_TIMEOUT,
        enable_thinking: bool | None = False,
        cache: Any | None = None,
    ) -> None:
        # Phase 6h — LLM-call cache for the expensive resolution calls (spec
        # §5.10). A subtle sentinel: ``cache=None`` means "use the env default"
        # (AITEST_LLM_CACHE, on by default); pass ``cache=LLMCache(enabled=False)``
        # or set AITEST_LLM_CACHE=0 to disable. Wrapping the generator here
        # (instead of editing the two call sites) keeps the cache transparent:
        # a hit returns byte-identical text (temp 0) and the timeout/error
        # handling below is untouched.
        if cache is None:
            from src.llm_cache import LLMCache

            self._cache = LLMCache()
        else:
            self._cache = cache
        if generator is not None and self._cache.enabled:
            from src.llm_cache import CachingGenerator

            # Only wrap a **real** client (LLMClient exposes ``.model``) — test
            # fakes / stubs without model identity stay unwrapped so recording
            # and timeout tests observe the generator directly.
            if hasattr(generator, "model") and not isinstance(generator, CachingGenerator):
                generator = CachingGenerator(generator, self._cache)
        self.generator = generator
        self.timeout = timeout
        # Explicit pipeline decision (2026-08-18): resolution is a structured
        # pick-from-candidates task — on thinking models the thinking phase
        # consumed the response budget / blew the call timeout for zero gain.
        # Default is ``False`` (thinking off). ``None`` opts back into the
        # model/server default (sends nothing). A thinking-ON leg passes
        # ``True`` explicitly at the construction site (driven by
        # AITEST_ENABLE_THINKING=1). The delivered mode is logged per call by
        # LLMClient, never silent.
        self.enable_thinking = enable_thinking

    async def choose_best_candidate(
        self,
        *,
        action: str,
        description: str,
        current_url: str | None,
        candidates: list[dict[str, Any]],
        previous_steps: list[str] | None = None,
        criterion: str = "",
        expected: str = "",
    ) -> dict[str, Any] | None:
        """Return the best candidate from a short list, or None on failure.

        B-020: Returns additional keys for ASSERT actions:
            - assertion_type: e.g. "toBeVisible", "toHaveText"
            - expected_value: optional, for toHaveText/toContainText/etc.

        Args:
            previous_steps: Compressed list of prior step descriptions,
                e.g. ["FILL: username -> #user-name", "CLICK: login -> #login-button"].
        """
        if self.generator is None or not candidates:
            return None
        if len(candidates) == 1:
            result = dict(candidates[0])
            if action == "ASSERT":
                result["assertion_type"] = "toBeVisible"
            return result

        prompt = self._build_prompt(
            action=action,
            description=description,
            current_url=current_url,
            candidates=candidates,
            previous_steps=previous_steps,
            criterion=criterion,
            expected=expected,
        )
        start = time.monotonic()
        try:
            raw = await self.generator.generate(
                prompt,
                timeout=int(self.timeout),
                system_prompt=self.SYSTEM_PROMPT,
                enable_thinking=self.enable_thinking,
            )
        except Exception as exc:
            elapsed = time.monotonic() - start
            if _is_timeout_error(exc):
                logger.warning(
                    "Resolution LLM call TIMED OUT after %.1fs (limit %.0fs) for %s %r — "
                    "placeholder scored as unresolved (None); this is a failure, not a model result",
                    elapsed,
                    self.timeout,
                    action,
                    description,
                )
            else:
                logger.warning(
                    "Resolution LLM call failed after %.1fs for %s %r: %s",
                    elapsed,
                    action,
                    description,
                    exc,
                )
            return None

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return None

        selected_index = payload.get("selected_index")
        if not isinstance(selected_index, int):
            return None
        if not (0 <= selected_index < len(candidates)):
            return None

        result = dict(candidates[selected_index])

        # B-020: Extract assertion metadata for ASSERT actions
        if action == "ASSERT":
            assertion_type = payload.get("assertion_type", "toBeVisible")
            if assertion_type not in ASSERTION_TYPES:
                assertion_type = "toBeVisible"
            result["assertion_type"] = assertion_type
            result["expected_value"] = payload.get("expected_value")

        return result

    async def choose_best_candidates_batch(
        self,
        *,
        items: list[dict[str, Any]],
    ) -> list[dict[str, Any] | None]:
        """Batch-resolve multiple placeholder-candidate sets in one LLM call.

        Each item in ``items`` should be a dict with keys:
            - action: str
            - description: str
            - candidates: list of candidate dicts

        Returns a list of the same length, where each entry is the selected
        candidate dict (or None if batch resolution failed).
        """
        if self.generator is None or not items:
            return [None] * len(items)

        # Quick path: handle items with 0 or 1 candidates without LLM
        results: list[dict[str, Any] | None] = []
        batch_items: list[tuple[int, dict[str, Any]]] = []

        for i, item in enumerate(items):
            candidates = item.get("candidates", [])
            if not candidates:
                results.append(None)
            elif len(candidates) == 1:
                result = dict(candidates[0])
                if item.get("action") == "ASSERT":
                    result["assertion_type"] = "toBeVisible"
                results.append(result)
            else:
                results.append(None)  # placeholder, will fill from batch
                batch_items.append((i, item))

        if not batch_items:
            return results

        # Build batch prompt
        prompt = self._build_batch_prompt(batch_items)
        start = time.monotonic()
        try:
            raw = await self.generator.generate(
                prompt,
                timeout=int(self.timeout),
                system_prompt=self.SYSTEM_PROMPT,
                enable_thinking=self.enable_thinking,
            )
        except Exception as exc:
            elapsed = time.monotonic() - start
            batch_desc = "; ".join(f"{item.get('action')} {item.get('description')!r}" for _, item in batch_items)
            if _is_timeout_error(exc):
                logger.warning(
                    "Batch resolution LLM call TIMED OUT after %.1fs (limit %.0fs) — %d placeholder(s) "
                    "scored as unresolved (None): %s",
                    elapsed,
                    self.timeout,
                    len(batch_items),
                    batch_desc,
                )
            else:
                logger.warning(
                    "Batch resolution LLM call failed after %.1fs — %d placeholder(s) unresolved: %s — %s",
                    elapsed,
                    len(batch_items),
                    batch_desc,
                    exc,
                )
            return results

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return results

        batch_results = payload.get("results", [])
        if not isinstance(batch_results, list):
            return results

        for entry in batch_results:
            idx = entry.get("id")
            selected_index = entry.get("selected_index")
            if not isinstance(idx, int) or not isinstance(selected_index, int):
                continue
            if idx < 0 or idx >= len(items):
                continue
            candidates = items[idx].get("candidates", [])
            if selected_index < 0 or selected_index >= len(candidates):
                continue
            result = dict(candidates[selected_index])
            if items[idx].get("action") == "ASSERT":
                result["assertion_type"] = entry.get("assertion_type", "toBeVisible")
                result["expected_value"] = entry.get("expected_value")
            results[idx] = result

        return results

    @staticmethod
    def _build_prompt(
        *,
        action: str,
        description: str,
        current_url: str | None,
        candidates: list[dict[str, Any]],
        previous_steps: list[str] | None = None,
        criterion: str = "",
        expected: str = "",
    ) -> str:
        """Return a compact ranking prompt for the candidate shortlist."""
        candidate_lines: list[str] = []
        for index, candidate in enumerate(candidates):
            candidate_lines.append(
                json.dumps(
                    {
                        "index": index,
                        "selector": str(candidate.get("selector", "")).strip(),
                        "text": str(candidate.get("text", "")).strip(),
                        "role": str(candidate.get("role", "")).strip(),
                        "data_test": str(candidate.get("data_test", "")).strip(),
                        "href": str(candidate.get("href", "")).strip(),
                        "classes": str(candidate.get("classes", "")).strip(),
                        "placeholder": str(candidate.get("placeholder", "")).strip(),
                        "alt": str(candidate.get("alt", "")).strip(),
                        "accessible_name": str(candidate.get("accessible_name", "")).strip(),
                    }
                )
            )

        # B-020: Build previous steps context block
        steps_block = ""
        if previous_steps:
            steps_lines = "\n".join(f"  - {step}" for step in previous_steps)
            steps_block = f"Previous steps in this test:\n{steps_lines}\n\n"

        # B-020: Assertion type instructions for ASSERT actions
        if action == "ASSERT":
            assertion_instructions = (
                "\nAssertion type: Pick the best Playwright assertion.\n"
                "Options: toBeVisible, toHaveText, toContainText, toHaveCount,\n"
                "  toBeDisabled, toBeEnabled, toBeChecked, toBeEmpty, toHaveValue.\n"
                "- Use toBeVisible for 'X is visible' / 'page loaded' assertions.\n"
                "- Use toHaveText when exact text is expected.\n"
                "- Use toContainText when partial text should be present.\n"
                "- Use toHaveCount for 'N items' assertions.\n"
                "- Use toBeDisabled/toBeEnabled for interactive state.\n"
                "- Use toBeChecked for checkboxes/radio buttons.\n"
                "- Use toBeEmpty for empty containers/lists.\n"
                "- Use toHaveValue for input field values.\n"
                "If toHaveText/toContainText/toHaveValue, set expected_value to the text/value.\n"
                "If toHaveCount, set expected_value to the number (as an integer).\n"
            )
            return_json = (
                '\nReturn JSON like {"selected_index": 1, "assertion_type": "toBeVisible", '
                '"expected_value": null, "reason": "short reason"}'
            )
        else:
            assertion_instructions = ""
            return_json = '\nReturn JSON like {"selected_index": 1, "reason": "short reason"}'

        criterion_block = ""
        if criterion or expected:
            criterion_block = f"Criterion (the claim this check must prove): {criterion}\nExpected result: {expected}\n"
        return (
            f"Action: {action}\n"
            f"Requirement: {description}\n"
            f"{criterion_block}"
            f"Current page URL: {current_url or ''}\n"
            f"{steps_block}"
            "Choose the single best candidate for this step.\n"
            "Prefer semantic evidence over navigation chrome.\n"
            "For ASSERT, prefer content that proves the requirement.\n"
            "For CLICK, prefer the control that advances the intended journey.\n"
            f"{assertion_instructions}"
            "Candidates:\n" + "\n".join(candidate_lines) + return_json
        )

    @staticmethod
    def _build_batch_prompt(batch_items: list[tuple[int, dict[str, Any]]]) -> str:
        """Build a batch prompt for multiple placeholder-candidate groups.

        The LLM returns JSON with a "results" array, one entry per placeholder:
            {"results": [{"id": 0, "selected_index": 1, ...}, ...]}
        """
        placeholder_blocks: list[str] = []
        for idx, item in batch_items:
            action = item.get("action", "CLICK")
            description = item.get("description", "")
            candidates = item.get("candidates", [])

            candidate_lines: list[str] = []
            for ci, candidate in enumerate(candidates):
                candidate_lines.append(
                    json.dumps(
                        {
                            "index": ci,
                            "selector": str(candidate.get("selector", "")).strip(),
                            "text": str(candidate.get("text", "")).strip(),
                            "role": str(candidate.get("role", "")).strip(),
                            "alt": str(candidate.get("alt", "")).strip(),
                        }
                    )
                )

            assertion_field = ""
            if action == "ASSERT":
                assertion_field = ', "assertion_type": "toBeVisible", "expected_value": null'

            item_payload: dict[str, Any] = {
                "id": idx,
                "action": action,
                "description": description,
            }
            if item.get("criterion") or item.get("expected"):
                item_payload["criterion"] = item.get("criterion", "")
                item_payload["expected"] = item.get("expected", "")
            item_payload["candidates"] = candidate_lines

            placeholder_blocks.append(
                json.dumps(item_payload) + f'\nReturn: {{"id": {idx}, "selected_index": <int>{assertion_field}}}'
            )

        return (
            "Batch ranking: for each placeholder below, pick the best candidate.\n"
            "Return ONE JSON object with a 'results' array.\n"
            "For ASSERT actions, also set assertion_type and expected_value.\n"
            "Prefer semantic evidence over navigation chrome.\n\n"
            + "\n\n".join(placeholder_blocks)
            + '\n\nReturn JSON: {"results": [{"id": 0, "selected_index": 1, ...}, ...]}'
        )
