"""Onboarding a pool that is not the first one (decision Q25, step 3). Made-up data only.

A pool declared later has stored raw data only on the days recorded after
it was declared. Onboarding reads only those days: another pool's days say
nothing about it, so its metrics are never called absent from them. It
writes drafts only, and proposes the fit for the owner to approve.
Baselines stay drafts too (decision Q11: the owner holds them).
"""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import pool_state
from ascender.rules import baselines, discover, library, onboard
from detectors.core import facts, scope

import phase8_fakes as f8

OLD = f8.days(3)                              # recorded before birch was declared
NEW = f8.days(2, first="2026-10-04")          # recorded with birch
LIVE = {
    "vllm:kv_cache_usage_perc": {"maple": "gauge", "birch": "gauge"},
    "vllm:num_preemptions_total": {"maple": "zero", "birch": "zero"},
    "vllm:prefix_cache_hits_total": {"maple": "live", "birch": "live"},
    "vllm:e2e_request_latency_seconds_bucket": {"maple": "live", "birch": "live"},
    "vllm:e2e_request_latency_seconds_count": {"maple": "live", "birch": "live"},
    "llm_d_epp_request_total": {"maple": "live", "birch": "live"},
    "llm_d_epp_request_error_total": {"maple": "zero", "birch": "zero"},
    "DCGM_FI_DEV_GPU_UTIL": {"maple": "gauge"},          # birch's GPUs: not there
}


def _without(pool):
    return {m: {p: k for p, k in per.items() if p != pool} for m, per in LIVE.items()}


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    doc = yaml.safe_load((w / "cluster.yaml").read_text(encoding="utf-8"))
    doc["pools"].append({"id": "birch", "namespace": "birch-serving",
                         "inference_pool": "birch-pool"})
    doc["epps"].append({"name": "birch-epp", "pool": "birch", "role": "active"})
    (w / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    names = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
    for d in OLD:
        f8.write_day(w, d, _without("birch"), counted=names)
    monkeypatch.setitem(f8.NS, "birch", "birch-serving")
    monkeypatch.setitem(f8.EPP, "birch", "birch-epp")
    monkeypatch.setitem(f8.GUIDE, "birch", "birch-guide")
    for d in NEW:
        f8.write_day(w, d, LIVE, counted=names)
    return w


def test_only_the_days_that_recorded_the_pool_count(ws):
    assert discover.pool_days(ws, "birch-serving") == NEW
    assert discover.pool_days(ws, "maple-serving") == OLD + NEW
    c = scope.load_cluster(ws / "cluster.yaml")
    # read from a day that did not record it, a metric is not checked, never absent
    cen = discover.metric_census(ws, c, "birch", days=OLD[-1:], names=["vllm:kv_cache_usage_perc"],
                                 workers=1)
    assert cen["metrics"]["vllm:kv_cache_usage_perc"]["status"] == "not_checked"


def test_a_later_pool_is_onboarded_from_its_own_days_and_drafts_only(ws):
    assert pool_state.pool_state(ws, "birch").state == "onboarding"
    res = onboard.onboard(ws, "birch", workers=1)
    assert res.day == NEW[-1]
    data = json.loads(res.data.read_text(encoding="utf-8"))
    assert data["days"] == NEW
    st = {n: m["status"] for n, m in data["census"]["metrics"].items()}
    assert st["vllm:prefix_cache_hits_total"] == "live"
    assert st["DCGM_FI_DEV_GPU_UTIL"] == "absent"          # counted on birch's days, no row
    fit = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))["pools"]["birch"]["rules"]
    assert fit and all(e["state"] in facts.STATES for e in fit.values())
    facts.fitting_from_dict(yaml.safe_load(res.fitted.read_text(encoding="utf-8")), "birch")
    # drafts only: nothing in use is written, and the pool stays onboarding
    assert res.folder == ws / "rules" / "drafts" / f"onboard-birch-{NEW[-1]}"
    assert not facts.fitted_path(ws).exists()
    assert not (ws / "baselines" / "birch").exists()
    assert pool_state.pool_state(ws, "birch").state == "onboarding"
    report = res.report.read_text(encoding="utf-8")
    assert "## For you to approve" in report
    assert f"ascender rules adopt --pool birch --draft rules/drafts/onboard-birch-{NEW[-1]}" \
        in report
    assert "decision Q11" in report
    assert json.loads(res.data.read_text())["pool_state"]["state"] == "onboarding"
    assert f"`ascender rules adopt --pool birch --draft rules/drafts/onboard-birch-{NEW[-1]}`" \
        in res.fitted.read_text(encoding="utf-8")
    # the first pool's fit is not touched by onboarding another
    again = onboard.onboard(ws, "birch", workers=1)
    assert not again.changed


