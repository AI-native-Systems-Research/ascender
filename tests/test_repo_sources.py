"""A component with more than one source repo (issue #101).

repos.yaml may list several entries that hold the same component (a team's
fork of a project, then the upstream project, say). They are tried in file
order: a release tag or a commit is looked for in each source's clone and
on its own `origin`, the first that has it wins, and the sources after it
are not asked. An entry with `pools:` is a source for those pools only.

The code hosts here are local repos (a path or file://); conftest.py lets
git use `file` only, so no test reaches the network.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from ascender import checkouts, inbox
from ascender.cases import stages, store, versions
from ascender.collect import vllm_info
from phase4_fakes import world  # noqa: F401

DIGEST = "sha256:" + "ab" * 32
DAY = "2026-11-21"


def _g(cwd: Path, *args: str) -> str:
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, env=env).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "f.txt").write_text(text)
    _g(repo, "add", "f.txt")
    _g(repo, "commit", "-qm", text)
    return _g(repo, "rev-parse", "HEAD")


def _host(path: Path, text: str) -> tuple[Path, str]:
    path.mkdir(parents=True)
    _g(path, "init", "-q", "-b", "main")
    return path, _commit(path, text)


@pytest.fixture
def hosts(tmp_path):
    """Two code hosts that share no tags: a fork (its own release tag
    v0.10.0) and the upstream project (v0.11.0, annotated). The owner has a
    local clone of the fork; the upstream is reached by its url."""
    fork, f1 = _host(tmp_path / "fork-host", "fork one")
    _g(fork, "tag", "v0.10.0")
    up, u1 = _host(tmp_path / "up-host", "upstream one")
    _g(up, "tag", "-a", "v0.11.0", "-m", "v0.11.0")
    clone = tmp_path / "fork-clone"
    _g(tmp_path, "clone", "-q", f"file://{fork}", str(clone))
    return {"fork": fork, "f1": f1, "up": up, "u1": u1, "clone": clone}


def _repos(ws: Path, *entries: str) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "repos.yaml").write_text("repos:\n" + "".join(entries))


def _entry(name: str, *, clone=None, url=None, comps="[vllm]", pools=None) -> str:
    out = f"  - name: {name}\n"
    out += f"    clone: {clone}\n" if clone else ""
    out += f"    url: {url}\n" if url else ""
    out += f"    components: {comps}\n"
    out += f"    pools: {pools}\n" if pools else ""
    return out


def _fork_then_up(ws: Path, h: dict) -> None:
    _repos(ws, _entry("vllm", clone=h["clone"]),
           _entry("vllm-upstream", url=f"file://{h['up']}"))


def _vllm_day(ws: Path, pool: str, version: str) -> None:
    """A complete day whose server image's log named vLLM `version`."""
    day = ws / "snapshots" / DAY
    day.mkdir(parents=True, exist_ok=True)
    (day / "snapshot.json").write_text("{}")
    (day / "versions.json").write_text(json.dumps({"pools": {pool: {"decode": [
        {"container": "vllm", "image": "reg/v@" + DIGEST, "image_id": "reg/v@" + DIGEST}]}}}))
    (ws / vllm_info.CACHE_FILE).write_text(json.dumps(
        {"schema": vllm_info.SCHEMA, "not_found": {}, "images": {DIGEST: {
            "version": version, **vllm_info.ref(version), "line": "vLLM server version " + version,
            "read_on": "2026-11-30T00:10:00Z", "pod": "p-0", "container": "vllm"}}}))


CASE = {"case_id": "c1", "pool_id": "main", "baseline": {"snapshot_id": DAY}}


def _commit_for(ws: Path, case=CASE) -> dict:
    lead = versions.repo_for(ws, "vllm", case["pool_id"])
    return versions.commit_for(ws, case, lead, "vllm")


def _own(ws: Path, name: str) -> Path:
    return versions.own_clone(ws, name)


# --------------------------------------------------------------------------- #
# repos.yaml: sources in file order, and per pool
# --------------------------------------------------------------------------- #


