"""The local pre-push check (scripts/check_no_real_values.py), on made-up
workspaces in temp folders only. Every value here is invented for this test.

Git runs with an empty global config, so a hooks folder set there is never
read or written.
"""
from __future__ import annotations

import gzip
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_no_real_values.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_no_real_values", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("check_no_real_values", mod)    # the dataclasses look it up
    spec.loader.exec_module(mod)
    return mod


chk = _load()

#: The invented "real" values the made-up workspace holds.
REAL = ("zq-cluster-7", "zqx", "zq-serving", "zqpool", "zq-ip-prefill", "zq-ip-decode",
        "zq-model-server", "zorg/Zmodel-9.9-fp8", "FAKECO-Z900-96GB-HBM9", "zq-router-v7x1",
        "zq-epp-r990101b", "prom.zq.corp.invalid", "10.99.88.77", "4321.5", "2031-05-06")

CLUSTER = """\
cluster_id: zq-cluster-7
prometheus:
  url: https://prom.zq.corp.invalid:9091
  token_file: ~/token
kubernetes:
  context: zq-serving/api-zq-corp-invalid:6443/admin
  server: https://10.99.88.77:6443
pools:
- id: zqpool
  namespace: zq-serving
  server_label: {name: app, value: zq-model-server}
  inference_pool: [zq-ip-prefill, zq-ip-decode]
  model: zorg/Zmodel-9.9-fp8
  gpu_type: FAKECO-Z900-96GB-HBM9
  expected_servers: 42
  expected_pods: {prefill: 12, decode: 30, epp: 2, proxy: 5}
epps:
- {name: zq-router-v7x1, pool: zqpool, role: active}
- {name: zq-epp-r990101b, pool: zqpool, role: spare}
"""

FITTED = """\
schema: fitted/1
pools:
  zqpool:
    # recon 2031-05-06: observed 4321.5 series a minute
    # owner approved the levels 2031-05-07 (a decision, not a check)
    # the owner's plan was checked and accepted 2031-05-09 (still a decision)
    # the replay on 20310508 was verified by hand
    levels: {warn_above: 0.875, crit_above: 1234567}
"""


@pytest.fixture(autouse=True)
def _plain_git(tmp_path_factory, monkeypatch):
    empty = tmp_path_factory.mktemp("gitconfig") / "config"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "test@example.invalid")


@pytest.fixture
def ws(tmp_path) -> Path:
    w = tmp_path / "workspace"
    (w / "rules").mkdir(parents=True)
    (w / "baselines" / "zqpool").mkdir(parents=True)
    (w / "cost-models").mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    (w / "name-map.yaml").write_text(
        "schema: name-map/1\nnames:\n"
        "- {real: zq-cluster-7, made_up: maple-test}\n"
        "- {real: zqx, made_up: oakish}\n")
    (w / "rules" / "fitted.yaml").write_text(FITTED)
    (w / "baselines" / "zqpool" / "rule-pack.yaml").write_text(
        "schema: baselines/1\npool: zqpool\nrules: {}\n")
    (w / "cost-models" / "zqpool.yaml").write_text("traffic: {rps: 7.5}\n")
    return w


@pytest.fixture
def values(ws):
    return chk.real_values(ws)


def _kinds(values, text: str) -> list[str]:
    return sorted({h.kind for h in chk.search_text(values, "f", text)})


@pytest.mark.parametrize("text, kinds", [
    ("cluster: ZQ-CLUSTER-7", ["name"]),
    ("ns=zq-serving-extra", ["name"]),              # a long name matches inside a word
    ("pool zqx-serving and Zqx", ["name"]),          # a short one at word edges, any case
    ("zqxa or azqx", []),                            # ... but not inside a word
    ("ip pools zq-ip-prefill", ["name"]),
    ("label zq-model-server", ["name"]),
    ("url https://prom.zq.corp.invalid:9091", ["host"]),
    ("a sibling api.zq.corp.invalid", ["host"]),     # the domains the host sits in
    ("server 10.99.88.77:6443", ["ip"]),
    ("not 10.99.88.7 or 110.99.88.77", []),
    ("model zorg/Zmodel-9.9-fp8", ["model"]),
    ("a pool named zmodel", ["model"]),              # a part of the model's name
    ("quantized to fp8", []),                         # ... but not a format word
    ("gpu FAKECO-Z900-96GB-HBM9", ["gpu"]),
    ("cost.z900_usd_per_gpu_hour", ["gpu"]),        # the GPU model part
    ("a 96GB card", []),                             # a size is not the model
    ("epp zq-router-v7x1", ["epp", "epp-version"]),
    ("image tag r990101b", ["epp-version"]),
])
def test_each_kind_of_value_is_found(values, text, kinds):
    assert _kinds(values, text) == kinds


