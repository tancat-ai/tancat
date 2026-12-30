"""CLI menu rendering and input helpers.

Renders a CHOICE-inspired retro terminal UI: green-on-black phosphor
aesthetic with box-drawing borders and a ``>`` selection indicator.

All input logic (LLM config, user story, URLs, auth, journey) is
preserved from the previous implementation — only rendering changed.
"""

from __future__ import annotations

import getpass
import os
import sys
import time
from pathlib import Path

from src.journey_models import validate_journey_action
from src.provider_config import (
    LOCAL_MODEL_LIST_TIMEOUT,
    PROVIDER_LABELS,
    SUPPORTED_PROVIDERS,
    api_key_env_var,
    get_provider_defaults,
    provider_requires_openai_api_key,
    sync_openai_api_key_to_env,
)
from src.storage import get_storage

from . import terminal_adapter
from .color import green, print_text, red, warning, yellow
from .color import text as body
from .retro_ui import (
    clear_screen,
    render_header,
    render_menu,
    render_shortcuts,
)

# ── Default selected index (persist across screen redraws) ─────────────────

_default_selected: list[int] = [0]


def _next_selected() -> int:
    """Return and increment the default selected index for the next menu."""
    idx = _default_selected[0]
    _default_selected[0] = 0  # reset after use
    return idx


# ── Navigation stack (back / main-menu actions) ────────────────────────────

# Module-level so the stack survives across menu redraws within a process.
# Each entry is the display name of a sub-menu screen; the implicit base is
# the main menu ("Main Menu"), which is always available to return to.
_menu_stack: list[str] = []


def push_menu(name: str) -> None:
    """Push a sub-menu name onto the navigation stack (call on entry)."""
    _menu_stack.append(name)


def pop_menu() -> str | None:
    """Pop and return the most recent sub-menu name, or None at the main menu."""
    if not _menu_stack:
        return None
    return _menu_stack.pop()


def _reset_menu_stack() -> None:
    """Clear the stack (main menu only — nothing sits above it)."""
    _menu_stack.clear()


# ── Back-sentinels (unique per sub-menu so callers can route correctly) ──

# BACK_MAIN is returned by print_menu when the user chooses "Main Menu" from
# depth ≥ 2; print_menu unwinds the navigation stack itself before returning
# it, so callers can treat it exactly like any other negative abort value.
BACK_MAIN = -100
BACK_AUTH = -101
BACK_JOURNEY = -102
BACK_PACKAGE = -103
BACK_LLM = -104
BACK_CONSENT = -105


class NavigationRequest(Exception):
    """A person asked to leave the current screen with Q, B or M.

    It is raised by the uniform navigation helpers and caught by the
    interactive session, so a screen deep in a menu cannot swallow the key.
    """

    def __init__(self, action: str) -> None:
        super().__init__(action)
        self.action = action


#: When True, print_menu raises NavigationRequest instead of returning a
#: negative sentinel. The interactive session turns this on; direct calls in
#: tests keep the old return-value contract.
_RAISE_ON_NAV = False


def set_raise_on_nav(value: bool) -> None:
    global _RAISE_ON_NAV
    _RAISE_ON_NAV = value


def is_interactive_nav() -> bool:
    """True while the interactive session is driving the menus."""
    return _RAISE_ON_NAV


def _nav_or_return(action: str, fallback: int) -> int:
    if _RAISE_ON_NAV:
        raise NavigationRequest(action)
    return fallback


def nav_entries(back: int | None = BACK_MAIN, main: bool = True) -> list[tuple[str, str]]:
    """The one footer: B back, M main, Q quit, in that order and wording."""
    entries: list[tuple[str, str]] = []
    if back is not None:
        entries.append(("B", "Back"))
    if main:
        entries.append(("M", "Main Menu"))
    entries.append(("Q", "Quit"))
    return entries


def render_nav(back: int | None = BACK_MAIN, main: bool = True) -> None:
    """Draw the uniform navigation footer for a non-menu screen."""
    render_shortcuts(nav_entries(back, main))


def nav_check(value: str) -> str:
    """Raise NavigationRequest when *value* is Q, B or M; otherwise return it."""
    key = value.strip().upper()
    if key == "Q":
        raise NavigationRequest("quit")
    if key == "B":
        raise NavigationRequest("back")
    if key == "M":
        raise NavigationRequest("main")
    return value


def nav_input(prompt_text: str = "") -> str:
    """Read one line; Q, B and M leave the screen by raising NavigationRequest."""
    return nav_check(input(body(prompt_text)))


# ── Header ─────────────────────────────────────────────────────────────────


