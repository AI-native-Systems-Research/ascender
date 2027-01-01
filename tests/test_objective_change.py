"""`ascender objective change`: a change to confirmed goals, drafted with the
old and new side by side, then the owner's yes (#406 phase 2, #490). Made-up
pools, goals and days only, under tmp_path."""
from __future__ import annotations

import re

import pytest
import yaml

import phase3_fakes as fk
from ascender import cli, ledger, objective, objective_change as oc, report, unattended
from ascender.cases import main_goal, store

WHO = "Avery"
AT = "2026-11-23T10:00:00Z"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = fk.write_workspace(tmp_path / "ws")
    p = w / objective.FILE
    p.write_text(p.read_text().replace("status: draft", "status: confirmed", 1))
    # errors: 0.5% on the first day, 0.05% on the second (target now < 0.2 %).
    fk.write_day(w, "2026-11-14", errors={"oak": (10000.0, 50.0), "elm": (10000.0, 5.0),
                                          "pine": (10000.0, 5.0)})
    fk.write_day(w, "2026-11-15")
    return w


def _proposed(ws, tmp_path, edit, status="confirmed"):
    doc = yaml.safe_load((ws / objective.FILE).read_text())
    doc["status"] = status
    edit(doc)
    p = tmp_path / "proposed.yaml"
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    return p


def _loosen_errors(doc):
    for g in doc["pools"]["oak"]["goals"]:
        if g["id"] == "errors":
            g["target"] = "< 1 %"


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _cli(capsys, ws, *args):
    rc = cli.main(["objective", "change", *args, "--workspace", str(ws)])
    return rc, capsys.readouterr().out


def _draft(ws, tmp_path, edit=_loosen_errors, **kw):
    return oc.draft(ws, file=_proposed(ws, tmp_path, edit, **kw), why="errors goal too tight",
                    by="agent", at=AT)


def test_the_draft_shows_old_and_new_and_each_saved_days_result(ws, tmp_path, capsys):
    before = (ws / objective.FILE).read_bytes()
    rc, out = _cli(capsys, ws, "draft", "--file", str(_proposed(ws, tmp_path, _loosen_errors)),
                   "--why", "errors goal too tight", "--by", "agent")
    assert rc == 0, out
    assert (ws / objective.FILE).read_bytes() == before      # nothing written over it
    assert "pool oak:" in out and "goal errors changed:" in out
    assert "now: Under 0.2% of requests fail. (llm_d_epp_request_error_total / " \
           "llm_d_epp_request_total < 0.2 %)" in out
    assert "new: Under 0.2% of requests fail. (llm_d_epp_request_error_total / " \
           "llm_d_epp_request_total < 1 %)" in out
    assert "2026-11-14: now missed (0.500%); new met (0.500%)" in out
    assert "2026-11-15: now met (0.050%); new met (0.050%)" in out
    # Recent values as what is normal, never a suggested target.
    assert "what is normal: 0.050% to 0.500% over 2 saved days (the values those days had; " \
           "not a suggested target)" in out
    assert "suggest" not in out.replace("not a suggested target", "")
    # Only the pool that changed is shown.
    assert "pool elm:" not in out and "pool pine:" not in out
    [ev] = _events(ws, oc.DRAFTED)
    assert ev["detail"]["pools"] == ["oak"]
    code = re.search(r"short code ([0-9a-f]{12})", out).group(1)
    rc, shown = _cli(capsys, ws, "show", ev["detail"]["name"])
    assert rc == 0 and f"Short code: `{code}`" in shown and "```diff" in shown
    assert "2026-11-14: now missed" in shown


def test_a_goal_added_and_a_goal_dropped_are_named(ws, tmp_path):
    def edit(doc):
        oak = doc["pools"]["oak"]
        oak["goals"] = [g for g in oak["goals"] if g["id"] != "prefill-waste"]
        oak["goals"].append({"id": "errors-loose", "what": "Under 1% fail.",
                             "metric": "llm_d_epp_request_error_total / "
                                       "llm_d_epp_request_total",
                             "target": "< 1 %", "priority": 5})
        oak["constraints"] = ["the model stays"]
    res = _draft(ws, tmp_path, edit)
    text = "\n".join(res["lines"])
    assert "goal prefill-waste dropped (now: Idle prefill capacity under 3 pods." in text
    assert "goal errors-loose added: Under 1% fail." in text
    assert "2026-11-14: now (no such goal); new met (0.500%)" in text
    assert 'constraints: now []; new ["the model stays"]' in text


