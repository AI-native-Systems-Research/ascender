"""Setup asks once when two InferencePools select the same servers
(issue #421): the cluster draft names each set, the fast path shows no
bundle code until the owner answers it (merge, drop one, keep both), and a
set kept on the owner's word makes no daily card.

Everything is made up, with the fakes of test_bootstrap_fast.py and
test_overlap_cards.py: a second InferencePool, solo-twin, whose selector
matches the lone pool's servers. No real kubectl, Prometheus or workspace.
"""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import cluster_discover as cd, ledger, unattended
from ascender.bootstrap import fast
from ascender.changes import pools as poolmod

import test_bootstrap_fast as tbf
from test_bootstrap_fast import (NS1, NS2, OWNER, SERVING, SOLO, FakeKubectl, _approve_argv,
                                 _cluster_pools, _ipool, _owner, _yes1, _epp, _ns_doc,
                                 _server)
import test_overlap_cards as toc

pytestmark = pytest.mark.usefixtures("no_pause_floor")

SET = f"{NS2}/solo-pool+{NS2}/solo-twin"
TWIN_POOLS = {"items": tbf.POOLS["items"] + [_ipool(NS2, "solo-twin", "solo-guide",
                                                    "solo-twin-epp")]}
SOLO_TWIN = _ns_doc(
    [_server("solo-a", "solo-guide", "prefill", 1, "solo-model-3b"),
     _server("solo-b", "solo-guide", "decode", 1, "solo-model-3b")],
    [_epp("solo-epp-v1", "solo-pool"), _epp("solo-twin-epp-v1", "solo-twin")],
    [{"metadata": {"name": "solo-epp"}, "spec": {"selector": {"app": "solo-epp-v1"}}},
     {"metadata": {"name": "solo-twin-epp"},
      "spec": {"selector": {"app": "solo-twin-epp-v1"}}}])
DRAFT = ["bootstrap", "fast", "draft", "--by", tbf.AGENT, "--pause", "0"]


@pytest.fixture
def twin(tmp_path, monkeypatch, capsys):
    kubectl = FakeKubectl(TWIN_POOLS, replies={NS1: SERVING, NS2: SOLO_TWIN})
    o = _owner(tmp_path, monkeypatch, capsys, kubectl=kubectl, pools=TWIN_POOLS)
    _yes1(o)
    o.make_token()
    return o


def _asked(o, *extra: str) -> str:
    rc, out = o.run(*DRAFT, *extra)
    assert rc == 0, out
    assert "no bundle code yet" in out, out
    assert not tbf.CODE.search(out.split("no bundle code yet", 1)[1]), out
    assert not fast.bundle_path(o.ws).exists()
    return out


def _drafted(o, *extra: str) -> tuple[str, str]:
    rc, out = o.run(*DRAFT, *extra)
    assert rc == 0, out
    assert "no bundle code yet" not in out, out
    return tbf.code_in(out), out


# --------------------------------------------------------------------------- #
# The sets
# --------------------------------------------------------------------------- #


def _found(*pools):
    return {"pools": [dict(cd.pool_entry(p)) for p in pools]}


def test_a_set_is_named_once_with_what_it_shares_and_who_was_not_picked():
    found = _found(*TWIN_POOLS["items"])
    sets = cd.overlaps(found, {NS1: SERVING, NS2: SOLO_TWIN}, [f"{NS2}/solo-pool"])
    # Two workloads, one set; the prefill/decode pair in NS1 shares none.
    assert [s["set"] for s in sets] == [SET]
    [s] = sets
    assert s["servers"] == 2 and s["of"] == {"solo-pool": 2, "solo-twin": 2}
    assert s["not_picked"] == ["solo-twin"]
    words = cd.overlap_words(s)
    assert words == (f"InferencePools solo-pool and solo-twin in {NS2} select the same "
                     "servers: 2 servers (all of solo-pool's 2; all of solo-twin's 2); "
                     "solo-twin was not picked.")
    # A set with no picked InferencePool is not asked about.
    assert cd.overlaps(found, {NS2: SOLO_TWIN}, [f"{NS1}/app-decode"]) == []


