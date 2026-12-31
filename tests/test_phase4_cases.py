"""Phase 4: running a case, stage by stage, with groundwork's real scripts and
its no-cost test launcher.

Covers the plan's "Done when", except the real case (that needs the
owner's goes):

- approving a plan does not approve a launch, and a go can't be used twice;
- a launch approved from the inbox works, and a doctored inbox file is
  refused (tests/test_phase4_unattended.py has the unattended half);
- "nothing to do", "can't tell from here" and a pushback each have a worked
  example with the reason recorded.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ascender import inbox, ledger, report, unattended
from ascender.cases import apply as apply_mod, stages, store, versions
from ascender.seams import approvals as approvals_mod, memory
from phase4_fakes import CLUSTER, PLAN, git, world  # noqa: F401  (fixture)


def _case(w, cid=None):
    return store.LocalWorkQueue(w.ws).get(cid or w.case_id)


def _events(w, cid=None):
    return store.LocalWorkQueue(w.ws).events(cid or w.case_id)


def _kinds(w, cid=None):
    return [e["kind"] for e in _events(w, cid)]


def opened(w, cid=None):
    res = stages.open_case(w.ws, cid or w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res
    return res


def planned(w, cid=None, **kw):
    opened(w, cid)
    w.write_plan(cid, **kw)
    return stages.record_plan(w.ws, cid or w.case_id, by="test agent", tools=w.tools())


def approved_plan(w, cid=None):
    res = planned(w, cid)
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [], out
    return res


# --------------------------------------------------------------------------- #
# Open
# --------------------------------------------------------------------------- #


def test_open_makes_a_checkout_at_the_pools_commit_and_the_study_in_the_case_folder(world):
    w = world
    res = opened(w)
    c = res["case"]
    assert c["stage"] == "plan"
    (co,) = c["checkouts"]
    wt = w.ws / co["path"]
    assert co["commit"] == w.commit and co["commit_how"] == "supplied"
    assert git(wt, "rev-parse", "HEAD") == w.commit          # the pool's commit, not main's
    assert co["path"] == f"worktrees/{w.case_id}/router"
    (st,) = c["studies"]
    study = w.ws / st["path"]
    assert st["path"].startswith(f"cases/{w.case_id}/studies/") and w.case_id in study.name
    sj = json.loads((study / "study.json").read_text())
    assert sj["target"]["path"] == str(wt) and sj["target"]["commit"] == w.commit
    assert not (wt / "investigations").exists()               # the study is not in the repo
    assert {"checkout", "study", "stage"} <= set(_kinds(w))
    # Safe to run twice.
    before = _events(w)
    again = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert again["state"] == "already" and _events(w) == before


def test_open_waits_on_a_blind_spot_and_the_owners_value_unblocks_it(world):
    w = world
    (w.ws / "supplied-versions.yaml").unlink()
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting" and res["case"]["waiting"] == "blind-spot"
    assert not (w.ws / "worktrees").exists()                 # nothing guessed
    (bs,) = res["case"]["blind_spots"]
    assert bs["key"] == "commit:router"
    it = w.item(bs["item_id"])
    assert it["kind"] == "blind-spot" and it["case_id"] == w.case_id
    # Asking again writes no second item or event.
    stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert _kinds(w).count("blind-spot") == 1
    # The owner answers in the inbox; the value is a dated fact they supplied.
    w.answer(bs["item_id"], choice="supply", value=w.commit, who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [] and len(out["done"]) == 1
    c = _case(w)
    (fact,) = c["supplied_facts"]
    assert (fact["key"], fact["value"], fact["who"], fact["source"]) == \
        ("commit:router", w.commit, "Avery", "inbox")
    assert fact["day"] == fact["at"][:10] and c["waiting"] is None
    assert "fact-supplied" in _kinds(w)
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened"
    assert res["case"]["checkouts"][0]["commit_how"] == "supplied"
    # Acting on the same answer twice does nothing.
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None) == {"done": [], "left": []}


def _code_host(w) -> tuple[Path, str]:
    """A fake code host (a local repo) the test clone fetches from, holding a
    commit the clone lacks. The clone's origin is pointed at it (test set-up,
    in the test's own clone)."""
    up = w.tmp / "code-host"
    git(w.tmp, "clone", "-q", "--bare", str(w.clone), str(up))
    work = w.tmp / "code-host-work"
    git(w.tmp, "clone", "-q", str(up), str(work))
    (work / "picker.go").write_text("package picker\n\nfunc Pick() int { return 3 }\n")
    git(work, "commit", "-qam", "newer")
    git(work, "push", "-q", "origin", "HEAD:main")       # the fake host's own push, in tmp
    git(w.clone, "remote", "set-url", "origin", f"file://{up}")
    return up, git(work, "rev-parse", "HEAD")


def _clone_state(clone: Path) -> dict:
    """The clone's refs, settings, index and working tree: all but objects."""
    return {p.relative_to(clone).as_posix(): p.read_bytes() for p in sorted(clone.rglob("*"))
            if p.is_file() and not p.relative_to(clone).as_posix().startswith(".git/objects/")}


def test_open_fetches_a_commit_the_clone_lacks_from_its_origin(world, monkeypatch):
    w = world
    up, newer = _code_host(w)
    (w.ws / "supplied-versions.yaml").write_text(
        f"- {{component: epp, value: {newer}, date: x}}\n")
    before = _clone_state(w.clone)
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")          # a read: it may run unattended
    res = opened(w)
    co = res["case"]["checkouts"][0]
    assert co["commit"] == newer and git(w.ws / co["path"], "rev-parse", "HEAD") == newer
    assert res["case"]["blind_spots"] == []
    [ev] = [e for e in _events(w) if e["kind"] == "fetched"]
    assert ev["source"] == "agent" and ev["detail"]["origin"] == f"file://{up}"
    # Only objects were added: the owner's branch, refs, settings, index and
    # files are as they were (the new worktree's own entry aside).
    after = {k: v for k, v in _clone_state(w.clone).items()
             if not k.startswith(".git/worktrees/")}
    assert after == before
    assert not (w.clone / ".git" / "FETCH_HEAD").exists()
    assert git(w.clone, "rev-parse", "main") != newer


