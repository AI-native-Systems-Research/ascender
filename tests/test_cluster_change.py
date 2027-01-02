"""cluster.yaml changed only with the owner's go (ascender.cluster_change;
owner, 2026-12-02: "the agent should be able to change cluster.yaml with my
permission").

A draft is written beside the file and changes nothing; applying refuses
without a go, with a wrong code, unattended, under the standing rule (or
from Ascender, the tick or an agent) and when the file changed since the
draft; a valid go writes the file, keeps the old copy and its comments, and
logs the event with the owner's words. A `declare` answer on a pool-change
item is the owner's go: the edit is made at once (owner, 2026-12-03); read
unattended from an answer file, only under the standing rule, else it
drafts a go card as before. Every workspace here is a scratch
folder: nothing under the owner's workspaces is read or written."""
from __future__ import annotations

import json

import fake_certs
import pytest
import yaml

from ascender import cluster_change as cc, inbox, ledger, unattended
from ascender.cases import apply as apply_mod
from ascender.changes import rollout
from detectors.core import scope

WHO = "Avery"
DAY = "2026-11-28"

CLUSTER = """\
# Cluster facts. Private. The owner's comments stay.
cluster_id: c1
prometheus:
  url: https://prom.example
pools:
  - id: main
    namespace: main-serving
    # Only needed when a namespace holds more than one pool.
    server_label: {name: llm_d_ai_guide, value: main-prod}
    # The InferencePool name every EPP's --pool-name gives.
    inference_pool: main-prod      # confirmed by the owner
    model: some/model                # the served model name
    expected_servers: 4

  # A second namespace.
  - id: other
    namespace: other-serving
    inference_pool: other-ip

epps:
  # name, pool, role, since
  - {name: main-epp-v1, pool: main, role: spare, since: null}
  - {name: main-epp-prefill, pool: main, role: active, since: '2026-11-03'}   # prefill router
  - {name: other-epp, pool: other, role: active, since: null}
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _decode_draft(ws, **kw):
    ops = cc.parse_ops(add_inference_pool=["main=main-prod-decode"],
                       set_epp=["main-epp-decode=main:active:2026-11-28"])
    return cc.draft(ws, why="main runs a decode router too", by="agent", ops=ops,
                    name="main-decode", **kw)


def _apply(ws, environ=None):
    return apply_mod.apply(ws, tools=object(), appr=object(), environ=environ or {},
                           out=lambda s: None)


def _answer_file(ws, iid, **fields):
    p = inbox.answers_dir(ws) / f"{iid}.yaml"        # the owner's file, scratch folder only
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{k}: {v}\n" for k, v in fields.items()))


# --------------------------------------------------------------------------- #
# The draft
# --------------------------------------------------------------------------- #


def test_a_draft_is_written_beside_the_file_and_changes_nothing(ws):
    res = _decode_draft(ws)
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    d = ws / "cluster-changes" / "main-decode"
    new = (d / "cluster.yaml").read_text()
    doc = yaml.safe_load(new)
    assert doc["pools"][0]["inference_pool"] == ["main-prod", "main-prod-decode"]
    assert {"name": "main-epp-decode", "pool": "main", "role": "active",
            "since": "2026-11-28"} in doc["epps"]
    # Text patches: every comment and the order stay; the old line's comment too.
    for line in CLUSTER.splitlines():
        if line.strip().startswith("#") or line.startswith("cluster_id"):
            assert line in new.splitlines()
    assert "inference_pool: [main-prod, main-prod-decode]  # confirmed by the owner" in new
    assert "+    inference_pool: [main-prod, main-prod-decode]" in (d / "cluster.diff").read_text()
    ch = json.loads((d / "change.json").read_text())
    assert ch["schema"] == cc.SCHEMA and ch["base_sha256"] == cc._sha(CLUSTER.encode())
    assert res["sha256"] == cc.sha_of(ch["base_sha256"], ch["new_sha256"])
    # It loads with the loader every command uses.
    c = scope.cluster_from_dict(doc)
    assert c.pool("main").inference_pools == ("main-prod", "main-prod-decode")
    # The go card: a short code, in the inbox, waiting on the owner.
    it = inbox.find_item(ws, res["item"])
    assert it["kind"] == "cluster-change" and it["short_code"] == res["sha256"][:12]
    assert it["kind"] in inbox.GO_KINDS and inbox.status(ws, it) == "open"
    words = inbox.item_text(it)
    assert "Pool main adds InferencePool main-prod-decode" in words
    assert "What it widens:" in words and "no new namespace" in words
    assert f"Draft sha256: `{res['sha256']}`" in words
    assert _events(ws, cc.DRAFTED) and not _events(ws, cc.CHANGED)


def test_drafting_twice_is_the_same_draft_and_item(ws):
    a, b = _decode_draft(ws), _decode_draft(ws)
    assert a["sha256"] == b["sha256"] and a["item"] == b["item"]
    assert len([i for i in inbox.items(ws) if i["kind"] == "cluster-change"]) == 1


def test_a_draft_that_does_not_load_is_refused_and_nothing_is_written(ws, tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(CLUSTER.replace("inference_pool: other-ip", "inference_pool: main-prod\n"
                                   "    server_label: {name: l, value: v}")
                   .replace("other-serving", "main-serving"))
    with pytest.raises(cc.ClusterChangeError, match="does not load"):
        cc.draft(ws, why="x", by="agent", file=bad, name="bad")
    with pytest.raises(cc.ClusterChangeError, match="not in cluster.yaml"):
        cc.draft(ws, why="x", by="agent", name="bad2",
                 ops=cc.parse_ops(set_epp=["e=nope:active"]))
    assert not (ws / "cluster-changes").exists() and not inbox.items(ws)
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_a_new_namespace_says_which_reads_are_new(ws):
    res = cc.draft(ws, why="watch the batch pool", by="agent", name="batch",
                   ops=cc.parse_ops(add_pool=["batch=batch-serving:batch-ip"]))
    ex = res["explain"]
    assert any("batch-serving" in w and "A6" in w for w in ex["widens"])
    assert any(r.startswith("batch-serving: Prometheus") for r in ex["new_reads"])
    new = yaml.safe_load((ws / "cluster-changes" / "batch" / "cluster.yaml").read_text())
    assert new["pools"][-1] == {"id": "batch", "namespace": "batch-serving",
                                "inference_pool": "batch-ip"}


def test_retiring_a_pool_keeps_its_lines_as_comments(ws):
    cc.draft(ws, why="it is gone", by="agent", name="retire-other",
             ops=cc.parse_ops(retire_pool=["other"]))
    text = (ws / "cluster-changes" / "retire-other" / "cluster.yaml").read_text()
    c = scope.cluster_from_dict(yaml.safe_load(text))
    assert c.pool_ids() == ["main"] and not c.epps_for("other")
    assert "  # - id: other" in text and "# - {name: other-epp" in text


# --------------------------------------------------------------------------- #
# The go
# --------------------------------------------------------------------------- #


def test_applying_is_refused_without_a_go(ws):
    res = _decode_draft(ws)
    with pytest.raises(cc.ClusterChangeError, match="own words"):
        cc.decide(ws, "main-decode", "approve", digest=res["code"], who=WHO, source="chat")
    with pytest.raises(cc.ClusterChangeError, match="short code"):
        cc.decide(ws, "main-decode", "approve", digest=res["code"], who=WHO, source="chat",
                  quote="yes, do it")
    # A no changes nothing.
    out = apply_mod.answer(ws, res["item"], choice="no", who=WHO, source="chat",
                           tools=object(), appr=object(), environ={})
    assert "rejected" in out["result"]
    assert (ws / "cluster.yaml").read_text() == CLUSTER and not _events(ws, cc.CHANGED)


def test_the_chat_command_takes_a_plain_yes_and_warns(ws, capsys):
    """Issue #418: `cluster change approve` gets the code from --digest; the
    owner's words need not hold it. The event says which kind of yes it was."""
    from ascender import cli, owner_words
    res = _decode_draft(ws)
    argv = ["cluster", "change", "approve", "main-decode", "--workspace", str(ws),
            "--digest", res["code"], "--who", WHO]
    assert cli.main(argv + ["--quote", " "]) == 1
    assert "own words" in capsys.readouterr().out
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    assert cli.main(argv + ["--quote", "yes, do it"]) == 0
    out = capsys.readouterr().out
    assert "approved" in out and owner_words.WARNING in out
    [ev] = _events(ws, cc.CHANGED)
    assert ev["detail"]["reply_has_code"] is False and ev["detail"]["quote"] == "yes, do it"