def print_header(title: str, subtitle: str = "") -> None:
    """Print a CHOICE-style section header with box-drawing borders."""
    if title == "TanCat":
        subtitle = subtitle or "Generate Playwright tests from user stories with AI"
    clear_screen()
    render_header(title, subtitle)
    print()  # blank line after header


# ── Menu ───────────────────────────────────────────────────────────────────


def _running_in_git_bash() -> bool:
    """Detect whether the process is running inside Git Bash (MINGW64).

    msvcrt functions (kbhit / getwch) do NOT work reliably in Git Bash —
    they silently fail or interfere with the PTY that Git Bash uses for
    input.  When running there we must skip all msvcrt-based draining.
    """
    return terminal_adapter.terminal.running_in_git_bash()


def _drain_stdin_immediate() -> int:
    """Drain immediately-available data from stdin using select (non-blocking).

    Returns the number of lines consumed (for diagnostic logging).
    Uses select.select with 0 timeout so it never blocks.
    Works in Git Bash (MINGW64) where msvcrt is unavailable.
    """
    import select

    lines_consumed = 0
    try:
        readable, _, _ = select.select([sys.stdin], [], [], 0.0)
        if readable:
            while True:
                readable2, _, _ = select.select([sys.stdin], [], [], 0.0)
                if not readable2:
                    break
                data = sys.stdin.readline()
                if not data:
                    break
                lines_consumed += 1
    except Exception:
        pass
    return lines_consumed


def _flush_msvcrt_buffer() -> None:
    """Quick-flush residual keystrokes from msvcrt input buffer.

    In Git Bash (MINGW64), do NOT drain stdin — pasted text goes through
    the PTY's stdin pipe, so draining it would consume the user's input.
    """
    terminal_adapter.terminal.flush()


def _drain_msvcrt_buffer_aggressive() -> None:
    """Aggressive drain for multi-line paste — wait until buffer stays empty.

    In Git Bash (MINGW64), do NOT drain stdin — pasted text goes through
    the PTY's stdin pipe, so draining it would consume the user's input.
    """
    # Best-effort aggressive flush using the standard flush implementation.
    terminal_adapter.terminal.flush()


def _read_key() -> str:
    """Read a single keypress using msvcrt (Windows) or non-blocking fallback.

    In Git Bash (MINGW64), msvcrt does not work and termios/tty are
    unavailable.  Instead we use a background thread + select to read
    stdin without blocking indefinitely.  The thread yields after data
    arrives (or after a short timeout), so the menu stays responsive.

    Returns:
    - '^' for Up arrow
    - 'v' for Down arrow
    - the character typed for regular keys
    """
    return terminal_adapter.terminal.read_key()


def _read_key_git_bash() -> str:
    """Non-blocking key reader for Git Bash (MINGW64).

    Uses a background thread that calls ``select.select`` on stdin with a
    short timeout so the menu never hangs when no input is available.
    Falls back to line-based input (Enter to confirm) when arrow-key
    escape sequences are not supported by the terminal.
    """
    # Delegated to terminal adapter for consistency and testability.
    return terminal_adapter.terminal.read_key()


def set_terminal_adapter(adapter: terminal_adapter.TerminalAdapter) -> None:
    """Replace the active terminal adapter (used for testing/injection)."""
    terminal_adapter.terminal = adapter


