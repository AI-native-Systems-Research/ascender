"""The study-file writers go through detectors/core/files.py: the data is
synced before the rename, and a failed write leaves no temp file behind."""
import json
import os

import pytest

from ascender.investigation import _review as R
from ascender.investigation import _study


REC = {"kind": "draft", "sha256": "ab" * 32, "who": "Avery"}


def _write_study(folder):
    _study.write_json_atomic(folder / "study.json", REC)
    return folder / "study.json"


def _write_review(folder):
    return R.write(folder, REC)


def _target(writer, folder):
    if writer is _write_study:
        return folder / "study.json"
    return R.record_path(folder, REC["kind"], REC["sha256"])


@pytest.mark.parametrize("writer", [_write_study, _write_review])
def test_the_data_is_synced_before_the_rename(tmp_path, monkeypatch, writer):
    order = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    target = writer(tmp_path)
    assert order == ["fsync", "replace"]
    assert json.loads(target.read_text(encoding="utf-8")) == REC


@pytest.mark.parametrize("writer", [_write_study, _write_review])
def test_a_failed_rename_leaves_no_temp_file(tmp_path, monkeypatch, writer):
    target = _target(writer, tmp_path)

    def refuse(a, b):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        writer(tmp_path)
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def test_a_failed_rewrite_keeps_the_old_study_file(tmp_path, monkeypatch):
    target = tmp_path / "study.json"
    _study.write_json_atomic(target, {"name": "old"})
    before = target.read_bytes()

    def refuse(a, b):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError):
        _study.write_json_atomic(target, {"name": "new"})
    assert target.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["study.json"]


def test_the_study_file_bytes_are_unchanged(tmp_path):
    target = tmp_path / "deeper" / "study.json"
    _study.write_json_atomic(target, {"b": 1, "a": "é"})
    assert target.read_text(encoding="utf-8") == '{\n  "a": "\\u00e9",\n  "b": 1\n}\n'