def test_an_inbox_card_go_without_the_digest_still_needs_the_code(ws):
    """Without --digest, the owner's words must hold the card's code (the page
    fills it in; issue #418)."""
    res = _decode_draft(ws)
    with pytest.raises((cc.ClusterChangeError, apply_mod.stages.StageError),
                       match="short code"):
        apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat",
                         quote="yes, do it", tools=object(), appr=object(), environ={})
    assert (ws / "cluster.yaml").read_text() == CLUSTER and not _events(ws, cc.CHANGED)


def test_an_inbox_card_go_takes_a_plain_yes_with_the_digest(ws):
    """Issue #418: on a cluster-change card, `inbox answer --digest` takes the
    code from the agent; the owner's words need not hold it."""
    res = _decode_draft(ws)
    out = apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat",
                           quote="yes, change it", digest=res["code"], tools=object(),
                           appr=object(), environ={})
    assert "approved" in out["result"]
    assert "main-prod-decode" in (ws / "cluster.yaml").read_text()
    [ev] = _events(ws, cc.CHANGED)
    assert ev["detail"]["reply_has_code"] is False
    assert ev["detail"]["quote"] == "yes, change it"
    assert inbox.status(ws, inbox.find_item(ws, res["item"])) == "handled"


def test_an_inbox_card_go_with_the_digest_and_the_code_in_the_reply(ws):
    res = _decode_draft(ws)
    apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat",
                     quote=f"yes {res['code']}", digest=res["sha256"][:16], tools=object(),
                     appr=object(), environ={})
    [ev] = _events(ws, cc.CHANGED)
    assert ev["detail"]["reply_has_code"] is True


