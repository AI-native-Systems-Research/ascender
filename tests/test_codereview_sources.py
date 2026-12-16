"""The code-diff review with several sources of one component (issue #101):
a team's fork listed first, the upstream project second, on made-up
workspaces and local git repos only (file:// remotes, no network).

git log and diff need the old and the new commit in one clone: first a
clone that already holds both, else one that can fetch the missing one by
sha from its own origin.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ascender import checkouts, codereview, inbox, ledger
from test_phase5_codereview import (  # noqa: F401  (ws and calls are fixtures)
    D2, _folder, _g, _items, _material, _prepare, _vllm_days, calls, make_repo, ws)


def _tags(clone: Path) -> list[str]:
    return _g(clone, "tag", "--list").splitlines()


def _objects(clone: Path) -> list[str]:
    """Every object the clone holds (to show nothing was fetched into it)."""
    return sorted(_g(clone, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
                  .splitlines())


def _sources(ws: Path, fork: Path, upstream: str, upstream_pools: str = "") -> None:
    """repos.yaml: the fork first (a clone), then upstream (`clone:` or
    `url:` line given whole)."""
    (ws / "repos.yaml").write_text(
        "repos:\n"
        f"  - name: team-fork\n    clone: {fork}\n    components: [vllm]\n"
        f"  - name: upstream\n    {upstream}\n    components: [vllm]\n" + upstream_pools)


def _world(tmp_path: Path, *, fork_has_upstream: bool = False) -> dict:
    """An upstream code host with v1.0.0 and v1.1.0; a fork of it (its own
    code host, a bare repo) with a team commit tagged v1.1.0-team; the
    owner's clone of each. After both clones were made, upstream got v2.0.0
    and v2.1.0, which neither the fork nor its clone has, unless
    `fork_has_upstream`: then the fork's host holds upstream's new commits
    too (as a GitHub fork network does), on a branch, with no tag."""
    up = tmp_path / "upstream-host"
    c = make_repo(up)
    fork_host = tmp_path / "fork-host.git"
    _g(tmp_path, "clone", "-q", "--bare", f"file://{up}", str(fork_host))
    work = tmp_path / "fork-work"
    _g(tmp_path, "clone", "-q", f"file://{fork_host}", str(work))
    (work / "team.py").write_text("PATCH = 1\n")
    _g(work, "add", "team.py")
    _g(work, "commit", "-qm", "team: a local patch")
    _g(work, "tag", "v1.1.0-team")
    c["team"] = _g(work, "rev-parse", "HEAD")
    _g(work, "push", "-q", "origin", "HEAD:refs/heads/main", "refs/tags/v1.1.0-team")
    fork = tmp_path / "fork-clone"
    _g(tmp_path, "clone", "-q", f"file://{fork_host}", str(fork))
    (up / "scheduler.py").write_text("QUEUE = 3\n")
    _g(up, "commit", "-qam", "scheduler: longer still")
    _g(up, "tag", "v2.0.0")
    c["v2"] = _g(up, "rev-parse", "HEAD")
    (up / "prefix.py").write_text("ON = False\n")
    _g(up, "commit", "-qam", "prefix cache off again")
    _g(up, "tag", "v2.1.0")
    c["v21"] = _g(up, "rev-parse", "HEAD")
    if fork_has_upstream:
        _g(up, "push", "-q", str(fork_host), "HEAD:refs/heads/upstream-main")
    upc = tmp_path / "upstream-clone"
    _g(tmp_path, "clone", "-q", f"file://{up}", str(upc))
    return {"up": up, "fork_host": fork_host, "fork": fork, "upc": upc, **c}


def _fetches_into(calls, clone: Path) -> list[list[str]]:
    return [x for x in calls if x[:2] == ["-C", str(clone)] and "fetch" in x]


def test_old_and_new_both_upstream_only_are_read_in_the_upstream_clone(ws, tmp_path, calls):
    w = _world(tmp_path)
    _sources(ws, w["fork"], f"clone: {w['upc']}")
    _vllm_days(ws, old_tag="v2.0.0", new_tag="v2.1.0")
    fork_objects = _objects(w["fork"])
    code, out = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready", m["missing"]
    assert m["repo"]["name"] == "upstream" and m["repo"]["clone"] == str(w["upc"])
    assert m["sources"] == ["team-fork", "upstream"]
    assert (m["old"]["full"], m["new"]["full"]) == (w["v2"], w["v21"])
    assert m["old"]["found_in"] == m["new"]["found_in"] == "upstream"
    assert m["old"]["in_clone"] and m["new"]["in_clone"]
    assert m["commits"]["count"] == 1 and m["files"]["count"] == 1
    # The fork was asked for the tags (clone, then origin) and given nothing:
    # no commit fetched into it
    assert _fetches_into(calls, w["fork"]) == [] and _objects(w["fork"]) == fork_objects
    assert _tags(w["fork"]) == ["v1.0.0", "v1.1.0", "v1.1.0-team"]
    assert "sources tried in order: team-fork, then upstream" in (
        _folder(ws) / codereview.MATERIAL_MD).read_text()
    assert _items(ws) == [] and not any("fetched" in line for line in out)
    for call in calls:
        checkouts.check(call)


def test_one_side_in_each_source_is_placed_in_the_fork_when_its_origin_has_the_other(
        ws, tmp_path, calls):
    w = _world(tmp_path, fork_has_upstream=True)
    _sources(ws, w["fork"], f"clone: {w['upc']}")
    _vllm_days(ws, old_tag="v1.1.0-team", new_tag="v2.0.0")
    upc_objects, fork_tags = _objects(w["upc"]), _tags(w["fork"])
    code, out = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready", m["missing"]
    # The old side is the fork's own tag; the new one is found upstream, and
    # its commit fetched by sha from the fork's own origin
    assert (m["old"]["full"], m["old"]["found_in"]) == (w["team"], "team-fork")
    assert (m["new"]["full"], m["new"]["found_in"]) == (w["v2"], "upstream")
    assert m["repo"]["name"] == "team-fork" and m["repo"]["clone"] == str(w["fork"])
    assert m["commits"]["count"] == 1 and m["commits"]["only_in_old"] == 1
    assert any(f"fetched commit {w['v2']} ({w['v2']}) from the origin of {w['fork']}" in line
               for line in out)
    evs = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "fetched"]
    assert [(e["detail"]["repo"], e["detail"]["commit"]) for e in evs] == [
        ("team-fork", w["v2"])]
    # Objects only: no tag or branch written in either clone, and nothing
    # fetched into upstream's (its origin never had the team commit)
    assert _tags(w["fork"]) == fork_tags and _objects(w["upc"]) == upc_objects
    assert _fetches_into(calls, w["upc"]) == []
    for call in calls:
        checkouts.check(call)
    # A second run fetches nothing and writes the same material
    mat = (_folder(ws) / codereview.MATERIAL_JSON).read_text()
    code, out = _prepare(ws, pool="pine")
    assert code == 0 and not any("fetched" in line for line in out)
    assert (_folder(ws) / codereview.MATERIAL_JSON).read_text() == mat


def test_one_side_in_each_source_with_no_origin_to_join_them_is_asked(ws, tmp_path):
    w = _world(tmp_path)
    _sources(ws, w["fork"], f"clone: {w['upc']}")
    _vllm_days(ws, old_tag="v1.1.0-team", new_tag="v2.0.0")
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 1 and m["status"] == "missing"
    assert (m["old"]["full"], m["new"]["full"]) == (w["team"], w["v2"])
    text = "\n".join(m["missing"])
    assert f"the old commit {w['team']}" in text and "is only in team-fork" in text
    assert f"the new commit {w['v2']}" in text and "is only in upstream" in text
    assert "the code host has no such commit" in text
    [it] = _items(ws)
    body = Path(it["path"]).read_text()
    assert "team-fork, then upstream" in body and "is only in upstream" in body
    # The owner fetches the upstream commit into the fork, answers fetched:
    # the review is ready, read in the fork
    _g(w["fork"], "fetch", "-q", str(w["upc"]), w["v2"])
    inbox_path = inbox.answer_path(ws, it["item_id"])
    inbox_path.parent.mkdir(parents=True, exist_ok=True)
    inbox_path.write_text("choice: fetched\nwho: Avery\n")
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready" and m["repo"]["name"] == "team-fork"


def test_a_first_source_with_both_never_asks_the_second(ws, tmp_path, calls):
    w = _world(tmp_path)
    # The second source has only a url: it would be cloned if it were asked
    _sources(ws, w["fork"], f"url: file://{w['up']}")
    _vllm_days(ws)                      # v1.0.0 -> v1.1.0, both in the fork's clone
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready", m["missing"]
    assert m["repo"]["name"] == "team-fork"
    assert (m["old"]["found_in"], m["new"]["found_in"]) == ("team-fork", "team-fork")
    assert not (ws / "clones" / "upstream.git").exists()
    assert not any(str(w["up"]) in arg or "upstream.git" in arg for x in calls for arg in x)
    assert [e for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] in ("cloned", "fetched")] == []


def test_a_source_for_other_pools_is_not_used(ws, tmp_path):
    w = _world(tmp_path)
    _sources(ws, w["fork"], f"clone: {w['upc']}", "    pools: [oak]\n")
    _vllm_days(ws, old_tag="v2.0.0", new_tag="v2.1.0")
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 1 and m["status"] == "missing"
    assert "sources" not in m and m["repo"]["name"] == "team-fork"
    code, _ = _prepare(ws, pool="oak")
    m = json.loads((_folder(ws, pool="oak") / codereview.MATERIAL_JSON).read_text())
    assert code == 0 and m["status"] == "ready" and m["repo"]["name"] == "upstream"


def test_the_material_of_one_source_has_no_sources_list(ws, tmp_path):
    up = tmp_path / "only-host"
    make_repo(up)
    (ws / "repos.yaml").write_text(
        f"repos:\n  - name: only\n    url: file://{up}\n    components: [vllm]\n")
    _vllm_days(ws)
    code, _ = _prepare(ws, pool="pine")
    m = _material(ws)
    assert code == 0 and m["status"] == "ready"
    assert "sources" not in m and "found_in" not in m["old"] and "found_in" not in m["new"]
    assert D2 in m["day"]


@pytest.mark.parametrize("names", [["a"], ["a", "b"]])
def test_sources_with_no_rows_or_no_clone_say_so(tmp_path, names):
    srcs = codereview.Sources(tmp_path, [{"name": n, "clone": str(tmp_path / f"none-{n}"),
                                          "url": None, "components": ["vllm"]}
                                         for n in names])
    got = srcs.find_tag("v1.0.0")
    assert got["full"] is None and got["no_clone"]
    where = srcs.place({"new": "a" * 40})
    assert where["clone"] is None and not where["placed"]
    assert all(f"none-{n}" in srcs.why_no_clone() for n in names)