def test_open_fetches_a_short_commit_from_the_tips_origin_lists(world):
    w = world
    _, newer = _code_host(w)
    short = newer[:10]
    (w.ws / "supplied-versions.yaml").write_text(
        f"- {{component: epp, value: {short}, date: x}}\n")
    assert opened(w)["case"]["checkouts"][0]["commit"] == newer


def test_open_asks_the_owner_when_the_code_host_has_no_such_commit(world):
    w = world
    _code_host(w)
    (w.ws / "supplied-versions.yaml").write_text(
        "- {component: epp, value: 0123456789abcdef0123456789abcdef01234567, date: x}\n")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    assert "fetch failed (the code host has no such commit)" in " ".join(res["why"])
    (bs,) = res["case"]["blind_spots"]
    assert bs["key"].startswith("fetch:router:")
    assert "tried to fetch it" in bs["question"] and "--key commit:router" in bs["question"]


def test_open_asks_when_it_cannot_reach_the_origin_and_drops_the_question_once_fetched(world):
    w = world
    up, newer = _code_host(w)
    git(w.clone, "remote", "set-url", "origin", f"file://{w.tmp / 'not-there'}")
    (w.ws / "supplied-versions.yaml").write_text(
        f"- {{component: epp, value: {newer}, date: x}}\n")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    (bs,) = res["case"]["blind_spots"]
    assert "could not: the remote repository was not found" in bs["question"]
    assert "--key commit:" not in bs["question"]          # the commit itself is not doubted
    assert inbox.status(w.ws, {"item_id": bs["item_id"]}) == "open"
    # The code host is back: Open fetches, and the question is no longer asked.
    git(w.clone, "remote", "set-url", "origin", f"file://{up}")
    res = opened(w)
    (bs,) = res["case"]["blind_spots"]
    assert bs["answered"]["choice"] == "not-needed"
    assert inbox.status(w.ws, {"item_id": bs["item_id"]}) == "handled"


def _chat_supply(w, value, **kw):
    return stages.supply_value(w.ws, w.case_id, key="commit:router", choice="supply",
                               value=value, who="Avery", source="chat", **kw)


def test_a_value_supplied_in_chat_closes_its_inbox_item(world, monkeypatch):
    w = world
    (w.ws / "supplied-versions.yaml").unlink()
    (bs,) = stages.open_case(w.ws, w.case_id, by="test agent",
                             tools=w.tools())["case"]["blind_spots"]
    # Unattended, a chat supply is still refused, and the item stays open.
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")
    with pytest.raises(unattended.Refused):
        _chat_supply(w, w.commit)
    assert inbox.status(w.ws, {"item_id": bs["item_id"]}) == "open"
    monkeypatch.delenv("ASCENDER_UNATTENDED")
    _chat_supply(w, w.commit)
    assert inbox.status(w.ws, {"item_id": bs["item_id"]}) == "handled"
    row = inbox.handled(w.ws)[bs["item_id"]]
    assert "chat" in row["by"] and "Avery" in row["by"] and w.commit in row["result"]
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None) == {"done": [], "left": []}
    assert opened(w)["case"]["checkouts"][0]["commit"] == w.commit


def test_a_chat_supply_leaves_an_item_the_owner_answered_to_inbox_apply(world):
    w = world
    (w.ws / "supplied-versions.yaml").unlink()
    (bs,) = stages.open_case(w.ws, w.case_id, by="test agent",
                             tools=w.tools())["case"]["blind_spots"]
    w.answer(bs["item_id"], choice="supply", value=w.commit, who="Avery")
    _chat_supply(w, w.commit)
    assert inbox.status(w.ws, {"item_id": bs["item_id"]}) == "answered"
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [] and len(out["done"]) == 1
    assert inbox.handled(w.ws)[bs["item_id"]]["answer_digest"] is not None


def _off_the_tips(w) -> str:
    """A commit on the code host that no branch or tag holds (a ref of its
    own, like a pull request's): its short sha can't be fetched, its full
    one can."""
    up = w.tmp / "code-host"
    git(w.tmp, "clone", "-q", "--bare", str(w.clone), str(up))
    work = w.tmp / "code-host-work"
    git(w.tmp, "clone", "-q", str(up), str(work))
    (work / "picker.go").write_text("package picker\n\nfunc Pick() int { return 3 }\n")
    git(work, "commit", "-qam", "off the tips")
    git(work, "push", "-q", "origin", "HEAD:refs/pull/1/head")  # the fake host's, in tmp
    git(w.clone, "remote", "set-url", "origin", f"file://{up}")
    return git(work, "rev-parse", "HEAD")


def test_a_short_sha_fetch_question_closes_once_the_full_sha_is_supplied(world):
    w = world
    newer = _off_the_tips(w)
    (w.ws / "supplied-versions.yaml").unlink()
    stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    _chat_supply(w, newer[:7])
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting", res
    (fq,) = [b for b in res["case"]["blind_spots"] if b["key"].startswith("fetch:")]
    assert fq["key"] == f"fetch:router:{newer[:7]}"
    assert inbox.status(w.ws, {"item_id": fq["item_id"]}) == "open"
    _chat_supply(w, newer)
    res = opened(w)
    assert res["case"]["checkouts"][0]["commit"] == newer
    (fq,) = [b for b in res["case"]["blind_spots"] if b["key"].startswith("fetch:")]
    assert fq["answered"]["choice"] == "not-needed"
    assert inbox.status(w.ws, {"item_id": fq["item_id"]}) == "handled"
    assert [b for b in res["case"]["blind_spots"] if not b.get("answered")] == []