@pytest.mark.parametrize("digest", ["", "0123456789ab", "short"])
def test_an_inbox_card_go_is_refused_with_a_wrong_digest(ws, digest):
    res = _decode_draft(ws)
    with pytest.raises(apply_mod.stages.StageError, match="does not name this card"):
        apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat",
                         quote=f"yes {res['code']}", digest=digest, tools=object(),
                         appr=object(), environ={})
    assert (ws / "cluster.yaml").read_text() == CLUSTER and not _events(ws, cc.CHANGED)
    assert inbox.status(ws, inbox.find_item(ws, res["item"])) == "open"


def test_an_inbox_card_go_with_the_digest_needs_the_owners_words(ws):
    res = _decode_draft(ws)
    with pytest.raises(apply_mod.stages.StageError, match="what the owner typed"):
        apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat", quote="  ",
                         digest=res["code"], tools=object(), appr=object(), environ={})
    assert (ws / "cluster.yaml").read_text() == CLUSTER and not _events(ws, cc.CHANGED)


def test_an_inbox_card_go_with_a_stale_digest_is_refused(ws):
    """A redraft closes the card; its code no longer fits anything."""
    first = _decode_draft(ws)
    ops = cc.parse_ops(add_inference_pool=["main=main-prod-decode"])
    cc.draft(ws, why="only the InferencePool", by="agent", ops=ops, name="main-decode")
    with pytest.raises(apply_mod.stages.StageError):
        apply_mod.answer(ws, first["item"], choice="go", who=WHO, source="chat",
                         quote="yes", digest=first["code"], tools=object(), appr=object(),
                         environ={})
    assert (ws / "cluster.yaml").read_text() == CLUSTER and not _events(ws, cc.CHANGED)


def test_an_inbox_card_go_with_the_digest_is_refused_unattended(ws):
    res = _decode_draft(ws)
    with pytest.raises(unattended.Refused):
        apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat", quote="yes",
                         digest=res["code"], tools=object(), appr=object(),
                         environ={unattended.ENV: "1"})
    assert (ws / "cluster.yaml").read_text() == CLUSTER and not _events(ws, cc.CHANGED)


def test_the_inbox_answer_command_takes_the_digest_and_warns(ws, capsys):
    from ascender import cli, owner_words
    res = _decode_draft(ws)
    assert cli.main(["inbox", "answer", res["item"], "--workspace", str(ws), "--choice", "go",
                     "--digest", res["code"], "--who", WHO, "--quote", "yes, change it"]) == 0
    out = capsys.readouterr().out
    assert "approved" in out and owner_words.WARNING in out
    assert "main-prod-decode" in (ws / "cluster.yaml").read_text()


def test_the_card_tells_the_agent_to_pass_the_digest(ws):
    res = _decode_draft(ws)
    text = cc.card_text(ws, cc.load(ws, "main-decode"))
    assert f"--choice go --digest {res['code']}" in text
    assert "reply with the short code" not in text


def test_applying_is_refused_with_a_wrong_code(ws):
    res = _decode_draft(ws)
    with pytest.raises(apply_mod.stages.StageError, match="short code"):
        apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat",
                         quote="go 0123456789ab", tools=object(), appr=object(), environ={})
    with pytest.raises(cc.ClusterChangeError, match="changed since it was asked"):
        cc.decide(ws, "main-decode", "approve", digest="0123456789ab", who=WHO,
                  source="chat", quote="go 0123456789ab")
    # An answer file with a wrong code is left as it is.
    _answer_file(ws, res["item"], item=res["item"], choice="go", code="0123456789ab", who=WHO)
    done = _apply(ws)
    assert not done["done"] and "short code" in done["left"][0]
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_applying_is_refused_unattended_even_from_an_answer_file(ws):
    res = _decode_draft(ws)
    env = {unattended.ENV: "1"}
    with pytest.raises(unattended.Refused):
        cc.decide(ws, "main-decode", "approve", digest=res["code"], who=WHO, source="chat",
                  quote=f"go {res['code']}", environ=env)
    with pytest.raises(unattended.Refused):
        cc.decide(ws, "main-decode", "approve", digest=res["code"], who=WHO, source="inbox",
                  quote=f"go {res['code']}", environ=env)
    _answer_file(ws, res["item"], item=res["item"], choice="go", code=res["code"], who=WHO)
    done = _apply(ws, environ=env)
    assert not done["done"] and "unattended" in done["left"][0]
    assert inbox.status(ws, inbox.find_item(ws, res["item"])) == "answered"
    assert (ws / "cluster.yaml").read_text() == CLUSTER


@pytest.mark.parametrize("source, who", [("standing-rule", "ascender"), ("chat", "ascender"),
                                         ("tick", WHO), ("agent", WHO), ("chat", "tick")])
