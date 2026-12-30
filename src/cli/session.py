"""CLI session state management.

Holds all mutable state across interactive prompts so that the main
menu loop and pipeline handlers share a single, well-typed context.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.browser_utils import normalize_consent_mode
from src.file_utils import slugify
from src.journey_scraper import CredentialProfile, JourneyStep
from src.pipeline_artifact_manager import PackageManifest
from src.provider_config import DEFAULT_PROVIDER, get_provider_defaults, resolve_provider, validate_provider
from src.pytest_output_parser import RunResult
from src.report_formats import DEFAULT_JIRA_PROJECT_KEY, resolve_jira_project_key
from src.run_result_persistence import PersistedRunResult
from src.settings_store import load_setting
from src.spec_analyzer import TestCondition
from src.test_plan import TestPlan
from src.test_table import TestTable


@dataclass
class Session:
    """Holds mutable state across interactive prompts."""

    # Pipeline artifacts
    pipeline_results: str | None = None
    pipeline_skeleton: str = ""
    pipeline_saved_path: str | Path = ""
    pipeline_manifest_path: str = ""
    pipeline_error: str = ""
    pipeline_unresolved: list[str] = field(default_factory=list)
    # t-1656: one field answering several criteria, in the words a tester reads.
    pipeline_selector_reuses: list[str] = field(default_factory=list)
    pipeline_scraped_pages: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    pipeline_urls: list[str] = field(default_factory=list)
    pipeline_criteria: str = ""
    pipeline_conditions: list[TestCondition] = field(default_factory=list)
    # t-1908: the per-test verification verdicts of the last run, so the plan
    # table can show the resolved target beside each criterion.
    pipeline_verification_verdicts: list[dict[str, Any]] = field(default_factory=list)
    pipeline_run_result: RunResult | None = None
    pipeline_run_output: str = ""
    pipeline_run_command: str = ""
    pipeline_run_return_code: int | None = None

    # Reports
    pipeline_local_report: str = ""
    pipeline_jira_report: str = ""
    pipeline_html_report: str = ""
    pipeline_local_report_path: str = ""
    pipeline_jira_report_path: str = ""
    pipeline_html_report_path: str = ""
    # j-0286: the JSON report the service already writes, and the three evidence
    # exports (csv/ndjson/junit) the menu now offers alongside it. Keyed by
    # format name so the viewer lists whatever was actually produced.
    pipeline_local_json_path: str = ""
    pipeline_export_paths: dict[str, str] = field(default_factory=dict)

    # Bug report
    pipeline_bug_report: str = ""
    pipeline_bug_report_path: str = ""

    # Test plan
    test_plan: TestPlan | None = None
    plan_confirmed: bool = False

    # Test table (AI-034) — expanded rows per condition
    test_table: TestTable | None = None
    test_table_confirmed: bool = False

    # LLM configuration
    provider: str = ""
    provider_base_url: str = ""
    model_name: str = ""
    # Model health for the state line: False = no server found/checked;
    # True = checked and ready; None = configured but not checked yet.
    model_checked: bool = False
    model_available: bool | None = None

    # Target site
    starting_url: str = ""
    additional_urls: str = ""

    # Pipeline settings
    consent_mode: str = "auto-dismiss"
    pom_mode: bool = False

    # Export-time Jira project key (B-036 Phase 4) — shown in the
    # Jira-ready Markdown report header.
    jira_project_key: str = "TEST"

    # Requirements
    raw_requirements: str = ""

    @property
    def story_slug(self) -> str:
        """Slug of the pasted story, used to name exported output directories.

        Mirrors the pipeline writer's package naming (slugify of the first 50
        chars of the story). Previously referenced as ``session.story_slug``
        without ever being defined — the CLI export flow raised AttributeError.
        """
        story_text = (self.raw_requirements or "").strip()
        return slugify(story_text[:50]) if story_text else ""

    # Authentication / Journey (AI-009 Phase B)
    credential_profile: CredentialProfile | None = None
    journey_steps: list[JourneyStep] = field(default_factory=list)

    # Persisted package state (AI-026)
    loaded_package_manifest: PackageManifest | None = None
    loaded_package_run_results: list[PersistedRunResult] | None = None
    loaded_package_flaky_tests: list[tuple[str, dict[str, int]]] = field(default_factory=list)


def _env_or_default(key: str, default: str) -> str:
    """Return env var value or *default* when empty/missing."""
    return os.environ.get(key, "").strip() or default


#: Each provider's own base-URL and model variables, first on that provider's own path.
#: Precedence everywhere: the flag, then the saved setting (only when no provider is named),
#: then these variables, then the provider's documented default.
_URL_ENV_KEYS: dict[str, str] = {
    "ollama": "OLLAMA_BASE_URL",
    "lm-studio": "LM_STUDIO_BASE_URL",
    "openai": "OPENAI_BASE_URL",
    "openai-local": "OPENAI_BASE_URL",
    "azure-openai": "AZURE_OPENAI_ENDPOINT",
    "openai-compatible": "OPENAI_COMPATIBLE_BASE_URL",
    "openrouter": "OPENAI_COMPATIBLE_BASE_URL",
    "opencode-go": "OPENCODE_GO_BASE_URL",
}

_MODEL_ENV_KEYS: dict[str, str] = {
    "ollama": "OLLAMA_MODEL",
    "lm-studio": "LM_STUDIO_MODEL",
    "openai": "OPENAI_MODEL",
    "openai-local": "OPENAI_MODEL",
    "azure-openai": "AZURE_OPENAI_DEPLOYMENT",
    "openai-compatible": "OPENAI_COMPATIBLE_MODEL",
    "openrouter": "OPENAI_COMPATIBLE_MODEL",
    "opencode-go": "OPENCODE_GO_MODEL",
}

#: The word that says where a value came from. "flag" is the caller's own choice.
SOURCE_FLAG = "flag"
SOURCE_SAVED = "saved setting"
SOURCE_ENV = "environment"
SOURCE_DEFAULT = "default"


@dataclass(frozen=True)
class ProviderResolution:
    """One provider's own base URL and model, and where each came from."""

    base_url: str
    base_url_source: str
    model: str
    model_source: str


