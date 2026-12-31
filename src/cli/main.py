"""
TanCat - interactive CLI entry point

An interactive, menu-driven CLI that guides users through the full
pipeline: requirements input, LLM config, URL setup, test generation,
execution, and report viewing.  Mirrors the Streamlit app workflow.

This file is the slim orchestrator. Extracted modules:
- src/cli/color.py          — ANSI colour helpers
- src/cli/session.py        — Session dataclass and factory
- src/cli/menu_renderer.py  — Menu rendering, input prompts, LLM config
- src/cli/pipeline_runner.py — Pipeline execution, test running, reports
"""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import platform
import subprocess
import sys
from pathlib import Path

# Force UTF-8 encoding on Windows Git Bash (MINGW64)
if sys.stdout.encoding and sys.stdout.encoding.upper() not in ("UTF-8", "UTF8", "CP65001"):
    try:
        sys.stdout = io.TextIOWrapper(open(sys.stdout.fileno(), "wb"), encoding="utf-8", write_through=True)
        sys.stderr = io.TextIOWrapper(open(sys.stderr.fileno(), "wb"), encoding="utf-8", write_through=True)
    except OSError, io.UnsupportedOperation:
        pass

from src.journey_scraper import CredentialProfile, JourneyStep
from src.llm_client import LLMClient
from src.provider_config import get_provider_defaults, resolve_openai_api_key, sync_openai_api_key_to_env
from src.settings_store import load_setting, save_setting, save_settings

from .color import error, green, print_text, warning, yellow
from .headless import (
    add_check_llm_parser,
    add_run_parser,
    check_llm_main,
)
from .headless import run as run_headless
from .menu_renderer import (
    NavigationRequest,
    _reset_menu_stack,
    collect_authentication,
    collect_consent_mode,
    collect_journey_steps,
    collect_urls,
    collect_user_story,
    configure_llm,
    list_saved_packages,
    pause_nav,
    pop_menu,
    print_header,
    print_menu,
    push_menu,
    read_optional,
    render_nav,
    select_saved_package,
    set_raise_on_nav,
    show_package_metadata,
)
from .pipeline_runner import (
    build_test_plan,
    build_test_table_interactive,
    bundle_evidence_zip,
    export_clean_package,
    generate_bug_report,
    generate_evidence_html,
    generate_reports,
    repair_locator_cli,
    run_generated_tests,
    run_pipeline,
    self_heal_cli,
    show_scrape_summary,
    show_skeleton,
    view_failure_diagnostics,
    view_reports,
    view_saved_package_diagnostics,
)
from .retro_ui import render_state
from .session import Session, create_session

# Force UTF-8 encoding on Windows when running under Git Bash (MINGW64)
# where stdout may default to cp1252, causing UnicodeEncodeError for
# box-drawing characters (┌, ─, ┐ etc.) used in the retro UI.
# Ensure line buffering so menu output flushes when stdout is redirected.
stdout_stream = sys.stdout
if hasattr(stdout_stream, "reconfigure"):
    stdout_stream.reconfigure(encoding="utf-8", line_buffering=True)
else:
    if stdout_stream.encoding and stdout_stream.encoding.upper() not in ("UTF-8", "UTF8", "CP65001"):
        sys.stdout = open(
            stdout_stream.fileno(),
            mode="w",
            encoding="utf-8",
            buffering=1,
            closefd=False,
        )  # pyright: ignore[assignment]
    else:
        sys.stdout = open(
            stdout_stream.fileno(),
            mode="w",
            encoding=stdout_stream.encoding or "utf-8",
            buffering=1,
            closefd=False,
        )  # pyright: ignore[assignment]

try:
    from dotenv import load_dotenv as _load_dotenv

    _load_dotenv()
except ImportError:
    pass  # python-dotenv not installed — env must be set externally

# ── Main menu ─────────────────────────────────────────────────────────────


_LEAVE_MESSAGE_FREE = (
    "Your story, URL and requirements are not saved between runs; your LLM settings, consent mode and POM mode are."
)
_LEAVE_MESSAGE_PRO = (
    "Your story, URL and requirements are not saved between runs; your LLM settings, "
    "consent mode, POM mode and the Jira key are."
)


def _leave_message() -> str:
    """Quit line for the licence in force: Free does not save a Jira key."""
    from src.usage_meter import jira_key_allowed

    return _LEAVE_MESSAGE_PRO if jira_key_allowed() else _LEAVE_MESSAGE_FREE


def _apply_project_storage() -> None:
    """Apply the persisted project's workspace + RAG scope (t-0581).

    The Streamlit UI maps a named project to its storage workspace and RAG
    scope (``src.project``); the interactive CLI did neither, so a UI project
    and a CLI run of the same project used two stores and two identities. Reuse
    the same mapping here so the CLI reads the answers the UI learned.
    """
    import os

    from src.project import apply_rag_scope, project_workspace
    from src.settings_store import load_setting
    from src.storage import init_storage

    # "workspace" is SETTING_WORKSPACE in src/ui/ui_sidebar.py; a literal here
    # avoids importing the Streamlit module into the CLI.
    stored_project = str(load_setting("workspace", "") or "").strip()
    apply_rag_scope(stored_project)
    init_storage(workspace=project_workspace(stored_project, os.environ.get("WORKSPACE", "")))


def _offer_found_endpoint(session: Session) -> None:
    """t-1633: on first start, offer the model the probe found instead of asking.

    The same helper the Streamlit sidebar uses. Silent on a machine with a provider
    saved or set in the environment; one line and a short wait otherwise. "Configure
    LLM" then opens on the found provider, so accepting is the default action.
    """
    from src.llm_discovery import NOTHING_FOUND, first_run_suggestion, should_probe

    persisted = str(load_setting("provider", "") or "")
    env = os.environ.get("LLM_PROVIDER", "")
    if not should_probe(persisted=persisted, env=env):
        return

    suggestion = first_run_suggestion(persisted=persisted, env=env)
    session.model_checked = True
    if suggestion is None:
        session.model_available = False
        print_text(f"  {NOTHING_FOUND}\n")
        return

    session.provider = suggestion.endpoint.provider
    session.provider_base_url = suggestion.endpoint.base_url
    session.model_name = suggestion.model
    session.model_available = True
    _apply_session_llm_config(session)
    print_text(f"  Found {suggestion.endpoint.label} at {suggestion.endpoint.base_url} - using it.\n")


