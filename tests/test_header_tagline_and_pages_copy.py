"""UI copy fixes from 2026-12-26 owner feedback on the Test Generator page."""

from __future__ import annotations

from typing import Any

import pytest

from src.ui import streamlit_app


class _Ctx:
    def __enter__(self) -> _Ctx:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _CapturePagesSt:
    def __init__(self) -> None:
        self.session_state: dict[str, Any] = {}
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def container(self, **kwargs: Any) -> _Ctx:
        self.calls.append(("container", (), kwargs))
        return _Ctx()

    def subheader(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("subheader", args, kwargs))

    def caption(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("caption", args, kwargs))

    def columns(self, spec: Any) -> tuple[_Ctx, _Ctx]:
        return _Ctx(), _Ctx()

    def text_input(self, *args: Any, **kwargs: Any) -> str:
        return ""

    def selectbox(self, *args: Any, **kwargs: Any) -> str:
        return "auto-dismiss"

    def text_area(self, *args: Any, **kwargs: Any) -> str:
        return ""


def test_pages_to_scrape_subheader_has_no_self_link_and_plain_caption(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _CapturePagesSt()
    monkeypatch.setattr(streamlit_app, "st", fake)
    monkeypatch.setattr(streamlit_app, "load_setting", lambda *args, **kwargs: "auto-dismiss")

    streamlit_app._render_pages_to_scrape()

    subheaders = [call for call in fake.calls if call[0] == "subheader"]
    assert len(subheaders) == 1
    _, args, kwargs = subheaders[0]
    assert args == ("Pages To Scrape",)
    assert kwargs["icon"] == ":material/language:"
    assert kwargs["anchor"] is False, "Streamlit's automatic heading self-link must be hidden"

    captions = [call for call in fake.calls if call[0] == "caption"]
    assert len(captions) == 1
    assert captions[0][1] == ("The starting page and any extra pages this test should visit.",)
    assert "These belong to the Test Generator" not in captions[0][1][0]
