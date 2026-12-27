"""Phase 5 change signals on made-up snapshots: the snapshot diff, the
re-check of closed cases, metric names, pools appearing or going, and the
owner's EPP rollout command."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest
import yaml

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import inbox, ledger, unattended
from ascender.changes import diff, metrics, pools, recheck, rollout, run
from ascender.cli import main as cli_main

AT = "2026-11-23T10:00:00Z"
D1, D2, D3 = "2026-11-21", "2026-11-22", "2026-11-23"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _run(ws, days=None):
    out = []
    assert run.run(ws, days=days, at=AT, out=out.append) == 0
    return out


def _day(ws, day):
    return json.loads(run.path_for(ws, day).read_text())


def _tree(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()} if path.is_dir() else {}


def _flag_changed(cfg):
    return f5.changed(cfg, "pine-serving", "leaderworkersets", "pine-abc123-decode",
                      lambda o: o["spec"]["leaderWorkerTemplate"]["workerTemplate"]["spec"]
                      ["containers"][0].update(args=[f5.vllm_script(max_seqs=128)]))


DECODE = {"source": "rule_pack", "rule": "decode-queue", "component": "decode"}
EPP = {"source": "rule_pack", "rule": "epp-thing", "component": "epp"}
GOAL = {"source": "goal", "goal": "errors"}


def _two_snapshots_one_flag(ws):
    cfg = f5.base_config()
    f5.write_snapshot(ws, D1, config=cfg, versions_doc=f5.versions())
    f5.write_snapshot(ws, D2, config=_flag_changed(cfg), versions_doc=f5.versions())
    f5.closed_case(ws, "pine-decode-ntd", pool="pine", signals=[DECODE], last_seen=D1)
    f5.closed_case(ws, "pine-epp-ntd", pool="pine", signals=[EPP], last_seen=D1)
    f5.closed_case(ws, "pine-goal-canttell", pool="pine", signals=[GOAL], last_seen=D1,
                   closed_as="cant-tell")
    f5.closed_case(ws, "oak-decode-ntd", pool="oak", signals=[DECODE], last_seen=D1)
    f5.closed_case(ws, "pine-decode-open", pool="pine", signals=[DECODE], last_seen=D1,
                   status="open")
    f5.closed_case(ws, "pine-decode-seen-after", pool="pine", signals=[DECODE], last_seen=D2)
    f5.closed_case(ws, "pine-decode-merged", pool="pine", signals=[DECODE], last_seen=D1,
                   closed_as="merged")
    # named: the change changes the flag their conditions name
    f5.closed_case(ws, "pine-named-ntd", pool="pine", signals=[DECODE], last_seen=D1,
                   conditions=SEQS)
    f5.closed_case(ws, "pine-named-noflags", pool="pine", signals=[], last_seen=D1,
                   conditions=SEQS)
    # a plain label of no known kind is not "any change touches it"
    f5.closed_case(ws, "pine-label-ntd", pool="pine", signals=[EPP], last_seen=D1,
                   conditions={"pd": "disaggregated", "flag:--block-size": "64"})


SEQS = {"flag:--max-num-seqs": "64"}


# --------------------------------------------------------------------------- #
# The snapshot diff, and the re-check it starts
# --------------------------------------------------------------------------- #


def test_two_snapshots_one_flag_changed_rechecks_the_right_closed_cases(ws):
    _two_snapshots_one_flag(ws)
    cases_before = _tree(ws / "cases")
    lines = _run(ws)
    first, doc = _day(ws, D1), _day(ws, D2)
    assert first["status"]["config"] == run.FIRST and first["config"]["changes"] == []
    assert doc["status"]["config"] == run.COMPARED and doc["compared_with"]["config"] == D1
    [ch] = doc["config"]["changes"]
    assert ch["object"] == "pine-serving/leaderworkersets/role=decode"
    assert (ch["component"], ch["pools"], ch["kind"]) == ("decode", ["pine"], "changed")
    [field] = ch["fields"]
    assert field["path"] == "spec.leaderWorkerTemplate.workerTemplate.spec.containers[vllm].args"
    assert field["lines_removed"] == ["  --max-num-seqs 64 \\"]
    assert field["lines_added"] == ["  --max-num-seqs 128 \\"]
    # a change signal: Phase 3's shape, only for watching
    [sig] = doc["signals"]
    assert sig["source"] == "change" and sig["watch_only"] and sig["pool_id"] == "pine"
    assert sig["fingerprint"].startswith("sig-") and sig["key"]["change"] == "config"
    # Only a named touch does anything that asks: the finding with flags is
    # watched, the one with no flags to watch is reopened at once
    assert [r["case_id"] for r in doc["rechecks"]] == ["pine-named-noflags"]
    assert all(r["reopened"] is True for r in doc["rechecks"])
    assert [x["case_id"] for x in doc["watch"]["started"]] == ["pine-named-ntd"]
    assert doc["watch"]["started"][0]["until"] == "2026-11-25"
    # a weak touch (by component, or a goal flag) is a note, nothing asked
    assert [x["case_id"] for x in doc["watch"]["seen"]] == ["pine-decode-ntd",
                                                            "pine-goal-canttell"]
    after = _tree(ws / "cases")
    moved = sorted({k.split("/")[0] for k in set(after) ^ set(cases_before)
                    | {k for k in after if after[k] != cases_before.get(k)}})
    # (the open case the change touches is paused: tests/test_phase5_stale.py)
    assert moved == ["pine-decode-ntd", "pine-decode-open", "pine-goal-canttell",
                     "pine-named-noflags", "pine-named-ntd"]
    assert [p["case_id"] for p in doc["stale"]] == ["pine-decode-open"]
    for cid in ("pine-decode-ntd", "pine-goal-canttell", "pine-named-ntd"):
        case = json.loads((ws / "cases" / cid / "case.json").read_text())
        assert case["status"] == "closed", cid
        [ev] = ledger.read(ws / "cases" / cid / "events.jsonl")
        assert (ev["kind"], ev["source"], ev["who"], ev["snapshot_id"]) == (
            "change-watch" if cid == "pine-named-ntd" else "change-seen", "change",
            "ascender changes", D2)
    case = json.loads((ws / "cases" / "pine-named-noflags" / "case.json").read_text())
    assert (case["status"], case["stage"], case["closed"]) == ("open", "open", None)
    [ev] = [e for e in ledger.read(ws / "cases" / "pine-named-noflags" / "events.jsonl")
            if e["kind"] == "reopened"]
    assert (ev["source"], ev["who"], ev["snapshot_id"]) == ("change", "ascender changes", D2)
    assert ev["detail"]["was_closed"]["as"] == "nothing-to-do"
    assert ev["detail"]["recheck"]["watch"]["state"] == "no-flags"
    # the reopen is an inbox item that says why
    [rech] = [i for i in doc["inbox"] if i["kind"] == "change-recheck"]
    assert sorted(i["kind"] for i in doc["inbox"]) == ["change-recheck", "staleness"]
    assert rech["title"].startswith("Reopened") and "launched nothing" in rech["body"]
    assert "no flags to watch" in rech["body"] and "flag:--max-num-seqs" in rech["body"]
    # the item's first line names its finding (findings guide design, "Inbox items")
    head = (ws / rech["path"]).read_text(encoding="utf-8").split("\n# ", 1)[1]
    assert head.startswith('Finding "') and f"({rech['case_id']}): Reopened" in head
    assert all(i["status"] == "in inbox" for i in doc["inbox"])
    assert len(list((ws / "inbox").glob("*.md"))) == 2
    assert any("re-check: pine-named-noflags" in l for l in lines)
    assert any("watch: pine-named-ntd" in l for l in lines)


# --------------------------------------------------------------------------- #
# The watch on a done finding (watch.py)
# --------------------------------------------------------------------------- #

FP = "sig-pine-named-ntd-0"


def _flags(ws, day, *, level=None, read=True):
    """signals/<day>.json: pine's rule pack read; the watched flag seen at
    `level` (None: not seen). read=False: pine's rule pack output missing."""
    p = ws / "signals" / f"{day}.json"
    p.parent.mkdir(exist_ok=True)
    inp = {"file": "x.json", "sha256": "0"} if read else {"missing": True}
    p.write_text(json.dumps({"snapshot_id": day, "pools": {"pine": {"inputs": {
        "rule_pack": inp}}}, "signals": [{"fingerprint": FP, "level": level}]
        if level and read else []}))


