"""Phase 7: the rung 3 hand-off, with groundwork's real scripts (G6, G3).

Made-up data in a scratch folder only: cluster c1, pool p1 in namespace ns1
(phase4_fakes), a made-up sim2real results folder. Nothing contacts a
registry, a cluster, Prometheus or GitHub, and nothing runs sim2real. The
answer files these tests write stand in for the owner (A3).

Covers the plan's "Done when":

- a code-change case is refused (at Plan, and a changed checkout at the
  hand-off), and so is weak evidence (groundwork's G6 check);
- a plan's go does not approve rung 3, and a rung 3 go is used once;
- unattended: a rung 3 go is refused from chat and from the inbox alike
  (rung 3 needs someone present); the inbox go is left answered and
  unused, and an attended run accepts it later. groundwork refuses it
  too, on its own;
- a made-up results folder is imported, linked as a study, and fills
  `measured_gain.sim2real`;
- results naming the watched cluster, a namespace or a pool from
  cluster.yaml are refused;
- the case waits as `waiting-rung3`; the tick and the daily view show it and
  do nothing; nothing times out.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import yaml

from ascender import inbox, report, tick, unattended, view
from ascender.cases import apply as apply_mod, rung3, stages, staleness, store
from ascender.changes import stale
from ascender.investigation.runtime import goes
from ascender.seams import approvals as approvals_mod
from phase4_fakes import PLAN, world  # noqa: F401  (fixture)

OBJECTIVE = """status: draft
pools:
  p1:
    goals:
      - {id: ttft-p95, what: TTFT p95 under 5 s, metric: ttft, target: "< 5 s", priority: 1}
    changes_allowed: [config]
"""
ALG = "scorer-w1"
GAIN = {"goal": "ttft-p95", "change": "-10%"}


def good_case() -> dict:
    return {"kind": "config",
            "problem": {"measured": True, "summary": "TTFT p95 4.7 s on busy days",
                        "evidence": ["evidence/ttft.json"]},
            "setting": {"name": "prefix-cache-scorer weight",
                        "link": "the scorer sends most prefills to two pods",
                        "evidence": ["evidence/epp-config.txt"]},
            "goal": {"pool": "p1", "id": "ttft-p95", "predicted_gain": "TTFT p95 down about 15%"},
            "side_effects": ["TPOT p95 on decode pods", "error rate"],
            "cost": {"estimate": "one 8-GPU node for 3 hours", "amount": 24,
                     "unit": "GPU-hours"},
            "measure": {"metric": "ttft", "stat": "p95"},
            "algorithm": {"name": ALG, "image": "ghcr.io/example/epp@sha256:" + "a" * 64}}


def _case(w):
    return store.LocalWorkQueue(w.ws).get(w.case_id)


def _kinds(w):
    return [e["kind"] for e in store.LocalWorkQueue(w.ws).events(w.case_id)]


def _apply(w, **kw):
    return apply_mod.apply(w.ws, tools=w.tools(**kw), environ=w.environ(**kw), out=lambda s: None)


def planned(w, r3=None, gain=GAIN):
    """Open, plan at rung 3 with the case for it, approve the plan (inbox)."""
    (w.ws / "objective.yaml").write_text(OBJECTIVE)
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res
    sp = w.study()
    (sp / "evidence").mkdir(exist_ok=True)
    (sp / "evidence" / "ttft.json").write_text('{"ttft_p95": 4.7}')
    (sp / "evidence" / "epp-config.txt").write_text("weight: 3\n")
    extra = yaml.safe_dump({"rung3_case": r3 or good_case(),
                            **({"gain_check": gain} if gain else {})}, sort_keys=False)
    w.write_plan(rung=3, extra=extra.rstrip())
    res = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert _apply(w)["left"] == []
    assert _case(w)["stage"] == "run"
    s = sp / "sim2real"
    (s / "overlays").mkdir(parents=True, exist_ok=True)
    (s / "baseline.yaml").write_text("image: shipped\n")
    (s / "overlays" / f"{ALG}.yaml").write_text("scorer: {weight: 1}\n")
    return res


def handed_off(w, **kw):
    plan = planned(w, **kw)
    res = rung3.prepare(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "handed-off", res
    return plan, res


def approved(w):
    plan, res = handed_off(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    out = _apply(w)
    assert out["left"] == [], out
    return plan, res


def _trace(path: Path, ttfts: list[float], bad: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["request_id", "send_time_us", "first_chunk_time_us", "last_chunk_time_us",
                     "output_tokens", "status"])
        t = 1_000_000
        for i, ms in enumerate(ttfts):
            wr.writerow([i, t, t + int(ms * 1000), t + int(ms * 1000) + 50_000, 11, "ok"])
            t += 10_000
        for i in range(bad):
            wr.writerow([100 + i, t, t + 9_000_000, t + 9_100_000, 0, "error"])


def results(w, name="run-1", cluster_id="test-gpu-1") -> Path:
    """A made-up sim2real run folder: baseline TTFT 100..200 ms, the
    algorithm's 80..160 ms (and two failed requests, which do not count)."""
    run = w.tmp / "exp" / "workspace" / "runs" / name
    run.mkdir(parents=True)
    (run / "run_metadata.json").write_text(json.dumps(
        {"version": 1, "run_name": name, "cluster_id": cluster_id}))
    _trace(run / "results" / "baseline" / "wl1" / "trace_data.csv",
           [100 + 10 * i for i in range(11)])
    _trace(run / "results" / ALG / "wl1" / "trace_data.csv",
           [80 + 8 * i for i in range(11)], bad=2)
    return run


