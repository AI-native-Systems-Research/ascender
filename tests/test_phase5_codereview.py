"""Phase 5: the code-diff review of a new llm-d (EPP) or vLLM version, on
made-up workspaces and a scratch git repo with tagged commits.

The answer files these tests write stand in for the owner, in a pytest
scratch folder only.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Mapping, Sequence

import pytest

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import checkouts, codereview, inbox, ledger, unattended
from ascender.changes import run
from ascender.cli import main as cli_main

AT = "2026-11-23T10:00:00Z"
D1, D2 = "2026-11-21", "2026-11-22"
DECODE = {"source": "rule_pack", "rule": "decode-queue", "component": "decode"}
EPP = {"source": "rule_pack", "rule": "epp-thing", "component": "epp"}


def _g(cwd: Path, *args: str) -> str:
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, env=env).stdout.strip()


def make_repo(path: Path) -> dict[str, str]:
    """Three commits: v1.0.0, one in between, v1.1.0 (scheduler changed, a
    file added)."""
    path.mkdir(parents=True)
    _g(path, "init", "-q", "-b", "main")
    (path / "scheduler.py").write_text("QUEUE = 1\n")
    _g(path, "add", "scheduler.py")
    _g(path, "commit", "-qm", "first")
    _g(path, "tag", "v1.0.0")
    old = _g(path, "rev-parse", "HEAD")
    (path / "scheduler.py").write_text("QUEUE = 2\n")
    _g(path, "commit", "-qam", "scheduler: a longer queue")
    (path / "prefix.py").write_text("ON = True\n")
    _g(path, "add", "prefix.py")
    _g(path, "commit", "-qm", "prefix cache on by default")
    _g(path, "tag", "v1.1.0")
    new = _g(path, "rev-parse", "HEAD")
    return {"old": old, "new": new}


def _versions(vtag: str, epp: str = "sha256:eee") -> dict:
    doc = f5.versions(epp=epp)
    for p in fk.POOLS:
        doc["pools"][p]["decode"] = [{
            "container": "vllm", "image": f"example.invalid/vllm:{vtag}",
            "image_id": "example.invalid/vllm@sha256:"
                        + hashlib.sha256(vtag.encode()).hexdigest()}]
    return doc


def _tree(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()} if path.is_dir() else {}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


@pytest.fixture
def calls(monkeypatch):
    """Every git command the code runs, checked and run for real."""
    seen: list[list[str]] = []
    real = checkouts.git

    def spy(*args):
        seen.append(list(args))
        return real(*args)
    monkeypatch.setattr(checkouts, "git", spy)
    return seen


def _repos(ws: Path, clone: Path, components: str = "[vllm]") -> None:
    (ws / "repos.yaml").write_text(
        f"repos:\n  - name: vllm\n    clone: {clone}\n    components: {components}\n")


def _vllm_days(ws: Path, old_tag: str = "v1.0.0", new_tag: str = "v1.1.0") -> None:
    f5.write_snapshot(ws, D1, versions_doc=_versions(old_tag))
    f5.write_snapshot(ws, D2, versions_doc=_versions(new_tag))
    f5.closed_case(ws, "pine-decode-open", pool="pine", signals=[DECODE], last_seen=D1,
                   status="open")
    f5.closed_case(ws, "pine-epp-closed", pool="pine", signals=[EPP], last_seen=D1)
    f5.closed_case(ws, "oak-epp-closed", pool="oak", signals=[EPP], last_seen=D1)
    assert run.run(ws, at=AT, out=lambda s: None) == 0


def _prepare(ws, **kw):
    out: list[str] = []
    code = codereview.prepare(ws, at=AT, out=out.append, by="test agent", **kw)
    return code, out


def _folder(ws, pool="pine", comp="vllm", day=D2) -> Path:
    return codereview.review_root(ws) / codereview.folder_name(day, pool, comp)


def _material(ws, **kw) -> dict:
    return json.loads((_folder(ws, **kw) / codereview.MATERIAL_JSON).read_text())


def _items(ws, kind="code-review"):
    return [it for it in inbox.items(ws) if it["kind"] == kind]


def _answer(ws, iid: str, text: str) -> None:
    p = inbox.answer_path(ws, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


# --------------------------------------------------------------------------- #
# checkouts: read-only git only
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("args", [
    ["fetch", "origin"], ["-C", "x", "fetch"], ["-C", "x", "pull"], ["push"],
    ["-C", "x", "diff", "a", "b"],                      # a diff with its patch is not listed
    ["-C", "x", "log", "--output=/tmp/out"], ["-C", "x", "log", "--output", "/tmp/out"],
    ["-C", "x", "diff", "--name-status", "--output=/tmp/out", "a", "b"],
    ["-C", "x", "diff", "--name-status", "--ext-diff", "a", "b"],
    ["-C", "x", "log", "-p", "--textconv"], ["-C", "x", "log", "--exec-path=/tmp"],
    ["-C", "x", "diff", "--name-status", "--no-index", "/etc/a", "/etc/b"],
    ["-c", "core.pager=sh", "log"], ["-C", "x", "-c", "a=b", "log"],
    ["-C", "x", "log", "-c"], ["-C", "x", "log", "--config-env=a=B"],
    ["-C", "x", "log", "--git-dir=/tmp"], ["-C", "x", "log", "--show-signature"],
    ["-C", "x", "log", "--format=%H %G?"],
    ["-C", "x", "rev-parse", "--output=/tmp/x"],
])
def test_checkouts_refuses_what_could_write_run_or_fetch(args):
    with pytest.raises(checkouts.GitNotAllowed):
        checkouts.check(args)


@pytest.mark.parametrize("args", [
    ["-C", "x", "log", "--no-show-signature", "--format=%H%x09%cs%x09%s", "a..b"],
    ["-C", "x", "diff", "--name-status", "--no-ext-diff", "a", "b"],
    ["-C", "x", "rev-parse", "--verify", "--quiet", "refs/tags/v1^{commit}"],
    ["-C", "x", "worktree", "add", "--detach", "/tmp/wt", "abc1234"],
])
def test_checkouts_lets_the_read_only_commands_through(args):
    assert checkouts.check(args) == args


def test_the_tick_never_imports_the_code_review():
    import test_phase3_tick_safety as ts
    assert "ascender.codereview" not in ts.closure()


# --------------------------------------------------------------------------- #
# Prepare: what is missing is fetched or cloned; what can't be had is asked
# --------------------------------------------------------------------------- #


def test_no_repo_named_asks_the_owner_and_runs_no_fetch(ws, calls):
    _vllm_days(ws)
    code, out = _prepare(ws, pool="pine")
    assert code == 1
    m = _material(ws)
    assert m["status"] == "missing" and m["repo"] is None
    assert any(x.startswith("no clone") for x in m["missing"])
    assert m["old"]["how"] == m["new"]["how"] == "missing"
    assert "no local clone" in m["new"]["note"]
    [it] = _items(ws)
    assert it["choices"] == ["fetched", "supplied", "skip"] and it["pool_id"] == "pine"
    body = Path(it["path"]).read_text()
    assert "clones a repo whose `url:` repos.yaml gives" in body and "repos.yaml" in body
    assert not any("fetch" in a or "clone" in a for c in calls for a in c)
    assert any("Question for the owner" in line for line in out)
    assert not inbox.answers_dir(ws).exists()


def test_a_tag_not_in_a_clone_with_no_origin_is_asked_and_the_owners_commits_are_used(
        ws, tmp_path, calls):
    c = make_repo(tmp_path / "vllm-clone")
    _repos(ws, tmp_path / "vllm-clone")
    _vllm_days(ws, old_tag="v0.9.0", new_tag="v1.1.0")
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 1 and m["status"] == "missing"
    assert m["old"]["how"] == "missing" and "not a tag in the clone" in m["old"]["note"]
    assert "has no `origin` remote" in m["old"]["note"]
    assert m["new"]["how"] == "from-tag" and m["new"]["full"] == c["new"]
    [it] = _items(ws)
    assert not any(a in ("fetch", "pull") for call in calls for a in call)
    # the owner answers (a scratch answer file)
    _answer(ws, it["item_id"], f"choice: supplied\nwho: the owner\nvalue: {c['old'][:10]}\n")
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready"
    assert m["old"]["how"] == "supplied" and m["old"]["full"] == c["old"]
    assert "the owner" in m["old"]["source"]
    evs = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "fact-supplied"]
    assert [(e["source"], e["who"]) for e in evs] == [("inbox", "the owner")]
    assert it["item_id"] in inbox.handled(ws)


def test_a_fetched_answer_is_acted_on_only_once_the_commit_is_there(ws, tmp_path):
    c = make_repo(tmp_path / "vllm-clone")
    _repos(ws, tmp_path / "vllm-clone")
    _vllm_days(ws, old_tag="v1.0.0", new_tag="v2.0.0")
    _prepare(ws, pool="pine")
    [it] = _items(ws)
    _answer(ws, it["item_id"], "choice: fetched\nwho: the owner\n")
    code, out = _prepare(ws, pool="pine")
    assert code == 1 and "still missing" in "\n".join(out)
    assert it["item_id"] not in inbox.handled(ws)
    _g(tmp_path / "vllm-clone", "tag", "v2.0.0", c["new"])     # the owner fetched it
    code, _ = _prepare(ws, pool="pine")
    assert code == 0 and _material(ws)["status"] == "ready"
    assert it["item_id"] in inbox.handled(ws)


def _upstream_and_clone(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A fake code host (a local repo) and the owner's clone of it, made
    before the code host got a v2.0.0 commit and tag."""
    up = tmp_path / "upstream"
    c = make_repo(up)
    own = tmp_path / "vllm-clone"
    _g(tmp_path, "clone", "-q", f"file://{up}", str(own))
    (up / "scheduler.py").write_text("QUEUE = 3\n")
    _g(up, "commit", "-qam", "scheduler: longer still")
    _g(up, "tag", "-a", "v2.0.0", "-m", "v2.0.0")
    c["v2"] = _g(up, "rev-parse", "HEAD")
    return up, own, c