def test_sources_are_tried_in_file_order_and_pools_limit_an_entry(tmp_path):
    ws = tmp_path / "ws"
    _repos(ws, _entry("vllm-a", url="file:///a", pools="[pool-a]"),
           _entry("vllm", url="file:///fork"),
           _entry("vllm-upstream", url="file:///up"),
           _entry("router", url="file:///r", comps="[epp]"))
    names = lambda pool: [r["name"] for r in versions.repos_for(ws, "vllm", pool)]  # noqa: E731
    assert names("pool-a") == ["vllm-a", "vllm", "vllm-upstream"]
    assert names("pool-b") == ["vllm", "vllm-upstream"]
    assert names(None) == ["vllm", "vllm-upstream"]     # no pool: the shared entries only
    assert versions.repo_for(ws, "vllm", "pool-a")["name"] == "vllm-a"
    assert versions.repo_for(ws, "vllm", "pool-b")["name"] == "vllm"
    assert versions.repo_for(ws, "vllm")["name"] == "vllm"
    fork = versions.repo_for(ws, "vllm", "pool-b")
    assert [r["name"] for r in versions.sources_from(ws, fork, "pool-b")] == \
        ["vllm", "vllm-upstream"]
    up = versions.load_repos(ws)[2]
    assert [r["name"] for r in versions.sources_from(ws, up, "pool-b")] == ["vllm-upstream"]
    router = versions.load_repos(ws)[3]
    assert router["pools"] is None
    assert [r["name"] for r in versions.sources_from(ws, router, "pool-b")] == ["router"]


@pytest.mark.parametrize("entries", [
    [_entry("vllm", url="file:///a"), _entry("vllm", url="file:///b")],     # a name twice
    [_entry("vllm", url="file:///a", pools="pool-a")],                      # not a list
    [_entry("vllm", url="file:///a", pools="[]")],                          # empty
    [_entry("vllm", url="file:///a", pools="[1]")],                         # not names
])
def test_a_repeated_name_or_a_bad_pools_list_is_refused(tmp_path, entries):
    ws = tmp_path / "ws"
    _repos(ws, *entries)
    with pytest.raises(versions.VersionError):
        versions.load_repos(ws)


# --------------------------------------------------------------------------- #
# A release tag: each source in turn
# --------------------------------------------------------------------------- #


def test_a_tag_only_the_second_source_has_is_found_there(hosts, tmp_path):
    ws = tmp_path / "ws"
    _fork_then_up(ws, hosts)
    _vllm_day(ws, "main", "0.11.0")
    got = _commit_for(ws)
    assert got["how"] == "measured" and got["commit"] == hosts["u1"]
    assert got["repo"] == "vllm-upstream"
    assert got["source"].endswith("tag v0.11.0 in vllm-upstream")
    (made,) = got["cloned"]
    assert made["repo"]["name"] == "vllm-upstream"
    assert made["have"]["clone"] == str(_own(ws, "vllm-upstream").resolve())
    # The owner's fork clone gained no tag, and no remote.
    assert _g(hosts["clone"], "tag") == "v0.10.0"
    assert _g(hosts["clone"], "remote") == "origin"