@dataclass(frozen=True)
class Connection:
    """The provider, base URL and model one command will use, with each value's origin."""

    provider: str
    base_url: str
    model: str
    base_url_source: str
    model_source: str


def _provider_resolution(provider: str) -> ProviderResolution:
    """That provider's base URL and model: its own environment, then its documented default."""
    base_url, model = get_provider_defaults(provider)
    url_key = _URL_ENV_KEYS.get(provider, "")
    model_key = _MODEL_ENV_KEYS.get(provider, "")
    has_url_env = bool(url_key and os.environ.get(url_key, "").strip())
    has_model_env = bool(model_key and os.environ.get(model_key, "").strip())
    return ProviderResolution(
        base_url=_env_or_default(url_key, base_url),
        base_url_source=SOURCE_ENV if has_url_env else SOURCE_DEFAULT,
        model=_env_or_default(model_key, model),
        model_source=SOURCE_ENV if has_model_env else SOURCE_DEFAULT,
    )


def resolve_connection(
    *,
    provider_flag: str = "",
    base_url_flag: str = "",
    model_flag: str = "",
) -> Connection:
    """Resolve the provider, base URL and model one command will use (t-1797).

    Naming *provider* is a statement about the whole connection, not just its name. A saved
    ``openai-local`` base URL used to survive ``--provider opencode-go``, so the client was
    built as opencode-go against ``http://localhost:8080`` with the model ``llama`` - a hybrid
    that cannot work. So:

    - **an explicit provider** takes that provider's own resolution for the base URL and the
      model: its own environment variables first, then its documented default. The saved
      setting is not consulted, because it belongs to the provider it was saved for. An
      explicit ``--llm-base-url`` or ``--model`` still wins over both - the caller said so.
    - **no provider named** keeps the documented precedence unchanged: the flag, then the saved
      setting, then the provider's environment, then its default. Somebody who names nothing
      gets exactly what they got before.
    """
    provider = resolve_session_provider(provider_flag)
    own = _provider_resolution(provider)
    explicit = bool(provider_flag.strip())

    def pick(flag_value: str, saved_key: str, own_value: str, own_source: str) -> tuple[str, str]:
        if flag_value.strip():
            return flag_value.strip(), SOURCE_FLAG
        if not explicit:
            saved = str(load_setting(saved_key, "") or "").strip()
            if saved:
                return saved, SOURCE_SAVED
        return own_value, own_source

    base_url, base_source = pick(base_url_flag, "provider_base_url", own.base_url, own.base_url_source)
    model, model_source = pick(model_flag, "model_name", own.model, own.model_source)
    return Connection(
        provider=provider,
        base_url=base_url,
        model=model,
        base_url_source=base_source,
        model_source=model_source,
    )