def test_applying_is_refused_under_the_standing_rule_or_from_ascender(ws, source, who):
    res = _decode_draft(ws)
    with pytest.raises(cc.ClusterChangeError):
        cc.decide(ws, "main-decode", "approve", digest=res["code"], who=who, source=source,
                  quote=f"go {res['code']}")
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_the_standing_rule_lists_detected_cluster_changes_only():
    """Owner, 2026-12-03: detected changes are picked up under the rule; a
    change drafted by hand, or one Ascender can't tell, still asks. And the
    rule never gives a go on a card (above)."""
    from ascender import standing_rule
    assert standing_rule.CLUSTER_CHANGE in standing_rule.STEPS
    assert [s for s in standing_rule.STEPS if "cluster" in s] == [standing_rule.CLUSTER_CHANGE]
    assert any("cluster.yaml" in s and "by hand" in s for s in standing_rule.STILL_ASKS)
    assert cc.RULE_SOURCE == standing_rule.SOURCE


def test_applying_is_refused_when_the_file_changed_since_the_draft(ws):
    res = _decode_draft(ws)
    edited = CLUSTER.replace("expected_servers: 4", "expected_servers: 5")
    (ws / "cluster.yaml").write_text(edited)              # the owner, by hand
    with pytest.raises(cc.ClusterChangeError, match="changed since the draft"):
        cc.decide(ws, "main-decode", "approve", digest=res["code"], who=WHO, source="chat",
                  quote=f"go {res['code']}")
    assert (ws / "cluster.yaml").read_text() == edited and not _events(ws, cc.CHANGED)
    assert "out of date" in cc.status(ws)[0]["state"]
    # And a draft file edited after the draft is not applied either.
    (ws / "cluster.yaml").write_text(CLUSTER)
    p = ws / "cluster-changes" / "main-decode" / "cluster.yaml"
    p.write_text(p.read_text() + "# sneaked in\n")
    with pytest.raises(cc.ClusterChangeError, match="not the file that was drafted"):
        cc.decide(ws, "main-decode", "approve", digest=res["code"], who=WHO, source="chat",
                  quote=f"go {res['code']}")


def test_a_card_left_out_of_date_by_another_go_says_why(ws, capsys):
    """Issue #252: two changes drafted from the same file wait together;
    the first go changes the file, so the second go is refused. Its card
    says so and names the change that moved the file, instead of looking
    stuck."""
    from ascender import guide
    from ascender.cli import main as cli_main
    first = _decode_draft(ws)
    second = cc.draft(ws, why="other serves a second pool", by="agent", name="other-two",
                      ops=cc.parse_ops(add_inference_pool=["other=other-ip-2"]))
    one, two = (inbox.find_item(ws, r["item"]) for r in (first, second))
    assert cc.out_of_date(ws, one) is None and cc.out_of_date(ws, two) is None
    assert guide.item_plain_for(ws, two)["out_of_date"] is None
    cc.decide(ws, "main-decode", "approve", digest=first["code"], who=WHO, source="chat",
              quote=f"go {first['code']}")
    [ev] = _events(ws, cc.CHANGED)
    said = cc.out_of_date(ws, two)
    assert said.startswith("Out of date.") and "cluster change main-decode" in said
    assert ev["event_id"] in said and "Draft the same edits again" in said
    assert guide.item_plain_for(ws, two)["out_of_date"] == said
    # The approved card is handled: nothing to say on it.
    assert cc.out_of_date(ws, one) is None
    assert "out_of_date" not in guide.item_plain_for(ws, one)
    # The go is still refused, with the same cause, and writes nothing.
    before = (ws / "cluster.yaml").read_text()
    with pytest.raises(cc.ClusterChangeError, match="changed since the draft"):
        cc.decide(ws, "other-two", "approve", digest=second["code"], who=WHO, source="chat",
                  quote=f"go {second['code']}")
    assert (ws / "cluster.yaml").read_text() == before
    # `ascender inbox show` prints it under the plain words.
    capsys.readouterr()
    assert cli_main(["inbox", "show", second["item"], "--workspace", str(ws)]) == 0
    assert said in capsys.readouterr().out


def test_a_hand_edit_leaves_a_card_out_of_date_with_no_change_named(ws):
    res = _decode_draft(ws)
    (ws / "cluster.yaml").write_text(CLUSTER.replace("expected_servers: 4",
                                                     "expected_servers: 5"))
    said = cc.out_of_date(ws, inbox.find_item(ws, res["item"]))
    assert said.startswith("Out of date. cluster.yaml changed since this change was drafted. ")
    assert "was approved" not in said
    # Back to the drafted file: the go would apply again.
    (ws / "cluster.yaml").write_text(CLUSTER)
    assert cc.out_of_date(ws, inbox.find_item(ws, res["item"])) is None