def test_part_of_a_pool_is_said_as_part():
    wide = _ipool(NS2, "solo-wide", "solo-guide", "solo-epp")
    wide["spec"]["selector"]["matchLabels"] = {"llm-d.ai/inferenceServing": "true"}
    extra = _server("other-a", "other-guide", "decode", 3, "solo-model-3b")
    replies = {NS2: dict(SOLO, **{"deployments.apps": {
        "items": SOLO["deployments.apps"]["items"] + [extra]}})}
    [s] = cd.overlaps(_found(tbf.POOLS["items"][2], wide), replies,
                      [f"{NS2}/solo-pool", f"{NS2}/solo-wide"])
    assert s["of"] == {"solo-pool": 2, "solo-wide": 5}
    assert "(all of solo-pool's 2; 2 of solo-wide's 5)" in cd.overlap_words(s)


def test_the_prefill_decode_pair_shares_nothing_and_is_not_asked():
    assert cd.overlaps(_found(*tbf.POOLS["items"]), {NS1: SERVING, NS2: SOLO},
                       [f"{NS1}/app-prefill", f"{NS1}/app-decode", f"{NS2}/solo-pool"]) == []


# --------------------------------------------------------------------------- #
# The fast path
# --------------------------------------------------------------------------- #


def test_the_fast_draft_asks_once_and_shows_no_code_or_read(twin):
    o = twin
    before = o.sent()
    out = _asked(o, "--all")
    assert out.count("Which one?") == 1, out
    assert f"--overlap {SET}=merge" in out and f"--overlap {SET}=keep" in out
    assert f"--overlap {SET}=drop:solo-pool" in out
    assert "the same servers are checked twice, once for each pool, and one problem may " \
           "show up as two findings" in out
    assert "may be asked about later if it carries traffic" in out
    # The namespace reads only: no Prometheus question, no CA read.
    kube_calls, prom_calls = o.sent()
    assert prom_calls == before[1]
    assert not any("configmaps" in c for c in o.kubectl.calls[-(kube_calls - before[0]):])
    # Asking again, with no answer, asks again; approve has nothing to approve.
    _asked(o)
    rc, out = o.run(*_approve_argv(o, "0" * 12))
    assert rc == 1 and out.startswith("STOPPED"), out


def test_an_unpicked_twin_is_asked_about_and_merge_adds_it(twin):
    o = twin
    out = _asked(o, "--pick", f"{NS1}/app-decode", "--pick", f"{NS1}/app-prefill",
                 "--pick", f"{NS2}/solo-pool")
    assert "solo-twin was not picked" in out
    code, out = _drafted(o, "--overlap", f"{SET}=merge")
    pools = _cluster_pools(o)
    assert sorted(pools) == ["app", "solo"]
    assert pools["solo"]["inference_pool"] == ["solo-pool", "solo-twin"]
    cluster = yaml.safe_load((fast.stage(o.ws) / "cluster.yaml").read_text())
    epps = {e["name"]: e for e in cluster["epps"] if e["pool"] == "solo"}
    assert {"solo-epp-v1", "solo-twin-epp-v1"} <= set(epps)
    # The summary shows the cluster draft's notes.
    assert "Notes from the cluster draft" in out
    assert "Merged on the owner's word: one pool, solo, with both InferencePools" in out


def test_a_merged_set_never_takes_another_pools_id():
    """solo-pool and solo-twin merge to `solo`; a pool of that ID in another
    namespace keeps it, and the merged one gets its namespace in front."""
    a, b = (dict(cd.pool_entry(p), number=i)
            for i, p in enumerate(TWIN_POOLS["items"][2:], 1))
    other = dict(a, namespace="other-ns", name="solo", number=9)
    found = {"pools": [a, b, other]}
    x = {"set": SET, "namespace": NS2, "inference_pools": ["solo-pool", "solo-twin"],
         "servers": 2, "of": {"solo-pool": 2, "solo-twin": 2}, "not_picked": []}

    def merged(*picks):
        work, notes, _kept = fast._apply_overlaps(found, cd.plan(found, picks), [x],
                                                  {SET: {"answer": "merge"}})
        return {e["id"]: [ip["name"] for ip in e["inference_pools"]] for e in work}, notes[SET]

    refs = [f"{NS2}/solo-pool", f"{NS2}/solo-twin"]
    assert merged(*refs)[0] == {"solo": ["solo-pool", "solo-twin"]}
    pools, note = merged("other-ns/solo", *refs)
    assert pools == {"solo": ["solo"], f"{NS2}-solo": ["solo-pool", "solo-twin"]}
    assert f"one pool, {NS2}-solo," in note