def _git_state(clone: Path) -> dict:
    """Everything in a clone but its objects: refs, config, index, working tree."""
    tree = _tree(clone)
    return {k: v for k, v in tree.items() if not k.startswith(".git/objects/")}


def test_a_tag_and_commit_the_clone_lacks_are_fetched_from_its_origin(ws, tmp_path, calls):
    up, own, c = _upstream_and_clone(tmp_path)
    _repos(ws, own)
    _vllm_days(ws, old_tag="v1.1.0", new_tag="v2.0.0")
    before = _git_state(own)
    code, out = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready", m["missing"]
    assert (m["new"]["how"], m["new"]["full"]) == ("from-tag", c["v2"])
    assert "a tag on the clone's origin" in m["new"]["source"]
    assert m["commits"]["count"] == 1 and _items(ws) == []
    assert any(f"fetched tag v2.0.0 ({c['v2']})" in line for line in out)
    # objects only: no tag, branch, remote-tracking ref, FETCH_HEAD or setting changed
    assert _git_state(own) == before
    assert _g(own, "tag", "--list") == "v1.0.0\nv1.1.0"
    evs = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "fetched"]
    assert [(e["source"], e["detail"]["commit"]) for e in evs] == [("agent", c["v2"])]
    for call in calls:
        checkouts.check(call)
        assert "push" not in call and "pull" not in call
    # a second run fetches nothing and writes the same material
    mat = (_folder(ws) / codereview.MATERIAL_JSON).read_text()
    code, out = _prepare(ws, pool="pine")
    assert code == 0 and not any("fetched" in line for line in out)
    assert (_folder(ws) / codereview.MATERIAL_JSON).read_text() == mat
    assert len([e for e in ledger.read(ledger.workspace_events(ws))
                if e["kind"] == "fetched"]) == 1