def _watch_world(ws, days, *, before=None, after=None, read=True, change_on=(D2,)):
    """D1, then a --max-num-seqs change on each day of change_on, then the
    rest of `days` the same. Flags: `before` on D1, `after` on later days."""
    cfg = f5.base_config()
    seqs = 64
    for d in [D1] + list(days):
        if d in change_on:
            seqs *= 2
        f5.write_snapshot(ws, d, config=_flag_changed(cfg) if seqs == 128 else
                          f5.changed(cfg, "pine-serving", "leaderworkersets",
                                     "pine-abc123-decode",
                                     lambda o, s=seqs: o["spec"]["leaderWorkerTemplate"]
                                     ["workerTemplate"]["spec"]["containers"][0].update(
                                         args=[f5.vllm_script(max_seqs=s)])),
                          versions_doc=f5.versions())
        _flags(ws, d, level=before if d == D1 else after, read=read or d == D1)
    f5.closed_case(ws, "pine-named-ntd", pool="pine", signals=[DECODE], last_seen=D1,
                   conditions=SEQS)


DAYS = ["2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26"]


def _case(ws, cid="pine-named-ntd"):
    return json.loads((ws / "cases" / cid / "case.json").read_text())


def _kinds(ws, cid="pine-named-ntd"):
    return [(e["kind"], e["snapshot_id"]) for e in ledger.read(ws / "cases" / cid /
                                                                "events.jsonl")]


def test_a_flag_that_comes_back_after_the_change_reopens_with_why(ws):
    _watch_world(ws, DAYS, before=None, after="warn")
    _run(ws)
    c = _case(ws)
    assert c["status"] == "open"
    # D2 is the change day (its numbers may be from before it); D3 is the first after
    assert ("reopened", D3) in _kinds(ws)
    [r] = _day(ws, D3)["rechecks"]
    assert r["watch"]["state"] == "moved" and r["watch"]["moved"][0]["how"] == "came back"
    [it] = [i for i in inbox.items(ws) if i["kind"] == "change-recheck"]
    text = inbox.item_text(it)
    assert "its flags moved after a change on 2026-11-22" in text
    assert f"seen on {D3} (warn); not seen on {D1}, before the change" in text
    assert "max-num-seqs" in text


def test_a_flag_that_gets_worse_reopens(ws):
    _watch_world(ws, DAYS, before="warn", after="crit")
    _run(ws)
    [r] = _day(ws, D3)["rechecks"]
    assert r["watch"]["moved"][0]["how"] == "got worse"
    assert f"warn on {D1}, before the change; crit on {D3}" in r["reopen_why"]


def test_nothing_moved_ends_the_watch_quietly(ws):
    _watch_world(ws, DAYS, before="warn", after="warn")
    lines = _run(ws)
    assert _case(ws)["status"] == "closed"
    assert _kinds(ws) == [("change-watch", D2), ("change-watch-ended", "2026-11-25")]
    assert [x["case_id"] for x in _day(ws, "2026-11-25")["watch"]["ended"]] == \
        ["pine-named-ntd"]
    assert not [i for i in inbox.items(ws) if i["kind"] == "change-recheck"]
    assert any("nothing moved after the change" in l for l in lines)


def test_a_flag_that_goes_away_is_not_a_reason_to_ask(ws):
    _watch_world(ws, DAYS, before="warn", after=None)
    _run(ws)
    assert _case(ws)["status"] == "closed"
    assert ("change-watch-ended", "2026-11-25") in _kinds(ws)


def test_flags_never_read_after_the_change_reopen_at_the_end(ws):
    _watch_world(ws, DAYS, before="warn", after="warn", read=False)
    _run(ws)
    assert ("reopened", "2026-11-25") in _kinds(ws)
    [r] = _day(ws, "2026-11-25")["rechecks"]
    assert r["watch"]["state"] == "blind"
    [it] = [i for i in inbox.items(ws) if i["kind"] == "change-recheck"]
    assert "could not read its flags" in inbox.item_text(it)


def test_a_second_named_change_extends_the_watch(ws):
    _watch_world(ws, DAYS, before="warn", after="warn", change_on=(D2, D3))
    _run(ws)
    assert _kinds(ws) == [("change-watch", D2), ("change-watch", D3),
                          ("change-watch-ended", "2026-11-26")]


def test_the_watch_runs_twice_to_the_same_files(ws):
    _watch_world(ws, DAYS, before=None, after="warn")
    _run(ws)
    before = (_tree(ws / "changes"), _tree(ws / "inbox"), _tree(ws / "cases"))
    _run(ws)
    assert (_tree(ws / "changes"), _tree(ws / "inbox"), _tree(ws / "cases")) == before


def test_one_new_day_at_a_time_gives_the_same_reopen(ws):
    _watch_world(ws, DAYS, before=None, after="warn")
    for d in [D1] + DAYS:
        _run(ws, days=[d])
    assert ("reopened", D3) in _kinds(ws)
    assert [r["case_id"] for r in _day(ws, D3)["rechecks"]] == ["pine-named-ntd"]


def _plain_ask(ws):
    from ascender import plain
    [it] = [i for i in inbox.items(ws) if i["kind"] == "change-recheck"]
    return plain.item_plain(it, inbox.item_text(it))["ask"]


@pytest.mark.parametrize("world,words", [
    (dict(before=None, after="warn"), "its warning signs came back or got worse"),
    (dict(before="warn", after="warn", read=False), "could not read its warning signs"),
])
def test_the_plain_question_says_why_the_watch_reopened_it(ws, world, words):
    _watch_world(ws, DAYS, **world)
    _run(ws)
    assert words in _plain_ask(ws)


def test_the_plain_question_for_a_finding_with_no_flags(ws):
    _two_snapshots_one_flag(ws)
    _run(ws)
    assert "has no warning signs to watch" in _plain_ask(ws)


def test_an_item_from_before_the_watch_keeps_its_own_plain_question(ws):
    from ascender import plain
    path, _ = inbox.write_item(
        ws, day=D2, kind="change-recheck", key=["old"], title=f"Reopened: a change on {D2} "
        "may touch it", body="made up", choices=[{"choice": "keep-open", "means": "x"}],
        cluster_id="madeup", pool_id="pine", case_id="pine-old")
    it = inbox.find_item(ws, path.stem)
    ask = plain.item_plain(it, inbox.item_text(it))["ask"]
    assert ask.startswith("A finding that was closed may be touched by a change")


def test_running_twice_gives_the_same_files(ws):
    _two_snapshots_one_flag(ws)
    _run(ws)
    before = _tree(ws / "changes")
    inbox_before = _tree(ws / "inbox")
    assert inbox_before
    _run(ws)
    assert _tree(ws / "changes") == before
    assert _tree(ws / "inbox") == inbox_before


def test_missing_config_is_not_known_never_unchanged(ws):
    cfg = f5.base_config()
    f5.write_snapshot(ws, D1, config=cfg, versions_doc=f5.versions())
    f5.write_snapshot(ws, D2, config=None, versions_doc=None)       # captured late
    f5.write_snapshot(ws, D3, config=_flag_changed(cfg), versions_doc=f5.versions())
    f5.closed_case(ws, "pine-named-noflags", pool="pine", signals=[], last_seen=D1,
                   conditions=SEQS)
    _run(ws)
    d2, d3 = _day(ws, D2), _day(ws, D3)
    assert d2["status"]["config"] == "not known: captured late"
    assert d2["config"]["changes"] == [] and d2["rechecks"] == []
    # the next day is compared with the last day that had config
    assert d3["compared_with"]["config"] == D1
    assert d3["status"]["config"].startswith(run.COMPARED) and "between" in d3["status"]["config"]
    assert [r["case_id"] for r in d3["rechecks"]] == ["pine-named-noflags"]