# --------------------------------------------------------------------------- #
# Refusals: code changes and weak evidence
# --------------------------------------------------------------------------- #


def test_a_code_change_case_is_refused_at_plan(world):
    w = world
    (w.ws / "objective.yaml").write_text(OBJECTIVE)
    stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())
    bad = dict(good_case(), kind="code")
    w.write_plan(rung=3, extra=yaml.safe_dump({"rung3_case": bad}).rstrip())
    with pytest.raises(stages.StageError, match=r"rung3_case.kind must be config.*rung 1 \(A16\)"):
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    no_cost = good_case()
    no_cost["cost"] = {"estimate": "some", "amount": 0, "unit": "GPU-hours"}
    w.write_plan(rung=3, extra=yaml.safe_dump({"rung3_case": no_cost}).rstrip())
    with pytest.raises(stages.StageError, match="the owner must see the cost"):
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())


def test_a_changed_checkout_is_a_code_change_and_stays_at_rung_1(world):
    w = world
    planned(w)
    co = w.ws / _case(w)["checkouts"][0]["path"]
    (co / "picker.go").write_text("package picker\n\nfunc Pick() int { return 3 }\n")
    with pytest.raises(stages.StageError, match=r"changes code.*rung 1 \(A16\)"):
        rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())
    c = _case(w)
    assert c["waiting"] is None and c["rung3"] is None
    assert not (w.study() / "sim2real" / "handoff.json").exists()


def test_failing_evidence_is_refused_by_groundworks_check(world):
    w = world
    r3 = good_case()
    r3["problem"]["evidence"] = ["evidence/missing.json"]
    planned(w, r3=r3)
    with pytest.raises(stages.StageError, match="not enough evidence for rung 3.*"
                                                "problem_measured"):
        rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())
    c = _case(w)
    assert c["waiting"] is None and c["rung3"] is None
    assert not (w.study() / "sim2real" / "handoff.json").exists()
    assert "rung3-handoff" not in _kinds(w)
    assert not [i for i in inbox.items(w.ws) if i.get("kind") == "rung3-approval"]


def test_a_goal_the_objective_does_not_allow_config_for_is_refused(world):
    w = world
    planned(w)
    (w.ws / "objective.yaml").write_text(OBJECTIVE.replace("[config]", "[code]"))
    with pytest.raises(stages.StageError, match="goal_matters"):
        rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())


# --------------------------------------------------------------------------- #
# The hand-off and the wait
# --------------------------------------------------------------------------- #


def test_the_handoff_waits_for_its_own_go_and_is_safe_to_run_twice(world):
    w = world
    _plan, res = handed_off(w)
    c = res["case"]
    assert c["waiting"] == "waiting-rung3" and c["stage"] == "run"
    r3 = c["rung3"]
    assert r3["cost"]["amount"] == 24 and r3["approved"] is None
    assert (w.ws / r3["handoff"]).is_file() and (w.ws / r3["handoff_md"]).is_file()
    case_json = json.loads((w.study() / "sim2real" / "rung3-case.json").read_text())
    assert case_json["kind"] == "config" and "measure" not in case_json
    it = w.item(res["item_id"])
    assert it["kind"] == "rung3-approval" and it["case_id"] == w.case_id
    text = Path(it["path"]).read_text()
    for words in ("Run this on a test cluster?", "24 GPU-hours", "evidence/ttft.json",
                  "you will set up the separate test cluster yourself",
                  "step register: needs its own go"):
        assert words in text, words
    again = rung3.prepare(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert again["state"] == "already" and again["item_id"] == res["item_id"]
    assert _kinds(w).count("rung3-handoff") == 1
    # Stage steps wait; nothing times out.
    with pytest.raises(stages.StageError, match="waits at rung 3.*rung 3 go"):
        stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools())
    with pytest.raises(stages.StageError, match="no go yet"):
        rung3.import_results(w.ws, w.case_id, results(w), who="Avery", source="chat",
                             tools=w.tools(), environ=w.environ())


