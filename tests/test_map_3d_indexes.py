"""The 3D map indexes describe the repository, not somebody's working tree (t-1440).

``scripts/map_3d/generate_3d_map.py`` used to walk the filesystem, so whatever
happened to be in the working tree went into files that are committed and published:
1,102 of the 2,457 node paths existed only on the machine that ran it - 1,077 under
``exported_tests/``, 21 captured scrapes under ``scripts/eval/scraped_pages/`` and 4
private research notes under ``docs/private/``. The public map named internal notes,
and nobody else could reproduce the files.

Three invariants now hold, and this test is the one that fails if they stop holding:

1. every path in the indexes is a **tracked** path - so the generator's output
   depends only on the repository;
2. no path under a directory that must never be indexed appears, even if a file in
   it were tracked one day;
3. the committed pair carries **no line counts** (d-0234) - a number that moves on
   every edit made every merge conflict, so the counts live in a gitignored sidecar
   and the freshness check asks about the file list instead.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MAP_DIR = ROOT / "scripts" / "map_3d"
NODES = ROOT / "docs" / "nodes.csv"
LINKS = ROOT / "docs" / "links.csv"
MAP_JSON = ROOT / "scripts" / "3d_map_data.json"

#: Directories that are internal or captured, and must never reach a published map.
NEVER_INDEXED = ("docs/private/", "exported_tests/", "scripts/eval/scraped_pages/", "graphify-out/")


def _tracked() -> set[str]:
    result = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    return {name for name in result.stdout.decode("utf-8").split("\0") if name}


def _label(value: str) -> str:
    return value[2:] if value.startswith("./") else value


def _node_labels() -> list[str]:
    with NODES.open(encoding="utf-8", newline="") as handle:
        return [_label(row["label"]) for row in csv.DictReader(handle)]


def _link_rows() -> list[dict[str, str]]:
    with LINKS.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_the_index_matches_the_repository_exactly() -> None:
    """Both directions: nothing indexed that git lacks, nothing tracked that is missing.

    One direction (indexed must be tracked) let a stale index pass: a file added since
    the last regeneration was simply absent, and absence is not a broken reference
    (t-1446). The expectation is the generator's own selection, imported rather than
    re-implemented, so the two cannot drift.
    """
    sys.path.insert(0, str(MAP_DIR))
    from index_selection import select_indexed_files

    expected = {_label(label) for label in select_indexed_files(ROOT)}
    indexed = set(_node_labels())

    extra = sorted(indexed - expected)
    missing = sorted(expected - indexed)

    assert extra == [] and missing == [], (
        "the 3D map is out of date with the repository - regenerate it from a clean checkout. "
        f"indexed but not selectable ({len(extra)}): " + ", ".join(extra[:10]) + " | "
        f"selectable but not indexed ({len(missing)}): " + ", ".join(missing[:10])
    )


def test_every_link_endpoint_is_tracked() -> None:
    tracked = _tracked()
    dangling: list[str] = []
    for row in _link_rows():
        for column in ("source", "target"):
            label = _label(row[column])
            if label not in tracked:
                dangling.append(f"{row['source']} -> {row['target']}")
                break

    assert dangling == [], f"{len(dangling)} link(s) point at paths the repository does not have: " + "; ".join(
        dangling[:10]
    )


def test_no_internal_directory_reaches_the_map() -> None:
    """Private notes and captured data are not architecture, tracked or not."""
    offenders: list[str] = []
    for label in _node_labels():
        if label.startswith(NEVER_INDEXED):
            offenders.append(label)
    for row in _link_rows():
        for column in ("source", "target"):
            label = _label(row[column])
            if label.startswith(NEVER_INDEXED):
                offenders.append(label)

    assert offenders == [], f"{len(offenders)} internal path(s) in the published map: " + ", ".join(
        sorted(set(offenders))[:10]
    )


def test_the_json_and_the_csvs_agree() -> None:
    """Three files, one graph: a refresh that writes only some of them is a lie."""
    data = json.loads(MAP_JSON.read_text(encoding="utf-8"))
    labels = _node_labels()

    assert len(data["nodes"]) == len(labels), f"{len(data['nodes'])} JSON nodes vs {len(labels)} in nodes.csv"
    assert len(data["links"]) == len(_link_rows()), "the JSON and links.csv disagree on the link count"

    json_labels = {_label(node["label"]) for node in data["nodes"]}
    assert json_labels == set(labels), "the JSON and nodes.csv describe different files"


def test_the_index_records_no_line_counts() -> None:
    """The committed map is the file list, never numbers that move on every edit (d-0234).

    Three merges in one day conflicted on ``scripts/3d_map_data.json`` because every
    node carried a line count, and a line count changes whenever any file is edited.
    The counts live in a gitignored sidecar now; if one comes back into the committed
    pair, this fails before the next merge does.
    """
    with NODES.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == ["label", "group", "color"], (
            "docs/nodes.csv must hold label, group and color only - a size column makes every merge conflict"
        )
        rows = list(reader)

    with_size = [row["label"] for row in rows if "size" in row and row["size"]]
    assert with_size == [], f"{len(with_size)} node(s) carry a line count in nodes.csv: {with_size[:5]}"

    data = json.loads(MAP_JSON.read_text(encoding="utf-8"))
    sized = [node["label"] for node in data["nodes"] if "size" in node]
    assert sized == [], f"{len(sized)} node(s) carry a line count in 3d_map_data.json: {sized[:5]}"


def test_the_sizes_sidecar_is_not_tracked() -> None:
    """The counts exist for the viewer, not for git - that is the whole point."""
    result = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "scripts/3d_map_sizes.json"], cwd=ROOT, capture_output=True
    )
    assert result.returncode != 0, "scripts/3d_map_sizes.json is tracked - it holds numbers that move on every edit"


def test_a_changed_line_count_keeps_the_map_fresh() -> None:
    """An edit must not demand a regeneration - that was the whole cost (d-0234).

    The old check failed on any changed count, so a branch that touched one file
    needed a map rebuild before it could merge. This one asks about the file list, so
    a file that grows or shrinks keeps the map fresh.
    """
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
    """A new tracked file is invisible on the map until the generator runs."""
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


def _freshness_module() -> Any:
    """The pre-commit check, imported the way the hook runs it."""
    import importlib.util

    path = ROOT / "scripts" / "maintenance" / "check_map_freshness.py"
    spec = importlib.util.spec_from_file_location("check_map_freshness", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
