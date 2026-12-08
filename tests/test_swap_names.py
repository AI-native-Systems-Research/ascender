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