async def interactive_session() -> int:
    """Run the full interactive CLI session. Returns the process exit code."""
    _apply_project_storage()
    session = create_session()  # type: ignore[call-arg]
    if not session.pom_mode and bool(load_setting("pom_mode", False)):
        from src.usage_meter import pom_refusal

        _pom_notice = pom_refusal()
        if _pom_notice:
            print(
                yellow(f"  Page Object Model mode stores page elements in reusable files. {_pom_notice} Running flat.")
            )
    _apply_session_llm_config(session)
    _offer_found_endpoint(session)
    _reset_menu_stack()
    exit_code = 0

    set_raise_on_nav(True)
    try:
        while True:
            try:
                print_header("TanCat")

                from src.usage_meter import jira_key_allowed

                jira_available = jira_key_allowed()
                # Build dynamic menu based on session state
                menu_items: list[str] = []

                if not session.raw_requirements:
                    menu_items.extend(["Configure LLM", "Check LLM", "Enter User Story"])
                else:
                    menu_items.extend(["Re-configure LLM", "Check LLM"])
                    if not session.starting_url:
                        menu_items.append("Enter Target URLs")
                    else:
                        menu_items.append("Re-enter Target URLs")

                    menu_items.append("Cookie banners")
                    menu_items.append("Page Object Model mode (Pro)")
                    if jira_available:
                        menu_items.append("Jira Project Key")

                    # Authentication / Journey (AI-009 Phase B)
                    auth_label = "Sign-in details"
                    if session.credential_profile:
                        auth_label = f"Sign-in details ({session.credential_profile.label})"
                    menu_items.append(auth_label)

                    journey_label = "Extra steps before reading the page"
                    if session.journey_steps:
                        journey_label = f"Extra steps before reading the page ({len(session.journey_steps)} steps)"
                    menu_items.append(journey_label)

                    if not session.plan_confirmed:
                        menu_items.append("Requirements to test")
                    else:
                        menu_items.append("Review requirements")
                        if session.test_table is None or not session.test_table_confirmed:
                            menu_items.append("Test cases")
                        else:
                            menu_items.append("Review test cases")

                    menu_items.append("Generate tests")

                if session.pipeline_results:
                    menu_items.extend(
                        [
                            "View Generated Code",
                            "View Skeleton",
                            "View Scrape Summary",
                            "Run Generated Tests",
                            "Re-run Failed Only",
                            "Generate Reports",
                            "View Reports",
                            "View Failure Diagnostics",
                            "Generate Bug Report",
                            "Fix the missing element",
                            "Self-Heal Failed Tests",
                            "Export Clean Package",
                            "Bundle Evidence (Zip)",
                            "Generate Evidence HTML",
                        ]
                    )

                # AI-026: persisted-package commands (always available)
                if session.loaded_package_manifest:
                    manifest = session.loaded_package_manifest
                    test_count = len(manifest.generated_test_files)
                    run_count = manifest.run_results_count or 0
                    state_label = f"{test_count} tests, {run_count} runs"
                    menu_items.extend(
                        [
                            f"Loaded : {manifest.package_name} ({state_label})",
                            "Show Package Metadata",
                            "Re-run Saved Suite",
                            "View Saved Package Diagnostics",
                            "Clear Loaded Package",
                        ]
                    )
                else:
                    menu_items.append("Load Existing Generated Tests")

                # Show current state summary
                state: list[str] = []
                if session.model_available is False:
                    state.append("  Model: not set up yet")
                elif session.provider:
                    from src.cli.menu_renderer import model_state_label

                    state.append(f"  Model: {model_state_label(session)}")
                if session.starting_url:
                    state.append(f"  URL : {session.starting_url}")
                if session.raw_requirements:
                    state.append(f"  Story : {len(session.raw_requirements)} chars")
                    from src.cli.menu_renderer import consent_state_label

                    state.append(f"  Cookie banners: {consent_state_label(session.consent_mode)}")
                    state.append(f"  Page Object Model: {'ON' if session.pom_mode else 'OFF'}")
                    if jira_available:
                        state.append(f"  Jira : {session.jira_project_key or 'TEST'}")
                if session.plan_confirmed:
                    state.append("  Requirements: Approved")
                if session.pipeline_saved_path:
                    state.append(f"  Out   : {session.pipeline_saved_path}")
                render_state(state)
                print()

                # Build context-sensitive shortcuts (Q/Quit is auto-added by menu_renderer)
                main_shortcuts: list[tuple[str, str]] = []
                if session.raw_requirements and session.starting_url:
                    main_shortcuts.append(("G", "Generate tests"))
                if session.pipeline_results:
                    main_shortcuts.append(("V", "View Reports"))

                idx = print_menu(menu_items, "Main menu", shortcuts=main_shortcuts)

                # print_menu returns -1 when user presses Q (Quit shortcut)
                if idx < 0:
                    print(yellow(f"  {_leave_message()}"))
                    return exit_code

                # Route to handler
                if idx == 0 and (menu_items[0] == "Configure LLM" or menu_items[0] == "Re-configure LLM"):
                    _configure_llm_inline(session)
                elif menu_items[idx] == "Check LLM":
                    _check_llm_inline(session)
                elif menu_items[idx] == "Enter User Story":
                    _collect_user_story_inline(session)
                elif menu_items[idx] in ("Enter Target URLs", "Re-enter Target URLs"):
                    _collect_urls_inline(session)
                elif menu_items[idx] == "Cookie banners":
                    _collect_consent_inline(session)
                elif menu_items[idx] == "Page Object Model mode (Pro)":
                    from src.usage_meter import pom_refusal

                    refusal = pom_refusal()
                    if refusal:
                        session.pom_mode = False
                        print(yellow(f"  Page Object Model mode stores page elements in reusable files. {refusal}"))
                    else:
                        session.pom_mode = not session.pom_mode
                        save_setting("pom_mode", session.pom_mode)  # B-036 Phase 4: persist
                        if session.pom_mode:
                            print(green("  Page Object Model mode: ON - generated tests will include page objects"))
                        else:
                            print(
                                yellow("  Page Object Model mode: OFF - generated tests will use inline locators only")
                            )
                    pause_nav()
                elif menu_items[idx] == "Jira Project Key":
                    if not jira_key_allowed():
                        from src.usage_meter import JIRA_REQUIRES_PRO_MESSAGE

                        print(yellow(f"  {JIRA_REQUIRES_PRO_MESSAGE}"))
                        pause_nav()
                        continue
                    render_nav()
                    from src.report_formats import DEFAULT_JIRA_PROJECT_KEY, normalise_jira_project_key

                    new_key = (
                        normalise_jira_project_key(
                            read_optional(
                                f"  Jira project key (current: {session.jira_project_key or 'TEST'})",
                                default=session.jira_project_key or "TEST",
                            )
                        )
                        or DEFAULT_JIRA_PROJECT_KEY
                    )
                    session.jira_project_key = new_key
                    save_setting("jira_project_key", new_key)  # B-036 Phase 4: persist
                    print(green(f"  ✓ Jira project key set to '{new_key}'"))
                    pause_nav()
                elif "Sign-in details" in menu_items[idx]:
                    _collect_authentication_inline(session)
                elif "Extra steps before reading the page" in menu_items[idx]:
                    _collect_journey_inline(session)
                elif menu_items[idx] in ("Requirements to test", "Review requirements"):
                    await build_test_plan(session)
                elif menu_items[idx] in ("Test cases", "Review test cases"):
                    build_test_table_interactive(session)
                elif menu_items[idx] == "Generate tests":
                    # Clear the flag first so the exit code reflects THIS run, not a
                    # stale failure from an earlier one (run_pipeline does not reset it).
                    session.pipeline_error = ""
                    await run_pipeline(session)
                    exit_code = 1 if session.pipeline_error else 0
                elif menu_items[idx] == "View Generated Code":
                    print_header("Generated Code")
                    print(session.pipeline_results or "")
                elif menu_items[idx] == "View Skeleton":
                    show_skeleton(session)
                elif menu_items[idx] == "View Scrape Summary":
                    show_scrape_summary(session)
                elif menu_items[idx] == "Run Generated Tests":
                    run_generated_tests(session, rerun_failed=False)
                elif menu_items[idx] == "Re-run Failed Only":
                    run_generated_tests(session, rerun_failed=True)
                elif menu_items[idx] == "Generate Reports":
                    generate_reports(session)
                elif menu_items[idx] == "View Reports":
                    view_reports(session)
                elif menu_items[idx] == "View Failure Diagnostics":
                    view_failure_diagnostics(session)
                elif menu_items[idx] == "Generate Bug Report":
                    generate_bug_report(session)
                elif menu_items[idx] == "Fix the missing element":
                    repair_locator_cli(session)
                elif menu_items[idx] == "Self-Heal Failed Tests":
                    self_heal_cli(session)
                elif menu_items[idx] == "Export Clean Package":
                    export_clean_package(session)
                elif menu_items[idx] == "Bundle Evidence (Zip)":
                    bundle_evidence_zip(session)
                elif menu_items[idx] == "Generate Evidence HTML":
                    generate_evidence_html(session)
                # AI-026: persisted-package commands
                elif menu_items[idx] == "Load Existing Generated Tests":
                    _load_saved_packages_inline(session)
                elif menu_items[idx] == "Show Package Metadata":
                    _show_package_metadata_inline(session)
                elif menu_items[idx] == "Re-run Saved Suite":
                    _rerun_saved_suite(session)
                elif menu_items[idx] == "View Saved Package Diagnostics":
                    _view_saved_package_diagnostics_inline(session)
                elif menu_items[idx] == "Clear Loaded Package":
                    _clear_loaded_package(session)

            except NavigationRequest as nav:
                if nav.action == "quit":
                    print(yellow(f"  {_leave_message()}"))
                    return exit_code
                if nav.action == "main":
                    _reset_menu_stack()
                continue
    finally:
        set_raise_on_nav(False)


