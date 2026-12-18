"""The 3D map indexes describe the repository, not somebody's working tree (t-1440).

``scripts/map_3d/generate_3d_map.py`` used to walk the filesystem, so whatever
happened to be in the working tree went into the generated map:
1,102 of the 2,457 node paths existed only on the machine that ran it - 1,077 under
``exported_tests/``, 21 captured scrapes under ``scripts/eval/scraped_pages/`` and 4
private research notes under ``docs/private/``. A shared map named internal notes,
and nobody else could reproduce the files.

The generated outputs are local and gitignored now (owner, 2026-12-18, d-0234),
rebuilt on demand with ``--output-dir`` into a temporary directory. Three invariants
still hold for any future publish, and this test is the one that fails if they stop
holding:

1. every path in the indexes is a **tracked** path - so the generated output
   depends only on the repository;
2. no path under a directory that must never be indexed appears, even if a file in
   it were tracked one day;
3. the generated index carries **no line counts** (d-0234) - a number that moves on
   every edit made every merge conflict; counts stay in the separate sidecar.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAP_DIR = ROOT / "scripts" / "map_3d"
GENERATOR = MAP_DIR / "generate_3d_map.py"
AUDIT = MAP_DIR / "audit_3d_map.py"
OUTPUT_NAMES = {
    "nodes": "nodes.csv",
    "links": "links.csv",
    "json": "3d_map_data.json",
    "sizes": "3d_map_sizes.json",
}
TRACKED_OUTPUTS = (
    "docs/nodes.csv",
    "docs/links.csv",
    "scripts/3d_map_data.json",
    "scripts/3d_map_sizes.json",
)

#: Directories that are internal or captured, and must never reach a published map.
NEVER_INDEXED = ("docs/private/", "exported_tests/", "scripts/eval/scraped_pages/", "graphify-out/")


@pytest.fixture(scope="module")
def generated_map(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Run the real generator once into a temp output dir (the new on-demand layout)."""
    out = tmp_path_factory.mktemp("map3d")
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--output-dir", str(out)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, f"generator failed:\n{result.stdout}\n{result.stderr}"
    paths = {key: out / name for key, name in OUTPUT_NAMES.items()}
    for key, path in paths.items():
        assert path.is_file(), f"generator did not write {key}: {path}\n{result.stdout}"
    return paths


def _tracked() -> set[str]:
    result = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    return {name for name in result.stdout.decode("utf-8").split("\0") if name}


def _label(value: str) -> str:
    return value[2:] if value.startswith("./") else value


def _node_labels(nodes_path: Path) -> list[str]:
    with nodes_path.open(encoding="utf-8", newline="") as handle:
        return [_label(row["label"]) for row in csv.DictReader(handle)]


def _link_rows(links_path: Path) -> list[dict[str, str]]:
    with links_path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_the_index_matches_the_repository_exactly(generated_map: dict[str, Path]) -> None:
    """Both directions: nothing indexed that git lacks, nothing tracked that is missing.

    The expectation is the generator's own selection, imported rather than
    re-implemented, so the two cannot drift.
    """
    sys.path.insert(0, str(MAP_DIR))
    from index_selection import select_indexed_files

    expected = {_label(label) for label in select_indexed_files(ROOT)}
    indexed = set(_node_labels(generated_map["nodes"]))

    extra = sorted(indexed - expected)
    missing = sorted(expected - indexed)

    assert extra == [] and missing == [], (
        "the freshly generated 3D map disagrees with the repository file list. "
        f"indexed but not selectable ({len(extra)}): " + ", ".join(extra[:10]) + " | "
        f"selectable but not indexed ({len(missing)}): " + ", ".join(missing[:10])
    )


def test_every_link_endpoint_is_tracked(generated_map: dict[str, Path]) -> None:
    tracked = _tracked()
    dangling: list[str] = []
    for row in _link_rows(generated_map["links"]):
        for column in ("source", "target"):
            label = _label(row[column])
            if label not in tracked:
                dangling.append(f"{row['source']} -> {row['target']}")
                break

    assert dangling == [], f"{len(dangling)} link(s) point at paths the repository does not have: " + "; ".join(
        dangling[:10]
    )


def test_no_internal_directory_reaches_the_map(generated_map: dict[str, Path]) -> None:
    """Private notes and captured data are not architecture, tracked or not."""
    offenders: list[str] = []
    for label in _node_labels(generated_map["nodes"]):
        if label.startswith(NEVER_INDEXED):
            offenders.append(label)
    for row in _link_rows(generated_map["links"]):
        for column in ("source", "target"):
            label = _label(row[column])
            if label.startswith(NEVER_INDEXED):
                offenders.append(label)

    assert offenders == [], f"{len(offenders)} internal path(s) in the generated map: " + ", ".join(
        sorted(set(offenders))[:10]
    )


def test_the_json_and_the_csvs_agree(generated_map: dict[str, Path]) -> None:
    """Three files, one graph: a refresh that writes only some of them is a lie."""
    data = json.loads(generated_map["json"].read_text(encoding="utf-8"))
    labels = _node_labels(generated_map["nodes"])

    assert len(data["nodes"]) == len(labels), f"{len(data['nodes'])} JSON nodes vs {len(labels)} in nodes.csv"
    assert len(data["links"]) == len(_link_rows(generated_map["links"])), (
        "the JSON and links.csv disagree on the link count"
    )

    json_labels = {_label(node["label"]) for node in data["nodes"]}
    assert json_labels == set(labels), "the JSON and nodes.csv describe different files"