def describe_connection(connection: Connection) -> list[str]:
    """The three lines ``check-llm`` prints, each value's origin named when it is not the flag."""
    lines = [f"Provider:  {connection.provider}"]
    for label, value, source in (
        ("Base URL", connection.base_url, connection.base_url_source),
        ("Model", connection.model, connection.model_source),
    ):
        shown = value or "(not set)"
        suffix = "" if source == SOURCE_FLAG else f"  ({source})"
        lines.append(f"{label}:  {shown}{suffix}")
    return lines


def _session_defaults(provider: str | None = None) -> dict[str, str]:
    """Compute Session defaults for *provider* from environment variables.

    When *provider* is None the name comes from ``$LLM_PROVIDER`` (default
    openai-local). d-0132: an unknown name raises ``ValueError`` here, and the
    CLI boundary turns that into one clear line - it never becomes a traceback.
    """
    # AGENTS.md §5 / README: the documented default provider is openai-local
    # (llama.cpp; explicit default :8080 and discovery probes :9931 too). This
    # used to default to "ollama", contradicting both
    # the settings store and create_provider_from_env.
    provider = provider or _env_or_default("LLM_PROVIDER", DEFAULT_PROVIDER)
    validate_provider(provider)
    own = _provider_resolution(provider)
    return {
        "provider": provider,
        "provider_base_url": own.base_url,
        "model_name": own.model,
    }


def resolve_session_provider(flag: str = "") -> str:
    """Resolve and validate the provider the CLI will use, before a Session exists.

    d-0132: one precedence for the session layer - the ``--provider`` flag,
    then the persisted setting, then ``$LLM_PROVIDER``, then openai-local. A
    valid flag outranks a stale environment variable, a saved choice outranks
    one too (B-036), and an unknown name from ANY of the three sources is
    refused instead of reaching the menu, the probe or the pipeline.

    Raises:
        ValueError: when the winning name is not a supported provider.
    """
    return resolve_provider(
        flag=flag,
        persisted=str(load_setting("provider", "") or ""),
        env=os.environ.get("LLM_PROVIDER", ""),
    )


def create_session(provider: str | None = None) -> Session:
    """Factory: create a Session populated with persisted + environment defaults.

    B-036 Phase 4: persisted SettingsStore values seed base-url/model, consent
    mode, POM mode and the Jira project key, so CLI choices survive across
    sessions (matching the Streamlit sidebar). d-0132: the PROVIDER is the
    exception, because it must be validated before anything else is read - see
    resolve_session_provider() for its precedence.

    *provider* is the caller's own choice (normally a ``--provider`` flag) and
    it outranks both the environment and the persisted setting. The
    winning name is validated before anything is built, so an unknown provider
    from a flag, the environment or the settings store raises ``ValueError``
    here - at the session boundary - and never as a traceback from a later
    menu or probe call.
    """
    from src.usage_meter import jira_key_allowed, pom_allowed

    chosen = resolve_session_provider(provider or "")
    defaults = _session_defaults(chosen)
    consent_mode = normalize_consent_mode(str(load_setting("consent_mode", "") or ""))
    # A saved POM choice from a former Pro licence is dropped when the licence no
    # longer grants ``pom``, so a Free run cannot silently generate POM.
    pom_mode = bool(load_setting("pom_mode", False)) and pom_allowed()
    # Like a stale saved POM choice, a saved Jira key from a former Pro licence
    # is not carried into a Free CLI session or shown as an offered action.
    jira_key = resolve_jira_project_key() if jira_key_allowed() else DEFAULT_JIRA_PROJECT_KEY
    return Session(
        provider=chosen,
        provider_base_url=str(load_setting("provider_base_url", "") or defaults["provider_base_url"]),
        model_name=str(load_setting("model_name", "") or defaults["model_name"]),
        consent_mode=consent_mode,
        pom_mode=pom_mode,
        jira_project_key=jira_key,
    )
