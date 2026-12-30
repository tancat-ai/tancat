#!/usr/bin/env python3
"""Headless test-generation driver for the product CLI (``tancat run``).

Promoted from the old ``scripts/ci_generate.py`` (Phase 7a) so a person, a
script and the CI Action share one entry point. The GitHub Action and the
GitLab template call ``tancat run``; the old script was removed (t-0576).

Runs the SAME production pipeline the UI/CLI use (``ui_pipeline.run_pipeline``)
with zero interactive prompts. Contract:

- deterministic exit codes: 0 generated, 1 generation error, 2 config error
- ``--json`` machine-readable output on stdout
- workspace isolation (AI-029) so parallel jobs never collide
- danger-zone allow-list (Q3 grilling): non-staging URLs fail fast unless
  ``--danger-zone`` or an explicit ``--allowed-domains`` extension

Usage::

    tancat run --story story.md --url https://staging.example.com [--json]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.ci_ignore import load_ignore_spec
from src.journey_models import CredentialProfile
from src.llm_headers import HEADERS_ENV, reset_session
from src.provider_config import SUPPORTED_PROVIDERS
from src.spec_analyzer import TestCondition
from src.storage import init_storage
from src.ui_pipeline import PipelineSessionState, run_pipeline
from src.url_guard import UrlGuard

EXIT_OK = 0
EXIT_GENERATION_ERROR = 1
EXIT_CONFIG_ERROR = 2

# Safe-by-default allow-list (Q3 grilling, 2026-08-13). Anything else requires
# --danger-zone or an --allowed-domains extension.
#
# d-0132: these three tuples are the ONLY source of the allow rule, and the
# printed safe-host list is built from them by _safe_host_help(). Adding a
# token here changes the rule AND the help text together, so the text cannot
# drift from what the code actually accepts.
_SAFE_HOST_EXACT = ("localhost", "127.0.0.1", "::1")
_SAFE_HOST_SUBSTRINGS = (".staging.", ".test.", "-dev.", "staging.", "test.")
_SAFE_HOST_SUFFIXES = ("-dev", ".local")


def _safe_host_help() -> str:
    """Return the human form of the allow rule, built from the rule's tokens."""
    exact = ", ".join(_SAFE_HOST_EXACT)
    contains = ", ".join(f"*{s}*" for s in _SAFE_HOST_SUBSTRINGS)
    ends = ", ".join(f"*{s}" for s in _SAFE_HOST_SUFFIXES)
    return f"{exact}; a host containing {contains}; or a host ending in {ends}"


def _is_allowed_url(url: str, allowed_domains: Sequence[str]) -> bool:
    """Return True when *url* is on the safe allow-list (or explicitly allowed)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in _SAFE_HOST_EXACT:
        return True
    if any(host == d.lower() or host.endswith("." + d.lower()) for d in allowed_domains):
        return True
    if any(s in host for s in _SAFE_HOST_SUBSTRINGS):
        return True
    if any(host.endswith(s) for s in _SAFE_HOST_SUFFIXES):
        return True
    return False


def _check_danger_zone(url: str, danger_zone: bool, allowed_domains: Sequence[str]) -> None:
    """Raise ``ValueError`` when *url* is not allow-listed and not overridden."""
    if danger_zone or _is_allowed_url(url, allowed_domains):
        return
    raise ValueError(
        f"target URL '{url}' is not on the safe allow-list ({_safe_host_help()}). "
        "Generated tests can fill forms, "
        "place orders, and mutate data — CI must run against staging, not production. "
        "Set --danger-zone explicitly (prod smoke/load testing only) or extend the list "
        "via --allowed-domains."
    )


def _resolve_story(story: str | Path) -> str:
    """Read *story* as a file path if it exists, otherwise treat as inline text.

    A missing value that looks like a file name (``missing-story.md``, or a
    path with a separator) is a named missing file, not inline story text.
    """
    text = str(story)
    if not text.strip():
        return text
    p = Path(text)
    if p.exists() and p.is_file():
        return p.read_text(encoding="utf-8")
    looks_like_path = p.suffix.lower() in {".md", ".markdown", ".txt"} or (
        " " not in text and "\n" not in text and ("/" in text or "\\" in text)
    )
    if looks_like_path:
        raise FileNotFoundError(text)
    return text


def _parse_credential_profile(raw: str) -> CredentialProfile | None:
    """Parse a JSON credential profile: {"label", "username", "password"}."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--credential-profile is not valid JSON: {exc}") from exc
    try:
        return CredentialProfile(
            label=str(data["label"]),
            username=str(data["username"]),
            password=str(data["password"]),
        )
    except KeyError as exc:
        raise ValueError(f"credential profile must contain {exc} — got keys {sorted(data)}") from exc


