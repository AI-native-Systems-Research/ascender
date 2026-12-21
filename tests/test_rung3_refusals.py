"""The rung 3 hand-off's own checks, called directly (ascender/cases/rung3.py).

tests/test_phase7_rung3.py runs the whole hand-off with the investigation's
real scripts. This file pins the refusals and the gain sums that it does
not reach: each field check of a plan's rung3_case, each "not now" of
prepare, approve, abandon and import, and the edges of measuring the
sim2real gain from a results folder. Made-up data in a scratch folder only.
"""
from __future__ import annotations

import csv
import copy
from pathlib import Path

import pytest

from ascender.cases import rung3, store

ALG = "scorer-w1"


def good_case() -> dict:
    return {"kind": "config",
            "problem": {"measured": True, "summary": "TTFT p95 4.7 s on busy days",
                        "evidence": ["evidence/ttft.json"]},
            "setting": {"name": "scorer weight", "link": "sends prefills to two pods",
                        "evidence": ["evidence/epp-config.txt"]},
            "goal": {"pool": "p1", "id": "ttft-p95", "predicted_gain": "down about 15%"},
            "side_effects": ["TPOT p95"],
            "cost": {"estimate": "one node for 3 hours", "amount": 24, "unit": "GPU-hours"},
            "measure": {"metric": "ttft", "stat": "p95"},
            "algorithm": {"name": ALG, "image": "ghcr.io/example/epp@sha256:" + "a" * 64}}


# --------------------------------------------------------------------------- #
# check_case_fields and case_problems
# --------------------------------------------------------------------------- #


def test_good_case_has_no_problem():
    assert rung3.check_case_fields(good_case()) == []


def test_missing_case_names_every_field():
    errs = rung3.check_case_fields(None)
    assert len(errs) == 1 and "the plan needs rung3_case" in errs[0]


def _broken(path, value):
    r3 = good_case()
    *head, last = path
    d = r3
    for k in head:
        d = d[k]
    d[last] = value
    return rung3.check_case_fields(r3)


@pytest.mark.parametrize("path,value,words", [
    (("kind",), "code", "kind must be config"),
    (("problem", "measured"), "yes", "problem.measured must be true"),
    (("problem", "summary"), "  ", "problem.summary is needed"),
    (("problem", "evidence"), [], "problem.evidence must list files"),
    (("setting", "link"), None, "setting.link is needed"),
    (("setting", "evidence"), "evidence/x.txt", "setting.evidence must list files"),
    (("goal", "predicted_gain"), "", "goal.predicted_gain is needed"),
    (("side_effects",), ["TPOT p95", " "], "side_effects must name at least one"),
    (("cost", "amount"), 0, "cost needs estimate, amount"),
    (("cost", "amount"), True, "cost needs estimate, amount"),
    (("cost", "unit"), "", "cost needs estimate, amount"),
    (("measure", "stat"), "p42", "measure needs metric"),
    (("measure", "metric"), "itl", "measure needs metric"),
    (("algorithm", "name"), "baseline", "algorithm needs name"),
    (("algorithm", "name"), "bad name", "algorithm needs name"),
    (("algorithm", "image"), "ghcr.io/x epp", "algorithm needs name"),
])
def test_each_field_check(path, value, words):
    errs = _broken(path, value)
    assert len(errs) == 1 and words in errs[0], errs


def test_case_problems_stops_at_field_errors():
    assert rung3.case_problems({"pool_id": "p1"}, {"kind": "code"})[0].startswith("rung 3:")


def test_case_problems_refuses_another_pool():
    r3 = good_case()
    r3["goal"]["pool"] = "p2"
    assert rung3.case_problems({"pool_id": "p1"}, r3) == [
        "rung3_case.goal.pool is 'p2', not this finding's pool p1"]
    r3["goal"].pop("pool")
    assert rung3.case_problems({"pool_id": "p1"}, r3) == []


def test_evidence_check_needs_objective(tmp_path):
    errs, chk = rung3.evidence_problems(tmp_path, tmp_path / "study", good_case(), tools=None)
    assert chk == {} and "objective.yaml" in errs[0]
    assert not (tmp_path / "study" / rung3.CASE_FILE).exists()


# --------------------------------------------------------------------------- #
# Refusals before anything is written
# --------------------------------------------------------------------------- #


def base_case(**kw) -> dict:
    case = {"case_id": "c-1", "status": "open", "stage": "run", "waiting": None,
            "pool_id": "p1", "cluster_id": "c1", "rung": 3, "studies": [], "checkouts": [],
            "plan": {"approved": {"who": "Avery", "sha256": "x"}, "file": "plan.md",
                     "study": "studies/s1", "fields": {"rung3_case": good_case()}}}
    case.update(kw)
    return case


class FakeQueue:
    saved: list = []

    def __init__(self, case):
        self.case = case

    def get(self, case_id):
        return copy.deepcopy(self.case)

    def save(self, case):
        FakeQueue.saved.append(case)


