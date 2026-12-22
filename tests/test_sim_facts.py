"""`ascender sim facts`: what the pinned BLIS binary says about itself
(issue #209, phase 1).

Every test runs a fake `blis`: a small Python script that prints made-up
version, field list and router configs. No test reads lock.json's real
binary or the machine config: the lock entry is patched to one for the
fake, and the generated file goes to a temp folder. One opt-in test runs the real binary when
$ASCENDER_BLIS_BINARY names it, and skips otherwise.
"""
from __future__ import annotations

import io
import json
import os
import sys
import textwrap
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest

from ascender import cli
from ascender.investigation import doctor
from ascender.investigation import upstreams as U
from ascender.sim import facts as F

VERSION = {"inference_sim": "(devel)+" + "a" * 40,
           "engines": [{"kind": "vllm", "version": "0.0.1+test"}]}

FIELDS = {"kind": "FieldList", "engine": {"kind": "vllm", "version": "0.0.1+test"},
          "fields": [
              {"name": "max_num_seqs", "source": "config", "status": "modelled",
               "write_as": {"in": "engine", "path": "max_num_seqs"},
               "evidence": {"traces": ["made/up.json"]},
               "value_classes": {"type": "numeric", "thresholds": [{"value": 8}]},
               "estimation": {"rule": "leave_unset"}},
              {"name": "made_up_offload", "source": "config", "status": "not_modelled",
               "write_as": {"in": "none"}, "evidence": {"issue": "org/sim#1"},
               "estimation": {"rule": "none"}},
              {"name": "MADE_UP_ENV", "source": "env", "status": "proven_inert",
               "write_as": {"in": "none"}, "evidence": {"proof": "p"},
               "estimation": {"rule": "none"}}]}

ROUTER = {"router_module": "example.org/router", "version": "v0.0.1-test",
          "index": {"schema": 1, "policies": [{"name": "default"}]},
          "files": {"default.yaml": {"sha256": "b" * 64, "content": "kind: X\n"},
                    "other.yaml": {"sha256": "c" * 64, "content": "kind: Y\n"}}}

FAKE = textwrap.dedent('''\
    import json, os, sys
    from pathlib import Path
    VERSION, FIELDS, ROUTER = {version!r}, {fields!r}, {router!r}
    log = os.environ.get("FAKE_BLIS_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(sys.argv[1:]) + "\\n")
    mode = os.environ.get("FAKE_BLIS_MODE", "")
    a = sys.argv[1:]
    if a[:1] == ["version"]:
        print(json.dumps(VERSION))
    elif a[:1] == ["fields"]:
        if mode == "fail":
            print("Error: scenario refused: made-up reason", file=sys.stderr)
            sys.exit(1)
        if mode == "garbage":
            print("not json")
            sys.exit(0)
        d = Path(a[a.index("--scenarios") + 1]) / a[a.index("--scenario") + 1]
        if "model: model-x" not in d.read_text():
            print("Error: no model-x in the scenario", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(FIELDS))
    elif a[:1] == ["router-configs"]:
        print(json.dumps(ROUTER))
    else:
        sys.exit(3)
    ''')


def make_fake(tmp: Path, version=None) -> Path:
    p = tmp / "bin" / "blis-test"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"#!{sys.executable}\n" + FAKE.format(
        version=VERSION if version is None else version, fields=FIELDS, router=ROUTER))
    p.chmod(0o755)
    return p


def entry_for(binary: Path, version=None) -> dict:
    return {"ref": "v0.0.1", "commit": "a" * 40,
            "binary": {"file": "bin/blis-test"},
            "binaries": {U.blis_platform(): {"sha256": U.sha256_file(binary)}},
            "version": VERSION if version is None else version,
            "fields_scenario": {"engine": "vllm", "model": "model-x", "chip": "chip-y"},
            "generated": "blis-facts.json"}


@pytest.fixture()
def lock(tmp_path, monkeypatch):
    """A fake binary, a lock entry for it, and a temp folder next to the lock."""
    binary = make_fake(tmp_path / "apparatus")
    ent = entry_for(binary)
    up = tmp_path / "upstreams"
    up.mkdir()
    real = U.entry
    monkeypatch.setattr(U, "entry", lambda name: ent if name == "blis" else real(name))
    # The generated file goes to a temp folder, never next to the real lock.
    monkeypatch.setattr(F, "facts_path", lambda entry=None: up / "blis-facts.json")
    monkeypatch.delenv("FAKE_BLIS_MODE", raising=False)
    return {"binary": binary, "entry": ent, "dir": up, "root": tmp_path / "apparatus"}