def test_inbox_apply_closes_questions_left_open_by_older_code(world, monkeypatch):
    """The state the old code left: a chat answer that did not close its item,
    and a short-sha fetch question Open did not match to the full commit."""
    w = world
    newer = _off_the_tips(w)
    (w.ws / "supplied-versions.yaml").unlink()
    (cq,) = stages.open_case(w.ws, w.case_id, by="test agent",
                             tools=w.tools())["case"]["blind_spots"]
    monkeypatch.setattr(stages, "_fetch_keys", lambda case, repo, full: [f"fetch:{repo}:{full}"])
    _chat_supply(w, newer[:7], item_id=cq["item_id"])     # marks no item, as before
    stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    _chat_supply(w, newer, item_id=cq["item_id"])
    res = opened(w)
    (fq,) = [b for b in res["case"]["blind_spots"] if b["key"].startswith("fetch:")]
    assert fq["answered"] is None
    monkeypatch.undo()
    stuck = {cq["item_id"], fq["item_id"]}
    assert {inbox.status(w.ws, {"item_id": i}) for i in stuck} == {"open"}
    lines: list[str] = []
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lines.append) == {"done": [], "left": []}
    assert {inbox.status(w.ws, {"item_id": i}) for i in stuck} == {"handled"}
    assert len([s for s in lines if s.startswith("closed: ")]) == 2
    c = _case(w)
    assert [b for b in c["blind_spots"] if not b.get("answered")] == [] and c["waiting"] is None
    assert any("checkout" in str((e["detail"] or {}).get("result"))
               for e in _events(w) if e["kind"] == "blind-spot")
    # Safe to run twice.
    before = (inbox.handled(w.ws), _events(w))
    lines.clear()
    apply_mod.apply(w.ws, tools=w.tools(), out=lines.append)
    assert lines == ["No answered inbox item waits."] and (inbox.handled(w.ws), _events(w)) == before


def test_open_with_a_github_origin_in_a_test_never_leaves_the_machine(world):
    """conftest.py lets git use `file` only: a made-up GitHub origin fails at
    once, with no network, and the owner is asked."""
    w = world
    (w.ws / "supplied-versions.yaml").write_text(
        "- {component: epp, value: 0123456789abcdef0123456789abcdef01234567, date: x}\n")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    assert "not one Ascender uses" in res["case"]["blind_spots"][0]["question"]


def test_open_clones_a_repo_repos_yaml_gives_a_url_for(world):
    w = world
    up, newer = _code_host(w)
    (w.ws / "repos.yaml").write_text(
        f"clones_dir: {w.tmp / 'own-clones'}\n"
        f"repos:\n  - name: router\n    clone: {w.tmp / 'gone'}\n    url: file://{up}\n"
        "    components: [epp]\n")
    (w.ws / "supplied-versions.yaml").write_text(
        f"- {{component: epp, value: {newer}, date: x}}\n")
    res = opened(w)
    own = (w.tmp / "own-clones" / "router.git").resolve()
    co = res["case"]["checkouts"][0]
    assert co["clone"] == str(own) and co["commit"] == newer
    assert git(own, "rev-parse", "--is-bare-repository") == "true"
    assert not (w.tmp / "gone").exists()                  # never made in the owner's place
    [ev] = [e for e in _events(w) if e["kind"] == "cloned"]
    assert ev["detail"]["clone"] == str(own) and "is not a git clone here" in ev["detail"]["note"]


def test_open_asks_when_there_is_no_clone_and_no_url(world):
    w = world
    (w.ws / "repos.yaml").write_text(
        f"repos:\n  - name: router\n    clone: {w.tmp / 'gone'}\n    components: [epp]\n")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    (bs,) = res["case"]["blind_spots"]
    assert bs["key"] == "clone:router" and "gives no url" in bs["question"]
    assert not (w.ws / "clones").exists()


def test_open_does_not_clone_before_the_commit_is_known(world):
    w = world
    up, _ = _code_host(w)
    (w.ws / "supplied-versions.yaml").unlink()
    (w.ws / "repos.yaml").write_text(
        f"repos:\n  - name: router\n    url: file://{up}\n    components: [epp]\n")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    assert [b["key"] for b in res["case"]["blind_spots"]] == ["commit:router"]
    assert not (w.ws / "clones").exists()


def test_open_reads_the_commit_from_the_baseline_days_build_info(world):
    w = world
    (w.ws / "supplied-versions.yaml").unlink()
    day = w.ws / "snapshots" / "2026-11-21"
    (day / "replies").mkdir(parents=True)
    (day / "snapshot.json").write_text("{}")
    rows = [{"metric": {"commit": w.commit, "pod": "p1-epp-abc-1"}},
            {"metric": {"commit": "f" * 40, "pod": "other-epp-1"}}]
    (day / "replies" / "replies.jsonl").write_text(json.dumps(
        {"ok": True, "body": {"data": {"result": rows}},
         "question": {"label": "versions.epp_info", "pool": "p1"}}) + "\n")
    res = opened(w)
    assert res["case"]["checkouts"][0]["commit_how"] == "measured"


def test_a_commit_read_on_another_day_is_inferred_and_asked(world):
    w = world
    (w.ws / "supplied-versions.yaml").unlink()
    day = w.ws / "snapshots" / "2026-11-20"
    (day / "replies").mkdir(parents=True)
    (day / "snapshot.json").write_text("{}")
    (day / "replies" / "replies.jsonl").write_text(json.dumps(
        {"ok": True, "body": {"data": {"result": [{"metric": {"commit": w.commit,
                                                               "pod": "p1-epp-x"}}]}},
         "question": {"label": "versions.epp_info", "pool": "p1"}}) + "\n")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    (bs,) = res["case"]["blind_spots"]
    assert w.commit in bs["question"] and "inferred" in " ".join(res["why"])


# --------------------------------------------------------------------------- #
# A router swapped after the baseline day (issue #102)
# --------------------------------------------------------------------------- #

NEW_COMMIT = "f" * 40          # the replacement router's commit: never the baseline's