def test_a_draft_proposed_as_draft_is_set_to_confirmed(ws, tmp_path):
    res = _draft(ws, tmp_path, status="draft")
    proposed = (ws / res["folder"] / objective.FILE).read_text()
    assert yaml.safe_load(proposed)["status"] == "confirmed"


def test_the_draft_is_refused_for_a_draft_file_a_failing_file_or_no_change(ws, tmp_path):
    with pytest.raises(oc.ObjectiveChangeError, match="no change"):
        _draft(ws, tmp_path, lambda doc: None)

    def bad(doc):
        doc["pools"]["oak"]["goals"][0]["target"] = "fast"
    with pytest.raises(oc.ObjectiveChangeError, match="does not pass"):
        _draft(ws, tmp_path, bad)
    p = ws / objective.FILE
    p.write_text(p.read_text().replace("status: confirmed", "status: draft", 1))
    with pytest.raises(oc.ObjectiveChangeError, match="not confirmed yet"):
        _draft(ws, tmp_path)
    assert not (ws / oc.ROOT).exists()


def test_approve_keeps_a_dated_copy_writes_one_event_and_twice_does_nothing(ws, tmp_path,
                                                                             capsys):
    old = (ws / objective.FILE).read_bytes()
    res = _draft(ws, tmp_path)
    proposed = (ws / res["folder"] / objective.FILE).read_bytes()
    code = res["code"]
    args = ("approve", res["name"], "--digest", code, "--who", WHO,
            "--quote", f"yes {code}, loosen it")
    rc, out = _cli(capsys, ws, *args)
    assert rc == 0 and "approved" in out, out
    assert (ws / objective.FILE).read_bytes() == proposed
    [backup] = ws.glob(f"{objective.FILE}.bak-*-{res['name']}")
    assert backup.read_bytes() == old
    [ev] = _events(ws, oc.CHANGED)
    assert ev["who"] == WHO and ev["source"] == "chat"
    assert ev["detail"]["quote"] == f"yes {code}, loosen it"
    assert ev["detail"]["base_sha256"] == oc._sha(old)
    assert ev["detail"]["new_sha256"] == oc._sha(proposed)
    rc, out = _cli(capsys, ws, *args)
    assert rc == 0 and "already" in out
    assert len(_events(ws, oc.CHANGED)) == 1
    rc, out = _cli(capsys, ws, "list")
    assert f"{res['name']}: approved" in out


def test_approve_is_refused_unattended(ws, tmp_path, capsys, monkeypatch):
    res = _draft(ws, tmp_path)
    before = (ws / objective.FILE).read_bytes()
    monkeypatch.setenv(unattended.ENV, "1")
    rc, out = _cli(capsys, ws, "approve", res["name"], "--digest", res["code"], "--who", WHO,
                   "--quote", f"yes {res['code']}")
    assert rc == 2 and "REFUSED" in out
    assert (ws / objective.FILE).read_bytes() == before and _events(ws, oc.CHANGED) == []


@pytest.mark.parametrize("change", ["wrong code", "short code", "empty words",
                                    "words without the code", "not a person"])
def test_a_yes_without_the_right_code_words_or_person_is_refused(ws, tmp_path, change):
    res = _draft(ws, tmp_path)
    code = res["code"]
    kw = dict(digest=code, who=WHO, quote=f"yes {code}")
    if change == "wrong code":
        kw["digest"] = "0" * 12
    elif change == "short code":
        kw["digest"] = code[:6]
    elif change == "empty words":
        kw["quote"] = "   "
    elif change == "words without the code":
        kw["quote"] = "yes, go ahead"
    else:
        kw["who"] = "ascender"
    before = (ws / objective.FILE).read_bytes()
    with pytest.raises(oc.ObjectiveChangeError):
        oc.decide(ws, res["name"], "approve", **kw)
    assert (ws / objective.FILE).read_bytes() == before
    assert _events(ws, oc.CHANGED) == [] and not list(ws.glob(f"{objective.FILE}.bak-*"))


def test_a_stale_code_is_refused(ws, tmp_path):
    res = _draft(ws, tmp_path)
    # Drafted again with another file under the same name: the first code is old.

    def tighter(doc):
        _loosen_errors(doc)
        doc["pools"]["oak"]["goals"][0]["target"] = "< 2 %"
    again = oc.draft(ws, file=_proposed(ws, tmp_path, tighter), why="w", by="agent",
                     name=res["name"], at=AT)
    assert again["code"] != res["code"]
    with pytest.raises(oc.ObjectiveChangeError, match="changed since it was shown"):
        oc.decide(ws, res["name"], "approve", digest=res["code"], who=WHO,
                  quote=f"yes {res['code']}")
    # objective.yaml edited by hand after the draft: draft again.
    p = ws / objective.FILE
    p.write_text(p.read_text() + "# a hand edit\n")
    with pytest.raises(oc.ObjectiveChangeError, match="changed since the draft"):
        oc.decide(ws, res["name"], "approve", digest=again["code"], who=WHO,
                  quote=f"yes {again['code']}")
    assert p.read_text().endswith("# a hand edit\n") and _events(ws, oc.CHANGED) == []
    assert "out of date" in oc.status(ws)[0]["state"]