def run_cli(*argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main(["sim", "facts", *argv])
    return rc, out.getvalue(), err.getvalue()


# --- build -----------------------------------------------------------------

def test_build_keeps_what_later_steps_need(lock, tmp_path, monkeypatch):
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_BLIS_LOG", str(log))
    doc = F.build(lock["binary"])
    assert doc["schema"] == F.SCHEMA
    assert doc["binary_sha256"] == U.blis_lock_sha256(lock["entry"])
    assert doc["ref"] == "v0.0.1" and doc["engine"]["kind"] == "vllm"
    names = [f["name"] for f in doc["fields"]]
    assert names == ["max_num_seqs", "made_up_offload", "MADE_UP_ENV"]
    first = doc["fields"][0]
    assert set(first) == set(F.FIELD_KEYS)          # estimation left out
    assert first["write_as"] == {"in": "engine", "path": "max_num_seqs"}
    assert first["value_classes"]["thresholds"] == [{"value": 8}]
    assert doc["fields"][1]["evidence"] == {"issue": "org/sim#1"}
    assert "value_classes" not in doc["fields"][1]
    rc = doc["router_configs"]
    assert rc["files"] == {"default.yaml": "b" * 64, "other.yaml": "c" * 64}
    assert rc["index"] == ROUTER["index"]
    calls = [json.loads(x) for x in log.read_text().splitlines()]
    assert [c[0] for c in calls] == ["version", "fields", "router-configs"]
    assert calls[0] == ["version", "--json"] and calls[2] == ["router-configs", "--json"]


def test_scenario_names_the_lock_engine_model_and_chip(lock):
    text = F.scenario_text()
    assert "engine: {kind: vllm}" in text
    assert "model: model-x" in text and "hardware: chip-y" in text
    assert "kind: Deployment" in text


def test_build_refuses_a_binary_that_is_not_the_pinned_one(lock, tmp_path):
    other = make_fake(tmp_path / "other", version={"other": True})
    with pytest.raises(F.FactsError, match="the lock pins"):
        F.build(other)
    with pytest.raises(F.FactsError, match="is not there"):
        F.build(tmp_path / "nope")


def test_build_refuses_a_version_other_than_the_lock(lock, monkeypatch):
    ent = dict(lock["entry"], version={"inference_sim": "something else"})
    with pytest.raises(F.FactsError, match="differs from the lock's blis.version"):
        F.build(lock["binary"], ent)


@pytest.mark.parametrize("mode,match", [("fail", "made-up reason"),
                                        ("garbage", "did not print JSON")])
def test_build_says_why_blis_failed(lock, monkeypatch, mode, match):
    monkeypatch.setenv("FAKE_BLIS_MODE", mode)
    with pytest.raises(F.FactsError, match=match):
        F.build(lock["binary"])


def test_build_refuses_an_unknown_shape(lock, monkeypatch):
    real = F._json
    monkeypatch.setattr(F, "_json", lambda b, *a: {} if a[0] == "router-configs"
                        else real(b, *a))
    with pytest.raises(F.FactsError, match="shape Ascender does not know"):
        F.build(lock["binary"])


# --- the saved file ----------------------------------------------------------

def test_saved_file_is_json_with_one_field_per_line_and_loads_back(lock):
    doc = F.build(lock["binary"])
    path = F.facts_path()
    F.write(doc, path)
    text = path.read_text()
    assert json.loads(text) == doc
    rows = [ln for ln in text.splitlines() if ln.startswith('  {"evidence"')]
    assert len(rows) == 3
    assert F.load() == doc


def test_load_refuses_missing_foreign_and_other_binary_files(lock):
    path = F.facts_path()
    with pytest.raises(F.FactsError, match="is missing; run `ascender sim facts`"):
        F.load()
    path.write_text("{not json")
    with pytest.raises(F.FactsError, match="can't be read"):
        F.load()
    path.write_text(json.dumps({"schema": "other/1"}))
    with pytest.raises(F.FactsError, match="is not a blis-facts/1 file"):
        F.load()
    path.write_text(json.dumps({"schema": F.SCHEMA, "binary_sha256": "1" * 64}))
    with pytest.raises(F.FactsError, match="came from BLIS binary 111111111111, but the "
                                           "lock pins"):
        F.load()


# --- the command -------------------------------------------------------------

def test_cli_writes_once_then_does_nothing_until_redo(lock, tmp_path, monkeypatch):
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_BLIS_LOG", str(log))
    rc, out, _ = run_cli("--binary", str(lock["binary"]))
    assert rc == 0 and out.startswith("wrote ")
    assert "3 fields (1 modelled, 1 not_modelled, 1 proven_inert)" in out
    assert "router example.org/router v0.0.1-test: 2 reference configs" in out
    assert len(log.read_text().splitlines()) == 3
    rc, out, _ = run_cli("--binary", str(lock["binary"]))
    assert rc == 0 and "nothing to do" in out
    assert len(log.read_text().splitlines()) == 3      # the binary did not run
    rc, out, _ = run_cli("--binary", str(lock["binary"]), "--redo", "--json")
    assert rc == 0 and json.loads(out)["written"] is True
    assert len(log.read_text().splitlines()) == 6


def test_cli_check_runs_nothing(lock, tmp_path, monkeypatch):
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_BLIS_LOG", str(log))
    rc, out, _ = run_cli("--check")
    assert rc == 1 and "is missing" in out
    F.write(F.build(lock["binary"]), F.facts_path())
    log.unlink()
    rc, out, _ = run_cli("--check", "--json")
    assert rc == 0 and json.loads(out)["ok"] is True
    assert not log.exists()


def test_cli_redoes_a_file_from_another_binary(lock):
    F.facts_path().write_text(json.dumps({"schema": F.SCHEMA, "binary_sha256": "1" * 64}))
    rc, out, _ = run_cli("--binary", str(lock["binary"]))
    assert rc == 0 and out.startswith("wrote ")
    assert F.load()["binary_sha256"] == U.blis_lock_sha256(lock["entry"])


def test_cli_finds_the_binary_under_the_apparatus_root(lock, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "config.yaml").write_text(f"blis_apparatus_root: {lock['root']}\n")
    monkeypatch.setenv("INVESTIGATION_CONFIG_HOME", str(cfg))
    rc, out, _ = run_cli()
    assert rc == 0 and out.startswith("wrote ")


def test_cli_refuses_with_no_binary_or_a_wrong_one(lock, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("INVESTIGATION_CONFIG_HOME", str(cfg))
    rc, _, err = run_cli()
    assert rc == 2 and "no blis_apparatus_root" in err
    (cfg / "config.yaml").write_text("blis_apparatus_root: [unclosed\n")
    rc, _, err = run_cli()
    assert rc == 2 and "machine config" in err
    other = make_fake(tmp_path / "other", version={"other": True})
    rc, _, err = run_cli("--binary", str(other))
    assert rc == 2 and "the lock pins" in err
    assert not F.facts_path().exists()


# --- doctor ------------------------------------------------------------------

def test_doctor_reports_the_pinned_binary(lock, tmp_path):
    info = doctor.blis_binary_info(None)
    assert info["problem"] == "no blis_apparatus_root in the machine config"
    info = doctor.blis_binary_info(tmp_path / "empty")
    assert not info["present"] and "is not there" in info["problem"]
    info = doctor.blis_binary_info(lock["root"])
    assert info["present"] and info["sha256_ok"] and info["facts_ok"] is False
    assert info["tag"] == "v0.0.1" and "ascender sim facts" in info["problem"]
    F.write(F.build(lock["binary"]), F.facts_path())
    info = doctor.blis_binary_info(lock["root"])
    assert info["facts_ok"] and info["problem"] is None
    lock["binary"].write_text(lock["binary"].read_text() + "# changed\n")
    info = doctor.blis_binary_info(lock["root"])
    assert info["sha256_ok"] is False and "not the pinned BLIS binary" in info["problem"]


def test_doctor_survives_an_unreadable_lock(monkeypatch):
    def boom(name):
        raise U.UpstreamError("no lock")
    monkeypatch.setattr(U, "entry", boom)
    info = doctor.blis_binary_info("/anywhere")
    assert info["problem"].startswith("no BLIS pin in references/upstreams/lock.json")


# --- opt-in: the real binary -------------------------------------------------

@pytest.mark.skipif(not os.environ.get("ASCENDER_BLIS_BINARY"),
                    reason="set ASCENDER_BLIS_BINARY to the pinned BLIS binary to run")
def test_the_real_binary_gives_the_shape_the_code_reads(tmp_path, monkeypatch):
    """Runs the pinned binary once (it takes about a second) and checks the
    facts have the shape later steps read. Writes only under tmp_path."""
    monkeypatch.setattr(F, "facts_path", lambda entry=None: tmp_path / "blis-facts.json")
    doc = F.build(Path(os.environ["ASCENDER_BLIS_BINARY"]).expanduser())
    statuses = {f["status"] for f in doc["fields"]}
    assert statuses <= {"modelled", "not_modelled", "proven_inert", "inert_unproven"}
    assert "modelled" in statuses
    by = {f["name"]: f for f in doc["fields"]}
    assert by["max_num_batched_tokens"]["write_as"]["in"] == "engine"
    assert doc["router_configs"]["files"]
    F.write(doc, F.facts_path())
    assert F.load() == doc