def print_menu(
    options: list[str],
    prompt: str = "Choose an option",
    shortcuts: list[tuple[str, str]] | None = None,
    back: int | None = None,
    selected: int = 0,
) -> int:
    """Print a numbered retro menu and return the selected index (0-based).

    Supports:
    - Arrow keys: Up/Down to navigate, Enter to select
    - Numbered input: type ``1``, ``2``, etc. and press Enter
    - Shortcut keys: single-letter keys defined in *shortcuts*
    - Navigation actions: ``B`` = go back one menu, ``M`` = go to main menu.
      Returns ``back`` (a negative sentinel) when either is chosen, so the
      caller can route navigation instead of treating it as a menu pick.

    Args:
        options: Menu item labels.
        prompt: Section title shown above the menu.
        shortcuts: Optional extra single-letter shortcuts for this screen.
        back: Sentinel value (must be negative) returned when the user chooses
            "Back" or "Main Menu".  Pass a unique negative per screen (e.g.
            ``-101``) so the caller can tell which menu to return to.  When
            ``None`` (the default), the Back/Main-Menu buttons are not shown
            and only ``Q``/Quit is always available — useful for menus that
            have no sensible "previous" screen.
        selected: Index highlighted when the menu first renders (default 0).
            Use it to pre-select the current value, e.g. the configured LLM
            provider.
    """
    first_render = True
    selected = max(0, min(selected, len(options) - 1))
    while True:
        if not first_render:
            clear_screen()
        first_render = False

        # ── Navigation buttons (Back / Main Menu) ───────────────────────
        # Computed from the module navigation stack so they are correct no
        # matter how deep the call site is nested.  Only shown when the menu
        # registers a `back` sentinel (i.e. it has a sensible "previous").
        nav_buttons: list[tuple[str, str]] = []
        if back is not None:
            nav_buttons.append(("B", "Back"))
            nav_buttons.append(("M", "Main Menu"))

        render_menu(options, selected=selected)
        print()
        sys.stdout.flush()

        # ── Shortcut buttons: navigation + registered shortcuts + Quit ──
        bar: list[tuple[str, str]] = list(nav_buttons)
        taken = {key for key, _ in bar}
        for key, label in shortcuts or []:
            if key not in taken:
                bar.append((key, label))
                taken.add(key)
        if "Q" not in taken:
            bar.append(("Q", "Quit"))

        render_shortcuts(bar)
        print()

        if _running_in_git_bash():
            # Piped/Git-Bash path (incl. scripts/cli_walkthrough.py, which keys
            # its input on the "Enter selection:" marker). Prompt before input.
            try:
                choice = input(body("   Enter selection: ")).strip()
            except KeyboardInterrupt, EOFError:
                print(warning("\n  Interrupted."))
                return -1
        else:
            try:
                key = _read_key()
                if not key:
                    try:
                        choice = input(body("   Enter selection: ")).strip()
                    except KeyboardInterrupt, EOFError:
                        print(warning("\n  Interrupted."))
                        return -1
                else:
                    if key == "^":
                        selected = max(0, selected - 1)
                        continue
                    if key == "v":
                        selected = min(len(options) - 1, selected + 1)
                        continue
                    if key == "\r":
                        _flush_msvcrt_buffer()
                        return selected

                    if key in ("\x08", "\x7f"):
                        continue

                    choice = key.strip()
            except KeyboardInterrupt, EOFError:
                print(warning("\n  Interrupted."))
                return -1

        if not choice:
            continue

        # ── Single-character keys: navigation, quit, and shortcuts ──────
        if len(choice) == 1 and not choice.isdigit():
            upper = choice.upper()
            if back is not None and upper == "B":
                _flush_msvcrt_buffer()
                return _nav_or_return("back", back)  # caller aborts; its pop_menu() restores the stack
            if back is not None and upper == "M":
                # Unwind every frame so the session lands on the main menu.
                _flush_msvcrt_buffer()
                _reset_menu_stack()
                return _nav_or_return("main", BACK_MAIN)
            if upper == "Q":
                _flush_msvcrt_buffer()
                return _nav_or_return("quit", -1)
            # Registered single-letter shortcuts (e.g. provider / mode keys).
            if shortcuts:
                for key, _label in shortcuts:
                    if key.upper() == upper:
                        print(yellow(f"  Shortcut '{key}' is not available on this screen."))
                        return -1  # Return to caller; caller handles routing
            print(yellow("  Invalid shortcut. Enter a number, or press a listed shortcut key."))
            continue

        # ── Numeric selection (single or multi-digit) ──────────────────
        try:
            idx = int(choice) - 1
            if 0 <= idx < len(options):
                _flush_msvcrt_buffer()
                return idx
        except ValueError:
            pass

        print(yellow(f"  Invalid choice. Enter a number from 1 to {len(options)}."))


# ── Text input ─────────────────────────────────────────────────────────────


def read_non_empty(prompt_text: str) -> str:
    """Read a non-empty line; Q, B and M leave the screen."""
    while True:
        value = nav_input(prompt_text).strip()
        if value:
            return value
        print(warning("  Input cannot be empty. Please try again."))


def read_optional(prompt_text: str, default: str = "") -> str:
    """Read a line, returning *default* on empty input; Q, B and M leave."""
    return nav_input(prompt_text).strip() or default


def pause_nav(back: int | None = BACK_MAIN, main: bool = True) -> None:
    """Show the uniform footer, then wait for Enter, Q, B or M."""
    render_nav(back, main)
    print_text("  Press Enter to continue...")
    nav_input()


# -- Plain labels ----------------------------------------------------------

_CONSENT_CHOICES: tuple[tuple[str, str], ...] = (
    ("auto-dismiss", "Close cookie banners automatically"),
    ("leave-as-is", "Leave cookie banners alone"),
)