@pytest.fixture
def queue(monkeypatch):
    holder = {}
    FakeQueue.saved = []
    monkeypatch.setattr(store, "LocalWorkQueue", lambda ws: FakeQueue(holder["case"]))

    def put(case):
        holder["case"] = case
    yield put
    assert FakeQueue.saved == []


def _refused(fn, *a, **kw):
    with pytest.raises(rung3.Rung3Error) as exc:
        fn(*a, **kw)
    return str(exc.value)


def test_done_case_is_refused(tmp_path, queue):
    queue(base_case(status="closed", closed={"as": "dropped"}))
    assert _refused(rung3.prepare, tmp_path, "c-1", by="agent") == "c-1 is done (dropped)"


@pytest.mark.parametrize("change,words", [
    ({"rung3": {"approved": {"who": "Avery", "at": "t1"}}, "waiting": rung3.WAITING},
     "was approved by Avery at t1; it is frozen"),
    ({"rung3": {"imported": {"at": "t2"}}}, "results were imported at t2"),
    ({"waiting": "waiting-other"}, "c-1 waits on waiting-other"),
    ({"stage": "plan"}, "c-1 is at plan, not run"),
    ({"rung": 1}, "approved plan is at rung 1, not 3"),
])
def test_prepare_not_now(tmp_path, queue, change, words):
    queue(base_case(**change))
    assert words in _refused(rung3.prepare, tmp_path, "c-1", by="agent")


def test_prepare_needs_an_approved_plan(tmp_path, queue):
    case = base_case()
    case["plan"]["approved"] = None
    queue(case)
    assert _refused(rung3.prepare, tmp_path, "c-1", by="agent") == "c-1's plan is not approved"


def test_prepare_refuses_a_bad_case(tmp_path, queue):
    case = base_case()
    case["plan"]["fields"]["rung3_case"]["kind"] = "code"
    queue(case)
    assert "kind must be config" in _refused(rung3.prepare, tmp_path, "c-1", by="agent")


def test_prepare_refuses_a_changed_plan(tmp_path, queue):
    (tmp_path / "plan.md").write_text("changed after the go\n")
    queue(base_case())
    assert "changed since the owner approved it" in _refused(
        rung3.prepare, tmp_path, "c-1", by="agent")


def test_not_waiting_at_rung3(tmp_path, queue):
    queue(base_case())
    words = _refused(rung3.abandon, tmp_path, "c-1", who="Avery", source="inbox")
    assert words.startswith("c-1 is not waiting at rung 3")


def waiting_case(**r3) -> dict:
    return base_case(waiting=rung3.WAITING, rung3={
        "study": "studies/s1", "handoff": "studies/s1/sim2real/handoff.json",
        "sha256": "a" * 64, "item_id": "item-1", **r3})


def test_approve_twice_is_refused(tmp_path, queue):
    queue(waiting_case(approved={"who": "Avery", "at": "t1"}))
    assert "already approved by Avery at t1" in _refused(
        rung3.approve, tmp_path, "c-1", source="inbox", environ={})


def test_approve_wrong_item_is_refused(tmp_path, queue):
    queue(waiting_case())
    assert _refused(rung3.approve, tmp_path, "c-1", source="inbox", item="item-2",
                    environ={}) == "item item-2 is not this hand-off's go item (item-1)"


def test_approve_changed_handoff_is_refused(tmp_path, queue):
    queue(waiting_case())
    assert "changed since its go card was made" in _refused(
        rung3.approve, tmp_path, "c-1", source="inbox", environ={})


def test_abandon_and_import_need_who(tmp_path, queue):
    queue(waiting_case())
    assert _refused(rung3.abandon, tmp_path, "c-1", who=" ", source="inbox") == \
        "say who chose (--who)"
    assert _refused(rung3.import_results, tmp_path, "c-1", tmp_path, who="",
                    source="inbox") == "say who said the results are ready (--who)"


def test_import_needs_the_go(tmp_path, queue):
    queue(waiting_case())
    assert "has no go yet (item item-1)" in _refused(
        rung3.import_results, tmp_path, "c-1", tmp_path, who="Avery", source="inbox")


def test_import_needs_a_results_folder(tmp_path, queue):
    queue(waiting_case(approved={"who": "Avery", "at": "t1"}))
    assert "is not a folder" in _refused(
        rung3.import_results, tmp_path, "c-1", tmp_path / "nope", who="Avery",
        source="inbox")


def test_import_twice_is_already(tmp_path, queue):
    queue(base_case(rung3={"imported": {"at": "t2"}}))
    out = rung3.import_results(tmp_path, "c-1", tmp_path, who="Avery", source="inbox")
    assert out["state"] == "already"


def test_study_row_and_checkout_must_exist(tmp_path):
    case = base_case(studies=[{"path": "studies/s1", "checkout": "co/s1"}])
    assert "has no study studies/s2" in _refused(rung3._study_row, case, "studies/s2")
    row = rung3._study_row(case, "studies/s1")
    assert "is not there" in _refused(rung3._code_unchanged, tmp_path, case, row)
    case["checkouts"] = [{"path": "co/s1", "commit": "abc", "removed": "t3"}]
    (tmp_path / "co" / "s1").mkdir(parents=True)
    assert "is not there" in _refused(rung3._code_unchanged, tmp_path, case, row)