def test_the_tick_and_the_view_show_the_wait_and_do_nothing(world):
    w = world
    _plan, res = handed_off(w)
    before = (store.case_dir(w.ws, w.case_id) / "case.json").read_bytes()
    lines = tick.rung3_lines(w.ws)
    assert any(res["item_id"] in l and "24 GPU-hours" in l for l in lines), lines
    assert "does nothing about them" in lines[-1]
    assert (store.case_dir(w.ws, w.case_id) / "case.json").read_bytes() == before
    text = view.build(w.ws, "2026-11-21")
    assert f"waits on the owner's rung 3 go, item {res['item_id']}" in text


# --------------------------------------------------------------------------- #
# The owner's rung 3 go
# --------------------------------------------------------------------------- #


def test_a_plan_go_does_not_approve_rung_3(world):
    w = world
    plan, res = handed_off(w)
    plan_code = w.item(plan["item_id"])["short_code"]
    assert plan_code != w.item(res["item_id"])["short_code"]
    with pytest.raises(approvals_mod.ApprovalError, match="refused"):
        rung3.approve(w.ws, w.case_id, source="chat", quote=f"go {plan_code}", who="Avery",
                      tools=w.tools(), environ=w.environ())
    # The plan's code written in the rung 3 item's answer is refused too.
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="go", code=plan_code, who="Avery")
    out = _apply(w)
    assert out["done"] == [] and len(out["left"]) == 1
    c = _case(w)
    assert c["rung3"]["approved"] is None and c["waiting"] == "waiting-rung3"
    assert [a["kind"] for a in c["approvals"]] == ["plan"]
    assert "rung3-approved" not in _kinds(w)


def test_a_rung3_go_is_recorded_and_used_once(world):
    w = world
    _plan, res = approved(w)
    iid = res["item_id"]
    c = _case(w)
    r3 = c["rung3"]
    a = r3["approved"]
    assert a["who"] == "Avery" and a["source"] == "inbox" and a["at"]
    assert a["cost_approved"] == {"estimate": "one 8-GPU node for 3 hours", "amount": 24,
                                  "unit": "GPU-hours"}
    assert a["test_cluster_by_owner"] is True and a["register_needs_its_own_go"] is True
    # The go is its row in the study's runtime database, used for this case.
    (row,) = [g for g in goes.list_used(w.study()) if g["kind"] == "rung3"]
    assert row["go_id"] == a["go_id"] and row["case_id"] == w.case_id
    assert (row["who"], row["source"], row["item_id"]) == ("Avery", "inbox", iid)
    assert not (w.study() / "reviews").exists()          # no review record any more
    assert [x["kind"] for x in c["approvals"]] == ["plan", "rung3"]
    assert c["waiting"] == "waiting-rung3"                   # now for the results
    res_item = w.item(r3["results_item"])
    assert res_item["kind"] == "rung3-results" and res_item["choices"] == ["ready", "abandon"]
    # Used once: the go-used event refuses the same go again...
    appr = approvals_mod.local(w.ws, w.tools())
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.check_go(c, w.study(), "rung3", w.study() / "sim2real" / "handoff.json", item=iid)
    # ...and the case refuses a second approval.
    code = w.item(iid)["short_code"]
    with pytest.raises(stages.StageError, match="already approved"):
        rung3.approve(w.ws, w.case_id, source="chat", quote=f"go {code}", who="Avery",
                      tools=w.tools(), environ=w.environ())
    assert _kinds(w).count("rung3-approved") == 1 and _kinds(w).count("go-used") == 2
    # The hand-off is frozen once approved.
    with pytest.raises(stages.StageError, match="frozen"):
        rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())
    lines = tick.rung3_lines(w.ws)
    assert any("waits for its rung 3 results" in l and r3["results_item"] in l for l in lines)