def test_a_type_missing_on_one_day_is_not_known_not_gone(ws):
    cfg = f5.base_config()
    later = f5.base_config()
    del later["pine-serving"]["services"]
    f5.write_snapshot(ws, D1, config=cfg)
    f5.write_snapshot(ws, D2, config=later, not_collected=[
        {"pool": "_cluster", "what": "cluster-config:pine-serving/services", "why": "empty reply"}])
    _run(ws)
    doc = _day(ws, D2)
    assert doc["config"]["changes"] == []
    [nk] = [x for x in doc["config"]["not_known"] if "services" in x["what"]]
    assert "empty reply" in nk["why"]


def test_a_withheld_value_is_cant_tell(ws):
    cfg = f5.base_config()
    later = f5.changed(cfg, "pine-serving", "leaderworkersets", "pine-abc123-decode",
                       lambda o: o["spec"]["leaderWorkerTemplate"]["workerTemplate"]["spec"]
                       ["containers"][0].update(env=[{"name": "MAX_NUM_SEQS", "value": "64"}]))
    f5.write_snapshot(ws, D1, config=cfg)
    f5.write_snapshot(ws, D2, config=later)
    f5.write_snapshot(ws, D3, config=later)
    f5.closed_case(ws, "pine-decode-ntd", pool="pine", signals=[DECODE], last_seen=D1)
    _run(ws)
    d2 = _day(ws, D2)
    assert d2["config"]["changes"] == [] and d2["rechecks"] == []
    [ct] = d2["config"]["cant_tell"]
    assert ct["paths"] == ["spec.leaderWorkerTemplate.workerTemplate.spec.containers[vllm]"
                           ".env[MAX_NUM_SEQS].value"]
    # both days withheld: counted, never called the same
    d1_again = diff.field_changes({"a": f5.WITHHELD}, {"a": f5.WITHHELD})
    assert d1_again == ([], [], 1)


def test_objects_are_keyed_by_role_epp_and_pool_in_a_shared_namespace(ws):
    from detectors.core import scope
    f5.write_snapshot(ws, D1, config=f5.base_config())
    facts = diff.config_facts(ws / "snapshots" / D1, scope.load_cluster(ws / "cluster.yaml"))
    o = facts["objects"]
    assert o["shared-serving/leaderworkersets/role=decode,pools=oak"]["pools"] == ["oak"]
    assert o["shared-serving/leaderworkersets/role=decode,pools=elm"]["pools"] == ["elm"]
    assert o["shared-serving/deployments/epp=oak-epp-v2"]["component"] == "epp"
    assert o["pine-serving/configmaps/pine-epp-v1"]["component"] == "epp"
    # a statefulset another object owns is left out; a service's assigned IP too
    assert not any("statefulsets" in k for k in o)
    assert not any("clusterIP" in p for p in o["pine-serving/services/pine-svc"]["fields"])


def test_a_new_llm_d_image_goes_to_the_refit_seam(ws):
    f5.write_snapshot(ws, D1, versions_doc=f5.versions(epp="sha256:e1"), config=f5.base_config())
    f5.write_snapshot(ws, D2, versions_doc=f5.versions(epp="sha256:e2"), config=f5.base_config())
    f5.closed_case(ws, "pine-epp-ntd", pool="pine", signals=[EPP], last_seen=D1)
    f5.closed_case(ws, "pine-decode-ntd", pool="pine", signals=[DECODE], last_seen=D1)
    lines = _run(ws)
    doc = _day(ws, D2)
    # the agent is told the code-diff review is due (ascender/codereview.py)
    assert f"  code-diff review due: ascender changes code-review --day {D2}" in lines
    [mi] = [i for i in doc["inbox"] if i["kind"] == "metric-change"]
    assert f"ascender changes code-review --day {D2}" in mi["body"]
    assert {c["object"] for c in doc["versions"]["changes"]} == {f"{p}/epp/epp" for p in fk.POOLS}
    assert all(c["code"] for c in doc["versions"]["changes"])
    # onboarding runs for every pool the image change names; these made-up
    # days hold no raw data, so it says why it could not, for each
    assert sorted(doc["refit"]["pools"]) == sorted(fk.POOLS)
    assert doc["refit"]["ran"] is False
    assert all(p["ran"] is False and "no stored day of raw data" in p["why"]
               for p in doc["refit"]["pools"].values())
    assert not (ws / "rules" / "drafts").exists()
    # the finding names no version, so a new EPP image is only a note on it
    assert doc["rechecks"] == []
    assert [x["case_id"] for x in doc["watch"]["seen"]] == ["pine-epp-ntd"]
    kinds = sorted(i["kind"] for i in doc["inbox"])
    assert kinds == ["metric-change"]


# --------------------------------------------------------------------------- #
# Metric names
# --------------------------------------------------------------------------- #


def test_metric_names_gone_appeared_and_the_question_list(ws):
    f5.write_snapshot(ws, D1, counts=f5.series_count(D1, {"llm_d_epp_request_total": 4,
                                                          "vllm:old_metric_total": 64}))
    f5.write_snapshot(ws, D2, counts=f5.series_count(
        D2, {"llm_d_epp_request_total": 6, "vllm:kv_cache_usage_perc": 64,
             "vllm:new_metric": 3}, asked=f5.NAMES[:2] + ["vllm:old_metric_total",
                                                        "vllm:new_metric"]))
    f5.write_snapshot(ws, D3, counts=f5.series_count(D3, {}, ok=False))
    _run(ws)
    m = _day(ws, D2)["metrics"]
    assert [x["metric"] for x in m["gone"]] == ["vllm:old_metric_total"]
    assert [x["metric"] for x in m["appeared"]] == ["vllm:kv_cache_usage_perc"]
    assert m["asked_only_now"] == ["vllm:new_metric"]
    assert m["count_changed"] == [{"metric": "llm_d_epp_request_total", "was": 4, "now": 6}]
    d2 = _day(ws, D2)
    [item] = [i for i in d2["inbox"] if i["kind"] == "metric-change"]
    assert "did not run" in item["body"] and "vllm:old_metric_total" in item["body"]
    assert _day(ws, D3)["status"]["metrics"].startswith("not known: the count failed")


def test_readers_finds_the_rules_that_read_a_metric():
    r = metrics.readers(["llm_d_epp_request_total"])
    assert r["llm_d_epp_request_total"]["rules"], "some rule reads the request counter"


# --------------------------------------------------------------------------- #
# Pools appearing or going
# --------------------------------------------------------------------------- #


def test_a_new_pool_is_raised_once_and_a_missing_reply_is_not_gone(ws):
    f5.write_snapshot(ws, D1, checks=f5.cluster_checks())
    f5.write_snapshot(ws, D2, checks=f5.cluster_checks(new_pools=[("far-serving", "far-pool")],
                                                       no_servers=["elm"]))
    f5.write_snapshot(ws, D3, checks=f5.cluster_checks(traffic_ok=False, no_servers=["elm"]))
    _run(ws)
    d1, d2, d3 = (_day(ws, d) for d in (D1, D2, D3))
    assert d1["status"]["pools"] == run.FIRST and d1["pools"]["new"] == []
    assert sorted(t["kind"] for t in d2["pools"]["new"]) == ["pool-no-servers",
                                                           "possible-new-pool"]
    items = {i["title"]: i for i in d2["inbox"]}
    assert all(i["kind"] == "pool-change" for i in items.values())
    [np_] = [i for i in items.values() if "far-pool" in i["title"]]
    assert [c["choice"] for c in np_["choices"]] == ["declare", "not-watched", "say"]
    [ns_] = [i for i in items.values() if "no servers" in i["title"]]
    assert "retire" in [c["choice"] for c in ns_["choices"]]
    # D3: the traffic reply is missing, so the new pool is not known, not gone
    assert d3["pools"]["gone"] == [] and d3["pools"]["new"] == []
    assert any("far-pool" in x["what"] for x in d3["pools"]["not_known"])
    assert d1["pools"]["traffic_not_known"] == [
        "far-serving/far-router reports ['far-router']; its traffic is not known"]