def consent_mode_label(mode: str) -> str:
    for value, label in _CONSENT_CHOICES:
        if value == mode:
            return label
    return mode


def consent_state_label(mode: str) -> str:
    if mode == "auto-dismiss":
        return "close them automatically"
    if mode == "leave-as-is":
        return "leave them as they are"
    return mode


def consent_result_label(mode: str) -> str:
    if mode == "auto-dismiss":
        return "close them automatically."
    if mode == "leave-as-is":
        return "leave them as they are."
    return f"{mode}."


def model_state_label(session: object) -> str:
    from src.provider_config import PROVIDER_LABELS

    provider = str(getattr(session, "provider", "") or "")
    model_name = str(getattr(session, "model_name", "") or "")
    label = PROVIDER_LABELS.get(provider, provider or "not set up yet")
    checked = getattr(session, "model_available", None)
    suffix = "" if checked is True else " (not checked)"
    return f"{label}, model {model_name or '(not set)'}{suffix}"


# ── LLM configuration ─────────────────────────────────────────────────────


def _get_available_models(provider_name: str, provider_url: str) -> list[str]:
    """Try to list available models for the given provider."""
    import httpx

    try:
        if provider_name == "ollama":
            # t-0715: local servers can take several seconds to answer the
            # first model-list call (llama.cpp ~7s while loading). A 2s probe
            # returned an empty list; use the shared realistic cap.
            response = httpx.get(f"{provider_url}/api/tags", timeout=LOCAL_MODEL_LIST_TIMEOUT)
            response.raise_for_status()
            return [m["name"] for m in response.json().get("models", [])]
        elif provider_name == "lm-studio":
            response = httpx.get(
                f"{provider_url}/v1/models", timeout=LOCAL_MODEL_LIST_TIMEOUT, headers=_extra_headers()
            )
            response.raise_for_status()
            return [m["id"] for m in response.json().get("data", [])]
        elif provider_name == "openai-local":
            response = httpx.get(
                f"{provider_url}/v1/models", timeout=LOCAL_MODEL_LIST_TIMEOUT, headers=_extra_headers()
            )
            if response.status_code in (200, 401):
                return [m["id"] for m in response.json().get("data", [])]
            return []
        elif provider_name == "openai":
            return ["gpt-4o", "gpt-4o-mini", "gpt-3.5-turbo"]
        elif provider_name == "azure-openai":
            # Azure lists *deployments*, not models; the deployment name is what
            # the app calls the model. get_provider reads the key/endpoint/api
            # version from the environment (the CLI prompts for the key first).
            from src.llm_providers import get_provider

            provider = get_provider(
                "azure-openai",
                base_url=provider_url,
                api_key=os.environ.get("AZURE_OPENAI_API_KEY") or None,
            )
            return provider.list_models(timeout=8)
        elif provider_name in ("openai-compatible", "openrouter", "opencode-go"):
            from src.llm_providers import BROWSER_USER_AGENT

            # t-1800: the winning provider's OWN variable, the same mapping the driver uses.
            # Reading OPENAI_COMPATIBLE_API_KEY here sent the listing to the gateway with the
            # wrong (or no) key, so a real gateway answered 401 and the menu showed no models.
            from src.provider_config import api_key_env_var

            key = os.environ.get(api_key_env_var(provider_name), "").strip()
            headers = {"User-Agent": BROWSER_USER_AGENT, **_extra_headers(provider_name)}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            # The compatible base URL already carries its version path
            # (e.g. https://openrouter.ai/api/v1). Cloud catalogues are larger
            # than a local one, so allow a little more than the 2s local probe.
            response = httpx.get(f"{provider_url.rstrip('/')}/models", timeout=8.0, headers=headers)
            response.raise_for_status()
            return [m["id"] for m in response.json().get("data", [])]
    except httpx.ConnectError:
        print(yellow(f"  Could not reach {provider_url}. Start your model server, or use another address."))
    except httpx.TimeoutException:
        print(yellow(f"  Could not reach {provider_url} in time. Start your model server, or use another address."))
    except httpx.HTTPStatusError:
        print(
            yellow(
                f"  Could not list models: the server at {provider_url} answered with an error. Check the address and key."
            )
        )
    except Exception:
        print(yellow(f"  Could not list models from {provider_url}."))
    return []


def _extra_headers(provider: str = "") -> dict[str, str]:
    """The configured extra LLM headers (t-1790), for a listing request made outside a provider.

    The menu's model list is a plain ``httpx.get``, not the provider's client, so a gateway that
    demands a header would answer it with a 400 and the menu would show no models while
    ``tancat check-llm`` worked. It sends the same set - including the two attribution headers a
    gateway provider adds for itself, which is why *provider* is passed (t-1796).
    """
    try:
        from src.llm_headers import default_headers

        return default_headers(provider)
    except Exception:  # a listing must never fail because a header setting is odd
        return {}


