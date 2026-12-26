# `src/cli/menu_renderer.py` — CLI Menu Rendering and Input Helpers

## Purpose

Renders a CHOICE-inspired retro terminal UI: green-on-black phosphor aesthetic with box-drawing borders and a `>` selection indicator. Handles all input logic (LLM config, user story, URLs, auth, journey).

## Terminal Input Handling

### Git Bash Detection

#### `_running_in_git_bash() -> bool`

Checks `terminal_adapter.terminal.running_in_git_bash()`. In Git Bash, `msvcrt` functions don't work — must use `select`-based fallback.

### Input Drain Functions

| Function | Purpose |
|----------|---------|
| `_drain_stdin_immediate()` | Non-blocking drain using `select.select` with 0 timeout |
| `_flush_msvcrt_buffer()` | Quick-flush residual keystrokes via `msvcrt` (no-ops in Git Bash) |
| `_drain_msvcrt_buffer_aggressive()` | Aggressive drain for multi-line paste |
| `_read_key()` | Single keypress via `msvcrt` (Windows) or `select` fallback (Git Bash) |
| `_read_key_git_bash()` | Non-blocking reader using background thread + `select` |

### `set_terminal_adapter(adapter: TerminalAdapter) -> None`

Replaces the active terminal adapter (for testing/injection).

## Menu Functions

### `print_menu(options, prompt="Choose an option", shortcuts=None) -> int`

Renders a numbered retro menu and returns 0-based index. Supports:
- Arrow keys (Up/Down to navigate, Enter to select)
- Numbered input (`1`, `2`, etc. + Enter)
- Shortcut keys (single-letter keys from `shortcuts` list)
- `Q` key always available as Quit (returns `-1`)

### `print_header(title, subtitle="") -> None`

Prints a CHOICE-style section header with box-drawing borders. Clears screen first.

### Text Input

| Function | Description |
|----------|-------------|
| `read_non_empty(prompt_text)` | Blocks until non-empty input |
| `read_optional(prompt_text, default="")` | Returns `default` on empty input |

## LLM Configuration

### `configure_llm(provider, base_url, model_name) -> tuple[str, str, str]`

Interactive LLM provider picker. Returns `(provider_key, url, model_name)`.

**Provider options:**
1. Ollama (`localhost:11434`)
2. LM Studio (`localhost:1234`)
3. OpenAI-Compatible (`localhost:8080`)
4. OpenAI Cloud (`api.openai.com`)

Auto-detects available models via HTTP GET to provider's `/v1/models` or `/api/tags` endpoint. For cloud OpenAI, prompts for API key via `getpass`.

### `_get_available_models(provider_name, provider_url) -> list[str]`

HTTP-based model discovery for each provider type.

### `_prompt_openai_api_key() -> str`

Prompts for a cloud provider API key. Reuses an existing env var or saved key. Choosing `Remove saved key` deletes the saved key, prints a clear return message and returns an empty string so the caller returns to the previous menu instead of immediately asking for a new key.

## User Story Collection

### `collect_user_story() -> str`

Interactive input with two modes:
1. Paste text (multi-line, ends on empty line or EOF)
2. Upload file (reads from path)

## URL Collection

### `collect_urls() -> tuple[str, str]`

Returns `(starting_url, additional_urls)` via manual entry. There is no separate URL-source menu; the prompt enters manual URLs directly.

### `parse_target_urls(base_url, urls_input) -> list[str]`

Merges base URL and additional URLs into a deduplicated list.

## Consent Mode

### `collect_consent_mode() -> str`

Returns one of the two implemented modes: `"auto-dismiss"` (default; closes consent banners automatically) or `"leave-as-is"` (never dismisses consent banners). Returns an empty string when backed out.

## Authentication / Journey

### `collect_authentication() -> dict[str, str] | None`

Interactive credential profile builder. Returns `{"label", "username", "password"}` or `None` to skip.

### `collect_journey_steps() -> list[dict[str, str]]`

Interactive journey step builder. Offers the presentation labels `navigate`, `click`, `fill`, `wait`, `scrape`; `scrape` maps to the canonical `capture` action when the CLI saves the journey through `JourneyStep.from_dict()` and the shared contract in `src/journey_models.py`. Each step has `action`, `description`, `selector`, `text`, `url` fields.

## Saved Package Management (AI-026)

### `list_saved_packages() -> list[dict[str, str]]`

Discovers saved test packages in `generated_tests/`. Returns summary dicts with `name`, `created_at`, `test_count`, `run_count`, `path`.

### `select_saved_package(packages) -> int`

Renders a numbered list of saved packages and returns the selected index.

### `show_package_metadata(package) -> None`

Displays package metadata from `package_manifest.json`.

## Utility

### `open_file(path) -> None`

Opens a file using the system default application (`os.startfile` on Windows, `open` on macOS, `xdg-open` on Linux).

## How It Works (Internals)

Private `_`-helpers — the module's real logic (2 items). Grouped under the public function that uses them:

### `configure_llm`
- `_default_model(provider: str) -> str` (function) — (no docstring)

### Internal utilities
- `_next_selected() -> int` (function) — Return and increment the default selected index for the next menu.

## Public API Additions

Refreshed 2026-10-02: public symbols present in the source and not listed above.

- `push_menu` (function): `push_menu(name: str) -> None` - Push a sub-menu name onto the navigation stack (call on entry).
- `pop_menu` (function): `pop_menu() -> str | None` - Pop and return the most recent sub-menu name, or None at the main menu.
- `BACK_MAIN` (constant): `BACK_MAIN = -100`
- `BACK_AUTH` (constant): `BACK_AUTH = -101`
- `BACK_JOURNEY` (constant): `BACK_JOURNEY = -102`
- `BACK_PACKAGE` (constant): `BACK_PACKAGE = -103`
- `BACK_LLM` (constant): `BACK_LLM = -104`
- `BACK_CONSENT` (constant): `BACK_CONSENT = -105`
- `JOURNEY_STEP_ACTIONS` (constant): `JOURNEY_STEP_ACTIONS = ['navigate', 'click', 'fill', 'wait', 'scrape']`


### Additional helpers (docs refresh 2026-10-02)

Private helpers with real logic not listed above.

### `print_menu(options: list[str], prompt: str = 'Choose an option', shortcuts: list[tuple[str, str]] | None = None, back: int | None = None) -> int` - function

- `_reset_menu_stack() -> None` (function): Clear the stack (main menu only - nothing sits above it).