@pytest.mark.parametrize("text, hit", [
    ("expected_pods: {prefill: 12, decode: 30}", True),
    ("30 decode pods", True),
    ("prefill_pods = 12", True),
    ("a pool of 42 servers", True),
    ("expected_servers: 42", True),
    ("prefill: 120, decode: 3.0", False),
    ("epp: 2", False),                               # counts below 3 tell nothing
    ("prefill\n12", False),                          # not on one line
    ("12 apples and a long way off before prefill", False),
])
def test_the_shape_is_found_only_as_a_role_with_its_count(values, text, hit):
    assert (_kinds(values, text) == ["shape"]) is hit


@pytest.mark.parametrize("text, hit", [
    ("rate 4321.5", True),
    ("rate 4321.50 per minute.", True),              # the same value
    ("v4321.5", False),
    ("4321.6", False),
    ("0.875", False),                                # 3 significant digits: too common
    ("crit 1234567", True),
    ("year 2031", False),
])
def test_measurements_match_by_value(values, text, hit):
    assert (_kinds(values, text) == ["measurement"]) is hit


def test_only_the_date_of_a_check_counts_and_only_on_a_check_line(ws, values):
    assert _kinds(values, "observed on 2031-05-06") == ["date"]
    assert _kinds(values, "the recon day 20310506") == ["date"]
    assert _kinds(values, "replay 2031-05-08") == ["date"]          # written 20310508 there
    assert _kinds(values, "day = '2031-05-06'") == []                # a test day, no check
    assert _kinds(values, "verified 2031-05-07") == []               # a decision date
    every = chk.real_values(ws, all_dates=True)
    assert _kinds(every, "day = '2031-05-06'") == ["date"]
    assert _kinds(every, "approved 2031-05-07") == ["date"]
    # A date without dashes in the fact file is a date, not a measurement.
    assert not any(chk._compact_date(n) for n in values.numbers)


def test_a_decision_or_a_pin_is_no_check_even_with_a_check_word(ws, values):
    """Our own days say nothing about a cluster (owner, 2026-12-04), so a
    check word beside one does not make it a check date — on the line the
    fact file supplies it on, or on the line searched."""
    # The fitting's line has both "checked" and the owner's decision: the day
    # it names is never a real check date, whatever line it is searched on.
    assert _kinds(values, "observed 2031-05-09") == []
    for line in ("the owner decided it, measured 2031-05-06",
                 "built and checked 2031-05-06",
                 '"verified_on": "2031-05-06",   # the upstream pin',
                 "*Amendment, accepted by the owner, verified 2031-05-06*"):
        assert _kinds(values, line) == [], line
    # A pinned upstream says what it pinned a line or two above its date.
    assert _kinds(values, '"verified_against": "repo@abc"\n"checked": "2031-05-06"') == []
    assert _kinds(values, "the locked commit\n\n\nobserved 2031-05-06") == []
    # ... but a lock in the code is not a pin, so it hides nothing.
    assert _kinds(values, "lock = threading.Lock()\nmeasured 2031-05-06") == ["date"]
    assert _kinds(values, "with self._lock:\n    pass\nobserved 2031-05-06") == ["date"]
    # The same day with no decision word is still a check date, and a
    # decision too far above does not excuse it.
    assert _kinds(values, "measured 2031-05-06") == ["date"]
    assert _kinds(values, "the owner decided\n\n\n\nmeasured 2031-05-06") == ["date"]
    # --all-dates counts them all, so nothing is hidden from a deeper look.
    every = chk.real_values(ws, all_dates=True)
    assert _kinds(every, "the owner decided it 2031-05-09") == ["date"]


def test_generic_words_from_the_workspace_are_not_values(values):
    assert _kinds(values, "role: prefill; label app; context admin") == []


def _run(args, capsys, cwd: Path, monkeypatch, stdin=None):
    monkeypatch.chdir(cwd)
    code = chk.main(args, stdin=stdin)
    out = capsys.readouterr()
    return code, out.out + out.err