def test_reject_writes_an_event_and_changes_no_file(ws, tmp_path, capsys):
    res = _draft(ws, tmp_path)
    before = (ws / objective.FILE).read_bytes()
    rc, out = _cli(capsys, ws, "reject", res["name"], "--digest", res["code"], "--who", WHO)
    assert rc == 0 and "rejected" in out
    assert (ws / objective.FILE).read_bytes() == before
    assert len(_events(ws, oc.REJECTED)) == 1
    assert oc.status(ws)[0]["state"] == "rejected"


def _oak_case(ws):
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id="oak-a", cluster_id="madeup", pool_id="oak", namespace="ns",
                       title="oak-a", cause_label="made-up-cause",
                       baseline={"snapshot_id": "2026-11-15"}, opened_by="test",
                       opened_from="signals",
                       goal={"goal_id": None, "priority": None, "step": None,
                             "why": "not linked yet"}, at=AT)
    store.add_signal(c, {"fingerprint": "sig-queue", "key": {"source": "rule_pack",
                                                             "rule": "queue-size-cv"},
                         "source": "rule_pack", "what": "q", "pool_id": "oak", "title": "q",
                         "key_text": "q", "snapshot_id": "2026-11-15", "level": "warn"})
    q.save(c)
    return q


def test_approve_works_out_the_main_goal_again_for_the_pools_open_findings(ws, tmp_path):
    q = _oak_case(ws)
    main_goal.refresh_open(ws, at=AT)
    assert q.get("oak-a")["goal"]["goal_id"] == "ttft-p95"      # priority 2 of the latency goals

    def swap(doc):
        for g in doc["pools"]["oak"]["goals"]:
            g["priority"] = {"ttft-p95": 3, "tpot-p50": 2}.get(g["id"], g["priority"])
    res = _draft(ws, tmp_path, swap)
    out = oc.decide(ws, res["name"], "approve", digest=res["code"], who=WHO,
                    quote=f"yes {res['code']}", at="2026-11-24T10:00:00Z")
    assert q.get("oak-a")["goal"]["goal_id"] == "tpot-p50"
    assert out["goals_moved"] and out["goals_moved"][0].startswith("oak-a: main goal ttft-p95")
    [ev] = [e for e in q.events("oak-a") if e["kind"] == main_goal.CHANGED
            and e["detail"]["what"] == f"objective change {res['name']}"]
    assert ev["who"] == WHO and ev["source"] == "chat"


def test_refresh_open_for_named_pools_leaves_other_pools_alone(ws):
    q = _oak_case(ws)
    assert main_goal.refresh_open(ws, at=AT, pools=["elm"]) == []
    assert q.get("oak-a")["goal"]["goal_id"] is None
    assert main_goal.refresh_open(ws, at=AT, pools=["oak"]) != []
    assert q.get("oak-a")["goal"]["goal_id"] == "ttft-p95"


def test_the_events_are_official_and_the_fast_path_words_are_true():
    assert {oc.DRAFTED, oc.CHANGED, oc.REJECTED} <= set(report.EVENT_KINDS)
    import inspect
    from ascender.bootstrap import fast
    src = inspect.getsource(fast)
    assert "later with `ascender objective`." not in src
    assert "`ascender objective change`" in src


# --------------------------------------------------------------------------- #
# Refusals and odd files: one line each, nothing written
# --------------------------------------------------------------------------- #