def test_a_valid_go_writes_the_file_keeps_the_old_copy_and_logs_the_event(ws):
    res = _decode_draft(ws)
    quote = f"yes, go {res['code']}"
    out = apply_mod.answer(ws, res["item"], choice="go", who=WHO, source="chat", quote=quote,
                           tools=object(), appr=object(), environ={})
    assert "approved" in out["result"]
    new = (ws / "cluster.yaml").read_text()
    assert new == (ws / "cluster-changes" / "main-decode" / "cluster.yaml").read_text()
    assert "# The InferencePool name every EPP's --pool-name gives." in new
    assert "  # A second namespace." in new
    backups = sorted(ws.glob("cluster.yaml.bak-*-main-decode"))
    assert len(backups) == 1 and backups[0].read_text() == CLUSTER
    c = scope.load_cluster(ws / "cluster.yaml")
    assert c.pool("main").inference_pools == ("main-prod", "main-prod-decode")
    assert sorted(e.name for e in c.active_epps("main")) == ["main-epp-decode",
                                                            "main-epp-prefill"]
    [ev] = _events(ws, cc.CHANGED)
    assert ev["who"] == WHO and ev["source"] == "chat" and ev["detail"]["quote"] == quote
    assert ev["detail"]["cluster_before_sha256"] == cc._sha(CLUSTER.encode())
    assert ev["detail"]["cluster_sha256"] == cc._sha(new.encode())
    assert ev["detail"]["sha256"] == res["sha256"] and ev["at"]
    assert inbox.status(ws, inbox.find_item(ws, res["item"])) == "handled"
    # Safe twice: the same go again changes nothing more.
    again = cc.decide(ws, "main-decode", "approve", digest=res["code"], who=WHO, source="chat",
                      quote=quote)
    assert again["state"] == "already" and len(_events(ws, cc.CHANGED)) == 1


def test_a_go_in_an_answer_file_is_applied_by_an_attended_inbox_apply(ws):
    res = _decode_draft(ws)
    _answer_file(ws, res["item"], item=res["item"], choice="go", code=res["code"], who=WHO)
    done = _apply(ws)
    assert done["done"] and "approved" in done["done"][0]
    [ev] = _events(ws, cc.CHANGED)
    assert ev["source"] == "inbox" and f"code: {res['code']}" in ev["detail"]["quote"]
    assert "main-prod-decode" in (ws / "cluster.yaml").read_text()


def test_a_go_in_chat_with_the_digest_and_who(ws):
    res = _decode_draft(ws)
    out = cc.decide(ws, "main-decode", "approve", digest=res["sha256"][:16], who=WHO,
                    source="chat", quote=f"approve {res['code']}")
    assert out["state"] == "approved"
    assert inbox.status(ws, inbox.find_item(ws, res["item"])) == "handled"


def test_a_redraft_closes_the_older_card(ws):
    first = _decode_draft(ws)
    ops = cc.parse_ops(add_inference_pool=["main=main-prod-decode"])
    second = cc.draft(ws, why="only the InferencePool", by="agent", ops=ops, name="main-decode")
    assert first["item"] != second["item"]
    assert inbox.status(ws, inbox.find_item(ws, first["item"])) == "handled"
    with pytest.raises(apply_mod.stages.StageError, match="already handled"):
        apply_mod.answer(ws, first["item"], choice="go", who=WHO, source="chat",
                         quote=f"go {first['code']}", tools=object(), appr=object(), environ={})


# --------------------------------------------------------------------------- #
# Pool-change answers draft the edit
# --------------------------------------------------------------------------- #


def _pool_change_item(ws, kind="possible-new-pool", key=("main-serving", "main-prod-decode"),
                      choices=("declare", "not-watched", "say"), **thing):
    iid_path, _ = inbox.write_item(
        ws, day=DAY, kind="pool-change", key=[kind, *key],
        title=f"{kind.replace('-', ' ')}: {' '.join(key)} ({DAY})", body="(test)",
        choices=[{"choice": c, "means": c} for c in choices], cluster_id="c1",
        pool_id="_cluster", refs=[f"changes/{DAY}.json"], created_by="ascender changes")
    iid = iid_path.stem
    ch = ws / "changes" / f"{DAY}.json"
    ch.parent.mkdir(exist_ok=True)
    ch.write_text(json.dumps({"inbox": [{"item_id": iid, "key": [kind, *key]}],
                              "pools": {"new": [dict(thing, kind=kind, key=list(key))]}}))
    return iid


def test_a_declare_answer_makes_the_edit_at_once(ws):
    """The owner's answer on the page is their go (owner, 2026-12-03): no
    second go card."""
    iid = _pool_change_item(ws, namespace="main-serving", inference_pool="main-prod-decode",
                            epps=["main-epp-decode"])
    out = apply_mod.answer(ws, iid, choice="declare", who=WHO, source="ui", value="main",
                           tools=object(), appr=object(), environ={})
    assert "cluster.yaml changed" in out["result"] and "go card" not in out["result"]
    assert not [i for i in inbox.items(ws) if i["kind"] == "cluster-change"]
    c = scope.load_cluster(ws / "cluster.yaml")
    assert c.pool("main").inference_pools == ("main-prod", "main-prod-decode")
    assert c.epp("main-epp-decode", "main-serving").role == "active"
    [ev] = _events(ws, cc.CHANGED)
    assert ev["source"] == "ui" and ev["who"] == WHO and ev["detail"]["item"] == iid
    assert ev["detail"]["answer"] == "declare"
    dr = cc.load(ws, ev["detail"]["name"])
    assert dr["ops"] == [{"op": "add_inference_pool", "pool": "main",
                          "inference_pool": "main-prod-decode"},
                         {"op": "set_epp", "name": "main-epp-decode", "pool": "main",
                          "role": "active", "since": DAY}]
    assert (ws / ev["detail"]["backup"]).read_text() == CLUSTER
    assert "# Only needed when a namespace holds more than one pool." in \
        (ws / "cluster.yaml").read_text()
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"