def test_a_supplied_commit_the_clone_lacks_is_fetched_and_an_unknown_one_is_asked(ws, tmp_path):
    up, own, c = _upstream_and_clone(tmp_path)
    _repos(ws, own)
    _vllm_days(ws, old_tag="v1.1.0", new_tag="v9.9.9")
    (ws / "supplied-versions.yaml").write_text(
        f"- {{component: vllm, value: {'1' * 40}, date: '{D2}'}}\n")
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 1 and m["status"] == "missing"
    assert m["new"]["fetch_failed"] == "the code host has no such commit"
    [it] = _items(ws)
    assert "the code host has no such commit" in Path(it["path"]).read_text()
    (ws / "supplied-versions.yaml").write_text(
        f"- {{component: vllm, value: {c['v2']}, date: '{D2}'}}\n")
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready" and m["new"]["full"] == c["v2"]


def test_a_repo_with_a_url_and_no_clone_is_cloned_into_ascenders_own_folder(ws, tmp_path):
    up = tmp_path / "upstream"
    c = make_repo(up)
    (ws / "repos.yaml").write_text(
        f"repos:\n  - name: vllm\n    url: file://{up}\n    components: [vllm]\n")
    _vllm_days(ws)
    code, out = _prepare(ws, pool="pine")
    own = ws / "clones" / "vllm.git"
    m = _material(ws)
    assert code == 0 and m["status"] == "ready", m["missing"]
    assert m["repo"]["clone"] == str(own.resolve()) and m["new"]["full"] == c["new"]
    assert _g(own, "rev-parse", "--is-bare-repository") == "true"
    assert (ws / "clones" / ".gitignore").read_text().splitlines()[-1] == "*"
    assert not (own / "hooks").exists()                   # no template hooks copied in
    assert any("cloned" in line for line in out)
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "cloned"]
    assert ev["source"] == "agent" and ev["detail"]["url"] == f"file://{up}"
    # a second run clones nothing
    code, out = _prepare(ws, pool="pine")
    assert code == 0 and not any("cloned" in line for line in out)