# ── Inline wrappers (mutate session via menu_renderer returns) ────────────


def _apply_session_llm_config(session: Session) -> None:
    """Propagate session LLM settings to LLMClient fallbacks and cloud auth."""
    api_key = resolve_openai_api_key(provider=session.provider)
    sync_openai_api_key_to_env(session.provider, api_key)
    LLMClient.set_session_provider(session.provider, session.provider_base_url, session.model_name)


def _configure_llm_inline(session: Session) -> None:
    push_menu("Model settings")
    try:
        _configure_llm_inline_inner(session)
    finally:
        pop_menu()


def _check_llm_inline(session: Session) -> None:
    """Phase 6d — BYO-LLM health check (CLI). Runs the same probe as the UI.

    Uses the session's configured provider/base_url/model (what the user will
    actually generate with) and prints a ✓/✗ report + actionable errors.
    """
    if not session.provider:
        print(yellow("  No LLM provider configured yet — choose 'Configure LLM' first."))
        pause_nav()
        return

    from src.llm_health import build_client, check_llm, render_report

    print_text("  Checking LLM endpoint…\n")
    client = build_client(
        session.provider, base_url=session.provider_base_url or None, model=session.model_name or None
    )
    result = check_llm(client, requested_model=session.model_name or None)
    session.model_checked = True
    session.model_available = result.ok
    print(render_report(result))
    print()
    if result.ok:
        print(green("  \u2713 Model server is ready - proceed to enter a user story."))
    else:
        print(yellow("  Fix the model connection above, then choose Check LLM again."))
    pause_nav()