def _count_test_functions(code: str) -> int:
    return sum(1 for line in code.splitlines() if line.startswith("def test_"))


def _count_skips(code: str) -> int:
    return sum(1 for line in code.splitlines() if "pytest.skip(" in line)


def _license_usage_section() -> dict[str, Any]:
    """License + usage visibility for ``--json`` (Phase 6e).

    Offline and best-effort: a failure to read the meter never fails the
    generate (the meter already degrades to zeros internally).
    """
    try:
        from src.usage_meter import UsageMeter

        meter = UsageMeter()
        return {
            "license": {
                "status": meter.summary().license_status,
                "tier": meter.summary().tier,
                "licence_valid": _licence_file_present(),
            },
            "usage": meter.summary().to_dict(),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"license": {"status": "unknown", "tier": "free", "error": str(exc)}, "usage": {}}


def _licence_file_present() -> bool:
    """True when an activated licence key is cached on this machine.

    One mechanism (2026-11-26): the key was activated once and stored; nothing here
    re-checks it, because an enforcing run must not depend on the network.
    """
    try:
        from src.licensing.entitlement import resolve

        return resolve().source == "activated"
    except Exception:  # pragma: no cover - defensive
        return False


def _plain_missing_key_error(provider: str) -> str:
    """One plain sentence for a cloud provider whose API key is missing, or ""."""
    from src.provider_config import api_key_env_var, provider_requires_openai_api_key

    if not provider_requires_openai_api_key(provider):
        return ""
    env = api_key_env_var(provider)
    if os.environ.get(env, "").strip():
        return ""
    labels = {
        "openai": "OpenAI",
        "azure-openai": "Azure OpenAI",
        "openai-compatible": "OpenAI-compatible",
        "openrouter": "OpenRouter",
        "opencode-go": "OpenCode Go",
    }
    label = labels.get(provider, "model provider")
    return f"No {label} API key was found. Enter your key in Configure LLM, or set {env}."


def _emit_config_error(args: argparse.Namespace, message: str, *, for_check_llm: bool = False) -> None:
    """Print one plain configuration error; JSON goes to stdout with an empty stderr."""
    if bool(getattr(args, "json", False)):
        print(json.dumps({"ok": False, "exit_code": EXIT_CONFIG_ERROR, "error": message}))
        return
    human = message
    if for_check_llm and message.startswith("No ") and message.endswith("."):
        human = message[:-1] + ", then run 'tancat check-llm' again."
    print(f"ERROR: {human}", file=sys.stderr)


def _is_unreachable_error(exc: BaseException) -> bool:
    """True when an exception is a model-server connection failure."""
    text = str(exc).lower()
    return any(
        token in text
        for token in (
            "winerror 10061",
            "connection refused",
            "actively refused",
            "no connection could be made",
            "failed to establish a new connection",
            "all connection attempts failed",
            "connecterror",
        )
    )


def _headless_base_url(connection: Any) -> tuple[str, bool]:
    """Resolve the base URL for headless commands, probing an unset openai-local address.

    An explicit flag, saved setting or environment value is kept untouched. When the
    provider is openai-local and no base URL was set, probe the shared local port list
    (8080 first, then 9931, falling back to 8080) through the provider probe so a fresh
    llama.cpp server is found. Returns ``(base_url, probed_default)``.
    """
    base_url = str(getattr(connection, "base_url", "") or "")
    from src.cli.session import SOURCE_DEFAULT

    if (
        getattr(connection, "provider", "") == "openai-local"
        and getattr(connection, "base_url_source", "") == SOURCE_DEFAULT
    ):
        from src.llm_providers import detect_local_url

        return detect_local_url(), True
    return base_url, False


def _plain_run_error(exc: BaseException, provider: str, base_url: str, *, default_local_probe: bool = False) -> str:
    """Map a pipeline failure to a plain customer sentence."""
    missing = _plain_missing_key_error(provider)
    if missing:
        return missing
    text = str(exc)
    if _is_unreachable_error(exc):
        if default_local_probe:
            return (
                "Could not connect to the model server at http://localhost:8080 or http://localhost:9931. "
                "Start your model server, or set the model address with --llm-base-url or in Configure LLM, "
                "then run again."
            )
        return (
            f"Could not reach your model server at {base_url}. "
            "Start your model server or change the model address, then run again."
        )
    if "api key is required" in text.lower():
        return (
            _plain_missing_key_error(provider)
            or "The model provider is not configured. Enter the missing setting and try again."
        )
    return text


