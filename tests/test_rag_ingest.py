"""Unit tests for ``scripts/rag_ingest.py`` (chunking, loading, CLI)."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts.rag_ingest import (
    chunk_markdown_file,
    load_docs,
    load_golden_patterns,
    main,
    prune_doc_duplicates,
)

# ---------------------------------------------------------------------------
# Doc-chunk duplicate pruning (AI-045 #4)
# ---------------------------------------------------------------------------


class TestPruneDocDuplicates:
    def _make_client(self, rows: list[dict]) -> MagicMock:
        """A fake Milvus client whose query returns *rows*; delete records ids."""
        client = MagicMock()
        client.query.return_value = rows
        deleted: list[int] = []

        def _delete(_name: str, ids: list[int] | None = None) -> dict[str, int]:
            if ids:
                deleted.extend(ids)
            return {"delete_count": len(ids) if ids else 0}

        client.delete.side_effect = _delete
        client._deleted = deleted  # type: ignore[attr-defined]
        return client

    def test_prunes_duplicates_keeps_lowest_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rows = [
            {"id": 10, "dedup_key": "K"},
            {"id": 5, "dedup_key": "K"},  # dup of K
            {"id": 7, "dedup_key": "K"},  # dup of K
            {"id": 3, "dedup_key": "J"},
            {"id": 9, "dedup_key": ""},  # legacy, no key — untouched
        ]
        client = self._make_client(rows)
        backend = MagicMock()
        backend._c = client

        import scripts.rag_ingest as ri

        monkeypatch.setattr(ri, "MilvusLiteBackend", lambda *a, **k: backend)
        monkeypatch.setattr(
            ri, "SentenceTransformerEmbedder", lambda *a, **k: MagicMock(dimension=8, identity="fake@8")
        )
        monkeypatch.setattr(ri, "get_storage", lambda: MagicMock(rag_path=lambda: "x"))

        removed = prune_doc_duplicates()
        # Kept ids 5 (K) and 3 (J); removed 10, 7 (K dups). Legacy 9 untouched.
        assert removed == 2
        assert sorted(client._deleted) == [7, 10]

    def test_no_duplicates_returns_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rows = [
            {"id": 1, "dedup_key": "A"},
            {"id": 2, "dedup_key": "B"},
        ]
        client = self._make_client(rows)
        backend = MagicMock()
        backend._c = client

        import scripts.rag_ingest as ri

        monkeypatch.setattr(ri, "MilvusLiteBackend", lambda *a, **k: backend)
        monkeypatch.setattr(
            ri, "SentenceTransformerEmbedder", lambda *a, **k: MagicMock(dimension=8, identity="fake@8")
        )
        monkeypatch.setattr(ri, "get_storage", lambda: MagicMock(rag_path=lambda: "x"))

        assert prune_doc_duplicates() == 0
        client.delete.assert_not_called()


# ---------------------------------------------------------------------------
# Golden pattern loading
# ---------------------------------------------------------------------------


class TestLoadGoldenPatterns:
    def test_loads_placeholder_fields(self, tmp_path: Path) -> None:
        dataset_dir = tmp_path / "dataset"
        dataset_dir.mkdir()
        eval_file = dataset_dir / "eval-001_test.json"
        eval_file.write_text(
            json.dumps(
                {
                    "id": "eval-001",
                    "golden_resolutions": [
                        {
                            "criterion_index": 0,
                            "placeholders": [
                                {
                                    "action": "CLICK",
                                    "description": "login button",
                                    "expected_locator": "#login-btn",
                                    "tolerance_selectors": ["[data-test='login']"],
                                    "target_page": "/login",
                                    "outcome_page": "",
                                }
                            ],
                        }
                    ],
                }
            )
        )

        patterns = load_golden_patterns(dataset_dir)
        assert len(patterns) == 1
        p = patterns[0]
        assert p.action == "CLICK"
        assert p.description == "login button"
        assert p.expected_locator == "#login-btn"
        assert p.tolerance_selectors == ["[data-test='login']"]
        assert p.expected_page == "/login"

    def test_empty_directory(self, tmp_path: Path) -> None:
        dataset_dir = tmp_path / "empty"
        dataset_dir.mkdir()
        patterns = load_golden_patterns(dataset_dir)
        assert patterns == []

    def test_skips_non_eval_files(self, tmp_path: Path) -> None:
        dataset_dir = tmp_path / "dataset"
        dataset_dir.mkdir()
        (dataset_dir / "README.md").write_text("not json")
        patterns = load_golden_patterns(dataset_dir)
        assert patterns == []

    def test_multiple_criteria(self, tmp_path: Path) -> None:
        dataset_dir = tmp_path / "dataset"
        dataset_dir.mkdir()
        (dataset_dir / "eval-001.json").write_text(
            json.dumps(
                {
                    "golden_resolutions": [
                        {
                            "criterion_index": 0,
                            "placeholders": [{"action": "CLICK", "description": "a", "expected_locator": "#a"}],
                        },
                        {
                            "criterion_index": 1,
                            "placeholders": [{"action": "FILL", "description": "b", "expected_locator": "#b"}],
                        },
                    ]
                }
            )
        )
        patterns = load_golden_patterns(dataset_dir)
        assert len(patterns) == 2


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------


SIMPLE_DOC = textwrap.dedent("""\
# Test Doc