def _configure_llm_inline_inner(session: Session) -> None:
    provider, base_url, model = configure_llm(session.provider, session.provider_base_url, session.model_name)
    session.provider = provider
    session.provider_base_url = base_url
    session.model_name = model
    session.model_checked = False
    session.model_available = None
    # B-036 Phase 4: persist LLM config so it survives CLI restarts.
    save_settings(
        {
            "provider": provider,
            "provider_base_url": base_url,
            "model_name": model,
        }
    )
    _apply_session_llm_config(session)


def _collect_user_story_inline(session: Session) -> None:
    session.raw_requirements = collect_user_story()


def _collect_urls_inline(session: Session) -> None:
    starting, additional = collect_urls()
    session.starting_url = starting
    session.additional_urls = additional


def _collect_consent_inline(session: Session) -> None:
    push_menu("Cookie banners")
    try:
        mode = collect_consent_mode()
        if isinstance(mode, str) and mode:
            session.consent_mode = mode
            save_setting("consent_mode", mode)  # B-036 Phase 4: persist
            from src.cli.menu_renderer import consent_result_label

            print(green(f"  Cookie banners: {consent_result_label(mode)}"))
            pause_nav()
        # Empty/negative result = backed out or quit — keep current mode.
    finally:
        pop_menu()


def _collect_authentication_inline(session: Session) -> None:
    push_menu("Sign-in details")
    try:
        _collect_authentication_inline_inner(session)
    finally:
        pop_menu()


def _collect_authentication_inline_inner(session: Session) -> None:
    result = collect_authentication()
    if isinstance(result, int):
        # Back / Main Menu / Quit — keep any previously configured profile.
        return
    if result is None:
        session.credential_profile = None
    else:
        session.credential_profile = CredentialProfile(
            label=result["label"],
            username=result["username"],
            password=result["password"],
        )


def _collect_journey_inline(session: Session) -> None:
    push_menu("Extra steps")
    try:
        _collect_journey_inline_inner(session)
    finally:
        pop_menu()


def _collect_journey_inline_inner(session: Session) -> None:
    raw_steps = collect_journey_steps()
    if isinstance(raw_steps, int):
        # Back / Main Menu / Quit — keep the previously configured journey.
        return
    converted: list[JourneyStep] = []
    for s in raw_steps:
        try:
            converted.append(JourneyStep.from_dict(s))
        except ValueError as exc:
            print(error(f"  Invalid journey step: {exc}"))
            return
    session.journey_steps = converted
    if session.journey_steps:
        print(green(f"  Extra steps configured with {len(session.journey_steps)} step(s)."))


# ── AI-026: persisted-package inline handlers ────────────────────────────


def _load_saved_packages_inline(session: Session) -> None:
    """Load an existing saved package from disk."""
    from pathlib import Path

    from src.pipeline_artifact_manager import load_package_manifest
    from src.run_result_persistence import load_all_run_results

    push_menu("Saved Packages")
    try:
        packages = list_saved_packages()
        if not packages:
            print(yellow("  No saved test packages yet. Run the pipeline to create one."))
            pause_nav()
            return

        idx = select_saved_package(packages)
        if idx < 0:
            return

        package = packages[idx]
        package_dir = Path(package["path"])
        manifest = load_package_manifest(package_dir, reconstruct=True)
        session.loaded_package_manifest = manifest
        session.pipeline_saved_path = package_dir

        # Load run history
        run_results = load_all_run_results(package_dir)
        session.loaded_package_run_results = run_results

        print(green(f"  ✓ Loaded package: {manifest.package_name}"))
        if manifest.source_story:
            story = manifest.source_story[:80]
            print_text(f"  Story : {story}...") if len(manifest.source_story) > 80 else print_text(f"  Story : {story}")
        print_text(f"  Tests : {len(manifest.generated_test_files)}")
        print_text(f"  Runs  : {len(run_results) if run_results else 0}")
        print()
        pause_nav()
    finally:
        pop_menu()


def _show_package_metadata_inline(session: Session) -> None:
    """Show metadata for the currently loaded package."""
    if not session.loaded_package_manifest:
        print(yellow("  No package loaded. Use 'Load Existing Generated Tests' first."))
        pause_nav()
        return

    package = {"path": str(session.pipeline_saved_path or "")}
    package["name"] = session.loaded_package_manifest.package_name
    package["created_at"] = session.loaded_package_manifest.created_at or ""
    package["test_count"] = str(len(session.loaded_package_manifest.generated_test_files))
    if session.loaded_package_run_results:
        package["run_count"] = str(len(session.loaded_package_run_results))
    show_package_metadata(package)


def _rerun_saved_suite(session: Session) -> None:
    """Re-run tests from the loaded saved package."""
    from .pipeline_runner import run_saved_test_from_package

    if not session.loaded_package_manifest or not session.pipeline_saved_path:
        print(yellow("  No package loaded. Use 'Load Existing Generated Tests' first."))
        pause_nav()
        return

    run_saved_test_from_package(session.pipeline_saved_path, session)


def _view_saved_package_diagnostics_inline(session: Session) -> None:
    """View failure diagnostics for the loaded saved package (AI-026 Step 6)."""
    if not session.loaded_package_manifest or not session.pipeline_saved_path:
        print(yellow("  No package loaded. Use 'Load Existing Generated Tests' first."))
        pause_nav()
        return

    view_saved_package_diagnostics(session.pipeline_saved_path)
    print()
    pause_nav()


def _clear_loaded_package(session: Session) -> None:
    """Clear the currently loaded package."""
    session.loaded_package_manifest = None
    session.loaded_package_run_results = None
    session.pipeline_saved_path = ""
    print(green("  ✓ Cleared loaded package."))
    pause_nav()


