"""Streamlit UI for the intelligent scraping pipeline.

Multi-page layout:
  - Test Generator - pages to scrape, requirements -> plan -> pipeline -> export
  - Run & Fix - run the current suite, load a saved package, repair locators
  - Evidence & Reports - evidence viewer, Gantt, heatmap, run history
  - Settings - generation, learning, browser/OCR, data/storage, account
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

import streamlit as st

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from src.browser_utils import (
    CONSENT_MODE_AUTO_DISMISS,
    CONSENT_MODE_LEAVE_AS_IS,
    CONSENT_MODES,
    normalize_consent_mode,
)
from src.llm_client import LLMClient
from src.model_probe import ProbeResult, keep_previous_models, probe_models
from src.project import apply_rag_scope, project_workspace
from src.provider_config import (
    api_key_env_var,
    get_provider_defaults,
    provider_requires_openai_api_key,
    provider_short_label,
    resolve_openai_api_key,
    sync_openai_api_key_to_env,
)
from src.pytest_output_parser import is_run_result
from src.settings_store import load_setting, save_setting
from src.spec_analyzer import single_condition_warning
from src.storage import get_storage, init_storage
from src.test_plan import (
    PLAN_INTENT_COLUMN_HELP,
    PLAN_INTENT_COLUMN_LABEL,
    PLAN_SRC_COLUMN_HELP,
    PLAN_SRC_COLUMN_LABEL,
    PLAN_TYPE_COLUMN_HELP,
    PLAN_TYPE_COLUMN_LABEL,
    TestPlan,
    apply_editor_rows,
)
from src.test_table import (
    ACTION_HINT_COLUMN_HELP,
    ACTION_HINT_COLUMN_LABEL,
    TestTable,
    generation_ready,
    review_count_label,
    table_to_conditions,
    write_table_record,
)
from src.test_table import apply_editor_rows as apply_test_table_rows
from src.ui.ui_evidence import EvidenceViewer
from src.ui.ui_journey import render_credential_profiles, render_journey_builder
from src.ui.ui_requirements import RequirementsInput
from src.ui.ui_results import ResultsPanel, render_suite_identity
from src.ui.ui_run_comparison import RunComparison
from src.ui.ui_run_results import RunResultsDisplay
from src.ui.ui_saved_packages import SavedPackagePanel
from src.ui.ui_sidebar import (
    SETTING_CONSENT_MODE,
    SETTING_JIRA_PROJECT_KEY,
    SETTING_LAST_PACKAGE,
    SETTING_MODEL_NAME,
    SETTING_POM_MODE,
    SETTING_WORKSPACE,
    SettingsPage,
    SidebarConfig,
)
from src.ui_pipeline import (
    PipelineSessionState,
    build_test_plan,
    build_test_table,
    parse_requirements_text,
    parse_target_urls,
    plan_column_order,
    plan_rows_from_plan,
    resolved_targets_from_verdicts,
    run_pipeline,
    test_table_column_order,
    test_table_rows,
)

_UI_DIR = Path(__file__).resolve().parent
_LOGO = _UI_DIR / "assets" / "logo.png"

# Set by main() before the pages render; the page functions read them.
base_url: str
urls_input: str
consent_mode: str
provider: str
provider_base_url: str
model_name: str
pom_mode: bool
_PAGE_GENERATOR: st.Page
_PAGE_RUN_FIX: st.Page
_PAGE_EVIDENCE: st.Page
_PAGE_SETTINGS: st.Page


def _init_session_state() -> None:
    """Initialise session state defaults — called once per module load."""
    # B-036 Phase 4: workspace comes from the persisted settings store first,
    # with the WORKSPACE env var as a dev fallback, then "default".
    # t-0510: the stored value is the project name; an unset project keeps the
    # default workspace and the host[:port] RAG scope.
    stored_project = str(load_setting(SETTING_WORKSPACE, "") or "").strip()
    apply_rag_scope(stored_project)
    workspace = project_workspace(stored_project, os.environ.get("WORKSPACE", ""))
    init_storage(workspace=workspace)

    defaults: dict[str, Any] = {
        "pipeline_results": None,
        "pipeline_skeleton": "",
        "pipeline_saved_path": "",
        "pipeline_manifest_path": "",
        "pipeline_error": "",
        "pipeline_unresolved": [],
        "pipeline_selector_reuses": [],
        "run_tests_error": "",
        "pipeline_scraped_pages": {},
        "pipeline_urls": [],
        "pipeline_criteria": "",
        "pipeline_conditions": [],
        "pipeline_verification_verdicts": [],
        "pipeline_run_result": None,
        "pipeline_run_output": "",
        "pipeline_run_command": "",
        "pipeline_run_return_code": None,
        "pipeline_local_report": "",
        "pipeline_jira_report": "",
        "pipeline_jira_blocked": "",
        "pipeline_html_report": "",
        "pipeline_local_report_path": "",
        "pipeline_jira_report_path": "",
        "pipeline_html_report_path": "",
        "test_plan": None,
        "plan_confirmed": False,
        "test_table": None,
        "openai_api_key": os.environ.get("OPENAI_API_KEY", ""),
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


# ---------------------------------------------------------------------------
# App entry point
# ---------------------------------------------------------------------------
def _consent_option_label(mode: str) -> str:
    """Plain label for the Cookie banners select; stored value stays unchanged."""
    return {
        CONSENT_MODE_AUTO_DISMISS: "Close them automatically",
        CONSENT_MODE_LEAVE_AS_IS: "Leave them as they are",
    }.get(mode, mode)


def _llm_status_key(provider: str, base_url: str, model: str) -> tuple[str, str, str]:
    """The provider/base-url/model an LLM health check applies to."""
    return (str(provider or ""), str(base_url or ""), str(model or ""))


def render_llm_status_sidebar(
    *,
    provider: str,
    base_url: str,
    model: str,
    probe_result: ProbeResult,
    available_models: list[str],
) -> None:
    """Render one truthful LLM status block in the sidebar.

    A completed "Check My LLM" result replaces the model-probe message while it
    still matches the current provider/base URL/model; a stale result is cleared.
    Without a current health check the probe shows its single interim or failed
    sentence, and a known model list needs no warning.
    """
    current_key = _llm_status_key(provider, base_url, model)
    report = st.session_state.get("llm_health_report")
    if report is not None and st.session_state.get("llm_health_key") != current_key:
        st.session_state.pop("llm_health_report", None)
        st.session_state.pop("llm_health_ok", None)
        st.session_state.pop("llm_health_key", None)
        report = None
    if report is not None:
        if st.session_state.get("llm_health_ok"):
            st.sidebar.success("LLM connected.")
        else:
            endpoint = base_url or "the configured endpoint"
            st.sidebar.error(
                f"Could not connect to the model server at {endpoint}. "
                "Start your model server, or change the Model address in the sidebar."
            )
            with st.sidebar.expander("Details", expanded=False):
                st.code(str(report), language=None)
        return
    if available_models:
        return
    message = probe_result.message(base_url or "the default endpoint")
    if not message:
        return
    if probe_result.finished:
        st.sidebar.warning(message)
    else:
        # An unfinished probe is an interim note, not a verdict (t-1514).
        st.sidebar.caption(message)


def main() -> None:
    """Render the TanCat Streamlit app."""
    global _PAGE_GENERATOR, _PAGE_RUN_FIX, _PAGE_EVIDENCE, _PAGE_SETTINGS
    global base_url, consent_mode, model_name, pom_mode, provider, provider_base_url, urls_input

    # The same one-time folder move the CLI does (j-0411). The app is the other way a buyer
    # starts the product, so it is one of the two places this is allowed to run.
    from src.secure_config import migrate_on_start

    migrate_on_start()
    st.set_page_config(
        page_title="TanCat",
        page_icon=str(_LOGO),
        layout="wide",
    )
    # Keep the sidebar resize handle inside its pane: Streamlit places it 6px
    # past the edge, which makes the sidebar report horizontal overflow.
    st.markdown(
        "<style>"
        "[data-testid='stSidebar'] div[style*='col-resize'] { right: 0 !important; width: 4px !important; }"
        "[data-testid='stSidebarResizeHandle'] { width: 100% !important; }"
        "</style>",
        unsafe_allow_html=True,
    )
    _init_session_state()

    # t-1708: the update window decides which versions may run. A build released
    # after the licence's year of updates ends stops here, with the sentence that
    # names both dates - the same decision `tancat` refuses on at startup.
    from src.licensing.entitlement import record_this_start
    from src.licensing.license import license_status

    _licence = license_status()
    if not _licence.may_run:
        st.error(_licence.reason)
        st.stop()
    # t-1721: a UI-only buyer used to leave no record, so a later refusal named no
    # version and gave no command. The same call the CLI makes, after the gate allows.
    record_this_start()

    # ---------------------------------------------------------------------------
    # Shared sidebar (renders before pages so every page sees the same config)
    # ---------------------------------------------------------------------------
    # B-041: capture the previously-saved provider BEFORE the sidebar saves the
    # newly selected one, so a provider switch below can reset the base URL / model
    # instead of leaking stale values from a different provider.
    _previous_provider = str(load_setting("provider", "") or "")

    # t-1633: on a machine with no provider chosen, find the model instead of asking.
    # Probed once per session (three endpoints, one second each), never when a provider is
    # saved or set in the environment. "Use it" saves the choice, so the settings form below
    # is already correct and the user never has to touch it.
    if "llm_first_run" not in st.session_state:
        from src.llm_discovery import first_run_suggestion, should_probe

        _first_run_env = os.environ.get("LLM_PROVIDER", "")
        st.session_state["llm_first_run_probed"] = should_probe(persisted=_previous_provider, env=_first_run_env)
        st.session_state["llm_first_run"] = first_run_suggestion(
            persisted=_previous_provider,
            env=_first_run_env,
        )

    _llm_found = st.session_state.get("llm_first_run")
    if _llm_found is not None and not st.session_state.get("llm_found_answered"):
        st.sidebar.success(_llm_found.message())
        _found_yes, _found_no = st.sidebar.columns(2)
        if _found_yes.button("Use it", key="llm_found_use", use_container_width=True):
            save_setting("provider", _llm_found.endpoint.provider)
            save_setting("provider_base_url", _llm_found.endpoint.base_url)
            save_setting("model_name", _llm_found.model)
            st.session_state["llm_found_answered"] = True
            st.rerun()
        if _found_no.button("Choose my own", key="llm_found_own", use_container_width=True):
            st.session_state["llm_found_answered"] = True
            st.rerun()
    elif (
        st.session_state.get("llm_first_run_probed")
        and _llm_found is None
        and not st.session_state.get("llm_none_announced")
    ):
        from src.llm_discovery import CONFIGURE_URL

        st.session_state["llm_none_announced"] = True
        st.sidebar.info(f"No local model found. Start one, or read the [setup guide]({CONFIGURE_URL}).")

    provider = SidebarConfig.render_provider()

    default_provider_url, default_model = get_provider_defaults(provider)

    # j-0306: the one-line update notice, from the local cache only (never a network
    # call here). It appears once per new version per day and never when unknown or
    # when the check is off.
    from src import version_check  # noqa: E402

    _update_notice = version_check.notice()
    if _update_notice:
        st.sidebar.info(_update_notice)

    # B-041: a base URL / model persisted under a DIFFERENT provider (e.g.
    # ollama's http://localhost:11434 left over from an earlier session) must
    # never leak into the newly selected provider's fields. On a provider switch,
    # reset to the current provider's defaults; the save-on-change block below
    # then overwrites the stale values in the settings store.
    _provider_switched = bool(_previous_provider) and _previous_provider != provider
    _base_url_value = (
        default_provider_url
        if _provider_switched
        else (str(load_setting("provider_base_url", "") or "") or default_provider_url)
    )
    _model_value = (
        default_model if _provider_switched else (str(load_setting(SETTING_MODEL_NAME, "") or "") or default_model)
    )

    user_openai_api_key: str | None = None
    if provider_requires_openai_api_key(provider):
        _key_env = api_key_env_var(provider)
        _provider_name = provider_short_label(provider)
        _key_label = {"openai": "OpenAI API Key", "azure-openai": "Azure OpenAI API Key"}.get(provider, "API Key")
        user_openai_api_key = st.sidebar.text_input(
            _key_label,
            type="password",
            key="openai_api_key",
            help=(
                f"Required for {_provider_name}. Stored in memory for this session only - "
                f"never written to disk. Deployments can inject {_key_env} instead."
            ),
        )
        if not (user_openai_api_key or "").strip() and not os.environ.get(_key_env, "").strip():
            st.sidebar.warning(f"Enter your API key to use {_provider_name}.")

    resolved_openai_api_key = resolve_openai_api_key(provider=provider, user_api_key=user_openai_api_key)
    sync_openai_api_key_to_env(provider, resolved_openai_api_key)

    provider_base_url = st.sidebar.text_input(
        "Model address",
        value=_base_url_value,
        # Key includes the provider so switching providers resets the field —
        # Streamlit ignores `value` once a widget has session state (B-041).
        key=f"provider_base_url_{provider}",
    )

    # Propagate user-selected provider to ALL fallback LLMClient() instances
    LLMClient.set_session_provider(provider, provider_base_url)

    # Attempt to fetch models from the provider - bounded (t-1509).
    #
    # This used to construct an LLMClient and call list_models(timeout=15) inline. With no
    # LLM running that cost ~24s on Windows (auto-detect, _detect_local_url per port, two
    # loaded-model probes, then the list), so the browser showed half a page and the
    # licence panel never appeared. The probe now has a hard deadline, is remembered for
    # this session per (provider, base_url), and reports its failure on the page.
    _probe_key = (provider, provider_base_url)
    _probe_now = time.monotonic()
    _cached_probe = st.session_state.get("_model_probe")
    probe: dict[str, Any] = _cached_probe if isinstance(_cached_probe, dict) else {}
    _probe_stale = (
        not probe
        or probe.get("key") != _probe_key
        # A server started after the page loaded must be pickable up by a reload.
        or (_probe_now - float(probe.get("at", 0.0))) > 60.0
    )
    if _probe_stale:
        previous = probe.get("result") if isinstance(probe.get("result"), ProbeResult) else None
        # An unfinished probe is not a verdict: keep what the last one found (t-1514).
        fresh = keep_previous_models(probe_models(provider, provider_base_url), previous)
        probe = {"key": _probe_key, "at": _probe_now, "result": fresh}
        st.session_state["_model_probe"] = probe
    available_models: list[str] = list(probe["result"].models)
    if available_models:
        model_option = st.sidebar.selectbox("Select Model", ["-- Enter manually --"] + available_models)
        if model_option == "-- Enter manually --":
            model_name = st.sidebar.text_input("Model Name", value=_model_value, key=f"model_name_{provider}")
        else:
            model_name = model_option
    else:
        model_name = st.sidebar.text_input("Model", value=_model_value, key=f"model_name_{provider}")

    # Cloud compatible providers have no universal default model (ids differ per
    # endpoint). Say so rather than silently sending a wrong id.
    if provider_requires_openai_api_key(provider) and not str(model_name).strip():
        st.sidebar.warning("Name the model this endpoint serves - model ids differ per provider.")

    LLMClient.set_session_provider(provider, provider_base_url, model_name)

    # B-036 Phase 4: persist base URL + model so the full provider selection
    # (not just the provider key) survives restarts.
    _stored_base_url = str(load_setting("provider_base_url", "") or "")
    if provider_base_url != _stored_base_url:
        save_setting("provider_base_url", provider_base_url)
    _stored_model = str(load_setting(SETTING_MODEL_NAME, "") or "")
    if model_name != _stored_model:
        save_setting(SETTING_MODEL_NAME, model_name)

    # Phase 6d — BYO-LLM health check: first-run "check my LLM" probe. Reuses the
    # same LLMClient construction path as generation so "what the user configured"
    # is exactly "what the probe checks". Runs on click; the report is cached in
    # session state so the result survives the Streamlit rerun that follows a click.
    if st.sidebar.button(
        "Check My LLM",
        icon=":material/stethoscope:",
        use_container_width=True,
        key="check_my_llm_btn",
    ):
        from src.llm_health import build_client, check_llm, render_report

        with st.sidebar.spinner("Checking LLM endpoint…"):
            _hc_client = build_client(provider, base_url=provider_base_url, model=model_name)
            _hc_result = check_llm(_hc_client, requested_model=model_name)
        st.session_state["llm_health_report"] = render_report(_hc_result)
        st.session_state["llm_health_ok"] = _hc_result.ok
        st.session_state["llm_health_key"] = _llm_status_key(provider, provider_base_url, model_name)
        # The health check just finished: replace the stale probe note with its
        # verdict and keep any known model list available.
        _checked_models = list(_hc_result.available_models) or list(probe["result"].models)
        st.session_state["_model_probe"] = {
            "key": _probe_key,
            "at": _probe_now,
            "result": ProbeResult(models=_checked_models, finished=True, elapsed=_hc_result.elapsed_s),
        }

    render_llm_status_sidebar(
        provider=provider,
        base_url=provider_base_url,
        model=model_name,
        probe_result=probe["result"],
        available_models=available_models,
    )

    st.sidebar.divider()
    st.sidebar.subheader("Project")
    # Kept in the sidebar for the current task; Settings shows the same field
    # and the full storage paths, kept in step through the shared callback.
    SidebarConfig.render_project_field(
        container=st.sidebar,
        key="workspace_setting",
        sync_key="workspace_setting_page",
        show_workspace=True,
    )

    # Compact account footer; full activation, update and usage details live in Settings.
    st.sidebar.divider()
    SidebarConfig.render_account_summary(container=st.sidebar)

    # Generation stays flat by default; Settings owns the persisted POM switch.
    # A licence without the Pro claim always runs flat, even with a stale saved True.
    from src.usage_meter import pom_allowed

    pom_mode = bool(load_setting(SETTING_POM_MODE, False)) and pom_allowed()

    # ---------------------------------------------------------------------------
    # Navigation
    # ---------------------------------------------------------------------------
    _PAGE_GENERATOR = st.Page(generator_page, title="Test Generator", icon=":material/science:")
    _PAGE_RUN_FIX = st.Page(run_fix_page, title="Run & Fix", icon=":material/play_arrow:")
    _PAGE_EVIDENCE = st.Page(evidence_page, title="Evidence & Reports", icon=":material/insights:")
    _PAGE_SETTINGS = st.Page(settings_page, title="Settings", icon=":material/settings:", url_path="settings")

    pg = st.navigation([_PAGE_GENERATOR, _PAGE_RUN_FIX, _PAGE_EVIDENCE, _PAGE_SETTINGS])
    pg.run()


# ---------------------------------------------------------------------------
# Page: Test Generator
# ---------------------------------------------------------------------------
def _render_logo_header() -> None:
    """Render the mascot logo + title header."""
    _logo_path = _LOGO
    if _logo_path.exists():
        import base64

        with open(_logo_path, "rb") as f:
            _logo_b64 = base64.b64encode(f.read()).decode()
        st.markdown(
            f"""<div style="display:flex;align-items:center;gap:clamp(16px, 1.5vw, 20px);margin:0 0 1.25rem 0;">
                <img src="data:image/png;base64,{_logo_b64}" alt="TanCat logo"
                     style="width:clamp(72px, 8vw, 88px);height:clamp(72px, 8vw, 88px);object-fit:contain;flex-shrink:0;border-radius:16px;border:1px solid #263241;background:#ffffff;" />
                <div style="min-width:0;flex:1;">
                    <h1 style="margin:0;padding:0;font-size:clamp(2.1rem, 3.6vw, 2.5rem);line-height:1.1;font-weight:700;letter-spacing:-0.02em;color:#f1f5f9;">TanCat</h1>
                    <p style="margin:4px 0 0 0;padding:0;color:#a7b4c2;font-size:0.95rem;line-height:1.5;max-width:52ch;">
                        From user story to Playwright tests.
                    </p>
                </div>
            </div>""",
            unsafe_allow_html=True,
        )
    else:
        st.title("TanCat")
        st.markdown("From user story to Playwright tests.")


def _render_pages_to_scrape() -> None:
    """Render the Test Generator's own target-page controls (moved out of the sidebar)."""
    global base_url, urls_input, consent_mode
    # Migrate legacy auto-keys (label-based) into stable keys.
    if not st.session_state.get("starting_url") and st.session_state.get("Starting URL"):
        st.session_state.starting_url = st.session_state.get("Starting URL")
    if not st.session_state.get("additional_urls") and st.session_state.get("Additional URLs"):
        st.session_state.additional_urls = st.session_state.get("Additional URLs")
    with st.container(border=True):
        st.subheader("Pages to test", icon=":material/language:", anchor=False)
        start_col, consent_col = st.columns([2, 1])
        with start_col:
            base_url = st.text_input(
                "Starting URL",
                placeholder="https://your-site.example/",
                key="starting_url",
            )
        with consent_col:
            _stored_consent = normalize_consent_mode(str(load_setting(SETTING_CONSENT_MODE, "") or ""))
            consent_options = list(CONSENT_MODES)
            consent_mode = st.selectbox(
                "Cookie banners",
                consent_options,
                index=consent_options.index(_stored_consent),
                format_func=_consent_option_label,
                key="consent_mode",
                help=(
                    "Auto-dismiss closes cookie and consent banners automatically before steps. "
                    "Leave-as-is keeps consent banners on screen so your test can see or handle them."
                ),
            )
            if consent_mode != _stored_consent:
                save_setting(SETTING_CONSENT_MODE, consent_mode)
        urls_input = st.text_area(
            "Additional URLs",
            placeholder="https://your-site.example/products\nhttps://your-site.example/cart",
            height=90,
            key="additional_urls",
        )
    if base_url.strip():
        st.session_state.last_starting_url = base_url
    if urls_input.strip():
        st.session_state.last_additional_urls = urls_input