def test_a_clone_that_cannot_be_made_is_asked(ws, tmp_path):
    (ws / "repos.yaml").write_text(
        f"repos:\n  - name: vllm\n    url: file://{tmp_path / 'nowhere'}\n"
        "    components: [vllm]\n")
    _vllm_days(ws)
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 1 and m["status"] == "missing"
    assert any(x.startswith("no clone: Ascender could not clone") for x in m["missing"])
    assert not (ws / "clones" / "vllm.git").exists()


def test_a_skip_answer_skips_and_is_recorded_as_the_owners_choice(ws):
    _vllm_days(ws)
    _prepare(ws, pool="pine")
    [it] = _items(ws)
    _answer(ws, it["item_id"], "choice: skip\nwho: the owner\n")
    _prepare(ws, pool="pine")
    assert _material(ws)["status"] == "skipped"
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] == "code-review-skipped"]
    assert (ev["source"], ev["who"]) == ("inbox", "the owner")
    with pytest.raises(codereview.ReviewError):
        codereview.post_review(ws, _folder(ws).name)


# --------------------------------------------------------------------------- #
# Prepare: the material
# --------------------------------------------------------------------------- #


def test_known_commits_write_the_material_with_commits_files_and_the_pools_cases(ws, tmp_path,
                                                                                  calls):
    c = make_repo(tmp_path / "vllm-clone")
    _repos(ws, tmp_path / "vllm-clone")
    _vllm_days(ws)
    code, out = _prepare(ws)
    assert code == 0
    m = _material(ws)
    assert m["status"] == "ready" and m["compared_with"] == D1
    assert (m["old"]["how"], m["old"]["full"]) == ("from-tag", c["old"])
    assert (m["new"]["how"], m["new"]["full"]) == ("from-tag", c["new"])
    assert "v1.1.0" in m["new"]["source"]
    assert [x["subject"] for x in m["commits"]["list"]] == ["prefix cache on by default",
                                                            "scheduler: a longer queue"]
    assert m["commits"]["count"] == 2 and m["commits"]["only_in_old"] == 0
    assert sorted((f["status"], f["path"]) for f in m["files"]["list"]) == [
        ("A", "prefix.py"), ("M", "scheduler.py")]
    assert [x["case_id"] for x in m["cases"]["open"]] == ["pine-decode-open"]
    assert [x["case_id"] for x in m["cases"]["closed"]] == ["pine-epp-closed"]
    op = m["cases"]["open"][0]
    assert op["rules"] == ["decode-queue"] and op["components"] == ["decode"]
    assert m["cases"]["closed"][0]["closed"]["as"] == "nothing-to-do"
    md = (_folder(ws) / codereview.MATERIAL_MD).read_text()
    for word in ("pine-decode-open", "pine-epp-closed", "scheduler.py", "review.md",
                 "never fetch", "--post"):
        assert word in md, word
    assert "oak-epp-closed" not in md
    # every pool whose vLLM changed got its own folder; nothing asked
    assert {p.name for p in codereview.review_root(ws).iterdir()} == {
        codereview.folder_name(D2, p, "vllm") for p in fk.POOLS}
    assert _items(ws) == []
    for call in calls:
        checkouts.check(call)
        assert call[2] in ("rev-parse", "log", "diff")


def test_running_prepare_twice_changes_nothing(ws, tmp_path):
    make_repo(tmp_path / "vllm-clone")
    _repos(ws, tmp_path / "vllm-clone")
    _vllm_days(ws)
    _prepare(ws)
    before = (_tree(ws / "changes"), _tree(ws / "inbox"), _tree(ws / "cases"),
              ledger.read(ledger.workspace_events(ws)))
    _prepare(ws)
    after = (_tree(ws / "changes"), _tree(ws / "inbox"), _tree(ws / "cases"),
             ledger.read(ledger.workspace_events(ws)))
    assert before == after


def test_the_epp_commits_come_from_the_build_info_recorded_each_day(ws, tmp_path):
    c = make_repo(tmp_path / "router-clone")
    (ws / "repos.yaml").write_text(f"repos:\n  - name: router\n    clone: "
                                   f"{tmp_path / 'router-clone'}\n    components: [epp]\n")
    for day, epp, commit in ((D1, "sha256:e1", c["old"]), (D2, "sha256:e2", c["new"])):
        snap = f5.write_snapshot(ws, day, versions_doc=_versions("v1.0.0", epp=epp))
        (snap / "replies").mkdir()
        (snap / "replies" / "replies.jsonl").write_text(json.dumps(
            {"ok": True, "question": {"label": "versions.epp_info", "pool": "pine"},
             "body": {"data": {"result": [{"metric": {"commit": commit[:9],
                                                      "pod": "pine-epp-v1-abc-1"}}]}}}) + "\n")
    assert run.run(ws, at=AT, out=lambda s: None) == 0
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws, comp="epp")
    assert code == 0 and m["status"] == "ready"
    assert (m["old"]["how"], m["old"]["full"]) == ("measured", c["old"])
    assert (m["new"]["how"], m["new"]["full"]) == ("measured", c["new"])
    assert m["new"]["tag"] is None                        # the image named only a digest