def _build_info(w, day: str, pod: str, commit: str, snapshot: object = None) -> Path:
    d = w.ws / "snapshots" / day
    (d / "replies").mkdir(parents=True)
    (d / "snapshot.json").write_text(json.dumps(snapshot or {}))
    (d / "replies" / "replies.jsonl").write_text(json.dumps(
        {"ok": True, "body": {"data": {"result": [{"metric": {"commit": commit, "pod": pod}}]}},
         "question": {"label": "versions.epp_info", "pool": "p1"}}) + "\n")
    return d


def _swapped(w, *, baseline_pod: str = "p1-epp-abc-1", snapshot: object = None) -> Path:
    """p1 ran p1-epp (w.commit) on the baseline day; later it moved to
    p1-router (NEW_COMMIT), and today's cluster.yaml retires p1-epp."""
    (w.ws / "supplied-versions.yaml").unlink()
    base = _build_info(w, "2026-11-21", baseline_pod, w.commit, snapshot)
    _build_info(w, "2026-11-22", "p1-router-abc-1", NEW_COMMIT)
    (w.ws / "cluster.yaml").write_text(
        "cluster_id: c1\npools:\n  - id: p1\n    namespace: ns1\nepps:\n"
        "  - {name: p1-router, pool: p1, role: active, since: '2026-11-22'}\n"
        "  - {name: p1-epp, pool: p1, role: retired, since: null}\n")
    return base


def _measured_old(w) -> dict:
    res = opened(w)
    assert res["case"]["blind_spots"] == []
    (co,) = res["case"]["checkouts"]
    assert (co["commit_how"], co["commit"]) == ("measured", w.commit)
    return co


def test_a_swapped_router_is_read_by_the_routers_the_baseline_days_traffic_named(world):
    w = world
    _swapped(w, snapshot={"pools": [{"pool_id": "p1", "variables": {"epps": ["p1-epp"]}}]})
    co = _measured_old(w)
    assert "snapshot.json" in co["commit_source"] and "p1-epp" in co["commit_source"]


def test_a_swapped_router_is_read_by_the_cluster_yaml_the_baseline_day_ran_with(world):
    w = world
    base = _swapped(w)
    used = base / "config-used" / "cluster" / "cluster.yaml"
    used.parent.mkdir(parents=True)
    used.write_text(CLUSTER)                               # p1-epp active that day
    co = _measured_old(w)
    assert "config-used" in co["commit_source"]


def test_a_retired_router_that_reported_on_the_baseline_day_is_the_one_read(world):
    w = world
    _swapped(w)                    # the day kept neither its traffic's EPPs nor a cluster.yaml
    co = _measured_old(w)
    assert "retired in today's cluster.yaml" in co["commit_source"]


def test_a_router_nobody_declares_is_not_answered_with_todays_routers_commit(world):
    w = world
    _swapped(w, baseline_pod="p1-gateway-abc-1")
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    (bs,) = res["case"]["blind_spots"]
    assert bs["key"] == "commit:router"
    assert NEW_COMMIT not in bs["question"] and NEW_COMMIT not in json.dumps(res["case"])
    [asked] = (w.ws / "inbox").rglob("*blind-spot*.md")
    assert "p1-gateway-abc-1" in asked.read_text()     # the day's router, named for the owner


def test_commit_evidence_reads_the_baseline_days_routers(world):
    w = world
    _swapped(w)
    case = {"pool_id": "p1", "baseline": {"snapshot_id": "2026-11-21"}}
    ev = versions.commit_evidence(w.ws, case, {"name": "router", "components": ["epp"]})
    assert ev["build"] == [w.commit]


def _shared_namespace_day(w, ns_asked: str) -> None:
    """p1 and p2 share ns1. The build info is asked once for the namespace,
    owned by its first pool p1 (recorder.record.epp_info_questions)."""
    d = w.ws / "snapshots" / "2026-11-21"
    (d / "replies").mkdir(parents=True)
    (d / "snapshot.json").write_text(json.dumps({"pools": [
        {"pool_id": "p1", "namespace": "ns1", "variables": {"epps": ["p1-epp"]}},
        {"pool_id": "p2", "namespace": "ns1", "variables": {"epps": ["p2-epp"]}}]}))
    rows = [{"metric": {"namespace": ns_asked, "pod": "p1-epp-abc-1", "commit": w.commit}},
            {"metric": {"namespace": ns_asked, "pod": "p2-epp-abc-1", "commit": NEW_COMMIT}}]
    query = ('max by (namespace, pod, commit, build_ref) '
             f'(llm_d_epp_info{{namespace="{ns_asked}"}})')
    (d / "replies" / "replies.jsonl").write_text(json.dumps(
        {"ok": True, "body": {"data": {"result": rows}},
         "question": {"label": "versions.epp_info", "pool": "p1", "query": query}}) + "\n")


def test_a_pool_sharing_its_namespace_reads_the_build_info_asked_for_it(world):
    w = world
    _shared_namespace_day(w, "ns1")
    got = versions.epp_build_of_day(w.ws, "2026-11-21", "p2")
    assert got["names"] == ["p2-epp"] and got["info"]["commits"] == [NEW_COMMIT]
    assert versions.epp_build_of_day(w.ws, "2026-11-21", "p1")["info"]["commits"] == [w.commit]


def test_another_namespaces_build_info_is_not_read_for_a_pool(world):
    w = world
    _shared_namespace_day(w, "ns2")
    assert versions.epp_build_of_day(w.ws, "2026-11-21", "p2")["info"] is None


