"""Buyer-path end-to-end evaluation (j-0480 / t-2080 spec).

The static eval freezes scraped pages and captured code; this mode instead drives
the product path a buyer gets:

    SpecAnalyzer -> reviewed conditions -> per-condition generation -> package
    -> evidence tracker -> PipelineRunService execution

with a real local model, on the golden dataset, in an isolated temp environment.
It records in the same ``eval_runs`` + ``eval_criteria`` SQLite tables under
``run_group`` / ``repeat_group``. The local-model route is manual/pre-release;
the bounded staging UAT workflow calls this module with the opencode-go cloud
model (one repeat, public mock/eval sites only). Unit tests inject fake
product/execution callables.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_EVAL_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _EVAL_DIR.parent.parent
for _path in (_EVAL_DIR, _PROJECT_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from eval_criteria import criterion_outcome, load_criteria  # noqa: E402
from eval_metrics import HarnessReport, StoryResult, count_false_greens  # noqa: E402
from golden_validator import load_golden_key, validate_story  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_E2E_REPEATS = 3
DEFAULT_PROVIDER = "openai-local"
DEFAULT_MODEL_URL = "http://127.0.0.1:8080/v1"
SAMPLE_DOCS_STORY_ID = "eval-005"
SAMPLE_DOCS_SITE = "lv_insurance"
SAMPLE_DOCS_DIR = _PROJECT_ROOT / "docs" / "rag_corpus" / "sample_docs"
E2E_OK = "ok"
E2E_MODEL_UNAVAILABLE = "model_unavailable"
E2E_GENERATION_ERROR = "generation_error"
E2E_PACKAGE_MISSING = "package_missing"
E2E_RUN_ERROR = "run_error"

#: Metric names compared for the e2e baseline (higher is better unless marked).
_HIGHER_IS_BETTER = (
    "conditions_covered",
    "tests_generated",
    "tests_executed",
    "tests_passed",
    "resolution_accuracy",
    "criteria_coverage_pct",
)
_LOWER_IS_BETTER = ("false_positives", "tests_failed", "tests_errors", "tests_skipped")


class E2EModelUnavailableError(RuntimeError):
    """No local model server answered the preflight."""


class E2EError(RuntimeError):
    """A story's product-path e2e run could not complete."""


class E2EPackageMissingError(E2EError):
    """The product path recorded no package directory (or no saved test path)."""


class E2ERunError(E2EError):
    """The product execution stage raised or its outcome could not be read."""


def _e2e_status_for_exception(exc: BaseException) -> str:
    """Map a stage exception to the explicit run-health status it records."""
    if isinstance(exc, E2EModelUnavailableError):
        return E2E_MODEL_UNAVAILABLE
    if isinstance(exc, E2EPackageMissingError):
        return E2E_PACKAGE_MISSING
    if isinstance(exc, E2ERunError):
        return E2E_RUN_ERROR
    return E2E_GENERATION_ERROR


@dataclass
class E2EConfig:
    """Settings for one e2e repeat-group run."""

    dataset_dir: Path
    db_path: Path
    run_group: str = ""
    repeats: int = DEFAULT_E2E_REPEATS
    repeat_group: str = ""
    story_filter: str = ""
    provider: str = DEFAULT_PROVIDER
    model_name: str = ""
    model_url: str = DEFAULT_MODEL_URL
    evidence_dir: Path | None = None
    work_root: Path | None = None
    pytest_timeout: float = 700.0
    settings_declared: dict[str, Any] = field(default_factory=dict)
    # Declared value from --rag-store; the leg records the MEASURED store string.
    rag_store: str | None = None
    # Port for the localhost mock-site server (product mock datasets use 8781).
    mock_port: int = 8781
    # Injectable for unit tests; None selects the real product path.
    product_runner: Callable[..., Any] | None = None
    executor: Callable[..., Any] | None = None
    preflight: Callable[[E2EConfig], dict[str, Any]] | None = None
    rag_preparer: Callable[..., Any] | None = None


@dataclass
class _StoryOutcome:
    result: StoryResult
    code: str
    generation_verdicts: list[dict[str, Any]]
    per_test_outcomes: dict[str, str]
    conditions: list[dict[str, Any]]
    package_dir: str = ""
    log_output: str = ""
    rag_info: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Model endpoint preflight and isolated environment
# ---------------------------------------------------------------------------


def _model_origin(base_url: str) -> str:
    base = (base_url or DEFAULT_MODEL_URL).strip().rstrip("/")
    if base.endswith("/v1"):
        return base[: -len("/v1")]
    return base


def _preflight_headers(config: E2EConfig) -> dict[str, str]:
    """Headers for the model preflight, mirroring what the product sends.

    The opencode-go gateway requires its bearer key and the product's two
    attribution headers (``x-opencode-client`` and ``x-opencode-session``).
    The key is never included in an error message or log line.
    """
    provider = (config.provider or "").strip().lower()
    if provider != "opencode-go":
        return {}
    key = os.environ.get("OPENCODE_GO_API_KEY", "").strip()
    if not key:
        raise E2EModelUnavailableError(
            "The opencode-go preflight needs an API key. Set OPENCODE_GO_API_KEY "
            "(and pass --model-url / --model) and run again."
        )
    headers: dict[str, str] = {}
    try:
        from src.llm_headers import default_headers

        headers.update(default_headers("opencode-go"))
    except Exception:
        # A header-config problem must not hide the clear missing-key message;
        # the product provider will report its own header refusal on the turn.
        pass
    headers["Authorization"] = f"Bearer {key}"
    return headers


def preflight_model_endpoint(config: E2EConfig, timeout: float = 5.0) -> dict[str, Any]:
    """Confirm one model endpoint answers; return its identity/settings.

    Never starts or stops a server. Raises :class:`E2EModelUnavailableError`
    with one sentence when nothing answers.
    """
    base = (config.model_url or DEFAULT_MODEL_URL).strip().rstrip("/")
    models_url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
    origin = _model_origin(base)
    headers = _preflight_headers(config)
    ids: list[str] = []
    try:
        models_request = urllib.request.Request(models_url, headers=headers)
        with urllib.request.urlopen(models_request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, list):
            ids = [str(item.get("id") or "") for item in data if isinstance(item, dict)]
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise E2EModelUnavailableError(
            f"No model server answered at {base} (/v1/models failed: {exc}). "
            "Start the endpoint or check --model-url; the e2e eval never starts a model."
        ) from exc
    props: dict[str, Any] = {}
    try:
        props_request = urllib.request.Request(f"{origin}/props", headers=headers)
        with urllib.request.urlopen(props_request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict):
                props = payload
    except OSError, urllib.error.URLError, ValueError:
        props = {}
    served = config.model_name or next((item for item in ids if item.strip()), "")
    backend = "llama.cpp" if ("default_generation_settings" in props or "model_path" in props) else "openai-compatible"
    return {
        "base_url": base,
        "origin": origin,
        "backend": backend,
        "models": ids,
        "served_model": served,
        "props": props,
    }