def _server_reply(snap, rows):
    """The day's cluster-wide server count reply: {(namespace, guide): n}."""
    from detectors.core import replies, traffic
    body = {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"namespace": ns, "llm_d_ai_guide": g}, "value": [0, str(n)]}
        for (ns, g), n in rows.items()]}}
    (snap / "replies").mkdir(parents=True, exist_ok=True)
    replies.write_replies(snap / "replies" / "replies.jsonl", [replies.Reply(
        question=replies.Question(tool="extra", label=traffic.QUESTION_LABELS["servers_by_label"],
                                  query=traffic.SERVERS_BY_LABEL_QUERY, kind="instant",
                                  time="2026-11-21T00:00:00Z", pool="_cluster"),
        captured_at="2026-11-21T00:00:00Z", ok=True, http_status=200, body=body)])


def test_an_idle_namespace_left_out_is_asked_about_when_it_gains_servers_or_traffic(ws):
    """R5: namespaces dropped from the watch list because they had no server
    get an inbox item if they gain servers or traffic."""
    D4 = "2026-11-24"
    mine = {("pine-serving", "x"): 2}
    for d in (D1, D2, D3, D4):
        f5.write_snapshot(ws, d, checks=f5.cluster_checks(
            new_pools=[("idle-serving", "idle-pool")] if d == D4 else []))
    _server_reply(ws / "snapshots" / D1, {**mine, ("idle-serving", "idle"): 0})
    _server_reply(ws / "snapshots" / D2, {**mine, ("idle-serving", "idle"): 0})
    # D3: no reply saved: not known, never "none"
    _server_reply(ws / "snapshots" / D4, {**mine, ("idle-serving", "idle"): 3})
    _run(ws)
    d2, d3, d4 = (_day(ws, d) for d in (D2, D3, D4))
    assert d2["pools"]["new"] == [] and d3["pools"]["new"] == []
    kinds = sorted(t["kind"] for t in d4["pools"]["new"])
    assert kinds == ["possible-new-pool", "servers-undeclared-ns"]
    [t] = [t for t in d4["pools"]["new"] if t["kind"] == "servers-undeclared-ns"]
    assert (t["namespace"], t["servers"]) == ("idle-serving", 3)
    # D3 (the day compared with) did not have the reply: said, not guessed
    assert t.get("first_seen") is True
    [it] = [i for i in d4["inbox"] if "servers undeclared ns" in i["title"]]
    assert it["kind"] == "pool-change" and "3 vLLM server(s) in namespace idle-serving" in it["body"]
    assert [c["choice"] for c in it["choices"]] == ["declare", "not-watched", "say"]
    # It asks first, also under the standing rule, and names the new reads
    # (issue #423).
    assert "Ascender never adds this pool by itself" in it["body"]
    assert "this item never waits on you" not in it["body"]
    assert "Watching namespace idle-serving widens the daily reads" in it["body"]
    assert "the daily snapshot records the namespace's metrics" in it["body"]
    assert "Days before your yes are not recorded for the pool." in it["body"]
    [np_] = [i for i in d4["inbox"] if "possible new pool" in i["title"]]
    assert "holds no pool yet, Ascender never adds it by itself" in np_["body"]
    # a declared pool's servers are never counted as undeclared
    assert not any("pine-serving" in str(t["key"]) for t in d4["pools"]["new"])


def test_servers_in_an_idle_namespace_are_new_against_a_day_that_knew_none(ws):
    for d in (D1, D2):
        f5.write_snapshot(ws, d, checks=f5.cluster_checks())
    _server_reply(ws / "snapshots" / D1, {("idle-serving", "idle"): 0})
    _server_reply(ws / "snapshots" / D2, {("idle-serving", "idle"): 1})
    _run(ws)
    [t] = _day(ws, D2)["pools"]["new"]
    assert t["kind"] == "servers-undeclared-ns" and not t.get("first_seen")
    _run(ws)                                  # running twice: the same item, once
    assert len([i for i in _day(ws, D2)["inbox"] if i["kind"] == "pool-change"]) == 1


def test_a_new_active_epp_asks_for_the_owners_confirm(ws):
    f5.write_snapshot(ws, D1, checks=f5.cluster_checks())
    f5.write_snapshot(ws, D2, checks=f5.cluster_checks(statuses={"pine": "adapted",
                                                                 "oak": "mixed"}))
    _run(ws)
    d2 = _day(ws, D2)
    rollouts = [i for i in d2["inbox"] if i["kind"] == "epp-rollout"]
    assert sorted(i["pool_id"] for i in rollouts) == ["oak", "pine"]
    [pine] = [i for i in rollouts if i["pool_id"] == "pine"]
    assert "ascender pool confirm-epp --pool pine --epp pine-epp-v9 --since " + D2 in \
        pine["choices"][0]["means"]
    assert list(d2["mixed"]) == ["oak"] and "split" in d2["mixed"]["oak"][0]


def test_a_change_reopens_a_case_unattended_but_the_owner_reopen_still_refuses(
        ws, monkeypatch):
    from ascender.cases import edit
    _two_snapshots_one_flag(ws)
    monkeypatch.setenv(unattended.ENV, "1")
    with pytest.raises(unattended.Refused):
        edit.reopen(ws, "pine-named-noflags", reason="look again", who="the owner",
                    source="chat")
    _run(ws)
    case = json.loads((ws / "cases" / "pine-named-noflags" / "case.json").read_text())
    assert case["status"] == "open"
    # the owner's reopen is not reachable through a change source
    monkeypatch.delenv(unattended.ENV)
    with pytest.raises(edit.EditError):
        edit.reopen(ws, "oak-decode-ntd", reason="x", who="the owner", source="change")


def test_a_reopen_is_written_once_and_read_back_on_a_second_run(ws):
    _two_snapshots_one_flag(ws)
    _run(ws)
    first = _day(ws, D2)
    events = {cid: ledger.read(ws / "cases" / cid / "events.jsonl")
              for cid in ("pine-named-noflags", "pine-named-ntd", "pine-decode-ntd")}
    _run(ws)
    assert _day(ws, D2) == first
    assert {cid: ledger.read(ws / "cases" / cid / "events.jsonl") for cid in events} == events


def test_a_case_the_owner_closed_again_is_not_reopened_by_a_rerun(ws):
    from ascender.cases import edit
    _two_snapshots_one_flag(ws)
    _run(ws)
    edit.close(ws, "pine-named-noflags", as_="nothing-to-do",
               reason="the flag does not matter", who="the owner", source="chat",
               at="2026-11-23T11:00:00Z")
    _run(ws)
    case = json.loads((ws / "cases" / "pine-named-noflags" / "case.json").read_text())
    assert case["status"] == "closed"
    assert [r["case_id"] for r in _day(ws, D2)["rechecks"]] == ["pine-named-noflags"]


def test_a_half_done_reopen_is_finished(ws):
    _two_snapshots_one_flag(ws)
    _run(ws)
    p = ws / "cases" / "pine-named-noflags" / "case.json"
    case = json.loads(p.read_text())
    evs = ledger.read(ws / "cases" / "pine-named-noflags" / "events.jsonl")
    [ev] = [e for e in evs if e["kind"] == "reopened"]
    case["status"], case["stage"], case["closed"] = "closed", "closed", ev["detail"]["was_closed"]
    p.write_text(json.dumps(case, indent=1, sort_keys=True) + "\n")     # the save was cut short
    _run(ws)
    assert json.loads(p.read_text())["status"] == "open"
    assert len([e for e in ledger.read(ws / "cases" / "pine-named-noflags" / "events.jsonl")
                if e["kind"] == "reopened"]) == 1