def test_drop_one_leaves_it_out_and_a_drop_of_its_pool_answers_too(twin):
    o = twin
    _asked(o, "--all")
    _code, out = _drafted(o, "--overlap", f"{SET}=drop:solo-twin")
    assert sorted(_cluster_pools(o)) == ["app", "solo"]
    assert "solo-twin is not watched (dropped on the owner's word); it may be asked about " \
           "later if it carries traffic" in out
    answers = yaml.safe_load((fast.stage(o.ws) / fast.ANSWERS).read_text())
    del answers["overlaps"]
    (fast.stage(o.ws) / fast.ANSWERS).write_text(yaml.safe_dump(answers))
    _asked(o)
    _code, out = _drafted(o, "--drop", "solo-twin")
    assert sorted(_cluster_pools(o)) == ["app", "solo"]
    assert "Answered by the drop of its pool" in out


def test_keep_both_needs_the_owners_own_name_and_words(twin):
    o = twin
    _asked(o, "--all")
    for extra in ((), ("--who", OWNER), ("--who", "agent", "--quote", "keep them"),
                  ("--who", "standing-rule", "--quote", "keep them")):
        rc, out = o.run(*DRAFT, "--overlap", f"{SET}=keep", *extra)
        assert rc == 1 and out.startswith("STOPPED"), out
    with o.mp.context() as m:
        m.setenv(unattended.ENV, "1")
        rc, out = o.run(*DRAFT, "--overlap", f"{SET}=keep", "--who", OWNER, "--quote", "keep")
        assert rc == 2 and out.startswith("REFUSED:"), out
    rc, out = o.run(*DRAFT, "--overlap", "ns9/a+ns9/b=merge")
    assert rc == 1 and "no such set" in out, out
    rc, out = o.run(*DRAFT, "--overlap", f"{SET}=maybe")
    assert rc == 1 and out.startswith("STOPPED"), out
    assert not fast.bundle_path(o.ws).exists()


def test_keep_both_is_recorded_at_yes2_and_a_changed_answer_changes_the_code(twin):
    o = twin
    _asked(o, "--all")
    words = "Keep both, they are tested apart"
    keep_code, out = _drafted(o, "--overlap", f"{SET}=keep", "--who", OWNER, "--quote", words)
    assert sorted(_cluster_pools(o)) == ["app", "solo", "solo-twin"]
    assert f"Kept as separate pools on {OWNER}'s word" in out and words in out
    bundle = json.loads(fast.bundle_path(o.ws).read_text())
    assert [k["set"] for k in bundle["overlaps_kept"]] == [SET]
    # The same answer drafts the same code; another answer, another one.
    assert _drafted(o)[0] == keep_code
    merge_code, _ = _drafted(o, "--overlap", f"{SET}=merge")
    assert merge_code != keep_code
    rc, out = o.run(*_approve_argv(o, keep_code))
    assert rc == 1 and out.startswith("STOPPED"), out
    keep_code2, _ = _drafted(o, "--overlap", f"{SET}=keep", "--who", OWNER, "--quote", words)
    assert keep_code2 == keep_code
    rc, out = o.run(*_approve_argv(o, keep_code), "--pause", "0")
    assert rc == 0, out
    [ev] = [e for e in ledger.read(ledger.workspace_events(o.ws)) if e["kind"] == poolmod.KEPT]
    assert ev["who"] == OWNER and ev["detail"]["quote"] == words
    assert ev["detail"]["namespace"] == NS2
    assert ev["detail"]["inference_pools"] == ["solo-pool", "solo-twin"]
    assert set(poolmod.kept_sets(o.ws)) == {(NS2, frozenset({"solo-pool", "solo-twin"}))}


# --------------------------------------------------------------------------- #
# The daily check
# --------------------------------------------------------------------------- #


def _keep(ws, ips, ns=toc.NS):
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        poolmod.KEPT, who="Avery", source="chat", cluster_id="c1", pool_id=ledger.CLUSTER,
        at=toc.AT, key=["+".join(ips)],
        detail={"namespace": ns, "inference_pools": list(ips), "who": "Avery",
                "quote": "keep them apart"})])


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return toc.fk.write_workspace(tmp_path / "ws")


