"""Q, B and M mean the same thing on every interactive CLI screen.

The footer is one place, one order, one wording: [B] Back, [M] Main Menu,
[Q] Quit. These tests drive each screen type with those keys and assert the
NavigationRequest action, plus the raw prompt and pause helpers.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterator

import pytest

from src.cli import main as cli_main
from src.cli import menu_renderer, pipeline_runner, run_results_display
from src.cli.session import Session
from src.pytest_output_parser import RunResult


class _Condition:
    id = "C1"
    type = "happy_path"
    intent = "element_presence"
    text = "A user can log in"
    flagged = False


class _Plan:
    conditions = [_Condition()]

    def replace_condition(self, *_args: object, **_kwargs: object) -> _Plan:
        return self

    def sign_off(self, **_kwargs: object) -> _Plan:
        return self


class _Session:
    def __init__(self) -> None:
        self.raw_requirements = "As a user I want to log in"
        self.provider = "openai-local"
        self.provider_base_url = "http://localhost:8080/v1"
        self.model_name = "llama"
        self.test_plan = _Plan()
        self.plan_confirmed = True
        self.pipeline_conditions = [_Condition()]
        self.pipeline_local_report_path = "report.md"
        self.pipeline_jira_report_path = ""
        self.pipeline_html_report_path = ""
        self.pipeline_local_json_path = ""
        self.pipeline_export_paths: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _raise_on_nav(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    menu_renderer.set_raise_on_nav(True)
    menu_renderer._reset_menu_stack()
    monkeypatch.setattr(menu_renderer, "_running_in_git_bash", lambda: True)
    yield
    menu_renderer.set_raise_on_nav(False)
    menu_renderer._reset_menu_stack()


def _feed(monkeypatch: pytest.MonkeyPatch, *lines: str) -> None:
    queue = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(queue))


def _expect(monkeypatch: pytest.MonkeyPatch, action: str, fn: object, *lines: str) -> None:
    _feed(monkeypatch, *lines)
    with pytest.raises(menu_renderer.NavigationRequest) as caught:
        result = fn()  # type: ignore[operator]
        if inspect.iscoroutine(result):
            asyncio.run(result)
    assert caught.value.action == action


def test_the_footer_is_one_order_and_one_wording() -> None:
    assert menu_renderer.nav_entries() == [("B", "Back"), ("M", "Main Menu"), ("Q", "Quit")]


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_nav_input_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.nav_input, key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_pause_nav_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.pause_nav, key)


def test_pause_nav_enter_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    _feed(monkeypatch, "")
    menu_renderer.pause_nav()


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_print_menu_keys_raise(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(
        monkeypatch,
        action,
        lambda: menu_renderer.print_menu(["One"], "Choose", back=menu_renderer.BACK_MAIN),
        key,
    )


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_configure_llm_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, lambda: menu_renderer.configure_llm("ollama", "http://localhost:11434", "m"), key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_user_story_menu_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_user_story, key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_user_story_paste_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_user_story, "1", key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_target_url_menu_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_urls, key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_target_url_starting_prompt_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_urls, "1", key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_authentication_menu_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_authentication, key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_authentication_value_prompt_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_authentication, "1", key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_journey_menu_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_journey_steps, key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_journey_builder_menu_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    _expect(monkeypatch, action, menu_renderer.collect_journey_steps, "1", key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_plan_gate_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    session = _Session()
    monkeypatch.setattr(pipeline_runner, "parse_requirements", lambda raw: ("story", "criteria"))
    monkeypatch.setattr(pipeline_runner, "ui_build_test_plan", lambda **kwargs: _Plan())
    _expect(monkeypatch, action, lambda: pipeline_runner.build_test_plan(session), key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_plan_sign_off_value_prompt_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    session = _Session()
    monkeypatch.setattr(pipeline_runner, "parse_requirements", lambda raw: ("story", "criteria"))
    monkeypatch.setattr(pipeline_runner, "ui_build_test_plan", lambda **kwargs: _Plan())
    _expect(monkeypatch, action, lambda: pipeline_runner.build_test_plan(session), "2", key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_sign_off_screen_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    session = _Session()
    _expect(monkeypatch, action, lambda: pipeline_runner._prompt_sign_off(session), key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_report_view_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    session = _Session()
    _expect(monkeypatch, action, lambda: pipeline_runner.view_reports(session), key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_check_llm_pause_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    session = Session(provider="openai-local", provider_base_url="http://localhost:8080/v1", model_name="llama")

    class _Result:
        ok = True

    monkeypatch.setattr("src.llm_health.build_client", lambda *args, **kwargs: object())
    monkeypatch.setattr("src.llm_health.check_llm", lambda *args, **kwargs: _Result())
    monkeypatch.setattr("src.llm_health.render_report", lambda *args, **kwargs: "report")
    _expect(monkeypatch, action, lambda: cli_main._check_llm_inline(session), key)


@pytest.mark.parametrize("key,action", [("q", "quit"), ("b", "back"), ("m", "main")])
def test_raw_output_prompt_keys(monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    run = RunResult(raw_output="one line")
    _expect(monkeypatch, action, lambda: run_results_display.render_raw_output(run), key)
