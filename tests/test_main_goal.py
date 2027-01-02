"""Goals on flags, and a finding's main goal worked out from them
(ascender.cases.main_goal; #406 phase 1, #489). Made-up pools, goals and
flags only, under tmp_path."""
from __future__ import annotations

import json

import pytest
import yaml

import phase3_fakes as fk
from ascender import inbox, unattended
from ascender.cases import apply as apply_mod, edit, main_goal, stages, store
from ascender.rules import onboard
from phase4_fakes import world  # noqa: F401  (fixture)
from test_phase4_cases import planned

AT = "2026-11-23T10:00:00Z"
OWNER = dict(who="Avery", source="chat")
DAY = "2026-11-14"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws", waste="on")


def _results(ws, day, pool="oak", **results):
    """A made-up verdict/goals.json: goal id -> met | missed | not known."""
    p = ws / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"snapshot_id": day, "pools": {pool: {"goals": [
        {"id": gid, "result": r} for gid, r in results.items()]}}}))


def _flag(fp, source, day=DAY, pool="oak", **key):
    return {"fingerprint": fp, "key": dict(key, source=source), "source": source,
            "what": fp, "pool_id": pool, "title": fp, "key_text": fp,
            "snapshot_id": day, "level": "warn"}


def _case(ws, cid, *flags, goal=None):
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=cid, cluster_id="madeup", pool_id="oak", namespace="ns",
                       title=cid, cause_label="made-up-cause",
                       baseline={"snapshot_id": DAY}, opened_by="test", opened_from="signals",
                       goal=goal or {"goal_id": None, "priority": None, "step": None,
                                     "why": "not linked yet"}, at=AT)
    for f in flags:
        store.add_signal(c, f)
    q.save(c)
    return cid


def _get(ws, cid):
    return store.LocalWorkQueue(ws).get(cid)


def _events(ws, cid):
    return store.LocalWorkQueue(ws).events(cid)


QUEUE = dict(rule="queue-size-cv")     # serves latency and cost
KV = dict(rule="kv-utilization-cv")    # serves cost only
LAT = dict(rule="e2e-latency-under-10s-fraction")  # serves latency only


# --------------------------------------------------------------------------- #
# A goal's kind
# --------------------------------------------------------------------------- #


def test_a_goals_kind_comes_from_its_metric():
    kinds = {g["id"]: main_goal.goal_kind(g) for g in fk.goals_for("oak")}
    assert kinds == {"errors": "reliability", "ttft-p95": "latency", "tpot-p50": "latency",
                     "prefill-waste": "waste limit"}
    # Words in the id or text do not make a kind: only the metric does.
    assert main_goal.goal_kind({"id": "latency-p95", "what": "latency",
                                "metric": "vllm:request_prompt_tokens (role decode) p95"}) is None
    assert main_goal.goal_kind({"id": "errors", "metric":
                                "llm_d_epp_request_total / llm_d_epp_flow_total"}) is None
    assert main_goal.goal_kind({"id": "x", "metric": "something else"}) is None
    # onboard reads the same function.
    for g in fk.goals_for("oak"):
        assert onboard.goal_kind(g) == main_goal.goal_kind(g)