def test_a_router_whose_name_starts_with_another_routers_is_not_read_for_it(world):
    # p1's router is p1-epp; p2's, in the same namespace, is p1-epp-canary.
    # A p1-epp-canary pod starts with "p1-epp-" too, but it is p2's.
    w = world
    d = w.ws / "snapshots" / "2026-11-21"
    (d / "replies").mkdir(parents=True)
    (d / "snapshot.json").write_text(json.dumps({"pools": [
        {"pool_id": "p1", "namespace": "ns1", "variables": {"epps": ["p1-epp"]}},
        {"pool_id": "p2", "namespace": "ns1", "variables": {"epps": ["p1-epp-canary"]}}]}))
    rows = [{"metric": {"namespace": "ns1", "pod": "p1-epp-abc-1", "commit": w.commit}},
            {"metric": {"namespace": "ns1", "pod": "p1-epp-canary-abc-1",
                        "commit": NEW_COMMIT}}]
    query = 'max by (namespace, pod, commit, build_ref) (llm_d_epp_info{namespace="ns1"})'
    (d / "replies" / "replies.jsonl").write_text(json.dumps(
        {"ok": True, "body": {"data": {"result": rows}},
         "question": {"label": "versions.epp_info", "pool": "p1", "query": query}}) + "\n")
    p1 = versions.epp_build_of_day(w.ws, "2026-11-21", "p1")["info"]
    assert p1["commits"] == [w.commit]
    assert p1["other_pods"] == ["p1-epp-canary-abc-1"]
    assert versions.epp_build_of_day(w.ws, "2026-11-21", "p2")["info"]["commits"] == [NEW_COMMIT]


# --------------------------------------------------------------------------- #
# Plan and plan review
# --------------------------------------------------------------------------- #


def test_plan_records_the_ledger_fields_and_puts_its_go_in_the_inbox(world):
    w = world
    res = planned(w)
    c = res["case"]
    assert c["stage"] == "plan-review" and c["rung"] == 1
    assert c["predicted_gain"].startswith("none:")
    assert c["side_effects_to_watch"] == ["ttft p95 of the pool"]
    it = w.item(res["item_id"])
    assert it["kind"] == "plan-approval" and it["case_id"] == w.case_id
    assert it["short_code"] == c["plan"]["short_code"]
    assert "plan-drafted" in _kinds(w)
    # Drafting again with the same plan does nothing.
    again = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert again["state"] == "already"


def test_a_plan_without_its_ledger_fields_is_refused(world):
    w = world
    opened(w)
    p = w.study() / "plan.md"
    p.write_text("# Plan\n\n## Case ledger\n\n```yaml\nrung: 2\nrung_why: x\n```\n")
    with pytest.raises(stages.StageError) as e:
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    for word in ("predicted_gain", "side_effects_to_watch", "cost_estimate", "sim_check"):
        assert word in str(e.value)
    w.write_plan(rung=3)
    with pytest.raises(stages.StageError, match="rung3_case"):
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())


def test_rung_2_needs_the_simulator_checks_yes(world):
    w = world
    opened(w)
    w.write_plan(rung=2, extra="sim_check:\n  - {setting: some-made-up-flag, answer: 'yes'}")
    with pytest.raises(stages.StageError, match="sim_check says 'not established'"):
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())


def test_approving_the_plan_from_the_inbox_freezes_it_and_approves_no_launch(world):
    w = world
    res = approved_plan(w)
    c = _case(w)
    assert c["stage"] == "run"
    ap = c["plan"]["approved"]
    assert (ap["who"], ap["source"], ap["short_code"]) == ("Avery", "inbox",
                                                            c["plan"]["short_code"])
    assert [a["kind"] for a in c["approvals"]] == ["plan"]
    ev = [e for e in _events(w) if e["kind"] == "plan-approved"][0]
    assert (ev["who"], ev["source"]) == ("Avery", "inbox")
    used = [e for e in _events(w) if e["kind"] == "go-used"]
    assert len(used) == 1 and used[0]["detail"]["item_id"] == res["item_id"]
    # The used event comes before the approval it allowed.
    ks = _kinds(w)
    assert ks.index("go-used") < ks.index("plan-approved")
    # The plan is frozen.
    with pytest.raises(stages.StageError):
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    # The plan's go approved no launch: a prepared launch still has none.
    prep = w.prepared()
    rows = approvals_mod.local(w.ws, w.tools()).launch_approvals(w.study())
    assert rows == []
    assert prep["short_code"] != c["plan"]["short_code"]


