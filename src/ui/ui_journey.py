"""Credential profiles and journey builder UI components."""

from __future__ import annotations

from typing import TYPE_CHECKING

import streamlit as st

if TYPE_CHECKING:
    from src.journey_scraper import CredentialProfile, JourneyStep

# ---------------------------------------------------------------------------
# Type aliases for credential/journey UI state
# ---------------------------------------------------------------------------

_CredentialProfileDict = dict[str, str]  # {"label": str, "username": str, "password": str}
_JourneyStepDict = dict[str, str]  # {"action": str, "url"?: str, "selector"?: str, ...}

#: Presentation labels offered by the UI. Every value is part of the shared
#: journey action contract in ``src/journey_models.py`` (goto maps to navigate).
UI_JOURNEY_ACTION_OPTIONS: tuple[str, ...] = ("goto", "click", "fill", "capture", "wait")

_UI_JOURNEY_ACTION_LABELS: dict[str, str] = {
    "goto": "Open page",
    "click": "Click",
    "fill": "Fill in",
    "capture": "Read page",
    "wait": "Wait",
}

# ---------------------------------------------------------------------------
# Credential Profiles section
# ---------------------------------------------------------------------------


def render_credential_profiles() -> CredentialProfile | None:
    """Render the authentication section of the UI.

    Returns the active credential profile, or None if authentication is disabled.
    Credentials are stored in session state only — never persisted to disk.
    """
    from src.journey_scraper import CredentialProfile

    # Initialise session state keys
    if "credential_profiles" not in st.session_state:
        st.session_state["credential_profiles"] = []
    if "active_credential_index" not in st.session_state:
        st.session_state["active_credential_index"] = 0
    if "auth_enabled" not in st.session_state:
        st.session_state["auth_enabled"] = False

    with st.expander("Sign-in details (optional)", icon=":material/lock:", expanded=st.session_state.auth_enabled):
        st.caption(
            "Store login details for pages that need a sign-in. "
            "Type `{{username}}` and `{{password}}` in an extra step to use them."
        )

        st.session_state.auth_enabled = st.toggle("Sign-in details", value=st.session_state.auth_enabled)

        if not st.session_state.auth_enabled:
            st.info(
                "Sign-in details are off. Turn on 'Sign-in details' to add login details.",
                icon=":material/info:",
            )
            return None

        profiles = st.session_state.credential_profiles

        # Render existing profiles
        for idx, profile in enumerate(profiles):
            label_col, user_col, pass_col, action_col = st.columns([1, 2, 2, 1])
            with label_col:
                profiles[idx]["label"] = st.text_input(
                    "Label",
                    value=profile.get("label", ""),
                    key=f"cred_label_{idx}",
                )
            with user_col:
                profiles[idx]["username"] = st.text_input(
                    "Username",
                    value=profile.get("username", ""),
                    key=f"cred_user_{idx}",
                )
            with pass_col:
                # Show masked password
                current_password = profile.get("password", "")
                profiles[idx]["password"] = st.text_input(
                    "Password",
                    value=current_password,
                    type="password",
                    key=f"cred_pass_{idx}",
                )
            with action_col:
                if st.button(f"Remove #{idx + 1}", key=f"cred_remove_{idx}"):
                    st.session_state.credential_profiles.pop(idx)
                    if st.session_state.active_credential_index >= len(st.session_state.credential_profiles):
                        st.session_state.active_credential_index = max(0, len(st.session_state.credential_profiles) - 1)
                    st.rerun()

        # Add new profile button
        if st.button("Add login details", icon=":material/add:"):
            st.session_state.credential_profiles.append(
                {
                    "label": f"Profile {len(profiles) + 1}",
                    "username": "",
                    "password": "",
                }
            )
            st.rerun()

        # Active profile selector
        if profiles:
            profile_labels = [p.get("label", f"Profile {i + 1}") for i, p in enumerate(profiles)]
            st.session_state.active_credential_index = st.selectbox(
                "Use these",
                options=range(len(profiles)),
                format_func=lambda i: profile_labels[i],
                index=min(st.session_state.active_credential_index, len(profiles) - 1),
            )

            # Return the active CredentialProfile
            active = profiles[st.session_state.active_credential_index]
            return CredentialProfile(
                label=active.get("label", ""),
                username=active.get("username", ""),
                password=active.get("password", ""),
            )

        st.info("No sign-in details yet. Click 'Add login details' to create one.", icon=":material/info:")
        return None


# ---------------------------------------------------------------------------
# Journey Builder section
# ---------------------------------------------------------------------------