def test_the_index_records_no_line_counts(generated_map: dict[str, Path]) -> None:
    """The map is the file list, never numbers that move on every edit (d-0234)."""
    with generated_map["nodes"].open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == ["label", "group", "color"], (
            "nodes.csv must hold label, group and color only - a size column makes every merge conflict"
        )
        rows = list(reader)

    with_size = [row["label"] for row in rows if "size" in row and row["size"]]
    assert with_size == [], f"{len(with_size)} node(s) carry a line count in nodes.csv: {with_size[:5]}"

    data = json.loads(generated_map["json"].read_text(encoding="utf-8"))
    sized = [node["label"] for node in data["nodes"] if "size" in node]
    assert sized == [], f"{len(sized)} node(s) carry a line count in 3d_map_data.json: {sized[:5]}"

    sizes = json.loads(generated_map["sizes"].read_text(encoding="utf-8"))
    assert len(sizes["sizes"]) == len(rows), "the local sidecar must cover every generated node"
    assert all(isinstance(value, int) for value in sizes["sizes"].values())


def test_the_generated_map_outputs_are_not_tracked() -> None:
    """Owner decision 2026-12-18 (d-0234): the map is a local aid, never git data."""
    result = subprocess.run(["git", "ls-files", "--", *TRACKED_OUTPUTS], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0
    assert result.stdout.strip() == "", f"generated map output(s) are tracked: {result.stdout.splitlines()}"

    for path in TRACKED_OUTPUTS:
        ignored = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
        assert ignored.returncode == 0, f"{path} is not gitignored"


def test_a_changed_line_count_keeps_the_map_fresh() -> None:
    """An edit must not demand a regeneration - that was the whole cost (d-0234)."""
    check = _freshness_module()

    tmp = Path(tempfile.mkdtemp())
    nodes = tmp / "nodes.csv"
    nodes.write_text("label,group,color\n./src/a.py,Other,#AEB6BF\n", encoding="utf-8")
    (tmp / "src").mkdir()
    (tmp / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")

    assert check.check(nodes, ["./src/a.py"])[0] is True

    # Grown from one line to fifty: same path, same answer.
    (tmp / "src" / "a.py").write_text("x = 1\n" * 50, encoding="utf-8")

    ok, message = check.check(nodes, ["./src/a.py"])

    assert ok is True, message


def test_an_added_file_fails_until_the_map_is_regenerated() -> None:
    """A new tracked file is invisible on the local map until the generator runs."""
    check = _freshness_module()

    tmp = Path(tempfile.mkdtemp())
    nodes = tmp / "nodes.csv"
    nodes.write_text("label,group,color\n./src/a.py,Other,#AEB6BF\n", encoding="utf-8")

    ok, message = check.check(nodes, ["./src/a.py", "./src/b.py"])

    assert ok is False
    assert "src/b.py" in message
    assert "not in the map" in message
    assert "generate_3d_map.py" in message, "the failure must say what fixes it"


def test_a_deleted_file_fails_until_the_map_is_regenerated() -> None:
    """A path the repository no longer has must leave the map; absence is not a pass."""
    check = _freshness_module()

    tmp = Path(tempfile.mkdtemp())
    nodes = tmp / "nodes.csv"
    nodes.write_text("label,group,color\n./src/a.py,Other,#AEB6BF\n./src/gone.py,Other,#AEB6BF\n", encoding="utf-8")

    ok, message = check.check(nodes, ["./src/a.py"])

    assert ok is False
    assert "src/gone.py" in message
    assert "no longer exist" in message


def test_the_freshness_check_passes_after_a_fresh_local_generation(generated_map: dict[str, Path]) -> None:
    check = _freshness_module()
    sys.path.insert(0, str(MAP_DIR))
    from index_selection import select_indexed_files

    ok, message = check.check(generated_map["nodes"], select_indexed_files(ROOT))

    assert ok is True, message


def test_check_map_freshness_passes_when_no_local_map_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    check = _freshness_module()
    monkeypatch.setattr(check, "NODES", tmp_path / "missing-nodes.csv")
    monkeypatch.setattr(check, "tracked_outputs", lambda: [])

    assert check.main() == 0
    out = capsys.readouterr().out
    assert "not committed" in out
    assert "generate_3d_map.py" in out


def test_check_map_freshness_refuses_tracked_map_outputs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    check = _freshness_module()
    monkeypatch.setattr(check, "tracked_outputs", lambda: ["docs/nodes.csv"])

    assert check.main() == 1
    out = capsys.readouterr().out
    assert "must not be tracked" in out
    assert "git rm --cached" in out


def test_the_audit_script_reads_a_generated_output_dir(generated_map: dict[str, Path]) -> None:
    result = subprocess.run(
        [sys.executable, str(AUDIT), "--output-dir", str(generated_map["nodes"].parent)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "3D MAP ARCHITECTURAL AUDIT" in result.stdout
    assert "Total nodes:" in result.stdout


def _freshness_module() -> Any:
    """The pre-commit check, imported the way the hook runs it."""
    path = ROOT / "scripts" / "maintenance" / "check_map_freshness.py"
    spec = importlib.util.spec_from_file_location("check_map_freshness", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