def test_a_day_before_the_build_info_was_recorded_is_missing_not_guessed(ws, tmp_path):
    make_repo(tmp_path / "router-clone")
    (ws / "repos.yaml").write_text(f"repos:\n  - name: router\n    clone: "
                                   f"{tmp_path / 'router-clone'}\n    components: [epp]\n")
    f5.write_snapshot(ws, D1, versions_doc=_versions("v1.0.0", epp="sha256:e1"))
    f5.write_snapshot(ws, D2, versions_doc=_versions("v1.0.0", epp="sha256:e2"))
    assert run.run(ws, at=AT, out=lambda s: None) == 0
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws, comp="epp")
    assert code == 1 and m["status"] == "missing"
    assert m["old"]["commit"] is None and "did not record the EPP build info" in m["old"]["note"]
    assert "digest only" in m["old"]["note"]
    [it] = _items(ws)
    assert "old=<commit> new=<commit>" in Path(it["path"]).read_text()


# --------------------------------------------------------------------------- #
# The EPP commit from the image digest, on any stored day (issue #40)
# --------------------------------------------------------------------------- #

D3 = "2026-11-23"
PINE_NS = fk.NS["pine"]


def _dg(name: str) -> str:
    return "sha256:" + hashlib.sha256(name.encode()).hexdigest()


def _router_repo(ws: Path, tmp_path: Path) -> dict[str, str]:
    c = make_repo(tmp_path / "router-clone")
    (ws / "repos.yaml").write_text(f"repos:\n  - name: router\n    clone: "
                                   f"{tmp_path / 'router-clone'}\n    components: [epp]\n")
    return c


def _epp_day(ws: Path, day: str, *, buckets: Mapping[str, Sequence[str]],
             info: Sequence[tuple[str, str]] = (), pods: Sequence[tuple[str, str]] = ()
             ) -> Path:
    """One day: pool pine's router images by bucket (a digest, or a whole
    image name), the day's build info rows [(pod, commit)] (no pool: no
    declared router name), and the pod list [(pod, digest)]."""
    doc = _versions("v1.0.0")
    doc["pools"]["pine"].pop("epp")
    for bucket, imgs in buckets.items():
        doc["pools"]["pine"][bucket] = [
            {"container": "epp", "image": f"example.invalid/epp@{i}", "image_id":
             f"example.invalid/epp@{i}"} if i.startswith("sha256:") else
            {"container": "epp", "image": i, "image_id": None} for i in imgs]
    doc["epp_info"] = [{"namespace": PINE_NS, "pod": p, "commit": c, "build_ref": None,
                        "pool": None, "component": None} for p, c in info]
    config = {PINE_NS: {"pods": [
        {"metadata": {"name": p, "namespace": PINE_NS},
         "status": {"containerStatuses": [{"name": "epp",
                                           "imageID": f"example.invalid/epp@{d}"}]}}
        for p, d in pods]}}
    return f5.write_snapshot(ws, day, versions_doc=doc, config=config)


def _epp_material(ws: Path) -> dict:
    assert run.run(ws, at=AT, out=lambda s: None) == 0
    _prepare(ws, pool="pine")
    return _material(ws, comp="epp")


def test_renamed_routers_are_placed_by_the_image_digest(ws, tmp_path):
    c = _router_repo(ws, tmp_path)                 # cluster.yaml names pine-epp-v1 only
    _epp_day(ws, D1, buckets={"other": [_dg("old")]}, info=[("pine-router-a-1", c["old"][:9])],
             pods=[("pine-router-a-1", _dg("old"))])
    _epp_day(ws, D2, buckets={"other": [_dg("new")]}, info=[("pine-router-b-1", c["new"][:9])],
             pods=[("pine-router-b-1", _dg("new"))])
    m = _epp_material(ws)
    assert m["status"] == "ready"
    assert (m["old"]["how"], m["old"]["full"]) == ("measured", c["old"])
    assert (m["new"]["how"], m["new"]["full"]) == ("measured", c["new"])
    assert f"snapshots/{D2}" in m["new"]["source"] and "pine-router-b-1" in m["new"]["source"]