def test_a_plans_code_cannot_approve_a_launch(world):
    w = world
    approved_plan(w)
    plan_code = _case(w)["plan"]["short_code"]
    prep = w.prepared()
    # In chat, quoting the plan's code and the launch's ID.
    with pytest.raises(approvals_mod.ApprovalError):
        stages.approve_launch(w.ws, w.case_id, prep["prep_id"], source="chat", code=plan_code,
                              quote=f"go {prep['prep_id']} {plan_code}", who="Avery",
                              appr=approvals_mod.local(w.ws, w.tools()))
    # In the inbox, answering the launch item with the plan's code.
    item = stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                             appr=approvals_mod.local(w.ws, w.tools()))
    w.answer(item["item_id"], item=item["item_id"], choice="go", code=plan_code, who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["done"] == [] and "refused" in out["left"][0]
    assert approvals_mod.local(w.ws, w.tools()).launch_approvals(w.study()) == []


def test_a_go_cannot_be_used_twice(world):
    w = world
    res = approved_plan(w)
    appr = approvals_mod.local(w.ws, w.tools())
    c = _case(w)
    plan_md = w.ws / c["plan"]["file"]
    # The same answer file: groundwork's check still passes (it keeps no
    # memory); Ascender refuses the second use.
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.check_go(c, w.study(), "plan", plan_md, item=res["item_id"])
    # The same chat quote, twice: the first use passes, the second is refused.
    w.add_case("p1-20261121-y")
    res2 = planned(w, "p1-20261121-y")
    code = w.item(res2["item_id"])["short_code"]
    quote = f"go ahead, {code}"
    stages.review_plan(w.ws, "p1-20261121-y", "approve", source="chat", who="Avery",
                       quote=quote, tools=w.tools())
    c2 = _case(w, "p1-20261121-y")
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.check_go(c2, w.study("p1-20261121-y"), "plan", w.ws / c2["plan"]["file"],
                      quote=quote, who="Avery")


def test_rework_edit_and_deny_are_each_an_event(world):
    w = world
    res = planned(w)
    # Rework from the inbox ("no" sends it back; it never ends the study).
    w.answer(res["item_id"], item=res["item_id"], choice="no", code="x", who="Avery",
             note="say which pods")
    apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert _case(w)["stage"] == "plan" and "plan-reworked" in _kinds(w)
    # A new plan, then the owner's own edit, recorded in chat: a new card.
    w.write_plan(extra="# second try")
    res = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    p = w.study() / "plan.md"
    p.write_text(p.read_text() + "\nOwner's edit: also check decode pods.\n")
    out = stages.review_plan(w.ws, w.case_id, "edit", source="chat", who="Avery",
                             note="added decode pods", tools=w.tools())
    assert out["state"] == "edited" and out["item_id"] != res["item_id"]
    assert inbox.status(w.ws, w.item(res["item_id"])) == "handled"   # the old card is spent
    # Deny: the study ends, the case closes as denied.
    stages.review_plan(w.ws, w.case_id, "deny", source="chat", who="Avery",
                       note="not worth it now", tools=w.tools())
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "denied"
    assert json.loads((w.study() / "status.json").read_text())["state"] == "denied"
    for k in ("plan-reworked", "plan-edited", "plan-denied", "closed"):
        assert k in _kinds(w)
    counted = report.build(w.ws)["metrics"]["plans"]["counts"]
    assert counted == {"plan-approved": 0, "plan-edited": 1, "plan-reworked": 1,
                       "plan-denied": 1}


@pytest.mark.parametrize("who,item,why", [
    ("<your name>", None, "no `who:`"),           # the card's template, left as it is
    ("agent", None, "not a person"),
    ("Avery", "2026-12-01-plan-approval-00000000", "is for item"),
])
def test_a_no_to_a_go_card_needs_a_person_and_this_card(world, who, item, why):
    w = world
    res = planned(w)
    w.answer(res["item_id"], item=item or res["item_id"], choice="deny", code="x", who=who)
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["done"] == [] and why in out["left"][0]
    c = _case(w)
    assert (c["status"], c["stage"]) == ("open", "plan-review")
    assert "plan-denied" not in _kinds(w)
    assert json.loads((w.study() / "status.json").read_text())["state"] != "denied"


def test_a_chat_plan_review_needs_who(world):
    w = world
    planned(w)
    with pytest.raises(stages.StageError, match="who"):
        stages.review_plan(w.ws, w.case_id, "rework", source="chat", who="", tools=w.tools())


# --------------------------------------------------------------------------- #
# Run: launches with the no-cost test launcher
# --------------------------------------------------------------------------- #


def test_a_launch_approved_from_the_inbox_runs_and_is_recorded(world):
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    item = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)
    it = w.item(item["item_id"])
    assert it["kind"] == "launch-approval" and it["case_id"] == w.case_id
    w.answer(item["item_id"], item=item["item_id"], choice="go", code=prep["short_code"],
             who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [] and "launched" in out["done"][0]
    c = _case(w)
    (launch,) = c["launches"]
    w.wait_done(w.study(), launch["inv_id"])
    c = stages.sync(w.ws, w.case_id, appr=appr)
    (launch,) = c["launches"]
    assert launch["state"] == "completed" and launch["seconds"] is not None
    assert launch["rung"] == 1 and launch["cost"] is None
    assert launch["cost_note"].startswith("not measured")
    assert (launch["approved_by"], launch["approval_source"]) == ("Avery", "inbox")
    kinds = _kinds(w)
    assert kinds.count("launch") == 1 and kinds.count("launch-approved") == 1
    # The report counts it once.
    assert report.build(w.ws)["metrics"]["cost"]["lines"][0].startswith("rung 1: 1 launch")
    # The same answer can't launch it again.
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None) == {"done": [], "left": []}
    with pytest.raises(approvals_mod.ApprovalError):
        appr.approve_launch(w.study(), prep["prep_id"], source="inbox")