def test_the_change_kinds_are_inbox_kinds():
    assert set(run.KINDS) <= set(inbox.KINDS)


def test_inbox_items_are_written_once_only(ws):
    _two_snapshots_one_flag(ws)
    _run(ws)
    doc = _day(ws, D2)
    assert all(i["status"] == "in inbox" for i in doc["inbox"])
    files_ = sorted((ws / "inbox").glob("*.md"))
    assert len(files_) == 2     # one re-check, one paused open case
    head = inbox.read_item(files_[0])
    assert head["kind"] == "change-recheck" and head["case_id"].startswith("pine-")
    _run(ws)
    assert sorted((ws / "inbox").glob("*.md")) == files_


# --------------------------------------------------------------------------- #
# What "touches" means today
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("change,signal,want", [
    ("epp", "epp", True), ("epp", "decode", False), ("decode", "decode", True),
    ("decode", "prefill", False), ("decode", "prefill+decode", True), ("prefill", "gpu", True),
    ("other", "decode", False), ("other", recheck.ANY, True), ("epp+other", "epp", True),
])
def test_touches(change, signal, want):
    assert recheck.touches(change, signal) is want


def test_signals_without_a_component_are_touched_by_any_change():
    for key in ({"source": "goal"}, {"source": "headroom", "entry": "HL-1"},
                {"source": "rule_pack", "component": "pool"},
                {"source": "peer_group", "group": "all", "metric": "vllm:x"}):
        assert recheck.signal_component({"key": key}) == recheck.ANY
    assert recheck.signal_component({"key": {"source": "peer_group", "group": "role=decode"}}) \
        == "decode"


def _seqs_change():
    return {"fingerprint": "sig-1", "pools": ["pine"], "component": "decode",
            "key": {"change": "config", "component": "decode"}, "level": "changed",
            "fields": ["spec.leaderWorkerTemplate.workerTemplate.spec.containers[vllm].args"],
            "changed": ["  --max-num-seqs 64 \\", "  --max-num-seqs 128 \\"],
            "lines_left_out": 0}


def _by(conditions, signals=(DECODE,), ch=None):
    case = {"pool_id": "pine", "conditions": conditions,
            "signals": [{"key": dict(s)} for s in signals]}
    got = recheck.touched_by(case, ch or _seqs_change())
    return got[1] if got else None


@pytest.mark.parametrize("conditions,signals,want", [
    # a plain label names nothing: the other conditions or the components decide
    ({"pd": "disaggregated"}, (EPP,), None),
    ({"pd": "disaggregated", "llm-d": "1.0"}, (DECODE,), recheck.BY_COMPONENT),
    ({"pd": "disaggregated", "flag:--max-num-seqs": "64"}, (EPP,), recheck.BY_NAME),
    # goal: is a known kind, and no config change touches it by name
    ({"goal:e2e-p95": "met"}, (EPP,), None),
    # a component: condition is weaker than a named setting
    ({"component:decode": "x"}, (EPP,), recheck.BY_NAMED_COMPONENT),
    ({"component:decode": "x", "flag:--max-num-seqs": "64"}, (EPP,), recheck.BY_NAME),
    ({"component:decode": "x", "flag:--block-size": "64"}, (EPP,), recheck.BY_NAMED_COMPONENT),
])
def test_how_strongly_a_change_touches(conditions, signals, want):
    assert _by(conditions, signals) == want


def test_only_a_named_setting_or_version_starts_a_watch():
    assert recheck.STARTS_WATCH == (recheck.BY_NAME,)
    ver = {"fingerprint": "sig-v", "pools": ["pine"], "component": "epp",
           "key": {"change": "version", "component": "epp", "entry": "pine/epp"}}
    assert _by({"version:epp": "a"}, (EPP,), ver) == recheck.BY_NAME
    assert _by({"component:epp": "a"}, (EPP,), ver) == recheck.BY_NAMED_COMPONENT


# --------------------------------------------------------------------------- #
# The owner's EPP rollout command
# --------------------------------------------------------------------------- #

FLOW_CLUSTER = """\
# made-up cluster, flow-style EPPs
cluster_id: madeup
pools:
  - id: pine
    namespace: pine-serving
    inference_pool: pine-pool
epps:
  # name, pool, role, since
  - {name: pine-epp-v1, pool: pine, role: active, since: null}   # the first one
  - {name: pine-epp-v0, pool: pine, role: spare,  since: null}
"""


@pytest.fixture
def flow_ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    w = tmp_path / "flow"
    w.mkdir()
    (w / "cluster.yaml").write_text(FLOW_CLUSTER)
    return w


def test_confirm_epp_records_the_date_marks_the_day_mixed_and_is_an_event(flow_ws):
    res = rollout.confirm_epp(flow_ws, pool_id="pine", epp="pine-epp-v2", since=D2,
                              who="the owner", at=AT)
    text = (flow_ws / "cluster.yaml").read_text()
    assert "# the first one" in text and "# name, pool, role, since" in text
    doc = yaml.safe_load(text)
    roles = {e["name"]: (e["role"], e["since"]) for e in doc["epps"]}
    assert roles == {"pine-epp-v1": ("spare", None), "pine-epp-v0": ("spare", None),
                     "pine-epp-v2": ("active", D2)}
    assert res["seen"]["checked"] is False
    assert rollout.mixed_days(flow_ws, "pine")[D2][0].startswith(
        "the owner confirmed pine-epp-v2")
    [ev] = ledger.read(ledger.workspace_events(flow_ws))
    assert (ev["kind"], ev["who"], ev["source"]) == ("epp-confirmed", "the owner", "chat")
    # twice: nothing more changes, no second event
    again = rollout.confirm_epp(flow_ws, pool_id="pine", epp="pine-epp-v2", since=D2,
                                who="the owner", at="2026-11-24T00:00:00Z")
    assert again["changed"] == [] and again["marked_mixed"] is False
    assert (flow_ws / "cluster.yaml").read_text() == text
    assert len(ledger.read(ledger.workspace_events(flow_ws))) == 1


def test_confirm_epp_refuses_unattended(flow_ws):
    before = (flow_ws / "cluster.yaml").read_text()
    with pytest.raises(unattended.Refused):
        rollout.confirm_epp(flow_ws, pool_id="pine", epp="pine-epp-v2", since=D2,
                            who="the owner", environ={unattended.ENV: "1"})
    assert (flow_ws / "cluster.yaml").read_text() == before
    assert not (flow_ws / rollout.MIXED_FILE).exists()


def test_confirm_epp_via_the_cli_refuses_unattended(flow_ws, monkeypatch, capsys):
    monkeypatch.setenv(unattended.ENV, "1")
    rc = cli_main(["pool", "confirm-epp", "--workspace", str(flow_ws), "--pool", "pine",
                   "--epp", "pine-epp-v2", "--since", D2, "--who", "the owner"])
    assert rc == 2 and "REFUSED" in capsys.readouterr().out


def test_confirm_epp_refuses_an_epp_of_another_pool(flow_ws):
    snap = flow_ws / "snapshots" / D2 / "verdict"
    snap.mkdir(parents=True)
    (snap / "summary.json").write_text(json.dumps({"cluster_checks": {"traffic": {"cluster": {
        "epps": [{"namespace": "pine-serving", "name": "pine-epp-v2", "pool": "elm"}]}}}}))
    with pytest.raises(rollout.RolloutError, match="reports pool elm"):
        rollout.confirm_epp(flow_ws, pool_id="pine", epp="pine-epp-v2", since=D2,
                            who="the owner")


def test_confirm_epp_stops_on_a_block_style_list_and_writes_nothing(ws):
    before = (ws / "cluster.yaml").read_text()      # phase3_fakes writes block style
    with pytest.raises(rollout.RolloutError, match="not one"):
        rollout.confirm_epp(ws, pool_id="pine", epp="pine-epp-v2", since=D2, who="the owner")
    assert (ws / "cluster.yaml").read_text() == before
    assert not (ws / rollout.MIXED_FILE).exists()