def test_the_output_names_file_line_and_kind_never_the_value(ws, tmp_path, capsys,
                                                               monkeypatch):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.txt").write_text("ok\nhost prom.zq.corp.invalid\nrate 4321.5\n")
    (tree / "notes-zq-cluster-7.md").write_text("nothing here\n")
    with gzip.open(tree / "b.json.gz", "wt") as f:
        f.write('{\n"ns": "zq-serving"\n}\n')
    (tree / "clean.txt").write_text("maple-test oakish 12 apples\n")
    code, out = _run(["--workspace", str(ws), str(tree)], capsys, tmp_path, monkeypatch)
    assert code == 1
    assert "tree/a.txt:2: host" in out
    assert "tree/a.txt:3: measurement" in out
    assert "tree/b.json.gz:2: name" in out                           # unzipped
    assert "tree/notes-<name>.md (file name): name" in out           # the name masked
    assert "clean.txt" not in out
    assert "4 hit(s) in 3 file(s): name 2, host 1, measurement 1" in out
    low = out.lower()
    assert [v for v in REAL if v.lower() in low] == []


def test_a_clean_tree_passes(ws, tmp_path, capsys, monkeypatch):
    (tmp_path / "x.txt").write_text("maple-test, 12 apples, 2031\n")
    code, out = _run(["--workspace", str(ws), str(tmp_path / "x.txt")], capsys, tmp_path,
                     monkeypatch)
    assert (code, out.strip()) == (0, "no real value found")


def test_no_workspace_means_the_check_cannot_run(tmp_path, capsys, monkeypatch):
    # The root conftest points $ASCENDER_WORKSPACE at an empty folder.
    code, out = _run([str(tmp_path)], capsys, tmp_path, monkeypatch)
    assert code == 2 and "cannot run" in out
    (tmp_path / "w").mkdir()
    code, out = _run(["--workspace", str(tmp_path / "w"), str(tmp_path)], capsys, tmp_path,
                     monkeypatch)
    assert code == 2 and "no cluster.yaml" in out


# --------------------------------------------------------------------------- #
# Git: the tracked files, the pre-push hook and its install
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True, timeout=60)
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / "README.md").write_text("made-up only: maple-test\n")
    _git(r, "add", "README.md")
    _git(r, "commit", "-q", "-m", "start")
    return r


def test_with_no_paths_every_tracked_file_is_searched(ws, repo, capsys, monkeypatch):
    (repo / "tracked.txt").write_text("ns zq-serving\n")
    _git(repo, "add", "tracked.txt")
    (repo / "untracked.txt").write_text("ns zq-serving\n")
    code, out = _run(["--workspace", str(ws)], capsys, repo, monkeypatch)
    assert code == 1
    assert "tracked.txt:1: name" in out and "untracked.txt" not in out


def test_pre_push_checks_every_new_commit_its_message_and_the_tip(ws, repo, capsys,
                                                                  monkeypatch):
    start = _git(repo, "rev-parse", "HEAD")
    (repo / "leak.txt").write_text("server 10.99.88.77\n")
    _git(repo, "add", "leak.txt")
    _git(repo, "commit", "-q", "-m", "add a file")
    added = _git(repo, "rev-parse", "HEAD")
    _git(repo, "rm", "-q", "leak.txt")
    _git(repo, "commit", "-q", "-m", "drop it\n\nit named zq-cluster-7")
    tip = _git(repo, "rev-parse", "HEAD")
    zero = "0" * 40
    line = f"refs/heads/main {tip} refs/heads/main {zero}\n"

    code, out = _run(["--workspace", str(ws), "--pre-push", "origin", "url"], capsys, repo,
                     monkeypatch, stdin=[line])
    assert code == 1
    assert f"{added[:10]}:leak.txt:1: ip" in out                   # gone from the tip, not
    assert f"commit {tip[:10]} message:3: name" in out             # from the history
    assert "zq-cluster-7" not in out and "10.99.88.77" not in out

    # The commits the remote has already are not checked again.
    _git(repo, "update-ref", "refs/remotes/origin/main", added)
    code, out = _run(["--workspace", str(ws), "--pre-push", "origin", "url"], capsys, repo,
                     monkeypatch, stdin=[f"refs/heads/main {tip} refs/heads/main {added}\n"])
    assert code == 1 and "leak.txt" not in out and "message:3: name" in out

    # A ref being deleted sends nothing; a clean push passes.
    code, out = _run(["--workspace", str(ws), "--pre-push", "origin", "url"], capsys, repo,
                     monkeypatch, stdin=[f"(delete) {zero} refs/heads/old {start}\n"])
    assert code == 0
    _git(repo, "update-ref", "refs/remotes/origin/main", tip)
    (repo / "fine.txt").write_text("maple-test\n")
    _git(repo, "add", "fine.txt")
    _git(repo, "commit", "-q", "-m", "fine")
    new = _git(repo, "rev-parse", "HEAD")
    code, out = _run(["--workspace", str(ws), "--pre-push", "origin", "url"], capsys, repo,
                     monkeypatch, stdin=[f"refs/heads/main {new} refs/heads/main {tip}\n"])
    assert (code, out.strip()) == (0, "no real value found")