def _prompt_openai_api_key(provider: str = "openai") -> str:
    """Prompt for a cloud API key, reusing platform env or encrypted storage.

    Works for OpenAI and the compatible cloud providers (OpenRouter and any
    generic endpoint): the env var and the encrypted-storage key are both
    provider-specific, so a key entered for one is never read for another.
    """
    from src.secure_config import load_key, save_key

    env_var = api_key_env_var(provider)
    label = "OpenAI API Key" if provider == "openai" else "API Key"

    # 1. Check platform-provided key (env var / cloud injection)
    existing = os.environ.get(env_var, "").strip()
    if existing:
        print(green(f"  ✓ API key available from environment ({env_var})."))
        override = read_optional("  Press Enter to keep it, or paste a replacement key:", "")
        if override.strip():
            return override.strip()
        return existing

    # 2. Check encrypted local storage
    stored = load_key(provider)
    if stored:
        masked = stored[:4] + "****" + stored[-4:] if len(stored) > 8 else "****"
        print(green(f"  ✓ Found saved API key ({masked})."))
        use_saved = print_menu(
            ["Use saved key", "Enter a new key", "Remove saved key"],
            "Saved key found",
            back=BACK_LLM,
        )
        if use_saved == 0:
            return stored
        elif use_saved == 2:
            from src.secure_config import delete_key

            delete_key(provider)
            print(green("  ✓ Saved key removed."))
            print(yellow("  Returning to the previous menu."))
            return ""
        # use_saved == 1: fall through to prompt

    # 3. Prompt for new key
    while True:
        key = getpass.getpass(f"  {label}: ")
        nav_check(key)
        if key.strip():
            save_for_future = print_menu(
                ["Yes, save encrypted", "No, keep in memory only"],
                "Save this key for future sessions?",
                back=BACK_LLM,
            )
            if save_for_future == 0:
                try:
                    save_key(provider, key.strip())
                    from src.secure_config import _config_dir

                    print(green(f"  ✓ Key saved (encrypted) to {_config_dir() / 'config.enc'}"))
                except ImportError:
                    print(yellow("  ⚠ cryptography package not installed — key not saved."))
                    print(yellow("    Install with: uv add cryptography"))
            return key.strip()
        print(yellow(f"  API key is required for {provider}."))


def configure_llm(provider: str, base_url: str, model_name: str) -> tuple[str, str, str]:
    """Let the user pick LLM provider and model. Returns (provider, base_url, model)."""
    print_header("LLM Configuration")

    # Reconcile with the shared registry: the CLI menu, the Streamlit sidebar,
    # the factory and create_provider_from_env all read SUPPORTED_PROVIDERS, so
    # they can never drift again.
    providers: list[tuple[str, str, str]] = [
        (PROVIDER_LABELS[key], key, get_provider_defaults(key)[0]) for key in SUPPORTED_PROVIDERS
    ]
    provider_keys = [key for _label, key, _url in providers]
    selected = provider_keys.index(provider) if provider in provider_keys else 0

    idx = print_menu(
        [p[0] for p in providers],
        "Select LLM provider",
        back=BACK_LLM,
        selected=selected,
    )
    if idx < 0:
        # Back (BACK_LLM), Main Menu (BACK_MAIN), or Quit (-1): keep the
        # caller's existing config untouched.  Stack cleanup belongs to the
        # pusher (main.py's inline wrapper pops in a finally).
        return provider, base_url, model_name

    display_name, provider_key, default_url = providers[idx]
    render_nav(BACK_LLM)

    if provider_requires_openai_api_key(provider_key):
        api_key = _prompt_openai_api_key(provider_key)
        if not api_key:
            print(yellow("  No API key configured - previous LLM settings kept."))
            return provider, base_url, model_name
        sync_openai_api_key_to_env(provider_key, api_key)

    # A generic compatible endpoint has no safe default URL — require one.
    url = read_optional("  Model address", default_url) if default_url else read_non_empty("  Model address")

    models = _get_available_models(provider_key, url)
    if models:
        print_text(f"\n  Available models ({len(models)}):")
        for i, model in enumerate(models[:15], 1):
            print_text(f"    {i}. {model}")
        if len(models) > 15:
            print_text(f"    ... and {len(models) - 15} more")
        model_choice = read_optional(
            f"\n  Select model [1-{len(models)}] (default: 1):",
            "1",
        )
        if model_choice.strip().isdigit() and 0 < int(model_choice) <= len(models):
            selected_model = models[int(model_choice) - 1]
        else:
            selected_model = models[0]
    else:
        fallback = model_name or _default_model(provider_key)
        if fallback:
            print_text(f"\n  Could not list models. Using the default model: {fallback}.")
        else:
            print_text("\n  Could not list models.")
        # Compatible providers have no default model: the user must name one.
        selected_model = read_optional("  Model name", fallback) if fallback else read_non_empty("  Model name")

    print(green(f"  Saved: {display_name}, {url}, model {selected_model}. Not checked yet."))
    return provider_key, url, selected_model


