"""t-1631: a free user sees what is left before the cap refuses a run.

The panel and the CLI read one formatter, so the count, the reset date and the
sentence at the limit cannot drift from the meter.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.ui.ui_sidebar import SidebarConfig
from src.usage_meter import UsageSummary


def _summary(*, runs_used: int = 3, exports_used: int = 2) -> UsageSummary:
    return UsageSummary(
        tier="free",
        license_status="unlicensed",
        windows_start="2025-12-13T00:00:00+00:00",
        windows_end="2026-01-12T00:00:00+00:00",
        runs_used=runs_used,
        runs_limit=5,
        exports_used=exports_used,
        exports_limit=3,
        next_run_free_at="2026-01-12T00:00:00+00:00",
        next_export_free_at="2026-01-14T00:00:00+00:00",
    )


class _Sidebar:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def divider(self) -> None:
        self.calls.append(("divider", ""))

    def subheader(self, text: str) -> None:
        self.calls.append(("subheader", text))

    def caption(self, text: str) -> None:
        self.calls.append(("caption", text))

    def info(self, text: str) -> None:
        self.calls.append(("info", text))

    def success(self, text: str) -> None:
        self.calls.append(("success", text))

    def error(self, text: str) -> None:
        self.calls.append(("error", text))

    def warning(self, text: str) -> None:
        self.calls.append(("warning", text))


def _render(monkeypatch: pytest.MonkeyPatch, summary: UsageSummary) -> _Sidebar:
    sidebar = _Sidebar()
    st = SimpleNamespace(sidebar=sidebar)
    import src.ui.ui_sidebar as ui_sidebar

    monkeypatch.setattr(ui_sidebar, "st", st)
    monkeypatch.setattr(ui_sidebar.SidebarConfig, "_render_license_entry", staticmethod(lambda status: None))
    monkeypatch.setattr(
        "src.licensing.license.license_status",
        lambda *args, **kwargs: SimpleNamespace(
            status="unlicensed",
            tier="free",
            headline="No licence key - running on the free tier. Activate one below.",
            reason="",
        ),
    )

    class _Meter:
        def summary(self) -> UsageSummary:
            return summary

    monkeypatch.setattr("src.usage_meter.UsageMeter", _Meter)
    SidebarConfig.render_license_usage()
    return sidebar


def _text(sidebar: _Sidebar, kind: str) -> list[str]:
    return [text for call, text in sidebar.calls if call == kind]


def test_the_panel_shows_runs_left_and_the_reset_date(monkeypatch: pytest.MonkeyPatch) -> None:
    sidebar = _render(monkeypatch, _summary())

    captions = _text(sidebar, "caption")
    assert any("Free tier: 2 of 5 runs left" in text for text in captions), captions
    assert any("1 of 3 evidence exports left" in text for text in captions), captions
    assert any("next free run slot returns on 12 january" in text.lower() for text in captions), captions
    assert not _text(sidebar, "warning")


def test_at_the_limit_the_panel_says_when_it_returns_and_what_pro_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sidebar = _render(monkeypatch, _summary(runs_used=5, exports_used=3))

    warnings = _text(sidebar, "warning")
    assert len(warnings) == 1, warnings
    assert "your next free run returns on 12 january" in warnings[0].lower()
    assert "your next free export returns on 14 january" in warnings[0].lower()
    assert "Buy a licence at tancat.dev" in warnings[0]
    assert "Page Object Model mode and CI runs" in warnings[0]
