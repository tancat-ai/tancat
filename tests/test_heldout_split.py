"""The gate must not be scored on answers it was handed (j-0244, d-0060).

The bundled RAG seed is built from the same ``eval-*.json`` ``expected_locator``
fields the gate scores, so a with-pack score can be recall rather than
resolution. The fix has two halves, and this module guards both:

1. the seed honours an exclusion, so three whole story files are never seeded;
2. the eval scores only those held-out stories when asked, so the figure it
   prints is computed from stories the pack never contained.

It also guards the record: a number written without its mode and its seed
configuration is the bug (a bare ``78.8%`` cannot say whether the tool was
given the answers), so ``scripts/eval/gate_record.py`` refuses to build a
figure without both labels, and the committed record is validated against it.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DATASET_DIR = _REPO_ROOT / "scripts" / "eval" / "dataset"
_EVAL_DIR = _REPO_ROOT / "scripts" / "eval"
if str(_EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(_EVAL_DIR))

# Imported the same way the other eval tests do (`eval_resolver`, not
# `scripts.eval.eval_resolver`): a second import path makes mypy see one source
# file under two module names and refuse to check either.
import eval_resolver  # noqa: E402
import gate_record  # noqa: E402
from eval_resolver import (  # noqa: E402
    _load_golden_placeholders,
    heldout_story_ids,
    run_resolver_eval,
    select_story_placeholders,
)
from heldout_split import DEFAULT_SPLIT, describe_split, site_groups, split_files  # noqa: E402

from src.rag_bundled import (  # noqa: E402
    build_bundled_patterns,
    ensure_bundled_seeded,
    golden_site_hash,
    load_golden_patterns,
)
from src.rag_store import GoldenPattern  # noqa: E402

_EXPECTED_HELDOUT_IDS = ("eval-007", "eval-008", "eval-010")


def _keys_from_files(files: tuple[str, ...]) -> list[tuple[str, str, str]]:
    """Every (action, description, expected_locator) in the named dataset files.

    A list, not a set: the same golden tuple can legitimately appear in two
    stories, and the point of these tests is the exact multiset the exclusion
    removes.
    """
    out: list[tuple[str, str, str]] = []
    for name in files:
        data = json.loads((_DATASET_DIR / name).read_text(encoding="utf-8"))
        for criterion in data.get("golden_resolutions", []):
            for ph in criterion.get("placeholders", []):
                out.append((ph.get("action", ""), ph.get("description", ""), ph.get("expected_locator", "")))
    return out


def _keys(patterns: Sequence[GoldenPattern]) -> list[tuple[str, str, str]]:
    return [(p.action, p.description, p.expected_locator) for p in patterns]


class TestSeedHonoursTheExclusion:
    """Held-out story files contribute no golden patterns."""

    def test_the_split_is_three_whole_files_that_carry_scored_placeholders(self) -> None:
        """The held-out list names whole dataset files, each with scored keys."""
        assert DEFAULT_SPLIT == (
            "eval-007_banking_mock.json",
            "eval-008_goto_navigation.json",
            "eval-010_ambiguous_mock.json",
        )
        for name in DEFAULT_SPLIT:
            assert (_DATASET_DIR / name).is_file(), name
            assert _keys_from_files((name,)), f"{name} carries no scored placeholders - substitute the next file"

    def test_excluded_files_contribute_no_patterns(self) -> None:
        all_patterns = load_golden_patterns(_DATASET_DIR)
        kept = load_golden_patterns(_DATASET_DIR, exclude=DEFAULT_SPLIT)

        assert len(all_patterns) == 114  # t-1185: eval-005 gained the date-of-birth golden
        assert len(kept) == 84
        # The exact multiset that left the seed is the three held-out files' own
        # keys - no more, no less. Nothing else was removed, nothing stayed.
        dropped = Counter(_keys(all_patterns)) - Counter(_keys(kept))
        assert dropped == Counter(_keys_from_files(DEFAULT_SPLIT)), (
            "the seed did not drop exactly the held-out files' goldens - the gate can see its own answers"
        )

    def test_exclusion_accepts_a_stem_or_a_file_name(self) -> None:
        by_name = load_golden_patterns(_DATASET_DIR, exclude=DEFAULT_SPLIT)
        by_stem = load_golden_patterns(_DATASET_DIR, exclude=tuple(Path(n).stem for n in DEFAULT_SPLIT))
        assert _keys(by_name) == _keys(by_stem)

    def test_no_exclusion_is_the_shipped_pack(self) -> None:
        """The product path is unchanged: the default seed is the full pack."""
        assert len(build_bundled_patterns()) == 114  # t-1185: 113 + eval-005 date of birth
        assert len(build_bundled_patterns(exclude=DEFAULT_SPLIT)) == 84

    def test_seeding_threads_the_exclusion_to_the_store(self, tmp_path: Path) -> None:
        store = MagicMock()
        store.is_empty = True
        store.add_patterns.return_value = 84
        store.add_docs.return_value = (0, 0)

        result = ensure_bundled_seeded(
            store=store,
            marker_path=tmp_path / ".rag_bundled_seeded.json",
            exclude=DEFAULT_SPLIT,
        )

        assert result["status"] == "seeded"
        seeded = store.add_patterns.call_args.args[0]
        assert len(seeded) == 84  # t-1185: eval-005's date-of-birth golden stays seeded
        dropped = Counter(_keys(load_golden_patterns(_DATASET_DIR))) - Counter(_keys(seeded))
        assert dropped == Counter(_keys_from_files(DEFAULT_SPLIT))


class TestHeldoutScoreIsComputedFromHeldoutStoriesOnly:
    """The held-out figure comes from the held-out stories and nothing else."""

    def test_selection_keeps_only_the_heldout_stories(self) -> None:
        everything = _load_golden_placeholders()
        assert len(everything) == 114  # t-1185: eval-005 gained the date-of-birth golden

        heldout = select_story_placeholders(everything, _EXPECTED_HELDOUT_IDS)

        assert len(heldout) == 30
        assert {ph["story_id"] for ph in heldout} == set(_EXPECTED_HELDOUT_IDS)

    def test_the_heldout_placeholders_are_the_ones_that_were_not_seeded(self) -> None:
        """The two halves line up: what is scored held-out is what is not seeded.

        A tuple can legitimately appear in a held-out file and in a seeded one,
        so this compares key sets and counts, not raw membership.
        """
        everything = _load_golden_placeholders()
        heldout = select_story_placeholders(everything, _EXPECTED_HELDOUT_IDS)
        heldout_keys = {(ph["action"], ph["description"], ph["expected_locator"]) for ph in heldout}
        dropped = Counter(_keys(load_golden_patterns(_DATASET_DIR))) - Counter(
            _keys(load_golden_patterns(_DATASET_DIR, exclude=DEFAULT_SPLIT))
        )

        assert len(heldout) == 30
        assert sum(dropped.values()) == 30
        assert not (heldout_keys - set(dropped)), "a scored held-out golden was seeded"

    @pytest.mark.asyncio
    async def test_the_scored_run_counts_only_the_heldout_split(self) -> None:
        pages = eval_resolver.load_scraped_pages()
        if not pages:
            pytest.skip("frozen scraped_pages/ dumps not present (gitignored)")

        summary = await run_resolver_eval(pages, rag_retriever=None, stories=_EXPECTED_HELDOUT_IDS)

        assert summary["total_placeholders"] == 30
        assert set(summary["per_story"]) == set(_EXPECTED_HELDOUT_IDS)
        assert "banking_mock" in summary["per_site"]
        assert "saucedemo" not in summary["per_site"]


class TestRecordedFigureNeedsItsLabels:
    """A number without its mode, seed and split cannot be written."""

    _SPLIT = "held-out: eval-007, eval-008, eval-010 (30 of the dataset placeholders)"

    def test_a_figure_without_a_mode_is_refused(self) -> None:
        with pytest.raises(ValueError, match="mode"):
            gate_record.make_figure(correct=28, total=30, mode="", seed="full pack", split=self._SPLIT)

    def test_a_figure_without_a_seed_configuration_is_refused(self) -> None:
        with pytest.raises(ValueError, match="seed"):
            gate_record.make_figure(correct=28, total=30, mode="static resolver-only", seed="  ", split=self._SPLIT)

    def test_a_labeled_figure_carries_all_three_labels_and_the_number(self) -> None:
        figure = gate_record.make_figure(
            correct=28,
            total=30,
            mode="static resolver-only (no model)",
            seed="bundled pack minus the 3 held-out story files (83 patterns)",
            split=self._SPLIT,
        )
        assert figure["gate1_correct"] == 28
        assert figure["gate1_total"] == 30
        assert figure["gate1_accuracy_pct"] == 93.3
        assert "mode:" in figure["label"] and "seed:" in figure["label"] and "split:" in figure["label"]

    def test_the_committed_record_is_fully_labelled(self) -> None:
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))

        assert gate_record.validate_record(payload) == []
        # The four measured cells, each with its mode and its seed configuration.
        assert set(payload["static_leg_2026_10_30"]["cells"]) == {
            "heldout_with_pack",
            "heldout_without_pack",
            "full_113_with_pack",
            "full_113_without_pack",
        }
        # The 89/113 full-mode record is kept, one level down, not deleted.
        assert payload["previous"]["gate1_correct"] == 89
        assert payload["previous"]["gate1_total"] == 113


class TestRotation:
    """Which story files are held back can rotate, deterministically (j-0244 step 2).

    The owner's decision (2026-10-31): the split is a measurement, not the
    target's home - the 90% gate-1 target is read against the full 113 in full
    ``--regenerate`` mode. The split still rotates so the sample grows instead of
    the same 30 placeholders being scored forever. The default stays the fixed
    three so the recorded 2026-10-30 figure keeps reproducing itself.
    """

    def test_the_default_split_is_still_the_three_fixed_files(self) -> None:
        """No selector: eval-007/008/010, exactly as the recorded figure used."""
        assert split_files(_DATASET_DIR) == DEFAULT_SPLIT
        assert split_files(_DATASET_DIR, "default") == DEFAULT_SPLIT
        default = describe_split(_DATASET_DIR, DEFAULT_SPLIT)
        assert default["stories"] == ["eval-007", "eval-008", "eval-010"]
        assert default["placeholders"] == 30

    def test_rotation_is_stable_for_one_seed(self) -> None:
        """Two runs with the same seed pick the same split - same day or not."""
        first = split_files(_DATASET_DIR, "seed:42")
        second = split_files(_DATASET_DIR, "seed:42")
        assert first == second
        # Three whole site groups: three files, or four when the banking pair lands.
        assert len(first) in (3, 4)
        assert len(set(first)) == len(first)

    def test_rotation_differs_for_another_seed(self) -> None:
        assert split_files(_DATASET_DIR, "seed:42") != split_files(_DATASET_DIR, "seed:7")

    def test_rotation_by_date_is_stable_within_a_day_and_moves_between_days(self) -> None:
        assert split_files(_DATASET_DIR, "date:2026-10-30") == split_files(_DATASET_DIR, "date:2026-10-30")
        assert split_files(_DATASET_DIR, "date") == split_files(_DATASET_DIR, "date")
        assert split_files(_DATASET_DIR, "date:2026-10-30") != split_files(_DATASET_DIR, "date:2026-10-31")

    def test_a_rotated_split_is_three_whole_groups_that_carry_scored_keys(self) -> None:
        for selector in ("seed:1", "seed:2", "seed:3", "date:2026-11-01"):
            files = split_files(_DATASET_DIR, selector)
            assert len(files) in (3, 4), selector
            assert len({_site_hash_of(_DATASET_DIR, n) for n in files}) == 3, selector
            for name in files:
                assert (_DATASET_DIR / name).is_file(), (selector, name)
                assert _keys_from_files((name,)), (selector, name)

    def test_an_explicit_list_is_allowed(self) -> None:
        wanted = (
            "eval-001_saucedemo_login_checkout.json",
            "eval-005_lv_insurance_quote.json",
            "eval-006_ecommerce_mock.json",
        )
        assert split_files(_DATASET_DIR, ",".join(wanted)) == wanted
        assert split_files(_DATASET_DIR, ", ".join(wanted)) == wanted
        described = describe_split(_DATASET_DIR, wanted)
        assert described["stories"] == ["eval-001", "eval-005", "eval-006"]
        assert described["placeholders"] == 20 + 25 + 16  # t-1185: eval-005 is 25 now

    def test_a_bad_explicit_list_is_refused_not_silently_trimmed(self) -> None:
        with pytest.raises(ValueError, match="not a dataset file"):
            split_files(_DATASET_DIR, "eval-999_nope.json")
        with pytest.raises(ValueError, match="share"):
            # eval-007 held out, its banking sibling left seeded.
            split_files(_DATASET_DIR, "eval-007_banking_mock.json,eval-005_lv_insurance_quote.json")
        with pytest.raises(ValueError, match="seed:|date:"):
            split_files(_DATASET_DIR, "42")
        # Any set of WHOLE groups is a legal explicit split, whatever its size.
        two = split_files(_DATASET_DIR, "eval-001_saucedemo_login_checkout.json,eval-005_lv_insurance_quote.json")
        assert two == ("eval-001_saucedemo_login_checkout.json", "eval-005_lv_insurance_quote.json")

    def test_the_flag_reaches_the_scorer_and_the_printed_label(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """--heldout-split scores the same split it prints (plumbing, no model, no RAG)."""
        import asyncio

        from eval_resolver import heldout_story_ids

        seen: dict[str, tuple[str, ...]] = {}

        monkeypatch.setattr(eval_resolver, "load_scraped_pages", lambda: {"u": [{"selector": "#x"}]})
        monkeypatch.setattr(eval_resolver, "isolate_eval_store", lambda *a, **k: None)
        monkeypatch.setattr(eval_resolver, "rag_enabled_for_eval", lambda: False)
        monkeypatch.setattr(eval_resolver, "HELDOUT_STORE_ROOT", tmp_path / "heldout_store")

        async def _fake_run(
            _pages: object, _rag: object = None, *, stories: Sequence[str] | None = None
        ) -> dict[str, object]:
            seen["stories"] = tuple(stories or ())
            return {"total_placeholders": 0, "correct": 0, "accuracy_pct": 0.0, "per_site": {}, "per_story": {}}

        monkeypatch.setattr(eval_resolver, "run_resolver_eval", _fake_run)

        assert asyncio.run(eval_resolver._cmd_static(split_selector="seed:42")) == 0

        chosen = split_files(_DATASET_DIR, "seed:42")
        expected = describe_split(_DATASET_DIR, chosen)
        assert seen["stories"] == heldout_story_ids(list(chosen))
        assert f"[SPLIT: {expected['label']}]" in capsys.readouterr().out

    def test_the_split_names_itself_in_one_line(self) -> None:
        described = describe_split(_DATASET_DIR, DEFAULT_SPLIT)
        assert described["label"] == "held-out: eval-007, eval-008, eval-010 (30 of 114 placeholders)"
        assert described["key"] == "eval-007|eval-008|eval-010"


class TestSplitIsRecordedOnEveryFigure:
    """No figure without its split, and two splits are never read as comparable."""

    def test_a_figure_without_a_split_is_refused(self) -> None:
        with pytest.raises(ValueError, match="split"):
            gate_record.make_figure(correct=12, total=30, mode="static resolver-only", seed="full pack", split="")

    def test_a_figure_carries_its_split_in_the_label(self) -> None:
        figure = gate_record.make_figure(
            correct=12,
            total=30,
            mode="static resolver-only",
            seed="pack minus the 3 held-out files",
            split="held-out: eval-007, eval-008, eval-010 (30 of the dataset placeholders)",
            split_key="eval-007|eval-008|eval-010",
            split_kind="heldout",
        )
        assert "split:" in figure["label"]
        assert figure["split_kind"] == "heldout"

    def test_two_different_splits_are_marked_not_comparable(self) -> None:
        a = gate_record.make_figure(
            correct=12,
            total=30,
            mode="static resolver-only",
            seed="pack minus the held-out files",
            split="held-out: eval-007, eval-008, eval-010 (30 of the dataset placeholders)",
            split_key="eval-007|eval-008|eval-010",
            split_kind="heldout",
        )
        b = gate_record.make_figure(
            correct=20,
            total=50,
            mode="static resolver-only",
            seed="pack minus the held-out files",
            split="held-out: eval-001, eval-005, eval-006 (60 of the dataset placeholders)",
            split_key="eval-001|eval-005|eval-006",
            split_kind="heldout",
        )

        verdict = gate_record.compare_figures(a, b)

        assert verdict["comparable"] is False
        assert "not comparable" in verdict["why"]
        assert "eval-007" in verdict["why"] and "eval-001" in verdict["why"]

    def test_the_same_split_in_the_same_mode_is_comparable(self) -> None:
        shared: dict[str, Any] = {
            "total": 30,
            "mode": "static resolver-only",
            "split": "held-out: eval-007, eval-008, eval-010 (30 of the dataset placeholders)",
            "split_key": "eval-007|eval-008|eval-010",
            "split_kind": "heldout",
        }
        with_pack = gate_record.make_figure(correct=12, seed="pack minus the held-out files", **shared)
        without_pack = gate_record.make_figure(correct=12, seed="none (RAG_ENABLED=0)", **shared)

        verdict = gate_record.compare_figures(with_pack, without_pack)

        assert verdict["comparable"] is True

    def test_every_committed_figure_names_its_split(self) -> None:
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))

        assert gate_record.validate_record(payload) == []
        assert payload["split"] and "eval-007" in payload["split"]
        assert payload["split_placeholders"] == 30
        for name, cell in payload["static_leg_2026_10_30"]["cells"].items():
            assert cell["split"], name
            assert cell["split_key"], name
            assert cell["comparability"], name
            assert isinstance(cell["comparable_with"], list), name
            if cell["split_kind"] == "heldout":
                # Rotation cannot weaken the sample quietly: the per-file
                # breakdown sits beside the number.
                assert cell["per_file"], name

    def test_the_target_is_read_against_the_full_dataset_in_full_mode(self) -> None:
        """The target's home is the full dataset in model mode, and it says so (t-1147, t-1195).

        j-0244 pointed the target at the held-out split on a brief's own authority.
        The owner has said otherwise (2026-10-31, his words: "i think it should
        stay on the harder gate which is the 113"), and on 2026-11-02 he settled
        the count: "follow the data set". So this test pins the home and the mode
        together - a target line that names only one of them is the bug, because
        the static cell (48/113) and the model cell (102/113) are different
        numbers and must not be read as one - and the count is read from the
        dataset, never hard-coded.
        """
        import gate_record

        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))
        targets = payload["targets"]
        count = gate_record.dataset_placeholder_count(_DATASET_DIR)
        assert count > 0

        home = str(targets["gate1_read_against"])
        assert str(count) in home, f"the target's home must name the dataset's {count} placeholders"
        assert "held-out" not in home, "the held-out split is a measurement, not the target's home"
        # Both facts in one line: the split AND the mode that produces the figure.
        assert "--regenerate" in home and "model" in home, (
            "the target line must name its mode too - 48/113 static and 102/113 "
            "full-mode are different numbers and must not be read as one"
        )

        note = str(targets["gate1_target_note"])
        assert str(count) in note
        assert "--regenerate" in note
        assert "48/113" in note, "the static full-113 cell must be named as the other mode, not the target"

    def test_a_recorded_met_verdict_must_name_a_cell_that_exists(self) -> None:
        """A MET verdict has to rest on a cell in the record, and on that cell's numbers.

        t-1148/d-0083: 58a2581 published "102/113 (90.3%) ... target MET" while
        nothing in the tracked tree carried 102/113 - a real number with no cell,
        which is the exact bug the day was about. A verdict may say MET only when
        it names the cell it rests on, that cell exists, and the score it quotes is
        the cell's own score. A number with no evidence is a claim, not a reading.
        """
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))
        verdict = str(payload.get("verdict") or "")

        if "target MET" not in verdict:
            pytest.skip("no MET verdict recorded - nothing to pin")

        named = re.findall(r"\b([A-Za-z0-9_]+\.cells\.[A-Za-z0-9_]+)\b", verdict)
        assert named, (
            "a MET verdict must name the cell it rests on (e.g. "
            "'full_mode_2026_10_31.cells.rag_on_bundled') - a number with no cell is not a reading"
        )

        quoted = re.search(r"(\d+)/(\d+)\s*\((\d+(?:\.\d+)?)%\)", verdict)
        assert quoted, "a MET verdict must quote the score it rests on"
        want_correct, want_total = int(quoted.group(1)), int(quoted.group(2))

        for dotted in named:
            node: Any = payload
            for part in dotted.split("."):
                assert isinstance(node, dict) and part in node, (
                    f"the MET verdict names {dotted!r}, which is not in the record"
                )
                node = node[part]
            assert isinstance(node, dict), f"{dotted!r} is not a cell"
            assert node.get("gate1_correct") == want_correct and node.get("gate1_total") == want_total, (
                f"the MET verdict quotes {want_correct}/{want_total} but "
                f"{dotted!r} records {node.get('gate1_correct')}/{node.get('gate1_total')}"
            )
            assert node.get("split_kind") == "full", f"{dotted!r} must be the full-113 cell, not a held-out one"

    def test_the_full_mode_cell_block_obeys_the_record_rule(self) -> None:
        """The 2026-10-31 full-mode block validates like the static one (t-1149)."""
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))

        block = payload.get("full_mode_2026_10_31")
        if block is None:
            pytest.skip("no full-mode block recorded yet")

        assert gate_record.validate_record(payload, cells_key="full_mode_2026_10_31") == []
        # Four legs, and the two that are the same configuration agree exactly.
        cells = block["cells"]
        assert set(cells) == {"rag_on_bundled", "rag_off_bundled", "rag_on_empty", "rag_off_empty"}
        assert (cells["rag_off_bundled"]["gate1_correct"], cells["rag_off_bundled"]["gate2_false_greens"]) == (
            cells["rag_off_empty"]["gate1_correct"],
            cells["rag_off_empty"]["gate2_false_greens"],
        )
        for name, cell in cells.items():
            assert cell["split_kind"] == "full", name
            assert cell["commit"] == "f538d4bb4d7626e1ed5ddff04df17eb1b0bc8dbd", name
            assert cell["server"]["ctx_size"] == 262144, name
            assert cell["server"]["flash_attn"] == "on", name
            assert cell["server"]["thinking"] == "off", name
            assert cell["server"]["temp"] == 0.0, name
            assert "eval-005" in str(cell["note"]), f"{name}: the eval-005 caveat must be stated"
            # d-0087: one run carries one ctx number, pinned to the captured manifests.
            assert "262144 is settled" in str(cell["note"]), (
                f"{name}: the ctx value must be pinned to the captured manifests, not left to the handover"
            )

    def test_the_qwen4_moe_block_obeys_the_record_rule(self) -> None:
        """The 2026-12-08 Qwen4 MoE block validates, and its settings travel with the number.

        Owner's decision, 2026-12-08: record the leg on condition that the settings travel with
        the number, because he intends to change the BIOS memory split and re-run with the 20B
        n-gram table in VRAM. So this pins the settings that made the leg what it was, the crash
        that keeps graph replay off, the reason the table is on the host, and the statement that a
        re-run under a new split is a different cell rather than a correction of this one.
        """
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))

        block = payload.get("full_mode_2026_12_08_qwen4")
        assert block is not None, "the 2026-12-08 Qwen4 MoE leg is not recorded as a cell"
        assert gate_record.validate_record(payload, cells_key="full_mode_2026_12_08_qwen4") == []

        cells = block["cells"]
        assert set(cells) == {"rag_on_bundled", "rag_off_bundled"}
        on, off = cells["rag_on_bundled"], cells["rag_off_bundled"]
        assert (on["gate1_correct"], on["gate1_total"], on["gate2_false_greens"]) == (96, 114, 4)
        assert (off["gate1_correct"], off["gate1_total"], off["gate2_false_greens"]) == (95, 114, 5)

        for name, cell in cells.items():
            assert cell["split_kind"] == "full", name
            assert cell["split_key"] == "all-114", name
            server = cell["server"]
            assert server["ctx_size"] == 131072, name
            assert server["cache_type_k"] == "q8_0" and server["cache_type_v"] == "q8_0", name
            assert server["flash_attn"] == "on", name
            assert server["spec_type"] == "draft-mtp", name
            assert (server["spec_draft_n_max"], server["spec_draft_p_min"]) == (5, 0.75), name
            assert server["graphs_disabled"] is True, name
            assert "GGML_CUDA_DISABLE_GRAPHS=1" in str(server["graphs_env"]), name
            assert "per_layer_token_embd.weight=CPU" in str(server["override_tensor"]), name
            assert "eval-005" in str(cell["note"]), f"{name}: the eval-005 caveat must be stated"

        # The companion must not be readable as the product's RAG-off switch.
        assert "degrading to no patterns" in str(off["note"])
        assert "NOT a deliberate RAG_ENABLED=0 leg" in str(off["note"])

        # The crash that keeps graph replay off, the reason the table is on the host, and what the
        # number may not be read against must all be findable from the record itself.
        assert "0xC0000005" in str(on["note"]) and "hipGraphLaunch" in str(on["note"])
        assert "36.24 GB" in str(on["note"])
        assert "not a clean control" in str(on["note"]).lower()
        assert "different cell" in str(on["note"]).lower()

    def test_the_record_says_what_the_gate_is_and_what_the_30_is_for(self) -> None:
        """The 113 in full mode is the only gate; the 30 is a regression / pre-launch check.

        Owner's decision, 2026-11-01, his words: "i don't really understand the second gate
        yes so just regression for now but we should look at it as a pre launch check". A
        reader who finds only "the target reads on the full 113" can still think the 30 is a
        gate that fails at 40%, or that the static 48/113 cell is a target. This pins both
        statements - in the record and in the README - so a later edit cannot quietly drop
        either one.
        """
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))
        targets = payload["targets"]

        gate = str(targets.get("gate1_gate_cadence") or "").lower()
        assert gate, (
            "the record must state that the full 113 in full mode is the only gate "
            "(targets.gate1_gate_cadence) - without it a reader can still read the 30 as a gate"
        )
        count = __import__("gate_record").dataset_placeholder_count(_DATASET_DIR)
        assert str(count) in gate, f"the gate statement must name the dataset's {count} placeholders"
        assert "--regenerate" in gate, "the gate statement must name its mode"
        assert "only gate" in gate, "the 113 in full mode is the ONLY gate"
        assert "milestone" in gate and "release" in gate, "the gate runs at milestones and at release"

        floor = str(targets.get("heldout_split_role") or "").lower()
        assert floor, (
            "the record must state what the held-out 30 is for "
            "(targets.heldout_split_role) - without it a 40% reading looks like a failed threshold"
        )
        assert "not a gate" in floor, "the held-out 30 must be stated as NOT a gate"
        assert "regression" in floor
        assert "every change" in floor, "the regression check runs on every change"
        assert "resolver only" in floor, "the regression check is resolver only"
        assert "no model" in floor and "no gpu" in floor, "the regression check uses no model and no GPU"
        assert "12/30" in floor, "the regression floor is the recorded 12/30"
        assert "pre-launch" in floor, "the 30 is reviewed as a pre-launch check"

        # Him, the date and his words travel with the statements.
        joined = " ".join(str(value) for value in targets.values()).lower()
        assert "2026-11-01" in joined, "the statements must carry the owner's date"
        assert "i don't really understand the second gate" in joined, "the owner's words must be quoted"
        assert "pre launch check" in joined

        # The README says the same two things, so the two copies cannot drift.
        # Whitespace is collapsed first: the prose is re-wrapped by hand, and a guard
        # that broke on a newline would train the next editor to delete the assertion.
        readme = " ".join((_EVAL_DIR / "README.md").read_text(encoding="utf-8").lower().split())
        assert "is the only gate" in readme, "README: the 113 in full mode is the only gate"
        assert "at milestones and" in readme and "at release" in readme, (
            "README: the gate's cadence (at milestones and at release) must be stated"
        )
        assert "is not a gate" in readme, "README: the held-out 30 is not a gate"
        assert "regression check" in readme
        assert "every change" in readme, "README: the regression check runs on every change"
        assert "resolver only" in readme
        assert "no model" in readme and "no gpu" in readme, "README: no model and no GPU"
        assert "12/30" in readme
        assert "pre-launch check" in readme
        assert "regression floor, not a" in readme, (
            "README: the 40% reading must be called a regression floor, not a failed threshold"
        )
        assert "2026-11-01" in readme, "README: the statements must carry the owner's date"
        assert "i don't really understand the second gate" in readme, (
            "README: the owner's words must be quoted, not paraphrased"
        )
        assert "pre launch check" in readme, "README: the owner's own phrase must survive"

    def test_a_cell_may_not_claim_comparability_across_splits(self) -> None:
        """The validator, not the reader, is what refuses a cross-split claim."""
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))
        cells = payload["static_leg_2026_10_30"]["cells"]
        cells["heldout_with_pack"]["comparable_with"] = ["full_113_with_pack"]

        problems = gate_record.validate_record(payload)

        assert problems, "a cross-split comparability claim was accepted"
        assert any("different split" in p for p in problems), problems


def _site_hash_of(dataset_dir: Path, name: str) -> str:
    """The site identity the bundled seed scopes a dataset file's goldens under."""
    data = json.loads((dataset_dir / name).read_text(encoding="utf-8"))
    return golden_site_hash(str(data.get("site", "")), str(data.get("base_url", "")))


def _files_by_site(dataset_dir: Path) -> dict[str, set[str]]:
    groups: dict[str, set[str]] = {}
    for path in sorted(dataset_dir.glob("eval-*.json")):
        groups.setdefault(_site_hash_of(dataset_dir, path.name), set()).add(path.name)
    return groups


class TestAGroupIsHeldOutWhole:
    """A rotation may never separate two story files that share a site (t-1119).

    The +20 golden bonus gates on the pattern's ``site_hash``, not on the file:
    eval-007_banking_mock and eval-008_goto_navigation both hash to
    ``bebd95a0fea633c3``, so a split that holds one out and leaves the other
    seeded hands the answer back - the defect this whole job exists to close,
    half the rotation space wide.
    """

    def test_every_known_sibling_pair_is_one_group(self) -> None:
        groups = site_groups(_DATASET_DIR)
        banking = [h for h, files in groups.items() if "eval-007_banking_mock.json" in files]
        assert len(banking) == 1
        assert set(groups[banking[0]]) == {"eval-007_banking_mock.json", "eval-008_goto_navigation.json"}
        # A split holds a group whole or not at all: every group is a tuple of files.
        assert all(len(files) >= 1 for files in groups.values())

    def test_no_rotation_separates_two_files_that_share_a_site(self) -> None:
        """The review's sweep: 200 seeds plus 84 dates, no same-site pair split."""
        groups = _files_by_site(_DATASET_DIR)
        selectors = [f"seed:{i}" for i in range(1, 201)]
        selectors += [
            f"date:2026-{month:02d}-{day:02d}"
            for month, day in ((m, d) for m in (1, 2, 3, 4, 5, 6) for d in range(1, 15))
        ]

        seen: set[tuple[str, ...]] = set()
        for selector in selectors:
            held_out = set(split_files(_DATASET_DIR, selector))
            seen.add(tuple(sorted(held_out)))
            for site_hash, group in groups.items():
                inside = group & held_out
                assert not (inside and inside != group), (
                    f"{selector} split site {site_hash}: held out {sorted(inside)} of {sorted(group)} - "
                    "the seed keeps the sibling's goldens"
                )
        assert len(seen) > 20, f"the sweep rotated over only {len(seen)} distinct splits"

    def test_a_rotated_split_can_carry_four_files(self) -> None:
        """Holding a group whole is why a split is three GROUPS, not three files."""
        sizes = {len(split_files(_DATASET_DIR, f"seed:{i}")) for i in range(1, 201)}
        assert sizes <= {3, 4}
        assert 4 in sizes, "the two-file banking group was never selected across 200 seeds"

    def test_an_explicit_list_that_separates_a_site_is_refused(self) -> None:
        with pytest.raises(ValueError, match="share"):
            split_files(
                _DATASET_DIR,
                "eval-007_banking_mock.json,eval-010_ambiguous_mock.json,eval-005_lv_insurance_quote.json",
            )

    def test_the_default_split_is_unchanged_at_30_placeholders(self) -> None:
        """Today's 12/30 must stay reproducible: the default is still 007/008/010."""
        assert split_files(_DATASET_DIR) == DEFAULT_SPLIT
        assert DEFAULT_SPLIT == (
            "eval-007_banking_mock.json",
            "eval-008_goto_navigation.json",
            "eval-010_ambiguous_mock.json",
        )
        described = describe_split(_DATASET_DIR, DEFAULT_SPLIT)
        assert described["placeholders"] == 30
        assert described["stories"] == ["eval-007", "eval-008", "eval-010"]


class TestTheRecordRefusesASeparatingSplit:
    """The splitter is the fix; the validator is what stops it coming back."""

    def test_a_figure_whose_split_separates_same_site_files_is_refused(self) -> None:
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))
        cell = payload["static_leg_2026_10_30"]["cells"]["heldout_with_pack"]
        # Drop eval-008 from the split: eval-007 stays scored, its sibling stays seeded.
        cell["split_files"] = ["eval-007_banking_mock.json", "eval-010_ambiguous_mock.json"]

        problems = gate_record.validate_record(payload)

        assert problems, "a split that separates same-site files was accepted"
        assert any("share" in p and "site_hash" in p for p in problems), problems

    def test_the_committed_record_passes_the_guard(self) -> None:
        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))

        assert gate_record.validate_record(payload) == []
        for name, cell in payload["static_leg_2026_10_30"]["cells"].items():
            if cell["split_kind"] == "heldout":
                assert cell["split_files"], name