def test_a_pool_with_no_day_of_its_own_says_so(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    doc = yaml.safe_load((w / "cluster.yaml").read_text(encoding="utf-8"))
    doc["pools"].append({"id": "birch", "namespace": "birch-serving"})
    (w / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    f8.write_day(w, OLD[0], _without("birch"))
    with pytest.raises(onboard.OnboardError, match="birch-serving"):
        onboard.onboard(w, "birch", workers=1)


def test_baselines_for_a_later_pool_are_drafts_only(ws, tmp_path):
    rp = tmp_path / "replay-local.json"
    rp.write_text(json.dumps({"by_day": [
        {"day": d, "partial_7d": False,
         "rules": {"kv-utilization-cv": {"replay": {"verdict": "ok", "value": 0.1 + i / 10}}}}
        for i, d in enumerate(NEW)]}))
    doc = baselines.learn(ws, "birch", replay_file=rp)
    assert doc["rules"]["kv-utilization-cv"]["days_with_value"] == 2
    assert (ws / "baselines" / "birch" / "drafts" / "rule-pack.yaml").is_file()
    assert not (ws / "baselines" / "birch" / "rule-pack.yaml").exists()   # never activated
    assert doc["early"] == ["kv-utilization-cv"]                      # under a week: early
    assert pool_state.pool_state(ws, "birch").state == "onboarding"


# --------------------------------------------------------------------------- #
# An older EPP build (step 5)
# --------------------------------------------------------------------------- #


def test_an_older_epp_build_makes_the_rule_blind_with_the_reason(tmp_path, monkeypatch):
    from detectors.core import traffic as core_traffic
    w = tmp_path / "ws"
    f8.write_workspace(w)
    doc = yaml.safe_load((w / "cluster.yaml").read_text(encoding="utf-8"))
    doc["pools"].append({"id": "birch", "namespace": "birch-serving"})
    doc["epps"].append({"name": "birch-epp", "pool": "birch", "role": "active"})
    (w / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    monkeypatch.setitem(f8.NS, "birch", "birch-serving")
    monkeypatch.setitem(f8.EPP, "birch", "birch-epp")
    monkeypatch.setitem(f8.GUIDE, "birch", "birch-guide")
    lib = library.load()
    names = sorted({m for r in lib.rules.values() for m in r.needs + r.context})
    olds = sorted({lib.metrics[m].older_name for m in names if lib.metrics[m].older_name})
    app = {core_traffic.EPP_LABEL: "birch-epp"}
    metrics = dict(LIVE)
    metrics["llm_d_epp_flow_control_pool_saturation"] = {"maple": "gauge"}   # new name: maple only
    metrics["inference_extension_flow_control_pool_saturation"] = {
        "birch": [("gauge", app), ("gauge", app)]}                          # older build: birch
    for d in NEW:
        f8.write_day(w, d, metrics, counted=names + olds)
    res = onboard.onboard(w, "birch", workers=1)
    fit = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))["pools"]["birch"]["rules"]
    sat = fit["pool-saturation-present"]
    assert sat["state"] == "blind"
    assert "inference_extension_flow_control_pool_saturation" in sat["why"]
    assert "older EPP build" in sat["why"] and "never" not in sat["why"].split(".")[0]
    data = json.loads(res.data.read_text(encoding="utf-8"))
    assert data["older_names"]["inference_extension_flow_control_pool_saturation"]["status"] \
        == "live"
    assert any("older EPP build" in x for x in res.needs_a_look)
    # a metric neither name reports stays as the library says (missing is never zero)
    assert fit["latency-predictor-absent"]["state"] == "on"
    # a pool on a current build gets no older-name part at all
    maple = onboard.onboard(w, "maple", workers=1)
    assert "older_names" not in json.loads(maple.data.read_text(encoding="utf-8"))
    mfit = yaml.safe_load(maple.fitted.read_text(encoding="utf-8"))["pools"]["maple"]["rules"]
    assert mfit["pool-saturation-present"]["state"] == "on"


# --------------------------------------------------------------------------- #
# The cost model (step 6)
# --------------------------------------------------------------------------- #


def test_the_cost_draft_works_out_what_it_can_and_asks_for_the_rest(ws, capsys):
    from ascender import cli
    from ascender.rules import costdraft
    rows = {"traffic": [({"namespace": "birch-serving"}, 86400.0)],
            "servers": [({"namespace": "birch-serving"}, 2)],
            "epp_pools_fallback": [({"namespace": "birch-serving", "name": "birch-pool",
                                     "job": "birch-serving/birch-epp", "pod": "birch-epp-a-1"},
                                    2)]}
    snap = ws / "snapshots" / NEW[-1]
    f8.write_cluster_replies(snap, NEW[-1], {**f8.default_cluster_rows(), **rows})
    doc = costdraft.draft(ws, "birch")
    text = (ws / "rules" / "drafts" / f"onboard-birch-{NEW[-1]}" / "cost-model.yaml").read_text()
    cm = yaml.safe_load(text)
    assert cm["cluster"] == "birch-serving"
    assert cm["traffic"]["requests_per_second"] == 1.0
    assert cm["fleet"]["servers"] == 2 and cm["fleet"]["epp_pods"] == 1
    # nothing guessed: the price and the throughput are the owner's
    assert cm["cost"]["usd_per_gpu_hour"] is None
    assert cm["throughput"]["prefill_tokens_per_gpu_second"] is None
    assert cm["fleet"]["gpu_model"] is None            # birch's GPUs are not in its raw data
    assert cm["output"]["default_mode"] == "tokens_only"
    assert any(x.startswith("cost.usd_per_gpu_hour") for x in doc["owner"])
    assert any("pinned_config" in x for x in doc["owner"])
    # every key headroom reads is in the draft (filled, or null for the owner)
    for key in ("fleet.gpu_model", "fleet.gpus_per_pod", "throughput.prefill_tokens_per_gpu_second",
                "throughput.decode_tokens_per_gpu_second", "cost.usd_per_gpu_hour",
                "prefix_placement.filtered_inflation_haircut",
                "prefill_kv_imbalance.saturation_gate_max_util",
                "prefill_kv_imbalance.pool_saturation_gate_max",
                "request_waste.wasted_prefill_fraction", "nixl_expiry.reprefills_per_expiry",
                "pinned_config.values.engine_ttl.value", "windows.lookback_hours",
                "output.default_mode"):
        node = cm
        for part in key.split("."):
            assert part in node, key
            node = node[part]
    # a draft is not in use, and the pool stays onboarding
    assert not (ws / "cost-models" / "birch.yaml").exists()
    assert pool_state.pool_state(ws, "birch").state == "onboarding"
    assert costdraft.draft(ws, "birch")["path"] == doc["path"]          # safe to run twice
    assert cli.main(["rules", "cost-draft", "--workspace", str(ws), "--pool", "birch"]) == 0
    assert "you supply: cost.usd_per_gpu_hour" in capsys.readouterr().out


def test_a_cost_model_from_the_draft_with_only_the_required_values_passes_headroom_dry_run(
        ws, tmp_path, capsys):
    """Issue #10. A pool with no DCGM data (birch's GPUs are not in its raw
    data): the cost draft, put in use by `bootstrap cost` with no value
    given, leaves the price, the GPUs per pod and the rest empty. Headroom's
    own settings are drafted, so its dry run, part of every day's list,
    passes; it once stopped on `int(None)`. (A real run on such a file:
    tests/test_cost_draft_headroom_run.py, issue #19.)"""
    from ascender.bootstrap import cost
    from ascender.rules import costdraft
    from detectors.headroom import headroom
    from detectors.headroom.config import TOOL_SETTINGS, CostModel, setting_problems
    rows = {"servers": [({"namespace": "birch-serving"}, 2)],
            "epp_pools_fallback": [({"namespace": "birch-serving", "name": "birch-pool",
                                     "job": "birch-serving/birch-epp", "pod": "birch-epp-a-1"},
                                    2)]}
    f8.write_cluster_replies(ws / "snapshots" / NEW[-1], NEW[-1],
                             {**f8.default_cluster_rows(), **rows})
    doc = costdraft.draft(ws, "birch")
    assert not any(x.startswith("windows") for x in doc["owner"])
    p = cost.plan(ws, "birch")
    assert p["settings_wrong"] == {} and "fleet.gpus_per_pod" in p["empty"]
    res = cost.write(ws, "birch", digest=p["code"], who="Robin", quote=f"yes {p['code']}",
                     environ={})
    assert res["state"] == "written"
    cm = CostModel.load(facts.cost_model_path(ws, "birch"))
    assert setting_problems(cm.data) == {}
    assert {k: cm.setting(k) for k in TOOL_SETTINGS} == TOOL_SETTINGS
    assert cm.const("fleet.gpus_per_pod") is None and cm.const("cost.usd_per_gpu_hour") is None
    capsys.readouterr()
    state = tmp_path / "headroom-state"
    state.mkdir()
    (state / "headroom_state.db").touch()     # as the recorder's dry runs have it
    code = headroom.main(["--state", str(state), "run", "--dry-run",
                          "--cluster", str(ws / "cluster.yaml"), "--pool", "birch"])
    out = capsys.readouterr()
    assert code == 0, out.err
    assert out.out.strip() and "no rows were written" in out.err
