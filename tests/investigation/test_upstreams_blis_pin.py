"""upstreams.py: the BLIS pin check's refusals, in-process.

blis_pinned_sha256 and blis_pin_problems are the one check every reader
uses to decide which BLIS binary may run. tests/test_sim_install.py reaches
them through a real install. These tests call the check directly, with a
made-up lock entry and apparatus root in tmp_path, and pin each way it
refuses: no root, no record, a record that is not JSON or not a record, a
record with no sha256 or of another build, a binary with another hash, a
missing binary. They also pin blis_binary's lookup by sha256,
blis_binary_path, and the Rosetta probe. Nothing here reads the machine
config, the network or a real workspace.

blis_platform itself is left out: tests/conftest.py replaces it in every
test, so its one-line body is never run in-process.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
from pathlib import Path

import pytest

from ascender.investigation import _config
from ascender.investigation import upstreams as U

PLATFORM = "linux/made-up"
COMMIT = "a" * 40
VERSION = {"inference_sim": "(devel)+made-up"}
BINARY = "bin/blis-made-up"


def lock_entry(**binaries) -> dict:
    return {"commit": COMMIT, "version": VERSION, "binary": {"file": BINARY},
            "binaries": binaries}


@pytest.fixture
def root(tmp_path, monkeypatch):
    """An apparatus root holding a made-up binary, on a made-up platform."""
    monkeypatch.setattr(U, "blis_platform", lambda: PLATFORM)
    target = tmp_path / BINARY
    target.parent.mkdir(parents=True)
    target.write_bytes(b"made-up blis\n")
    return tmp_path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_record(root: Path, **over) -> Path:
    rec = {"schema": U.INSTALL_RECORD_SCHEMA, "platform": PLATFORM, "commit": COMMIT,
           "version": VERSION, "sha256": sha(root / BINARY)}
    rec.update(over)
    path = U.blis_record_path(root / BINARY)
    path.write_text(json.dumps(rec))
    return path


# --- the install record -------------------------------------------------------

def test_a_good_record_is_accepted(root):
    write_record(root)
    rec, why = U.blis_install_record(root, lock_entry())
    assert why is None and rec["sha256"] == sha(root / BINARY)
    assert U.blis_pinned_sha256(root, lock_entry()) == (sha(root / BINARY), "install record")
    assert U.blis_pin_problems(root / BINARY, root, lock_entry()) == []


@pytest.mark.parametrize("given", [None, ""])
def test_no_root_is_refused(given):
    assert U.blis_install_record(given, lock_entry()) == (
        None, "no blis_apparatus_root in the machine config")


def test_an_unreadable_machine_config_means_no_root(monkeypatch):
    def broken(*a, **k):
        raise OSError("made-up: unreadable")
    monkeypatch.setattr(_config, "load_machine_config", broken)
    assert U._machine_root() is None
    rec, why = U.blis_install_record(ent=lock_entry())
    assert rec is None and "no blis_apparatus_root" in why


def test_the_root_comes_from_the_machine_config_by_default(root, monkeypatch):
    monkeypatch.setattr(_config, "load_machine_config",
                        lambda *a, **k: {"blis_apparatus_root": str(root)})
    write_record(root)
    rec, why = U.blis_install_record(ent=lock_entry())
    assert why is None and rec["platform"] == PLATFORM


def test_no_record_is_refused_and_names_the_command(root):
    rec, why = U.blis_install_record(root, lock_entry())
    assert rec is None
    assert "no install record blis-made-up.install.json" in why
    assert "ascender sim install" in why


@pytest.mark.parametrize("text", ["{not json", ""])
def test_a_record_that_is_not_json_is_refused(root, text):
    U.blis_record_path(root / BINARY).write_text(text)
    rec, why = U.blis_install_record(root, lock_entry())
    assert rec is None and "can't be read" in why


@pytest.mark.parametrize("data", [["a list"], {"schema": "blis-install/0"}, {}])
def test_a_record_of_another_schema_is_refused(root, data):
    U.blis_record_path(root / BINARY).write_text(json.dumps(data))
    rec, why = U.blis_install_record(root, lock_entry())
    assert rec is None and f"is not a {U.INSTALL_RECORD_SCHEMA} record" in why


@pytest.mark.parametrize("key,value", [("platform", "darwin/made-up"),
                                       ("commit", "b" * 40), ("version", {"other": 1})])
def test_a_record_of_another_build_is_refused(root, key, value):
    write_record(root, **{key: value})
    rec, why = U.blis_install_record(root, lock_entry())
    assert rec is None and f"records another {key} than the lock's" in why
    assert "--redo" in why


@pytest.mark.parametrize("bad", [None, "", "abc", "A" * 64, "g" * 64, "a" * 63, "a" * 65])
def test_a_record_with_no_good_sha256_is_refused(root, bad):
    write_record(root, sha256=bad)
    rec, why = U.blis_install_record(root, lock_entry())
    assert rec is None and why.endswith("holds no sha256")
    want, where = U.blis_pinned_sha256(root, lock_entry())
    assert want is None
    assert f"no BLIS sha256 for this platform ({PLATFORM})" in where
    assert "holds no sha256" in where
    problems = U.blis_pin_problems(root / BINARY, root, lock_entry())
    assert len(problems) == 1 and "can't be checked" in problems[0]


# --- the lock hash, and the check on the binary ------------------------------

def test_a_lock_hash_for_this_platform_wins_over_any_record(root):
    good = sha(root / BINARY)
    ent = lock_entry(**{PLATFORM: {"sha256": good.upper()}})
    assert U.blis_lock_sha256(ent) == good
    assert U.blis_pinned_sha256(root, ent) == (good, "lock")    # no record needed
    assert U.blis_pin_problems(root / BINARY, root, ent) == []
    write_record(root, sha256="0" * 64)
    assert U.blis_pinned_sha256(root, ent) == (good, "lock")


def test_a_lock_hash_for_another_platform_does_not_count(root):
    ent = lock_entry(**{"darwin/made-up": {"sha256": "0" * 64}})
    assert U.blis_lock_sha256(ent) is None
    assert U.blis_lock_sha256(ent, "darwin/made-up") == "0" * 64
    assert U.blis_lock_sha256(dict(ent, binaries=None)) is None
    assert U.blis_lock_sha256(lock_entry(**{PLATFORM: {"sha256": ""}})) is None


def test_a_binary_with_another_hash_is_refused(root):
    ent = lock_entry(**{PLATFORM: {"sha256": "0" * 64}})
    problems = U.blis_pin_problems(root / BINARY, root, ent)
    assert problems == [f"{root / BINARY} has sha256 {sha(root / BINARY)[:12]}, "
                        f"the lock pins {'0' * 12}"]


def test_a_missing_binary_is_refused_and_names_the_command(root):
    (root / BINARY).unlink()
    problems = U.blis_pin_problems(root / BINARY, root, lock_entry())
    assert len(problems) == 1
    assert "is not there" in problems[0] and "ascender sim install" in problems[0]


def test_a_folder_in_the_binary_s_place_is_not_the_binary(root):
    (root / BINARY).unlink()
    (root / BINARY).mkdir()
    assert "is not there" in U.blis_pin_problems(root / BINARY, root, lock_entry())[0]


def test_sha256_file_reads_a_file_larger_than_one_chunk(tmp_path):
    path = tmp_path / "big"
    data = b"x" * ((1 << 20) + 7)
    path.write_bytes(data)
    assert U.sha256_file(path) == hashlib.sha256(data).hexdigest()


# --- the lookups --------------------------------------------------------------

def test_blis_binary_finds_the_locked_build_by_sha256(monkeypatch):
    builds = {"darwin/made-up": {"sha256": "AB" * 32}, "linux/made-up": {"sha256": "cd" * 32}}
    monkeypatch.setattr(U, "entry", lambda name: {"binaries": builds})
    assert U.blis_binary("ab" * 32) == ("darwin/made-up", builds["darwin/made-up"])
    assert U.blis_binary("sha256:" + "CD" * 32) == ("linux/made-up", builds["linux/made-up"])
    assert U.blis_binary("ef" * 32) is None
    monkeypatch.setattr(U, "entry", lambda name: {})
    assert U.blis_binary("ab" * 32) is None


def test_blis_binary_path_is_the_lock_file_under_the_root(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "entry", lambda name: {"binary": {"file": BINARY}})
    assert U.blis_binary_path(None) is None
    assert U.blis_binary_path("") is None
    assert U.blis_binary_path(tmp_path) == tmp_path / BINARY
    monkeypatch.setenv("HOME", str(tmp_path))
    assert U.blis_binary_path("~/apparatus") == tmp_path / "apparatus" / BINARY


# --- the platform -------------------------------------------------------------

def test_an_x86_mac_asks_rosetta_only_when_not_told(monkeypatch):
    asked = []
    monkeypatch.setattr(U, "_rosetta", lambda: asked.append(1) or True)
    assert U.native_platform("darwin", "x86_64") == "darwin/arm64"
    monkeypatch.setattr(U, "_rosetta", lambda: asked.append(1) or False)
    assert U.native_platform("darwin", "x86_64") == "darwin/amd64"
    assert len(asked) == 2
    assert U.native_platform("linux", "x86_64") == "linux/amd64"
    assert U.native_platform("darwin", "arm64") == "darwin/arm64"
    assert len(asked) == 2                      # only darwin on amd64 asks
    assert U.native_platform("win32", "AMD64", translated=False) == "windows/amd64"
    assert U.native_platform("plan9", "made-up", translated=False) == "plan9/made-up"


class _FakeLibc:
    def __init__(self, rc, value):
        self.rc, self.value = rc, value

    def sysctlbyname(self, name, val, size, new, newlen):
        assert name == b"sysctl.proc_translated"
        ctypes.cast(val, ctypes.POINTER(ctypes.c_int)).contents.value = self.value
        return self.rc


@pytest.mark.parametrize("rc,value,want", [(0, 1, True), (0, 0, False), (-1, 1, False)])
def test_rosetta_reads_the_sysctl(monkeypatch, rc, value, want):
    monkeypatch.setattr(ctypes, "CDLL", lambda name: _FakeLibc(rc, value))
    assert U._rosetta.__wrapped__() is want


def test_no_such_sysctl_means_not_rosetta(monkeypatch):
    def no_libc(name):
        raise OSError("made-up: no libc")
    monkeypatch.setattr(ctypes, "CDLL", no_libc)
    assert U._rosetta.__wrapped__() is False
    monkeypatch.setattr(ctypes, "CDLL", lambda name: object())     # no sysctlbyname
    assert U._rosetta.__wrapped__() is False
