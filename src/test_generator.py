"""Test generation helpers for both direct generation and skeleton-first pipeline flows."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from src.llm_client import LLMClient
from src.prompt_builder import PromptBuilder, build_skeleton_prompt

logger = logging.getLogger(__name__)

_TEST_DEFINITION_RE = re.compile(r"(?m)^\s*def\s+(test_\w+)\s*\(")
_TEST_STEP_RE = re.compile(r"\bevidence_tracker\.")
_EXPECT_CALL_RE = re.compile(r"\bexpect\s*\(")
_ASSERT_RE = re.compile(r"^\s*assert\b", re.MULTILINE)
_HIDE_FAILURE_RE = re.compile(
    r"\bpytest\.skip\s*\(|\bpytest\.mark\.skip(?:if)?\b|\bpytest\.mark\.xfail\b|\bpytest\.xfail\s*\("
)


def _clean_repaired_code(raw: str) -> str:
    """Return model repair text as code, stripping an optional markdown fence."""
    text = (raw or "").strip()
    if not text:
        return ""
    fenced = re.search(r"```(?:python|py)?\s*\n?(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    return text + ("\n" if text else "")


def _repair_surface_problem(original: str, candidate: str) -> str | None:
    """Why *candidate* cannot be accepted as a syntax repair of *original*, or None.

    Failed-beats-skipped: a repair may not delete or rename tests, add a
    skip/xfail, or drop recorded evidence/expect/assert steps to look cleaner.
    """
    if _TEST_DEFINITION_RE.findall(candidate) != _TEST_DEFINITION_RE.findall(original):
        return "repair changed the test functions"
    if len(_HIDE_FAILURE_RE.findall(candidate)) > len(_HIDE_FAILURE_RE.findall(original)):
        return "repair added a skip or xfail"
    for label, pattern in (
        ("evidence_tracker calls", _TEST_STEP_RE),
        ("expect calls", _EXPECT_CALL_RE),
        ("assert statements", _ASSERT_RE),
    ):
        if len(pattern.findall(candidate)) < len(pattern.findall(original)):
            return f"repair removed {label}"
    return None


class TestGenerator:
    """Generate test code and persist it when needed."""

    __test__ = False

    def __init__(
        self,
        client: LLMClient | None = None,
        *,
        output_dir: str | None = None,
        model_name: str | None = None,
        provider_name: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        if output_dir is None:
            from src.storage import get_storage

            output_dir = str(get_storage().generated_tests_dir())
        self.output_dir = output_dir
        self.model_name = model_name or os.environ.get("OLLAMA_MODEL", "qwen3.5:35b")
        self.generated_files: list[str] = []
        self.client = client or LLMClient(
            provider_name=provider_name,
            model=self.model_name,
            base_url=base_url,
            api_key=api_key,
        )
        self._ensure_output_dir()

    def _ensure_output_dir(self) -> None:
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)

    async def generate_skeleton(
        self,
        user_story: str,
        conditions: str,
        target_urls: list[str] | None = None,
        expected_count: int | None = None,
        use_graph: bool = False,
    ) -> str:
        """Generate placeholder-based skeleton code for the intelligent pipeline.

        When ``use_graph=True``, delegates to the multi-agent LangGraph
        workflow (Planner → Generator → Validator).  Otherwise uses the
        original single-call pipeline.

        NOTE (2026-08-01): the LangGraph skeleton workflow is experimental and
        opt-in — the production path is the single-call pipeline. ``langgraph``
        is an optional extra; CI skips graph tests when it is absent.
        B-036 Phase 4: the ``LANGGRAPH_ENABLED`` env gate was removed — pass
        ``use_graph=True`` explicitly to select the graph skeleton path.
        """
        if use_graph:
            return await self._generate_skeleton_langgraph(user_story, conditions, target_urls, expected_count)
        return await self._generate_skeleton_single_call(user_story, conditions, target_urls, expected_count)

    async def _generate_skeleton_single_call(
        self,
        user_story: str,
        conditions: str,
        target_urls: list[str] | None = None,
        expected_count: int | None = None,
    ) -> str:
        """Single-call skeleton generation (original pipeline).

        Prompt assembly uses the PEP 750 t-string PromptBuilder
        (``src/prompt_builder.py``): trusted static structure stays separate
        from untrusted interpolated values, per-field transforms are applied
        at render time, and the structured audit entry (which fields, which
        values, what was truncated) is logged separately from the prompt text.
        """
        urls = target_urls or []
        known_urls_block = "\n".join(f"- {url}" for url in urls) if urls else "- No URLs were supplied."
        count_note = (
            f"\n\nIMPORTANT: You must generate exactly {expected_count} test functions (one per criterion)."
            if expected_count
            else ""
        )
        rendered = PromptBuilder(
            build_skeleton_prompt(
                user_story=user_story,
                conditions=conditions,
                known_urls_block=known_urls_block,
                expected_count=expected_count,
            )
        ).render()
        # Structured audit trail — the LLM gets the text, the store gets the
        # metadata (fields, truncation, static-vs-dynamic split).
        logger.debug("llm_call=generate_skeleton fields=%s", rendered.to_log_entry())
        prompt = rendered.text + count_note
        # Explicit pipeline decision (2026-08-18): skeleton generation is a
        # structured-output task. On thinking models (Qwen3.6/3.8) the
        # thinking phase exhausts the max_tokens budget and returns EMPTY
        # content — the root cause of the `got=0` generation retry loops.
        # With thinking off the same call is deterministic and ~10x faster.
        # Default is off; AITEST_ENABLE_THINKING=1 opts into a thinking-ON leg.
        # The delivered mode is logged per call by LLMClient, never silent.
        from src.llm_client import enable_thinking_default

        return await self.client.generate(prompt, enable_thinking=enable_thinking_default())

    async def repair_generated_code(
        self,
        code: str,
        error: str,
        *,
        max_attempts: int = 1,
    ) -> tuple[str, str]:
        """Bounded model repair of generated code that failed syntax validation.

        Returns ``(repaired_code, note)``. Returns ``("", reason)`` when no attempt
        produced valid Python that keeps every test function and its recorded steps
        (failed-beats-skipped: a repair never adds a skip or removes a test).
        """
        from src.code_validator import validate_python_syntax

        if max_attempts <= 0:
            return "", "repair disabled"
        last_reason = "no repair attempt made"
        for attempt in range(1, max_attempts + 1):
            prompt = (
                "Fix the Python syntax error in this generated Playwright pytest file.\n\n"
                f"Syntax error: {error}\n\n"
                "Return ONLY the corrected complete Python file, no markdown fences and no explanation.\n"
                "Keep every test function name and every recorded step. Do not delete, combine, skip, "
                "xfail or weaken tests. Use synchronous pytest style: "
                "def test_name(page: Page, evidence_tracker):.\n\n"
                f"Current file:\n```python\n{code}\n```\n"
            )
            try:
                raw = await self.client.generate(prompt, enable_thinking=False)
            except TypeError:
                try:
                    raw = await self.client.generate(prompt)
                except Exception as exc:
                    last_reason = f"repair call failed: {exc}"
                    logger.warning("Generated-code repair attempt %d failed: %s", attempt, exc)
                    continue
            except Exception as exc:
                last_reason = f"repair call failed: {exc}"
                logger.warning("Generated-code repair attempt %d failed: %s", attempt, exc)
                continue
            candidate = _clean_repaired_code(raw)
            if not candidate:
                last_reason = "repair returned empty code"
                continue
            syntax_error = validate_python_syntax(candidate)
            if syntax_error is not None:
                last_reason = f"repair candidate is still invalid Python: {syntax_error}"
                continue
            surface_problem = _repair_surface_problem(code, candidate)
            if surface_problem is not None:
                last_reason = surface_problem
                continue
            return candidate, f"model repair attempt {attempt} fixed the syntax error"
        return "", last_reason

    async def _generate_skeleton_langgraph(
        self,
        user_story: str,
        conditions: str,
        target_urls: list[str] | None = None,
        expected_count: int | None = None,
    ) -> str:
        """Multi-agent LangGraph skeleton generation (Phase 1c)."""
        try:
            from src.agents.graph import SkeletonGraph  # noqa: PLC0415
        except ImportError as exc:
            raise ImportError(
                "langgraph package is not installed. "
                "Install with: uv sync --group langgraph  "
                "or pass use_graph=False for single-call mode."
            ) from exc

        count = expected_count or 0
        graph = SkeletonGraph(self.client)
        result = await graph.run(
            user_story=user_story,
            conditions=conditions,
            target_urls=target_urls,
            expected_test_count=count,
        )
        if result["validation_errors"] and not result["skeleton_code"]:
            raise RuntimeError(
                f"LangGraph skeleton generation failed after retries: {'; '.join(result['validation_errors'])}"
            )
        return result["skeleton_code"]