def test_objective_check_names_a_goal_with_no_kind(ws, capsys):
    from ascender.cli import main
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    doc["pools"]["oak"]["goals"].append({"id": "tokens-p50", "what": "Prompts stay short.",
                                         "metric": "vllm:request_prompt_tokens (role decode)",
                                         "target": "< 900", "priority": 5})
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    main(["objective", "check", "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert "goal tokens-p50 of pool oak has no kind" in out
    assert "only the agent links it" in out and "goal errors of pool" not in out


# --------------------------------------------------------------------------- #
# Goals on flags
# --------------------------------------------------------------------------- #


def test_flags_link_goals_from_their_key_and_their_rule(ws):
    cid = _case(ws, "oak-a", _flag("sig-goal", "goal", goal="errors"),
                _flag("sig-queue", "rule_pack", **QUEUE), _flag("sig-kv", "rule_pack", **KV),
                _flag("sig-shape", "shape", dimension="d", part="p"))
    c = _get(ws, cid)
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    links = {s["fingerprint"]: [(x["goal_id"], x["from"]) for x in s["goals"]]
             for s in c["signals"]}
    assert links["sig-goal"] == [("errors", "key")]
    # latency means every latency goal of the pool; cost is the pool's waste
    # goal (its waste key is on), never one waste limit.
    assert links["sig-queue"] == [("ttft-p95", "rule"), ("tpot-p50", "rule"),
                                  ("waste", "rule")]
    assert links["sig-kv"] == [("waste", "rule")] and links["sig-shape"] == []
    assert "prefill-waste" not in {g for ls in links.values() for g, _f in ls}
    why = next(x["why"] for s in c["signals"] for x in s["goals"]
               if s["fingerprint"] == "sig-queue")
    assert why == "from the rule queue-size-cv, which serves latency"


def test_a_goal_no_flag_links_is_never_the_main_goal(ws):
    _results(ws, DAY, errors="missed", **{"ttft-p95": "met"})
    cid = _case(ws, "oak-a", _flag("sig-lat", "rule_pack", **LAT))
    c = _get(ws, cid)
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    # errors was missed that day, but no flag of the finding links it.
    assert c["goal"]["goal_id"] == "ttft-p95" and c["goal"]["step"] == "not-missed"
    assert "errors" not in c["goal"]["linked"]
    bare = _get(ws, _case(ws, "oak-b", _flag("sig-shape", "shape", dimension="d", part="p")))
    main_goal.refresh(bare, main_goal.Context(ws), what="test")
    assert bare["goal"]["goal_id"] is None and bare["goal"]["why"] == "not linked yet"


def test_the_main_goal_order_missed_then_waste_then_the_rest(ws):
    _results(ws, DAY, **{"ttft-p95": "met", "tpot-p50": "missed"})
    flags = [_flag("sig-lat", "rule_pack", **LAT),
             _flag("sig-waste", "goal", goal="prefill-waste")]
    c = _get(ws, _case(ws, "oak-a", *flags))
    ctx = main_goal.Context(ws)
    main_goal.refresh(c, ctx, what="test")
    # tpot-p50 is priority 3 but missed: it comes before ttft-p95 (met).
    assert (c["goal"]["goal_id"], c["goal"]["step"], c["goal"]["priority"]) == (
        "tpot-p50", "missed", 3)
    _results(ws, DAY, **{"ttft-p95": "met", "tpot-p50": "met"})
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("prefill-waste", "waste")
    # The pool's waste goal comes before a waste limit in step 4.
    both = _get(ws, _case(ws, "oak-c", _flag("sig-kv", "rule_pack", **KV),
                          _flag("sig-waste", "goal", goal="prefill-waste")))
    main_goal.refresh(both, main_goal.Context(ws), what="test")
    assert (both["goal"]["goal_id"], both["goal"]["step"]) == ("waste", "waste")
    only = _get(ws, _case(ws, "oak-b", _flag("sig-lat", "rule_pack", **LAT)))
    (ws / "snapshots" / DAY / "verdict" / "goals.json").unlink()
    main_goal.refresh(only, main_goal.Context(ws), what="test")
    # No result: not missed, and the words say it is not known.
    assert (only["goal"]["goal_id"], only["goal"]["result"]) == ("ttft-p95", "not known")
    assert main_goal.words(only["goal"]) == "a linked goal, not missed (its result is not known)"


def test_a_goal_with_no_target_is_never_shown_as_missed(ws):
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    for g in doc["pools"]["oak"]["goals"]:
        if g["id"] == "errors":
            del g["target"]
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    _results(ws, DAY, errors="missed")
    c = _get(ws, _case(ws, "oak-a", _flag("sig-goal", "goal", goal="errors")))
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    assert c["goal"]["goal_id"] == "errors" and c["goal"]["result"] == "not known"
    assert c["goal"]["step"] == "not-missed"


# --------------------------------------------------------------------------- #
# The owner's choice, the lock, events
# --------------------------------------------------------------------------- #


def test_the_owners_choice_wins_and_auto_hands_it_back(ws):
    _results(ws, DAY, errors="missed")
    cid = _case(ws, "oak-a", _flag("sig-goal", "goal", goal="errors"))
    assert main_goal.refresh_open(ws, at=AT)
    assert _get(ws, cid)["goal"]["goal_id"] == "errors"
    edit.name_goal(ws, cid, "tpot-p50", reason="decode is what hurts", at=AT, **OWNER)
    main_goal.refresh_open(ws, at=AT)
    c = _get(ws, cid)
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("tpot-p50", "owner")
    ev = _events(ws, cid)[-1]
    assert ev["kind"] == "goal-named" and ev["detail"]["was"] == "errors"
    edit.name_goal(ws, cid, None, auto=True, reason="let the order choose", at=AT, **OWNER)
    c = _get(ws, cid)
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("errors", "missed")
    assert _events(ws, cid)[-1]["detail"]["auto"] is True
    with pytest.raises(edit.EditError, match="not both"):
        edit.name_goal(ws, cid, "errors", auto=True, reason="r", at=AT, **OWNER)


def test_a_goal_named_before_goals_lived_on_flags_stays_as_if_chosen(ws):
    _results(ws, DAY, errors="missed")
    cid = _case(ws, "oak-a", _flag("sig-goal", "goal", goal="errors"),
                goal={"goal_id": "ttft-p95", "priority": 2, "why": None})
    assert main_goal.refresh_open(ws, at=AT) == []
    c = _get(ws, cid)
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("ttft-p95", "owner")
    assert main_goal.words(c["goal"]) == "named when the finding opened"


def test_a_change_of_main_goal_writes_one_event_and_no_change_writes_none(ws):
    cid = _case(ws, "oak-a", _flag("sig-lat", "rule_pack", **LAT))
    lines = main_goal.refresh_open(ws, at=AT)
    assert lines == [f"{cid}: main goal none -> ttft-p95: a linked goal, not missed (its "
                     "result is not known)"]
    [ev] = [e for e in _events(ws, cid) if e["kind"] == main_goal.CHANGED]
    assert ev["detail"] == {"from": None, "to": "ttft-p95", "step": "not-missed",
                            "what": "the tick"}
    before = (store.case_dir(ws, cid) / "case.json").read_text()
    assert main_goal.refresh_open(ws, at=AT) == []
    assert (store.case_dir(ws, cid) / "case.json").read_text() == before
    assert len([e for e in _events(ws, cid) if e["kind"] == main_goal.CHANGED]) == 1
    _results(ws, "2026-11-15", **{"tpot-p50": "missed"})
    c = _get(ws, cid)
    store.add_signal(c, _flag("sig-lat", "rule_pack", day="2026-11-15", **LAT))
    store.LocalWorkQueue(ws).save(c)
    main_goal.refresh_open(ws, at="2026-11-24T10:00:00Z")
    changes = [e["detail"] for e in _events(ws, cid) if e["kind"] == main_goal.CHANGED]
    assert changes[-1] == {"from": "ttft-p95", "to": "tpot-p50", "step": "missed",
                           "what": "the tick"}


def _lock(ws, cid, goal_id):
    c = _get(ws, cid)
    c["plan"] = {"approved": {"who": "Avery", "at": AT}, "goal_id": goal_id}
    c["stage"] = "run"
    store.LocalWorkQueue(ws).save(c)


def test_a_new_flag_does_not_move_a_locked_goal(ws):
    cid = _case(ws, "oak-a", _flag("sig-lat", "rule_pack", **LAT))
    main_goal.refresh_open(ws, at=AT)
    _lock(ws, cid, "ttft-p95")
    _results(ws, "2026-11-15", errors="missed")
    c = _get(ws, cid)
    store.add_signal(c, _flag("sig-goal", "goal", day="2026-11-15", goal="errors"))
    store.LocalWorkQueue(ws).save(c)
    assert main_goal.refresh_open(ws, at=AT) == []
    c = _get(ws, cid)
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("ttft-p95", "locked")
    assert "errors" in c["goal"]["linked"]
    with pytest.raises(edit.EditError, match="locked to ttft-p95; send the plan back first"):
        edit.name_goal(ws, cid, "errors", reason="r", at=AT, **OWNER)
    # Sent back: the lock ends, and the missed goal is the main goal.
    c["plan"]["approved"] = None
    store.LocalWorkQueue(ws).save(c)
    main_goal.refresh_open(ws, at=AT)
    assert _get(ws, cid)["goal"]["goal_id"] == "errors"


def test_case_goal_changes_a_goal_already_named(ws):
    cid = _case(ws, "oak-a", _flag("sig-goal", "goal", goal="errors"))
    edit.name_goal(ws, cid, "errors", reason="r", at=AT, **OWNER)
    edit.name_goal(ws, cid, "ttft-p95", reason="TTFT is the one", at=AT, **OWNER)
    c = _get(ws, cid)
    assert c["goal"]["goal_id"] == "ttft-p95" and c["goal"]["chosen"]["reason"] == \
        "TTFT is the one"
    grouping = (store.case_dir(ws, cid) / store.GROUPING_FILE).read_text()
    assert "in place of `errors`" in grouping


# --------------------------------------------------------------------------- #
# Merge, split, grouping
# --------------------------------------------------------------------------- #


def test_a_merge_and_a_split_keep_the_agents_links(ws):
    link = main_goal.agent_link("tpot-p50", who="test agent", why="decode stalls", at=AT)
    peer = dict(_flag("sig-peer", "peer_group", finding="f", metric="m", group="g"),
                goals=[link])
    a = _case(ws, "oak-a", _flag("sig-shape", "shape", dimension="d", part="p"))
    b = _case(ws, "oak-b", peer)
    assert _get(ws, b)["signals"][0]["goals"] == [link]
    edit.merge(ws, a, b, reason="one cause", at=AT, **OWNER)
    keep = _get(ws, a)
    moved = next(s for s in keep["signals"] if s["fingerprint"] == "sig-peer")
    assert moved["goals"] == [link]
    assert keep["goal"]["goal_id"] == "tpot-p50"
    kinds = [e["kind"] for e in _events(ws, a)]
    assert kinds[-2:] == ["goal-changed", "merged"]
    new = edit.split(ws, a, ["sig-peer"], cause_label="decode-stall", title="Decode stall",
                     reason="two causes", at=AT, **OWNER)
    assert new["signals"][0]["goals"] == [link] and new["goal"]["goal_id"] == "tpot-p50"
    kept = _get(ws, a)
    assert kept["goal"]["goal_id"] is None
    assert [e["detail"]["to"] for e in _events(ws, a) if e["kind"] == "goal-changed"][-1] \
        is None


def test_add_signal_carries_only_the_agents_links():
    case = {"signals": []}
    link = main_goal.agent_link("errors", who="test agent", why="w", at=AT)
    worked = {"goal_id": "ttft-p95", "from": "rule", "why": "from the rule r"}
    assert store.add_signal(case, dict(_flag("sig-x", "peer_group"), goals=[worked, link]))
    assert case["signals"][0]["goals"] == [link]
    # The same day again, with a new agent link: the link is added.
    other = main_goal.agent_link("tpot-p50", who="test agent", why="w", at=AT)
    assert store.add_signal(case, dict(_flag("sig-x", "peer_group"), goals=[other]))
    assert [x["goal_id"] for x in case["signals"][0]["goals"]] == ["errors", "tpot-p50"]
    assert not store.add_signal(case, dict(_flag("sig-x", "peer_group"), goals=[other]))


def test_the_grouping_keeps_the_agents_goal_on_the_flags(ws):
    from ascender.cases import group
    fk.write_day(ws, DAY, rules={"oak": [("kv-utilization-cv", "warn")]})
    from ascender import tick
    tick.run(ws, snapshots=[DAY], group_mode="agent", at=AT, out=lambda s: None)
    pending = group.read_pending(ws)
    res = group.apply(ws, {"schema": "grouping/1", "grouped_by": "test agent", "groups": [{
        "pool": "oak", "title": "KV spread", "cause_label": "kv-spread", "goal": "tpot-p50",
        "signals": sorted(pending), "reason": "uneven KV use slows decode"}]}, at=AT)
    [cid] = res["opened"]
    c = _get(ws, cid)
    # kv-utilization-cv serves cost: the rule links waste, and the agent's
    # goal is kept beside it.
    assert [(x["goal_id"], x["from"]) for x in c["signals"][0]["goals"]] == [
        ("waste", "rule"), ("tpot-p50", "agent")]
    assert c["signals"][0]["goals"][1]["who"] == "test agent"
    # tpot-p50 is not known to be missed, so step 4 (waste) comes first.
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("waste", "waste")
    assert "tpot-p50" in c["goal"]["linked"]
    assert _events(ws, cid)[0]["detail"]["goal"] == "waste"


# --------------------------------------------------------------------------- #
# Read-only commands, and the plan's goal
# --------------------------------------------------------------------------- #


def test_a_read_only_command_writes_no_case_file(ws, capsys):
    from ascender import guide
    from ascender.cli import main
    cid = _case(ws, "oak-a", _flag("sig-queue", "rule_pack", **QUEUE))
    path = store.case_dir(ws, cid) / "case.json"
    before = path.read_text()
    assert main(["cases", "--workspace", str(ws)]) == 0
    assert main(["case", "show", cid, "--workspace", str(ws)]) == 0
    guide.build_map(ws)
    capsys.readouterr()
    assert path.read_text() == before and _events(ws, cid) == []
    assert "goals" not in json.loads(before)["signals"][0]


def test_a_plan_drafted_for_another_goal_is_refused_and_drafted_again(world):
    w = world
    res = planned(w)
    c = store.LocalWorkQueue(w.ws).get(w.case_id)
    assert c["plan"]["goal_id"] == "ttft-p95" and c["stage"] == "plan-review"
    # The tick moved the main goal while the plan waited for its go.
    c["goal"] = {"goal_id": "errors", "priority": 1, "why": None, "step": "missed"}
    store.LocalWorkQueue(w.ws).save(c)
    code = w.item(res["item_id"])["short_code"]
    with pytest.raises(stages.StageError, match="drafted for goal ttft-p95.*now errors"):
        stages.review_plan(w.ws, w.case_id, "approve", source="inbox", who="Avery",
                           item=res["item_id"], quote=f"go {code}", tools=w.tools())
    c = store.LocalWorkQueue(w.ws).get(w.case_id)
    assert c["stage"] == "plan" and c["plan"]["approved"] is None
    assert inbox.status(w.ws, {"item_id": res["item_id"]}) == "handled"
    with pytest.raises(stages.StageError, match="drafted for goal ttft-p95.*draft it again"):
        stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    w.write_plan(extra="# drafted again for the errors goal")
    again = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert again["state"] == "drafted"
    assert store.LocalWorkQueue(w.ws).get(w.case_id)["plan"]["goal_id"] == "errors"
    w.answer(again["item_id"], item=again["item_id"], choice="go",
             code=w.item(again["item_id"])["short_code"], who="Avery")
    lines = []
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lines.append)
    c = store.LocalWorkQueue(w.ws).get(w.case_id)
    assert c["stage"] == "run" and c["plan"]["approved"]["who"] == "Avery", (out, lines)


def test_the_page_says_why_each_goal_is_there(ws):
    from ascender import guide
    cid = _case(ws, "oak-a", _flag("sig-lat", "rule_pack", **LAT))
    main_goal.refresh_open(ws, at=AT)
    [f] = [x for x in guide.build_map(ws)["findings"] if x["case_id"] == cid]
    text = f["found"]["text"]
    assert "Main goal: a linked goal, not missed (its result is not known)." in text
    assert ("Goals its flags link: tpot-p50 (from the rule e2e-latency-under-10s-fraction, "
            "which serves latency); ttft-p95 (from the rule e2e-latency-under-10s-fraction, "
            "which serves latency).") in text


# --------------------------------------------------------------------------- #
# The waste goal (#491)
# --------------------------------------------------------------------------- #


def _waste_day(ws, day, pool="oak", result="measured"):
    """A made-up verdict/waste.json with one pool's row."""
    p = ws / "snapshots" / day / "verdict" / "waste.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": "waste/1", "snapshot_id": day, "pools": {pool: {
        "waste": "on", "id": "waste", "result": result, "value_text": "HL-1 2 servers"}}}))


