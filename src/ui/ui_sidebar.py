"""Sidebar configuration panel and Settings page."""

from __future__ import annotations

import os
from typing import Any, cast

import streamlit as st

from src.project import apply_rag_scope, project_display_name, project_workspace
from src.provider_config import PROVIDER_LABELS, SUPPORTED_PROVIDERS
from src.settings_store import DEFAULT_SETTINGS, load_setting, save_setting

# Keys whose settings are edited from this panel — kept in one place so
# streamlit_app.py and the panel never disagree on naming.
SETTING_POM_MODE = "pom_mode"
SETTING_CONSENT_MODE = "consent_mode"
SETTING_PROVIDER = "provider"
SETTING_MODEL_NAME = "model_name"
SETTING_WORKSPACE = "workspace"
# Last package loaded via the sidebar — auto-restored on fresh sessions so a
# page reload / reconnect (or a session reset) does not blank Run & Fix.
SETTING_LAST_PACKAGE = "last_package"
SETTING_OCR_BACKEND = "ocr_backend"
SETTING_JIRA_PROJECT_KEY = "jira_project_key"

#: Published user documentation, linked from the sidebar footer and settings.
DOCS_URL = "https://tancat.dev/docs/"
DOCS_CLI_CI_URL = "https://tancat.dev/docs/guides/cli-and-ci/"


def _saved_index(options: tuple[str, ...], stored_value: str, default: str) -> int:
    """Return the selectbox index for *stored_value* (falling back to *default*)."""
    if stored_value in options:
        return options.index(stored_value)
    if default in options:
        return options.index(default)
    return 0


# Canonical OCR backend values the panel can store. Legacy names from the
# pre-AI-055 dropdown are mapped to these when read, so an old saved value is
# never lost and never silently kept as something the build cannot run.
_OCR_LABELS: dict[str, str] = {
    "auto": "Automatic - PDF text, then OCR for scanned pages",
    "cpu": "CPU - OCR for scanned pages on the CPU",
    "power": "Power - OCR for scanned pages on a CUDA/ROCm GPU",
}
_OCR_LEGACY_NAMES: dict[str, str] = {
    "pymupdf": "auto",
    "unlimited-ocr": "power",
    "unlimited_ocr": "power",
}


def _module_available(name: str) -> bool:
    """Whether *name* can be imported here (used to report what this build has)."""
    import importlib.util

    return importlib.util.find_spec(name) is not None


def _gpu_unavailable_reason() -> str | None:
    """Why the GPU OCR tier is hidden, or None when it can run.

    Mirrors ``UnlimitedOCRBackend.engine_available``: PyTorch -> CUDA/ROCm ->
    transformers. It names the true cause without developer setup commands, so
    a machine that has a GPU but is missing a package is not told it has no GPU.
    """
    torch_missing = (
        "The GPU OCR option is hidden: PyTorch is not installed in this TanCat installation. "
        "Reinstall TanCat to restore it."
    )
    if not _module_available("torch"):
        return torch_missing
    try:
        import torch
    except ImportError:
        return torch_missing
    if not torch.cuda.is_available():
        return "The GPU OCR option is hidden: no CUDA/ROCm GPU is available on this machine."
    if not _module_available("transformers"):
        return (
            "The GPU OCR option is hidden: the `transformers` package is not installed in this "
            "TanCat installation. Reinstall TanCat to restore it."
        )
    return None


def _format_ocr_backend(value: str) -> str:
    """Human label for a canonical OCR backend name."""
    return _OCR_LABELS.get(value, value)


def _ocr_backend_choices() -> tuple[list[str], list[str]]:
    """The OCR choices this build can run, plus honest notes on what is missing.

    Only backends that can actually run are offered, so the panel never
    advertises a choice that would silently fall back to a weaker tier. Each
    missing OCR tier gets a plain note; the PDF reader has its own warning
    from ``_render_pdf_reader_notice`` and is not repeated here. The GPU tier
    needs both the PDF reader (to rasterise the page) and a CUDA/ROCm GPU, so
    it is hidden when either is absent.
    """
    from src.ocr_backends import PyMuPDFBackend, RapidOCRBackend, UnlimitedOCRBackend

    # The backend answers the same question the PDF-reader notice does; the
    # engine-only flags let each missing piece get its own note.
    has_pdf_text = PyMuPDFBackend().available
    has_cpu_engine = RapidOCRBackend().engine_available
    has_gpu_engine = UnlimitedOCRBackend().engine_available

    choices: list[str] = []
    if has_pdf_text:
        choices.append("auto")
        if has_cpu_engine:
            choices.append("cpu")
    if has_pdf_text and has_gpu_engine:
        choices.append("power")

    notes: list[str] = []
    if not has_cpu_engine:
        notes.append(
            "Scanned (image-only) pages cannot be read: the CPU OCR engine is not installed in this "
            "TanCat installation. Reinstall TanCat with the Setup program to add it."
        )
    if not has_gpu_engine:
        notes.append(_gpu_unavailable_reason() or "The GPU OCR option is hidden.")
    elif not has_pdf_text:
        notes.append("The GPU OCR option is hidden until the PDF reader is installed (it rasterises the page).")
    return choices, notes