def test_a_digest_the_day_cannot_place_is_placed_by_a_later_day(ws, tmp_path):
    # D2's pod list (read the next morning) shows the new pod, but D2's build
    # info covers only the old one; D3's build info has the new pod.
    c = _router_repo(ws, tmp_path)
    _epp_day(ws, D1, buckets={"epp": [_dg("old")]}, info=[("pine-epp-v1-a-1", c["old"][:9])],
             pods=[("pine-epp-v1-a-1", _dg("old"))])
    _epp_day(ws, D2, buckets={"epp": [_dg("new")]}, info=[("pine-epp-v1-a-1", c["old"][:9])],
             pods=[("pine-epp-v1-b-1", _dg("new"))])
    _epp_day(ws, D3, buckets={"epp": [_dg("new")]}, info=[("pine-epp-v1-b-1", c["new"][:9])],
             pods=[("pine-epp-v1-b-1", _dg("new"))])
    m = _epp_material(ws)
    assert (m["new"]["how"], m["new"]["full"]) == ("measured", c["new"])
    assert f"snapshots/{D3}" in m["new"]["source"]


def test_a_digest_reported_with_two_commits_names_none(ws, tmp_path):
    c = _router_repo(ws, tmp_path)
    _epp_day(ws, D1, buckets={"epp": [_dg("old")]}, info=[("pine-x-a-1", c["old"][:9])],
             pods=[("pine-x-a-1", _dg("old"))])
    _epp_day(ws, D2, buckets={"epp": [_dg("new")]}, info=[("pine-x-b-1", c["new"][:9])],
             pods=[("pine-x-b-1", _dg("new"))])
    _epp_day(ws, D3, buckets={"epp": [_dg("new")]}, info=[("pine-x-c-1", c["old"][:9])],
             pods=[("pine-x-c-1", _dg("new"))])
    m = _epp_material(ws)
    assert m["status"] == "missing" and m["new"]["commit"] is None
    assert "more than one commit" in m["new"]["note"]
    assert c["old"][:9] in m["new"]["note"] and c["new"][:9] in m["new"]["note"]
    assert m["old"]["how"] == "measured"


def test_an_old_router_still_running_on_the_new_day_is_left_out(ws, tmp_path):
    c = _router_repo(ws, tmp_path)
    _epp_day(ws, D1, buckets={"epp": [_dg("old")]}, info=[("pine-epp-v1-a-1", c["old"][:9])],
             pods=[("pine-epp-v1-a-1", _dg("old"))])
    _epp_day(ws, D2, buckets={"epp": [_dg("old")], "other": [_dg("new")]},
             info=[("pine-epp-v1-a-1", c["old"][:9]), ("pine-router-b-1", c["new"][:9])],
             pods=[("pine-epp-v1-a-1", _dg("old")), ("pine-router-b-1", _dg("new"))])
    m = _epp_material(ws)
    assert (m["old"]["how"], m["old"]["full"]) == ("measured", c["old"])
    assert (m["new"]["how"], m["new"]["full"]) == ("measured", c["new"])
    assert "also running" in m["new"]["source"]


def test_a_clash_on_an_old_router_left_out_does_not_block_the_new_one(ws, tmp_path):
    # The old digest was once reported with a second commit (D3), but on the
    # new day it also ran on the old day, so it is left out; the new digest
    # alone names one commit.
    c = _router_repo(ws, tmp_path)
    _epp_day(ws, D1, buckets={"epp": [_dg("old")]}, info=[("pine-epp-v1-a-1", c["old"][:9])],
             pods=[("pine-epp-v1-a-1", _dg("old"))])
    _epp_day(ws, D2, buckets={"epp": [_dg("old")], "other": [_dg("new")]},
             info=[("pine-epp-v1-a-1", c["old"][:9]), ("pine-router-b-1", c["new"][:9])],
             pods=[("pine-epp-v1-a-1", _dg("old")), ("pine-router-b-1", _dg("new"))])
    _epp_day(ws, D3, buckets={"epp": [_dg("old")]}, info=[("pine-epp-v1-c-1", "1234567")],
             pods=[("pine-epp-v1-c-1", _dg("old"))])
    m = _epp_material(ws)
    assert (m["new"]["how"], m["new"]["full"]) == ("measured", c["new"])
    assert "also running" in m["new"]["source"]
    assert "more than one commit" in m["old"]["note"]


def test_a_sha_image_tag_is_read_as_a_commit(ws, tmp_path):
    c = _router_repo(ws, tmp_path)
    for day, key in ((D1, "old"), (D2, "new")):
        _epp_day(ws, day, buckets={"epp": [f"example.invalid/epp:sha-{c[key][:7]}"]})
    m = _epp_material(ws)
    assert m["status"] == "ready"
    assert (m["old"]["how"], m["old"]["full"]) == ("from-tag", c["old"])
    assert (m["new"]["how"], m["new"]["full"]) == ("from-tag", c["new"])
    assert "a commit, not a git tag" in m["new"]["source"]


