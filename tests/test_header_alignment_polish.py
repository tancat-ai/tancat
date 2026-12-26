"""j-0525: Test Generator header hierarchy and alignment.

The header used to inherit Streamlit's large default heading padding, which
pushed the title glyphs down inside the text block: the 72px logo then sat
above the visible text's optical centre, the title and subtitle were separated
by dead space, and the 68ch subtitle outweighed the title. The markup now
resets the heading padding, makes the title the primary element, keeps the
subtitle attached at the title's left edge, limits its measure and scales the
logo/gap with the text block.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.ui import streamlit_app


class _CaptureSt:
    def __init__(self) -> None:
        self.markdown_calls: list[tuple[str, dict[str, Any]]] = []

    def markdown(self, body: str, **kwargs: Any) -> None:
        self.markdown_calls.append((body, kwargs))


def test_logo_header_has_clear_hierarchy_and_attached_subtitle(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _CaptureSt()
    monkeypatch.setattr(streamlit_app, "st", fake)

    streamlit_app._render_logo_header()

    assert len(fake.markdown_calls) == 1
    html, kwargs = fake.markdown_calls[0]
    assert kwargs.get("unsafe_allow_html") is True

    # PNG logo is fully round-trip encoded and scales down on narrow screens.
    assert 'alt="TanCat logo"' in html
    assert "width:clamp(72px, 8vw, 88px);height:clamp(72px, 8vw, 88px)" in html

    # Logo is centred on the text block and the gap follows the line rhythm.
    assert "display:flex;align-items:center" in html
    assert "gap:clamp(16px, 1.5vw, 20px)" in html

    # The title is primary and resets Streamlit's heading padding so its glyphs
    # sit at the top of the text block.
    assert "margin:0;padding:0;font-size:clamp(2.1rem, 3.6vw, 2.5rem)" in html
    assert "font-weight:700" in html

    # The subtitle is subordinate, attached 4px below the title, and capped at
    # a readable measure instead of the old 68ch.
    assert "margin:4px 0 0 0;padding:0" in html
    assert "max-width:52ch" in html
    assert "max-width:68ch" not in html

    # Content: title plus one short plain tagline, no algorithm jargon.
    text = " ".join(html.split())
    assert ">TanCat</h1>" in html
    assert "From user story to Playwright tests." in text
    assert "placeholder-first" not in text.lower()
    assert "pytest sync" not in text.lower()
    assert "scraped pages" not in text.lower()
