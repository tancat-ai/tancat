"""Unit tests for scripts/uat.py — results aggregation (S6 follow-up).

Regression: ``--all-sites --save`` previously persisted only the LAST site's
``SiteResult`` because ``results.append(site_result)`` sat outside the
site loop in ``main()`` — the saved JSON and the OVERALL line both reflected
one site even though both ran. See ``docs/sessions/2026-08-23_ai052_session6_ship.md``.
"""

from __future__ import annotations

import importlib.util
from importlib.machinery import ModuleSpec
from pathlib import Path
from typing import Any

UAT_MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "uat.py"
_uat: Any = None


def _load_uat_module() -> Any:
    """Load scripts/uat.py by file path (mirrors tests/test_uat_script.py).

    Cached — each reload would fork the dataclasses and break cross-instance
    isinstance behaviour inside summarize_results().
    """
    global _uat
    if _uat is None:
        import sys

        spec: ModuleSpec | None = importlib.util.spec_from_file_location("uat_script", UAT_MODULE_PATH)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        # Register in sys.modules BEFORE exec_module: dataclasses resolves
        # string annotations (PEP 563) against sys.modules[cls.__module__],
        # which is None for unregistered spec-loaded modules.
        sys.modules["uat_script"] = module
        spec.loader.exec_module(module)
        _uat = module
    return _uat


def _site(site_id: str, passed: int, failed: int) -> Any:
    m = _load_uat_module()
    checks = [m.CheckResult(f"c{i}", i < passed) for i in range(passed + failed)]
    return m.SiteResult(site_id=site_id, site_name=site_id, pom_mode=True, checks=checks)


def test_summarize_results_aggregates_all_sites() -> None:
    m = _load_uat_module()
    # AE 12/13 + saucedemo 10/13 (the actual S6 UAT shape)
    results = [_site("automationexercise", 12, 1), _site("saucedemo", 10, 3)]
    assert m.summarize_results(results) == (22, 4, 26)


def test_summarize_results_single_site_unchanged() -> None:
    m = _load_uat_module()
    results = [_site("saucedemo", 10, 3)]
    assert m.summarize_results(results) == (10, 3, 13)


def test_summarize_results_empty() -> None:
    m = _load_uat_module()
    assert m.summarize_results([]) == (0, 0, 0)


def test_main_appends_every_site_not_just_last() -> None:
    """Static guard: results.append must sit INSIDE the site loop.

    Catches the exact regression shape (dedented append after the loop) that
    made --all-sites --save persist only the last site.
    """
    import ast

    source = UAT_MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    main_fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "main")
    loop = next(n for n in ast.walk(main_fn) if isinstance(n, ast.For))
    appends_in_loop = [
        n
        for n in ast.walk(loop)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "append"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "results"
    ]
    assert appends_in_loop, "results.append(site_result) must be inside the site loop"
    # And nowhere else in main
    all_appends = [
        n
        for n in ast.walk(main_fn)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "append"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "results"
    ]
    assert len(all_appends) == 1, "exactly one results.append in main, inside the loop"


def test_saved_output_contains_every_site() -> None:
    """The output_data shape written by --save carries one entry per site."""
    results = [_site("automationexercise", 12, 1), _site("saucedemo", 10, 3)]
    output_sites = [r.to_dict() for r in results]
    assert [s["site_id"] for s in output_sites] == ["automationexercise", "saucedemo"]


def test_tancat_conditions_target_controls_that_exist_now() -> None:
    """t-0468: the j-0089 landing rewrite removed the video, Air-Gap and footer
    Walkthrough controls, so the tancat story must not name them."""
    config = _load_uat_module().SITES["tancat"]
    conditions = config.conditions
    for removed in ("Watch 3-Min Walkthrough", "Buy Air-Gap", "walkthrough", "Walkthrough"):
        assert removed not in conditions, f"stale control still named: {removed!r}"
    for control in ("See it work", "Start free"):
        assert control in conditions, f"replacement control missing: {control!r}"
    # t-1607: the story follows the re-anchored page (plan gate, evidence caveat, Why us).
    assert config.expected_min_criteria == 16
    assert "(Total: 16 criteria)" in conditions


def test_tancat_conditions_match_the_landing_page() -> None:
    """The named controls exist on the page, and the removed ones do not."""
    page = (UAT_MODULE_PATH.parent.parent / "landing" / "index.html").read_text(encoding="utf-8")
    for removed in ("Watch 3-Min Walkthrough", "Buy Air-Gap"):
        assert removed not in page, f"removed control reappeared on the page: {removed!r}"
    for control in ("See it work", "Start free"):
        assert control in page, f"story names a control the page lacks: {control!r}"
    # "See it work" is the nav item AND the hero button, so the page must carry it twice.
    assert page.count("See it work") >= 2, "the nav item and the hero button must both say 'See it work'"


def test_count_rag_symptoms_separates_failures_from_goaways() -> None:
    """t-0695/t-0698: two counts, two log strings. The failure marker is the
    gRPC symptom line 'details = "Too many pings"' - NOT '_InactiveRpcError'
    (that class name appears twice per failure). The 'Got goaway ...
    too_many_pings' line is the same throttle event as the 'Received a GOAWAY'
    line, so it must not be counted twice."""
    log = (
        "grpc._channel._InactiveRpcError: <_InactiveRpcError of RPC that terminated with:\n"
        "\tstatus = StatusCode.UNAVAILABLE\n"
        '\tdetails = "Too many pings"\n'
        '\tdebug_error_string = "UNAVAILABLE:Too many pings"\n'
        ">\n"
        "I1011 chttp2_transport.cc:1393] Got goaway [11] err=UNAVAILABLE:GOAWAY received; "
        "Debug Text: too_many_pings {http2_error:11}\n"
        "E1011 chttp2_transport.cc:1425] Received a GOAWAY with error code ENHANCE_YOUR_CALM "
        'and debug data equal to "too_many_pings"\n'
        "ordinary run output\n"
    )

    assert _load_uat_module().count_rag_symptoms(log) == (1, 1)


def test_count_rag_symptoms_ignores_an_unrelated_grpc_failure() -> None:
    """t-0698: an unrelated gRPC failure is also an _InactiveRpcError, so the
    old marker counted it. Only the 'Too many pings' symptom line counts."""
    log = (
        "grpc._channel._InactiveRpcError: <_InactiveRpcError of RPC that terminated with:\n"
        "\tstatus = StatusCode.DEADLINE_EXCEEDED\n"
        '\tdetails = "Deadline Exceeded"\n'
        '\tdebug_error_string = "DEADLINE_EXCEEDED:Deadline Exceeded"\n'
        ">\n"
    )

    assert _load_uat_module().count_rag_symptoms(log) == (0, 0)


def test_count_rag_symptoms_is_zero_on_a_clean_run() -> None:
    assert _load_uat_module().count_rag_symptoms("OVERALL: 37 passed, 2 failed\n") == (0, 0)


def test_the_uat_package_writes_the_verification_strength_file() -> None:
    """t-1663: without it, a UAT run can never show a selector reuse.

    The reuse report reads ``verification_strength.json`` from the package it runs. The UAT
    writer produced conftest.py, the test file, pages/ and the --save JSON, and not this
    file - so the report had no input and no run could exercise it. The write uses the
    pipeline writer's own builder, so there is one format rather than a second one.
    """
    source = UAT_MODULE_PATH.read_text(encoding="utf-8")
    assert "verification_strength.json" in source, "the UAT package no longer writes verification_strength.json"
    assert "PipelineArtifactWriter._build_verification_strength_dict" in source, (
        "the UAT writes its own shape instead of the pipeline writer's"
    )
