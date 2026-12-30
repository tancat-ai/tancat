"""t-1797: naming a provider must also pick that provider's endpoint and model.

Proved on a real run: the saved setting stores provider, base URL and model together, and
``--provider opencode-go`` replaced only the name. The client was then built as
opencode-go against ``http://localhost:8080`` with the model ``llama`` - a hybrid that
cannot work; only naming all three flags reached the gateway.

The rule these tests hold:

* an explicit ``--provider`` takes that provider's own base URL and model - its own
  environment variables first, then its documented default - unless ``--llm-base-url`` or
  ``--model`` is given too;
* with no provider named, the documented precedence is unchanged: flag, saved setting,
  the provider's environment, its default;
* ``check-llm`` says where a value came from when it is not the flag.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.cli.session import SOURCE_DEFAULT, SOURCE_ENV, SOURCE_FLAG, SOURCE_SAVED, resolve_connection
from src.settings_store import save_setting

GATEWAY_BASE = "https://opencode.example/v1"
GATEWAY_MODEL = "deepseek-v4.1-flash"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty saved-settings store and no provider variables a developer may have exported."""
    import src.settings_store as store

    monkeypatch.setattr(store, "_settings_path", lambda: tmp_path / "settings.enc")
    for name in (
        "LLM_PROVIDER",
        "OPENCODE_GO_API_KEY",
        "OPENCODE_GO_BASE_URL",
        "OPENCODE_GO_MODEL",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "OPENAI_COMPATIBLE_BASE_URL",
        "OPENAI_COMPATIBLE_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))


def _save_openai_local_setting() -> None:
    """The state the real run had: a saved local provider with its own endpoint and model."""
    save_setting("provider", "openai-local")
    save_setting("provider_base_url", "http://localhost:8080")
    save_setting("model_name", "llama")


def test_an_explicit_provider_takes_its_own_endpoint_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """--provider opencode-go alone: the gateway's own values, not the saved local ones."""
    _save_openai_local_setting()
    monkeypatch.setenv("OPENCODE_GO_BASE_URL", GATEWAY_BASE)
    monkeypatch.setenv("OPENCODE_GO_MODEL", GATEWAY_MODEL)

    connection = resolve_connection(provider_flag="opencode-go")

    assert connection.provider == "opencode-go"
    assert connection.base_url == GATEWAY_BASE, "the saved openai-local base URL survived the provider"
    assert connection.model == GATEWAY_MODEL, "the saved openai-local model survived the provider"
    assert (connection.base_url_source, connection.model_source) == (SOURCE_ENV, SOURCE_ENV)


def test_an_explicit_base_url_still_wins_over_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_BASE_URL", GATEWAY_BASE)
    monkeypatch.setenv("OPENCODE_GO_MODEL", GATEWAY_MODEL)

    connection = resolve_connection(provider_flag="opencode-go", base_url_flag="http://127.0.0.1:9000/v1")

    assert connection.base_url == "http://127.0.0.1:9000/v1"
    assert connection.base_url_source == SOURCE_FLAG
    assert connection.model == GATEWAY_MODEL, "the model still comes from the named provider"


def test_without_a_provider_the_saved_setting_still_wins() -> None:
    """Someone who names nothing keeps exactly the documented precedence."""
    save_setting("provider", "openai-compatible")
    save_setting("provider_base_url", "https://saved.example/v1")
    save_setting("model_name", "saved-model")

    connection = resolve_connection()

    assert connection.provider == "openai-compatible"
    assert connection.base_url == "https://saved.example/v1"
    assert connection.model == "saved-model"
    assert (connection.base_url_source, connection.model_source) == (SOURCE_SAVED, SOURCE_SAVED)


def test_a_saved_local_setting_cannot_leak_into_a_named_cloud_provider() -> None:
    _save_openai_local_setting()

    connection = resolve_connection(provider_flag="openai")

    assert connection.provider == "openai"
    assert connection.base_url == "https://api.openai.com/v1", "the saved localhost address leaked"
    assert connection.base_url != "http://localhost:8080"
    assert connection.model == "gpt-4o"
    assert connection.model != "llama"
    assert (connection.base_url_source, connection.model_source) == (SOURCE_DEFAULT, SOURCE_DEFAULT)


# ---------------------------------------------------------------------------
# check-llm says where each value came from
# ---------------------------------------------------------------------------


def _check_llm(args: list[str], monkeypatch: pytest.MonkeyPatch) -> str:
    """Run check-llm with the probe stubbed out; return what it printed."""
    import src.llm_health as health
    from src.cli import headless
    from src.cli.main import build_parser

    fake_result = SimpleNamespace(
        ok=True,
        headline="LLM OK",
        provider="openai-compatible",
        base_url="https://saved.example/v1",
        requested_model="saved-model",
        reachable=True,
        key_ok=True,
        model_available=True,
        capability_ok=True,
        elapsed_s=0.1,
        sample_output="OK",
        warnings=[],
        errors=[],
    )
    monkeypatch.setattr(health, "build_client", lambda *a, **k: object())
    monkeypatch.setattr(health, "check_llm", lambda client, requested_model=None: fake_result)
    monkeypatch.setattr(health, "render_report", lambda result: "REPORT")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "test-key")
    if "--verbose" not in args:
        args = [*args, "--verbose"]

    namespace: argparse.Namespace = build_parser().parse_args(args)
    assert headless.check_llm_main(namespace) == headless.EXIT_OK
    return ""


def test_check_llm_names_the_source_of_each_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    save_setting("provider", "openai-compatible")
    save_setting("provider_base_url", "https://saved.example/v1")
    save_setting("model_name", "saved-model")

    _check_llm(["check-llm"], monkeypatch)
    printed = capsys.readouterr().out

    assert "(saved setting)" in printed, printed
    assert "https://saved.example/v1" in printed
    assert "saved-model" in printed


def test_check_llm_marks_a_flagged_value_as_the_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    save_setting("provider_base_url", "https://saved.example/v1")

    _check_llm(["check-llm", "--llm-base-url", "https://flag.example/v1"], monkeypatch)
    printed = capsys.readouterr().out

    line = next(line for line in printed.splitlines() if line.startswith("Base URL:"))
    assert "https://flag.example/v1" in line
    assert "(" not in line, "a value given by the flag needs no origin word"