def _build_test_cases(
    *,
    plan: TestPlan,
    provider: str,
    provider_base_url: str,
    model_name: str,
) -> TestTable | None:
    """Build the test cases for a signed-off requirements plan.

    Shared by the Save and Sign Off click and the Build Test Cases button.
    Returns None after recording pipeline_error when expansion fails.
    """
    conditions = list(plan.conditions)
    req_count = len(conditions)
    req_word = "requirement" if req_count == 1 else "requirements"
    try:
        with st.status(f"Building test cases from {req_count} {req_word}...", expanded=False) as status:

            def _on_condition(index: int, total: int) -> None:
                status.update(label=f"Building test case from requirement {index} of {total}...")

            table = build_test_table(
                plan=plan,
                provider=provider,
                provider_base_url=provider_base_url,
                model_name=model_name,
                on_condition=_on_condition,
            )
            case_count = len(table.rows)
            case_word = "case" if case_count == 1 else "cases"
            status.update(
                label=f"Built {case_count} test {case_word} from {req_count} {req_word}",
                state="complete",
            )
        return table
    except Exception as exc:
        st.session_state.pipeline_error = f"Failed to build test cases: {exc}"
        return None


def generator_page() -> None:
    """Test Generator page — the full generation pipeline."""
    _render_logo_header()
    _render_pages_to_scrape()

    # ------------------------------------------------------------------
    # Requirements input
    # ------------------------------------------------------------------
    with st.container(border=True):
        input_mode, raw_requirements_raw, _, _ = RequirementsInput.render(base_url, urls_input)

    if input_mode == "Upload File":
        raw_requirements = raw_requirements_raw
    else:
        raw_requirements = str(
            st.session_state.get("requirements_text") or st.session_state.get("Requirements") or raw_requirements_raw
        )

    user_story, criteria = parse_requirements_text(raw_requirements) if raw_requirements.strip() else ("", "")

    # ------------------------------------------------------------------
    # Requirements to Test
    # ------------------------------------------------------------------
    if raw_requirements.strip():
        with st.expander(
            "Requirements to Test",
            icon=":material/fact_check:",
            expanded=not st.session_state.get("plan_confirmed", False),
        ):
            st.caption("Each row is one requirement - what must be tested. Tick Reviewed, then sign off.")

            build_plan_col, plan_state_col = st.columns([1, 2])
            with build_plan_col:
                if st.button("Build Requirements", type="secondary"):
                    try:
                        st.session_state.test_plan = build_test_plan(
                            user_story=user_story,
                            criteria=criteria,
                            provider=provider,
                            provider_base_url=provider_base_url,
                            model_name=model_name,
                        )
                        st.session_state.plan_confirmed = False
                        st.session_state.test_table = None
                        st.session_state.pipeline_error = ""
                    except Exception as exc:
                        st.session_state.pipeline_error = f"Failed to build requirements: {exc}"
                        st.rerun()

            with plan_state_col:
                current_plan = st.session_state.test_plan
                if isinstance(current_plan, TestPlan):
                    reviewed_count = len(current_plan.reviewed_ids)
                    total_count = len(current_plan.conditions)
                    status_text = (
                        "Requirements signed off" if current_plan.is_ready_for_generation else "Review pending"
                    )
                    st.write(f"Story Ref: `{current_plan.story_ref}`")
                    st.write(f"Requirements reviewed: `{reviewed_count}/{total_count}`")
                    st.write(f"Status: `{status_text}`")
                    flagged_ids_sorted = sorted(c.id for c in current_plan.conditions if c.flagged)
                    if flagged_ids_sorted:
                        flag_word = "requirement" if len(flagged_ids_sorted) == 1 else "requirements"
                        st.warning(
                            f"Flagged: {len(flagged_ids_sorted)} {flag_word} "
                            f"({', '.join(flagged_ids_sorted)}) - ambiguous or exploratory; "
                            "check the expected outcome before signing off.",
                            icon=":material/flag:",
                        )
                    # B-062 option C: surface the one-condition collapse instead of
                    # letting a long story silently produce a single test.
                    single_warning = single_condition_warning(raw_requirements, current_plan.conditions)
                    if single_warning:
                        st.warning(single_warning)
                else:
                    st.write("Build the requirements to review what must be tested before generation.")

            current_plan = st.session_state.test_plan
            if isinstance(current_plan, TestPlan):
                resolved_targets = resolved_targets_from_verdicts(
                    current_plan, st.session_state.get("pipeline_verification_verdicts")
                )
                edited_rows_raw = st.data_editor(
                    plan_rows_from_plan(current_plan, st.session_state.test_table, resolved_targets),
                    width="stretch",
                    num_rows="dynamic",
                    key="living_test_plan_editor",
                    column_config={
                        "reviewed": st.column_config.CheckboxColumn(
                            "Reviewed",
                            help="Tick after checking this requirement.",
                        ),
                        "id": st.column_config.TextColumn("ID", disabled=True),
                        "tests": st.column_config.NumberColumn(
                            "Test cases",
                            disabled=True,
                            help="How many test cases this requirement becomes.",
                        ),
                        "type": st.column_config.SelectboxColumn(
                            PLAN_TYPE_COLUMN_LABEL,
                            options=[
                                "happy_path",
                                "boundary",
                                "negative",
                                "exploratory",
                                "regression",
                                "ambiguity",
                            ],
                            help=PLAN_TYPE_COLUMN_HELP,
                        ),
                        "intent": st.column_config.SelectboxColumn(
                            PLAN_INTENT_COLUMN_LABEL,
                            options=[
                                "element_presence",
                                "element_behavior",
                                "state_assertion",
                                "journey_step",
                                "journey_outcome",
                            ],
                            help=PLAN_INTENT_COLUMN_HELP,
                        ),
                        "text": st.column_config.TextColumn("Requirement"),
                        "expected": st.column_config.TextColumn(
                            "Expected outcome",
                            help="The observable result you should see when this requirement is met. "
                            "Edit it if the suggested outcome is wrong.",
                        ),
                        "resolved_target": st.column_config.TextColumn(
                            "Resolved target",
                            disabled=True,
                            help="What the last generation resolved for this requirement (selector or unverified).",
                        ),
                        "source": st.column_config.TextColumn("Source"),
                        "flagged": st.column_config.CheckboxColumn(
                            "Flagged",
                            help="Needs attention - ambiguous or exploratory requirements are auto-flagged "
                            "by the analyzer; tick to flag manually.",
                        ),
                        "src": st.column_config.SelectboxColumn(
                            PLAN_SRC_COLUMN_LABEL,
                            options=["ai", "manual", "automation"],
                            help=PLAN_SRC_COLUMN_HELP,
                        ),
                    },
                    # Reviewed sits right after ID so it is visible without
                    # scrolling; deletion checkboxes stay in the far-left row
                    # header. Flagged/metadata columns are secondary; Resolved
                    # target only appears once a generation has filled it.
                    column_order=plan_column_order(show_resolved_target=bool(resolved_targets)),
                )
                if hasattr(edited_rows_raw, "to_dict"):  # type: ignore[attr-defined]
                    edited_rows = edited_rows_raw.to_dict("records")  # type: ignore[attr-defined]
                else:
                    edited_rows = list(edited_rows_raw)

                layout_note = (
                    "Tick Reviewed to approve each requirement. Use the row checkboxes on the far left to delete rows."
                )
                if resolved_targets:
                    layout_note += " Resolved target shows what the last generation selected for this requirement."
                st.caption(layout_note)

                plan_action_col, signoff_col = st.columns([3, 2])
                with plan_action_col:
                    st.caption("Save edits without signing off.")
                    if st.button("Save Requirements", type="secondary"):
                        saved_plan = apply_editor_rows(current_plan, edited_rows)
                        st.session_state.test_plan = saved_plan
                        st.session_state.test_table = None
                        st.session_state.plan_confirmed = saved_plan.is_ready_for_generation
                        st.rerun()

                with signoff_col:
                    tester_name = st.text_input(
                        "Tester Name",
                        value=current_plan.tester_name,
                        key="test_plan_tester_name",
                    )
                    sign_off_notes = st.text_area(
                        "Sign-off Notes",
                        value=current_plan.sign_off_notes,
                        height=90,
                        key="test_plan_signoff_notes",
                    )
                    if st.button("Save and Sign Off", type="primary"):
                        signed_plan = apply_editor_rows(current_plan, edited_rows).sign_off(
                            tester_name=tester_name,
                            sign_off_notes=sign_off_notes,
                        )
                        st.session_state.test_plan = signed_plan
                        st.session_state.test_table = None
                        st.session_state.plan_confirmed = signed_plan.is_ready_for_generation
                        if signed_plan.is_ready_for_generation:
                            # One clean sign-off leads straight to the next
                            # actionable step: build the test cases on this click
                            # rather than make the user click another button.
                            table = _build_test_cases(
                                plan=signed_plan,
                                provider=provider,
                                provider_base_url=provider_base_url,
                                model_name=model_name,
                            )
                            if table is not None:
                                st.session_state.test_table = table
                                st.session_state.test_table_editor_version = (
                                    int(st.session_state.get("test_table_editor_version", 0)) + 1
                                )
                                st.session_state.pipeline_error = ""
                        st.rerun()

                if current_plan.unreviewed_ids:
                    pending_ids = ", ".join(sorted(current_plan.unreviewed_ids))
                    st.warning(f"Generation is locked until every requirement is reviewed. Pending: {pending_ids}")
                elif not current_plan.is_ready_for_generation:
                    st.info("All requirements are reviewed. Add tester sign-off to unlock generation.")
                elif isinstance(st.session_state.get("test_table"), TestTable):
                    st.success("Requirements signed off. Review and confirm the test cases below.")
                else:
                    st.success("Requirements signed off.")

    # ------------------------------------------------------------------
    # Test Cases (AI-034 Phase 2) - one row per scenario built from the requirements
    # ------------------------------------------------------------------
    # Rendered as an always-visible bordered section (not an expander) so the
    # next step is on screen straight after sign-off. Sign-off builds the test
    # cases immediately; the Build Test Cases button stays for a retry or rebuild.
    if isinstance(st.session_state.get("test_plan"), TestPlan) and st.session_state.plan_confirmed:
        current_table = st.session_state.test_table
        table_expanded = isinstance(current_table, TestTable)
        with st.container(border=True):
            st.subheader("Test Cases")
            if isinstance(current_table, TestTable):
                total_rows = len(current_table.rows)
                expanded_conditions = len({row.condition_ref for row in current_table.rows})
                row_word = "case" if total_rows == 1 else "cases"
                req_word = "requirement" if expanded_conditions == 1 else "requirements"
                st.success(
                    f"Built {total_rows} test {row_word} from {expanded_conditions} {req_word}. "
                    "Confirm each row below.",
                    icon=":material/check_circle:",
                )
            else:
                st.caption(
                    "Each row is one test case with its step and expected result. Confirm each row before generation."
                )

            build_table_col, table_state_col = st.columns([1, 2])
            with build_table_col:
                if st.button(
                    "Build Test Cases",
                    type="primary" if not table_expanded else "secondary",
                ):
                    table = _build_test_cases(
                        plan=st.session_state.test_plan,
                        provider=provider,
                        provider_base_url=provider_base_url,
                        model_name=model_name,
                    )
                    if table is not None:
                        st.session_state.test_table = table
                        st.session_state.test_table_editor_version = (
                            int(st.session_state.get("test_table_editor_version", 0)) + 1
                        )
                        st.session_state.pipeline_error = ""
                    st.rerun()

            with table_state_col:
                if isinstance(current_table, TestTable):
                    st.write(review_count_label(current_table))

            if isinstance(current_table, TestTable):
                table_rows = test_table_rows(current_table)
                show_basis = any(str(row.get("basis", "")).strip() for row in table_rows)
                table_rows_raw = st.data_editor(
                    table_rows,
                    width="stretch",
                    num_rows="dynamic",
                    key=f"test_table_editor_{st.session_state.get('test_table_editor_version', 0)}",
                    column_config={
                        "reviewed": st.column_config.CheckboxColumn(
                            "Reviewed",
                            help="Tick after checking this test case.",
                        ),
                        "basis": st.column_config.TextColumn(
                            "Basis",
                            disabled=True,
                            help="How the test case was confirmed: read individually, "
                            "or in bulk via Confirm all remaining.",
                        ),
                        "id": st.column_config.TextColumn("ID", disabled=True),
                        "condition_ref": st.column_config.TextColumn(
                            "Requirement",
                            disabled=True,
                            help="The requirement this test case comes from.",
                        ),
                        "intent": st.column_config.TextColumn(
                            "Test case",
                            help="What this test case checks, in plain words.",
                        ),
                        "expected_action": st.column_config.SelectboxColumn(
                            ACTION_HINT_COLUMN_LABEL,
                            options=["SELECT", "CLICK", "FILL", "ASSERT", "NAVIGATE"],
                            help=ACTION_HINT_COLUMN_HELP,
                        ),
                        "expected_target": st.column_config.TextColumn(
                            "Target",
                            help="The element, option or value the step applies to.",
                        ),
                    },
                    column_order=test_table_column_order(show_basis=show_basis),
                )
                if hasattr(table_rows_raw, "to_dict"):  # type: ignore[attr-defined]
                    table_edited_rows = table_rows_raw.to_dict("records")  # type: ignore[attr-defined]
                else:
                    table_edited_rows = list(table_rows_raw)

                edited_table = apply_test_table_rows(current_table, table_edited_rows)
                remaining = len(edited_table.unreviewed_row_ids)
                if st.button(
                    f"Confirm all remaining ({remaining})",
                    type="primary",
                    disabled=remaining == 0,
                ):
                    edited_table = edited_table.confirm_all_remaining()
                    st.session_state.test_table = edited_table
                    # The editor widget still holds the old unchecked boxes;
                    # give it a new key so it redraws from the bulk-confirmed table.
                    st.session_state.test_table_editor_version = (
                        int(st.session_state.get("test_table_editor_version", 0)) + 1
                    )
                    st.rerun()
                if edited_table != current_table:
                    # A tick (or an edit) applies as soon as it changes; the
                    # review is a record of reading, not a second pass.
                    st.session_state.test_table = edited_table
                    st.rerun()

                if not edited_table.is_fully_confirmed:
                    pending_rows = ", ".join(sorted(edited_table.unreviewed_row_ids))
                    st.warning(f"Test cases pending review: {pending_rows}")
                else:
                    st.success("Every test case is reviewed or confirmed.")

    # ------------------------------------------------------------------
    # Credential profiles & journey builder
    # ------------------------------------------------------------------
    additional_urls_list = [u.strip() for u in str(urls_input).splitlines() if u.strip()]
    st.session_state._active_credential_profile = render_credential_profiles()
    st.session_state._active_journey_steps = (
        render_journey_builder(additional_urls_list) if additional_urls_list else None
    )

    # ------------------------------------------------------------------
    # Pipeline execution
    # ------------------------------------------------------------------
    table_for_run = st.session_state.get("test_table")
    table_ready = generation_ready(table_for_run if isinstance(table_for_run, TestTable) else None)
    if bool(raw_requirements.strip()) and st.session_state.plan_confirmed and not isinstance(table_for_run, TestTable):
        st.caption("No test cases built: generation will use the requirements.")
    run_disabled = bool(raw_requirements.strip()) and (not bool(st.session_state.plan_confirmed) or not table_ready)
    if st.button(
        "Generate tests",
        type="primary",
        icon=":material/play_arrow:",
        disabled=run_disabled,
    ):
        st.session_state.pipeline_error = ""
        st.session_state.run_tests_error = ""
        # F2: clear last run's scraper feedback so a failure later in this run
        # cannot leave a stale warning/error on screen.
        st.session_state.pipeline_scraper_warnings = []
        st.session_state.pipeline_scraper_errors = []
        st.session_state.pipeline_journey_captured_count = 0
        raw_requirements_for_run = str(
            st.session_state.get("requirements_text") or st.session_state.get("Requirements") or raw_requirements or ""
        )
        user_story, criteria = (
            parse_requirements_text(raw_requirements_for_run) if raw_requirements_for_run.strip() else ("", "")
        )

        starting_url_value = (
            st.session_state.get("starting_url")
            or st.session_state.get("Starting URL")
            or st.session_state.get("last_starting_url")
            or base_url
        )
        additional_urls_value = (
            st.session_state.get("additional_urls")
            or st.session_state.get("Additional URLs")
            or st.session_state.get("last_additional_urls")
            or urls_input
        )
        target_urls = parse_target_urls(
            str(starting_url_value),
            str(additional_urls_value),
        )

        if not user_story.strip():
            st.session_state.pipeline_error = "Please provide a user story."
        elif not criteria.strip():
            st.session_state.pipeline_error = "Please provide acceptance criteria."
        elif not st.session_state.plan_confirmed:
            st.session_state.pipeline_error = "Build, review, and sign off the requirements before generation."
        elif isinstance(st.session_state.get("test_table"), TestTable) and not table_ready:
            st.session_state.pipeline_error = "Review every test case, or use Confirm all remaining, before generation."
        else:
            try:
                with st.status("Executing intelligent pipeline...", expanded=True) as status:
                    st.write(f"Requirements raw length: {len(raw_requirements_for_run)}")
                    st.write(f"Starting URL raw: {starting_url_value!r}")
                    st.write(f"Additional URLs raw: {additional_urls_value!r}")
                    st.write(f"Target URLs ({len(target_urls)}): {target_urls}")
                    st.write("Phase 1: Generating placeholder skeleton")
                    st.write("Phase 2: Scraping target pages")
                    st.write("Phase 3: Resolving placeholders into real selectors")

                    session = PipelineSessionState({str(k): v for k, v in st.session_state.items()})
                    asyncio.run(
                        run_pipeline(
                            user_story=user_story,
                            criteria=criteria,
                            provider=provider,
                            provider_base_url=provider_base_url,
                            model_name=model_name,
                            target_urls=target_urls,
                            consent_mode=consent_mode,
                            reviewed_conditions=(
                                table_to_conditions(st.session_state.test_table)
                                if isinstance(st.session_state.test_table, TestTable)
                                and st.session_state.test_table.confirmed_row_ids
                                else (
                                    st.session_state.test_plan.conditions
                                    if isinstance(st.session_state.test_plan, TestPlan)
                                    else None
                                )
                            ),
                            session=session,
                            credential_profile=st.session_state._active_credential_profile,
                            journey_steps=st.session_state._active_journey_steps,
                            pom_mode=pom_mode,
                        )
                    )
                    _PIPELINE_KEYS = {
                        "pipeline_results",
                        "pipeline_skeleton",
                        "pipeline_saved_path",
                        "pipeline_manifest_path",
                        "pipeline_error",
                        "pipeline_unresolved",
                        "pipeline_selector_reuses",
                        "pipeline_scraped_pages",
                        "pipeline_urls",
                        "pipeline_criteria",
                        "pipeline_conditions",
                        "pipeline_verification_verdicts",
                        "pipeline_run_result",
                        "pipeline_run_output",
                        "pipeline_run_command",
                        "pipeline_run_return_code",
                        "pipeline_local_report",
                        "pipeline_jira_report",
                        "pipeline_jira_blocked",
                        "pipeline_html_report",
                        "pipeline_local_report_path",
                        "pipeline_jira_report_path",
                        "pipeline_html_report_path",
                        "pipeline_scraper_warnings",
                        "pipeline_scraper_errors",
                        "pipeline_journey_captured_count",
                    }
                    for key in _PIPELINE_KEYS:
                        value = session.get(key)
                        if value is not None:
                            st.session_state[key] = value
                    saved_table = st.session_state.get("test_table")
                    saved_path = st.session_state.get("pipeline_saved_path")
                    if isinstance(saved_table, TestTable) and saved_path:
                        package_dir = Path(str(saved_path))
                        if package_dir.is_file():
                            package_dir = package_dir.parent
                        try:
                            write_table_record(saved_table, package_dir)
                        except OSError as exc:
                            st.warning(f"Could not write the test-table review record: {exc}")
                    status.update(label="Pipeline complete", state="complete", expanded=False)
            except Exception as exc:
                st.session_state.pipeline_error = str(exc)

    if st.session_state.pipeline_error:
        st.error(st.session_state.pipeline_error)
    # ------------------------------------------------------------------
    # Scraper warnings / errors
    # ------------------------------------------------------------------
    if st.session_state.get("pipeline_scraper_warnings"):
        for warning in st.session_state.pipeline_scraper_warnings:
            st.warning(f"Scraper: {warning}", icon=":material/warning:")

    if st.session_state.get("pipeline_scraper_errors"):
        for error in st.session_state.pipeline_scraper_errors:
            st.error(f"Scraper: {error}", icon=":material/error:")

    # ------------------------------------------------------------------
    # Handoff to Run & Fix (one completion box, one primary action)
    # ------------------------------------------------------------------
    captured_pages_count = int(st.session_state.get("pipeline_journey_captured_count") or 0)
    if st.session_state.get("pipeline_results"):
        with st.container(border=True):
            st.success(
                "Suite generated - open Run & Fix to execute it, repair locators, and review evidence.",
                icon=":material/check_circle:",
            )
            if captured_pages_count:
                st.caption(f"Captured context from {captured_pages_count} pages during generation.")
            if st.button("Go to Run & Fix", type="primary", icon=":material/play_arrow:"):
                st.switch_page(_PAGE_RUN_FIX)
    elif captured_pages_count:
        st.caption(f"Captured context from {captured_pages_count} pages during generation.")