def render_journey_builder(additional_urls: list[str]) -> list[JourneyStep] | None:
    """Render the journey builder section of the UI.

    Args:
        additional_urls: Current URL list for "Build from URL list" auto-populate.

    Returns:
        List of JourneyStep objects, or None if journey builder is not used.
    """
    # Initialise session state keys
    if "journey_steps" not in st.session_state:
        st.session_state["journey_steps"] = []
    if "journey_enabled" not in st.session_state:
        st.session_state["journey_enabled"] = False

    with st.expander(
        "Extra steps before reading the page (optional)",
        icon=":material/route:",
        expanded=st.session_state.journey_enabled,
    ):
        st.caption(
            "Add the clicks or fields the browser should follow before it reads the page. "
            'Use "Read page" where you want a page recorded.'
        )

        steps = st.session_state.journey_steps

        # Build from URL list button
        url_col, enable_col = st.columns([3, 1])
        with url_col:
            if st.button("Use the extra URLs", icon=":material/list:", disabled=(not additional_urls)):
                new_steps = _urls_to_journey_step_dicts(additional_urls)
                st.session_state.journey_steps.extend(new_steps)
                st.session_state.journey_enabled = True
                st.rerun()
        with enable_col:
            st.session_state.journey_enabled = st.toggle(
                "Use extra steps",
                value=st.session_state.journey_enabled,
                key="journey_toggle",
            )

        # Render each step
        for idx, step in enumerate(steps):
            step = _render_single_step(idx, step)
            steps[idx] = step

        # Add step button
        if st.button("Add step", icon=":material/add:"):
            st.session_state.journey_steps.append(
                {
                    "action": "goto",
                    "url": "",
                    "selector": "",
                    "text": "",
                    "label": "",
                    "description": "",
                }
            )
            st.rerun()

        # Convert to JourneyStep objects
        if steps and st.session_state.journey_enabled:
            return [_dict_to_journey_step(s) for s in steps]
        return None


def _render_single_step(idx: int, step: _JourneyStepDict) -> _JourneyStepDict:
    """Render a single journey step row and return the updated dict."""
    action_options = list(UI_JOURNEY_ACTION_OPTIONS)
    action_col, fields_col, remove_col = st.columns([1, 4, 1])

    with action_col:
        current_action = step.get("action", "goto")
        if current_action not in action_options:
            raise ValueError(
                f"Unknown journey action {current_action!r}. Supported UI actions: {', '.join(action_options)}."
            )
        step["action"] = st.selectbox(
            f"Step {idx + 1}",
            options=action_options,
            index=action_options.index(current_action),
            format_func=lambda value: _UI_JOURNEY_ACTION_LABELS.get(value, value),
            key=f"journey_action_{idx}",
        )

    with fields_col:
        action = step.get("action", "goto")
        if action == "goto":
            step["url"] = st.text_input(
                "URL",
                value=step.get("url", ""),
                key=f"journey_url_{idx}",
                help="URL to navigate to",
            )
            step["description"] = st.text_input(
                "Description",
                value=step.get("description", f"Navigate to {step.get('url', '')}"),
                key=f"journey_desc_{idx}",
            )

        elif action == "click":
            step["selector"] = st.text_input(
                "Element",
                value=step.get("selector", ""),
                key=f"journey_selector_{idx}",
                help="Text on the page, or a browser selector, for the element to click",
            )
            step["description"] = st.text_input(
                "Description",
                value=step.get("description", "click element"),
                key=f"journey_desc_{idx}",
            )

        elif action == "fill":
            step["selector"] = st.text_input(
                "Element",
                value=step.get("selector", ""),
                key=f"journey_selector_{idx}",
                help="Text on the page, or a browser selector, for the input field",
            )
            step["text"] = st.text_input(
                "Value",
                value=step.get("text", ""),
                key=f"journey_text_{idx}",
                help="Use {{username}} or {{password}} for login details",
            )
            step["description"] = st.text_input(
                "Description",
                value=step.get("description", "fill field"),
                key=f"journey_desc_{idx}",
            )

        elif action == "capture":
            step["label"] = st.text_input(
                "Page name",
                value=step.get("label", ""),
                key=f"journey_label_{idx}",
                help="A name for this page record",
            )
            step["description"] = st.text_input(
                "Description",
                value=step.get("description", f"Capture {step.get('label', 'page')}"),
                key=f"journey_desc_{idx}",
            )

        elif action == "wait":
            step["selector"] = st.text_input(
                "Element (optional)",
                value=step.get("selector", ""),
                key=f"journey_selector_{idx}",
                help="Text on the page, or a browser selector, to wait for. Leave blank to wait for a set time.",
            )
            step["text"] = st.text_input(
                "Duration (seconds)",
                value=step.get("text", "1.0"),
                key=f"journey_text_{idx}",
            )
            step["description"] = st.text_input(
                "Description",
                value=step.get("description", "wait"),
                key=f"journey_desc_{idx}",
            )

    with remove_col:
        if st.button("Remove", key=f"journey_remove_{idx}", icon=":material/delete:", help="Remove this step"):
            st.session_state.journey_steps.pop(idx)
            st.rerun()

    return step


def _urls_to_journey_step_dicts(urls: list[str]) -> list[_JourneyStepDict]:
    """Convert a list of URLs into goto + capture journey step dicts."""
    steps: list[_JourneyStepDict] = []
    for url in urls:
        steps.append(
            {
                "action": "goto",
                "url": url,
                "selector": "",
                "text": "",
                "label": "",
                "description": f"Navigate to {url}",
            }
        )
        steps.append(
            {
                "action": "capture",
                "url": "",
                "selector": "",
                "text": "",
                "label": url,
                "description": f"Capture {url}",
            }
        )
    return steps


def _dict_to_journey_step(d: _JourneyStepDict) -> JourneyStep:
    """Convert a saved UI step dict into a validated JourneyStep.

    Uses the shared journey action contract: ``goto`` saves as ``navigate``
    and an unknown action is rejected with a clear error.
    """
    from src.journey_models import JourneyStep

    payload: dict[str, object] = dict(d)
    payload.setdefault("action", "goto")
    payload.setdefault("description", "")
    try:
        return JourneyStep.from_dict(payload)
    except ValueError as exc:
        raise ValueError(f"Invalid UI journey step: {exc}") from exc


# ---------------------------------------------------------------------------
# Sidebar configuration panel
# ---------------------------------------------------------------------------