@contextlib.contextmanager
def isolated_e2e_environment(
    root: Path,
    workspace: str = "e2e",
    *,
    pytest_timeout: float = 700.0,
    rag_diagnostics_path: Path | None = None,
) -> Iterator[Path]:
    """Give one story a fresh temp home/storage and restore everything after."""
    root = Path(root).resolve()
    for sub in ("home", "appdata", "localappdata", "temp"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    keys = (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "TMPDIR",
        "TANCAT_STORAGE_ROOT",
        "AITEST_STORAGE_ROOT",
        "TANCAT_WORKSPACE",
        "AITEST_ENFORCE_FREE_TIER",
        "TANCAT_LICENCE_FILE",
        "AITEST_LLM_TEMPERATURE",
        "PIPELINE_TEST_TIMEOUT",
        # Fresh-customer RAG defaults: RAG on, all parts on, no external overrides.
        "RAG_ENABLED",
        "RAG_GOLDEN",
        "RAG_DOC_CHUNKS",
        "RAG_LEARNED",
        "RAG_NEGATIVES",
        "AI059_DISABLE_AUTO_LEARN",
        "AI059_RAG_DIAGNOSTICS_PATH",
    )
    previous = {name: os.environ.get(name) for name in keys}
    os.environ.update(
        {
            "HOME": str(root / "home"),
            "USERPROFILE": str(root / "home"),
            "APPDATA": str(root / "appdata"),
            "LOCALAPPDATA": str(root / "localappdata"),
            "TEMP": str(root / "temp"),
            "TMP": str(root / "temp"),
            "TMPDIR": str(root / "temp"),
            "TANCAT_STORAGE_ROOT": str(root / "storage"),
            "AITEST_STORAGE_ROOT": str(root / "storage"),
            "TANCAT_WORKSPACE": workspace,
            "AITEST_ENFORCE_FREE_TIER": "0",
            "TANCAT_LICENCE_FILE": str(root / "no-licence.json"),
            "AITEST_LLM_TEMPERATURE": "0.0",
            "PIPELINE_TEST_TIMEOUT": str(int(pytest_timeout)),
            "RAG_ENABLED": "1",
            "RAG_GOLDEN": "1",
            "RAG_DOC_CHUNKS": "1",
            "RAG_LEARNED": "1",
            "RAG_NEGATIVES": "1",
            "AI059_DISABLE_AUTO_LEARN": "0",
            "AI059_RAG_DIAGNOSTICS_PATH": str(rag_diagnostics_path) if rag_diagnostics_path is not None else "",
        }
    )
    from src import storage as storage_mod

    storage_mod.reset_storage()
    storage_mod.init_storage(root=Path(os.environ["TANCAT_STORAGE_ROOT"]), workspace=workspace)
    try:
        yield root
    finally:
        storage_mod.reset_storage()
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# ---------------------------------------------------------------------------
# Default product path and execution
# ---------------------------------------------------------------------------


async def default_product_runner(golden: dict[str, Any], config: E2EConfig, session: Any) -> None:
    """Call ui_pipeline.run_pipeline exactly as the headless product path does."""
    from src.ui_pipeline import run_pipeline

    await run_pipeline(
        user_story=str(golden.get("user_story") or ""),
        criteria="\n".join(str(item) for item in golden.get("conditions", []) or []),
        provider=config.provider,
        provider_base_url=config.model_url,
        model_name=config.model_name,
        target_urls=[str(golden.get("base_url") or "")],
        consent_mode="auto-dismiss",
        pom_mode=False,
        session=session,
    )


def default_executor(package_dir: Path, config: E2EConfig) -> Any:
    """Execute a generated package through the product's one run service."""
    from src.pipeline_run_service import PipelineRunService

    return PipelineRunService().run_saved_test(str(package_dir))


# ---------------------------------------------------------------------------
# Customer RAG preparation (t-2092)
# ---------------------------------------------------------------------------


def story_rag_profile(golden: dict[str, Any]) -> str:
    """Which customer's RAG store this story models.

    ``bundled`` = no documents fed (fresh install); ``sample_docs`` = the
    document-fed eval-005 (lv_insurance) customer whose project-authored sample
    documents are ingested.
    """
    story_id = str(golden.get("id") or "").strip()
    site = str(golden.get("site") or "").strip().lower()
    if story_id == SAMPLE_DOCS_STORY_ID or site == SAMPLE_DOCS_SITE:
        return "sample_docs"
    return "bundled"


def prepare_story_rag(
    golden: dict[str, Any],
    config: E2EConfig | None = None,
    *,
    store: Any | None = None,
    seed_fn: Callable[..., Any] | None = None,
    load_markdown_fn: Callable[[Path], list[Any]] | None = None,
    ingest_pdf_fn: Callable[[Path], list[Any]] | None = None,
    sample_docs_dir: Path | None = None,
) -> dict[str, Any]:
    """Prepare one isolated story's RAG store like the matching customer.

    Every story gets the product's fresh-install bundled seed (golden patterns
    + Playwright docs via ``ensure_bundled_seeded``). Only the sample_docs
    profile (eval-005) additionally ingests ``docs/rag_corpus/sample_docs``
    through the product's ingestion functions (markdown ``load_docs`` + PDF
    ``ingest_pdf_directory``) and adds those chunks to the same store.

    Fetched counts are measured from the store after preparation and returned;
    dependencies are injectable so unit tests use fake stores/ingesters.
    """
    profile = story_rag_profile(golden)
    if store is None:
        from src.rag_bundled import build_default_store

        store = build_default_store()
    seeder = seed_fn
    if seeder is None:
        from src.rag_bundled import ensure_bundled_seeded

        seeder = ensure_bundled_seeded
    seed_result = seeder(store=store)
    seed_payload: dict[str, Any] = seed_result if isinstance(seed_result, dict) else {}
    seed_status = str(seed_payload.get("status", ""))
    seed_golden = int(seed_payload.get("golden", 0) or 0)
    seed_docs = int(seed_payload.get("docs", 0) or 0)

    sample_md_chunks: list[Any] = []
    sample_pdf_chunks: list[Any] = []
    sample_added = 0
    sample_skipped = 0
    if profile == "sample_docs":
        docs_dir = Path(sample_docs_dir) if sample_docs_dir is not None else SAMPLE_DOCS_DIR
        if load_markdown_fn is not None:
            sample_md_chunks = list(load_markdown_fn(docs_dir))
        else:
            from src.rag_bundled import load_docs

            sample_md_chunks = list(load_docs(docs_dir))
        if ingest_pdf_fn is not None:
            sample_pdf_chunks = list(ingest_pdf_fn(docs_dir))
        else:
            from src.pdf_ingest import ingest_pdf_directory

            sample_pdf_chunks = list(ingest_pdf_directory(docs_dir))
        sample_chunks = sample_md_chunks + sample_pdf_chunks
        if sample_chunks:
            add_result = store.add_docs(sample_chunks)
            if isinstance(add_result, tuple) and len(add_result) >= 2:
                sample_added = int(add_result[0] or 0)
                sample_skipped = int(add_result[1] or 0)
            elif isinstance(add_result, int):
                sample_added = add_result

    counts = store.counts_by_type() or {}
    golden_count = int(counts.get("golden", 0) or 0)
    docs_count = int(counts.get("doc", 0) or 0)
    learned_count = int(counts.get("learned", 0) or 0)
    total = int(counts.get("total", golden_count + docs_count + learned_count) or 0)
    label = "bundled+sample_docs" if profile == "sample_docs" else "bundled"
    from src.orchestrator import rag_enabled_by_config

    return {
        "profile": profile,
        "documents_ingested": profile == "sample_docs",
        "golden": golden_count,
        "docs": docs_count,
        "learned": learned_count,
        "total": total,
        "rag_store": f"{label}:{golden_count} golden + {docs_count} docs",
        "seed_status": seed_status,
        "seed_golden": seed_golden,
        "seed_docs": seed_docs,
        "sample_md_chunks": len(sample_md_chunks),
        "sample_pdf_chunks": len(sample_pdf_chunks),
        "sample_chunks_added": sample_added,
        "sample_chunks_skipped": sample_skipped,
        "rag_enabled": bool(rag_enabled_by_config()),
    }


def summarize_rag_diagnostics(path: Path) -> dict[str, Any]:
    """Read the product's AI059 RAG diagnostics log for one story."""
    summary: dict[str, Any] = {
        "diagnostics_available": False,
        "retrieval_calls": 0,
        "doc_chunks_retrieved": 0,
        "doc_retrieved": False,
        "golden_patterns_retrieved": 0,
    }
    diagnostics = Path(path)
    if not diagnostics.is_file():
        return summary
    summary["diagnostics_available"] = True
    calls = 0
    doc_hits = 0
    golden_hits = 0
    try:
        lines = diagnostics.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return summary
    for line in lines:
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        calls += 1
        results = payload.get("results") or []
        if not isinstance(results, list):
            continue
        for item in results:
            if not isinstance(item, dict):
                continue
            source = str(item.get("source") or "")
            if source == "doc":
                doc_hits += 1
            elif source in ("golden", "learned"):
                golden_hits += 1
    summary["retrieval_calls"] = calls
    summary["doc_chunks_retrieved"] = doc_hits
    summary["doc_retrieved"] = doc_hits > 0
    summary["golden_patterns_retrieved"] = golden_hits
    return summary


def aggregate_rag_store(rag_by_story: dict[str, dict[str, Any]]) -> str | None:
    """Actual measured store string for one leg (grouped when stories differ)."""
    by_store: dict[str, list[str]] = {}
    for story_id, info in rag_by_story.items():
        if not isinstance(info, dict):
            continue
        store_text = str(info.get("rag_store") or "").strip()
        if store_text:
            by_store.setdefault(store_text, []).append(story_id)
    if not by_store:
        return None
    if len(by_store) == 1:
        return next(iter(by_store))
    return "; ".join(
        f"{store_text} [{', '.join(sorted(story_ids))}]" for store_text, story_ids in sorted(by_store.items())
    )


def _call_product_runner(runner: Callable[..., Any], golden: dict[str, Any], config: E2EConfig, session: Any) -> None:
    result = runner(golden, config, session)
    if inspect.isawaitable(result):
        try:
            asyncio.run(result)
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(result)
            finally:
                loop.close()


def _condition_dicts(raw: Any) -> list[dict[str, Any]]:
    """Normalise TestCondition objects or dicts from the product session."""
    result: list[dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, dict):
            result.append(dict(item))
        elif hasattr(item, "to_dict"):
            data = item.to_dict()
            if isinstance(data, dict):
                result.append(dict(data))
    return result


def _load_generation_verdicts(package_dir: Path) -> list[dict[str, Any]]:
    path = package_dir / "verification_strength.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return []
    if isinstance(payload, dict):
        verdicts = payload.get("verdicts") or payload.get("test_verification_verdicts") or []
        if isinstance(verdicts, list):
            return [dict(item) for item in verdicts if isinstance(item, dict)]
    if isinstance(payload, list):
        return [dict(item) for item in payload if isinstance(item, dict)]
    return []


def _base_test_name(name: str) -> str:
    return re.sub(r"\[[^\]]*\]$", "", str(name or "").strip())


def _outcome_from_results(execution: Any) -> tuple[dict[str, str], int, int, int, int, int, str, str]:
    """Return (per_test, total, passed, failed, skipped, errors, source, log)."""
    run_result = getattr(execution, "run_result", execution)
    display = str(getattr(execution, "display_output", "") or "")
    raw = str(getattr(run_result, "raw_output", "") or "")
    log_output = display or raw
    per_test: dict[str, str] = {}
    results = getattr(run_result, "results", None) or []
    for item in results:
        name = _base_test_name(getattr(item, "name", ""))
        status = str(getattr(item, "status", "") or "").strip().lower()
        mapped = (
            "PASSED"
            if status == "passed"
            else "SKIPPED"
            if status == "skipped"
            else "FAILED"
            if status in ("failed", "error")
            else status.upper()
        )
        if name:
            per_test[name] = mapped
    total = int(getattr(run_result, "total", 0) or 0) or len(per_test)
    passed = int(getattr(run_result, "passed", 0) or 0)
    failed = int(getattr(run_result, "failed", 0) or 0)
    errors = int(getattr(run_result, "errors", 0) or 0)
    skipped = int(getattr(run_result, "skipped", 0) or 0)
    source = "product-run" if (results or total) else "none"
    return per_test, total, passed, failed, skipped, errors, source, log_output


def _read_junit_outcomes(package_dir: Path) -> tuple[dict[str, str], tuple[int, int, int, int] | None, Path | None]:
    """Read product report/junit.xml when present (primary outcome source)."""
    candidates = [
        package_dir.parent / "report" / "junit.xml",
        package_dir / "junit.xml",
    ]
    junit_path = next((path for path in candidates if path.is_file()), None)
    if junit_path is None:
        return {}, None, None
    try:
        from eval_runner import _counts_from_junit, _parse_junit_xml

        per_test = _parse_junit_xml(junit_path)
        counts = _counts_from_junit(junit_path)
        return per_test, counts, junit_path
    except Exception:
        return {}, None, junit_path


def _write_outcomes_junit(per_test: dict[str, str], path: Path) -> None:
    """Write a minimal JUnit XML when the product execution left none (fakes)."""
    import xml.etree.ElementTree as ET

    root = ET.Element("testsuites")
    failures = sum(1 for value in per_test.values() if value in ("FAILED", "ERROR"))
    suite = ET.SubElement(
        root, "testsuite", name="pytest", tests=str(len(per_test)), failures=str(failures), errors="0"
    )
    for name, outcome in sorted(per_test.items()):
        case = ET.SubElement(suite, "testcase", classname="pytest", name=name)
        if outcome in ("FAILED", "ERROR"):
            ET.SubElement(case, "failure", message="failed").text = outcome
        elif outcome == "SKIPPED":
            ET.SubElement(case, "skipped", message="skipped")
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _write_failure_evidence(evidence_dir: Path, story: StoryResult) -> None:
    """Keep an explicit outcome record for a story that failed a health stage."""
    story_dir = evidence_dir / "e2e" / story.story_id
    story_dir.mkdir(parents=True, exist_ok=True)
    (story_dir / "outcome.json").write_text(
        json.dumps(
            {
                "story_id": story.story_id,
                "e2e_status": story.e2e_status,
                "e2e_error": story.e2e_error,
                "tests_generated": story.tests_generated,
                "tests_collected": story.tests_collected,
                "tests_executed": story.tests_executed,
                "tests_passed": story.tests_passed,
                "tests_failed": story.tests_failed,
                "tests_skipped": story.tests_skipped,
                "tests_errors": story.tests_errors,
                "generation_duration_s": story.generation_duration_s,
                "execution_duration_s": story.execution_duration_s,
                "total_wall_s": story.total_wall_s,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    junit_dir = evidence_dir / "junit"
    junit_dir.mkdir(parents=True, exist_ok=True)
    junit_path = junit_dir / f"test_{story.story_id}.xml"
    if not junit_path.exists():
        # No tests ran at this stage; keep an explicit zero-test record so the
        # evidence verifier can distinguish an empty run from lost files.
        _write_outcomes_junit({}, junit_path)


# ---------------------------------------------------------------------------
# E2E runner
# ---------------------------------------------------------------------------


class E2ERunner:
    """Run the product-path e2e eval over a dataset, with repeats."""

    def __init__(
        self,
        config: E2EConfig,
        *,
        product_runner: Callable[..., Any] | None = None,
        executor: Callable[..., Any] | None = None,
        preflight: Callable[[E2EConfig], dict[str, Any]] | None = None,
        rag_preparer: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config
        self.product_runner = product_runner or config.product_runner
        self.executor = executor or config.executor
        self.preflight = preflight or config.preflight
        self.rag_preparer = rag_preparer or config.rag_preparer
        self.reports: list[HarnessReport] = []
        self.evidence_dirs: list[Path] = []
        self.failures: list[str] = []
        self.preflight_info: dict[str, Any] = {}
        self.legs: list[dict[str, Any]] = []
        # Same per-story mock-server contract as eval_runner full mode: one
        # :8781 server, swapped to each mock story's root and stopped at end.
        self._story_mock_dirs: dict[str, str] = {}
        self._mock_server: Any | None = None
        self._mock_serving_dir: str | None = None

    def _effective_model_name(self) -> str:
        return self.config.model_name or str(self.preflight_info.get("served_model") or "")

    def _story_files(self) -> list[Path]:
        files = sorted(self.config.dataset_dir.glob("*.json"))
        filt = (self.config.story_filter or "").strip().lower()
        if not filt:
            return files
        selected = []
        for path in files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                continue
            story_id = str(data.get("id") or "").lower()
            if filt in story_id or filt in path.name.lower():
                selected.append(path)
        return selected

    def _work_dir(self, leg: str, story_id: str) -> Path:
        if self.config.work_root is not None:
            base = self.config.work_root
        else:
            base = _PROJECT_ROOT / "scratch" / "eval_e2e"
        return base / leg / story_id

    def _build_mock_dirs(self, repo_root: Path | None = None) -> dict[str, str]:
        """Map each localhost-mock story to the directory it must serve.

        Mirrors ``EvalRunner._build_mock_dirs``: a story opts in via its
        ``base_url`` on localhost:<mock_port>; an optional ``mock_dir`` is
        served as the root, and legacy datasets without one (eval-005) serve
        the repo root so ``/generated_tests/mock_insurance_site.html`` resolves.
        """
        root = (Path(repo_root) if repo_root is not None else _PROJECT_ROOT).resolve()
        port = int(getattr(self.config, "mock_port", 8781) or 8781)
        needles = (f"localhost:{port}", f"127.0.0.1:{port}")
        result: dict[str, str] = {}
        for dataset_file in sorted(Path(self.config.dataset_dir).glob("*.json")):
            try:
                data = json.loads(dataset_file.read_text(encoding="utf-8"))
            except OSError, json.JSONDecodeError:
                continue
            base_url = str(data.get("base_url") or "")
            if not any(needle in base_url for needle in needles):
                continue
            story_id = str(data.get("id") or dataset_file.stem)
            mock_dir = str(data.get("mock_dir") or "").strip()
            if mock_dir:
                candidate = Path(mock_dir)
                result[story_id] = str(candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve())
            else:
                result[story_id] = str(root)
        return result

    def stop_mock_server(self) -> None:
        """Shut down the current per-story mock server, if one is running."""
        server = self._mock_server
        self._mock_server = None
        self._mock_serving_dir = None
        if server is not None:
            server.stop()

    def _ensure_mock_serves(self, mock_dir: str | None) -> None:
        """Swap the localhost mock server to *mock_dir* (None stops it)."""
        if mock_dir is None:
            self.stop_mock_server()
            return
        if self._mock_server is not None and self._mock_serving_dir == mock_dir:
            return
        if self._mock_server is not None:
            self.stop_mock_server()
        from scripts.mock_server import MockServer

        self._mock_server = MockServer.start(
            port=int(getattr(self.config, "mock_port", 8781) or 8781), directory=mock_dir
        )
        self._mock_serving_dir = mock_dir

    def _on_story_mock_swap(self, story_id: str) -> None:
        """Serve the right mock root for *story_id* (no-op for live sites)."""
        self._ensure_mock_serves(self._story_mock_dirs.get(story_id))

    def _run_one_story(
        self,
        golden: dict[str, Any],
        *,
        leg: str,
        evidence_dir: Path | None,
    ) -> _StoryOutcome:
        story_id = str(golden["id"])
        work_dir = self._work_dir(leg, story_id)
        work_dir.mkdir(parents=True, exist_ok=True)
        diagnostics_path = work_dir / "rag_diagnostics.ndjson"
        try:
            diagnostics_path.unlink()
        except FileNotFoundError:
            pass
        total_start = time.monotonic()
        config = self.config
        if not config.model_name:
            config.model_name = self._effective_model_name()
        session: Any = None
        try:
            self._ensure_mock_serves(self._story_mock_dirs.get(story_id))
        except Exception as exc:
            raise E2EError(f"mock server could not start for {story_id}: {exc}") from exc
        with isolated_e2e_environment(
            work_dir,
            workspace=f"e2e-{story_id}",
            pytest_timeout=config.pytest_timeout,
            rag_diagnostics_path=diagnostics_path,
        ):
            from src.ui_pipeline import PipelineSessionState

            session = PipelineSessionState()
            prep_start = time.monotonic()
            try:
                preparer = self.rag_preparer or prepare_story_rag
                raw_rag_info = preparer(golden, config)
            except Exception as exc:
                raise E2EError(f"RAG preparation failed for {story_id}: {exc}") from exc
            rag_info: dict[str, Any] = dict(raw_rag_info) if isinstance(raw_rag_info, dict) else {}
            rag_info["prep_duration_s"] = time.monotonic() - prep_start
            if "rag_enabled" not in rag_info:
                from src.orchestrator import rag_enabled_by_config

                rag_info["rag_enabled"] = bool(rag_enabled_by_config())

            runner = self.product_runner or default_product_runner
            generation_start = time.monotonic()
            _call_product_runner(runner, golden, config, session)
            generation_duration = time.monotonic() - generation_start
            diagnostics = summarize_rag_diagnostics(diagnostics_path)
            if diagnostics["diagnostics_available"] or not any(
                key in rag_info for key in ("doc_chunks_retrieved", "doc_retrieved")
            ):
                rag_info.update(diagnostics)
            else:
                rag_info.setdefault("diagnostics_available", diagnostics["diagnostics_available"])
                rag_info.setdefault("retrieval_calls", diagnostics["retrieval_calls"])

            saved_path = str(session.get("pipeline_saved_path", "") or "").strip()
            if not saved_path:
                raise E2EPackageMissingError(f"product package path was not recorded for {story_id}")
            package_dir = Path(saved_path).resolve().parent
            if not package_dir.is_dir():
                raise E2EPackageMissingError(f"product package directory was not written for {story_id}: {package_dir}")
            conditions = _condition_dicts(session.get("pipeline_conditions", []))
            code = ""
            if Path(saved_path).is_file():
                code = Path(saved_path).read_text(encoding="utf-8")
            elif package_dir.is_dir():
                candidates = sorted(package_dir.glob("test_*.py"))
                if candidates:
                    code = candidates[0].read_text(encoding="utf-8")
            if not code.strip():
                final_code = str(session.get("pipeline_results", "") or "")
                if final_code.strip():
                    code = final_code
            if not code.strip():
                raise E2EError(f"product path produced no test code for {story_id}")

            generation_verdicts = _load_generation_verdicts(package_dir)
            # Snapshot generation-time verdicts before execution can rewrite them.
            if evidence_dir is not None:
                eval_evidence_dir = evidence_dir / "e2e" / story_id
                eval_evidence_dir.mkdir(parents=True, exist_ok=True)
                (eval_evidence_dir / "verification_generation.json").write_text(
                    json.dumps(generation_verdicts, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                (eval_evidence_dir / "conditions.json").write_text(
                    json.dumps({"story_id": story_id, "conditions": conditions}, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                (eval_evidence_dir / "rag.json").write_text(
                    json.dumps({"story_id": story_id, **rag_info}, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )

            execution_start = time.monotonic()
            exec_fn = self.executor or default_executor
            try:
                execution = exec_fn(package_dir, config)
            except Exception as exc:
                raise E2ERunError(f"product run failed for {story_id}: {exc}") from exc
            execution_duration = time.monotonic() - execution_start

            try:
                per_test, counts, junit_path = _read_junit_outcomes(package_dir)
                per_test_results, total, passed, failed, skipped, errors, source, log_output = _outcome_from_results(
                    execution
                )
                if counts is not None:
                    total, passed, failed, skipped = counts
                    source = "junit"
                    if not per_test:
                        per_test = per_test_results
                elif per_test:
                    # No product JUnit: use the parsed per-test outcomes as truth.
                    total = len(per_test)
                    failed = sum(1 for value in per_test.values() if value in ("FAILED", "ERROR"))
                    skipped = sum(1 for value in per_test.values() if value == "SKIPPED")
                    passed = max(total - failed - skipped, 0)
                    source = "product-run"
                else:
                    per_test = per_test_results
            except Exception as exc:
                raise E2ERunError(f"could not read product run outcome for {story_id}: {exc}") from exc

            story = validate_story(
                code,
                golden,
                generation_duration_s=generation_duration,
                verdicts=generation_verdicts,
                conditions=conditions,
                per_test_outcomes=per_test,
            )
            story.tests_executed = total
            story.tests_passed = passed
            story.tests_failed = failed
            story.tests_skipped = skipped
            story.tests_errors = errors
            story.tests_count_source = source
            story.tests_collected = total if source in ("junit", "product-run") else None
            story.execution_duration_s = execution_duration
            story.total_wall_s = time.monotonic() - total_start
            story.e2e_status = E2E_OK
            story.tests_false_positive = count_false_greens(story, code, per_test, passed)

            if evidence_dir is not None:
                eval_evidence_dir = evidence_dir / "e2e" / story_id
                eval_evidence_dir.mkdir(parents=True, exist_ok=True)
                (eval_evidence_dir / "conditions.json").write_text(
                    json.dumps(
                        {
                            "story_id": story_id,
                            "conditions": story.conditions,
                            "conditions_total": story.conditions_total,
                            "conditions_covered": story.conditions_covered,
                            "criterion_test_names": story.criterion_test_names,
                            "criterion_outcomes": story.criterion_outcomes,
                        },
                        indent=2,
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (eval_evidence_dir / "outcome.json").write_text(
                    json.dumps(
                        {
                            "story_id": story_id,
                            "package_dir": str(package_dir),
                            "per_test_outcomes": per_test,
                            "tests_generated": story.tests_generated,
                            "tests_collected": story.tests_collected,
                            "tests_executed": total,
                            "tests_passed": passed,
                            "tests_failed": failed,
                            "tests_skipped": skipped,
                            "tests_errors": errors,
                            "generation_duration_s": generation_duration,
                            "execution_duration_s": execution_duration,
                            "total_wall_s": story.total_wall_s,
                            "e2e_status": E2E_OK,
                        },
                        indent=2,
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                junit_dir = evidence_dir / "junit"
                if junit_path is not None and junit_path.is_file():
                    junit_dir.mkdir(parents=True, exist_ok=True)
                    (junit_dir / f"test_{story_id}.xml").write_bytes(junit_path.read_bytes())
                elif per_test:
                    _write_outcomes_junit(per_test, junit_dir / f"test_{story_id}.xml")
                if log_output:
                    pytest_dir = evidence_dir / "pytest"
                    pytest_dir.mkdir(parents=True, exist_ok=True)
                    (pytest_dir / f"test_{story_id}.log").write_text(log_output, encoding="utf-8")

            return _StoryOutcome(
                result=story,
                code=code,
                generation_verdicts=generation_verdicts,
                per_test_outcomes=per_test,
                conditions=conditions,
                package_dir=str(package_dir),
                log_output=log_output,
                rag_info=rag_info,
            )

    def _failure_story(
        self,
        golden: dict[str, Any],
        exc: BaseException,
        start: float,
        *,
        status: str | None = None,
    ) -> StoryResult:
        conditions_total = len(golden.get("conditions", []) or [])
        return StoryResult(
            story_id=str(golden.get("id") or "unknown"),
            site=str(golden.get("site") or "unknown"),
            total_criteria=conditions_total,
            criteria_with_skeletons=0,
            conditions_total=conditions_total,
            conditions_covered=0,
            conditions_aligned=False,
            generation_duration_s=0.0,
            total_wall_s=time.monotonic() - start,
            e2e_status=status or _e2e_status_for_exception(exc),
            e2e_error=str(exc),
        )

    def run(self, *, persist: bool = True) -> HarnessReport:
        try:
            self._story_mock_dirs = self._build_mock_dirs()
            return self._run_with_mock_server(persist=persist)
        finally:
            self.stop_mock_server()

    def _run_with_mock_server(self, *, persist: bool = True) -> HarnessReport:
        config = self.config
        if not str(config.run_group or "").strip():
            raise ValueError("--mode e2e requires --run-group <id>")
        dataset_dir = Path(config.dataset_dir)
        if not dataset_dir.is_dir():
            raise ValueError(f"dataset directory not found: {dataset_dir}")
        golden_files = self._story_files()
        if not golden_files:
            raise ValueError(f"no stories selected in {dataset_dir}")
        repeats = max(1, int(config.repeats or DEFAULT_E2E_REPEATS))
        base_run_group = str(config.run_group).strip()
        base_repeat_group = str(config.repeat_group or base_run_group).strip()

        preflight_error: E2EModelUnavailableError | None = None
        try:
            if self.preflight is not None:
                self.preflight_info = self.preflight(config) or {}
            elif self.product_runner is None:
                self.preflight_info = preflight_model_endpoint(config)
        except E2EModelUnavailableError as exc:
            preflight_error = exc

        if not config.model_name:
            config.model_name = self._effective_model_name()

        from eval_runner import _dataset_size as _eval_dataset_size
        from eval_runner import (
            _get_git_commit,
            dataset_key,
            persist_results,
        )

        provider = config.provider
        model = config.model_name
        if isinstance(self.preflight_info.get("provider"), str) and not provider:
            provider = self.preflight_info["provider"]
        try:
            from src.llm_client import enable_thinking_default, llm_temperature_default

            temperature_sent: float | None = float(llm_temperature_default())
            thinking: str | None = "on" if enable_thinking_default() else "off"
        except Exception:
            temperature_sent = 0.0
            thinking = "off"
        server_defaults = json.dumps(
            {
                "backend": self.preflight_info.get("backend", ""),
                "props": self.preflight_info.get("props", {}),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        git_commit = _get_git_commit()
        dkey = dataset_key(dataset_dir)
        dsize = _eval_dataset_size(dataset_dir)

        for repeat_index in range(1, repeats + 1):
            leg_run_group = base_run_group if repeats == 1 else f"{base_run_group}-r{repeat_index}"
            evidence_leg_dir: Path | None = None
            if config.evidence_dir is not None:
                evidence_leg_dir = (
                    Path(config.evidence_dir) if repeats == 1 else Path(config.evidence_dir) / f"r{repeat_index}"
                )
                evidence_leg_dir.mkdir(parents=True, exist_ok=True)
            results: list[StoryResult] = []
            code_map: dict[str, str] = {}
            outcomes_map: dict[str, dict[str, str]] = {}
            verdict_map: dict[str, list[dict[str, Any]]] = {}
            conditions_by_story: dict[str, list[dict[str, Any]]] = {}
            rag_by_story: dict[str, dict[str, Any]] = {}
            for golden_file in golden_files:
                golden = load_golden_key(golden_file)
                story_id = str(golden["id"])
                start = time.monotonic()
                if preflight_error is not None:
                    failure = self._failure_story(golden, preflight_error, start, status=E2E_MODEL_UNAVAILABLE)
                    results.append(failure)
                    code_map.setdefault(story_id, "")
                    outcomes_map.setdefault(story_id, {})
                    verdict_map.setdefault(story_id, [])
                    conditions_by_story.setdefault(story_id, [])
                    rag_by_story.setdefault(story_id, {})
                    self.failures.append(f"{leg_run_group}:{story_id}: {E2E_MODEL_UNAVAILABLE}: {preflight_error}")
                    if evidence_leg_dir is not None:
                        _write_failure_evidence(evidence_leg_dir, failure)
                    continue
                try:
                    outcome = self._run_one_story(golden, leg=leg_run_group, evidence_dir=evidence_leg_dir)
                    results.append(outcome.result)
                    code_map[story_id] = outcome.code
                    outcomes_map[story_id] = outcome.per_test_outcomes
                    verdict_map[story_id] = outcome.generation_verdicts
                    conditions_by_story[story_id] = outcome.conditions
                    rag_by_story[story_id] = outcome.rag_info
                except Exception as exc:
                    logger.exception("e2e story %s failed", story_id)
                    failure = self._failure_story(golden, exc, start)
                    results.append(failure)
                    code_map.setdefault(story_id, "")
                    outcomes_map.setdefault(story_id, {})
                    verdict_map.setdefault(story_id, [])
                    conditions_by_story.setdefault(story_id, [])
                    rag_by_story.setdefault(story_id, {})
                    self.failures.append(f"{leg_run_group}:{story_id}: {failure.e2e_status}: {exc}")
                    if evidence_leg_dir is not None:
                        _write_failure_evidence(evidence_leg_dir, failure)

            report = HarnessReport(stories=results)
            measured_rag_store = aggregate_rag_store(rag_by_story)
            rag_infos = [info for info in rag_by_story.values() if info]
            measured_rag_enabled = bool(rag_infos) and all(bool(info.get("rag_enabled")) for info in rag_infos)
            doc_retrieval = {
                sid: {
                    "doc_chunks_retrieved": int(info.get("doc_chunks_retrieved", 0) or 0),
                    "doc_retrieved": bool(info.get("doc_retrieved", False)),
                    "diagnostics_available": bool(info.get("diagnostics_available", False)),
                }
                for sid, info in rag_by_story.items()
                if info
            }
            settings: dict[str, Any] = {
                "mode": "e2e",
                "product_path": "ui_pipeline",
                "repeat_group": base_repeat_group,
                "repeat_index": repeat_index,
                "repeats": repeats,
                "run_group": leg_run_group,
                "pom_mode": False,
                "consent_mode": "auto-dismiss",
                "story_filter": config.story_filter,
                "model_url": config.model_url,
                "provider": provider,
                "model": model,
                "temperature_sent": temperature_sent,
                "thinking": thinking,
                "server_defaults": server_defaults,
                "preflight": {
                    "backend": self.preflight_info.get("backend", ""),
                    "models": self.preflight_info.get("models", []),
                    "served_model": self.preflight_info.get("served_model", ""),
                },
                "rag_enabled": measured_rag_enabled,
                "rag_store": measured_rag_store,
                "rag_store_declared": config.rag_store,
                "rag_prep": rag_by_story,
                "rag_doc_retrieval": doc_retrieval,
                "doc_chunks_retrieved": {sid: value["doc_chunks_retrieved"] for sid, value in doc_retrieval.items()},
                "pytest_timeout": config.pytest_timeout,
                "mock_port": int(getattr(config, "mock_port", 8781) or 8781),
                "story_mock_dirs": dict(self._story_mock_dirs),
                "conditions_alignment": {story.story_id: story.conditions_aligned for story in results},
                "declared": config.settings_declared,
            }
            if persist:
                persist_results(
                    Path(config.db_path),
                    results,
                    "e2e",
                    pipeline="linear",
                    generation_mode="product-path",
                    rag_enabled=measured_rag_enabled,
                    pom_mode=False,
                    provider=provider,
                    model=model,
                    git_commit=git_commit,
                    temperature_sent=temperature_sent,
                    server_defaults=server_defaults,
                    thinking=thinking,
                    code_map=code_map,
                    outcomes=outcomes_map,
                    run_group=leg_run_group,
                    dataset_key=dkey,
                    dataset_size=dsize,
                    rag_store=measured_rag_store,
                    run_settings=json.dumps(settings, ensure_ascii=False, sort_keys=True),
                )
            if evidence_leg_dir is not None:
                from eval_evidence import write_run_evidence

                write_run_evidence(
                    evidence_leg_dir,
                    code_map=code_map,
                    results=results,
                    verdict_map=verdict_map,
                    summary=report.to_summary(),
                    metadata={
                        "mode": "e2e",
                        "generation_mode": "product-path",
                        "pipeline": "linear",
                        "dataset": str(dataset_dir),
                        "dataset_key": dkey,
                        "dataset_size": dsize,
                        "git_commit": git_commit,
                        "provider": provider,
                        "model": model,
                        "model_url": config.model_url,
                        "story_filter": config.story_filter,
                        "run_group": leg_run_group,
                        "repeat_group": base_repeat_group,
                        "repeat_index": repeat_index,
                        "conditions": conditions_by_story,
                        "rag_enabled": measured_rag_enabled,
                        "rag_store": measured_rag_store,
                        "rag_prep": rag_by_story,
                        "rag_doc_retrieval": doc_retrieval,
                    },
                )
                # write_run_evidence overwrote the manifest; keep per-repeat dirs usable.
                self.evidence_dirs.append(evidence_leg_dir)
            self.reports.append(report)
            self.legs.append(
                {
                    "run_group": leg_run_group,
                    "repeat_group": base_repeat_group,
                    "repeat_index": repeat_index,
                    "report": report,
                }
            )
        return self.reports[-1] if self.reports else HarnessReport()

    def render_repeat_summary(self) -> str:
        """Human median/min-max summary across repeats (empty for a single leg)."""
        return format_repeat_summary(self.reports)


def format_repeat_summary(reports: list[HarnessReport]) -> str:
    if len(reports) <= 1:
        return ""
    metrics: dict[str, list[float]] = {
        "conditions_coverage_pct": [],
        "tests_generated": [],
        "resolution_accuracy_pct": [],
        "tests_executed": [],
        "tests_passed": [],
        "tests_failed": [],
        "tests_skipped": [],
        "false_positives": [],
        "generation_duration_s": [],
        "execution_duration_s": [],
    }
    for report in reports:
        metrics["conditions_coverage_pct"].append(report.conditions_coverage())
        metrics["tests_generated"].append(float(report.total_tests_generated))
        metrics["resolution_accuracy_pct"].append(report.resolution_accuracy())
        metrics["tests_executed"].append(float(report.total_tests_executed))
        metrics["tests_passed"].append(float(report.total_tests_passed))
        metrics["tests_failed"].append(float(report.total_tests_failed))
        metrics["tests_skipped"].append(float(report.total_skipped))
        metrics["false_positives"].append(float(report.total_false_positives))
        metrics["generation_duration_s"].append(sum(s.generation_duration_s for s in report.stories))
        metrics["execution_duration_s"].append(sum(s.execution_duration_s for s in report.stories))
    lines = ["", "E2E REPEAT SUMMARY", "=" * 70, f"  repeats: {len(reports)}"]
    for name, values in metrics.items():
        median = statistics.median(values)
        lines.append(f"  {name}: median {median:.2f}  range {min(values):.2f}..{max(values):.2f}")
    lines.append("=" * 70)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# E2E baseline definition and comparison
# ---------------------------------------------------------------------------


def _parse_settings(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("run_settings")
    if not raw:
        return {}
    try:
        payload = json.loads(str(raw))
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def load_e2e_repeat_groups(db_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Group e2e eval_runs rows by repeat_group (fallback: run_group)."""
    db = Path(db_path)
    if not db.is_file():
        # Never let load_eval_history connect/create a missing database.
        return {}
    from eval_runner import load_eval_history

    groups: dict[str, list[dict[str, Any]]] = {}
    for row in load_eval_history(db):
        if str(row.get("mode") or "") != "e2e":
            continue
        settings = _parse_settings(row)
        repeat_group = str(settings.get("repeat_group") or row.get("run_group") or "").strip()
        if not repeat_group:
            continue
        enriched = dict(row)
        enriched["_settings"] = settings
        groups.setdefault(repeat_group, []).append(enriched)
    return groups


def _repeat_key(row: dict[str, Any]) -> str:
    settings = row.get("_settings") or _parse_settings(row)
    if settings.get("repeat_index") is not None:
        return str(settings["repeat_index"])
    return str(row.get("run_group") or row.get("created_at") or "")


def _story_rows_by_repeat(rows: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    by_repeat: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        by_repeat.setdefault(_repeat_key(row), {})[str(row.get("story_id"))] = row
    return by_repeat


def _dataset_story_count(dataset_key_value: Any) -> int | None:
    match = re.match(r"^(\d+):", str(dataset_key_value or ""))
    return int(match.group(1)) if match else None


def _first_value(rows: list[dict[str, Any]], key: str) -> Any:
    for row in rows:
        value = row.get(key)
        if value is not None and str(value) != "":
            return value
    return None


def _settings_match_fields(rows: list[dict[str, Any]]) -> dict[str, Any]:
    first = rows[0]
    settings = first.get("_settings") or _parse_settings(first)
    return {
        "mode": first.get("mode"),
        "generation_mode": first.get("generation_mode"),
        "pipeline": first.get("pipeline"),
        "provider": first.get("provider"),
        "model": first.get("model"),
        "temperature_sent": first.get("temperature_sent"),
        "thinking": first.get("thinking"),
        "server_defaults": first.get("server_defaults"),
        "rag_store": first.get("rag_store"),
        "pom_mode": first.get("pom_mode"),
        "dataset_key": first.get("dataset_key"),
        "dataset_size": first.get("dataset_size"),
        "repeat_product_path": settings.get("product_path"),
        "repeat_consent_mode": settings.get("consent_mode"),
        "repeat_pytest_timeout": settings.get("pytest_timeout"),
    }


def _story_raw(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("raw_report")
    if not raw:
        return {}
    try:
        payload = json.loads(str(raw))
    except ValueError:
        return {}
    stories = payload.get("stories") if isinstance(payload, dict) else None
    if isinstance(stories, list) and stories and isinstance(stories[0], dict):
        return stories[0]
    return {}


def _repeat_metrics(rows: list[dict[str, Any]]) -> dict[str, float]:
    totals: dict[str, float] = {
        "placeholders_total": 0.0,
        "placeholders_correct": 0.0,
        "conditions_total": 0.0,
        "conditions_covered": 0.0,
        "tests_generated": 0.0,
        "tests_executed": 0.0,
        "tests_passed": 0.0,
        "tests_failed": 0.0,
        "tests_skipped": 0.0,
        "tests_errors": 0.0,
        "false_positives": 0.0,
        "generation_duration_s": 0.0,
        "execution_duration_s": 0.0,
    }
    for row in rows:
        story = _story_raw(row)
        resolutions = story.get("resolutions") or []
        total = len(resolutions)
        correct = sum(1 for item in resolutions if isinstance(item, dict) and item.get("matched"))
        if total:
            totals["placeholders_total"] += float(total)
            totals["placeholders_correct"] += float(correct)
        totals["conditions_total"] += float(story.get("conditions_total") or row.get("conditions_total") or 0)
        totals["conditions_covered"] += float(story.get("conditions_covered") or row.get("conditions_covered") or 0)
        totals["tests_generated"] += float(story.get("tests_generated") or row.get("tests_generated") or 0)
        totals["tests_executed"] += float(story.get("tests_executed") or 0)
        totals["tests_passed"] += float(story.get("tests_passed") or 0)
        totals["tests_failed"] += float(story.get("tests_failed") or row.get("tests_failed") or 0)
        totals["tests_skipped"] += float(story.get("tests_skipped") or 0)
        totals["tests_errors"] += float(story.get("tests_errors") or row.get("tests_errors") or 0)
        totals["false_positives"] += float(story.get("tests_false_positive") or 0)
        totals["generation_duration_s"] += float(
            story.get("generation_duration_s") or row.get("generation_duration") or 0
        )
        totals["execution_duration_s"] += float(
            story.get("execution_duration_s") or row.get("execution_duration_s") or 0
        )
    totals["resolution_accuracy"] = (
        totals["placeholders_correct"] / totals["placeholders_total"] * 100 if totals["placeholders_total"] else 0.0
    )
    totals["criteria_coverage_pct"] = (
        totals["conditions_covered"] / totals["conditions_total"] * 100 if totals["conditions_total"] else 0.0
    )
    totals["test_pass_rate"] = (
        totals["tests_passed"] / totals["tests_executed"] * 100 if totals["tests_executed"] else 0.0
    )
    totals["false_positive_rate"] = (
        totals["false_positives"] / totals["tests_executed"] * 100 if totals["tests_executed"] else 0.0
    )
    return totals


def summarize_e2e_repeat_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return per-metric median/min/max and per-repeat aggregates."""
    by_repeat = _story_rows_by_repeat(rows)
    repeat_metrics = {key: _repeat_metrics(list(stories.values())) for key, stories in by_repeat.items()}
    if not repeat_metrics:
        return {"repeats": 0, "median": {}, "min": {}, "max": {}, "per_repeat": {}}
    names = sorted({key for metrics in repeat_metrics.values() for key in metrics})
    median = {
        name: statistics.median([metrics.get(name, 0.0) for metrics in repeat_metrics.values()]) for name in names
    }
    low = {name: min(metrics.get(name, 0.0) for metrics in repeat_metrics.values()) for name in names}
    high = {name: max(metrics.get(name, 0.0) for metrics in repeat_metrics.values()) for name in names}
    return {"repeats": len(repeat_metrics), "median": median, "min": low, "max": high, "per_repeat": repeat_metrics}


def _criteria_outcomes_by_repeat(db_path: Path, rows: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    by_repeat = _story_rows_by_repeat(rows)
    result: dict[str, dict[str, str]] = {}
    for repeat_key, story_rows in by_repeat.items():
        outcomes: dict[str, str] = {}
        for row in story_rows.values():
            run_id = str(row.get("run_id") or "")
            if not run_id:
                continue
            for crit in load_criteria(db_path, run_id=run_id):
                identity = str(crit.get("identity") or "")
                if identity:
                    outcomes[identity] = criterion_outcome(crit)
        result[repeat_key] = outcomes
    return result


def compare_e2e_baseline(
    db_path: str | Path,
    baseline_repeat_group: str,
    candidate_repeat_group: str,
    *,
    expected_repeats: int = 3,
    expected_stories: int | None = None,
) -> dict[str, Any]:
    """Compare an e2e candidate repeat-group against a recorded baseline.

    Baseline validity follows the spec: complete dataset (all stories present in
    every repeat), at least ``expected_repeats`` fresh repeats, no failed e2e
    stories, same dataset/model/server/temperature/thinking/RAG/pytest settings.
    Returns {"comparable", "why", "text", "exit", "regressions", ...}.
    """
    db = Path(db_path)
    if not db.is_file():
        if not db.parent.is_dir():
            reason = "its folder does not exist"
        else:
            reason = "the file does not exist"
        text = (
            f"NOT COMPARABLE: no eval results database found at {db} ({reason}; no e2e leg recorded yet). "
            "Run 'python scripts/eval/eval_harness.py run --mode e2e' first."
        )
        return {"comparable": False, "why": text, "text": text, "exit": 6, "regressions": []}
    groups = load_e2e_repeat_groups(db)
    missing = [name for name in (baseline_repeat_group, candidate_repeat_group) if not groups.get(name)]
    if missing:
        text = (
            f"NOT COMPARABLE: no e2e repeat-group named {', '.join(missing)}. "
            f"Available: {', '.join(sorted(groups)) or 'none'}"
        )
        return {"comparable": False, "why": text, "text": text, "exit": 6, "regressions": []}

    base_rows = groups[baseline_repeat_group]
    cand_rows = groups[candidate_repeat_group]
    base_by_repeat = _story_rows_by_repeat(base_rows)
    cand_by_repeat = _story_rows_by_repeat(cand_rows)
    base_stories = set().union(*[set(items) for items in base_by_repeat.values()]) if base_by_repeat else set()
    cand_stories = set().union(*[set(items) for items in cand_by_repeat.values()]) if cand_by_repeat else set()
    base_key = _first_value(base_rows, "dataset_key")
    cand_key = _first_value(cand_rows, "dataset_key")
    why = ""
    if len(base_by_repeat) < max(1, int(expected_repeats)):
        why = (
            f"baseline {baseline_repeat_group} has {len(base_by_repeat)} repeat(s); "
            f"a valid baseline needs {expected_repeats}"
        )
    elif not base_key or not cand_key:
        why = "dataset_key is not recorded for at least one side"
    elif str(base_key) != str(cand_key):
        why = f"baseline scored dataset {base_key} and candidate scored {cand_key}"
    elif _first_value(base_rows, "dataset_size") != _first_value(cand_rows, "dataset_size"):
        why = "dataset_size differs between baseline and candidate"
    elif base_stories != cand_stories:
        why = f"story sets differ: baseline {sorted(base_stories)} candidate {sorted(cand_stories)}"
    else:
        dataset_count = _dataset_story_count(base_key)
        required = expected_stories if expected_stories is not None else dataset_count
        if required is not None and len(base_stories) != required:
            why = f"baseline must cover all {required} dataset stories; it has {len(base_stories)}"
        if not why:
            for repeat_key, stories in base_by_repeat.items():
                if set(stories) != base_stories:
                    why = f"baseline repeat {repeat_key} is missing or has different stories"
                    break
            if not why:
                for repeat_key, stories in cand_by_repeat.items():
                    if set(stories) != cand_stories:
                        why = f"candidate repeat {repeat_key} is missing or has different stories"
                        break
            if not why:
                incomplete = [
                    row.get("story_id")
                    for row in base_rows
                    if str(_story_raw(row).get("e2e_status") or "") not in ("", "ok")
                ]
                if incomplete:
                    why = f"baseline contains failed/incomplete e2e stories: {sorted(set(map(str, incomplete)))}"
            if not why:
                base_fields = _settings_match_fields(base_rows)
                cand_fields = _settings_match_fields(cand_rows)
                mismatch = [field for field, value in base_fields.items() if value != cand_fields.get(field)]
                if mismatch:
                    why = f"settings differ between baseline and candidate: {', '.join(mismatch)}"

    base_summary = summarize_e2e_repeat_group(base_rows)
    cand_summary = summarize_e2e_repeat_group(cand_rows)
    base_median = base_summary["median"]
    cand_median = cand_summary["median"]
    base_min = base_summary["min"]
    cand_min = cand_summary["min"]
    base_max = base_summary["max"]
    cand_max = cand_summary["max"]
    lines = ["E2E BASELINE COMPARISON", "=" * 70]
    lines.append(f"baseline:  {baseline_repeat_group}  repeats={base_summary['repeats']}")
    lines.append(f"candidate: {candidate_repeat_group}  repeats={cand_summary['repeats']}")
    lines.append(
        f"settings: mode={base_fields_value(base_rows, 'mode')} model={base_fields_value(base_rows, 'model')} "
        f"provider={base_fields_value(base_rows, 'provider')} dataset={base_key}"
    )
    lines.append("")
    lines.append(f"{'metric':<26} {'base median':>12} {'base range':>18} {'cand median':>12} {'cand range':>18}")
    compare_names = [
        "criteria_coverage_pct",
        "tests_generated",
        "resolution_accuracy",
        "tests_executed",
        "tests_passed",
        "tests_failed",
        "tests_skipped",
        "tests_errors",
        "false_positives",
        "false_positive_rate",
        "generation_duration_s",
        "execution_duration_s",
    ]
    for name in compare_names:
        bmed = base_median.get(name, 0.0)
        cmed = cand_median.get(name, 0.0)
        lines.append(
            f"{name:<26} {bmed:>12.2f} {base_min.get(name, 0):>8.2f}..{base_max.get(name, 0):<8.2f} "
            f"{cmed:>12.2f} {cand_min.get(name, 0):>8.2f}..{cand_max.get(name, 0):<8.2f}"
        )
    regressions: list[str] = []
    if not why:
        base_outcomes = _criteria_outcomes_by_repeat(db, base_rows)
        cand_outcomes = _criteria_outcomes_by_repeat(db, cand_rows)
        all_identities = sorted({key for outcomes in base_outcomes.values() for key in outcomes})
        stable_pass = [
            identity
            for identity in all_identities
            if all(outcomes.get(identity) == "passed" for outcomes in base_outcomes.values())
        ]
        regressed_criteria = sorted(
            identity
            for identity in stable_pass
            if any(outcomes.get(identity) != "passed" for outcomes in cand_outcomes.values())
        )
        for identity in regressed_criteria:
            regressions.append(f"criterion regressed (stable pass in baseline -> fail now): {identity}")
        if cand_max.get("false_positives", 0.0) > base_max.get("false_positives", 0.0):
            regressions.append(
                f"false positives increased: baseline max {base_max.get('false_positives', 0):.0f}, "
                f"candidate max {cand_max.get('false_positives', 0):.0f}"
            )
        for name in ("criteria_coverage_pct", "tests_generated"):
            threshold = base_min.get(name, 0.0)
            if cand_min.get(name, 0.0) < threshold:
                regressions.append(
                    f"{name} fell below baseline min: baseline min {threshold:.2f}, "
                    f"candidate min {cand_min.get(name, 0):.2f}"
                )
        lines.append("")
        lines.append(f"per-criterion stable-pass regressions: {len(regressed_criteria)}")
        for item in regressed_criteria:
            lines.append(f"  {item}")
        lines.append("REGRESSIONS:" if regressions else "REGRESSIONS: none")
        for item in regressions:
            lines.append(f"  {item}")
    if why:
        lines.append("")
        lines.append(f"NOT COMPARABLE: {why}")
        lines.append("  (same dataset, complete baseline repeats, and matching model/settings are required)")
        return {
            "comparable": False,
            "why": why,
            "text": "\n".join(lines),
            "exit": 6,
            "regressions": [],
            "baseline": base_summary,
            "candidate": cand_summary,
        }
    lines.append("")
    lines.append(f"COMPARABLE: same dataset {base_key} of {_first_value(base_rows, 'dataset_size')} placeholders")
    return {
        "comparable": True,
        "why": "",
        "text": "\n".join(lines),
        "exit": 2 if regressions else 0,
        "regressions": regressions,
        "baseline": base_summary,
        "candidate": cand_summary,
    }


def base_fields_value(rows: list[dict[str, Any]], key: str) -> Any:
    fields = _settings_match_fields(rows)
    return fields.get(key)


# ---------------------------------------------------------------------------
# EvalRunner bridge (used by eval_harness.py and tests)
# ---------------------------------------------------------------------------


def config_from_runner(runner: Any, *, pytest_timeout: float = 700.0) -> E2EConfig:
    provider = str(getattr(runner, "e2e_provider", "") or DEFAULT_PROVIDER)
    model_url = str(getattr(runner, "e2e_model_url", "") or "")
    if provider == "opencode-go" and not model_url:
        model_url = os.environ.get("OPENCODE_GO_BASE_URL", "").strip() or DEFAULT_MODEL_URL
    return E2EConfig(
        dataset_dir=Path(runner.dataset_dir),
        db_path=Path(runner.db_path),
        run_group=str(runner.run_group or ""),
        repeats=int(runner.e2e_repeats) if getattr(runner, "e2e_repeats", None) is not None else DEFAULT_E2E_REPEATS,
        repeat_group=str(getattr(runner, "e2e_repeat_group", "") or ""),
        story_filter=str(getattr(runner, "e2e_story_filter", "") or ""),
        provider=provider,
        model_name=str(getattr(runner, "e2e_model_name", "") or ""),
        model_url=model_url,
        evidence_dir=Path(runner.evidence_dir) if getattr(runner, "evidence_dir", None) else None,
        work_root=Path(runner.e2e_work_root) if getattr(runner, "e2e_work_root", None) else None,
        pytest_timeout=float(pytest_timeout),
        settings_declared=dict(getattr(runner, "settings_declared", {}) or {}),
        rag_store=getattr(runner, "rag_store", None),
    )


def run_e2e_for_runner(runner: Any, *, persist: bool = True, pytest_timeout: float = 700.0) -> HarnessReport:
    config = config_from_runner(runner, pytest_timeout=pytest_timeout)
    engine = E2ERunner(config)
    report = engine.run(persist=persist)
    runner.e2e_runner = engine
    return report