def _licence_refusal() -> str:
    """Why an enforcing run may not proceed, or "" when the licence is good.

    Two ways to fail, each with its own sentence: no activated key on this machine,
    or a build released after the update window.
    """
    from src.licensing.entitlement import resolve, startup_check

    state = resolve()
    if state.source != "activated":
        if state.problem:
            return f"the stored licence could not be used - {state.problem}"
        return "no activated licence key was found on this machine"
    decision = startup_check()
    if not decision.allowed:
        return decision.message
    return ""


async def _run_pipeline_async(
    *,
    story: str,
    criteria: str,
    provider: str,
    model_name: str,
    base_url: str,
    target_urls: list[str],
    consent_mode: str,
    pom_mode: bool,
    credential_profile: CredentialProfile | None,
    session: PipelineSessionState,
    reviewed_conditions: list[TestCondition] | None = None,
    prebuilt_skeleton: str | None = None,
) -> None:
    await run_pipeline(
        user_story=story,
        criteria=criteria,
        provider=provider,
        provider_base_url=base_url,
        model_name=model_name,
        target_urls=target_urls,
        consent_mode=consent_mode,
        credential_profile=credential_profile,
        pom_mode=pom_mode,
        session=session,
        reviewed_conditions=reviewed_conditions,
        prebuilt_skeleton=prebuilt_skeleton,
    )