def test_a_tag_the_first_source_has_never_asks_the_second(hosts, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    _fork_then_up(ws, hosts)
    _vllm_day(ws, "main", "0.10.0")
    asked = []
    real = checkouts.fetch_tag
    monkeypatch.setattr(checkouts, "fetch_tag",
                        lambda clone, tag: asked.append(clone) or real(clone, tag))
    got = _commit_for(ws)
    assert got["commit"] == hosts["f1"] and got["repo"] == "vllm"
    assert asked == [str(hosts["clone"])]
    assert not _own(ws, "vllm-upstream").exists()        # never cloned, never contacted


def test_two_sources_with_the_same_tag_on_different_commits_the_first_wins(hosts, tmp_path):
    _g(hosts["fork"], "tag", "v0.11.0", hosts["f1"])     # the fork re-tagged
    _g(hosts["clone"], "fetch", "-q", "--tags", "origin")
    ws = tmp_path / "ws"
    _fork_then_up(ws, hosts)
    _vllm_day(ws, "main", "0.11.0")
    got = _commit_for(ws)
    assert got["commit"] == hosts["f1"] != hosts["u1"] and got["repo"] == "vllm"
    assert not _own(ws, "vllm-upstream").exists()


def test_a_tag_no_source_has_names_each_source_tried(hosts, tmp_path):
    ws = tmp_path / "ws"
    _fork_then_up(ws, hosts)
    _vllm_day(ws, "main", "0.12.0")
    got = _commit_for(ws)
    assert got["how"] == "missing" and got["commit"] is None
    assert "tried vllm, then vllm-upstream" in got["note"]
    assert "in vllm: origin has no tag v0.12.0 either" in got["note"]
    assert "in vllm-upstream: origin has no tag v0.12.0 either" in got["note"]


def test_one_source_says_what_it_always_said(hosts, tmp_path):
    ws = tmp_path / "ws"
    _repos(ws, _entry("vllm", clone=hosts["clone"]))
    _vllm_day(ws, "main", "0.12.0")
    got = _commit_for(ws)
    assert got["note"] == ("vLLM said version 0.12.0, and tag v0.12.0 could not be found: "
                           "origin has no tag v0.12.0 either")
    _vllm_day(ws, "main", "0.10.0")
    got = _commit_for(ws)
    assert got["source"].endswith("; tag v0.10.0") and got["repo"] == "vllm"


def test_a_commit_given_under_any_sources_name_counts(hosts, tmp_path):
    ws = tmp_path / "ws"
    _fork_then_up(ws, hosts)
    case = dict(CASE, supplied_facts=[{"key": "commit:vllm-upstream", "value": hosts["u1"],
                                       "who": "Avery", "source": "inbox", "at": "t"}])
    got = _commit_for(ws, case)
    assert got["how"] == "supplied" and got["commit"] == hosts["u1"]


def test_a_pools_own_entry_comes_first_for_that_pool_only(hosts, tmp_path):
    ws = tmp_path / "ws"
    _repos(ws, _entry("vllm-a", url=f"file://{hosts['up']}", pools="[main]"),
           _entry("vllm", clone=hosts["clone"]))
    _vllm_day(ws, "main", "0.11.0")
    got = _commit_for(ws)
    assert got["commit"] == hosts["u1"] and got["repo"] == "vllm-a"
    # Another pool never sees the pool's own entry: only the fork, which
    # lacks the tag.
    _vllm_day(ws, "other", "0.11.0")
    got = _commit_for(ws, dict(CASE, pool_id="other"))
    assert got["how"] == "missing" and "vllm-a" not in got["note"]


# --------------------------------------------------------------------------- #
# Open: the checkout is made from the source that holds the commit
# --------------------------------------------------------------------------- #


def _open_world(w, h, *entries: str, supplied: str | None = None):
    """The phase 4 world, its finding on vllm, the sources `entries`."""
    if supplied is None:
        (w.ws / "supplied-versions.yaml").unlink()
    else:
        (w.ws / "supplied-versions.yaml").write_text(
            f"- {{component: vllm, value: {supplied}, date: '{DAY}', note: test}}\n")
    (w.ws / "repos.yaml").write_text("repos:\n" + "".join(entries))
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["signals"][0]["key"]["component"] = "vllm"
    q.save(c)
    return q


def test_open_finds_the_tag_in_the_second_source_and_asks_nobody(world, hosts):
    w = world
    q = _open_world(w, hosts, _entry("vllm", clone=hosts["clone"]),
                    _entry("vllm-upstream", url=f"file://{hosts['up']}"))
    _vllm_day(w.ws, "p1", "0.11.0")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res.get("why")
    (co,) = res["case"]["checkouts"]
    assert co["repo"] == "vllm-upstream" and co["commit"] == hosts["u1"]
    assert co["clone"] == str(_own(w.ws, "vllm-upstream").resolve())
    assert "tag v0.11.0 in vllm-upstream" in co["commit_source"]
    assert not res["case"].get("blind_spots")
    assert not [it for it in inbox.items(w.ws) if inbox.status(w.ws, it) != "handled"]
    assert (w.ws / co["path"]).is_dir()
    assert _g(w.ws / co["path"], "rev-parse", "HEAD") == hosts["u1"]
    assert q.get(w.case_id)["studies"][0]["repo"] == "vllm-upstream"


def test_open_fetches_a_sha_from_the_second_sources_origin(world, hosts, tmp_path):
    # The second source is a local clone made before the commit was on its
    # host: Ascender fetches the commit, by its sha, from that clone's origin.
    up_clone = tmp_path / "up-clone"
    _g(tmp_path, "clone", "-q", f"file://{hosts['up']}", str(up_clone))
    u2 = _commit(hosts["up"], "upstream two")
    w = world
    q = _open_world(w, hosts, _entry("vllm", clone=hosts["clone"]),
                    _entry("vllm-upstream", clone=up_clone), supplied=u2)
    _vllm_day(w.ws, "p1", "0.11.0")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res.get("why")
    (co,) = res["case"]["checkouts"]
    assert co["repo"] == "vllm-upstream" and co["commit"] == u2
    assert co["clone"] == str(up_clone)
    assert co["commit_source"].endswith("; checked out from vllm-upstream")
    assert checkouts.full_commit(str(hosts["clone"]), u2) is None   # the fork gained nothing
    # An extra checkout of another commit only the upstream has: the same walk.
    u3 = _commit(hosts["up"], "upstream three")
    got = stages.checkout_version(w.ws, w.case_id, repo="vllm", commit=u3, by="t")
    assert got["state"] == "made" and got["path"].endswith(f"vllm-upstream-at-{u3[:12]}")
    assert q.get(w.case_id)["extra_checkouts"][0]["repo"] == "vllm-upstream"


def test_open_with_a_sha_the_first_source_has_never_asks_the_second(world, hosts):
    w = world
    _open_world(w, hosts, _entry("vllm", clone=hosts["clone"]),
                _entry("vllm-upstream", url=f"file://{hosts['up']}"), supplied=hosts["f1"])
    _vllm_day(w.ws, "p1", "0.11.0")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res.get("why")
    (co,) = res["case"]["checkouts"]
    assert co["repo"] == "vllm" and co["commit"] == hosts["f1"]
    assert co["commit_source"].endswith("; checked out from vllm")
    assert not _own(w.ws, "vllm-upstream").exists()


def test_open_asks_once_when_no_source_has_the_sha_and_names_each(world, hosts):
    w = world
    sha = "ab" * 20
    q = _open_world(w, hosts, _entry("vllm", clone=hosts["clone"]),
                    _entry("vllm-upstream", url=f"file://{hosts['up']}"), supplied=sha)
    _vllm_day(w.ws, "p1", "0.11.0")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    (bs,) = q.get(w.case_id)["blind_spots"]
    assert bs["key"] == f"fetch:vllm:{sha}"
    text = inbox.item_text(inbox.find_item(w.ws, bs["item_id"]))
    assert "No source of vllm holds commit" in text
    assert "(vllm, then vllm-upstream)" in text
    assert f"vllm (clone {hosts['clone']}, origin file://{hosts['fork']})" in text
    assert "vllm-upstream (clone " in text
    assert text.count("the code host has no such commit") >= 2
    assert "--key commit:vllm " in text
    ev = bs["evidence"]
    assert ev["repo"] == "vllm" and [a["repo"] for a in ev["also"]] == ["vllm-upstream"]
    assert ev["has_commit"] is False and ev["also"][0]["has_commit"] is False
    # Open again: still the one question.
    stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert len(q.get(w.case_id)["blind_spots"]) == 1


def test_open_with_one_source_asks_as_it_always_did(world, hosts):
    w = world
    sha = "ab" * 20
    q = _open_world(w, hosts, _entry("vllm", clone=hosts["clone"]), supplied=sha)
    _vllm_day(w.ws, "p1", "0.11.0")
    assert stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())["state"] == "waiting"
    (bs,) = q.get(w.case_id)["blind_spots"]
    text = inbox.item_text(inbox.find_item(w.ws, bs["item_id"]))
    assert f"The local clone {hosts['clone']} does not hold commit {sha}" in text
    assert "also" not in bs["evidence"]