def _files(root: Path) -> dict[str, bytes]:
    return {str(f.relative_to(root)): f.read_bytes() for f in sorted(root.rglob("*"))
            if f.is_file()}


def test_unattended_a_rung3_go_is_refused_from_chat_and_the_inbox(world):
    """Owner decision 2026-11-24: rung 3 needs someone present. Unattended,
    the go is refused whether it was typed in chat or written in the inbox."""
    w = world
    _plan, res = handed_off(w)
    iid = res["item_id"]
    code = w.item(iid)["short_code"]
    with pytest.raises(unattended.Refused, match="Rung 3 needs someone present"):
        rung3.approve(w.ws, w.case_id, source="chat", quote=f"go {code}", who="Avery",
                      tools=w.tools(unattended=True), environ=w.environ(unattended=True))
    with pytest.raises(unattended.Refused, match="Rung 3 needs someone present"):
        rung3.approve(w.ws, w.case_id, source="inbox", item=iid,
                      tools=w.tools(unattended=True), environ=w.environ(unattended=True))
    assert _case(w)["rung3"]["approved"] is None


def test_unattended_inbox_apply_leaves_the_rung3_go_unused_for_an_attended_run(world):
    w = world
    _plan, res = handed_off(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    inbox_before, case_before = _files(inbox.inbox_dir(w.ws)), _case(w)
    events_before, study_before = _kinds(w), _files(w.study())
    for _ in range(2):                         # every unattended run leaves it
        out = _apply(w, unattended=True)
        assert out["done"] == [], out
        assert len(out["left"]) == 1 and out["left"][0].startswith(iid), out
        assert "Rung 3 needs someone present" in out["left"][0], out
    # Untouched and unused: the item is still answered, nothing in the inbox
    # or the study changed (no review record), no go-used or approval event.
    assert [it["state"] for it in inbox.walk(w.ws) if it["item_id"] == iid] == ["answered"]
    assert iid not in inbox.handled(w.ws)
    assert _files(inbox.inbox_dir(w.ws)) == inbox_before
    assert _files(w.study()) == study_before
    assert _kinds(w) == events_before
    assert not [e for e in approvals_mod.used_goes(w.ws)
                if (e.get("detail") or {}).get("use_key") == ["inbox", iid]]
    assert _case(w) == case_before
    # An attended run accepts the same go later.
    out = _apply(w)
    assert out["left"] == [], out
    a = _case(w)["rung3"]["approved"]
    assert a["source"] == "inbox" and a["who"] == "Avery" and a["item_id"] == iid
    assert iid in inbox.handled(w.ws)


def test_groundwork_refuses_an_unattended_rung3_go_on_its_own(world):
    """Under Ascender's own guard, groundwork's go-check refuses an unattended
    rung 3 go from the inbox too (its decision of 2026-11-24)."""
    w = world
    _plan, res = handed_off(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    c = _case(w)
    handoff = w.ws / c["rung3"]["handoff"]
    appr = approvals_mod.local(w.ws, w.tools(unattended=True), w.environ(unattended=True))
    with pytest.raises(approvals_mod.ApprovalError, match="Rung 3 needs someone present"):
        appr.check_go(c, w.study(), "rung3", handoff, item=iid)
    # Attended, the same go passes groundwork's check (and nothing was used).
    facts = approvals_mod.local(w.ws, w.tools(), w.environ()).check_go(
        c, w.study(), "rung3", handoff, item=iid)
    assert facts["ok"] is True and facts["kind"] == "rung3"


def test_unattended_the_owner_may_still_decline_in_the_inbox(world):
    """Only the go needs someone present; a `no` approves nothing."""
    w = world
    _plan, res = handed_off(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="no", who="Avery", note="not now")
    out = _apply(w, unattended=True)
    assert out["left"] == [], out
    assert _case(w)["rung3"]["ended"]["as"] == "rung3-declined"


def test_unattended_results_import_uses_the_go_given_attended(world):
    """Importing the results acts on a go already accepted in an attended
    session, so an unattended run may do it (groundwork re-checks the
    recorded go)."""
    w = world
    approved(w)
    run = results(w)
    iid = _case(w)["rung3"]["results_item"]
    w.answer(iid, choice="ready", value=str(run), who="Avery")
    out = _apply(w, unattended=True)
    assert out["left"] == [], out
    assert _case(w)["measured_gain"]["sim2real"]["change"] == pytest.approx(-39.0)


def test_a_chat_go_works_when_attended(world):
    w = world
    _plan, res = handed_off(w)
    code = w.item(res["item_id"])["short_code"]
    out = rung3.approve(w.ws, w.case_id, source="chat", quote=f"go {code}", who="Avery",
                        tools=w.tools(), environ=w.environ())
    a = out["case"]["rung3"]["approved"]
    assert a["source"] == "chat" and a["who"] == "Avery"
    assert res["item_id"] in inbox.handled(w.ws)            # the go item is spent


# --------------------------------------------------------------------------- #
# The results
# --------------------------------------------------------------------------- #


def test_the_results_are_imported_as_a_linked_study_and_fill_the_sim2real_gain(world):
    w = world
    approved(w)
    run = results(w)
    c = _case(w)
    iid = c["rung3"]["results_item"]
    w.answer(iid, choice="ready", value=str(run), who="Avery")
    out = _apply(w)
    assert out["left"] == [], out
    c = _case(w)
    assert c["waiting"] is None and c["stage"] == "run"
    g = c["measured_gain"]["sim2real"]
    assert (g["metric"], g["stat"], g["unit"]) == ("ttft", "p95", "ms")
    assert g["before"] == pytest.approx(195.0) and g["after"] == pytest.approx(156.0)
    assert g["change"] == pytest.approx(-39.0) and g["rel_change"] == pytest.approx(-0.2)
    assert g["requests"] == {"before": 11, "after": 11} and g["not_ok"]["after"] == 2
    assert g["arms"] == {"baseline": "baseline", "treatment": ALG}
    assert g["held"] is True and "predicted -10%" in g["held_why"]
    row = next(s for s in c["studies"] if s.get("role") == "sim2real")
    assert row["parent"] == c["rung3"]["study"] and row["slug"].endswith("-rung3")
    follow = w.ws / row["path"]
    assert json.loads((follow / "study.json").read_text())  # a real groundwork study
    rec = json.loads((follow / "sim2real-import.json").read_text())
    assert rec["ran_on"]["clusters"] == ["test-gpu-1"]
    assert rec["checked_against"]["pools"] == ["p1"]
    assert (w.ws / g["telemetry"] / "results" / ALG / "wl1" / "trace_data.csv").is_file()
    assert {"kind": "sim2real-study", "study": row["path"],
            "parent": c["rung3"]["study"]} in c["links"]["related"]
    # The case's own study is still the default one for later steps.
    assert stages.study_path(w.ws, c) == w.ws / c["rung3"]["study"]
    # The report pairs the predicted gain with the sim2real gain.
    m = report.build(w.ws)["metrics"]["sim2real"]
    assert m["status"] == "recorded" and m["pairs"][0]["case_id"] == w.case_id
    # Safe to run twice.
    before = (store.case_dir(w.ws, w.case_id) / "case.json").read_bytes()
    again = rung3.import_results(w.ws, w.case_id, run, who="Avery", source="chat",
                                 tools=w.tools(), environ=w.environ())
    assert again["state"] == "already"
    assert (store.case_dir(w.ws, w.case_id) / "case.json").read_bytes() == before
    assert _kinds(w).count("rung3-imported") == 1
    with pytest.raises(stages.StageError, match="imported"):
        rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())
    assert tick.rung3_lines(w.ws) == []


@pytest.mark.parametrize("where", ["cluster", "namespace", "pool"])
def test_results_naming_the_watched_cluster_a_namespace_or_a_pool_are_refused(world, where):
    w = world
    approved(w)
    run = results(w, cluster_id="c1" if where == "cluster" else "test-gpu-1")
    if where != "cluster":
        raw = run / "results" / ALG / "wl1" / "metrics" / "raw"
        raw.mkdir(parents=True)
        label = 'namespace="ns1"' if where == "namespace" else \
            'namespace="s2r-test",inference_pool="p1"'
        (raw / "pod_1_metrics.log").write_text(f"vllm:num_requests_running{{{label}}} 3\n")
    with pytest.raises(stages.StageError, match=f"the results are refused.*watched {where}"):
        rung3.import_results(w.ws, w.case_id, run, who="Avery", source="chat", tools=w.tools(),
                             environ=w.environ())
    c = _case(w)
    assert c["measured_gain"]["sim2real"] is None and c["waiting"] == "waiting-rung3"
    assert c["rung3"]["imported"] is None
    assert "rung3-imported" not in _kinds(w)


def test_the_watched_names_come_from_cluster_yaml(world):
    assert rung3.watched_names(world.ws) == {"clusters": ["c1"], "namespaces": ["ns1"],
                                             "pools": ["p1"]}


def test_a_side_with_no_ok_request_is_not_measured_never_zero(tmp_path):
    _trace(tmp_path / "results" / "baseline" / "wl" / "trace_data.csv", [100, 110])
    _trace(tmp_path / "results" / ALG / "wl" / "trace_data.csv", [], bad=3)
    g = rung3.measure(tmp_path, metric="ttft", stat="p95", treatment=ALG)
    assert g["change"] is None and g["after"] is None and "no ok request" in g["why"]
    g = rung3.measure(tmp_path / "nothing", metric="ttft", stat="p95", treatment=ALG)
    assert g["change"] is None and "no `baseline` arm" in g["why"]
    assert rung3.stat_of([], "p95") is None


# --------------------------------------------------------------------------- #
# The owner says no; staleness
# --------------------------------------------------------------------------- #


def test_the_owner_may_decline_and_the_same_handoff_is_not_asked_again(world):
    w = world
    _plan, res = handed_off(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="no", who="Avery", note="too costly this month")
    assert _apply(w)["left"] == []
    c = _case(w)
    assert c["waiting"] is None and c["rung3"]["ended"]["as"] == "rung3-declined"
    assert c["rung3"]["sim2real_not_measured"] == "too costly this month"
    assert c["measured_gain"]["sim2real"] is None
    with pytest.raises(stages.StageError, match="not asked again"):
        rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())
    assert "rung3-declined" in _kinds(w)