def _render_run_evidence(package_root: str) -> None:
    """Render this run's evidence (sidecars + screenshots) for the current package.

    The sidecars are written fresh on every test run, so the files present in
    the package's evidence folder (``runs/<id>/evidence`` for a run package,
    ``<package>/evidence`` for a legacy one) are the current run's evidence.
    Screenshot paths inside the sidecar steps reference this run's PNGs.
    """
    from src.paths import evidence_dir_for_package

    pkg = Path(package_root)
    if pkg.is_file():
        pkg = pkg.parent
    # t-1965: a run package keeps its evidence beside package/ (runs/<id>/evidence);
    # the resolver prefers that sibling folder, else the legacy <package>/evidence.
    evidence_dir = evidence_dir_for_package(pkg)
    if not evidence_dir.exists():
        return
    sidecars = sorted(evidence_dir.glob("*.evidence.json"))
    if not sidecars:
        return

    status_icons = {
        "passed": ":material/check_circle:",
        "failed": ":material/error:",
        "error": ":material/error:",
        "skipped": ":material/skip_next:",
    }
    status_labels = {"passed": "Passed", "failed": "Failed", "error": "Failed", "skipped": "Skipped"}

    st.divider()
    with st.expander(
        f"Evidence — this run ({len(sidecars)} tests)",
        icon=":material/photo_library:",
        expanded=False,
    ):
        for sidecar in sidecars:
            from src.gantt_utils import safe_read_sidecar

            data = safe_read_sidecar(sidecar)
            if not data:
                continue
            test_meta = data.get("test") or {}
            test_name = str(test_meta.get("name", sidecar.stem))
            steps = data.get("steps") or []
            from src.evidence_loader import effective_test_status

            status = effective_test_status(test_meta, steps if isinstance(steps, list) else [])
            icon = status_icons.get(status, ":material/pending:")
            screenshots: list[Path] = []
            for s in steps:
                shot = s.get("screenshot")
                if shot:
                    candidate = evidence_dir / Path(str(shot)).name
                    if candidate.exists():
                        screenshots.append(candidate)
            with st.expander(test_name, icon=icon, expanded=False):
                status_label = status_labels.get(status, status.replace("_", " ").title())
                step_word = "step" if len(steps) == 1 else "steps"
                shot_word = "screenshot" if len(screenshots) == 1 else "screenshots"
                st.caption(f"{status_label} · {len(steps)} {step_word} · {len(screenshots)} {shot_word}")
                for s in steps:
                    r = s.get("result") or {}
                    label = str(s.get("label") or s.get("type") or "?")
                    step_status = str(r.get("status") or "?")
                    step_label = status_labels.get(step_status, step_status.replace("_", " ").title())
                    shot = s.get("screenshot")
                    has_shot = bool(shot and (evidence_dir / Path(str(shot)).name).exists())
                    st.write(f"- **{step_label}** — {label}")
                    if has_shot:
                        st.image(str(evidence_dir / Path(str(shot)).name), width="stretch")