_USAGE = """TanCat - generate Playwright tests from a user story with your own AI model.

Start here:
  tancat          Open the interactive menu (recommended for a first run)
  tancat ui       Open the browser interface
  tancat doctor   Check this computer and show the exact fix for any problem

Scripted and CI commands:
  tancat run --help, tancat run-tests --help, tancat check-llm --help
  tancat licence --help, tancat install-browser --help

More commands:
  tancat run [options]           Generate tests headlessly (needs a Pro licence)
  tancat run-tests <PACKAGE>     Run a generated package's tests (needs a Pro licence)
  tancat check-llm [options]     Check that your model server answers
  tancat licence activate <KEY>  Activate your licence key on this machine (once)
  tancat licence status          Show the licence and its update window
  tancat licence release         Release this machine from the key
  tancat config set update_check on|off  Turn the daily version check on or off
  tancat config set llm_headers "K:V;K2:V2"  Extra model request headers
  tancat update [--check]        Check for a newer version, or show how to upgrade
  tancat menu                    Open the interactive menu
  tancat --version, -V           Version, Python and model information
  tancat --help                  Show this message

Docs: https://tancat.dev/docs/
"""


def _version() -> str:
    """The running version, from the one place that knows it (src/version_info.py).

    The old fallback was a hardcoded 0.1.0, so a source checkout printed 0.1.0 and
    the update check then reported 1.0.0 "available" against its own tree.
    """
    from src.version_info import installed_version

    return installed_version()


def _commit() -> str:
    """Return the short commit this checkout is on, or 'unknown'.

    ``$AITEST_COMMIT`` wins (CI can stamp it), then git, then 'unknown' - the
    line says which, so a build with no commit cannot pass for one.
    """
    stamped = os.environ.get("AITEST_COMMIT", "").strip()
    if stamped:
        return stamped
    import subprocess

    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=Path(__file__).resolve().parents[2],
        )
    except OSError, subprocess.SubprocessError:
        return "unknown"
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else "unknown"


def _last_run_provider_model() -> tuple[str, str] | None:
    """The provider and model of the newest generated package, or None when there is none.

    t-1790: ``tancat --version`` named openai-local while a run had used openai, because it only
    ever reported the saved setting. The package manifest records what the run actually used, so
    the version line reports that when it exists.
    """
    try:
        from src.pipeline_artifact_manager import find_existing_packages, find_existing_run_packages
        from src.storage import get_storage

        storage = get_storage()
        # t-2000: fresh runs live in <workspace>/runs/<run-id>/package (j-0430),
        # resolved through src.paths; legacy generated_tests packages still count.
        run_packages = [manifest for manifest, _root in find_existing_run_packages(storage.workspace_dir())]
        legacy_packages = find_existing_packages(storage.generated_tests_dir())
        packages = sorted(
            [*run_packages, *legacy_packages],
            key=lambda manifest: str(manifest.created_at or ""),
            reverse=True,
        )
    except Exception:  # a version line must never fail to print
        return None
    for manifest in packages:
        provider = (manifest.provider or "").strip()
        model = (manifest.model or "").strip()
        if provider and provider.lower() != "unknown":
            return provider, model
    return None


def _platform_label() -> str:
    """A short human platform label: Windows 11, or the usual platform string."""
    if platform.system() == "Windows":
        release = platform.release().split("-", 1)[0].strip()
        return f"Windows {release}" if release else "Windows"
    return platform.platform()