def test_install_writes_the_clones_own_hook_and_keeps_a_different_one(repo, capsys,
                                                                      monkeypatch):
    hook = repo / ".git" / "hooks" / "pre-push"
    code, out = _run(["--install-hook"], capsys, repo, monkeypatch)
    assert code == 0 and hook.read_text() == chk.HOOK and os.access(hook, os.X_OK)
    code, out = _run(["--install-hook"], capsys, repo, monkeypatch)
    assert code == 0 and "already installed" in out
    hook.write_text("#!/bin/sh\nexit 0\n")
    code, out = _run(["--install-hook"], capsys, repo, monkeypatch)
    assert code == 2 and "not replaced" in out and hook.read_text() == "#!/bin/sh\nexit 0\n"


def test_install_from_a_worktree_and_with_a_hooks_path_writes_only_the_clones_hooks(
        repo, tmp_path, capsys, monkeypatch):
    managed = tmp_path / "managed-hooks"
    managed.mkdir()
    _git(repo, "config", "core.hooksPath", str(managed))
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "side")
    code, out = _run(["--install-hook"], capsys, wt, monkeypatch)
    assert code == 0 and "core.hooksPath" in out
    assert (repo / ".git" / "hooks" / "pre-push").read_text() == chk.HOOK
    assert list(managed.iterdir()) == []


def test_the_hook_stops_the_push_when_the_check_is_missing(repo, capsys, monkeypatch):
    _run(["--install-hook"], capsys, repo, monkeypatch)
    done = subprocess.run(["sh", str(repo / ".git" / "hooks" / "pre-push"), "origin", "url"],
                          cwd=repo, input="", capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "push stopped" in done.stderr


@pytest.mark.parametrize("gpu_type", ["NVIDIA-H100-80GB-HBM3", "H100", "nvidia h100 sxm5",
                                      "A100-SXM4-80GB", "Tesla-T4", "NVIDIA-L40S",
                                      "AMD Instinct MI300X", "H200-141G"])
def test_a_common_gpu_is_not_searched(ws, gpu_type):
    """Many clusters use the same few GPUs, and examples name them, so a
    listed product is no real value, by its full name or its model part
    (issue #504)."""
    (ws / "cluster.yaml").write_text(CLUSTER.replace("FAKECO-Z900-96GB-HBM9", gpu_type))
    values = chk.real_values(ws)
    for text in (f"gpu {gpu_type}", "examples: H100, A100-80GB, nvidia-l40s, MI300X, t4"):
        assert _kinds(values, text) == []
    # Another hit on the same line is still found.
    assert _kinds(values, f"{gpu_type} on zqpool at 10.99.88.77") == ["ip", "name"]


@pytest.mark.parametrize("gpu_type", ["ACME-H100X-80GB", "FAKECO-Z900-H100"])
def test_a_gpu_not_on_the_list_is_still_searched(ws, gpu_type):
    (ws / "cluster.yaml").write_text(CLUSTER.replace("FAKECO-Z900-96GB-HBM9", gpu_type))
    values = chk.real_values(ws)
    assert _kinds(values, f"gpu {gpu_type}") == ["gpu"]
    part = gpu_type.split("-")[1]
    assert _kinds(values, f"cost.{part.lower()}_usd_per_gpu_hour") == ["gpu"]
    # A listed product named as an example is not this GPU's part.
    assert _kinds(values, "examples: H100, A100") == []


def test_the_common_gpus_are_one_list_for_everyone():
    assert chk._common_gpu("NVIDIA-A100-PCIE-40GB") and chk._common_gpu("gh200")
    assert not chk._common_gpu("FAKECO-Z900-96GB-HBM9")
    assert not chk._common_gpu("H100-A100")            # two models: not one product
    assert not chk._common_gpu("nvidia")                # a vendor alone is no product