# --------------------------------------------------------------------------- #
# Safety
# --------------------------------------------------------------------------- #


def _imports(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            out.add(node.module or "")
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


def test_the_change_step_makes_no_owner_choice_and_starts_no_program():
    """run.py (the unattended part) never imports the owner's case edits,
    and nothing in ascender/changes starts a program."""
    pkg = ROOT / "ascender" / "changes"
    for f in sorted(pkg.glob("*.py")):
        imps = _imports(f)
        assert not any(i.split(".")[0] in ("subprocess", "pty") for i in imps), f
        assert "ascender.cases.edit" not in imps, f
    run_imps = _imports(pkg / "run.py")
    assert not any("edit" in i.split(".") for i in run_imps)


# --------------------------------------------------------------------------- #
# The tick runs the change check (Q8)
# --------------------------------------------------------------------------- #


def test_the_tick_runs_the_change_check_after_triage_unattended(ws, monkeypatch):
    from ascender import tick
    import phase3_fakes as fk3
    cfg = f5.base_config()
    for day, c in ((D1, cfg), (D2, _flag_changed(cfg))):
        f5.write_snapshot(ws, day, config=c, versions_doc=f5.versions())
        fk3.write_day(ws, day, errors={p: (1e4, 5.0) for p in fk3.POOLS})
    f5.closed_case(ws, "pine-named-noflags", pool="pine", signals=[], last_seen=D1,
                   conditions=SEQS)
    monkeypatch.setenv(unattended.ENV, "1")
    out = []
    assert tick.run(ws, snapshots=[D1, D2], at=AT, out=out.append) == 0
    assert run.path_for(ws, D1).is_file() and run.path_for(ws, D2).is_file()
    case = json.loads((ws / "cases" / "pine-named-noflags" / "case.json").read_text())
    assert case["status"] == "open"
    [item] = [i for i in inbox.items(ws) if i["kind"] == "change-recheck"]
    assert item["case_id"] == "pine-named-noflags"
    assert any("1 done finding(s) reopened" in l for l in out)
    ticks = tick.ticked(ws)
    assert ticks[D2]["reopened"] == 1 and ticks[D1]["reopened"] == 0


# --------------------------------------------------------------------------- #
# Routers that serve together (backlog item 3)
# --------------------------------------------------------------------------- #

import gzip as _gzip

from ascender import windows as _wr

D0, D4 = "2026-11-20", "2026-11-24"
V9 = "pine-epp-v9"


def _aa_block(*, joined=(), left=(), epps=("pine-epp-v1",)):
    shares = {e: 1.0 / len(epps) for e in epps}
    return {"status": "adapted" if joined else "ok", "mode": "active-active",
            "epps": list(epps), "expected_epps": ["pine-epp-v1"], "primary_epp": None,
            "primary_epps": [], "declared_active": ["pine-epp-v1"], "changes": [],
            "to_confirm": [], "reasons": [], "shares": shares,
            "router_changes": {"joined": list(joined), "left": list(left)}}


def _with_pine(checks, block, *, v9_row=True):
    checks["traffic"]["pools"]["pine"] = block
    if v9_row:
        checks["traffic"]["cluster"]["epps"].append(
            {"namespace": fk.NS["pine"], "name": V9, "display": V9, "traffic": 50.0,
             "pool": "pine", "inference_pools": ["pine-pool"]})
    return checks


def _items(doc, kind=None):
    return [i for i in doc["inbox"] if kind is None or i["kind"] == kind]


def test_an_active_active_pool_gets_router_joined_and_left_never_a_split(ws):
    f5.write_snapshot(ws, D1, checks=f5.cluster_checks())
    f5.write_snapshot(ws, D2, checks=_with_pine(f5.cluster_checks(), _aa_block(
        joined=[V9], epps=("pine-epp-v1", V9))))
    f5.write_snapshot(ws, D3, checks=_with_pine(f5.cluster_checks(), _aa_block(
        left=["pine-epp-v1"], epps=(V9,))))
    _run(ws)
    d2, d3 = _day(ws, D2), _day(ws, D3)
    assert [i["key"] for i in _items(d2, "pool-change")] == [["router-joined", "pine", V9]]
    assert [i["key"] for i in _items(d3, "pool-change")] == [["router-left", "pine",
                                                              "pine-epp-v1"]]
    assert not _items(d2, "epp-rollout") and not _items(d3, "epp-rollout")
    assert "add" in [c["choice"] for c in _items(d2, "pool-change")[0]["choices"]]
    assert "retire" in [c["choice"] for c in _items(d3, "pool-change")[0]["choices"]]
    assert not d2["mixed"] and not d3["mixed"]


def test_an_adapted_pool_with_a_stray_epp_asks_about_the_main_router_only(ws):
    f5.write_snapshot(ws, D1, checks=f5.cluster_checks())
    checks = f5.cluster_checks(statuses={"pine": "adapted"})
    b = checks["traffic"]["pools"]["pine"]
    b.update(epps=[V9, "pine-epp-v1"], primary_epp=V9, primary_epps=[V9], mode="one",
             shares={V9: 0.96, "pine-epp-v1": 0.04})
    f5.write_snapshot(ws, D2, checks=checks)
    _run(ws)
    assert [i["key"] for i in _items(_day(ws, D2), "epp-rollout")] == [["pine", V9]]


def test_a_split_item_offers_active_active(ws):
    f5.write_snapshot(ws, D1, checks=f5.cluster_checks())
    f5.write_snapshot(ws, D2, checks=f5.cluster_checks(statuses={"pine": "mixed"}))
    _run(ws)
    [it] = _items(_day(ws, D2), "epp-rollout")
    assert "active-active" in [c["choice"] for c in it["choices"]]


def _points(day, per_hour):
    t0, v, pts = _wr.day_start(day), 0.0, []
    for h in range(24):
        for k in range(120):
            pts.append((t0 + h * 3600 + k * 30, v))
            v += per_hour / 120
    return pts


def _router_series(ws, day, rates):
    path = (ws / "snapshots" / day / "series" / "llm_d_epp_request_total"
            / f"0000.{fk.NS['pine']}.json.gz")
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"namespace": fk.NS["pine"], "app_kubernetes_io_name": name},
         "values": [[t, str(v)] for t, v in _points(day, rate)]}
        for name, rate in rates.items()]}}
    path.write_bytes(_gzip.compress(json.dumps({"body": body}).encode()))


def _split_day():
    checks = f5.cluster_checks(statuses={"pine": "mixed"})
    return _with_pine(checks, checks["traffic"]["pools"]["pine"])


def _together_days(ws, days):
    f5.write_snapshot(ws, D0, checks=f5.cluster_checks())
    for d in days:
        f5.write_snapshot(ws, d, checks=_split_day())
        _router_series(ws, d, {"pine-epp-v1": 600.0, V9: 400.0})


def test_routers_serving_together_are_watched_then_proposed_as_active_active(ws):
    _together_days(ws, [D1, D2, D3])
    _run(ws)
    d1, d2, d3 = _day(ws, D1), _day(ws, D2), _day(ws, D3)
    # days 1 and 2: the split is watched; the owner is not asked
    assert not _items(d1) and not _items(d2)
    assert d1["routers"]["pine"]["class"] == "together"
    assert any(t["kind"] == "epps-split-watching" for t in d1["pools"]["new"])
    # day 3: active-active is proposed, once
    [it] = _items(d3)
    assert it["kind"] == "pool-change"
    assert it["key"] == ["epps-together", "pine", f"pine-epp-v1+{V9}"]
    assert [c["choice"] for c in it["choices"]][:1] == ["active-active"]


def test_routers_that_stop_serving_together_are_asked_about_as_a_split(ws):
    _together_days(ws, [D1])
    f5.write_snapshot(ws, D2, checks=_split_day())
    _router_series(ws, D2, {"pine-epp-v1": 1000.0, V9: 0.0})
    _run(ws)
    assert not _items(_day(ws, D1))
    assert [i["kind"] for i in _items(_day(ws, D2))] == ["epp-rollout"]


