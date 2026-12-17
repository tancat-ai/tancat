"""Tests for the offline parity check (scripts/parity_check.py).

The script is the gate; these tests pin the two things that make it a gate at
all: the normaliser that decides what "the same step" means, and the fact that
one fixed input really does agree - so a regression in either mode's export or
in a report format fails here first, not in CI only.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "scripts" / "parity_check.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("parity_check", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve their class by module name, so register before exec
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


POM_SNIPPET = """
def test_t02_navigate_to_cart(page):
    home_page = HomePage(page)
    page.goto('http://127.0.0.1:8123/index.html')
    home_page.click('go to cart', selector='#go-cart')
    expect(page.locator('#cart-title')).to_be_visible()
"""

FLAT_SNIPPET = """
def test_t02_navigate_to_cart(page):
    page.goto('http://127.0.0.1:8123/index.html')
    page.locator('#go-cart').click()
    expect(page.locator('#cart-title')).to_be_visible()
"""


def test_same_steps_from_pom_and_flat_source() -> None:
    mod = _load()
    assert mod.actions_from_source(POM_SNIPPET) == mod.actions_from_source(FLAT_SNIPPET)
    assert mod.actions_from_source(FLAT_SNIPPET) == [
        ("navigate", "http://127.0.0.1:8123/index.html"),
        ("click", "#go-cart"),
        ("assert_visible", "#cart-title"),
    ]


def test_label_difference_does_not_make_a_difference() -> None:
    """A page object carries its label; the flat export cannot. Not a diff."""
    mod = _load()
    pom = "    home_page.fill('username', 'standard_user', selector='#user-name')\n"
    flat = "    page.locator('#user-name').fill('standard_user')\n"
    assert mod.actions_from_source(pom) == mod.actions_from_source(flat) == [("fill", "#user-name")]


def test_test_names_are_read_in_file_order() -> None:
    mod = _load()
    source = "def test_b(page):\n    pass\n\n\ndef test_a(page):\n    pass\n"
    assert mod.test_names(source) == ["test_b", "test_a"]


def test_table_marks_a_difference() -> None:
    mod = _load()
    report = mod.Report()
    report.add("mode", "test count", 2, 3)
    report.allowed("mode", "file layout", "pages/", "one file")
    table = mod.render_table(report.rows)
    assert "DIFF" in table
    assert "allowed" in table
    assert len(report.failures) == 1


def test_fixed_fixture_agrees_end_to_end() -> None:
    """The whole check on the committed fixture: offline, fast, zero diffs."""
    mod = _load()
    assert mod.main([]) == 0


def test_gate_fails_when_one_mode_drops_a_step(tmp_path: Path, monkeypatch: Any) -> None:
    """The gate must bite: a flat export that loses an assertion is a DIFF.

    This is the d-0043 shape - a strip that ate part of a step - at the level the
    check actually looks at.
    """
    mod = _load()
    package = PROJECT_ROOT / "fixtures" / "golden_package"
    source = (package / "test_golden_flow.py").read_text(encoding="utf-8")

    class FakeMode:
        POM = "pom"
        FLAT = "flat"

    class FakeResult:
        def __init__(self, export_dir: Path) -> None:
            self.export_dir = export_dir

    def fake_export(*, source_package_dir: Any, export_mode: Any, output_base_dir: str) -> Any:
        out = Path(output_base_dir) / "out"
        out.mkdir(parents=True, exist_ok=True)
        body = source
        if export_mode == FakeMode.FLAT:
            body = "\n".join(line for line in body.splitlines() if "#cart-title" not in line)
        (out / "test_golden_flow.py").write_text(body, encoding="utf-8")
        return FakeResult(out)

    monkeypatch.setattr(mod, "_load_export_service", lambda: (FakeMode, fake_export))
    report = mod.Report()
    mod.check_mode(package, report, tmp_path)
    assert any(r.artefact == "step sequence (action + target)" for r in report.failures)


def test_gate_rows_are_pending_without_a_recorded_pair(tmp_path: Path) -> None:
    """Gate 1/2 need a run; the row says so instead of inventing a number."""
    mod = _load()
    report = mod.Report()
    mod._check_gates(report, tmp_path / "gates")
    assert [r.verdict for r in report.rows] == ["pending"]
    assert not report.failures


def test_gate_rows_compare_a_recorded_pair(tmp_path: Path) -> None:
    mod = _load()
    gates = tmp_path / "gates"
    gates.mkdir()
    (gates / "pom.json").write_text('{"gate1": 94.8, "gate2": 0}', encoding="utf-8")
    (gates / "flat.json").write_text('{"gate1": 94.8, "gate2": 0}', encoding="utf-8")
    report = mod.Report()
    mod._check_gates(report, gates)
    assert [r.verdict for r in report.rows] == ["ok", "ok"]


def test_html_summary_numbers_are_read_not_searched() -> None:
    """The HTML row must read the rendered count, not look for the word."""
    mod = _load()
    html = "<div class='stat passed'><div class='stat-value'>3</div><div class='stat-label'>Passed</div></div>"
    assert mod._html_stat(html, "passed") == 3
    assert mod._html_stat("<p>passed passed passed</p>", "passed") is None


def test_gate_exits_non_zero_when_one_renderer_drops_its_rows(monkeypatch: Any, capsys: Any) -> None:
    """End to end: a renderer that only emits its header must fail the gate.

    The reviewer's case - the CSV writer losing every data row - is a
    one-sided break, so the report leg must catch it and name the row.
    """
    import src.evidence_export as evidence_export

    # t-1488: one export path - the CSV builder is private, so the break is made
    # where the bytes are made.
    real_csv = evidence_export._csv_text
    monkeypatch.setattr(
        evidence_export,
        "_csv_text",
        lambda index, **kwargs: real_csv(index, **kwargs).splitlines()[0] + "\n",
    )

    mod = _load()
    assert mod.main([]) == 1

    out = capsys.readouterr().out
    assert "DIFF  reports/CSV test count" in out
    assert "CSV passed" in out and "DIFF" in out


# ---------------------------------------------------------------------------
# t-1973: the offline gate covers S, surfaces and the CI default
# ---------------------------------------------------------------------------


def test_gate_prints_the_summary_line_and_writes_json_rows(tmp_path: Path, capsys: Any) -> None:
    mod = _load()
    out = tmp_path / "rows.json"
    assert mod.main(["--json-out", str(out)]) == 0
    captured = capsys.readouterr()
    rows = __import__("json").loads(out.read_text(encoding="utf-8"))
    assert isinstance(rows, list) and rows
    assert {row["axis"] for row in rows} >= {"mode", "reports", "shape", "s", "surface", "ci-no-fix"}
    last_line = [ln for ln in captured.out.splitlines() if ln.strip()][-1]
    assert last_line.endswith("unexpected difference(s), 2 allowed, 1 pending")
    assert " comparisons, 0 unexpected difference(s), 2 allowed, 1 pending" in last_line


def test_gate_catches_a_format_missing_a_fact(tmp_path: Path, monkeypatch: Any) -> None:
    """A Jira writer that drops the skip-reason line must fail the S check."""
    import src.report_formatters as report_formatters

    mod = _load()
    real = report_formatters.generate_jira_report

    def drop_skip_reason(*args: Any, **kwargs: Any) -> str:
        text = real(*args, **kwargs)
        return "\n".join(ln for ln in text.splitlines() if "Skip reason" not in ln)

    monkeypatch.setattr(report_formatters, "generate_jira_report", drop_skip_reason)
    report = mod.Report()
    mod.check_run_fixture(mod.DEFAULT_RUN_FIXTURE, report, tmp_path)
    assert any(r.axis == "s" and "jira" in r.artefact and "skip_reason" in r.artefact for r in report.failures), [
        r.artefact for r in report.failures
    ]


def test_gate_catches_a_surface_table_offering_fewer_formats(tmp_path: Path, monkeypatch: Any) -> None:
    import src.report_formats as report_formats

    mod = _load()
    patched = dict(report_formats.SURFACE_FORMATS)
    patched["headless"] = ("markdown", "json", "html")
    monkeypatch.setattr(report_formats, "SURFACE_FORMATS", patched)
    report = mod.Report()
    mod.check_surface_formats(mod.DEFAULT_RUN_FIXTURE, report, tmp_path)
    assert any(r.axis == "surface" and "headless" in r.artefact for r in report.failures), [
        r.artefact for r in report.failures
    ]


def test_gate_catches_ci_auto_fixing_as_default(tmp_path: Path) -> None:
    """Planted: adapt default true + unguarded adapt.py call is a DIFF."""
    mod = _load()
    action_yml = tmp_path / "action.yml"
    action_yml.write_text(
        "inputs:\n  adapt:\n    description: x\n    default: 'true'\n  other:\n    default: 'x'\n",
        encoding="utf-8",
    )
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text(
        '#!/usr/bin/env bash\nADAPT="${ADAPT:-true}"\npython action/adapt.py --package pkg\n',
        encoding="utf-8",
    )
    report = mod.Report()
    mod.check_ci_no_fix(report, tmp_path / "work", action_yml=action_yml, entrypoint=entrypoint)
    failed = {r.artefact for r in report.failures}
    assert "action.yml adapt default" in failed
    assert "entrypoint adapt default" in failed
    assert "adapt.py never runs unguarded" in failed