def _default_model(provider: str) -> str:
    _base_url, model = get_provider_defaults(provider)
    return model


# ── User story collection ─────────────────────────────────────────────────


def collect_user_story() -> str:
    """Let user paste or upload a user story. Returns raw text."""
    while True:
        print_header("User Story Input")

        mode = print_menu(
            ["Paste Text", "Upload File"],
            "Input method",
            shortcuts=[("P", "Paste"), ("U", "Upload")],
            back=BACK_MAIN,
        )
        if mode < 0:
            return ""

        if mode == 0:
            _drain_msvcrt_buffer_aggressive()
            render_nav()
            print_text("\n  Paste your user story and acceptance criteria below.")
            print_text("  (End with an empty line to finish)")
            print_text("  ---")
            lines: list[str] = []
            try:
                import sys

                sys.stdout.flush()
                time.sleep(0.1)
                while True:
                    line = nav_input()
                    if not line and lines:
                        break
                    lines.append(line)
            except EOFError:
                pass
            text = "\n".join(lines)
            if not text.strip():
                print(yellow("  Enter a story, or press B to go back. Nothing was saved."))
                pause_nav()
                continue
            return text

        # mode == 1: Upload File
        render_nav()
        filepath = read_optional("  Enter file path:", "")
        if not filepath:
            print(yellow("  No file provided. Please paste text instead."))
            continue
        try:
            content = Path(filepath).read_text(encoding="utf-8")
            print(green(f"  Read {len(content)} characters from {filepath}"))
            return content
        except FileNotFoundError:
            print(red(f"  File not found: {filepath}"))
            pause_nav()
        except Exception as exc:
            print(red(f"  Error reading file: {exc}"))
            pause_nav()


# ── URL collection ─────────────────────────────────────────────────────────


def _is_valid_target_url(value: str) -> bool:
    """True when *value* is an http(s) URL with a host (entry-time validation)."""
    from urllib.parse import urlparse

    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def collect_urls() -> tuple[str, str]:
    """Let user enter target URLs. Returns (starting_url, additional_urls)."""
    print_header("Target URLs")

    # Validate at entry so an invalid URL fails here, not several steps later
    # at the SSRF guard. An empty line keeps the current (empty) value.
    render_nav()
    while True:
        starting = read_optional("  Starting URL (e.g. https://your-site.example/):").strip()
        if not starting or _is_valid_target_url(starting):
            break
        print(yellow("  ⚠ Not a valid URL — include the scheme and host, e.g. https://your-site.example/"))

    print_text("  Additional URLs (one per line; empty line to finish):")
    urls: list[str] = []
    try:
        while True:
            line = nav_input()
            if not line.strip():
                break
            if _is_valid_target_url(line):
                urls.append(line.strip())
            else:
                print(yellow(f"  ⚠ Ignored invalid URL (needs http(s) and a host): {line.strip()}"))
    except EOFError:
        pass
    return starting, "\n".join(urls)


def parse_target_urls(base_url: str, urls_input: str) -> list[str]:
    """Merge base_url and additional URLs into a deduplicated list."""
    urls = [u.strip() for u in urls_input.splitlines() if u.strip()]
    if base_url.strip() and base_url.strip() not in urls:
        urls.insert(0, base_url.strip())
    return urls


# ── Consent mode ──────────────────────────────────────────────────────────


def collect_consent_mode() -> str:
    """Pick consent handling. Returns an empty string when backed out —
    the caller keeps the current mode in that case."""
    choices = [label for _value, label in _CONSENT_CHOICES]
    idx = print_menu(
        choices,
        "Cookie banners",
        back=BACK_CONSENT,
    )
    if idx < 0:
        return ""
    return _CONSENT_CHOICES[idx][0]


# ── Authentication / Journey (AI-009 Phase B) ────────────────────────────