def test_the_draft_says_what_is_missing(ws, tmp_path, capsys):
    good = _proposed(ws, tmp_path, _loosen_errors)
    with pytest.raises(oc.ObjectiveChangeError, match="say why"):
        oc.draft(ws, file=good, why="  ", by="agent")
    with pytest.raises(oc.ObjectiveChangeError, match="--by"):
        oc.draft(ws, file=good, why="w", by=" ")
    with pytest.raises(oc.ObjectiveChangeError, match="no file"):
        oc.draft(ws, file=tmp_path / "none.yaml", why="w", by="agent")
    with pytest.raises(oc.ObjectiveChangeError, match="not a draft name"):
        oc.draft(ws, file=good, why="w", by="agent", name="Bad Name")
    odd = tmp_path / "odd.yaml"
    for body, msg in ((b"\xff\xfe", "not UTF-8"), (b"pools: [\n", "not valid YAML"),
                      (b"status: maybe\npools: {}\n", "status must be")):
        odd.write_bytes(body)
        with pytest.raises(oc.ObjectiveChangeError, match=msg):
            oc.draft(ws, file=odd, why="w", by="agent")
    # Only a comment differs: that is a hand edit, not a change of goals.
    odd.write_text((ws / objective.FILE).read_text() + "# a note\n")
    with pytest.raises(oc.ObjectiveChangeError, match="only in its layout"):
        oc.draft(ws, file=odd, why="w", by="agent")
    (ws / objective.FILE).unlink()
    rc, out = _cli(capsys, ws, "draft", "--file", str(good), "--why", "w", "--by", "agent")
    assert rc == 1 and "STOPPED" in out and "not there yet" in out
    assert not (ws / oc.ROOT).exists()


