"""ascender/investigation/_study.py: the study.json shape check, a broken
study.json, an unreadable owner file and the old-layout runs dir with no
workspace config.

Every check runs in-process on files made under tmp_path. Git is never run:
the two _config git helpers are replaced where a test needs them.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ascender.investigation import _config, _study


def good(tmp_path: Path) -> dict:
    return {"schema": _study.SCHEMA, "name": "s1",
            "target": {"repo_name": "router", "path": str(tmp_path / "wt")},
            "runs_dir": str(tmp_path / "runs" / "router" / "s1")}


def write_study(tmp_path: Path, data) -> Path:
    study = tmp_path / "study"
    study.mkdir(exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    (study / _study.STUDY_FILE).write_text(text, encoding="utf-8")
    return study


# --- check ---------------------------------------------------------------------

def test_a_good_study_json_has_no_problems_and_extra_keys_are_allowed(tmp_path):
    data = good(tmp_path)
    data["created"] = "2026-01-01"
    data["later_key"] = {"any": "thing"}
    assert _study.check(data) == []


@pytest.mark.parametrize("data", [[], "study", None, 3])
def test_a_top_level_that_is_not_an_object_is_one_problem(data):
    assert _study.check(data) == ["top level must be an object"]


def test_every_missing_required_key_is_named_and_nothing_else_is_checked(tmp_path):
    assert _study.check({"schema": "wrong"}) == [
        "missing name", "missing target", "missing runs_dir"]


def test_a_wrong_schema_is_named_with_both_values(tmp_path):
    data = good(tmp_path)
    data["schema"] = "investigation.study/v0"
    assert _study.check(data) == [
        f"schema is 'investigation.study/v0', expected {_study.SCHEMA!r}"]


@pytest.mark.parametrize("name", ["", None, 7, ["s1"]])
def test_a_name_that_is_not_a_non_empty_string_is_refused(tmp_path, name):
    data = good(tmp_path)
    data["name"] = name
    assert _study.check(data) == ["name must be a non-empty string"]


@pytest.mark.parametrize("target", ["router", None, ["router"]])
def test_a_target_that_is_not_an_object_is_refused(tmp_path, target):
    data = good(tmp_path)
    data["target"] = target
    assert _study.check(data) == ["target must be an object"]


def test_an_empty_target_names_both_of_its_keys(tmp_path):
    data = good(tmp_path)
    data["target"] = {}
    assert _study.check(data) == ["target.repo_name must be a non-empty string",
                                  "target.path must be a non-empty string"]


@pytest.mark.parametrize("key,value", [("repo_name", ""), ("repo_name", 1),
                                       ("path", None), ("path", 3)])
def test_a_target_key_that_is_not_a_non_empty_string_is_refused(tmp_path, key, value):
    data = good(tmp_path)
    data["target"][key] = value
    assert _study.check(data) == [f"target.{key} must be a non-empty string"]


def test_an_empty_target_path_is_both_empty_and_not_absolute(tmp_path):
    data = good(tmp_path)
    data["target"]["path"] = ""
    assert _study.check(data) == ["target.path must be a non-empty string",
                                  "target.path must be absolute"]


def test_a_relative_target_path_is_refused(tmp_path):
    data = good(tmp_path)
    data["target"]["path"] = "wt"
    assert _study.check(data) == ["target.path must be absolute"]


@pytest.mark.parametrize("runs_dir", ["runs/router/s1", "", None, 5])
def test_a_runs_dir_that_is_not_an_absolute_path_is_refused(tmp_path, runs_dir):
    data = good(tmp_path)
    data["runs_dir"] = runs_dir
    assert _study.check(data) == ["runs_dir must be an absolute path"]


def test_every_shape_problem_is_listed_at_once(tmp_path):
    data = {"schema": "x", "name": "", "target": {"repo_name": "r", "path": "rel"},
            "runs_dir": "rel"}
    assert _study.check(data) == [
        f"schema is 'x', expected {_study.SCHEMA!r}",
        "name must be a non-empty string",
        "target.path must be absolute",
        "runs_dir must be an absolute path"]


# --- load ----------------------------------------------------------------------

def test_a_study_with_no_study_json_loads_as_none(tmp_path):
    assert _study.load(tmp_path) is None


def test_a_study_json_that_is_a_folder_loads_as_none(tmp_path):
    (tmp_path / _study.STUDY_FILE).mkdir()
    assert _study.load(tmp_path) is None


def test_a_study_json_that_is_not_json_is_a_study_file_error(tmp_path):
    study = write_study(tmp_path, "{not json")
    with pytest.raises(_study.StudyFileError) as ei:
        _study.load(study)
    assert str(ei.value).startswith(f"{study / _study.STUDY_FILE}: ")


def test_a_study_json_that_is_not_utf8_is_a_study_file_error(tmp_path):
    study = tmp_path / "study"
    study.mkdir()
    (study / _study.STUDY_FILE).write_bytes(b"\xff\xfe{}")
    with pytest.raises(_study.StudyFileError, match=_study.STUDY_FILE):
        _study.load(study)


def test_a_study_json_that_cannot_be_read_is_a_study_file_error(tmp_path, monkeypatch):
    study = write_study(tmp_path, good(tmp_path))

    def refuse(self, *a, **kw):
        raise PermissionError("denied")
    monkeypatch.setattr(Path, "read_text", refuse)
    with pytest.raises(_study.StudyFileError, match="denied"):
        _study.load(study)


def test_a_study_json_of_the_wrong_shape_lists_its_problems(tmp_path):
    data = good(tmp_path)
    data["schema"] = "x"
    data["runs_dir"] = "rel"
    study = write_study(tmp_path, data)
    with pytest.raises(_study.StudyFileError) as ei:
        _study.load(study)
    assert str(ei.value) == (f"{study / _study.STUDY_FILE}: "
                             f"schema is 'x', expected {_study.SCHEMA!r}; "
                             "runs_dir must be an absolute path")


def test_a_good_study_json_loads_as_written(tmp_path):
    data = good(tmp_path)
    assert _study.load(write_study(tmp_path, data)) == data


# --- resolve -------------------------------------------------------------------

def no_git(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("git must not be asked")
    monkeypatch.setattr(_config, "repo_toplevel", refuse)
    monkeypatch.setattr(_config, "repo_name", refuse)


def test_resolve_reads_study_json_and_never_asks_git(tmp_path, monkeypatch):
    no_git(monkeypatch)
    data = good(tmp_path)
    info = _study.resolve(write_study(tmp_path, data))
    assert info.from_file is True
    assert (info.name, info.repo_name) == ("s1", "router")
    assert info.target == tmp_path / "wt"
    assert info.target_exists is False
    assert info.runs_dir == Path(data["runs_dir"])
    assert info.db_path == Path(data["runs_dir"]) / ".runtime" / _study.DB_NAME


def test_resolve_refuses_a_broken_study_json_and_never_falls_back_to_git(tmp_path,
                                                                        monkeypatch):
    no_git(monkeypatch)
    study = write_study(tmp_path, {"schema": _study.SCHEMA})
    with pytest.raises(_study.StudyFileError, match="missing name"):
        _study.resolve(study)


def test_resolve_of_a_missing_folder_knows_only_its_name(tmp_path, monkeypatch):
    no_git(monkeypatch)
    info = _study.resolve(tmp_path / "gone")
    assert info.name == "gone"
    assert (info.repo_name, info.target, info.runs_dir) == (None, None, None)
    assert info.from_file is False
    assert info.db_path is None
    assert info.target_exists is False


def test_resolve_of_a_folder_outside_any_repo_knows_only_its_name(tmp_path, monkeypatch):
    study = tmp_path / "s1"
    study.mkdir()
    monkeypatch.setattr(_config, "repo_toplevel", lambda cwd=None: None)
    info = _study.resolve(study)
    assert (info.name, info.repo_name, info.target, info.runs_dir) == (
        "s1", None, None, None)


def test_resolve_of_an_old_layout_study_uses_the_repo_and_its_runs_dir(tmp_path,
                                                                      monkeypatch):
    top = tmp_path / "wt"
    study = top / "investigations" / "s1"
    study.mkdir(parents=True)
    runs = tmp_path / "runs" / "router" / "s1"
    monkeypatch.setattr(_config, "repo_toplevel", lambda cwd=None: top)
    monkeypatch.setattr(_config, "repo_name", lambda t: "router")
    monkeypatch.setattr(_study, "legacy_layout_runs_dir",
                        lambda repo, name: runs if (repo, name) == ("router", "s1")
                        else None)
    info = _study.resolve(study)
    assert info.from_file is False
    assert (info.name, info.repo_name, info.target) == ("s1", "router", top)
    assert info.target_exists is True
    assert info.runs_dir == runs


# --- legacy_layout_runs_dir ------------------------------------------------------

def config_error(*a, **kw):
    raise _config.ConfigError("config.yaml can't be read")


def test_no_workspace_and_no_old_runs_is_none(monkeypatch):
    monkeypatch.setattr(_config, "runs_dir", config_error)
    monkeypatch.setattr(_config, "legacy_runs_roots", lambda: [])
    assert _study.legacy_layout_runs_dir("router", "s1") is None


def test_no_workspace_still_finds_old_runs(tmp_path, monkeypatch):
    old = tmp_path / "old"
    (old / "router" / "s1").mkdir(parents=True)
    monkeypatch.setattr(_config, "runs_dir", config_error)
    monkeypatch.setattr(_config, "legacy_runs_roots", lambda: [tmp_path / "none", old])
    assert _study.legacy_layout_runs_dir("router", "s1") == old / "router" / "s1"


def test_a_workspace_runs_dir_that_exists_wins_over_old_runs(tmp_path, monkeypatch):
    new = tmp_path / "ws" / "runs" / "router" / "s1"
    new.mkdir(parents=True)
    old = tmp_path / "old"
    (old / "router" / "s1").mkdir(parents=True)
    monkeypatch.setattr(_config, "runs_dir", lambda repo, name: new)
    monkeypatch.setattr(_config, "legacy_runs_roots", lambda: [old])
    assert _study.legacy_layout_runs_dir("router", "s1") == new


def test_a_workspace_runs_dir_not_made_yet_is_still_the_answer(tmp_path, monkeypatch):
    new = tmp_path / "ws" / "runs" / "router" / "s1"
    monkeypatch.setattr(_config, "runs_dir", lambda repo, name: new)
    monkeypatch.setattr(_config, "legacy_runs_roots", lambda: [tmp_path / "old"])
    assert _study.legacy_layout_runs_dir("router", "s1") == new


# --- the owner file ------------------------------------------------------------------

def test_no_owner_file_is_none(tmp_path):
    assert _study.read_owner(tmp_path) is None


def test_an_owner_file_is_read(tmp_path):
    _study.write_json_atomic(_study.owner_file(tmp_path),
                             {"schema": _study.OWNER_SCHEMA, "study": "/cases/s1"})
    assert _study.read_owner(tmp_path) == {"schema": _study.OWNER_SCHEMA,
                                           "study": "/cases/s1"}
    text = _study.owner_file(tmp_path).read_text(encoding="utf-8")
    assert text.endswith("}\n")
    assert list(tmp_path.iterdir()) == [_study.owner_file(tmp_path)]


@pytest.mark.parametrize("text", ["{broken", "[1, 2]", '"s1"', "null"])
def test_an_owner_file_that_is_not_an_object_is_unreadable_not_an_owner(tmp_path, text):
    _study.owner_file(tmp_path).write_text(text, encoding="utf-8")
    assert _study.read_owner(tmp_path) == {
        "study": None, "unreadable": str(_study.owner_file(tmp_path))}


def test_an_owner_file_that_cannot_be_read_is_unreadable(tmp_path, monkeypatch):
    _study.owner_file(tmp_path).write_text("{}", encoding="utf-8")

    def refuse(self, *a, **kw):
        raise PermissionError("denied")
    monkeypatch.setattr(Path, "read_text", refuse)
    assert _study.read_owner(tmp_path) == {
        "study": None, "unreadable": str(_study.owner_file(tmp_path))}