def test_a_kept_set_makes_no_card_and_a_different_set_still_asks(ws):
    _keep(ws, ["oak-pool", "pine-pool"])
    abc = ("elm", "oak", "pine")
    toc._write(ws, {toc.D1: toc._day(),
                    toc.D2: toc._day([(toc.AB, toc._pods(4)), (abc, ["pine-c-00"])])})
    out = toc._tick(ws, toc.D1, toc.D2)
    cards = toc._cards(ws)
    assert [c["key"] for c in cards.values()] == [[toc.KIND, toc.NS, "elm+oak+pine"]]
    doc, _ended = out[toc.D2]
    [kept] = [t for t in doc["pools"]["new"] if t.get("pools") == list(toc.AB)]
    assert kept["quiet"] is True and "Avery's word" in kept["quiet_why"]
    # The next day changes nothing for it either.
    toc._write(ws, {toc.D3: toc._day([(toc.AB, toc._pods(4, "pine-b"))])})
    toc._tick(ws, toc.D3)
    assert len(toc._cards(ws)) == 1


def test_without_a_kept_set_the_card_comes_as_before(ws):
    _keep(ws, ["oak-pool", "pine-pool"], ns="another-namespace")
    toc._write(ws, {toc.D1: toc._day(), toc.D2: toc._day([(toc.AB, toc._pods(4))])})
    toc._tick(ws, toc.D1, toc.D2)
    assert [c["key"] for c in toc._cards(ws).values()] == [[toc.KIND, toc.NS, "oak+pine"]]


@pytest.mark.parametrize("field, value", [
    ("quote", "something else"), ("who", "Someone Else"), ("set", "ns9/a+ns9/b"),
    ("namespace", "another-namespace"), ("inference_pools", ["app-prefill", "app-decode"]),
    ("servers", 99)])
def test_a_kept_set_edited_in_the_bundle_by_hand_is_refused(twin, field, value):
    """Also the namespace and InferencePools, which the daily check reads."""
    o = twin
    code, _ = _drafted(o, "--all", "--overlap", f"{SET}=keep", "--who", OWNER,
                       "--quote", "keep both")
    p = fast.bundle_path(o.ws)
    doc = json.loads(p.read_text())
    assert doc["overlaps_kept"][0][field] != value
    doc["overlaps_kept"][0][field] = value
    p.write_text(json.dumps(doc))
    rc, out = o.run(*_approve_argv(o, code))
    assert rc == 1 and "does not match its own code" in out, out
    assert not [e for e in ledger.read(ledger.workspace_events(o.ws))
                if e["kind"] == poolmod.KEPT]


# --------------------------------------------------------------------------- #
# The interview path's cluster draft
# --------------------------------------------------------------------------- #


def test_the_cluster_draft_names_the_set_and_asks_once(ws, tmp_path):
    import test_cluster_discover as tcd
    pools = {"items": tcd.POOLS["items"] + [
        tcd.ipool("shared-serving", "alpha-twin", tcd.SEL_A, "alpha-epp")]}
    env = tcd._kubeconfig(tmp_path)
    cd.find(ws, runner=tcd.FakeKubectl({}, pools=pools, routes=tcd.ROUTES), environ=env)

    def draft(picks, ids=()):
        fake = tcd.FakeKubectl({"shared-serving": tcd.SHARED}, pools=pools)
        res = cd.draft(ws, picks=picks, ids=ids, cluster_id="demo",
                       token_file="~/.prom_token", by="agent", runner=fake, environ=env)
        assert {c[6] for c in fake.calls} == set(cd.DRAFT_TYPES)   # nothing extra read
        return res

    res = draft(["shared-serving/alpha-pool"])
    [s] = res["overlaps"]
    assert s["set"] == "shared-serving/alpha-pool+shared-serving/alpha-twin"
    said = [n for n in res["notes"] if "select the same servers" in n]
    assert len(said) == 1, res["notes"]
    assert "5 servers (all of alpha-pool's 5; all of alpha-twin's 5); alpha-twin was not " \
           "picked" in said[0]
    assert "Ask the owner once for this set" in said[0]
    assert "checked twice, and one problem may show up as two findings" in said[0]
    meta = json.loads((cd.folder(ws) / cd.DRAFT / "draft.json").read_text())
    assert [x["set"] for x in meta["overlaps"]] == [s["set"]]
    res = draft(["shared-serving/alpha-pool", "shared-serving/alpha-twin"],
                ids=["shared-serving/alpha-pool=alpha", "shared-serving/alpha-twin=alpha"])
    [said] = [n for n in res["notes"] if "select the same servers" in n]
    assert said.endswith("They are drafted as one pool, alpha.")
