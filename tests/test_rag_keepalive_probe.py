"""t-1654: the RAG keepalive probe stays a measurement, not a story.

The probe is what settled the grpcio question on this machine, and it will be run again
whenever the pin is challenged. These checks keep it honest: it must delegate the counting
to the UAT's own counter (so a reader compares like with like), name both markers, run long
enough to be worth quoting, and write a result a reviewer can cite.

The counting logic itself is tested where it lives, in `tests/test_uat.py`.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROBE = REPO_ROOT / "scripts" / "rag_keepalive_probe.py"
UAT = REPO_ROOT / "scripts" / "uat.py"


def _source() -> str:
    assert PROBE.is_file(), "scripts/rag_keepalive_probe.py is missing"
    return PROBE.read_text(encoding="utf-8")


def test_the_probe_counts_with_the_uat_counter() -> None:
    """One counter for both tools, so a probe result and a UAT result are comparable."""
    source = _source()
    assert "import uat" in source, "the probe does not import the UAT module"
    assert "uat.count_rag_symptoms(" in source, "the probe does not use the UAT's counter"
    assert "count_rag_symptoms" in UAT.read_text(encoding="utf-8"), "the UAT lost its counter"


def test_the_probe_names_both_markers_it_reports() -> None:
    source = _source()
    assert "failed_operations_marker" in source, "the result does not carry the failed-operations count"
    assert "goaway_marker" in source, "the result does not carry the GOAWAY count"


def test_the_probe_records_the_versions_that_ran() -> None:
    """A count without its grpcio version is not evidence."""
    source = _source()
    for version in ("grpcio", "pymilvus", "milvus_lite"):
        assert f'"{version}"' in source, f"the result does not record {version}"


def test_the_default_run_is_ten_minutes() -> None:
    """Long enough for keepalive to act; the t-1654 measurement used ten minutes."""
    source = _source()
    assert "default=10.0" in source, "the default duration changed without the note being updated"


def test_the_probe_keeps_the_raw_stderr() -> None:
    """The counts must be checkable against the lines that produced them."""
    source = _source()
    assert "stderr_file" in source, "the result does not point at the captured stderr"
    assert "capture_stderr_to_file" in source, "the probe does not capture fd 2 the way the UAT does"
