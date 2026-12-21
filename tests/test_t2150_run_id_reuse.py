"""t-2150 R9: collision-safe run ids, merged run records, legacy package names."""

from __future__ import annotations

import json
from datetime import UTC
from datetime import datetime as real_datetime
from pathlib import Path
from typing import Any

import pytest

import src.paths as paths_module
from src.paths import RunPaths, run_paths


class _FixedDateTime(real_datetime):
    fixed = real_datetime(2026, 12, 21, 13, 39, 39, tzinfo=UTC)

    @classmethod
    def now(cls, tz: object | None = None) -> Any:
        return cls.fixed


def test_two_generations_in_one_second_have_distinct_run_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths_module, "datetime", _FixedDateTime)
    _FixedDateTime.fixed = real_datetime(2026, 12, 21, 13, 39, 39, tzinfo=UTC)

    first = run_paths(kind="generate", slug="login flow", root=tmp_path, create=True)
    second = run_paths(kind="generate", slug="login flow", root=tmp_path, create=True)

    assert first.run_id == "20261221-133939-login-flow"
    assert second.run_id == "20261221-133939-login-flow-2"
    assert first.run_dir != second.run_dir
    assert first.package_dir != second.package_dir
    assert first.run_json.is_file() and second.run_json.is_file()
    assert json.loads(first.run_json.read_text(encoding="utf-8"))["run_id"] == first.run_id
    assert json.loads(second.run_json.read_text(encoding="utf-8"))["run_id"] == second.run_id


def test_second_run_record_preserves_existing_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths_module, "datetime", _FixedDateTime)
    _FixedDateTime.fixed = real_datetime(2026, 12, 21, 13, 39, 39, tzinfo=UTC)

    paths = RunPaths(root=tmp_path, workspace="default", run_id="20261221-133939-run", kind="generate")
    paths.record(story="A", url="https://a", provider="p", model="m", custom="keep")
    first = json.loads(paths.run_json.read_text(encoding="utf-8"))
    assert first["created_at"] == "2026-12-21T13:39:39+00:00"

    _FixedDateTime.fixed = real_datetime(2026, 12, 21, 14, 0, 0, tzinfo=UTC)
    paths.record(story="B")
    second = json.loads(paths.run_json.read_text(encoding="utf-8"))
    assert second["story"] == "B"
    assert second["url"] == "https://a"
    assert second["provider"] == "p"
    assert second["model"] == "m"
    assert second["custom"] == "keep"
    assert second["created_at"] == first["created_at"]

    paths.record(created_at="2026-12-22T00:00:00+00:00")
    third = json.loads(paths.run_json.read_text(encoding="utf-8"))
    assert third["created_at"] == "2026-12-22T00:00:00+00:00"


def test_legacy_writer_same_second_package_dir_is_unique(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.pipeline_writer as pipeline_writer
    from src.orchestrator import PipelineRunResult
    from src.pipeline_writer import PipelineArtifactWriter

    class _FixedWriterDateTime(real_datetime):
        @classmethod
        def now(cls, tz: object | None = None) -> Any:
            return real_datetime(2026, 12, 21, 13, 39, 39)

    monkeypatch.setattr(pipeline_writer, "datetime", _FixedWriterDateTime)
    result = PipelineRunResult(final_code="def test_one():\n    assert True\n")
    writer = PipelineArtifactWriter(output_dir=tmp_path)

    first = writer.write_run_artifacts(run_result=result, story_text="login flow", base_url="https://example.test")
    second = writer.write_run_artifacts(run_result=result, story_text="login flow", base_url="https://example.test")

    first_dir = Path(first.test_file_path).parent
    second_dir = Path(second.test_file_path).parent
    assert first_dir != second_dir
    assert first_dir.name == "test_20261221_133939_login_flow"
    assert second_dir.name == "test_20261221_133939_login_flow_2"
    assert Path(first.test_file_path).is_file()
    assert Path(second.test_file_path).is_file()