def collect_authentication() -> dict[str, str] | int | None:
    """Let user define a credential profile.

    Returns:
        dict with label/username/password when configured,
        ``None`` when the user explicitly skips,
        a negative sentinel (BACK_AUTH / BACK_MAIN / -1) when the user backs
        out or quits — the caller must then keep any existing profile.
    """
    print_header("Sign-in details (optional)")

    choice = print_menu(
        ["Enter sign-in details", "Skip (no sign-in needed)"],
        "Sign-in details",
        shortcuts=[("E", "Enter"), ("S", "Skip")],
        back=BACK_AUTH,
    )
    if choice < 0:
        # Back / Main Menu / Quit — never wipe an existing profile (B: the
        # pre-navigation behaviour cleared it, silently losing config).
        return choice
    if choice == 1:
        print(yellow("  Skipping sign-in details."))
        return None

    render_nav(BACK_AUTH)
    label = read_non_empty("  Name for this sign-in:")
    username = read_non_empty("  Username:")
    while True:
        password = getpass.getpass("  Password (typing is hidden): ")
        if password.strip():
            break
        print(warning("  Password cannot be empty. Please try again."))
    print(green("  Sign-in details saved for this session only."))
    return {"label": label, "username": username, "password": password}


#: Presentation labels offered by the CLI. ``scrape`` is an alias of the
#: canonical ``capture`` action in the shared contract in ``src/journey_models.py``.
JOURNEY_STEP_ACTIONS = ["navigate", "click", "fill", "wait", "scrape"]


def collect_journey_steps() -> list[dict[str, str]] | int:
    """Interactive journey builder.

    Returns:
        list of step dicts when the builder finishes (possibly empty after an
        explicit skip), or a negative sentinel (BACK_JOURNEY / BACK_MAIN / -1)
        when the user backs out or quits — the caller must then keep any
        existing journey instead of overwriting it with a partial build.
    """
    print_header("Extra steps before reading the page (optional)")

    choice = print_menu(
        ["Add extra steps", "Skip (just read the URL)"],
        "Extra steps",
        # NOTE: no "B" shortcut here — B is the Back key on this screen now.
        shortcuts=[("S", "Skip")],
        back=BACK_JOURNEY,
    )
    if choice < 0:
        return choice
    if choice == 1:
        print(yellow("  Skipped extra steps - TanCat will read the page directly."))
        return []

    steps: list[dict[str, str]] = []
    render_nav(BACK_JOURNEY)
    print_text("  Define the steps the scraper will follow.")
    print_text("  Add a 'scrape' step wherever you want page context collected.\n")

    while True:
        if steps:
            print_text("  Current journey:")
            for i, step in enumerate(steps, 1):
                desc = step.get("description", "")
                action = step.get("action", "?")
                extra = ""
                if action == "navigate" and step.get("url"):
                    extra = f" -> {step['url']}"
                elif action == "click" and step.get("selector"):
                    extra = f" [{step['selector']}]"
                elif action == "fill" and step.get("selector"):
                    val = step.get("text", "")
                    if val in ("{{username}}", "{{password}}"):
                        extra = f" [{step['selector']} = {val}]"
                    else:
                        extra = f" [{step['selector']} = <redacted>]"
                print_text(f"    {i}. {action}{extra} ({desc})")
            print()

        add_choice = print_menu(
            ["Add step", "Done building"],
            "Journey builder",
            shortcuts=[("A", "Add"), ("D", "Done")],
            back=BACK_JOURNEY,
        )
        if add_choice == BACK_JOURNEY:
            # B on the builder's top screen: leave the builder, keeping the
            # steps gathered so far for the caller to decide (sentinel tells
            # main.py to preserve the previous journey instead).
            return BACK_JOURNEY
        if add_choice == 1:
            break
        if add_choice < 0:
            return add_choice

        try:
            action_idx = print_menu(JOURNEY_STEP_ACTIONS, "Step type", back=BACK_JOURNEY)
        except NavigationRequest as nav:
            if nav.action == "back":
                # B inside the step-type picker returns to the builder loop,
                # NOT out of the builder (this screen has no own stack frame).
                continue
            raise
        if action_idx == BACK_JOURNEY:
            # B inside the step-type picker returns to the builder loop,
            # NOT out of the builder (this screen has no own stack frame).
            continue
        if action_idx < 0:
            return action_idx
        action = JOURNEY_STEP_ACTIONS[action_idx]
        validate_journey_action(action)

        new_step: dict[str, str] = {"action": action}
        desc = read_optional(f"  Description for this {action} step:")
        if desc:
            new_step["description"] = desc

        if action == "navigate":
            new_step["url"] = read_non_empty("  URL to navigate to:")
        elif action == "click":
            new_step["selector"] = read_non_empty("  CSS selector or button text:")
        elif action == "fill":
            new_step["selector"] = read_non_empty("  Input field selector:")
            raw_value = read_optional("  Value (or {{username}} / {{password}} for credential template):")
            new_step["text"] = raw_value
        elif action == "wait":
            new_step["selector"] = read_non_empty("  Selector to wait for:")

        steps.append(new_step)
        print(green(f"  ✓ Added {action} step.\n"))

    return steps