def test_a_declare_with_no_pool_named_drafts_a_new_pool(ws):
    iid = _pool_change_item(ws, key=("batch-serving", "batch-ip"), namespace="batch-serving",
                            inference_pool="batch-ip", epps=["batch-epp"])
    apply_mod.answer(ws, iid, choice="declare", who=WHO, source="chat", tools=object(),
                     appr=object(), environ={})
    [ev] = _events(ws, cc.CHANGED)
    dr = cc.load(ws, ev["detail"]["name"])
    assert dr["ops"][0] == {"op": "add_pool", "pool": "batch-ip", "namespace": "batch-serving",
                            "inference_pool": "batch-ip"}
    assert any("batch-serving" in w for w in dr["explain"]["widens"])
    assert "batch-ip" in scope.load_cluster(ws / "cluster.yaml").pool_ids()


def test_a_retire_answer_file_retires_it_when_attended(ws):
    iid = _pool_change_item(ws, kind="pool-no-servers", key=("other",),
                            choices=("retire", "fix", "wait", "say"))
    _answer_file(ws, iid, item=iid, choice="retire", who=WHO)
    done = _apply(ws)
    assert done["done"] and "cluster.yaml changed" in done["done"][0]
    assert "other" not in scope.load_cluster(ws / "cluster.yaml").pool_ids()
    [ev] = _events(ws, cc.CHANGED)
    assert ev["source"] == "inbox" and ev["detail"]["ops"] == [{"op": "retire_pool",
                                                                "pool": "other"}]


def test_an_answer_file_read_unattended_drafts_a_card_with_the_rule_off(ws):
    iid = _pool_change_item(ws, kind="pool-no-servers", key=("other",),
                            choices=("retire", "fix", "wait", "say"))
    _answer_file(ws, iid, item=iid, choice="retire", who=WHO)
    done = _apply(ws, environ={unattended.NAMES[0]: "1"})
    assert done["done"] and "drafted cluster change" in done["done"][0]
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    [card] = [i for i in inbox.items(ws) if i["kind"] == "cluster-change"]
    assert cc.load(ws, card["draft"])["ops"] == [{"op": "retire_pool", "pool": "other"}]


def test_an_answer_file_read_unattended_is_made_under_the_rule(ws):
    from ascender import standing_rule
    standing_rule.turn_on(ws, who=WHO, environ={})
    iid = _pool_change_item(ws, kind="pool-no-servers", key=("other",),
                            choices=("retire", "fix", "wait", "say"))
    _answer_file(ws, iid, item=iid, choice="retire", who=WHO)
    done = _apply(ws, environ={unattended.NAMES[0]: "1"})
    assert done["done"] and "cluster.yaml changed" in done["done"][0]
    [ev] = _events(ws, cc.CHANGED)
    assert ev["source"] == standing_rule.SOURCE and ev["who"] == standing_rule.WHO
    assert ev["detail"]["answer"] == "retire" and ev["detail"]["answered_by"] == WHO


def test_a_fix_needs_the_edit_named_and_wait_stays_as_it_was(ws):
    iid = _pool_change_item(ws, kind="pool-no-servers", key=("other",),
                            choices=("retire", "fix", "wait", "say"))
    with pytest.raises(apply_mod.stages.StageError, match="value"):
        apply_mod.answer(ws, iid, choice="fix", who=WHO, source="chat", tools=object(),
                         appr=object(), environ={})
    out = apply_mod.answer(ws, iid, choice="fix", who=WHO, source="chat",
                           value="server_label other=llm_d_ai_guide=other-prod",
                           tools=object(), appr=object(), environ={})
    assert "cluster.yaml changed" in out["result"]
    assert scope.load_cluster(ws / "cluster.yaml").pool("other").server_label.value == \
        "other-prod"
    iid2 = _pool_change_item(ws, kind="pool-no-servers", key=("main",),
                             choices=("retire", "fix", "wait", "say"))
    out = apply_mod.answer(ws, iid2, choice="wait", who=WHO, source="chat", tools=object(),
                           appr=object(), environ={})
    assert out["result"] == "recorded (wait); nothing was changed"
    assert len(_events(ws, cc.CHANGED)) == 1


# --------------------------------------------------------------------------- #
# confirm-epp on a pool with two routers
# --------------------------------------------------------------------------- #


def _verdict(ws, day, rows):
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"cluster_checks": {"traffic": {"cluster": {"epps": rows}}}}))