_RUN_EPILOG = (
    "Exit codes: 0 generated, 1 generation error, 2 configuration error.\n"
    f"Target URL safety: {_safe_host_help()} -- no --danger-zone needed.\n"
    "Anything else needs --danger-zone or --allowed-domains."
)


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--story", required=True, help="Story markdown file path, or inline story text")
    parser.add_argument("--url", required=True, help="Target site URL (staging only — see --danger-zone)")
    parser.add_argument(
        "--criteria", default="", help="Optional pre-written acceptance criteria; empty = derive from the story"
    )
    parser.add_argument(
        "--workspace",
        default="",
        help=(
            "AI-029 workspace name (default: $TANCAT_WORKSPACE, else ci-workspace). "
            "Set the env var to share a project's learned answers with the UI/CLI."
        ),
    )
    parser.add_argument(
        "--storage-root",
        default="",
        help="Folder for generated tests and evidence (default: Documents\\TanCat on Windows, ~/TanCat elsewhere).",
    )
    pom_group = parser.add_mutually_exclusive_group()
    pom_group.add_argument(
        "--pom",
        action="store_true",
        help=(
            "Page Object Model mode (requires a Pro licence). Precedence: --pom/--no-pom, "
            "then the saved pom_mode setting (Settings page or CLI menu); off by default when "
            "no saved setting is on (flat inline locators)."
        ),
    )
    pom_group.add_argument(
        "--no-pom",
        action="store_true",
        help="Force flat inline-locator output even when the saved pom_mode setting is on.",
    )
    parser.add_argument(
        "--consent-mode",
        default="",
        help=(
            "Consent banner handling: auto-dismiss (closes banners automatically) or leave-as-is "
            "(never dismisses consent banners). Precedence: --consent-mode, then the saved "
            "consent_mode setting (UI or CLI menu), then auto-dismiss."
        ),
    )
    parser.add_argument(
        "--provider",
        default="",
        help=(
            f"LLM provider ({', '.join(SUPPORTED_PROVIDERS)}); default: openai-local. Precedence: "
            "--provider, then the SAVED setting, then $LLM_PROVIDER - an exported variable does "
            "not beat a saved setting. An unknown name is refused (exit code 2), not defaulted. "
            "Naming --provider also takes that provider's own base URL and model, unless you pass "
            "--llm-base-url or --model too."
        ),
    )
    parser.add_argument(
        "--model",
        default="",
        help=(
            "Model name. With --provider: that provider's environment, then its default. Without: "
            "the saved setting, then the provider's environment, then its default."
        ),
    )
    parser.add_argument(
        "--llm-base-url",
        default="",
        help=(
            "Base URL. With --provider: that provider's environment, then its default. Without: the "
            "saved setting, then the provider's environment, then its default. For openai-local with "
            "no base URL set, TanCat checks http://localhost:8080 then http://localhost:9931."
        ),
    )
    parser.add_argument("--llm-api-key", default="", help="API key for cloud providers (use a CI secret)")
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="KEY:VALUE",
        help=(
            "Extra HTTP header sent on every LLM request, including the model listing "
            "(repeatable). Some gateways need one, e.g. --header x-opencode-session:VALUE. "
            f"Precedence: --header, then the saved setting (tancat config set llm_headers), "
            f"then ${HEADERS_ENV}; the first that is present wins as a whole set, it is not merged."
        ),
    )
    parser.add_argument(
        "--credential-profile", default="", help='JSON: {"label","username","password"} for login-required sites'
    )
    parser.add_argument(
        "--ignore-file",
        default="",
        help="Path to an ignore file; ignored entries are counted and shown in the run summary.",
    )
    parser.add_argument(
        "--jira-project-key",
        default="",
        help=(
            "Project key the Jira-ready Markdown report_jira.md header names (max 10 chars, upper-cased). "
            "Precedence: --jira-project-key, then the saved setting jira_project_key (what the "
            "menu and the UI edit), then TEST."
        ),
    )
    parser.add_argument("--skeleton-file", default="", help=argparse.SUPPRESS)
    parser.add_argument("--conditions-file", default="", help=argparse.SUPPRESS)
    parser.add_argument(
        "--danger-zone", action="store_true", help="Allow a non-allow-listed URL (prod smoke/load testing only)"
    )
    parser.add_argument(
        "--allowed-domains", default="", help="Comma-separated extra safe domains (internal staging names)"
    )
    parser.add_argument(
        "--allow-private-networks",
        action="store_true",
        help="Permit target URLs on private/RFC1918 networks (internal staging behind a "
        "corporate network). Never unblocks link-local/metadata addresses. "
        "Equivalent env: AITEST_ALLOW_PRIVATE_NETWORKS=1.",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON on stdout")


def add_run_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Attach the ``tancat run`` subcommand to the product CLI parser."""
    parser = subparsers.add_parser(
        "run",
        help="Generate tests headlessly from a story and a target URL (CI/script friendly)",
        description="Headless AI test generation (the same pipeline the UI and menu use). Requires a valid Pro licence.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_RUN_EPILOG,
    )
    _add_run_arguments(parser)
    return parser


def build_parser() -> argparse.ArgumentParser:
    """Standalone parser for ``tancat run`` (used by the shim and tests)."""
    parser = argparse.ArgumentParser(
        prog="tancat run",
        description="Headless AI test generation (the same pipeline the UI and menu use). Requires a valid Pro licence.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_RUN_EPILOG,
    )
    _add_run_arguments(parser)
    return parser


@dataclass(frozen=True)
class WrittenReports:
    """The report files a headless run wrote, and any format it was refused.

    ``paths`` maps the written formats to their paths; ``blocked`` maps a
    refused format to the refusal sentence (t-1970: a refusal is said, never
    just an absent path). ``get`` keeps the old dict-style read for callers
    that only need a path.
    """

    paths: dict[str, str] = field(default_factory=dict)
    blocked: dict[str, str] = field(default_factory=dict)

    def get(self, name: str, default: str = "") -> str:
        return self.paths.get(name, default)

    def __getitem__(self, name: str) -> str:
        return self.paths.get(name, "")


def _write_reports(
    saved_path: str,
    criteria_text: str,
    code: str,
    *,
    jira_project_key: str = "",
) -> WrittenReports:
    """Write the JSON and HTML reports the other surfaces write (j-0286).

    Reuses ``PipelineReportService`` - the same service the menu and Streamlit
    call - so a headless run leaves the same evidence, and the format contents
    cannot drift from the other surfaces. Returns the paths it wrote and any
    refusal sentence (t-1970: the Jira project key follows one rule, and a
    blocked Jira-ready Markdown report is reported as a sentence).

    A report failure is reported and does not fail the run: the tests are still
    generated and saved, and the caller keeps its exit code.
    """
    from src.pipeline_report_service import PipelineReportService
    from src.pytest_output_parser import RunResult

    try:
        bundle = PipelineReportService().build_reports(
            criteria_text=criteria_text,
            generated_code=code,
            # 'tancat run' is generate-only, so no run result exists yet. The
            # service renders that honestly (no pass/fail column invented).
            run_result=RunResult(),
            package_dir=str(Path(saved_path).resolve().parent),
            jira_project_key=jira_project_key,
        )
    except Exception as exc:  # never turn a saved run into a failed one
        print(f"WARNING: reports not written: {exc}", file=sys.stderr)
        return WrittenReports()
    paths = {
        "markdown": bundle.local_report_path,
        "json": bundle.local_json_path,
        "html": bundle.html_report_path,
        "jira": bundle.jira_report_path,
    }
    blocked = {"jira": bundle.jira_blocked} if bundle.jira_blocked else {}
    return WrittenReports(paths=paths, blocked=blocked)


def _apply_extra_headers(flag_pairs: list[str]) -> str:
    """Resolve the extra LLM headers and give them to every provider this process builds.

    Precedence (t-1790, the order the help states): ``--header``, then the saved setting
    ``llm_headers``, then ``$AITEST_LLM_HEADERS``. The winner supplies the whole set; the ranks
    are not merged, so a value from a lower rank cannot leak into a run that set its own.

    Returns an empty string when the headers are usable, or the refusal sentence - the caller
    prints it and exits ``EXIT_CONFIG_ERROR``, so a malformed pair is a named configuration
    error rather than a 400 from the gateway.
    """
    from src.llm_client import LLMClient
    from src.llm_headers import HeaderError, resolve
    from src.settings_store import load_setting

    try:
        headers, _source = resolve(
            flags=flag_pairs,
            saved=str(load_setting("llm_headers", "") or ""),
            env=os.environ.get("AITEST_LLM_HEADERS", ""),
        )
    except HeaderError as exc:
        return str(exc)
    # A run boundary: the opencode-go session id is fresh for this command and stable for every
    # request it makes (t-1790 addendum).
    reset_session()
    LLMClient.set_session_extra_headers(headers)
    return ""


def run(args: argparse.Namespace) -> int:
    """Execute a parsed ``tancat run`` invocation. Returns the exit code."""
    from src.browser_utils import CONSENT_MODES, normalize_consent_mode
    from src.cli.session import resolve_connection
    from src.llm_providers import ProviderConfigError
    from src.settings_store import load_setting
    from src.usage_meter import POM_REQUIRES_PRO_MESSAGE, ci_runs_refusal, pom_allowed

    # --- config validation -------------------------------------------------
    if not args.url:
        _emit_config_error(args, "--url is required")
        return EXIT_CONFIG_ERROR
    raw_consent = str(getattr(args, "consent_mode", "") or "")
    if raw_consent and raw_consent not in CONSENT_MODES:
        _emit_config_error(args, f"--consent-mode must be one of {', '.join(CONSENT_MODES)}; got '{raw_consent}'")
        return EXIT_CONFIG_ERROR
    consent_mode = raw_consent or normalize_consent_mode(str(load_setting("consent_mode", "") or ""))
    pom_claim = pom_allowed()
    if bool(getattr(args, "pom", False)):
        if not pom_claim:
            _emit_config_error(args, POM_REQUIRES_PRO_MESSAGE)
            return EXIT_CONFIG_ERROR
        pom_mode = True
    elif bool(getattr(args, "no_pom", False)):
        pom_mode = False
    else:
        saved_pom = bool(load_setting("pom_mode", False))
        if saved_pom and not pom_claim:
            print(f"NOTE: {POM_REQUIRES_PRO_MESSAGE} Running flat.", file=sys.stderr)
            pom_mode = False
        else:
            pom_mode = saved_pom
    try:
        urlparse(args.url)
    except ValueError as exc:
        _emit_config_error(args, f"invalid --url: {exc}")
        return EXIT_CONFIG_ERROR

    header_error = _apply_extra_headers(list(getattr(args, "header", []) or []))
    if header_error:
        _emit_config_error(args, header_error)
        return EXIT_CONFIG_ERROR

    allowed_domains = [d.strip() for d in args.allowed_domains.split(",") if d.strip()]

    try:
        story_text = _resolve_story(args.story)
    except FileNotFoundError:
        _emit_config_error(args, f"Story file not found: {args.story}")
        return EXIT_CONFIG_ERROR
    except OSError as exc:
        _emit_config_error(args, f"Could not read the story file: {exc}")
        return EXIT_CONFIG_ERROR

    try:
        if not story_text.strip():
            raise ValueError("--story resolved to empty text")
        _check_danger_zone(args.url, args.danger_zone, allowed_domains)
        # SSRF guard (Phase 6 6a): composes UNDER the danger-zone allow-list —
        # --danger-zone may promote a public host, it never unblocks a
        # link-local/metadata/private address. Private networks are opt-in.
        UrlGuard(allow_private_networks=args.allow_private_networks).validate(args.url)
        ignore_spec = load_ignore_spec(args.ignore_file or None)
        credential_profile = _parse_credential_profile(args.credential_profile) if args.credential_profile else None
    except ValueError as exc:
        _emit_config_error(args, str(exc))
        return EXIT_CONFIG_ERROR

    try:
        # t-1797: naming a provider also picks that provider's endpoint and model. A saved
        # openai-local base URL and model used to survive --provider opencode-go, which built a
        # client that could not work. resolve_connection owns that rule for both commands.
        connection = resolve_connection(
            provider_flag=args.provider,
            base_url_flag=args.llm_base_url,
            model_flag=args.model,
        )
    except ValueError:
        # d-0132: an unknown --provider is a configuration answer (exit code 2),
        # stated in plain words instead of a list of internal ids.
        _emit_config_error(args, "The model provider is not configured. Enter the missing setting and try again.")
        return EXIT_CONFIG_ERROR
    provider = connection.provider
    base_url, default_local_probe = _headless_base_url(connection)
    model_name = connection.model
    if args.llm_api_key:
        # t-1796 (PR 276): the key goes in the provider's OWN variable, not OPENAI_API_KEY for
        # every provider - that is how the CI action configures azure-openai,
        # openai-compatible, openrouter or opencode-go. t-1797: it uses the RESOLVED provider,
        # so a key passed with no --provider lands in the variable of the provider that won.
        from src.provider_config import api_key_env_var

        os.environ[api_key_env_var(provider)] = args.llm_api_key

    missing_key = _plain_missing_key_error(provider)
    if missing_key:
        _emit_config_error(args, missing_key)
        return EXIT_CONFIG_ERROR

    # --- Pro-only local headless gate (owner decision, j-0597) ------------
    refusal = ci_runs_refusal()
    if refusal:
        _emit_config_error(args, refusal)
        return EXIT_CONFIG_ERROR

    # --- licence visibility (Phase 6e) -------------------------------------
    license_section = _license_usage_section()

    # --- workspace isolation (AI-029) --------------------------------------
    # t-0591: an explicit --workspace wins; otherwise honour $TANCAT_WORKSPACE
    # (the documented UI/CLI share route) before the CI default. Without this
    # the default overrode the env var, so the docs' env line did not work for
    # `tancat run` (the RAG scope half did).
    workspace = args.workspace or os.environ.get("TANCAT_WORKSPACE", "").strip() or "ci-workspace"
    try:
        init_storage(root=Path(args.storage_root) if args.storage_root else None, workspace=workspace)
    except ValueError as exc:
        # t-1821: a workspace aimed into the published landing/ folder is a configuration answer -
        # one sentence naming the fix, exit 2, not a traceback.
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    # --- fixed-input parity seam (t-1973), CLI flags or env for the CI leg ----
    skeleton_file = str(getattr(args, "skeleton_file", "") or os.environ.get("TANCAT_PARITY_SKELETON_FILE", ""))
    conditions_file = str(getattr(args, "conditions_file", "") or os.environ.get("TANCAT_PARITY_CONDITIONS_FILE", ""))
    prebuilt_skeleton: str | None = None
    reviewed_conditions: list[TestCondition] | None = None
    try:
        if skeleton_file:
            prebuilt_skeleton = Path(skeleton_file).read_text(encoding="utf-8")
        if conditions_file:
            raw_conditions = json.loads(Path(conditions_file).read_text(encoding="utf-8"))
            if not isinstance(raw_conditions, list):
                raise ValueError("conditions file must be a JSON list")
            reviewed_conditions = [
                TestCondition(
                    id=str(item["id"]),
                    type=item.get("type", "happy_path"),
                    text=str(item["text"]),
                    expected=str(item.get("expected", "Meets acceptance criteria.")),
                    source=str(item.get("source", "parity_conditions_file")),
                )
                for item in raw_conditions
            ]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"ERROR: could not read the fixed-input parity files: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    # --- run the production pipeline ---------------------------------------
    session = PipelineSessionState()
    start = time.monotonic()
    try:
        asyncio.run(
            _run_pipeline_async(
                story=story_text,
                criteria=args.criteria,
                provider=provider,
                model_name=model_name,
                base_url=base_url,
                target_urls=[args.url],
                consent_mode=consent_mode,
                pom_mode=pom_mode,
                credential_profile=credential_profile,
                session=session,
                reviewed_conditions=reviewed_conditions,
                prebuilt_skeleton=prebuilt_skeleton,
            )
        )
    except ProviderConfigError as exc:
        # t-1793: a provider that cannot be built (no key, no endpoint) is a configuration answer -
        # one sentence naming the variable, exit 2, no traceback and no half-run pipeline.
        _emit_config_error(args, str(exc))
        return EXIT_CONFIG_ERROR
    except Exception as exc:  # generation failures are exit 1, not a crash
        duration_s = round(time.monotonic() - start, 2)
        plain_error = _plain_run_error(exc, provider, base_url, default_local_probe=default_local_probe)
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "exit_code": EXIT_GENERATION_ERROR,
                        "error": plain_error,
                        "duration_s": duration_s,
                    }
                )
            )
        else:
            print(plain_error, file=sys.stderr)
        return EXIT_GENERATION_ERROR

    duration_s = round(time.monotonic() - start, 2)
    saved_path = session.get("pipeline_saved_path", "") or ""
    manifest_path = session.get("pipeline_manifest_path", "") or ""
    code = session.get("pipeline_results", "") or ""
    unresolved = list(session.get("pipeline_unresolved", []) or [])
    # t-1656: one field bound to several criteria, in the words a tester reads.
    reuse_lines = list(session.get("pipeline_selector_reuses", []) or [])
    conditions = session.get("pipeline_conditions", []) or []

    if not saved_path:
        if args.json:
            print(
                json.dumps(
                    {"ok": False, "exit_code": EXIT_GENERATION_ERROR, "error": "pipeline produced no saved test file"}
                )
            )
        else:
            print("ERROR: pipeline produced no saved test file", file=sys.stderr)
        return EXIT_GENERATION_ERROR

    from src.paths import run_id_for_package

    package_dir = Path(saved_path).resolve().parent
    run_id = run_id_for_package(package_dir) or ""
    run_dir = str(package_dir.parent.resolve()) if run_id else ""
    result: dict[str, Any] = {
        "ok": True,
        "exit_code": EXIT_OK,
        "mode": "generate-only",
        "package": str(Path(saved_path).resolve()),
        "run_id": run_id,
        "run_dir": run_dir,
        "manifest": str(Path(manifest_path).resolve()) if manifest_path else "",
        "workspace": workspace,
        "test_count": _count_test_functions(code),
        "conditions": len(conditions),
        "unresolved": len(unresolved),
        # t-1656: reported, never corrected - the plan is the human's to change.
        "selector_reuses": reuse_lines,
        "skipped_lines": _count_skips(code),
        "ignores": ignore_spec.count,
        "pom_mode": pom_mode,
        "provider": provider,
        "model": model_name,
        "duration_s": duration_s,
        **license_section,
    }
    # The plan the run used, written beside the package so a headless run leaves
    # the same plan artefact as the surfaces that show one.
    try:
        plan_rows = [c.to_dict() if hasattr(c, "to_dict") else c for c in conditions]
        from src.test_plan import build_story_ref

        plan_payload = {
            "story_ref": build_story_ref(story_text),
            "story": story_text,
            "url": args.url,
            "conditions": plan_rows,
        }
        (package_dir / "test_plan.json").write_text(
            json.dumps(plan_payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except OSError, TypeError, ValueError:
        pass

    # j-0286: a run that leaves no report cannot be checked afterwards.
    criteria_text = str(session.get("pipeline_criteria", "") or args.criteria or "")
    if not criteria_text.strip():
        criteria_text = "\n".join(str(item) for item in conditions)
    written_reports = _write_reports(
        saved_path, criteria_text, code, jira_project_key=str(getattr(args, "jira_project_key", "") or "")
    )
    result["reports"] = {name: path for name, path in written_reports.paths.items() if path}
    result["reports_blocked"] = dict(written_reports.blocked)

    if args.json:
        print(json.dumps(result))
    else:
        print(f"\u2705 Generated {result['test_count']} tests ({result['conditions']} requirements) in {duration_s}s")
        print(f"   package: {result['package']}")
        if run_dir:
            print(f"   Run {run_id} written to {run_dir}")
        print(f"   unresolved placeholders: {result['unresolved']} ({result['skipped_lines']} skip lines)")
        for reuse_line in reuse_lines:
            print(f"   ! {reuse_line}")
        print(
            f"   ignores loaded: {result['ignores']}  ·  mode: {result['mode']}  ·  provider: {provider}/{model_name}"
        )
        for name in ("html", "json"):
            path = result["reports"].get(name)
            if path:
                print(f"   {name} report: {path}")
        # t-1970: the same refusal sentence the menu prints, so a headless run
        # never just leaves the Jira-ready Markdown path out silently.
        for name, sentence in written_reports.blocked.items():
            label = "Jira-ready Markdown" if name == "jira" else f"{name.capitalize()} report"
            print(f"   {label}: not produced - {sentence}")
    return EXIT_OK


# ── check-llm ─────────────────────────────────────────────────────────────


def add_check_llm_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Attach the ``tancat check-llm`` subcommand to the product CLI parser."""
    parser = subparsers.add_parser(
        "check-llm",
        help="Check that your model server answers before you generate tests.",
        description="Check that your model server answers before you generate tests.",
    )
    parser.add_argument(
        "--provider",
        default="",
        help=(
            f"Provider ({', '.join(SUPPORTED_PROVIDERS)}). Precedence, which is not the obvious "
            "one: --provider, then the SAVED setting (tancat config / the UI), then "
            "$LLM_PROVIDER, then openai-local. A saved setting therefore beats an exported "
            "variable - name the provider with --provider to be sure which endpoint is tested."
        ),
    )
    parser.add_argument(
        "--model", default="", help="Model name (default: persisted/env setting, then the provider default)"
    )
    parser.add_argument(
        "--llm-base-url",
        default="",
        help=(
            "Base URL (default: saved or environment setting; for openai-local, TanCat checks "
            "http://localhost:8080 then http://localhost:9931 when no base URL is set)"
        ),
    )
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="KEY:VALUE",
        help=(
            "Extra HTTP header sent on every LLM request, including the model listing "
            "(repeatable). Some gateways need one, e.g. --header x-opencode-session:VALUE. "
            f"Precedence: --header, then the saved setting (tancat config set llm_headers), "
            f"then ${HEADERS_ENV}; the first that is present wins as a whole set, it is not merged."
        ),
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON on stdout")
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show the technical details: provider, address, timing and raw errors.",
    )
    return parser