def _version_info() -> str:
    """The multi-line version block printed by ``tancat --version``.

    The commit is shown only when it is known; a wheel built without one no longer
    says ``(commit unknown)``. The model line uses the friendly provider label and
    says plainly when the model has not been checked yet.
    """
    from src.provider_config import PROVIDER_LABELS

    from .session import resolve_session_provider

    commit = _commit()
    first = f"tancat {_version()}" + (f" (commit {commit})" if commit and commit != "unknown" else "")
    last_run = _last_run_provider_model()
    if last_run is not None:
        run_provider, run_model = last_run
        label = PROVIDER_LABELS.get(run_provider, run_provider)
        model_line = f"Model: {label}, model {run_model or '(not recorded)'} (the last run)"
    else:
        model = os.environ.get("LLM_MODEL", "").strip()
        try:
            provider = resolve_session_provider()
        except ValueError:
            model_line = "Model: not set up yet"
        else:
            label = PROVIDER_LABELS.get(provider, provider)
            default_model = model or get_provider_defaults(provider)[1] or "(not set)"
            model_line = f"Model: not checked yet ({label}, default model {default_model})"
    return "\n".join(
        [
            first,
            f"Python {platform.python_version()} on {_platform_label()}",
            model_line,
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the product CLI parser: the ``run`` and ``check-llm`` subcommands."""
    parser = argparse.ArgumentParser(
        prog="tancat",
        description="TanCat - generate Playwright tests from a user story with your own AI model.",
        epilog="With no command, starts the interactive session. See 'tancat --help'.",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        metavar="{run,run-tests,check-llm,ui,install-browser,doctor,licence,config,update,menu}",
    )
    add_run_parser(subparsers)
    add_check_llm_parser(subparsers)
    ui = subparsers.add_parser("ui", help="Open the browser interface")
    ui.add_argument("--port", type=int, default=None, help="Port to serve on (default 8501)")
    install_browser = subparsers.add_parser(
        "install-browser",
        help="Install the Chromium browser that generated tests drive.",
        description="Install the Chromium browser that generated tests drive.",
    )
    install_browser.add_argument(
        "--verbose",
        action="store_true",
        help="Show the raw Playwright download output.",
    )
    subparsers.add_parser("doctor", help="Check this computer and show the exact fix for any problem")
    subparsers.add_parser("licence", help="Activate, show, or release the licence key on this machine")
    subparsers.add_parser("config", help="Get or set a saved setting")
    subparsers.add_parser("update", help="Check for a newer version, or show how to upgrade")
    subparsers.add_parser(
        "menu",
        help="Open the interactive menu",
        description="Open the interactive menu.",
    )
    # t-1783: running a saved package headlessly. Local headless commands need a Pro licence.
    from .run_tests import EXIT_CONFIG_ERROR as _RUN_TESTS_CONFIG_ERROR
    from .run_tests import build_parser as _run_tests_options

    subparsers.add_parser(
        "run-tests",
        parents=[_run_tests_options()],
        help="Run a generated package's tests (needs a Pro licence)",
        description=(
            "Run the tests in a generated package and record the run. Requires a valid Pro licence; "
            "Free keeps the interactive CLI and the browser UI."
        ),
        epilog=(
            f"Exit codes: 0 the tests passed, pytest's own code when they fail, "
            f"{_RUN_TESTS_CONFIG_ERROR} no Pro licence or not a package. "
            "Nothing runs when the licence check refuses."
        ),
    )
    return parser


def _ui_command(parsed: argparse.Namespace) -> int:
    """Start the Streamlit app that lives in the installed package."""
    default_port = 8501
    raw_port = os.environ.get("TANCAT_UI_PORT", "").strip()
    try:
        port = parsed.port if parsed.port is not None else int(raw_port or default_port)
    except ValueError:
        print(f"ERROR: TANCAT_UI_PORT is not a number: {raw_port!r}", file=sys.stderr)
        return 2
    app = Path(__file__).resolve().parents[1] / "ui" / "streamlit_app.py"
    if not app.exists():
        print(f"ERROR: the Streamlit app is missing from the install: {app}", file=sys.stderr)
        return 1
    print(f"Starting the TanCat UI on http://localhost:{port}")
    print("Open that address when Streamlit is ready; press Ctrl+C to stop.")
    # The Streamlit config ships beside the app (src/ui/.streamlit/config.toml,
    # force-included in the wheel). Streamlit reads the .streamlit folder next
    # to the main script after the cwd and home folders, so the installed app
    # gets toolbarMode=minimal and the TanCat theme without a copy in the
    # user's home or a dependency on the source tree.
    command = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
    ]
    try:
        return subprocess.call(command)
    except OSError as exc:
        print(f"ERROR: could not start Streamlit: {exc}", file=sys.stderr)
        return 1


def _installed_chromium_locations() -> list[Path]:
    """Playwright's own list of the Chromium files a generated test needs."""
    from src import doctor

    return list(doctor._playwright_browser_locations())


def _install_browser_command(*, verbose: bool = False) -> int:
    """Install the Chromium build Playwright uses for generated tests."""
    from src import doctor

    locations = _installed_chromium_locations()
    if locations and all(doctor._has_files(location) for location in locations):
        print("Chromium is already installed. Nothing to do.")
        return 0
    print("Installing the Chromium browser that generated tests drive.")
    print("This downloads about 460 MB and takes a few minutes. It does not change your project.")
    command = [sys.executable, "-m", "playwright", "install", "chromium"]
    try:
        if verbose:
            rc = subprocess.call(command)
        else:
            rc = subprocess.call(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        print(f"ERROR: could not run the Playwright installer: {exc}", file=sys.stderr)
        return 1
    if rc == 0:
        print("Chromium is installed. Run 'tancat doctor' to check your setup.")
    else:
        print(
            "ERROR: Chromium was not installed. Run 'tancat install-browser --verbose' for details.",
            file=sys.stderr,
        )
    return rc


def _run_interactive() -> int:
    """Run the interactive menu and translate its outcome into an exit code."""
    try:
        return asyncio.run(interactive_session())
    except KeyboardInterrupt:
        print(warning("\n\nInterrupted. Goodbye!"))
        return 130
    except ValueError as exc:
        # d-0132: an unknown LLM_PROVIDER (env or persisted) is refused with the
        # one message, not a traceback and not a silent Ollama default.
        print(error(f"ERROR: {exc}"), file=sys.stderr)
        return 2
    except Exception as exc:  # top-level guard: no raw traceback for the user
        print(error(f"\nUnexpected error: {exc}"))
        return 1


_LICENCE_HELP = """TanCat licence - activate, show, or release the licence key on this machine.

Usage:
  tancat licence activate <KEY>   Activate your licence key (once).
  tancat licence status           Show the licence and its update window.
  tancat licence release          Release this machine from the key.
  tancat licence --help           Show this message.

The key is in your order email. Activation calls our licence service once; after
that the product reads the stored licence and works offline. It is checked
again only when you install a new version.
"""


_CONFIG_HELP = """TanCat config - get or set a saved setting.

Usage:
  tancat config set update_check on|off
  tancat config get update_check
  tancat config set llm_headers "KEY:VALUE;KEY2:VALUE2"
  tancat config get llm_headers
  tancat config set jira_project_key PAY
  tancat config get jira_project_key
  tancat config --help
"""


_DOCTOR_HELP = """TanCat doctor - check this machine and say what to fix.

Usage:
  tancat doctor            Check this machine, one line per check.
  tancat doctor --json     The same checks as JSON, for the installer and CI.
  tancat doctor --help     Show this message.

The checks: uv, the Python running TanCat, the Chromium browser, the model
endpoint, the licence and its update window, the workspace folder, and the UI
port. Each line says OK or FAIL, what it means, and - on a failure - the exact
command that fixes it.

Exit code 0 when every check passes, 1 when any fails.
"""


def _print_free_usage() -> None:
    """Show the free-tier count in ``licence status`` before the cap bites."""
    from src.usage_meter import UsageMeter, free_tier_line

    summary = UsageMeter().summary()
    line = free_tier_line(summary)
    if not line:
        return
    print()
    print(line)


def _licence_command(argv: list[str]) -> int:
    """``tancat licence`` - activate, show, or release the licence key.

    One mechanism (owner, 2026-11-26): the key is activated **once**, checked again
    when a new version is installed, and read from the cache at every other moment.
    Activation and the update check are the only calls, and both go to our relay.
    """
    from src.licensing import activation as keys
    from src.licensing import entitlement

    if argv and argv[0] in ("--help", "-h", "help"):
        print(_LICENCE_HELP)
        return 0

    action = argv[0] if argv else "status"

    if action == "activate":
        if len(argv) < 2 or not argv[1].strip():
            print("Usage: tancat licence activate <KEY>", file=sys.stderr)
            return 2
        result = keys.activate(argv[1], argv[2] if len(argv) > 2 else "")
        print(result.message)
        if result.ok and result.activation is not None:
            licence = result.activation
            print(f"Licence key:  {licence.masked_key}")
            print(f"Instance:     {licence.instance_name} ({licence.instance_id})")
            print(f"Updates included until: {licence.window_end.isoformat() if licence.window_end else '(unknown)'}")
            print()
            print("Nothing else to do: the product reads this machine's stored licence from now on.")
            return 0
        return 1

    if action == "release":
        ok, message = keys.deactivate()
        print(message)
        return 0 if ok else 1

    if action == "status":
        state = entitlement.resolve()
        if state.problem:
            lower = state.problem.lower()
            if "damaged or unreadable" in lower or "could not be read" in lower or "incomplete" in lower:
                print("Stored licence: could not be used - the file is damaged or unreadable. Activate your key again.")
            else:
                print(f"Stored licence: could not be used - {state.problem}")
        if state.source == "none":
            print("No licence in force: running on the Free tier.")
            target = state.path or entitlement.default_licence_path()
            suffix = "(present, but could not be used)" if state.path else "(not present)"
            print(f"Licence file:  {target} {suffix}")
            _print_free_usage()
            print()
            print("To activate: run 'tancat licence activate <KEY>' with the key from your order email.")
            return 0
        activation = state.activation
        assert activation is not None
        print(f"Source:       activated licence key ({state.path})")
        print(f"Licence key:  {activation.masked_key}")
        print(f"Instance:     {activation.instance_name} ({activation.instance_id})")
        print(f"Activated:    {activation.activated_on.isoformat() if activation.activated_on else '(unknown)'}")
        # t-1708/t-1691: the tier is what this version may do. A closed window does not
        # touch it; the store's status or a passed expiry lowers it, and a build newer
        # than the window is refused below instead.
        decision = entitlement.decide(state=state)
        print(f"Tier:         {decision.tier}")
        if decision.kind in ("store", "expiry") and decision.message:
            print(f"Why:          {decision.message}")
        print(f"Updates included until: {state.window_end.isoformat() if state.window_end else '(unknown)'}")
        print(f"Last checked: {activation.last_checked or '(never since activation)'}")
        build = decision.release_date
        inside = state.window_end is None or (build is not None and build <= state.window_end)
        print(
            f"This build:   {build.isoformat() if build else '(unknown)'} - "
            f"{'inside' if inside else 'AFTER'} the window"
        )
        if not inside:
            print()
            print(decision.message)
        _print_free_usage()
        return 0

    print("Usage: tancat licence [activate <KEY> | status | release]", file=sys.stderr)
    return 2


def _doctor_command(argv: list[str]) -> int:
    """``tancat doctor [--json]`` - check this machine and say what to fix.

    Deliberately handled before the startup licence backstop: the one moment a
    tester needs a diagnosis is when the product will not start, so a refusal here
    would hide the answer. The checks themselves never download, activate or call
    out, so this is safe to run at any time and twice in a row.
    """
    from src import doctor

    if any(arg in ("--help", "-h") for arg in argv):
        print(_DOCTOR_HELP)
        return 0
    unknown = [arg for arg in argv if arg != "--json"]
    if unknown:
        print(f"ERROR: unknown option for 'tancat doctor': {unknown[0]}", file=sys.stderr)
        print("Usage: tancat doctor [--json]", file=sys.stderr)
        return 2

    if "--json" in argv:
        results = doctor.run_checks()
        print(doctor.results_as_json(results))
    else:
        print("tancat doctor - checking this machine")
        print("The model check looks for a local AI model, up to one second each.")
        print()
        results = doctor.run_checks()
        print(doctor.render(results, log_path=doctor.default_log_path(), header=False))
    return 0 if all(result.ok for result in results) else 1


def _startup_backstop() -> int | None:
    """Refuse to start a build released after the update window (j-0304).

    The backstop for a wheel installed by hand: nothing is modified, and the
    message names the window end, the version that keeps working and how to
    renew. A Free install (no licence) is never refused.
    """
    from src.licensing.entitlement import record_this_start, startup_check

    decision = startup_check()
    if decision.allowed:
        # t-1721: the same one call the Streamlit app makes, so a refusal can name a
        # version that works whichever front end the buyer uses.
        record_this_start()
        return None
    print(f"ERROR: {decision.message}", file=sys.stderr)
    return 3


def _config_command(argv: list[str]) -> int:
    """``tancat config set update_check on|off`` and ``tancat config get update_check``.

    The saved setting is the UI checkbox's store; this is the same switch from a
    terminal, for an image or a script that never opens the UI (t-1482).
    """
    from src import version_check
    from src.llm_headers import HEADERS_ENV, HeaderError, parse_env_value
    from src.report_formats import (
        JIRA_PROJECT_KEY_SETTING,
        normalise_jira_project_key,
        resolve_jira_project_key,
    )
    from src.settings_store import load_setting, save_setting

    if argv and argv[0] in ("--help", "-h", "help"):
        print(_CONFIG_HELP)
        return 0

    if len(argv) >= 2 and argv[1] == JIRA_PROJECT_KEY_SETTING:
        # t-1970 (G4): the same setting the menu field and the UI field edit.
        if argv[0] == "get":
            print(
                f"jira_project_key = {resolve_jira_project_key()} "
                "(Jira-ready Markdown report_jira.md header; --jira-project-key overrides it)"
            )
            return 0
        if argv[0] != "set":
            print("Usage: tancat config set jira_project_key PAY | tancat config get jira_project_key", file=sys.stderr)
            return 2
        value = normalise_jira_project_key(" ".join(argv[2:]))
        if not value:
            print("Use a Jira project key of 1-10 letters or digits (e.g. PAY).", file=sys.stderr)
            return 2
        save_setting(JIRA_PROJECT_KEY_SETTING, value)
        print(f"jira_project_key = {value}")
        return 0

    if len(argv) >= 2 and argv[1] == "llm_headers":
        # t-1790: the saved setting is the middle rank of the extra-header precedence
        # (flag, then this, then the environment). Pairs separated by ';'.
        current = str(load_setting("llm_headers", "") or "")
        if argv[0] == "get":
            print(f'llm_headers = "{current}" (pairs: KEY:VALUE, separated by ";"; empty = none)')
            return 0
        value = " ".join(argv[2:]).strip()
        try:
            parse_env_value(value)
        except HeaderError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        save_setting("llm_headers", value)
        saved = str(load_setting("llm_headers", "") or "")
        print(f'llm_headers = "{saved}" (used unless --header or ${HEADERS_ENV} is set)')
        return 0

    if len(argv) < 2 or argv[0] not in ("set", "get") or argv[1] != version_check.UPDATE_CHECK_SETTING:
        print(
            "Usage: tancat config set update_check on|off | tancat config get update_check\n"
            '       tancat config set llm_headers "KEY:VALUE;KEY2:VALUE2" | tancat config get llm_headers\n'
            "       tancat config set jira_project_key PAY | tancat config get jira_project_key",
            file=sys.stderr,
        )
        return 2
    saved = load_setting(version_check.UPDATE_CHECK_SETTING, version_check.DEFAULT_UPDATE_CHECK)
    if argv[0] == "get":
        print(f"update_check = {saved} (effective: {'on' if version_check.enabled() else 'off'})")
        return 0
    value = argv[2] if len(argv) > 2 else ""
    if value not in ("on", "off"):
        print("Use on or off.", file=sys.stderr)
        return 2
    save_setting(version_check.UPDATE_CHECK_SETTING, value == "on")
    print(f"update_check = {value == 'on'} (effective: {'on' if version_check.enabled() else 'off'})")
    return 0


def _update_command(argv: list[str]) -> int:
    """``tancat update [--check]`` - the manual check, and the gated upgrade.

    ``--check`` asks the feed on demand (bypassing the daily cache) and prints the
    answer plainly. Without it, the upgrade passes the two gates that matter: the
    store's answer about the key (the only moment a disabled key surfaces), then the
    12-month update window. A refusal names the version that still works; if the
    store cannot be reached the upgrade proceeds on the stored licence and says so.
    Inside both, it prints the exact command rather than shelling out from inside the
    process.
    """
    from src import version_check
    from src.licensing.entitlement import upgrade_check

    if any(arg in ("--help", "-h", "help") for arg in argv):
        print(
            "TanCat update\n\n"
            "Usage:\n"
            "  tancat update --check   Check for a newer version\n"
            "  tancat update           Show how to install the latest version"
        )
        return 0

    if "--check" in argv:
        result = version_check.check(force=True)
        if result.source == "off":
            print("The update check is off (setting: update_check). Turn it on to check for a new version.")
            return 0
        if not result.latest:
            print(f"Could not reach the update feed, or it does not list this package. You have {result.current}.")
            return 0
        if result.newer:
            print(f"TanCat {result.latest} is available; you have {result.current}.")
            if version_check.installed_windows_app():
                print(version_check.INSTALLER_UPDATE_LINE)
            else:
                print(f"Run: tancat update   (then: {version_check.upgrade_command()})")
        else:
            print(f"You have the latest version, {result.current}.")
        return 0

    decision = upgrade_check(installed_version=version_check.current_version())
    if not decision.allowed:
        print(f"ERROR: {decision.message}", file=sys.stderr)
        return 3
    if decision.message and decision.message != "No licence: running on the Free tier.":
        # The check could not be made: proceeding is the right answer, and the
        # buyer is told rather than left to wonder.
        print(decision.message)
    print(f"You have TanCat {version_check.current_version()}.")
    if version_check.installed_windows_app():
        print(f"  {version_check.INSTALLER_UPDATE_LINE}")
        print("The setup upgrades TanCat in place and keeps your licence and settings.")
        return 0
    print(f"To upgrade with uv: {version_check.upgrade_command()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Product CLI entry point.

    - no args: the interactive menu
    - ``--help`` / ``--version``: print and exit 0
    - ``run`` / ``check-llm``: headless subcommands (see their ``--help``)
    - an unknown flag or command: error and exit 2
    """
    args = list(sys.argv[1:] if argv is None else argv)
    # j-0411: move an earlier build's data folder once, here and in the Streamlit app - the two
    # entry points a buyer runs. Never from the path resolver, which scripts and tests read.
    from src.secure_config import migrate_on_start

    migrate_on_start()
    if args and args[0] == "licence":
        return _licence_command(args[1:])
    if args and args[0] == "config":
        return _config_command(args[1:])
    if args and args[0] == "update":
        return _update_command(args[1:])
    if args and args[0] == "doctor":
        return _doctor_command(args[1:])

    backstop = _startup_backstop()
    if backstop is not None:
        return backstop

    # j-0306: the daily version check runs off the main thread (never a wait), and
    # the notice prints only from the cache, once per new version per day.
    from src import version_check

    version_check.refresh_in_background()
    update_line = version_check.notice()
    if update_line:
        print(update_line)

    if not args:
        return _run_interactive()
    if args in (["--help"], ["-h"], ["help"]):
        print(_USAGE)
        return 0
    if args in (["--version"], ["-V"]):
        print(_version_info())
        return 0

    parser = build_parser()
    try:
        parsed = parser.parse_args(args)
    except SystemExit as exc:
        # argparse already printed help/usage; turn its exit into a return code
        # so ``main()`` keeps its int contract (the console script wraps it).
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1

    if parsed.command == "run":
        return run_headless(parsed)
    if parsed.command == "run-tests":
        from .run_tests import run as run_tests_headless

        return run_tests_headless(parsed)
    if parsed.command == "check-llm":
        return check_llm_main(parsed)
    if parsed.command == "ui":
        return _ui_command(parsed)
    if parsed.command == "install-browser":
        return _install_browser_command(verbose=bool(getattr(parsed, "verbose", False)))
    return _run_interactive()


if __name__ == "__main__":
    sys.exit(main())