class SidebarConfig:
    """Renders the configuration sidebar and returns the selected values."""

    @staticmethod
    def render_provider() -> str:
        """Render the Model heading and provider picker; return the provider key."""
        st.sidebar.subheader("Model")
        provider_options = SUPPORTED_PROVIDERS

        def _format_provider(value: str) -> str:
            return PROVIDER_LABELS[value]

        stored_provider = cast(str, load_setting(SETTING_PROVIDER, ""))
        provider = cast(
            str,
            st.sidebar.selectbox(
                "LLM Provider",
                provider_options,
                format_func=_format_provider,
                index=_saved_index(provider_options, stored_provider, DEFAULT_SETTINGS["provider"]),
            ),
        )
        if provider != stored_provider:
            save_setting(SETTING_PROVIDER, provider)
        return provider

    @staticmethod
    def render_test_structure(container: Any = None, *, show_heading: bool = True) -> bool:
        """Render the POM selector in *container* (sidebar by default); return the value.

        Page Object Model is a Pro feature. On a licence without the ``pom`` claim the
        switch is locked off with the Pro notice, and a stale saved ``pom_mode=True``
        is dropped so generation runs flat.
        """
        from src.usage_meter import POM_REQUIRES_PRO_MESSAGE, pom_allowed

        # AI-010 Phase 4: POM mode toggle. Default stays off.
        box = container if container is not None else st.sidebar
        allowed = pom_allowed()
        if "pom_mode" not in st.session_state:
            st.session_state["pom_mode"] = bool(load_setting(SETTING_POM_MODE, False)) if allowed else False

        if show_heading:
            box.divider()
            box.subheader("Test Structure")
        if not allowed:
            st.session_state.pom_mode = False
            st.session_state["pom_mode_toggle"] = False
            box.toggle(
                "Page Object Model (Pro)",
                value=False,
                help=POM_REQUIRES_PRO_MESSAGE,
                key="pom_mode_toggle",
                disabled=True,
            )
            box.caption(POM_REQUIRES_PRO_MESSAGE)
            return False

        pom_mode = box.toggle(
            "Page Object Model",
            value=bool(st.session_state.pom_mode),
            help="Generate tests using Page Object Model classes with evidence-aware locators",
            key="pom_mode_toggle",
        )
        st.session_state.pom_mode = pom_mode
        if pom_mode != bool(load_setting(SETTING_POM_MODE, False)):
            save_setting(SETTING_POM_MODE, pom_mode)
        return pom_mode

    @staticmethod
    def render() -> dict[str, Any]:
        """Render sidebar and return provider configuration.

        Returns a dict with:
        - provider: str — selected LLM provider key
        - pom_mode: bool — Page Object Model generation mode

        B-036 Phase 4: both values persist through the SettingsStore so
        choices survive app restarts. The app shell calls the two section
        methods separately so provider fields sit together under Configuration.
        """
        provider = SidebarConfig.render_provider()
        pom_mode = SidebarConfig.render_test_structure()
        return {"provider": provider, "pom_mode": pom_mode}

    @staticmethod
    def render_settings() -> dict[str, Any]:
        """Render the collapsible settings and learning sections (B-036 Phase 4).

        Advanced Settings holds the document reader and project name.
        Learning Data holds the learned-locator and page-flow counts and their
        clear actions. Both start collapsed so the sidebar leads with the model
        and pages to scrape.

        Returns the settings that consumers read elsewhere: ocr_backend and
        workspace.
        """
        st.sidebar.divider()

        # Refuse loudly outside the collapsed expander: a configured backend
        # this build cannot run must be visible.
        SidebarConfig._render_ocr_refusal()

        with st.sidebar.expander("Advanced Settings", expanded=False):
            ocr_backend = SidebarConfig._render_ocr_backend()
            project = SidebarConfig._render_project()

        SidebarConfig._render_pdf_reader_notice()
        with st.sidebar.expander("Learning Data", expanded=False) as learning_box:
            SidebarConfig._render_learned_patterns(container=learning_box)
            SidebarConfig._render_flow_memory(container=learning_box)

        return {
            "ocr_backend": ocr_backend,
            "workspace": project_workspace(project, os.environ.get("WORKSPACE", "")),
            "project": project,
        }

    @staticmethod
    def _render_project() -> str:
        """Render the Project field; return the explicit project name ("" if unset).

        t-0510: the storage workspace promoted to a user-facing concept. It
        displays the host of the first story URL by default, but only an
        explicitly named project is persisted - so a user who never names one
        keeps today's ``default`` workspace and host[:port] RAG scope.
        """
        stored = str(load_setting(SETTING_WORKSPACE, "") or "").strip()
        first_url = str(st.session_state.get("starting_url") or st.session_state.get("last_starting_url") or "")
        host_default = project_display_name("", first_url)
        project = st.text_input(
            "Project name",
            value=stored or host_default,
            help=(
                "Groups this project's tests, evidence and learned locators under one name. "
                "Leave the site host for one environment; set a name to share learning across sites."
            ),
            key="workspace_setting",
        )
        # The host default is implicit: leaving the field at it (or clearing
        # back to it) forgets an explicit name, so today's behaviour is kept.
        explicit = "" if project.strip() == host_default else project.strip()
        if explicit != stored:
            save_setting(SETTING_WORKSPACE, explicit)
        return explicit

    @staticmethod
    def _render_ocr_refusal(container: Any = None) -> None:
        """Show a configured OCR backend that cannot run, inside *container*."""
        from src.ocr_backends import configured_ocr_backend_error

        box = container if container is not None else st.sidebar
        refusal = configured_ocr_backend_error()
        if refusal:
            box.error(refusal)

    @staticmethod
    def _render_ocr_backend(container: Any = None) -> str:
        """Render the OCR backend picker in *container*; return the value to store.

        Only backends this build can run are offered, and the store is kept in
        step with the panel in every case - including when nothing is
        installable and no choice can be shown. A saved backend that cannot run
        is named and replaced with Automatic, so nothing silently falls back.
        """
        box = container if container is not None else st
        choices, notes = _ocr_backend_choices()
        stored_raw = str(load_setting(SETTING_OCR_BACKEND, "auto") or "auto")
        stored = _OCR_LEGACY_NAMES.get(stored_raw, stored_raw)

        if stored not in choices and stored_raw != "auto":
            box.caption(f"Saved OCR backend '{stored_raw}' cannot run on this build; using Automatic.")
        effective = stored if stored in choices else "auto"

        if choices:
            ocr_backend = str(
                box.selectbox(
                    "How PDFs are read",
                    choices,
                    index=choices.index(effective),
                    format_func=_format_ocr_backend,
                    help=(
                        "Automatic uses text already in the PDF and OCR for scanned pages. "
                        "CPU runs OCR on the local CPU; Power needs a CUDA or ROCm GPU."
                    ),
                    key="ocr_backend_setting",
                )
            )
            for note in notes:
                box.caption(note)
        else:
            ocr_backend = "auto"
            for note in notes:
                box.warning(note)

        if ocr_backend != stored_raw:
            save_setting(SETTING_OCR_BACKEND, ocr_backend)
        # Say plainly which engine is actually in use (the owner's question 3).
        box.caption(f"Engine in use: {_format_ocr_backend(ocr_backend)}")
        return ocr_backend

    @staticmethod
    def _render_pdf_reader_notice(container: Any = None) -> None:
        """Say plainly when this build has no PDF reader."""
        from src.pdf_ingest import pdf_reader_available, pdf_reader_missing_message

        box = container if container is not None else st.sidebar
        if not pdf_reader_available():
            box.warning(pdf_reader_missing_message())

    @staticmethod
    def _render_learned_patterns(container: Any = None) -> None:
        """Show learned-locator counts from the B-036 Phase 3 learning loop.

        Best-effort: a missing/unopenable store degrades to a short note
        instead of an error (same philosophy as always-on RAG).
        """
        box = container if container is not None else st.sidebar
        try:
            from src.rag_bundled import store_stats

            stats = store_stats()
        except Exception:
            box.caption("Learned Locators: unavailable right now.")
            return

        if not stats:
            box.caption("Learned Locators: none yet.")
            return

        learned = int(stats.get("learned", 0))
        golden = int(stats.get("golden", 0))
        docs = int(stats.get("doc", 0))
        total = int(stats.get("total", learned + golden + docs))

        box.subheader("Learned Locators")
        box.caption(
            f"**From your runs:** {learned} | **Bundled examples:** {golden} | "
            f"**From documents:** {docs} | **Total stored:** {total}"
        )

        prune_key = "prune_learned_confirm"
        if learned and box.button(
            "Clear learned locators",
            type="secondary",
            help="Delete locators learned from your own runs; bundled examples and document text stay.",
            key="prune_learned_button",
        ):
            st.session_state[prune_key] = True
        if st.session_state.get(prune_key, False):
            box.caption("Click again to confirm clearing all learned locators.")
            if box.button("Yes - clear learned locators", type="primary", key="prune_learned_confirm_btn"):
                try:
                    from src.rag_bundled import prune_learned

                    pruned = prune_learned()
                    box.success(f"Cleared {pruned} learned locator(s).")
                except Exception as exc:
                    box.error(f"Clear failed: {exc}")
                st.session_state[prune_key] = False

    @staticmethod
    def _render_flow_memory(container: Any = None) -> None:
        """AI-042-F2: learned page-flow stats and clear action.

        Shows the navigation-shape memory the conftest/sweep hooks learn from
        passing runs: route count, distinct sites, routes shared by two or more
        sites and full-suite routes, plus a two-step clear that clears the whole
        flow store. Best-effort: a missing store degrades to a note.
        """
        box = container if container is not None else st.sidebar
        try:
            from src.flow_memory import FlowMemoryStore, format_flow_stats_summary

            store = FlowMemoryStore()
            stats = store.stats()
        except Exception:
            box.caption("Page Flows: unavailable right now.")
            return

        if int(stats.get("patterns", 0)) == 0:
            box.caption("Page Flows: no flows learned yet - run a passing suite to learn them.")
            return

        box.subheader("Learned Page Flows")
        box.caption(format_flow_stats_summary(stats))

        prune_key = "prune_flows_confirm"
        if box.button(
            "Clear learned page flows",
            type="secondary",
            help=(
                "Delete page flows learned from your runs (navigation-shape memory). "
                "Learned locators, bundled examples and documents stay."
            ),
            key="prune_flows_button",
        ):
            st.session_state[prune_key] = True
        if st.session_state.get(prune_key, False):
            box.caption("Click again to confirm clearing all learned page flows.")
            if box.button("Yes - clear learned page flows", type="primary", key="prune_flows_confirm_btn"):
                try:
                    store.clear()
                    box.success("Cleared all learned page flows.")
                except Exception as exc:
                    box.error(f"Clear failed: {exc}")
                st.session_state[prune_key] = False

    @staticmethod
    def _project_host_default() -> str:
        first_url = str(st.session_state.get("starting_url") or st.session_state.get("last_starting_url") or "")
        return project_display_name("", first_url)

    @staticmethod
    def _sync_project_field(key: str, sync_key: str | None) -> None:
        raw = str(st.session_state.get(key, "") or "").strip()
        host_default = SidebarConfig._project_host_default()
        explicit = "" if raw == host_default else raw
        stored = str(load_setting(SETTING_WORKSPACE, "") or "").strip()
        if explicit != stored:
            save_setting(SETTING_WORKSPACE, explicit)
        if sync_key:
            st.session_state[sync_key] = explicit or host_default

    @staticmethod
    def render_project_field(
        container: Any = None,
        *,
        key: str = "workspace_setting",
        sync_key: str | None = None,
        show_workspace: bool = False,
    ) -> str:
        """Render the project name field and apply its storage/RAG scope.

        The two copies (sidebar and Settings page) use different widget keys
        and keep each other in step through ``on_change``, so both always show
        the one stored value. Leaving the field at the host default clears the
        explicit project name, exactly as before.
        """
        from src.storage import get_storage, init_storage

        box = container if container is not None else st.sidebar
        stored = str(load_setting(SETTING_WORKSPACE, "") or "").strip()
        host_default = SidebarConfig._project_host_default()
        display = stored or host_default
        if key not in st.session_state:
            st.session_state[key] = display
        if sync_key and sync_key not in st.session_state:
            st.session_state[sync_key] = display

        def _changed() -> None:
            SidebarConfig._sync_project_field(key, sync_key)

        project = str(
            box.text_input(
                "Project name",
                key=key,
                on_change=_changed,
                help=(
                    "Groups this project's tests, evidence and learned locators under one name. "
                    "Leave the site host for one environment; set a name to share learning across sites."
                ),
            )
        )
        explicit = "" if project.strip() == host_default else project.strip()
        if explicit != stored:
            save_setting(SETTING_WORKSPACE, explicit)
        apply_rag_scope(explicit)
        workspace = project_workspace(explicit, os.environ.get("WORKSPACE", ""))
        if get_storage().workspace != workspace:
            init_storage(workspace=workspace)
        if show_workspace:
            box.caption(f"Workspace: `{workspace}`")
        return explicit

    @staticmethod
    def render_account_summary(container: Any = None) -> None:
        """Compact account footer for the sidebar; full details live in Settings."""
        box = container if container is not None else st.sidebar
        try:
            from src.licensing.license import license_status
            from src.usage_meter import UsageMeter

            status = license_status()
            summary = UsageMeter().summary()
        except Exception:
            box.caption("Account: unavailable right now.")
            return

        level = SidebarConfig.licence_level(status)
        labels = {
            "pro": "Pro licence active",
            "invalid": "licence file invalid - free tier",
            "inactive": "licence inactive - free tier",
            "window_closed": "updates window closed - this build cannot run",
            "none": "free tier - no licence key",
        }
        box.caption(f"Account: {labels.get(level, 'free tier')}")

        runs_used, runs_limit = summary.runs_used, summary.runs_limit
        exports_used, exports_limit = summary.exports_used, summary.exports_limit
        runs_text = f"{runs_used} (unlimited)" if runs_limit is None else f"{runs_used}/{runs_limit} this month"
        exports_text = (
            f"{exports_used} (unlimited)" if exports_limit is None else f"{exports_used}/{exports_limit} this month"
        )
        box.caption(f"Usage: {runs_text} runs | {exports_text} exports")
        window_end = getattr(status, "window_end", None)
        if level == "pro" and window_end:
            box.caption(f"Updates to: {window_end}")
        box.caption("Open Settings > Account for activation and update details.")
        box.link_button("Documentation", DOCS_URL)
        box.link_button("CLI and CI guide", DOCS_CLI_CI_URL)

    @staticmethod
    def render_license_usage(container: Any = None) -> None:
        """Phase 6e - licence status banner and usage summary.

        Purely local: reads the offline licence state and the local usage
        meter. Never blocks the OSS core - it informs (and nudges).
        """
        try:
            from src.licensing.license import license_status
            from src.usage_meter import UsageMeter, free_tier_limit_line, free_tier_line

            status = license_status()
            meter = UsageMeter()
            summary = meter.summary()
        except Exception:  # pragma: no cover - defensive
            return

        box = container if container is not None else st.sidebar

        # Five states, one verdict (t-1527). licence_level() reads license_status()
        # and nothing else, so the sentence here and the meter below cannot disagree -
        # the window and the key status are folded into the tier by license.py.
        level = SidebarConfig.licence_level(status)
        headline = SidebarConfig.licence_headline(status)
        if level == "pro":
            box.success(headline)
        elif level == "invalid":
            # A cache that cannot be read is a fault the buyer can fix.
            box.error(headline)
        elif level == "inactive":
            # Not a fault: the store ended the entitlement, the product runs on the
            # free tier with a reason, and the meter shows the free limits (PR 205).
            box.info(headline)
        elif level == "window_closed":
            # t-1708: this build is newer than the licence's year of updates. The
            # licence is fine; the build may not run, so this is the one red state
            # that stops the app rather than informing it.
            box.error(headline)
        else:
            box.info(status.headline)

        if container is None:
            SidebarConfig._render_license_entry(status)
        else:
            SidebarConfig._render_license_entry(status, container=container)

        runs = summary.runs_used
        runs_limit = summary.runs_limit
        exports = summary.exports_used
        exports_limit = summary.exports_limit

        def _line(label: str, used: int, limit: int | None) -> str:
            if limit is None:
                return f"{label}: {used} (unlimited)"
            return f"{label}: {used}/{limit} this month"

        if runs_limit is not None:
            # Say how much is left *and* when the next slot returns, before the run
            # is refused. A rolling window has no single reset date, so the date is
            # the oldest use leaving it (the first slot that comes back).
            box.caption(free_tier_line(summary))
        else:
            box.caption(_line("Runs", runs, runs_limit))
            box.caption(_line("Evidence exports", exports, exports_limit))
        if summary.storage_bytes:
            mb = summary.storage_bytes / (1024 * 1024)
            box.caption(f"Storage: {mb:.1f} MB")
        limit_line = free_tier_limit_line(summary)
        if summary.enforcement_on and limit_line:
            box.warning(limit_line)

    @staticmethod
    def licence_level(status: Any) -> str:
        """Which of the five licence states this deployment is in (t-1524, t-1527).

        One verdict, read from :func:`src.licensing.license.license_status` and not
        recomputed: ``license.py`` folds the update window and the store's key status
        into the **tier**, so anything here that re-derived the window would be a
        second copy of the rule and could disagree with the usage meter
        (the reviewer's closed-window panel said "red" while the meter said
        "Runs: 0 (unlimited)").

        ``none`` | ``invalid`` | ``inactive`` | ``window_closed`` | ``pro``
        """
        verdict = str(getattr(status, "status", "unlicensed")) or "unlicensed"
        tier = str(getattr(status, "tier", "free") or "free")
        if getattr(status, "may_run", True) is False:
            # t-1708: this build is newer than the licence's window. The licence
            # keeps its tier; the build is what may not run.
            return "window_closed"
        if verdict == "unlicensed":
            return "none"
        if verdict == "invalid":
            return "invalid"
        if tier != "free":
            return "pro"
        return "inactive"

    @staticmethod
    def licence_headline(status: Any) -> str:
        """The one sentence for each state - and the way out of the bad ones.

        Always the licence's own word when it has one (``license_status().headline``
        is the reason for the two free-tier-valid states), so the panel repeats the
        verdict instead of paraphrasing it.
        """
        from src.licensing.entitlement import held_version_sentence

        level = SidebarConfig.licence_level(status)
        own = str(getattr(status, "headline", "") or "")
        if level == "pro":
            return own or "Licence key active."
        if level == "inactive":
            return own or "This licence key is not active - the store reports it as disabled or expired."
        if level == "window_closed":
            return own or held_version_sentence("")
        if level == "invalid":
            return own or "The stored licence cannot be used - the product runs on the free tier."
        return own or "No licence key - running on the free tier. Activate one below."

    @staticmethod
    def _render_license_entry(status: Any, container: Any = None) -> None:
        """Activate a key, or show what this machine holds (owner, 2026-11-26).

        The key is activated **once** here; after that every screen reads the stored
        licence. The panel says where the licence lives (and which variable points at
        it), and when it is checked, because that is the only moment a disabled key
        would be noticed (t-1524).
        """
        import os

        from src.licensing.activation import CACHE_ENV
        from src.licensing.entitlement import default_licence_path

        box = container if container is not None else st.sidebar
        configured = os.environ.get(CACHE_ENV, "").strip()
        path = configured or str(default_licence_path())
        label = f"Licence file: {path}"
        if configured:
            label += f" (set by {CACHE_ENV})"
        box.caption(label)

        level = SidebarConfig.licence_level(status)
        if level in ("pro", "inactive", "window_closed"):
            box.caption("Checked again when you update.")
            from src.licensing.entitlement import resolve

            state = resolve()
            if state.activation is not None and state.activation.activated_on is not None:
                box.caption(f"Activated: {state.activation.activated_on.isoformat()}")
            if status.window_end:
                box.caption(f"Updates to: {status.window_end}")
            return
        if level == "invalid":
            box.caption("Delete that file, or activate the key again below.")

        box.caption("Have a licence key? Activate it once here; it is stored on this machine.")
        # Inside a form, widgets are created on ``st`` (the form's context); the
        # sidebar form is still where they render.
        with box.form("licence_activation", clear_on_submit=False):
            key = st.text_input("Licence key", key="licence_key_input", placeholder="XXXX-XXXX-XXXX-XXXX-XXXX")
            submitted = st.form_submit_button("Activate")
        if submitted:
            from src.licensing import activation as keys

            result = keys.activate(key)
            if result.ok:
                box.success(result.message)
                st.rerun()
            else:
                box.error(result.message)