def check_llm_main(args: argparse.Namespace) -> int:
    """Run the health probe. Exit 0 when healthy, 1 otherwise."""
    from src.cli.session import describe_connection, resolve_connection
    from src.llm_health import build_client, check_llm, render_details, render_report

    verbose = bool(getattr(args, "verbose", False))
    header_error = _apply_extra_headers(list(getattr(args, "header", []) or []))
    if header_error:
        _emit_config_error(args, header_error)
        return EXIT_CONFIG_ERROR

    # d-0132: resolve and validate BEFORE anything is built, with the flag first and the
    # environment second. t-1797: the same rule as `run`, so a named provider takes its own
    # endpoint and model instead of inheriting the saved openai-local ones.
    try:
        connection = resolve_connection(
            provider_flag=args.provider,
            base_url_flag=args.llm_base_url,
            model_flag=args.model,
        )
    except ValueError as exc:
        _emit_config_error(args, str(exc))
        return EXIT_CONFIG_ERROR
    provider = connection.provider
    base_url, default_local_probe = _headless_base_url(connection)
    model = connection.model
    missing_key = _plain_missing_key_error(provider)
    if missing_key:
        _emit_config_error(args, missing_key, for_check_llm=True)
        return EXIT_CONFIG_ERROR
    if verbose and not args.json:
        for line in describe_connection(replace(connection, base_url=base_url)):
            print(line)
    from src.llm_providers import ProviderConfigError

    try:
        client = build_client(provider, base_url=base_url or None, model=model or None)
    except ProviderConfigError as exc:
        # t-1793: a missing key or endpoint is one sentence naming the variable, not a traceback.
        _emit_config_error(args, str(exc))
        return EXIT_CONFIG_ERROR
    except ValueError:
        _emit_config_error(
            args,
            _plain_missing_key_error(provider)
            or "The model provider is not configured. Enter the missing setting and try again.",
        )
        return EXIT_CONFIG_ERROR
    result = check_llm(client, requested_model=model or None)
    result.default_local_probe = default_local_probe

    if args.json:
        print(
            json.dumps(
                {
                    "ok": result.ok,
                    "exit_code": EXIT_OK if result.ok else EXIT_GENERATION_ERROR,
                    "headline": result.headline,
                    "provider": result.provider,
                    "base_url": result.base_url,
                    "model": result.requested_model,
                    # t-1797: where each value came from - flag, saved setting, environment or default.
                    "provider_source": "flag" if args.provider.strip() else "resolved",
                    "base_url_source": connection.base_url_source,
                    "model_source": connection.model_source,
                    "reachable": result.reachable,
                    "key_ok": result.key_ok,
                    "model_available": result.model_available,
                    "capability_ok": result.capability_ok,
                    "elapsed_s": result.elapsed_s,
                    "sample_output": result.sample_output,
                    "warnings": result.warnings,
                    "errors": result.errors,
                }
            )
        )
    else:
        print(render_report(result))
        if verbose:
            print()
            print(render_details(result))
    return EXIT_OK if result.ok else EXIT_GENERATION_ERROR


def main(argv: Sequence[str] | None = None) -> int:
    """Standalone entry point (``python -m src.cli.headless`` and tests)."""
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