def test_after_the_go_the_owner_may_say_no_results_will_come(world):
    w = world
    approved(w)
    rung3.abandon(w.ws, w.case_id, who="Avery", source="chat", note="test cluster gone",
                  environ=w.environ())
    c = _case(w)
    assert c["waiting"] is None and c["rung3"]["ended"]["as"] == "rung3-abandoned"
    assert c["rung3"]["results_item"] in inbox.handled(w.ws)
    with pytest.raises(unattended.Refused):
        rung3.abandon(w.ws, w.case_id, who="Avery", source="chat",
                      environ=w.environ(unattended=True))


def test_a_stale_pause_keeps_the_rung3_wait(world):
    w = world
    handed_off(w)
    day = "2026-11-22"
    snap = w.ws / "snapshots" / day / "snapshot.json"
    snap.parent.mkdir(parents=True)
    snap.write_text('{"made": "up"}\n')
    entry = {"case_id": w.case_id, "pool_id": "p1", "cluster_id": "c1", "stage": "run",
             "changes": [{"fingerprint": "sig-x", "title": "made up", "why": "test"}],
             "item_id": inbox.item_id(day, stale.KIND, [w.case_id])}
    stale.pause(w.ws, entry, day=day, at="2026-11-22T08:00:00Z")
    assert _case(w)["waiting"] == "paused-stale"
    with pytest.raises(stages.StageError, match="paused"):
        rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())
    staleness.choose(w.ws, w.case_id, "keep-going", who="Avery", source="chat",
                     tools=w.tools(), environ=w.environ())
    assert _case(w)["waiting"] == "waiting-rung3"
    # A re-baseline sends the case back to Plan and ends the hand-off with it.
    day2 = "2026-11-23"
    snap2 = w.ws / "snapshots" / day2 / "snapshot.json"
    snap2.parent.mkdir(parents=True)
    snap2.write_text('{"made": "up again"}\n')
    stale.pause(w.ws, dict(entry, item_id=inbox.item_id(day2, stale.KIND, [w.case_id])),
                day=day2, at="2026-11-23T08:00:00Z")
    staleness.choose(w.ws, w.case_id, "re-baseline", who="Avery", source="chat",
                     tools=w.tools(), environ=w.environ())
    c = _case(w)
    assert c["stage"] == "plan" and c["waiting"] is None and c["rung3"] is None
    assert c["rung3_history"][-1]["ended"]["as"] == "rung3-abandoned"


def test_every_event_kind_written_is_official(world):
    w = world
    approved(w)
    run = results(w)
    rung3.import_results(w.ws, w.case_id, run, who="Avery", source="chat", tools=w.tools(),
                         environ=w.environ())
    kinds = set(_kinds(w))
    assert {"rung3-handoff", "rung3-approved", "rung3-imported", "go-used"} <= kinds
    assert kinds <= set(report.EVENT_KINDS), kinds - set(report.EVENT_KINDS)