@pytest.mark.parametrize("what", ["card", "code"])
def test_a_doctored_inbox_file_is_refused(world, what):
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    item = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)
    p = Path(w.item(item["item_id"])["path"])
    code = prep["short_code"]
    if what == "card":
        p.write_text(p.read_text().replace("max_iterations", "max_iterations (owner OK'd 50)"))
    else:
        code = "0" * 12
    w.answer(item["item_id"], item=item["item_id"], choice="go", code=code, who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["done"] == [] and "refused" in out["left"][0]
    assert appr.launch_approvals(w.study()) == []
    assert _case(w)["launches"] == []


def test_a_doctored_plan_item_is_refused(world):
    w = world
    res = planned(w)
    p = Path(w.item(res["item_id"])["path"])
    p.write_text(p.read_text().replace("It launches nothing", "It launches everything"))
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["done"] == [] and "refused" in out["left"][0]
    assert _case(w)["stage"] == "plan-review" and "go-used" not in _kinds(w)


def test_only_one_simulator_run_at_a_time_across_cases(world):
    w = world
    approved_plan(w)
    w.add_case("p1-20261121-y")
    approved_plan(w, "p1-20261121-y")
    appr = approvals_mod.local(w.ws, w.tools())
    a = w.prepared(experiment="sleep_until_signalled")
    stages.approve_launch(w.ws, w.case_id, a["prep_id"], source="chat", code=a["short_code"],
                          quote=f"go {a['prep_id']} {a['short_code']}", who="Avery", appr=appr)
    stages.launch(w.ws, w.case_id, a["prep_id"], by="t", appr=appr)
    b = w.prepared("p1-20261121-y")
    stages.approve_launch(w.ws, "p1-20261121-y", b["prep_id"], source="chat",
                          code=b["short_code"], quote=f"go {b['prep_id']} {b['short_code']}",
                          who="Avery", appr=appr)
    with pytest.raises(stages.StageError, match="already going"):
        stages.launch(w.ws, "p1-20261121-y", b["prep_id"], by="t", appr=appr)
    inv = _case(w)["launches"][0]["inv_id"]
    w.rt(w.study(), "cancel", inv, "--reason", "test over")
    w.wait_done(w.study(), inv)
    stages.launch(w.ws, "p1-20261121-y", b["prep_id"], by="t", appr=appr)
    assert len(_case(w, "p1-20261121-y")["launches"]) == 1


# --------------------------------------------------------------------------- #
# Draft answer, verdict and close: the three worked examples
# --------------------------------------------------------------------------- #

ANSWER = {"answer": "The picker spreads load as designed; the spread comes from traffic.",
          "deliverable": "reading", "repro": "read picker.go at the pool's commit",
          "claims": []}


def _final_answer(w):
    approved_plan(w)
    d = w.study() / "draft"
    d.mkdir()
    (d / "answer.json").write_text(json.dumps(ANSWER, indent=1))
    res = stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools())
    assert _case(w)["stage"] == "draft-answer"
    it = w.item(res["item_id"])
    assert it["kind"] == "draft-approval"
    w.answer(res["item_id"], item=res["item_id"], choice="go", code=it["short_code"],
             who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [], out
    return res


def test_worked_example_nothing_to_do(world):
    """A rung 1 answer: the spread is the traffic's, not the router's."""
    w = world
    _final_answer(w)
    c = _case(w)
    assert c["stage"] == "verdict"
    assert (w.study() / "final" / "answer.json").read_bytes() == \
        (w.study() / "draft" / "answer.json").read_bytes()
    ev = [e for e in _events(w) if e["kind"] == "draft-approved"][0]
    assert ev["who"] == "Avery" and ev["detail"]["review"]["source"] == "inbox"
    reason = "the spread follows the traffic mix, not the picker (answer.json)"
    # The final answer is always the first evidence link; the rest must be given.
    with pytest.raises(stages.StageError, match="empty and have no reason: conditions, "
                                                "workaround"):
        stages.verdict(w.ws, w.case_id, level="nothing-to-do", reason=reason, by="t",
                       tools=w.tools())
    res = stages.verdict(w.ws, w.case_id, level="nothing-to-do", reason=reason, by="t",
                         conditions={"commit": w.commit, "traffic": "Nov 21 mix"},
                         workaround=False, tools=w.tools())
    v = json.loads(Path(res["file"]).read_text())
    assert v["level"] == "nothing-to-do" and v["reason"] == reason
    assert v["answer"]["sha256"] == c["answer"]["sha256"]
    assert v["evidence_links"][0] == c["answer"]["file"]
    assert v["ledger_reasons"]["launches"].startswith("rung 1")
    assert v["shares_with"]["not_known"] == [{"pool_id": "p1", "why": "its own pods were "
                                              "not collected that day"}]
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "nothing-to-do"
    assert c["closed"]["reason"] == reason
    (co,) = c["checkouts"]
    assert co["removed"] and not (w.ws / co["path"]).exists()          # A19
    assert "verdict" in _kinds(w)
    # Running it twice writes nothing new; another verdict is refused.
    # The hand-score item: the owner fills the table, then answers.
    hs = Path(res["hand_score_item"])
    assert w.item(hs.stem)["kind"] == "hand-score"
    table = (w.study() / "hand-score.md").read_text()
    filled = []
    for line in table.splitlines():
        cells = line.split("|")
        if len(cells) > 3 and cells[1].strip() and not set(cells[1].strip()) <= set("-: ") \
                and cells[1].strip().lower() not in ("item", "#", "criterion"):
            cells[-3] = " 2 "
            cells[-2] = " ok "
        filled.append("|".join(cells))
    (w.study() / "hand-score.md").write_text("\n".join(filled) + "\n")
    w.answer(hs.stem, choice="scored", who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [], out
    assert _case(w)["hand_score"]["total"] == 22
    assert "hand-score" in _kinds(w)


def test_worked_example_cant_tell_from_here(world):
    """The answer needs a value nobody recorded; the owner was asked and could
    not say."""
    w = world
    opened(w)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    path, evs = stages.ask_value(w.ws, c, key="decode-pod-kv-size",
                                 question="What KV cache size do the decode pods run?",
                                 why="the config was not collected for this namespace", by="t")
    q.save(c)
    q.add_events(w.case_id, evs)
    # Before the owner answers it can't end as "can't tell" without saying what is missing.
    w.tools().set_study_state(w.study(), "no_answer",
                           reason="the decode pods' KV cache size was not collected")
    with pytest.raises(stages.StageError, match="names what is missing"):
        stages.verdict(w.ws, w.case_id, level="cant-tell", reason="x", by="t", tools=w.tools())
    w.answer(path.stem, choice="unknown", who="Avery", note="operators don't know either")
    apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    reason = "the answer turns on the decode pods' KV cache size, which nobody recorded"
    res = stages.verdict(w.ws, w.case_id, level="cant-tell", reason=reason, by="t",
                         missing=["decode-pod-kv-size"], workaround=False,
                         reasons={"predicted_gain": "no answer, so no gain to predict",
                                  "side_effects_to_watch": "no change is proposed",
                                  "conditions": "no lesson learned",
                                  "evidence_links": "nothing to cite: the value is missing"},
                         tools=w.tools())
    v = json.loads(Path(res["file"]).read_text())
    assert v["level"] == "cant-tell" and v["missing"] == ["decode-pod-kv-size"]
    assert v["answer"] is None
    assert v["stands_alone"]["study_state"] == "no_answer"
    assert v["stands_alone"]["reason"] == "the decode pods' KV cache size was not collected"
    c = _case(w)
    assert c["closed"]["as"] == "cant-tell" and c["closed"]["reason"] == reason
    fact = c["supplied_facts"][0]
    assert (fact["choice"], fact["who"]) == ("unknown", "Avery")


def test_cant_tell_is_used_only_after_asking(world):
    w = world
    opened(w)
    w.tools().set_study_state(w.study(), "running")
    with pytest.raises(stages.StageError, match="no final answer"):
        stages.verdict(w.ws, w.case_id, level="cant-tell", reason="x", by="t",
                       missing=["y"], tools=w.tools())
    w.add_case("p1-20261121-z")
    cid = w.case_id
    w.case_id = "p1-20261121-z"
    _final_answer(w)
    with pytest.raises(stages.StageError, match="only when the owner was asked"):
        stages.verdict(w.ws, w.case_id, level="cant-tell", reason="x", by="t",
                       missing=["y"], conditions={"a": "b"}, workaround=False, tools=w.tools())
    w.case_id = cid


def test_worked_example_pushback(world):
    """The study declined: the question was already answered by another case."""
    w = world
    opened(w)
    why = "already answered: case p1-20261101-y read the same picker at the same commit"
    w.tools().set_study_state(w.study(), "pushback", reason=why)
    res = stages.verdict(w.ws, w.case_id, level="nothing-to-do",
                         reason="the study pushed back: " + why, by="t", workaround=False,
                         evidence_links=["cases/p1-20261101-y/verdict.json"],
                         reasons={"predicted_gain": "the study pushed back before a plan",
                                  "side_effects_to_watch": "no change is proposed",
                                  "conditions": "no new lesson"},
                         tools=w.tools())
    v = json.loads(Path(res["file"]).read_text())
    assert v["stands_alone"] == {"study": str(w.study().relative_to(w.ws)),
                                 "study_state": "pushback", "reason": why}
    assert v["ledger_reasons"]["approvals"].startswith("the study ended (pushback)")
    c = _case(w)
    assert c["closed"]["as"] == "nothing-to-do" and why in c["closed"]["reason"]
    assert [e["detail"]["level"] for e in _events(w) if e["kind"] == "verdict"] == \
        ["nothing-to-do"]
    # The report sees a nothing-to-do verdict.
    assert report.build(w.ws)["metrics"]["reopened"]["status"] == "recorded"


def test_a_code_verdict_rests_at_verdict(world):
    w = world
    _final_answer(w)
    stages.verdict(w.ws, w.case_id, level="project-bug", reason="the picker skips pod 0",
                   by="t", conditions={"commit": w.commit}, workaround=True, tools=w.tools())
    c = _case(w)
    assert c["status"] == "open" and c["stage"] == "verdict"
    assert c["checkouts"][0]["removed"] is None


# --------------------------------------------------------------------------- #
# Memory
# --------------------------------------------------------------------------- #


def test_memory_finds_cases_and_gives_only_approved_facts_that_hold_here(world):
    w = world
    m = memory.local(w.ws)
    assert [r["case_id"] for r in m.looked_at("p1", fingerprints=[f"sig-{w.case_id}"])] == \
        [w.case_id]
    assert m.looked_at("p1", label="other-cause") == []
    from ascender import knowledge
    k = w.ws / "knowledge"

    def fact(folder, slug, title, tags=(), approve=True):
        res = knowledge.draft(w.ws, folder=folder, slug=slug, title=title, type_="gotcha",
                              body="body", source="x", author="t", by="t", tags=tags)
        if approve:
            knowledge.decide(w.ws, res["path"], "approve", digest=res["sha256"], who="Avery",
                             source="chat", environ={})
    fact("generic", "a", "A")
    fact("generic", "b", "B", approve=False)
    fact("cluster", "c", "C")
    fact("generic", "e", "E", tags=["repo:org/vllm"])
    # A fact for another cluster, and one an agent marked approved itself:
    # neither is given.
    other = (k / "cluster" / "c.md").read_text().replace("cluster:c1", "cluster:zz")
    (k / "cluster" / "d.md").write_text(other.replace("title: C", "title: D"))
    (k / "generic" / "f.md").write_text((k / "generic" / "b.md").read_text()
                                        .replace("state: draft", "state: approved")
                                        .replace("title: B", "title: F"))
    assert sorted(f["title"] for f in m.facts("c1")) == ["A", "C", "E"]
    assert sorted(f["title"] for f in m.facts("c1", repo="router")) == ["A", "C"]


def test_every_human_choice_names_who_and_where(world):
    w = world
    approved_plan(w)
    for e in _events(w):
        assert e["who"] and e["source"] in ledger.SOURCES
        if e["kind"] in ("plan-approved", "go-used", "fact-supplied"):
            assert e["source"] in ledger.HUMAN_SOURCES and e["who"] == "Avery"


def test_one_go_never_stands_for_two_cases(world):
    """A go card is found by the plan's bytes alone (G3), so two cases with
    the same plan would share one go. Ascender refuses that: a plan names
    its case, and a card another case put in the inbox is not this case's."""
    w = world
    other = w.add_case("p1-20261121-y")
    opened(w)
    opened(w, other)
    # A plan that does not name its case is refused.
    mine = w.study(other) / "plan.md"
    mine.write_text(PLAN.format(case="the router picker", rung=1, extra=""))
    with pytest.raises(stages.StageError, match="does not name its finding"):
        stages.record_plan(w.ws, other, by="test agent", tools=w.tools())
    # Case x's plan names both cases; case y copies it byte for byte.
    both = PLAN.format(case=f"{w.case_id} (like {other})", rung=1, extra="")
    (w.study() / "plan.md").write_text(both)
    res = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert w.item(res["item_id"])["case_id"] == w.case_id
    mine.write_text(both)
    with pytest.raises(stages.StageError, match=f"byte for byte the one finding {w.case_id}"):
        stages.record_plan(w.ws, other, by="test agent", tools=w.tools())
    assert _case(w, other)["stage"] == "plan" and _case(w, other)["plan"] is None
    assert "plan-drafted" not in _kinds(w, other)