# ---------------------------------------------------------------------------
# Page: Run & Fix
# ---------------------------------------------------------------------------
def run_fix_page() -> None:
    """Run & Fix page — execute the current suite, repair failures, review evidence."""
    st.title("Run & Fix", icon=":material/play_arrow:")
    st.caption("Run the current suite, fix failing/skipped tests, and review this run's evidence.")

    # A package loaded from the sidebar should surface here without forcing a
    # re-run first — hydrate the pipeline state from the loaded manifest.
    loaded_manifest = st.session_state.get("loaded_package_manifest")
    if not loaded_manifest:
        # Auto-restore the last-loaded package (persisted in the settings
        # store) so a fresh session / page reload does not blank the page.
        from src.pipeline_artifact_manager import find_existing_packages

        _last = str(load_setting(SETTING_LAST_PACKAGE, "") or "")
        if _last:
            for _pkg in find_existing_packages(get_storage().generated_tests_dir()):
                if _pkg.package_name == _last:
                    st.session_state.loaded_package_manifest = _pkg.to_dict()
                    st.session_state.loaded_package_root = str(get_storage().generated_tests_dir() / _last)
                    loaded_manifest = st.session_state.get("loaded_package_manifest")
                    break
    if not st.session_state.get("pipeline_results") and loaded_manifest:
        loaded_root = st.session_state.get("loaded_package_root", "")
        if loaded_root and Path(loaded_root).exists():
            test_files = list(loaded_manifest.get("generated_test_files") or [])
            test_paths = [Path(loaded_root) / f for f in test_files]
            test_paths = [tp for tp in test_paths if tp.exists()] or sorted(Path(loaded_root).glob("test_*.py"))
            if test_paths:
                st.session_state.pipeline_saved_path = str(loaded_root)
                st.session_state.pipeline_manifest_path = str(Path(loaded_root) / "package_manifest.json")
                st.session_state.pipeline_results = "\n".join(tp.read_text(encoding="utf-8") for tp in test_paths)
                save_setting(SETTING_LAST_PACKAGE, loaded_manifest.get("package_name", ""))
                # Hydrate criteria too — reports and the coverage traceability
                # table build rows from pipeline_criteria, which is empty when
                # a package is loaded without generating in this session.
                if not st.session_state.get("pipeline_criteria"):
                    from src.ui_pipeline import parse_requirements_text

                    _story = str(loaded_manifest.get("source_story") or "")
                    _, _criteria = parse_requirements_text(_story)
                    st.session_state.pipeline_criteria = _criteria

    has_suite = bool(
        st.session_state.get("pipeline_results")
        or st.session_state.get("pipeline_saved_path")
        or is_run_result(st.session_state.get("pipeline_run_result"))
    )
    with st.expander("Saved Packages", icon=":material/inventory_2:", expanded=not has_suite) as _saved_box:
        SavedPackagePanel().render_loader(container=_saved_box, key_prefix="run_fix_packages")
    if not has_suite:
        with st.container(border=True):
            st.subheader("No current suite loaded", icon=":material/folder_open:")
            st.write(
                "Generate tests on the **Test Generator** page, or load a saved package from **Saved Packages** above."
            )
            if st.button("Go to Test Generator", type="primary", icon=":material/science:"):
                st.switch_page(_PAGE_GENERATOR)
        return

    saved_path = str(st.session_state.get("pipeline_saved_path", "") or "")
    if saved_path:
        render_suite_identity(saved_path)

    # Run & repair is the page's primary task: lead with the actions.
    if saved_path or st.session_state.get("pipeline_results"):
        ResultsPanel.render_run_section()

    run_result = st.session_state.get("pipeline_run_result")
    if is_run_result(run_result):
        RunResultsDisplay.render(run_result)

        # This-run evidence — gated on a run actually happening in this
        # session, so the page never shows stale sidecars from a previous
        # session/run as "this run".
        _run_evidence_root = st.session_state.get("pipeline_saved_path") or st.session_state.get("loaded_package_root")
        if _run_evidence_root:
            _render_run_evidence(str(_run_evidence_root))

    # ------------------------------------------------------------------
    # Export panel (lives here so you export the package you can see)
    # ------------------------------------------------------------------
    if st.session_state.pipeline_saved_path:
        with st.expander("Export Test Package", icon=":material/upload_file:", expanded=False):
            export_mode_choice = st.selectbox(
                "Export Mode",
                options=["Flat (inline locators)", "POM (page-object modules)"],
                help=("Flat: single test files with inline locators. POM: separate page-object modules."),
                key="export_mode_selection",
            )

            # B-036 Phase 4: Jira project key is an export-time field —
            # persisted, default "TEST". It is shown in the Jira-ready
            # Markdown report header (``PipelineReportService``). Jira-ready
            # Markdown is Pro-only, so the field is hidden on a free licence.
            from src.licensing.license import feature_enabled
            from src.report_formats import DEFAULT_JIRA_PROJECT_KEY, normalise_jira_project_key
            from src.usage_meter import JIRA_REQUIRES_PRO_MESSAGE, UsageMeter

            _jira_available = feature_enabled("jira_export") or not UsageMeter().enforcement_on
            if _jira_available:
                _stored_jira_key = (
                    normalise_jira_project_key(
                        str(load_setting(SETTING_JIRA_PROJECT_KEY, DEFAULT_JIRA_PROJECT_KEY) or "")
                    )
                    or DEFAULT_JIRA_PROJECT_KEY
                )
                jira_project_key = st.text_input(
                    "Jira Project Key",
                    value=_stored_jira_key,
                    max_chars=10,
                    help="Prefix shown in the Jira-ready Markdown report header (default TEST).",
                    key="jira_project_key",
                )
                _edited_jira_key = normalise_jira_project_key(jira_project_key) or DEFAULT_JIRA_PROJECT_KEY
                if _edited_jira_key != _stored_jira_key:
                    save_setting(SETTING_JIRA_PROJECT_KEY, _edited_jira_key)
            else:
                st.caption(JIRA_REQUIRES_PRO_MESSAGE)

            if st.button(
                "Export Clean Package",
                type="primary",
                key="export_button",
                icon=":material/inventory_2:",
            ):
                from src.export_service import export_clean_suite, resolve_source_package_dir
                from src.pipeline_models import ExportMode

                export_mode = ExportMode.FLAT if "Flat" in export_mode_choice else ExportMode.POM
                st.session_state.pop("export_result", None)

                try:
                    with st.status("Exporting clean test package...", expanded=True) as status:
                        source_path = resolve_source_package_dir(st.session_state.pipeline_saved_path)
                        st.write(f"Source: {source_path}")
                        st.write(f"Mode: {'POM' if export_mode == ExportMode.POM else 'Flat'}")

                        # j-0589: keep exports in the visible workspace folder,
                        # not relative to wherever the installed app was started.
                        export_base = get_storage().workspace_dir() / "exported_tests"
                        result = export_clean_suite(
                            source_package_dir=source_path,
                            export_mode=export_mode,
                            output_base_dir=str(export_base),
                            story_slug=st.session_state.get("story_slug", ""),
                        )

                        st.write(f"- Test files: {len(result.test_files)}")
                        st.write(f"- Page objects: {len(result.page_objects)}")
                        st.write("- Conftest: 1")
                        st.write("- README: 1")

                        st.session_state.export_result = result
                        status.update(label="Export complete", state="complete", expanded=False)
                except FileNotFoundError as exc:
                    st.error(f"Export failed: {exc}", icon=":material/error:")
                except Exception as exc:
                    st.error(f"Export failed: {exc}", icon=":material/error:")

            export_result = st.session_state.get("export_result")
            if export_result:
                export_path = Path(str(export_result.export_dir)).resolve()
                st.success(
                    f"Test package exported to: `{export_path}`",
                    icon=":material/check_circle:",
                )
                st.caption("Open this folder to see the package.")

    if st.session_state.get("pipeline_bug_report"):
        st.subheader("Bug report", icon=":material/bug_report:")
        st.code(st.session_state.pipeline_bug_report, language="text")
        if st.session_state.get("pipeline_bug_report_path"):
            st.download_button(
                label="Download Bug Report",
                data=st.session_state.pipeline_bug_report,
                file_name="bug_report.txt",
                mime="text/plain",
                icon=":material/download:",
            )

    # ------------------------------------------------------------------
    # Generated suite files — supporting detail, not the first screen.
    # ------------------------------------------------------------------
    if st.session_state.get("pipeline_results"):
        with st.expander("Generated suite", icon=":material/code:", expanded=False):
            ResultsPanel.render_tabs(
                results=st.session_state.pipeline_results,
                skeleton=st.session_state.pipeline_skeleton,
                saved_path=st.session_state.pipeline_saved_path,
                manifest_path=st.session_state.pipeline_manifest_path,
            )


# ---------------------------------------------------------------------------
# Page: Evidence & Reports
# ---------------------------------------------------------------------------
def evidence_page() -> None:
    """Evidence & Reports page — screenshots, heatmaps, test durations, run history."""
    st.title("Evidence & Reports", icon=":material/insights:")
    st.caption("Annotated test journeys, suite and coverage heatmaps, test durations, and saved packages.")

    SavedPackagePanel().render_main_panel()

    st.divider()
    base_dir = get_storage().generated_tests_dir()
    EvidenceViewer(base_dir).render()

    RunComparison().render()


# ---------------------------------------------------------------------------
# Page: Settings
# ---------------------------------------------------------------------------
def settings_page() -> None:
    """Settings page - generation, learning, browser/OCR, data/storage, account."""
    SettingsPage.render()


if __name__ == "__main__":
    main()