def test_checkout_git_cannot_tell(tmp_path):
    case = base_case(checkouts=[{"path": "co/s1", "commit": "abc"}])
    (tmp_path / "co" / "s1").mkdir(parents=True)
    words = _refused(rung3._code_unchanged, tmp_path, case, {"checkout": "co/s1"})
    assert "git can't tell whether the code changed" in words


# --------------------------------------------------------------------------- #
# Measuring the gain
# --------------------------------------------------------------------------- #

FIELDS = ["send_time_us", "first_chunk_time_us", "last_chunk_time_us", "output_tokens",
          "status"]


def _trace(folder: Path, arm: str, workload: str, rows: list[tuple]) -> None:
    p = folder / "results" / arm / workload / "trace_data.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)


def test_values_skip_bad_rows_and_short_answers():
    rows = [{"send_time_us": "0", "first_chunk_time_us": "2000", "last_chunk_time_us": "6000",
             "output_tokens": "3"},
            {"send_time_us": "x", "first_chunk_time_us": "1", "last_chunk_time_us": "2"},
            {"send_time_us": "0", "first_chunk_time_us": "1000"},
            {"send_time_us": "0", "first_chunk_time_us": "1000", "last_chunk_time_us": "1000",
             "output_tokens": "1"}]
    assert rung3._values(rows, "ttft") == [2.0, 1.0]
    assert rung3._values(rows, "e2e") == [6.0, 1.0]
    assert rung3._values(rows, "tpot") == [2.0]


def test_stat_of():
    assert rung3.stat_of([], "p95") is None
    assert rung3.stat_of([1.0, 2.0, 6.0], "mean") == 3.0
    assert rung3.stat_of([4.0, 1.0, 2.0, 3.0], "p50") == 2.5


def test_read_arms_without_results(tmp_path):
    assert rung3.read_arms(tmp_path) == {}
    _trace(tmp_path, "baseline", "wl1", [(0, 1000, 2000, 2, "ok")])
    short = tmp_path / "results" / "baseline" / "trace_data.csv"
    short.write_text("send_time_us\n0\n")
    assert list(rung3.read_arms(tmp_path)) == ["baseline"]


def test_treatment_arm():
    assert rung3._treatment_arm({"baseline": {}, ALG: {}}, ALG) == ALG
    assert rung3._treatment_arm({"baseline": {}, "other": {}}, ALG) == "other"
    assert rung3._treatment_arm({"baseline": {}, "a": {}, "b": {}}, ALG) is None


def test_measure_needs_both_arms(tmp_path):
    _trace(tmp_path, "baseline", "wl1", [(0, 1000, 2000, 2, "ok")])
    out = rung3.measure(tmp_path, metric="ttft", stat="mean", treatment=ALG)
    assert out["change"] is None and out["arms"]["treatment"] is None
    assert out["why"] == "the results hold no `baseline` arm and one algorithm arm (found: baseline)"
    assert "found: none" in rung3.measure(tmp_path / "x", metric="ttft", stat="mean",
                                          treatment=ALG)["why"]


def test_measure_a_side_with_no_ok_request_is_not_zero(tmp_path):
    _trace(tmp_path, "baseline", "wl1", [(0, 1000, 2000, 2, "ok")])
    _trace(tmp_path, ALG, "wl1", [(0, 500, 900, 2, "error")])
    out = rung3.measure(tmp_path, metric="ttft", stat="mean", treatment=ALG)
    assert out["before"] == 1.0 and out["after"] is None and out["change"] is None
    assert out["not_ok"] == {"before": 0, "after": 1}
    assert out["why"] == f"the {ALG} arm has no ok request with a ttft value"


def test_measure_gain_per_workload(tmp_path):
    _trace(tmp_path, "baseline", "wl1", [(0, 2000, 3000, 2, "ok")])
    _trace(tmp_path, "baseline", "wl2", [(0, 4000, 5000, 2, " ok ")])
    _trace(tmp_path, ALG, "wl1", [(0, 1000, 3000, 2, "ok")])
    out = rung3.measure(tmp_path, metric="ttft", stat="mean", treatment=ALG)
    assert (out["before"], out["after"], out["change"]) == (3.0, 1.0, -2.0)
    assert out["rel_change"] == pytest.approx(-2 / 3)
    assert out["per_workload"] == {"wl1": {"before": 2.0, "after": 1.0}}
    assert out["why"] is None


def test_measure_zero_baseline_has_no_relative_change(tmp_path):
    _trace(tmp_path, "baseline", "wl1", [(0, 0, 0, 2, "ok")])
    _trace(tmp_path, ALG, "wl1", [(0, 1000, 2000, 2, "ok")])
    out = rung3.measure(tmp_path, metric="ttft", stat="mean", treatment=ALG)
    assert out["change"] == 1.0 and out["rel_change"] is None
