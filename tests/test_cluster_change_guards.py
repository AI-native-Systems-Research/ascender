"""The guards around writing cluster.yaml (ascender.cluster_change) that
tests/test_cluster_change.py does not reach: a second go after a go, a
proposed file that no longer loads, an older backup that must not be
overwritten, the owner's answer from a source that is not a person, the
standing rule without a grant, and answer cards that name no draft or the
wrong code. Each refusal leaves cluster.yaml as it was. Every workspace is
a scratch folder."""
from __future__ import annotations

import json

import pytest

from ascender import cluster_change as cc, inbox, ledger, unattended
from detectors.core import scope

WHO = "Avery"
AT = "2026-11-28T10:00:00Z"

CLUSTER = """\
# Cluster facts. The owner's comments stay.
cluster_id: c1
prometheus:
  url: https://prom.example
pools:
  - id: main
    namespace: main-serving
    inference_pool: main-prod
    expected_servers: 4
epps:
  - {name: main-epp, pool: main, role: active, since: null}
"""


class _Grant:
    def __init__(self, ok=True, why=""):
        self.ok, self.why = ok, why

    def record(self):
        return {"who": "ascender", "source": cc.RULE_SOURCE}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _changed(ws):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == cc.CHANGED]


def _draft(ws, *, ask=True, name="more-servers", servers=5):
    ops = cc.parse_ops(add_inference_pool=[f"main=main-prod-{servers}"])
    return cc.draft(ws, why="main gets a second inference pool", by="agent", ops=ops,
                    name=name, ask=ask)


def _go(ws, res, digest=None):
    return cc.decide(ws, res["name"], "approve", digest=digest or res["code"], who=WHO,
                     source="chat", quote=f"go {res['code']}")


def _unchanged(ws):
    return (ws / "cluster.yaml").read_text() == CLUSTER and not _changed(ws) \
        and not list(ws.glob("cluster.yaml.bak-*"))


# --------------------------------------------------------------------------- #
# decide
# --------------------------------------------------------------------------- #


def test_a_choice_that_is_not_approve_or_reject_is_refused(ws):
    res = _draft(ws)
    with pytest.raises(cc.ClusterChangeError, match="approve .* or reject"):
        cc.decide(ws, res["name"], "maybe", digest=res["code"], who=WHO, source="chat",
                  quote=f"go {res['code']}")
    assert _unchanged(ws)


def test_a_second_go_with_another_code_after_a_go_is_refused(ws):
    res = _draft(ws)
    assert _go(ws, res)["state"] == "approved"
    after = (ws / "cluster.yaml").read_text()
    with pytest.raises(cc.ClusterChangeError, match="already approved; draft a new change"):
        _go(ws, res, digest="0123456789ab")
    assert (ws / "cluster.yaml").read_text() == after and len(_changed(ws)) == 1


def _no(ws, res):
    return cc.decide(ws, res["name"], "reject", digest=res["code"], who=WHO, source="chat")


def test_a_go_after_a_no_on_the_same_draft_is_refused_not_already(ws):
    res = _draft(ws)
    assert _no(ws, res)["state"] == "rejected"
    with pytest.raises(cc.ClusterChangeError, match="was rejected .*nothing was written"):
        _go(ws, res)
    assert _unchanged(ws)
    assert _no(ws, res)["state"] == "already"        # the same no again is still safe


def test_a_no_after_a_go_on_the_same_draft_is_refused_not_already(ws):
    res = _draft(ws)
    assert _go(ws, res)["state"] == "approved"
    after = (ws / "cluster.yaml").read_text()
    with pytest.raises(cc.ClusterChangeError, match="already approved .*was changed"):
        _no(ws, res)
    assert (ws / "cluster.yaml").read_text() == after and len(_changed(ws)) == 1
    assert not [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == cc.REJECTED]


# --------------------------------------------------------------------------- #
# _write
# --------------------------------------------------------------------------- #


def test_a_proposed_file_that_no_longer_loads_is_not_written(ws):
    """The drafted file matches its recorded sha256 but no longer loads:
    nothing is written, not even the backup."""
    res = _draft(ws, ask=False)
    d = ws / "cluster-changes" / res["name"]
    bad = b"cluster_id: c1\npools: not-a-list\n"
    (d / "cluster.yaml").write_bytes(bad)
    doc = json.loads((d / "change.json").read_text())
    doc["new_sha256"] = cc._sha(bad)
    (d / "change.json").write_text(json.dumps(doc))
    with pytest.raises(cc.ClusterChangeError, match="no longer loads.*nothing was written"):
        cc.apply_owner(ws, res["name"], who=WHO, source="chat", item="i1", choice="declare")
    assert _unchanged(ws)


