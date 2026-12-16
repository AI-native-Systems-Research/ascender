"""The name swap (Phase 1 step 9): scripts/swap_names.py, on made-up maps
only. No real name is written here."""
from __future__ import annotations

import gzip
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "swap_names.py"


def _load_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("swap_names", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("swap_names", mod)      # the dataclass looks itself up
    spec.loader.exec_module(mod)
    return mod


names = _load_script()

PAIRS = (("acme-prod", "zz-fake"), ("acme", "zzx"), ("hostname.corp.test", "host.invalid"))


def _map() -> names.NameMap:
    return names.NameMap(PAIRS)


def test_the_longest_name_wins_and_the_swap_undoes_exactly():
    nm = _map()
    text = 'namespace="acme-prod", pool="acme", url=https://hostname.corp.test:9091'
    made = nm.to_made_up(text)
    assert made == 'namespace="zz-fake", pool="zzx", url=https://host.invalid:9091'
    assert nm.to_real(made) == text
    assert nm.real_in(text) == ["acme-prod", "acme", "hostname.corp.test"]
    assert nm.real_in(made) == []


def test_objects_are_swapped_keys_and_all():
    nm = _map()
    obj = {"acme": ["acme-prod", 1, None], "n": {"k": "acme"}}
    assert nm.obj_to_made_up(obj) == {"zzx": ["zz-fake", 1, None], "n": {"k": "zzx"}}
    assert nm.obj_to_real(nm.obj_to_made_up(obj)) == obj


@pytest.mark.parametrize("pairs", [
    (("a", "x"), ("b", "x")),            # one made-up name for two real ones
    (("a", "x"), ("a", "y")),            # one real name twice
    (("acme", "acme-fake"),),            # the made-up name holds the real one
    (("acme", ""),),
])
def test_a_map_that_cannot_be_undone_is_refused(pairs):
    with pytest.raises(names.NameMapError):
        names.NameMap(pairs)


def _write_map(path: Path) -> Path:
    lines = ["schema: name-map/1", "names:"]
    lines += [f'  - {{real: "{r}", made_up: "{m}"}}' for r, m in PAIRS]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_the_map_file_loads_and_a_bad_one_says_why(tmp_path):
    nm = names.load(_write_map(tmp_path / "name-map.yaml"))
    assert nm.pairs == PAIRS
    (tmp_path / "bad.yaml").write_text("schema: other\n")
    with pytest.raises(names.NameMapError, match="not a name-map/1 file"):
        names.load(tmp_path / "bad.yaml")
    assert names.for_workspace(tmp_path / "nowhere") is None
    assert names.for_workspace(None) is None


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *args], cwd=str(cwd),
                          capture_output=True, text=True, timeout=60, check=False)


def test_the_script_swaps_scans_and_refuses(tmp_path):
    m = _write_map(tmp_path / "name-map.yaml")
    data = tmp_path / "data"
    data.mkdir()
    (data / "a.json").write_text('{"ns": "acme-prod"}\n')
    with gzip.open(data / "b.json.gz", "wt") as f:
        f.write("acme\n")
    (data / "c.txt").write_text("acme and zzx\n")       # zzx is already there: refused
    done = _run("--map", str(m), "scan", str(data), cwd=tmp_path)
    assert done.returncode == 1 and "3 file(s) hold a real name" in done.stdout
    done = _run("--map", str(m), "to-made-up", str(data), cwd=tmp_path)
    assert done.returncode == 1 and "REFUSED" in done.stdout and "c.txt" in done.stdout
    assert (data / "a.json").read_text() == '{"ns": "zz-fake"}\n'
    assert gzip.decompress((data / "b.json.gz").read_bytes()) == b"zzx\n"
    assert (data / "c.txt").read_text() == "acme and zzx\n"