# ── File opener ───────────────────────────────────────────────────────────


def open_file(path: str) -> None:
    """Open a file using the system's default application."""
    import subprocess
    import sys

    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", path], check=True)
        else:
            subprocess.run(["xdg-open", path], check=True)
    except Exception:
        pass


# ── AI-026: Saved package management ──────────────────────────────────────


def list_saved_packages() -> list[dict[str, str]]:
    """Discover saved test packages in both the run layout and generated_tests/.

    New runs write ``<workspace>/runs/<run-id>/package``; older runs wrote
    ``generated_tests/<name>``. Both are listed, newest first, with the folder
    shown relative to the workspace - never a raw personal path on screen.
    """
    from src.pipeline_artifact_manager import find_existing_packages, find_existing_run_packages

    storage = get_storage()
    results: list[dict[str, str]] = []
    for manifest, package_root in find_existing_run_packages(storage.workspace_dir()):
        run_id = manifest.run_id or package_root.parent.name
        results.append(
            {
                "name": manifest.package_name,
                "created_at": manifest.created_at[:19] if manifest.created_at else "unknown",
                "test_count": str(len(manifest.generated_test_files)),
                "run_count": str(manifest.run_results_count or 0),
                "path": str(package_root),
                "folder": f"runs/{run_id}/package",
            }
        )
    packages_dir = storage.generated_tests_dir()
    if packages_dir.exists():
        for manifest in find_existing_packages(packages_dir):
            package_dir = packages_dir / manifest.package_name
            results.append(
                {
                    "name": manifest.package_name,
                    "created_at": manifest.created_at[:19] if manifest.created_at else "unknown",
                    "test_count": str(len(manifest.generated_test_files)),
                    "run_count": str(manifest.run_results_count or 0),
                    "path": str(package_dir),
                    "folder": f"generated_tests/{manifest.package_name}",
                }
            )
    results.sort(key=lambda item: item["created_at"], reverse=True)
    return results


def select_saved_package(packages: list[dict[str, str]]) -> int:
    """Render a numbered list of saved packages and return the selected index."""
    print_header("Saved Test Packages")

    if not packages:
        print(yellow("  No saved test packages yet. Run the pipeline to create one."))
        pause_nav(BACK_PACKAGE)
        return -1

    items = []
    for pkg in packages:
        label = f"{pkg['name']} ({pkg['created_at']})"
        detail = f"{pkg['test_count']} tests, {pkg['run_count']} runs, folder: {pkg.get('folder', pkg['name'])}"
        items.append(f"{label} - {detail}")

    idx = print_menu(items, "Select a saved package", back=BACK_PACKAGE)
    # Stack cleanup belongs to the pusher (main.py wrapper pops in finally).
    return idx


def show_package_metadata(package: dict[str, str]) -> None:
    """Display package metadata in a structured table."""
    from src.pipeline_artifact_manager import load_package_manifest

    package_dir = Path(package["path"])
    manifest = load_package_manifest(package_dir, reconstruct=True)

    print_header(f"Package: {manifest.package_name}")
    print_text(f"  Created     : {manifest.created_at}")
    if manifest.source_story:
        story = manifest.source_story[:80] + "..." if len(manifest.source_story) > 80 else manifest.source_story
        print_text(f"  Story       : {story}")
    if manifest.starting_url:
        print_text(f"  URL         : {manifest.starting_url}")
    if manifest.additional_urls:
        print_text(f"  Extra URLs  : {len(manifest.additional_urls)}")
    if manifest.provider:
        print_text(f"  Provider    : {manifest.provider} / {manifest.model}")
    print_text(f"  Tests       : {len(manifest.generated_test_files)}")
    print_text(f"  Page objs   : {len(manifest.page_object_files)}")
    print_text(f"  Run count   : {manifest.run_results_count}")
    if manifest.last_run_at:
        print_text(f"  Last run    : {manifest.last_run_at}")
    if manifest.reports:
        print_text(f"  Reports     : {len(manifest.reports)}")
    print()
    pause_nav()