def test_confirm_epp_keeps_the_other_routers_epp_active(ws):
    two = CLUSTER.replace("inference_pool: main-prod      # confirmed by the owner",
                          "inference_pool: [main-prod, main-prod-decode]") \
        .replace("  - {name: other-epp,",
                 "  - {name: main-epp-decode, pool: main, role: active, since: '2026-11-28'}\n"
                 "  - {name: other-epp,")
    (ws / "cluster.yaml").write_text(two)
    _verdict(ws, "2026-12-01", [
        {"namespace": "main-serving", "name": "main-epp-prefill2", "pool": "main",
         "inference_pools": ["main-prod"], "traffic": 10.0},
        {"namespace": "main-serving", "name": "main-epp-prefill", "pool": "main",
         "inference_pools": ["main-prod"], "traffic": 0.0},
        {"namespace": "main-serving", "name": "main-epp-decode", "pool": "main",
         "inference_pools": ["main-prod-decode"], "traffic": 10.0}])
    res = rollout.confirm_epp(ws, pool_id="main", epp="main-epp-prefill2", since="2026-12-01",
                              who=WHO, environ={})
    c = scope.load_cluster(ws / "cluster.yaml")
    assert sorted(e.name for e in c.active_epps("main")) == ["main-epp-decode",
                                                            "main-epp-prefill2"]
    assert res["was_active"] == ["main-epp-prefill"]


def test_confirm_epp_on_two_routers_refuses_when_it_cannot_tell(ws):
    two = CLUSTER.replace("inference_pool: main-prod      # confirmed by the owner",
                          "inference_pool: [main-prod, main-prod-decode]")
    (ws / "cluster.yaml").write_text(two)
    with pytest.raises(rollout.RolloutError, match="several InferencePools"):
        rollout.confirm_epp(ws, pool_id="main", epp="main-epp-new", since="2026-12-01",
                            who=WHO, environ={})
    assert (ws / "cluster.yaml").read_text() == two


def test_one_inference_pool_confirm_epp_is_as_before(ws):
    rollout.confirm_epp(ws, pool_id="main", epp="main-epp-v2", since="2026-12-01", who=WHO,
                        environ={})
    c = scope.load_cluster(ws / "cluster.yaml")
    assert [e.name for e in c.active_epps("main")] == ["main-epp-v2"]


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def test_the_cluster_change_commands_exist():
    from ascender import cli
    p = cli.build_parser()
    for argv in (["cluster", "change", "list"], ["cluster", "change", "show", "x"],
                 ["cluster", "change", "approve", "x", "--digest", "d", "--who", "w",
                  "--quote", "q"],
                 ["cluster", "change", "reject", "x", "--digest", "d", "--who", "w"],
                 ["cluster", "change", "draft", "--why", "w", "--by", "b",
                  "--add-inference-pool", "p=ip"]):
        assert p.parse_args(argv).func
    with pytest.raises(SystemExit):           # a chat go needs the owner's words
        p.parse_args(["cluster", "change", "approve", "x", "--digest", "d", "--who", "w"])


# --------------------------------------------------------------------------- #
# Where the go card waits
# --------------------------------------------------------------------------- #


def test_the_go_card_waits_as_a_decision_that_names_no_finding(ws):
    from ascender import guide, notices, plain
    res = _decode_draft(ws)
    w = notices.waiting(ws)
    assert [d["item_id"] for d in w["decisions"]] == [res["item"]]
    doc = guide.build_map(ws)
    [row] = [r for r in doc["other"] if r["item_id"] == res["item"]]
    assert row["need"] == "go" and row["short_code"] == res["code"]
    assert row["what"] == "change cluster.yaml"
    it = inbox.find_item(ws, res["item"])
    words = guide.item_plain_for(ws, it)
    assert words["tag"] == "Your go" and "cluster.yaml" in words["ask"]
    assert apply_mod.choices_for(it) == ["go", "no"]
    assert plain.choice_words("cluster-change", "go").startswith("Yes")


# --------------------------------------------------------------------------- #
# --set-ca-bundle
# --------------------------------------------------------------------------- #



def test_set_ca_bundle_stores_the_full_path_and_keeps_the_rest(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "ca.pem").write_text(fake_certs.ca_pem())
    ops = cc.parse_ops(set_ca_bundle="~/ca.pem")
    assert ops == [{"op": "set_ca_bundle", "path": str(tmp_path / "ca.pem")}]
    res = cc.draft(ws, why="the Thanos route uses the cluster's own CA", by="agent", ops=ops)
    assert res["name"].endswith("-ca-bundle")
    new = (ws / res["folder"] / "cluster.yaml").read_text()
    doc = yaml.safe_load(new)
    assert doc["prometheus"] == {"url": "https://prom.example",
                                 "ca_bundle": str(tmp_path / "ca.pem")}
    assert yaml.safe_load(CLUSTER)["pools"] == doc["pools"]
    assert "# Cluster facts. Private. The owner's comments stay." in new
    assert (ws / "cluster.yaml").read_text() == CLUSTER        # nothing in use yet
    words = " ".join(res["words"])
    assert f"Prometheus CA bundle: none -> {tmp_path / 'ca.pem'}" in words
    assert "The prometheus settings change" not in words
    assert "another Prometheus server" not in words
    # Setting it again to another file replaces the line.
    (tmp_path / "ca2.pem").write_text(fake_certs.ca_pem())
    cy = ws / "cluster.yaml"
    cy.write_text(new)
    res2 = cc.draft(ws, why="a new CA file", by="agent", name="ca-two",
                    ops=cc.parse_ops(set_ca_bundle=str(tmp_path / "ca2.pem")))
    new2 = (ws / res2["folder"] / "cluster.yaml").read_text()
    assert yaml.safe_load(new2)["prometheus"]["ca_bundle"] == str(tmp_path / "ca2.pem")
    assert new2.count("ca_bundle:") == 1