def _set_waste(ws, waste):
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    if waste is None:
        doc["pools"]["oak"].pop("waste", None)
    else:
        doc["pools"]["oak"]["waste"] = waste
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))


def test_a_finding_on_cost_and_latency_aims_at_waste_unless_latency_is_missed(ws):
    _waste_day(ws, DAY)
    _results(ws, DAY, **{"ttft-p95": "met", "tpot-p50": "met"})
    c = _get(ws, _case(ws, "oak-a", _flag("sig-queue", "rule_pack", **QUEUE)))
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    g = c["goal"]
    # Always the lowest priority: one more than the pool's lowest goal.
    prios = store.goal_priorities(ws)["oak"]
    assert (g["goal_id"], g["step"], g["result"], g["priority"]) == (
        "waste", "waste", "measured", prios["waste"])
    assert g["priority"] > max(p for k, p in prios.items() if k != "waste")
    assert g["linked"]["waste"] == ["from the rule queue-size-cv, which serves cost"]
    assert main_goal.words(g) == "the pool's waste goal, linked (no linked goal was missed)"
    _results(ws, DAY, **{"ttft-p95": "missed", "tpot-p50": "met"})
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("ttft-p95", "missed")


def test_a_cache_rule_links_waste_never_a_limit(ws):
    c = _get(ws, _case(ws, "oak-a", _flag("sig-kv", "rule_pack", **KV)))
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    assert [x["goal_id"] for x in c["signals"][0]["goals"]] == ["waste"]
    # No verdict/waste.json that day: never met or missed, and not "not checked".
    assert (c["goal"]["goal_id"], c["goal"]["result"]) == ("waste", "not known")