def test_an_older_backup_of_another_file_is_kept(ws):
    """A backup of the same day and name that holds another file is not
    overwritten: the new backup gets the old file's sha in its name."""
    res = _draft(ws, ask=False)
    older = ws / f"cluster.yaml.bak-{AT[:10]}-{res['name']}"
    older.write_text("# an older cluster.yaml\n")
    out = cc.apply_under_rule(ws, res["name"], grant=_Grant(), at=AT)
    assert out["state"] == "approved"
    assert older.read_text() == "# an older cluster.yaml\n"
    kept = ws / f"cluster.yaml.bak-{AT[:10]}-{res['name']}-{cc._sha(CLUSTER.encode())[:8]}"
    assert out["backup"] == kept.name and kept.read_text() == CLUSTER
    assert scope.load_cluster(ws / "cluster.yaml").pool("main").inference_pools == \
        ("main-prod", "main-prod-5")


# --------------------------------------------------------------------------- #
# apply_owner
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("source, who, match", [
    ("standing-rule", WHO, "only the owner answers this"),
    ("tick", WHO, "only the owner answers this"),
    ("chat", "", "say who chose"),
    ("chat", "ascender", "is not a person"),
])
def test_the_owners_answer_is_refused_from_anyone_but_a_person(ws, source, who, match):
    res = _draft(ws, ask=False)
    with pytest.raises(cc.ClusterChangeError, match=match):
        cc.apply_owner(ws, res["name"], who=who, source=source, item="i1", choice="declare")
    assert _unchanged(ws)


def test_the_owners_answer_is_refused_unattended(ws):
    res = _draft(ws, ask=False)
    with pytest.raises(unattended.Refused):
        cc.apply_owner(ws, res["name"], who=WHO, source="chat", item="i1", choice="declare",
                       environ={unattended.ENV: "1"})
    assert _unchanged(ws)


def test_the_owners_answer_twice_writes_once(ws):
    res = _draft(ws, ask=False)
    first = cc.apply_owner(ws, res["name"], who=WHO, source="chat", item="i1",
                           choice="declare")
    after = (ws / "cluster.yaml").read_text()
    again = cc.apply_owner(ws, res["name"], who=WHO, source="chat", item="i1",
                           choice="declare")
    assert first["state"] == "approved" and again["state"] == "already"
    assert again["event"] == first["event"] and again["backup"] == first["backup"]
    assert (ws / "cluster.yaml").read_text() == after and len(_changed(ws)) == 1


# --------------------------------------------------------------------------- #
# apply_under_rule
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("grant, why", [(None, "no grant"),
                                        (_Grant(ok=False, why="the rule is off"),
                                         "the rule is off")])
def test_the_standing_rule_without_a_grant_is_refused(ws, grant, why):
    res = _draft(ws, ask=False)
    with pytest.raises(cc.ClusterChangeError, match=f"does not cover cluster changes: {why}"):
        cc.apply_under_rule(ws, res["name"], grant=grant)
    assert _unchanged(ws)


def test_the_standing_rule_twice_writes_once(ws):
    res = _draft(ws, ask=False)
    first = cc.apply_under_rule(ws, res["name"], grant=_Grant(), at=AT)
    again = cc.apply_under_rule(ws, res["name"], grant=_Grant(), at=AT)
    assert first["state"] == "approved" and again["state"] == "already"
    assert again["event"] == first["event"] and len(_changed(ws)) == 1


def test_a_missing_proposed_file_is_refused_under_the_rule(ws):
    """owner_only_changes cannot read the proposed file and leaves it to the
    write, which refuses it."""
    res = _draft(ws, ask=False)
    dr = cc.load(ws, res["name"])
    (ws / "cluster-changes" / res["name"] / "cluster.yaml").unlink()
    assert cc.owner_only_changes(ws, dr) == []
    with pytest.raises(cc.ClusterChangeError, match="not the file that was drafted"):
        cc.apply_under_rule(ws, res["name"], grant=_Grant())
    assert _unchanged(ws)


# --------------------------------------------------------------------------- #
# answer: the card
# --------------------------------------------------------------------------- #


def test_a_card_that_names_no_draft_is_refused(ws):
    res = _draft(ws)
    item = inbox.find_item(ws, res["item"])
    with pytest.raises(cc.ClusterChangeError, match="names no cluster change draft"):
        cc.answer(ws, dict(item, draft=""), {"choice": "go", "source": "chat",
                                             "who": WHO, "quote": f"go {res['code']}"})
    assert _unchanged(ws)