def test_set_ca_bundle_refuses_a_missing_or_bad_file(ws, tmp_path):
    with pytest.raises(cc.ClusterChangeError, match="no CA file"):
        cc.parse_ops(set_ca_bundle=str(tmp_path / "none.pem"))
    (tmp_path / "bad.pem").write_text("not a certificate\n")
    with pytest.raises(cc.ClusterChangeError, match="no PEM certificate"):
        cc.parse_ops(set_ca_bundle=str(tmp_path / "bad.pem"))
    with pytest.raises(cc.ClusterChangeError, match="no CA file"):
        cc.draft(ws, why="x", by="agent",
                 ops=[{"op": "set_ca_bundle", "path": str(tmp_path / "none.pem")}])
    assert not (ws / cc.ROOT).exists()


def test_set_ca_bundle_on_the_command_line(ws, tmp_path, capsys):
    from ascender import cli
    (tmp_path / "ca.pem").write_text(fake_certs.ca_pem())
    code = cli.main(["cluster", "change", "draft", "--workspace", str(ws), "--set-ca-bundle",
                     str(tmp_path / "ca.pem"), "--why", "the route's CA", "--by", "agent"])
    out = capsys.readouterr().out
    assert code == 0 and "Prometheus CA bundle" in out
    code = cli.main(["cluster", "change", "draft", "--workspace", str(ws), "--set-ca-bundle",
                     str(tmp_path / "none.pem"), "--why", "x", "--by", "agent"])
    assert code == 1 and "no CA file" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# epp_mode and the router answers (backlog item 3)
# --------------------------------------------------------------------------- #


def test_set_epp_mode_keeps_the_comments_and_order_and_loads(ws):
    ops = cc.parse_ops(set_epp_mode=["main=active-active"])
    assert ops == [{"op": "set_epp_mode", "pool": "main", "mode": "active-active"}]
    dr = cc.draft(ws, why="its routers serve together", by="agent", ops=ops, name="aa")
    text = dr["text"] if "text" in dr else (ws / "cluster-changes" / "aa" /
                                            "cluster.yaml").read_text()
    assert "# The InferencePool name every EPP's --pool-name gives." in text
    assert "inference_pool: main-prod      # confirmed by the owner" in text
    c = scope.cluster_from_dict(yaml.safe_load(text))
    assert c.epp_mode("main") == "active-active" and c.epp_mode("other") == "one"
    assert [p.id for p in c.pools] == ["main", "other"]
    assert any("router mode (epp_mode): one -> active-active" in x
               for x in dr["explain"]["lines"])


def test_set_epp_mode_refuses_a_mode_it_does_not_know(ws):
    with pytest.raises(cc.ClusterChangeError, match="one, failover, active-active"):
        cc.parse_ops(set_epp_mode=["main=both"])


def test_set_epp_mode_on_the_command_line(ws, capsys):
    from ascender import cli
    code = cli.main(["cluster", "change", "draft", "--workspace", str(ws), "--set-epp-mode",
                     "main=active-active", "--why", "routers serve together", "--by", "agent"])
    out = capsys.readouterr().out
    assert code == 0 and "epp_mode" in out


def test_an_epps_together_answer_makes_the_pool_active_active(ws):
    iid = _pool_change_item(ws, kind="epps-together", key=("main", "main-epp-prefill+main-epp-v3"),
                            choices=("active-active", "wait", "say"), pool_id="main",
                            epps=["main-epp-prefill", "main-epp-v3"])
    out = apply_mod.answer(ws, iid, choice="active-active", who=WHO, source="ui",
                           tools=object(), appr=object(), environ={})
    assert "cluster.yaml changed" in out["result"]
    c = scope.load_cluster(ws / "cluster.yaml")
    assert c.epp_mode("main") == "active-active"
    assert sorted(e.name for e in c.active_epps("main")) == ["main-epp-prefill", "main-epp-v3"]
    assert c.epp("main-epp-v1", "main-serving").role == "spare"
    assert "# prefill router" in (ws / "cluster.yaml").read_text()


def test_router_joined_and_left_answers_add_and_retire(ws):
    iid = _pool_change_item(ws, kind="router-joined", key=("main", "main-epp-v3"),
                            choices=("add", "wait", "say"), pool_id="main", epp="main-epp-v3")
    apply_mod.answer(ws, iid, choice="add", who=WHO, source="ui", tools=object(),
                     appr=object(), environ={})
    c = scope.load_cluster(ws / "cluster.yaml")
    assert c.epp("main-epp-v3", "main-serving").role == "active"
    assert c.epp("main-epp-prefill", "main-serving").role == "active"
    iid = _pool_change_item(ws, kind="router-left", key=("main", "main-epp-prefill"),
                            choices=("retire", "wait", "say"), pool_id="main",
                            epp="main-epp-prefill")
    apply_mod.answer(ws, iid, choice="retire", who=WHO, source="ui", tools=object(),
                     appr=object(), environ={})
    e = scope.load_cluster(ws / "cluster.yaml").epp("main-epp-prefill", "main-serving")
    assert (e.role, e.since) == ("retired", DAY)