ROOM = dict(role="decode", pool="oak", cluster="madeup")   # a role with room (#492)


def test_a_room_flag_links_the_waste_goal(ws):
    flag = dict(_flag("sig-room", "room", **ROOM), level="open")
    c = _get(ws, _case(ws, "oak-a", flag))
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    assert c["signals"][0]["goals"] == [
        {"goal_id": "waste", "from": "key",
         "why": "the flag is about a server to spare, which is waste"}]
    assert (c["goal"]["goal_id"], c["goal"]["step"]) == ("waste", "waste")
    # A missed service goal linked by another flag still comes first.
    both = _get(ws, _case(ws, "oak-b", dict(flag, fingerprint="sig-room-b"),
                          _flag("sig-queue", "rule_pack", **QUEUE)))
    _results(ws, DAY, **{"ttft-p95": "missed"})
    main_goal.refresh(both, main_goal.Context(ws), what="test")
    assert (both["goal"]["goal_id"], both["goal"]["step"]) == ("ttft-p95", "missed")


@pytest.mark.parametrize("waste", [None, {"state": "off", "by": "Avery", "at": "2026-11-20"}])
def test_a_room_flag_links_nothing_unless_waste_is_on(ws, waste):
    _set_waste(ws, waste)
    c = _get(ws, _case(ws, "oak-a", dict(_flag("sig-room", "room", **ROOM), level="open")))
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    assert c["signals"][0]["goals"] == [] and c["goal"]["goal_id"] is None