def test_a_draft_with_no_saved_day_says_so(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = fk.write_workspace(tmp_path / "ws")
    p = w / objective.FILE
    p.write_text(p.read_text().replace("status: draft", "status: confirmed", 1))
    res = _draft(w, tmp_path)
    assert "    no saved day to judge it on yet" in res["lines"]


def test_a_day_that_cannot_be_read_is_not_known(ws, tmp_path, monkeypatch):
    from ascender import goals as goalmod

    def broken(*_a, **_k):
        raise OSError("made up")
    monkeypatch.setattr(goalmod, "pool_views", broken)
    text = "\n".join(_draft(ws, tmp_path)["lines"])
    assert "2026-11-14: now (no such goal); new not known (the day can't be read (OSError))" \
        in text


def test_the_same_draft_twice_is_one_draft_and_an_approved_name_is_not_drafted_over(ws,
                                                                                     tmp_path):
    a = _draft(ws, tmp_path)
    b = _draft(ws, tmp_path)
    assert (a["name"], a["sha256"]) == (b["name"], b["sha256"])
    assert len(_events(ws, oc.DRAFTED)) == 1
    oc.decide(ws, a["name"], "approve", digest=a["code"], who=WHO, quote=f"yes {a['code']}")

    def again(doc):
        doc["pools"]["oak"]["goals"][0]["target"] = "< 2 %"
    with pytest.raises(oc.ObjectiveChangeError, match="was approved"):
        oc.draft(ws, file=_proposed(ws, tmp_path, again), why="w", by="agent", name=a["name"])
    # With no name, the next change gets a name of its own.
    nxt = oc.draft(ws, file=_proposed(ws, tmp_path, again), why="w", by="agent", at=AT)
    assert nxt["name"] == f"{a['name']}-2"
    with pytest.raises(oc.ObjectiveChangeError, match="already approved"):
        oc.decide(ws, a["name"], "approve", digest="f" * 12, who=WHO, quote="yes")


def test_a_proposed_file_changed_after_the_draft_is_refused(ws, tmp_path):
    res = _draft(ws, tmp_path)
    (ws / res["folder"] / objective.FILE).write_text("status: confirmed\npools: {}\n")
    before = (ws / objective.FILE).read_bytes()
    with pytest.raises(oc.ObjectiveChangeError, match="not the file that was drafted"):
        oc.decide(ws, res["name"], "approve", digest=res["code"], who=WHO,
                  quote=f"yes {res['code']}")
    assert (ws / objective.FILE).read_bytes() == before


def test_odd_answers_and_drafts(ws, tmp_path, capsys):
    res = _draft(ws, tmp_path)
    with pytest.raises(oc.ObjectiveChangeError, match="approve .* or reject"):
        oc.decide(ws, res["name"], "maybe", digest=res["code"], who=WHO)
    with pytest.raises(oc.ObjectiveChangeError, match="no objective change draft"):
        oc.load(ws, "no-such")
    rc, out = _cli(capsys, ws, "show", "no-such")
    assert rc == 1 and "STOPPED" in out
    bad = ws / oc.ROOT / "broken"
    bad.mkdir()
    (bad / "change.json").write_text('{"schema": "other/1"}')
    rows = {r["name"]: r["state"] for r in oc.status(ws)}
    assert rows["broken"].startswith("unreadable") and rows[res["name"]] == "draft"
    with pytest.raises(oc.ObjectiveChangeError, match="schema must be"):
        oc.load(ws, "broken")


def test_list_with_no_draft_and_the_help(ws, capsys):
    rc, out = _cli(capsys, ws, "list")
    assert rc == 0 and "no objective change draft" in out
    with pytest.raises(SystemExit):
        cli.main(["objective", "change", "--help"])
    assert "draft" in capsys.readouterr().out


def test_a_yes_after_a_no_on_the_same_draft_is_stopped_not_already(ws, tmp_path, capsys):
    res = _draft(ws, tmp_path)
    code, before = res["code"], (ws / objective.FILE).read_bytes()
    rc, out = _cli(capsys, ws, "reject", res["name"], "--digest", code, "--who", WHO)
    assert rc == 0 and "rejected" in out, out
    rc, out = _cli(capsys, ws, "approve", res["name"], "--digest", code, "--who", WHO,
                   "--quote", f"yes {code}")
    assert rc == 1 and "STOPPED:" in out and "was rejected" in out, out
    assert "already" not in out
    assert (ws / objective.FILE).read_bytes() == before and not _events(ws, oc.CHANGED)
    assert not list(ws.glob(f"{objective.FILE}.bak-*"))
    # Drafted again, the change gets a name of its own and the yes goes through.
    again = _draft(ws, tmp_path)
    assert again["name"] != res["name"]
    done = oc.decide(ws, again["name"], "approve", digest=again["code"], who=WHO,
                     quote=f"yes {again['code']}")
    assert done["state"] == "approved"


def test_a_no_after_a_yes_on_the_same_draft_is_stopped_not_already(ws, tmp_path, capsys):
    res = _draft(ws, tmp_path)
    code = res["code"]
    oc.decide(ws, res["name"], "approve", digest=code, who=WHO, quote=f"yes {code}")
    after = (ws / objective.FILE).read_bytes()
    rc, out = _cli(capsys, ws, "reject", res["name"], "--digest", code, "--who", WHO)
    assert rc == 1 and "STOPPED:" in out and "already approved" in out, out
    assert (ws / objective.FILE).read_bytes() == after and not _events(ws, oc.REJECTED)


def test_a_pool_that_joined_later_gets_its_goals_and_the_other_pools_keep_theirs(ws, tmp_path,
                                                                                 capsys):
    """#423: a pool added to cluster.yaml after setup (as an applied add_pool
    edit writes it) has no goals in the confirmed objective.yaml. `objective
    change` adds its goals on the owner's yes; the other pools' goals and
    settings stay the same, byte for byte once read."""
    cp = ws / "cluster.yaml"
    cluster_doc = yaml.safe_load(cp.read_text())
    cluster_doc["pools"].append({"id": "birch", "namespace": "birch-serving",
                                 "inference_pool": "birch-pool"})
    cp.write_text(yaml.safe_dump(cluster_doc, sort_keys=False))
    old = yaml.safe_load((ws / objective.FILE).read_text())
    assert "birch" not in old["pools"]
    rc, out = cli.main(["objective", "check", "--workspace", str(ws)]), capsys.readouterr().out
    assert rc != 0 and "pool 'birch' has no goals yet" in out, out

    def add_birch(doc):
        doc["pools"]["birch"] = {"priorities": ["reliability", "latency", "cost", "throughput"],
                                 "goals": [{"id": "errors", "what": "Under 1% of requests fail.",
                                            "metric": "llm_d_epp_request_error_total / "
                                                      "llm_d_epp_request_total",
                                            "target": "< 1 %", "priority": 1}],
                                 "constraints": [], "changes_allowed": ["config"]}
    rc, out = _cli(capsys, ws, "draft", "--file", str(_proposed(ws, tmp_path, add_birch)),
                   "--why", "birch joined after setup", "--by", "agent", "--name", "birch-goals")
    assert rc == 0, out
    assert "pool birch:" in out and "goal errors added: Under 1% of requests fail." in out
    assert "pool oak:" not in out and "pool elm:" not in out and "pool pine:" not in out
    dr = oc.load(ws, "birch-goals")
    assert dr["pools"] == ["birch"]
    code = dr["sha256"][:oc.CODE_LEN]
    rc, out = _cli(capsys, ws, "approve", "birch-goals", "--digest", code, "--who", WHO,
                   "--quote", f"yes {code}, add birch")
    assert rc == 0 and "approved" in out, out
    new = yaml.safe_load((ws / objective.FILE).read_text())
    assert new["status"] == "confirmed"
    assert new["pools"]["birch"]["goals"][0]["target"] == "< 1 %"
    for pid in ("oak", "elm", "pine"):
        assert new["pools"][pid] == old["pools"][pid]
    [ev] = _events(ws, oc.CHANGED)
    assert ev["detail"]["pools"] == ["birch"]
    rc, out = cli.main(["objective", "check", "--workspace", str(ws)]), capsys.readouterr().out
    assert rc == 0, out