@pytest.mark.parametrize("tag", ["sha-zzzzzzz", "v1.0.0", "sha-12ab", "build-sha-1a2b3c4"])
def test_only_a_sha_and_hex_tag_is_read_as_a_commit(tag):
    assert codereview.SHA_TAG.match(tag) is None


def _replies(snap: Path, pod: str, commit: str) -> None:
    (snap / "replies").mkdir(exist_ok=True)
    (snap / "replies" / "replies.jsonl").write_text(json.dumps(
        {"ok": True, "question": {"label": "versions.epp_info", "pool": "pine"},
         "body": {"data": {"result": [{"metric": {"commit": commit, "pod": pod}}]}}}) + "\n")


def test_a_past_day_reads_its_routers_from_the_cluster_yaml_it_ran_with(ws, tmp_path):
    import yaml
    c = _router_repo(ws, tmp_path)
    for day, epp, pod, commit in ((D1, "sha256:e1", "pine-epp-v1-abc-1", c["old"]),
                                  (D2, "sha256:e2", "pine-epp-v2-abc-1", c["new"])):
        snap = f5.write_snapshot(ws, day, versions_doc=_versions("v1.0.0", epp=epp))
        _replies(snap, pod, commit[:9])
    used = ws / "snapshots" / D1 / "config-used" / "cluster" / "cluster.yaml"
    used.parent.mkdir(parents=True)
    used.write_text((ws / "cluster.yaml").read_text())       # D1 ran with pine-epp-v1
    now = yaml.safe_load((ws / "cluster.yaml").read_text())
    now["epps"] = [e for e in now["epps"] if e["pool"] != "pine"] + [
        {"name": "pine-epp-v2", "pool": "pine", "role": "active"},
        {"name": "pine-epp-v1", "pool": "pine", "role": "retired"}]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(now, sort_keys=False))
    m = _epp_material(ws)
    assert (m["old"]["how"], m["old"]["full"]) == ("measured", c["old"])
    assert "pine-epp-v1" in m["old"]["source"] and "config-used" in m["old"]["source"]
    assert (m["new"]["how"], m["new"]["full"]) == ("measured", c["new"])
    assert "today's cluster.yaml" in m["new"]["source"]


def _swap_pine(ws: Path, tmp_path: Path) -> dict[str, str]:
    """D1 ran pine-epp-v1 (old commit), D2 pine-epp-v2 (new); today's
    cluster.yaml retires v1. D1 keeps no cluster.yaml of its own."""
    import yaml
    c = _router_repo(ws, tmp_path)
    for day, epp, pod, commit in ((D1, "sha256:e1", "pine-epp-v1-abc-1", c["old"]),
                                  (D2, "sha256:e2", "pine-epp-v2-abc-1", c["new"])):
        snap = f5.write_snapshot(ws, day, versions_doc=_versions("v1.0.0", epp=epp))
        _replies(snap, pod, commit[:9])
    now = yaml.safe_load((ws / "cluster.yaml").read_text())
    now["epps"] = [e for e in now["epps"] if e["pool"] != "pine"] + [
        {"name": "pine-epp-v2", "pool": "pine", "role": "active"},
        {"name": "pine-epp-v1", "pool": "pine", "role": "retired"}]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(now, sort_keys=False))
    return c


def test_a_past_day_reads_its_routers_from_its_saved_traffic(ws, tmp_path):
    c = _swap_pine(ws, tmp_path)
    p = ws / "snapshots" / D1 / "snapshot.json"
    doc = json.loads(p.read_text())
    doc["pools"] = [{"pool_id": "pine", "variables": {"epps": ["pine-epp-v1"]}}]
    p.write_text(json.dumps(doc))
    m = _epp_material(ws)
    assert (m["old"]["how"], m["old"]["full"]) == ("measured", c["old"])
    assert "pine-epp-v1" in m["old"]["source"] and "snapshot.json" in m["old"]["source"]
    assert (m["new"]["how"], m["new"]["full"]) == ("measured", c["new"])


def test_a_past_day_with_no_routers_of_its_own_reads_the_retired_router_that_reported(
        ws, tmp_path):
    c = _swap_pine(ws, tmp_path)
    m = _epp_material(ws)
    assert (m["old"]["how"], m["old"]["full"]) == ("measured", c["old"])
    assert "pine-epp-v1 (retired in today's cluster.yaml)" in m["old"]["source"]