def test_the_release_day_notes_the_wider_measured_set_once(ws):
    f5.write_snapshot(ws, D1, checks=f5.cluster_checks())
    for d in (D2, D3):
        checks = f5.cluster_checks()
        b = checks["traffic"]["pools"]["pine"]
        b.update(epps=["pine-epp-v1", V9], primary_epp="pine-epp-v1",
                 primary_epps=["pine-epp-v1"], mode="one",
                 shares={"pine-epp-v1": 0.95, V9: 0.05})
        f5.write_snapshot(ws, d, checks=checks)
    _run(ws)
    [note] = [n for n in _day(ws, D2)["measured"] if n["kind"] == "widened"]
    assert note["pool_id"] == "pine" and note["epps"] == [V9]
    assert "rise by about 5.3%" in note["text"]
    assert "ascender rules baselines-refresh --pool pine" in note["text"]
    assert not [n for n in _day(ws, D3)["measured"] if n["kind"] == "widened"]
    evs = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == run.WIDENED]
    assert len(evs) == 1 and evs[0]["who"] == "ascender"
    _run(ws)
    assert len([e for e in ledger.read(ledger.workspace_events(ws))
                if e["kind"] == run.WIDENED]) == 1


AA_FLOW = FLOW_CLUSTER.replace("    inference_pool: pine-pool\n",
                               "    inference_pool: pine-pool\n    epp_mode: active-active\n")


def test_confirm_epp_in_an_active_active_pool_keeps_the_others_and_marks_no_mixed_day(
        flow_ws):
    (flow_ws / "cluster.yaml").write_text(AA_FLOW)
    res = rollout.confirm_epp(flow_ws, pool_id="pine", epp="pine-epp-v2", since=D2,
                              who="Avery", at=AT)
    doc = yaml.safe_load((flow_ws / "cluster.yaml").read_text())
    roles = {e["name"]: (e["role"], e["since"]) for e in doc["epps"]}
    assert roles == {"pine-epp-v1": ("active", None), "pine-epp-v0": ("spare", None),
                     "pine-epp-v2": ("active", D2)}
    assert res["epp_mode"] == "active-active" and not res["marked_mixed"]
    assert D2 not in rollout.mixed_days(flow_ws, "pine")


def test_confirm_epp_refuses_old_role_in_an_active_active_pool(flow_ws):
    (flow_ws / "cluster.yaml").write_text(AA_FLOW)
    with pytest.raises(rollout.RolloutError, match="active-active"):
        rollout.confirm_epp(flow_ws, pool_id="pine", epp="pine-epp-v2", since=D2,
                            who="Avery", old_role="spare")
    assert (flow_ws / "cluster.yaml").read_text() == AA_FLOW


def test_pool_routers_prints_the_timeline(ws, capsys):
    _together_days(ws, [D1])
    rc = cli_main(["pool", "routers", "--workspace", str(ws), "--pool", "pine"])
    out = capsys.readouterr().out
    assert rc == 0 and f"pool pine on {D1}" in out and "together" in out
    assert "00:00  pine-epp-v1 60%" in out
    rc = cli_main(["pool", "routers", "--workspace", str(ws), "--pool", "nope"])
    assert rc == 1


# --------------------------------------------------------------------------- #
# The CLI layer (ascender/changes/cli.py): what each command prints and the
# code it ends with. The functions behind it are tested above; these check
# that the owner is told the right thing and that each refusal stops.

def test_confirm_epp_via_the_cli_says_what_changed_then_that_nothing_did(flow_ws, capsys):
    argv = ["pool", "confirm-epp", "--workspace", str(flow_ws), "--pool", "pine",
            "--epp", "pine-epp-v2", "--since", D2, "--who", "the owner"]
    assert cli_main(argv) == 0
    out = capsys.readouterr().out
    assert "cluster.yaml: pine-epp-v1: role active -> spare\n" in out
    assert f"cluster.yaml: pine-epp-v2: added, role active, since {D2}\n" in out
    assert "nothing to change" not in out
    assert f"{D2} is marked mixed for pool pine" in out
    assert f"Note: no verdict of record for {D2}." in out
    text = (flow_ws / "cluster.yaml").read_text()
    roles = {e["name"]: (e["role"], e["since"]) for e in yaml.safe_load(text)["epps"]}
    assert roles == {"pine-epp-v1": ("spare", None), "pine-epp-v0": ("spare", None),
                     "pine-epp-v2": ("active", D2)}
    assert list(rollout.mixed_days(flow_ws, "pine")) == [D2]
    assert cli_main(argv) == 0
    out = capsys.readouterr().out
    assert "cluster.yaml: cluster.yaml already says so; nothing to change" in out
    assert "role active -> spare" not in out and "added" not in out
    assert f"{D2} was already marked mixed for pool pine" in out
    assert (flow_ws / "cluster.yaml").read_text() == text


def test_confirm_epp_via_the_cli_in_an_active_active_pool_marks_no_day(flow_ws, capsys):
    (flow_ws / "cluster.yaml").write_text(AA_FLOW)
    rc = cli_main(["pool", "confirm-epp", "--workspace", str(flow_ws), "--pool", "pine",
                   "--epp", "pine-epp-v2", "--since", D2, "--who", "Avery"])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"cluster.yaml: pine-epp-v2: added, role active, since {D2}\n" in out
    assert "role active -> spare" not in out
    assert f"pool pine is active-active: no other router was demoted, and {D2} is not " \
           "marked mixed" in out
    assert "is marked mixed" not in out
    assert D2 not in rollout.mixed_days(flow_ws, "pine")


def test_confirm_epp_via_the_cli_stops_on_a_bad_day_and_changes_nothing(flow_ws, capsys):
    before = (flow_ws / "cluster.yaml").read_text()
    rc = cli_main(["pool", "confirm-epp", "--workspace", str(flow_ws), "--pool", "pine",
                   "--epp", "pine-epp-v2", "--since", "yesterday", "--who", "the owner"])
    assert rc == 1 and "STOPPED: --since must be a day" in capsys.readouterr().out
    assert (flow_ws / "cluster.yaml").read_text() == before
    assert not (flow_ws / rollout.MIXED_FILE).exists()


def test_pool_mixed_lists_each_mixed_day_or_says_there_is_none(flow_ws, capsys):
    assert cli_main(["pool", "mixed", "--workspace", str(flow_ws)]) == 0
    assert capsys.readouterr().out == "No mixed day.\n"
    rollout.confirm_epp(flow_ws, pool_id="pine", epp="pine-epp-v2", since=D2,
                        who="the owner", at=AT)
    for argv in (["pool", "mixed", "--workspace", str(flow_ws)],
                 ["pool", "mixed", "--workspace", str(flow_ws), "--pool", "pine"]):
        assert cli_main(argv) == 0
        out = capsys.readouterr().out
        assert out.startswith(f"pine {D2}: the owner confirmed pine-epp-v2")
        assert "No mixed day." not in out


def test_pool_routers_stops_without_a_cluster_yaml_or_a_stored_day(flow_ws, tmp_path, capsys):
    rc = cli_main(["pool", "routers", "--workspace", str(tmp_path / "empty"), "--pool", "pine"])
    assert rc == 1 and "STOPPED: cluster.yaml not found" in capsys.readouterr().out
    rc = cli_main(["pool", "routers", "--workspace", str(flow_ws), "--pool", "pine"])
    assert rc == 1
    assert capsys.readouterr().out == "STOPPED: no stored day has a verdict yet\n"


def test_code_review_post_refuses_day_or_pool(flow_ws, capsys):
    before = _tree(flow_ws)
    for extra in (["--day", D2], ["--pool", "pine"]):
        rc = cli_main(["changes", "code-review", "--workspace", str(flow_ws),
                       "--post", "changes/code-review/x"] + extra)
        assert rc == 2
        assert capsys.readouterr().out == ("REFUSED: --post takes only the folder; --day and "
                                           "--pool are for preparing\n")
        assert _tree(flow_ws) == before