class TestOneListNotTwo:
    """The seed exclusion and the scored list cannot drift apart."""

    def test_the_seed_exclusion_and_the_scored_list_come_from_one_source(self) -> None:
        import src.rag_bundled as rag_bundled

        # The copy in the product module is gone; the eval module owns the list.
        assert not hasattr(rag_bundled, "HELDOUT_STORY_FILES"), (
            "HELDOUT_STORY_FILES is back in src/ - that is the second copy of the split"
        )
        assert split_files(_DATASET_DIR) == DEFAULT_SPLIT
        assert heldout_story_ids() == ("eval-007", "eval-008", "eval-010")

        # What is excluded from the seed is the split's own file list, not a literal.
        described = describe_split(_DATASET_DIR, DEFAULT_SPLIT)
        assert described["files"] == list(DEFAULT_SPLIT)
        held_out = int(str(described["placeholders"]))
        patterns = build_bundled_patterns(exclude=[str(name) for name in described["files"]])
        assert len(patterns) == 114 - held_out  # t-1185: dataset total follows the goldens


class TestTheTargetFollowsTheDataset:
    """t-1195: the record's LIVE statements name the dataset's own size.

    Owner's decision, 2026-11-02, his words: "follow the data set". The recorded
    cells keep what they measured (102/113, 48/113, 12/30, ...); the statements
    that tell a reader WHERE the gate is read must track the dataset as it grows,
    or a reader is told 113 while the dataset holds another number.
    """

    def test_the_live_target_statements_name_the_dataset_size_the_dataset_holds(self) -> None:
        import gate_record

        payload = json.loads((_EVAL_DIR / "known_gate_scores.json").read_text(encoding="utf-8"))
        count = gate_record.dataset_placeholder_count(_DATASET_DIR)
        assert count > 0, "the committed dataset must be readable to state its size"

        targets = payload["targets"]
        held = payload["heldout_split"]
        statements = {
            "targets.gate1_read_against": str(targets["gate1_read_against"]),
            "targets.gate1_gate_cadence": str(targets["gate1_gate_cadence"]),
            "targets.gate1_target_note (first sentence)": str(targets["gate1_target_note"]).split(". ")[0],
            "verdict": str(payload["verdict"]),
            "open_decision": str(payload["open_decision"]),
            "heldout_split.why_these": str(held["why_these"]),
            "heldout_split.shipped_product_unchanged": str(held["shipped_product_unchanged"]),
        }
        for name, text in statements.items():
            assert str(count) in text, (
                f"{name} does not name the dataset's {count} placeholders - a statement that states a "
                "size must follow the dataset (owner, 2026-11-02: 'follow the data set')"
            )
            # Any "<n> placeholders" / "<n> patterns" in these statements must BE the
            # dataset's count. A recorded figure like 48/113 is not a size claim and
            # is deliberately not matched.
            for found in re.findall(r"(\d+)\s+(?:placeholders|patterns)", text):
                assert int(found) == count, (
                    f"{name} states {found} placeholders/patterns while the dataset holds {count}"
                )

        # One source: the record's own helper and the statements agree.
        assert gate_record.full_dataset_label(_DATASET_DIR) == f"the full dataset ({count} placeholders)"