def test_build_info_for_routers_cluster_yaml_does_not_name_says_so(ws, tmp_path):
    c = _router_repo(ws, tmp_path)
    for day, epp, commit in ((D1, "sha256:e1", c["old"]), (D2, "sha256:e2", c["new"])):
        snap = f5.write_snapshot(ws, day, versions_doc=_versions("v1.0.0", epp=epp))
        _replies(snap, "pine-router-v2-abc-1", commit[:9])
    m = _epp_material(ws)
    assert m["status"] == "missing"
    assert "named commits for pods pine-router-v2-abc-1" in m["old"]["note"]
    assert "gave no commit" not in m["old"]["note"]


# --------------------------------------------------------------------------- #
# Post: the agent's review as an inbox draft
# --------------------------------------------------------------------------- #


def test_post_refuses_without_a_review_then_posts_once(ws, tmp_path):
    make_repo(tmp_path / "vllm-clone")
    _repos(ws, tmp_path / "vllm-clone")
    _vllm_days(ws)
    _prepare(ws, pool="pine")
    d = _folder(ws)
    with pytest.raises(codereview.ReviewError, match="write the review first"):
        codereview.post_review(ws, d.name, by="test agent", at=AT)
    (d / codereview.REVIEW).write_text("  \n")
    with pytest.raises(codereview.ReviewError, match="empty"):
        codereview.post_review(ws, d.name, by="test agent", at=AT)
    assert _items(ws) == []
    review = ("## pine-decode-open\n\nWorsens: scheduler.py (commit 'a longer queue') doubles "
              "QUEUE.\n\n## pine-epp-closed\n\nNothing found.\n")
    (d / codereview.REVIEW).write_text(review)
    res = codereview.post_review(ws, d.name, by="test agent", at=AT)
    assert res["state"] == "posted"
    [it] = _items(ws)
    assert it["choices"] == ["noted", "open-case", "ignore"]
    assert "Worsens: scheduler.py" in Path(it["path"]).read_text()
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] == "code-review-drafted"]
    assert (ev["source"], ev["who"]) == ("agent", "test agent")
    assert ev["detail"]["cases"] == ["pine-decode-open", "pine-epp-closed"]
    assert json.loads((d / codereview.POSTED).read_text())["item_id"] == it["item_id"]
    before = (_tree(ws / "inbox"), _tree(ws / "changes"),
              ledger.read(ledger.workspace_events(ws)))
    again = codereview.post_review(ws, str(d), by="test agent")
    assert again["state"] == "already" and again["item_id"] == it["item_id"]
    assert before == (_tree(ws / "inbox"), _tree(ws / "changes"),
                      ledger.read(ledger.workspace_events(ws)))
    (d / codereview.REVIEW).write_text(review + "\nMore.\n")
    with pytest.raises(codereview.ReviewError, match="already posted"):
        codereview.post_review(ws, d.name, by="test agent")
    assert not inbox.answers_dir(ws).exists()       # no answer, no go
    # prepare again: the material stands, and says it was posted
    code, out = _prepare(ws, pool="pine")
    assert code == 0 and any("already posted" in line for line in out)


def test_post_refuses_a_folder_outside_the_reviews_and_one_not_ready(ws):
    _vllm_days(ws)
    _prepare(ws, pool="pine")
    (_folder(ws) / codereview.REVIEW).write_text("a review\n")
    with pytest.raises(codereview.ReviewError, match="not ready"):
        codereview.post_review(ws, _folder(ws).name)
    with pytest.raises(codereview.ReviewError, match="not a review folder"):
        codereview.post_review(ws, str(ws / "changes"))


def test_the_cli_prepares_and_posts(ws, tmp_path, capsys):
    make_repo(tmp_path / "vllm-clone")
    _repos(ws, tmp_path / "vllm-clone")
    _vllm_days(ws)
    assert cli_main(["changes", "code-review", "--workspace", str(ws), "--day", D2,
                     "--pool", "pine"]) == 0
    assert "ready: 2 commit(s), 2 file(s)" in capsys.readouterr().out
    rel = f"changes/code-review/{codereview.folder_name(D2, 'pine', 'vllm')}"
    assert cli_main(["changes", "code-review", "--workspace", str(ws), "--post", rel]) == 2
    assert "REFUSED" in capsys.readouterr().out
    (ws / rel / codereview.REVIEW).write_text("Nothing found for either case.\n")
    assert cli_main(["changes", "code-review", "--workspace", str(ws), "--post", rel]) == 0
    assert "Posted as a draft" in capsys.readouterr().out
    assert cli_main(["changes", "code-review", "--workspace", str(ws), "--post", rel]) == 0
    assert "Already posted" in capsys.readouterr().out
    # plain `ascender changes` still runs
    assert cli_main(["changes", "--workspace", str(ws), "--day", D2]) == 0