def test_code_review_stops_without_a_cluster_yaml(tmp_path, capsys):
    rc = cli_main(["changes", "code-review", "--workspace", str(tmp_path)])
    assert rc == 1 and "STOPPED: cluster.yaml not found" in capsys.readouterr().out
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("argv", [
    ["changes"],
    ["changes", "code-review"],
    ["pool", "confirm-epp", "--pool", "pine", "--epp", "pine-epp-v2", "--since", D2,
     "--who", "the owner"],
    ["pool", "mixed"],
    ["pool", "routers", "--pool", "pine"],
])
def test_every_changes_command_stops_when_no_workspace_can_be_found(argv, tmp_path,
                                                                    monkeypatch, capsys):
    from detectors.core import facts
    monkeypatch.delenv(facts.WORKSPACE_ENV, raising=False)
    monkeypatch.delenv(unattended.ENV, raising=False)
    monkeypatch.setattr(facts, "WORKSPACES_HOME", str(tmp_path / "none"))
    monkeypatch.chdir(tmp_path)
    assert cli_main(argv) == 2
    assert "no workspace named" in capsys.readouterr().err
    assert not any(tmp_path.iterdir())


# --------------------------------------------------------------------------- #
# Issue 177 step 3: pool cards that can be answered, and quiet ones
# --------------------------------------------------------------------------- #

STRAY, BOTH = "pine-stray-0", "pine-both-0"


def _server_checks(*, stray=False, both=False, both_from=None, empty=()):
    c = f5.cluster_checks(no_servers=empty)
    ns = fk.NS["pine"]
    if stray:
        c["servers"]["unassigned"] = [{"namespace": ns, "pod": STRAY, "servers": 1,
                                       "message": f"server {STRAY} is in no pool"}]
    if both:
        c["servers"]["in_two_pools"] = [dict(
            {"namespace": ns, "pod": BOTH, "servers": 1, "pools": ["pine", "oak"],
             "message": f"server {BOTH} is in two pools"},
            **({"from": both_from} if both_from else {}))]
    return c


def _pool_cards(ws, day):
    """{thing kind: inbox record} for the day's pool cards."""
    return {r["key"][0]: r for r in _day(ws, day)["inbox"] if r["kind"] == "pool-change"}


def _template_value(ws, iid):
    """The answer template's lines with its commented value line taken in,
    as the owner would: the reader's `value`."""
    text = (inbox.inbox_dir(ws) / f"{iid}.md").read_text()
    block = text.split("```yaml\n", 1)[1].split("```", 1)[0]
    [hint] = [ln for ln in block.splitlines() if ln.startswith("# value: ")]
    assert inbox.parse_answer(block.encode()).get("value") is None    # skipped as written
    return inbox.parse_answer(block.replace(hint, hint[2:]).encode())["value"]


def test_every_choice_a_server_card_offers_can_be_acted_on(ws):
    f5.write_snapshot(ws, D1, checks=_server_checks())
    f5.write_snapshot(ws, D2, checks=_server_checks(stray=True, both=True, empty=["elm"]))
    _run(ws)
    cards = _pool_cards(ws, D2)
    got = {k: [c["choice"] for c in cards[k]["choices"]]
           for k in ("server-in-no-pool", "server-in-two-pools", "pool-no-servers")}
    assert got == {"server-in-no-pool": ["fix", "wait", "say"],
                   "server-in-two-pools": ["fix", "wait", "say"],
                   "pool-no-servers": ["retire", "fix", "wait", "say"]}
    no_pool = cards["server-in-no-pool"]
    assert "closes this card by itself" in no_pool["body"]
    assert "ascender cluster change draft --add-pool" in no_pool["body"]
    assert _template_value(ws, no_pool["item_id"]) == "server_label <POOL>=<LABEL>=<VALUE>"
    assert _template_value(ws, cards["pool-no-servers"]["item_id"]) == \
        "server_label elm=<LABEL>=<VALUE>"
    assert _template_value(ws, cards["server-in-two-pools"]["item_id"]) == \
        "server_label <POOL>=<LABEL>=<VALUE>"


def test_servers_in_two_endpoint_lists_offer_no_edit(ws):
    f5.write_snapshot(ws, D1, checks=_server_checks())
    f5.write_snapshot(ws, D2, checks=_server_checks(both=True, both_from="endpoint_lists"))
    _run(ws)
    card = _pool_cards(ws, D2)["server-in-two-pools"]
    assert [c["choice"] for c in card["choices"]] == ["wait", "say"]
    # Merging the pools settles it when they are one pool behind two
    # routers (issue #420), so the card no longer says nothing can.
    assert "Nothing in cluster.yaml can settle this" not in card["body"]
    assert "Merging helps only when pools oak and pine are really one pool" in card["body"]
    assert "Ascender never edits cluster.yaml for this card" in card["body"]
    text = (inbox.inbox_dir(ws) / f"{card['item_id']}.md").read_text()
    assert "# value:" not in text


def _lists_checks(findings, *, lists=True):
    c = f5.cluster_checks()
    cl = c["traffic"]["cluster"]
    if lists:
        cl["endpoint_lists"] = {"status": "ok"}
    cl["findings"] = [dict({"kind": "possible_new_pool", "epps": [], "traffic": 10.0,
                            "message": f"possible new pool {f['inference_pool']}"}, **f)
                      for f in findings]
    return c


def test_a_new_inference_pool_ascender_can_place_asks_nothing(ws):
    far = "far-serving"
    watched = {"namespace": far, "inference_pool": "far-a", "provisional_pool": "far-a"}
    single = {"namespace": far, "inference_pool": "far-b", "provisional_for": ["pine"]}
    several = {"namespace": far, "inference_pool": "far-c", "provisional_for": ["oak", "elm"]}
    f5.write_snapshot(ws, D1, checks=_lists_checks([]))
    f5.write_snapshot(ws, D2, checks=_lists_checks([watched, single, several]))
    # D3 is a label day: the single-candidate one is asked about now.
    f5.write_snapshot(ws, D3, checks=_lists_checks([watched, single, several], lists=False))
    _run(ws)
    new2 = {tuple(t["key"]): t for t in _day(ws, D2)["pools"]["new"]}
    assert new2[(far, "far-a")]["quiet"] and new2[(far, "far-b")]["quiet"]
    assert not new2[(far, "far-c")].get("quiet")
    asked2 = [r["key"] for r in _day(ws, D2)["inbox"] if r["kind"] == "pool-change"]
    assert asked2 == [["possible-new-pool", far, "far-c"]]
    asked3 = sorted(tuple(r["key"]) for r in _day(ws, D3)["inbox"]
                    if r["kind"] == "pool-change")
    assert ("possible-new-pool", far, "far-b") in asked3
    assert ("possible-new-pool", far, "far-c") not in asked3       # asked once, on D2


def test_a_declared_pool_with_no_servers_is_a_headline():
    from ascender import view
    sv = {"inputs": {"by_label": "ok"},
          "pools": {"elm": {"namespace": "shared-serving", "servers_counted": 0,
                            "expected_servers": 2},
                    "oak": {"namespace": "oak-serving", "servers_counted": 2}}}
    head = (f"- **Declared pool empty:** pool elm (namespace shared-serving) had no vLLM "
            f"server counted on {D2}; cluster.yaml expects 2.")
    # The card sentence only while the pool's card is still open.
    assert view.empty_pool_lines({"cluster_checks": {"servers": sv}}, D2,
                                 open_cards={"elm"}) == [
        head + " Its inbox card closes by itself when servers come back."]
    assert view.empty_pool_lines({"cluster_checks": {"servers": sv}}, D2) == [head]
    sv["inputs"]["by_label"] = "reply not recorded"
    assert view.empty_pool_lines({"cluster_checks": {"servers": sv}}, D2) == []