def test_check_compares_with_a_git_revision_after_swapping_back(tmp_path):
    """`check` reads git at a revision; here a throwaway repo under tmp."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "swap_names.py").write_text(SCRIPT.read_text())
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "acme").mkdir()
    (repo / "acme" / "out.json").write_text('{"pool": "acme"}\n')
    (repo / "keep.txt").write_text("acme\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "real"], check=True)
    (repo / "zzx").mkdir()
    (repo / "zzx" / "out.json").write_text('{"pool": "zzx"}\n')
    (repo / "keep.txt").write_text("zzx moved\n")
    m = _write_map(tmp_path / "name-map.yaml")
    env_root = [sys.executable, "-B", str(repo / "scripts" / "swap_names.py"), "--map", str(m)]
    import os
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    done = subprocess.run([*env_root, "check", "--against", "HEAD", str(repo / "zzx" / "out.json"),
                           str(repo / "keep.txt")], capture_output=True, text=True, env=env,
                          timeout=60, check=False)
    assert "same zzx/out.json" in done.stdout, done.stdout + done.stderr
    assert "DIFF keep.txt" in done.stdout
    assert done.returncode == 1


# --------------------------------------------------------------------------- #
# In-process runs, so coverage measures scripts/swap_names.py itself (the
# check test above runs a copy of the script in a throwaway repo).
# --------------------------------------------------------------------------- #

def _git_repo(path: Path) -> list[str]:
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t.invalid"]
    path.mkdir(parents=True)
    subprocess.run([*git, "init", "-q"], check=True)
    return git


def test_check_says_same_diff_new_and_where_a_file_first_differs(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    git = _git_repo(repo)
    (repo / "acme").mkdir()
    (repo / "acme" / "out.json").write_text('{"pool": "acme"}\n')
    (repo / "acme" / "rows.txt.gz").write_bytes(gzip.compress(b"acme-prod 1\n"))
    (repo / "blob.bin").write_bytes(b"\xff\xfe real")
    (repo / "short.txt").write_text("acme ab\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "real"], check=True)
    (repo / "zzx").mkdir()
    (repo / "zzx" / "out.json").write_text('{"pool": "zzx"}\n')          # same once swapped back
    (repo / "zzx" / "rows.txt.gz").write_bytes(gzip.compress(b"zz-fake 1\n"))
    (repo / "blob.bin").write_bytes(b"\xff\xfe other")                   # not text: bytes compared
    (repo / "short.txt").write_text("zzx aX\n")                         # differs at byte 6
    (repo / "added.txt").write_text("zzx\n")                            # not at the revision
    monkeypatch.setattr(names, "ROOT", repo)
    m = _write_map(tmp_path / "name-map.yaml")
    rc = names.main(["--map", str(m), "check", "--against", "HEAD", str(repo / "zzx"),
                     str(repo / "blob.bin"), str(repo / "short.txt"), str(repo / "added.txt")])
    out = capsys.readouterr().out
    assert rc == 1
    assert "same zzx/out.json" in out and "same zzx/rows.txt.gz" in out
    assert "DIFF blob.bin\n" in out                       # no byte offset for a binary file
    assert "DIFF short.txt (first difference at byte 6)" in out
    assert "NEW  added.txt (no added.txt at HEAD)" in out
    assert out.rstrip().endswith("2 same, 2 differ, 1 new (against HEAD)")


def test_check_is_clean_when_every_file_matches(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    git = _git_repo(repo)
    (repo / "keep.txt").write_text("acme\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "real"], check=True)
    (repo / "keep.txt").write_text("zzx\n")
    monkeypatch.setattr(names, "ROOT", repo)
    m = _write_map(tmp_path / "name-map.yaml")
    assert names.main(["--map", str(m), "check", "--against", "HEAD", str(repo / "keep.txt")]) == 0
    assert "1 same, 0 differ, 0 new" in capsys.readouterr().out


def test_to_made_up_renames_paths_that_hold_a_real_name(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "acme-prod").mkdir()
    (tmp_path / "acme-prod" / "out.json").write_text('{"pool": "acme"}\n')
    (tmp_path / "acme-prod" / "pic.bin").write_bytes(b"\xff\xfe")      # not text: renamed only
    (tmp_path / "acme-prod" / "plain.txt").write_text("no name\n")      # text unchanged: renamed only
    m = _write_map(tmp_path / "name-map.yaml")
    assert names.main(["--map", str(m), "to-made-up", "acme-prod"]) == 0
    out = capsys.readouterr().out
    assert "renamed acme-prod/out.json -> zz-fake/out.json" in out
    assert "renamed acme-prod/pic.bin -> zz-fake/pic.bin" in out
    assert "renamed acme-prod/plain.txt -> zz-fake/plain.txt" in out
    assert "1 file(s) rewritten, 0 refused" in out
    assert (tmp_path / "zz-fake" / "out.json").read_text() == '{"pool": "zzx"}\n'
    assert (tmp_path / "zz-fake" / "pic.bin").read_bytes() == b"\xff\xfe"
    assert not (tmp_path / "acme-prod" / "out.json").exists()


def test_scan_finds_a_real_name_in_a_file_name_and_says_none_when_clean(tmp_path, capsys):
    m = _write_map(tmp_path / "name-map.yaml")
    (tmp_path / "acme.bin").write_bytes(b"\xff\xfe")                   # name only, not text
    assert names.main(["--map", str(m), "scan", str(tmp_path / "acme.bin")]) == 1
    assert "acme.bin: 1 real name(s)" in capsys.readouterr().out
    (tmp_path / "clean.txt").write_text("zzx only\n")
    assert names.main(["--map", str(m), "scan", str(tmp_path / "clean.txt")]) == 0
    assert capsys.readouterr().out == "0 file(s) hold a real name\n"


def test_a_path_that_is_not_there_stops_the_run(tmp_path):
    m = _write_map(tmp_path / "name-map.yaml")
    with pytest.raises(SystemExit, match="not found: .*nowhere"):
        names.main(["--map", str(m), "scan", str(tmp_path / "nowhere")])


def test_the_default_map_is_the_workspace_one(tmp_path, monkeypatch, capsys):
    from detectors.core import facts
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "clean.txt").write_text("zzx\n")
    monkeypatch.setenv(facts.WORKSPACE_ENV, str(ws))
    with pytest.raises(SystemExit, match="no name map: pass --map"):
        names.main(["scan", str(ws / "clean.txt")])
    _write_map(ws / names.MAP_FILE)
    assert names.main(["scan", str(ws / "clean.txt")]) == 0
    assert "0 file(s) hold a real name" in capsys.readouterr().out


def test_no_workspace_to_find_a_map_in_stops_the_run(tmp_path, monkeypatch):
    from detectors.core import facts
    monkeypatch.delenv(facts.WORKSPACE_ENV, raising=False)
    monkeypatch.setattr(facts, "WORKSPACES_HOME", tmp_path / "no-workspaces")
    with pytest.raises(SystemExit, match="no workspace found"):
        names.main(["scan", str(tmp_path)])


def test_a_map_file_that_cannot_be_read_or_has_a_bad_entry_says_why(tmp_path):
    with pytest.raises(names.NameMapError, match="cannot read the name map"):
        names.load(tmp_path / "missing.yaml")
    (tmp_path / "broken.yaml").write_text("names: [\n")
    with pytest.raises(names.NameMapError, match="cannot read the name map"):
        names.load(tmp_path / "broken.yaml")
    (tmp_path / "entry.yaml").write_text("schema: name-map/1\nnames:\n  - {real: acme}\n")
    with pytest.raises(names.NameMapError, match=r"names\[0\] needs `real` and `made_up`"):
        names.load(tmp_path / "entry.yaml")


def test_an_empty_map_changes_nothing():
    nm = names.NameMap(())
    assert nm.to_made_up("acme") == "acme" and nm.to_real("zzx") == "zzx"
    assert _map().made_up_names == ["zz-fake", "zzx", "host.invalid"]


def test_a_failed_write_leaves_the_file_and_no_temp_file(tmp_path, monkeypatch):
    import os
    target = tmp_path / "out.txt"
    target.write_text("old\n")

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        names.write_text(target, "new\n")
    assert target.read_text() == "old\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.txt"]


def test_a_new_file_is_written_without_copying_a_mode(tmp_path):
    names.write_text(tmp_path / "new.txt", "zzx\n")
    assert (tmp_path / "new.txt").read_text() == "zzx\n"