Intro paragraph here.

## Section One

This is the content of section one.
It has multiple lines.

## Section Two

Section two content is shorter.
""")


class TestChunkMarkdownFile:
    def test_single_heading_chunks(self, tmp_path: Path) -> None:
        f = tmp_path / "test.md"
        f.write_text("# Title\n\n## Section A\n\nSome content.\n")
        chunks = chunk_markdown_file(f)
        assert len(chunks) == 1
        assert chunks[0].source == "test.md"
        assert chunks[0].heading_path == "Title > Section A"
        assert "Some content" in chunks[0].text

    def test_multiple_sections(self, tmp_path: Path) -> None:
        f = tmp_path / "test.md"
        f.write_text(SIMPLE_DOC)
        chunks = chunk_markdown_file(f)
        assert len(chunks) >= 2
        headings = {c.heading_path for c in chunks}
        assert "Test Doc > Section One" in headings
        assert "Test Doc > Section Two" in headings

    def test_no_headings_uses_filename(self, tmp_path: Path) -> None:
        f = tmp_path / "plain.md"
        f.write_text("Just some text without headings.")
        chunks = chunk_markdown_file(f)
        assert len(chunks) == 1
        assert chunks[0].heading_path == "plain.md"

    def test_heading_path_without_section(self, tmp_path: Path) -> None:
        f = tmp_path / "test.md"
        f.write_text("# Doc Title\n\nContent before any ## heading.")
        chunks = chunk_markdown_file(f)
        assert len(chunks) == 1
        assert chunks[0].heading_path == "Doc Title"

    def test_large_section_split(self, tmp_path: Path) -> None:
        """A section exceeding the chunk target should be split."""
        f = tmp_path / "big.md"
        para = "Paragraph with enough content to force a split. "
        big_content = para * 80
        f.write_text(f"# Big Doc\n\n## Big Section\n\n{big_content}\n")
        chunks = chunk_markdown_file(f)
        assert len(chunks) > 1
        # All chunks should be from the section (title-only preamble is filtered)
        paths = {c.heading_path for c in chunks}
        assert len(paths) == 1
        assert "Big Doc > Big Section" in paths

    def test_empty_file(self, tmp_path: Path) -> None:
        f = tmp_path / "empty.md"
        f.write_text("")
        chunks = chunk_markdown_file(f)
        assert chunks == []


class TestLoadDocs:
    def test_loads_all_md_files(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        (docs_dir / "a.md").write_text("# A\n\n## One\n\nContent one.")
        (docs_dir / "b.md").write_text("# B\n\n## Two\n\nContent two.")
        chunks = load_docs(docs_dir)
        sources = {c.source for c in chunks}
        assert "a.md" in sources
        assert "b.md" in sources

    def test_empty_directory(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "empty_docs"
        docs_dir.mkdir()
        chunks = load_docs(docs_dir)
        assert chunks == []

    def test_chunks_have_required_fields(self, tmp_path: Path) -> None:
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        (docs_dir / "c.md").write_text("# Doc\n\n## Section\n\nContent here.")
        chunks = load_docs(docs_dir)
        for c in chunks:
            assert c.text
            assert c.source
            assert c.heading_path


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


class TestMain:
    def test_no_args_prints_help(self) -> None:
        """No args returns early with a zero-count dict (help printed to stdout)."""
        result = main([])
        assert result == {"golden": 0, "docs": 0, "pdfs": 0}

    def test_bundled_flag_calls_seed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """B-036 Phase 2: --bundled seeds idempotently (no-op when marked)."""
        fake = MagicMock(return_value={"status": "skipped", "golden": 0, "docs": 0})
        monkeypatch.setattr("scripts.rag_ingest.ensure_bundled_seeded", fake)
        result = main(["--bundled"])
        bundled = result["bundled"]
        assert isinstance(bundled, dict)
        assert bundled["status"] == "skipped"
        fake.assert_called_once_with(force=False)

    def test_bundled_force_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """B-036 Phase 2: --bundled --force re-seeds despite the marker."""
        fake = MagicMock(return_value={"status": "seeded", "golden": 5, "docs": 3})
        monkeypatch.setattr("scripts.rag_ingest.ensure_bundled_seeded", fake)
        result = main(["--bundled", "--force"])
        bundled = result["bundled"]
        assert isinstance(bundled, dict)
        assert bundled["status"] == "seeded"
        fake.assert_called_once_with(force=True)

    def test_stats_flag_reports_counts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """B-036 Phase 2: --stats shows per-type counts."""
        fake = MagicMock(return_value={"golden": 67, "doc": 27, "total": 94})
        monkeypatch.setattr("scripts.rag_ingest.store_stats", fake)
        result = main(["--stats"])
        stats = result["stats"]
        assert isinstance(stats, dict)
        assert stats["total"] == 94
        fake.assert_called_once()

    def test_prune_learned_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """B-036 Phase 2: --prune-learned removes learned patterns only."""
        fake = MagicMock(return_value=3)
        monkeypatch.setattr("scripts.rag_ingest.prune_learned", fake)
        result = main(["--prune-learned"])
        assert result["pruned"] == 3
        fake.assert_called_once()

    def test_reindex_flag_rebuilds_from_bundled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Phase 6 6b: --reindex rebuilds the store from bundled content + writes the marker."""
        fake_result = {"golden": 67, "docs": 27, "pdfs": 0}
        monkeypatch.setattr("scripts.rag_ingest.build_bundled_patterns", lambda: ["p"])
        monkeypatch.setattr("scripts.rag_ingest.build_bundled_docs", lambda: ["d"])
        monkeypatch.setattr("scripts.rag_ingest.rebuild_store", lambda patterns, docs: fake_result)
        marker_writer = MagicMock()
        marker_path = MagicMock()
        monkeypatch.setattr("scripts.rag_ingest._write_marker", marker_writer)
        monkeypatch.setattr("scripts.rag_ingest.bundled_marker_path", lambda: marker_path)

        result = main(["--reindex"])
        assert result["reindex"] == fake_result
        marker_writer.assert_called_once_with(marker_path)

    def test_embedder_mismatch_returns_clean_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Phase 6 6b: a mismatch refusal surfaces cleanly (no traceback) with the fix."""
        from src.rag_store import EmbeddingMismatchError

        def boom(*args: object, **kwargs: object) -> dict[str, int]:
            raise EmbeddingMismatchError("RAG store at x.db was created with embedder 'a' ... --reindex")

        monkeypatch.setattr("scripts.rag_ingest.store_stats", boom)
        result = main(["--stats"])
        assert "error" in result
        assert "--reindex" in str(result["error"])

    def test_ocr_refusal_returns_clean_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An OCR tier this build cannot run prints a readable line, not a traceback (t-0192)."""
        from src.ocr_backends import OcrBackendUnavailableError

        def boom() -> object:
            raise OcrBackendUnavailableError(
                "OCR backend 'power' requested from the environment variable OCR_BACKEND cannot run on this build."
            )

        monkeypatch.setattr("scripts.rag_ingest._build_ocr_fallback", boom)
        result = main(["--pdfs"])

        assert "error" in result
        assert "cannot run on this build" in str(result["error"])
        err = capsys.readouterr().err
        assert err.startswith("ERROR:")
        assert "cannot run on this build" in err
        assert "Traceback" not in err

    @pytest.mark.slow
    def test_both_flags_accepted(self) -> None:
        """Smoke test: --golden --docs should run without error."""
        result = main(["--golden", "--docs"])
        assert isinstance(result, dict)
        assert "golden" in result
        assert "docs" in result