class SettingsPage:
    """The Settings page: every saved choice, grouped by what it changes."""

    @staticmethod
    def render() -> None:
        st.title("Settings", icon=":material/settings:")
        st.caption(
            "Everything TanCat saves on this machine, grouped by what it changes. Changes save as you make them."
        )
        SettingsPage._generation()
        st.divider()
        SettingsPage._learning_and_memory()
        st.divider()
        SettingsPage._browser_and_ocr()
        st.divider()
        SettingsPage._data_and_storage()
        st.divider()
        SettingsPage._account()

    @staticmethod
    def _generation() -> None:
        st.subheader("Generation", icon=":material/science:")
        st.caption(
            "What this changes: whether generated tests are one flat test file or reusable Page Object Model classes."
        )
        st.caption(
            "Flat keeps locators inline in one test file (the default). "
            "Page Object Model puts reusable page classes in pages/."
        )
        _pom_on = SidebarConfig.render_test_structure(container=st, show_heading=False)
        st.caption(f"Current: {'Page Object Model' if _pom_on else 'Flat - one test file per story'}")

    @staticmethod
    def _learning_and_memory() -> None:
        st.subheader("Learning & memory", icon=":material/psychology:")
        st.caption(
            "What this changes: what TanCat learns from your runs on this machine. "
            "Clearing removes learned data only; bundled examples and document text stay."
        )
        SidebarConfig._render_learned_patterns(container=st)
        SidebarConfig._render_flow_memory(container=st)

    @staticmethod
    def _browser_and_ocr() -> None:
        st.subheader("Browser & OCR", icon=":material/document_scanner:")
        st.caption(
            "What this changes: how TanCat reads PDFs. Automatic uses PDF text first and OCR for scanned pages. "
            "CPU runs OCR on the local CPU; Power uses a CUDA or ROCm GPU."
        )
        SidebarConfig._render_ocr_refusal(container=st)
        SidebarConfig._render_pdf_reader_notice(container=st)
        SidebarConfig._render_ocr_backend(container=st)
        _browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
        if _browsers:
            st.caption(f"Browser folder: `{_browsers}`")
        with st.expander("Advanced: environment variables (IT / air-gapped setups)", expanded=False):
            st.markdown(
                "These are set before launch by IT or air-gapped setups and are not needed for normal use.\n\n"
                "- `OCR_BACKEND=auto|cpu|power` is the fallback when no saved choice is set.\n"
                "- `PLAYWRIGHT_BROWSERS_PATH` points Playwright at a browser folder.\n"
                "- `TANCAT_STORAGE_ROOT` (or `AITEST_STORAGE_ROOT`) puts all state and work under one root.\n"
                "- `TANCAT_ARTEFACTS_ROOT` moves only the generated-work folder."
            )

    @staticmethod
    def _data_and_storage() -> None:
        from src.storage import get_storage

        st.subheader("Data & storage", icon=":material/folder_open:")
        st.caption("What this changes: the project name that groups this work and where saved tests and evidence live.")
        SidebarConfig.render_project_field(
            container=st,
            key="workspace_setting_page",
            sync_key="workspace_setting",
        )
        storage = get_storage()
        st.caption(f"Workspace: `{storage.workspace}`")
        st.caption(f"State folder: `{storage.state_workspace_dir()}`")
        st.caption(f"Artefacts folder: `{storage.workspace_dir()}`")
        st.caption(f"Saved tests: `{storage.generated_tests_dir()}`")
        st.caption(f"Runs: `{storage.runs_dir()}`")
        st.caption(f"Results database: `{storage.db_path()}`")
        st.caption("These locations are read-only here. Existing runs stay where they are.")

    @staticmethod
    def _account() -> None:
        from src.licensing.license import license_status

        st.subheader("Account", icon=":material/badge:")
        st.caption(
            "What this changes: which licence this machine holds and how much of the free monthly allowance is left."
        )
        status = license_status()
        level = SidebarConfig.licence_level(status)
        labels = {
            "pro": "Pro licence active",
            "invalid": "licence file invalid - free tier",
            "inactive": "licence inactive - free tier",
            "window_closed": "updates window closed - this build cannot run",
            "none": "free tier - no licence key",
        }
        st.caption(f"Current: {labels.get(level, 'free tier')}")
        SidebarConfig.render_license_usage(container=st)