@pytest.mark.parametrize("state", ["on", True])
def test_turning_waste_on_links_an_open_finding(ws, state):
    _set_waste(ws, None)
    cid = _case(ws, "oak-a", _flag("sig-kv", "rule_pack", **KV))
    assert main_goal.refresh_open(ws, at=AT) == []
    c = _get(ws, cid)
    assert c["signals"][0]["goals"] == [] and c["goal"]["goal_id"] is None
    _set_waste(ws, {"state": state, "by": "Avery", "at": "2026-11-20"})
    [line] = main_goal.refresh_open(ws, at=AT)
    assert line.startswith(f"{cid}: main goal none -> waste")
    assert _get(ws, cid)["goal"]["goal_id"] == "waste"


def test_waste_off_links_no_waste_goal(ws):
    _set_waste(ws, {"state": "off", "by": "Avery", "at": "2026-11-20"})
    c = _get(ws, _case(ws, "oak-a", _flag("sig-queue", "rule_pack", **QUEUE)))
    main_goal.refresh(c, main_goal.Context(ws), what="test")
    assert "waste" not in c["goal"]["linked"] and c["goal"]["goal_id"] == "ttft-p95"
    # An agent's link to waste, left from when it was on, is not picked.
    link = main_goal.agent_link("waste", who="test agent", why="w", at=AT)
    peer = dict(_flag("sig-peer", "peer_group", finding="f", metric="m", group="g"),
                goals=[link])
    only = _get(ws, _case(ws, "oak-b", peer))
    main_goal.refresh(only, main_goal.Context(ws), what="test")
    assert only["goal"]["goal_id"] is None