class TestExportFlags:
    """t-1666: --dump and --load are the way a user's learned patterns move."""

    def test_dump_flag_writes_the_store(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from scripts import rag_ingest

        backend = MagicMock()
        backend.dump.return_value = 12
        monkeypatch.setattr(rag_ingest, "_export_backend", lambda: backend)

        target = tmp_path / "store.ndjson"
        result = main(["--dump", str(target)])

        assert result["dumped"] == 12
        backend.dump.assert_called_once_with(str(target))

    def test_load_flag_restores_the_store(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from scripts import rag_ingest

        backend = MagicMock()
        backend.load.return_value = 12
        monkeypatch.setattr(rag_ingest, "_export_backend", lambda: backend)

        source = tmp_path / "store.ndjson"
        result = main(["--load", str(source)])

        assert result["loaded"] == 12
        backend.load.assert_called_once_with(str(source))

    def test_dump_and_load_together(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from scripts import rag_ingest

        backend = MagicMock()
        backend.dump.return_value = 4
        backend.load.return_value = 4
        monkeypatch.setattr(rag_ingest, "_export_backend", lambda: backend)

        result = main(["--dump", str(tmp_path / "a.ndjson"), "--load", str(tmp_path / "b.ndjson")])

        assert result == {"dumped": 4, "loaded": 4}

    def test_merge_flag_reports_added_skipped_and_left_out(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """d-0215: a merge adds only what is missing, and says what it left out."""
        from scripts import rag_ingest
        from src.rag_store import MergeReport

        backend = MagicMock()
        backend.merge.return_value = MergeReport(added=2, skipped=3, without_key=1)
        monkeypatch.setattr(rag_ingest, "_export_backend", lambda: backend)

        source = tmp_path / "store.ndjson"
        result = main(["--merge", str(source)])

        assert result["merged"] == {"added": 2, "skipped": 3, "without_key": 1}
        out = capsys.readouterr().out
        assert "2 added" in out
        assert "3 skipped (already present)" in out
        assert "1 left out (no key" in out
        backend.merge.assert_called_once_with(str(source))

    def test_a_load_into_a_non_empty_store_prints_one_line_and_no_traceback(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from scripts import rag_ingest
        from src.rag_store import StoreNotEmptyError

        backend = MagicMock()
        backend.load.side_effect = StoreNotEmptyError("The store already holds 3 row(s) - use --merge.")
        monkeypatch.setattr(rag_ingest, "_export_backend", lambda: backend)

        result = main(["--load", str(tmp_path / "store.ndjson")])

        assert result == {"error": "The store already holds 3 row(s) - use --merge."}
        err = capsys.readouterr().err
        assert err.startswith("ERROR: ")
        assert "Traceback" not in err