def test_a_card_whose_short_code_is_not_its_drafts_is_refused(ws):
    res = _draft(ws)
    item = inbox.find_item(ws, res["item"])
    with pytest.raises(cc.ClusterChangeError, match="short code is not its draft's"):
        cc.answer(ws, dict(item, short_code="0123456789ab"),
                  {"choice": "go", "source": "chat", "who": WHO,
                   "quote": "go 0123456789ab"})
    assert _unchanged(ws)


def test_an_answer_that_is_not_go_or_no_is_refused(ws):
    res = _draft(ws)
    item = inbox.find_item(ws, res["item"])
    with pytest.raises(cc.ClusterChangeError, match="write go or no"):
        cc.answer(ws, item, {"choice": "later", "source": "chat", "who": WHO})
    assert _unchanged(ws)


# --------------------------------------------------------------------------- #
# A new namespace asks first, also under the standing rule (issue #423)
# --------------------------------------------------------------------------- #


def test_the_standing_rule_refuses_a_pool_in_a_new_namespace(ws):
    ops = cc.parse_ops(add_pool=["pool-b=ns-two"])
    res = cc.draft(ws, why="servers in ns-two", by="agent", ops=ops, name="new-ns", ask=False)
    assert cc.new_namespaces(ws, cc.load(ws, res["name"])) == ["ns-two"]
    with pytest.raises(cc.ClusterChangeError, match="adds namespace ns-two, which no pool is "
                                                    "in.*never the standing rule"):
        cc.apply_under_rule(ws, res["name"], grant=_Grant())
    assert _unchanged(ws)


def test_the_standing_rule_refuses_a_whole_file_that_adds_a_namespace(ws, tmp_path):
    """A draft made with --file names no op: the files are compared."""
    other = tmp_path / "proposed.yaml"
    other.write_text(CLUSTER.replace("epps:\n", "  - id: pool-b\n    namespace: ns-two\n"
                                                "epps:\n"))
    res = cc.draft(ws, why="a whole file", by="agent", file=other, name="whole", ask=False)
    with pytest.raises(cc.ClusterChangeError, match="adds namespace ns-two"):
        cc.apply_under_rule(ws, res["name"], grant=_Grant())
    assert _unchanged(ws)


def test_the_standing_rule_refuses_a_pool_moved_to_a_new_namespace(ws, tmp_path):
    other = tmp_path / "proposed.yaml"
    other.write_text(CLUSTER.replace("namespace: main-serving", "namespace: ns-two"))
    res = cc.draft(ws, why="moved", by="agent", file=other, name="moved", ask=False)
    with pytest.raises(cc.ClusterChangeError, match="adds namespace ns-two"):
        cc.apply_under_rule(ws, res["name"], grant=_Grant())
    assert _unchanged(ws)


def test_the_standing_rule_still_adds_a_pool_in_a_namespace_already_watched(ws):
    ops = cc.parse_ops(add_pool=["side=main-serving"])
    res = cc.draft(ws, why="a second pool", by="agent", ops=ops, name="side", ask=False)
    assert cc.new_namespaces(ws, cc.load(ws, res["name"])) == []
    assert cc.apply_under_rule(ws, res["name"], grant=_Grant(), at=AT)["state"] == "approved"
    assert scope.load_cluster(ws / "cluster.yaml").pool("side").namespace == "main-serving"


def test_the_owners_go_adds_a_pool_in_a_new_namespace(ws):
    ops = cc.parse_ops(add_pool=["pool-b=ns-two"])
    res = cc.draft(ws, why="servers in ns-two", by="agent", ops=ops, name="new-ns", ask=False)
    out = cc.apply_owner(ws, res["name"], who=WHO, source="chat", item="i1", choice="declare")
    assert out["state"] == "approved"
    assert scope.load_cluster(ws / "cluster.yaml").pool("pool-b").namespace == "ns-two"
    [ev] = _changed(ws)
    assert ev["who"] == WHO and (ws / out["backup"]).read_text() == CLUSTER


def test_ops_add_namespace_names_only_namespaces_no_pool_is_in(ws):
    ops = cc.parse_ops(add_pool=["pool-b=ns-two", "side=main-serving"])
    assert cc.ops_add_namespace(ws, ops) == ["ns-two"]
    (ws / "cluster.yaml").write_text("pools: [\n")
    assert cc.ops_add_namespace(ws, ops) == []
