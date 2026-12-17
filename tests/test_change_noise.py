"""The change check leaves out changes no finding can depend on (issue #185):
a configmap no workload uses (Kubernetes' own `kube-root-ca.crt` and the
like), and a version recorded for the first time (a new pool, or a day the
capture missed). Real changes still pause findings."""
from __future__ import annotations

import copy
import json

import pytest

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import unattended
from ascender.changes import diff, run

AT = "2026-11-23T10:00:00Z"
D1, D2, D3 = "2026-11-21", "2026-11-22", "2026-11-23"
GOAL = {"source": "goal", "goal": "errors"}
DECODE = {"source": "rule_pack", "rule": "decode-queue", "component": "decode"}
ROOT_CA = "kube-root-ca.crt"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _run(ws):
    out: list[str] = []
    assert run.run(ws, at=AT, out=out.append) == 0
    return out


def _day(ws, day):
    return json.loads(run.path_for(ws, day).read_text())


def _open(ws, cid, pool, signals=(GOAL,)):
    f5.closed_case(ws, cid, pool=pool, signals=list(signals), last_seen=D1, status="open")


def _paused(ws, day):
    return [p["case_id"] for p in _day(ws, day)["stale"]]


# --------------------------------------------------------------------------- #
# Configmaps
# --------------------------------------------------------------------------- #


def _long_text(tag: str) -> str:
    """Made-up text long enough that its diff is cut short (not a certificate)."""
    return "\n".join(f"line {i:03d} {tag}" for i in range(60)) + "\n"


def _with_root_ca(cfg, tag):
    out = copy.deepcopy(cfg)
    for ns in out:
        out[ns].setdefault("configmaps", []).append(
            f5.configmap(ROOT_CA, {"ca.crt": _long_text(tag)}))
    return out


def test_a_configmap_no_workload_uses_pauses_no_finding(ws):
    cfg = f5.base_config()
    f5.write_snapshot(ws, D1, config=_with_root_ca(cfg, "old"), versions_doc=f5.versions())
    f5.write_snapshot(ws, D2, config=_with_root_ca(cfg, "new"), versions_doc=f5.versions())
    for p in fk.POOLS:
        _open(ws, f"{p}-goal-open", p)
    f5.closed_case(ws, "pine-goal-done", pool="pine", signals=[GOAL], last_seen=D1)
    lines = _run(ws)
    doc = _day(ws, D2)
    changed = [c for c in doc["config"]["changes"] if c["name"] == ROOT_CA]
    # still listed, once per namespace, each marked as used by nothing
    assert sorted(c["namespace"] for c in changed) == sorted({fk.NS[p] for p in fk.POOLS})
    assert all(c["no_user"] and c["used_by"] == [] for c in changed)
    assert all(c["fields"][0]["lines_left_out"] > 0 for c in changed)
    # but it makes no signal, so nothing is paused, re-checked or noted
    assert doc["signals"] == []
    assert doc["stale"] == [] and doc["rechecks"] == [] and doc["inbox"] == []
    assert not (doc["watch"] or {}).get("seen")
    assert any("no workload uses" in l and ROOT_CA in l for l in lines)
    assert not any(l.startswith("  config changes:") for l in lines)


def test_a_configmap_a_pools_workload_mounts_still_pauses_its_findings(ws):
    cfg = f5.base_config()
    later = f5.changed(cfg, "pine-serving", "configmaps", "pine-epp-v1",
                       lambda o: o["data"].update({"routing.yaml": "plugins:\n- kv\n"}))
    f5.write_snapshot(ws, D1, config=cfg, versions_doc=f5.versions())
    f5.write_snapshot(ws, D2, config=later, versions_doc=f5.versions())
    _open(ws, "pine-goal-open", "pine")
    _open(ws, "oak-goal-open", "oak")
    _run(ws)
    doc = _day(ws, D2)
    [ch] = doc["config"]["changes"]
    assert ch["used_by"] == ["deployments/pine-epp-v1"] and "no_user" not in ch
    assert _paused(ws, D2) == ["pine-goal-open"]


def test_a_configmap_only_a_leader_template_mounts_is_used(ws):
    cfg = f5.base_config()
    for o in cfg["pine-serving"]["leaderworkersets"]:
        if o["metadata"]["name"] == "pine-abc123-decode":
            o["spec"]["leaderWorkerTemplate"]["leaderTemplate"] = {"spec": {
                "containers": [{"name": "vllm", "image": "example.invalid/vllm:1"}],
                "volumes": [{"name": "extra", "configMap": {"name": "pine-leader-cm"}}]}}
    cfg["pine-serving"]["configmaps"].append(f5.configmap("pine-leader-cm", {"a": "1"}))
    later = f5.changed(cfg, "pine-serving", "configmaps", "pine-leader-cm",
                       lambda o: o["data"].update({"a": "2"}))
    f5.write_snapshot(ws, D1, config=cfg, versions_doc=f5.versions())
    f5.write_snapshot(ws, D2, config=later, versions_doc=f5.versions())
    _open(ws, "pine-decode-open", "pine", signals=[DECODE])
    _run(ws)
    [ch] = _day(ws, D2)["config"]["changes"]
    assert (ch["component"], ch["used_by"]) == ("decode", ["leaderworkersets/pine-abc123-decode"])
    assert _paused(ws, D2) == ["pine-decode-open"]


# --------------------------------------------------------------------------- #
# Versions
# --------------------------------------------------------------------------- #


def _versions(vllm="sha256:aaa", *, missing=(), elm_vllm=None):
    doc = f5.versions(vllm=vllm)
    for p in missing:
        doc["pools"][p] = {}        # the capture found none of its pods
    if elm_vllm:
        doc["pools"]["elm"]["decode"][0].update(image="example.invalid/vllm@" + elm_vllm,
                                                image_id="example.invalid/vllm@" + elm_vllm)
    return doc


def test_a_pools_first_recorded_version_pauses_nothing(ws):
    f5.write_snapshot(ws, D1, config=f5.base_config(), versions_doc=_versions(missing=["elm"]))
    f5.write_snapshot(ws, D2, config=f5.base_config(), versions_doc=_versions())
    _open(ws, "elm-goal-open", "elm")
    lines = _run(ws)
    doc = _day(ws, D2)
    assert doc["versions"]["changes"] == []
    assert sorted(x["object"] for x in doc["versions"]["first_seen"]) == [
        "elm/decode/vllm", "elm/epp/epp"]
    assert all(x["kind"] == diff.FIRST_SEEN for x in doc["versions"]["first_seen"])
    assert doc["signals"] == [] and doc["stale"] == [] and doc["refit"] is None
    assert "  version: elm/decode/vllm first seen: no earlier day recorded it, so it is not " \
           "counted as a change" in lines
    assert not any("code-diff review due" in l for l in lines)


def test_a_day_the_capture_missed_a_pool_is_not_known_then_compared_with_before(ws):
    f5.write_snapshot(ws, D1, config=f5.base_config(), versions_doc=_versions())
    f5.write_snapshot(ws, D2, config=f5.base_config(), versions_doc=_versions(missing=["elm"]))
    f5.write_snapshot(ws, D3, config=f5.base_config(), versions_doc=_versions())
    _open(ws, "elm-goal-open", "elm")
    _run(ws)
    d2, d3 = _day(ws, D2), _day(ws, D3)
    # the missed day: not "gone", "not known"
    assert d2["versions"]["changes"] == []
    assert sorted(x["what"] for x in d2["versions"]["not_known"]) == [
        "elm/decode/vllm", "elm/epp/epp"]
    assert all("not called gone" in x["why"] for x in d2["versions"]["not_known"])
    # the day after: compared with the day that recorded it; the same image
    assert d3["versions"]["changes"] == [] and d3["versions"]["first_seen"] == []
    assert _paused(ws, D2) == [] and _paused(ws, D3) == []


def test_a_real_image_change_across_a_missed_day_still_pauses(ws):
    f5.write_snapshot(ws, D1, config=f5.base_config(), versions_doc=_versions())
    f5.write_snapshot(ws, D2, config=f5.base_config(), versions_doc=_versions(missing=["elm"]))
    f5.write_snapshot(ws, D3, config=f5.base_config(),
                      versions_doc=_versions(elm_vllm="sha256:bbb"))
    _open(ws, "elm-goal-open", "elm")
    _open(ws, "oak-goal-open", "oak")
    lines = _run(ws)
    d3 = _day(ws, D3)
    [ch] = d3["versions"]["changes"]
    assert (ch["object"], ch["kind"], ch["was_day"], ch["code"]) == (
        "elm/decode/vllm", "changed", D1, True)
    assert ch["was"] == ["example.invalid/vllm@sha256:aaa"]
    [sig] = d3["signals"]
    assert sig["evidence"][0]["at"] == f"compared with snapshots/{D1}/versions.json"
    assert _paused(ws, D3) == ["elm-goal-open"]
    assert f"  version: elm/decode/vllm changed (compared with {D1})" in lines


def test_a_new_image_in_every_pool_still_pauses(ws):
    f5.write_snapshot(ws, D1, config=f5.base_config(), versions_doc=_versions())
    f5.write_snapshot(ws, D2, config=f5.base_config(), versions_doc=_versions("sha256:bbb"))
    for p in fk.POOLS:
        _open(ws, f"{p}-goal-open", p)
    _run(ws)
    doc = _day(ws, D2)
    assert {c["kind"] for c in doc["versions"]["changes"]} == {"changed"}
    assert _paused(ws, D2) == sorted(f"{p}-goal-open" for p in fk.POOLS)


def test_a_first_supplied_version_with_no_pool_pauses_no_pool(ws):
    later = _versions()
    later["supplied"] = [{"component": "vllm", "value": "0.11.0", "date": D2}]
    f5.write_snapshot(ws, D1, config=f5.base_config(), versions_doc=_versions())
    f5.write_snapshot(ws, D2, config=f5.base_config(), versions_doc=later)
    for p in fk.POOLS:
        _open(ws, f"{p}-goal-open", p)
    _run(ws)
    doc = _day(ws, D2)
    assert [x["object"] for x in doc["versions"]["first_seen"]] == ["supplied/vllm"]
    assert doc["signals"] == [] and doc["stale"] == []


def _facts(items):
    return {"status": diff.COLLECTED, "why": None, "items": items}


def _item(pool, comp, cont, image):
    return {"pool": pool, "component": comp, "container": cont, "images": [image]}


def test_a_new_container_in_a_recorded_pool_has_appeared():
    was = _facts({"elm/decode/vllm": _item("elm", "decode", "vllm", "a")})
    now = _facts({"elm/decode/vllm": _item("elm", "decode", "vllm", "a"),
                  "elm/router/epp": _item("elm", "router", "epp", "e")})
    got = diff.diff_versions(was, now)
    [ch] = got["changes"]
    assert (ch["object"], ch["kind"], ch["was"], ch["code"]) == (
        "elm/router/epp", "appeared", None, True)
    assert got["first_seen"] == []


def test_a_container_gone_from_a_recorded_pool_is_gone():
    was = _facts({"elm/decode/vllm": _item("elm", "decode", "vllm", "a"),
                  "elm/decode/sidecar": _item("elm", "decode", "sidecar", "s")})
    now = _facts({"elm/decode/vllm": _item("elm", "decode", "vllm", "a")})
    [ch] = diff.diff_versions(was, now)["changes"]
    assert (ch["object"], ch["kind"], ch["now"]) == ("elm/decode/sidecar", "gone", None)


def test_the_look_back_finds_the_newest_older_record():
    asked = []

    def back(key):
        asked.append(key)
        return (D1, _item("elm", "decode", "vllm", "a")) if key == "elm/decode/vllm" else None

    was = _facts({})
    now = _facts({"elm/decode/vllm": _item("elm", "decode", "vllm", "a"),
                  "oak/decode/vllm": _item("oak", "decode", "vllm", "a")})
    got = diff.diff_versions(was, now, look_back=back)
    assert got["changes"] == []
    assert [x["object"] for x in got["first_seen"]] == ["oak/decode/vllm"]
    assert asked == ["elm/decode/vllm", "oak/decode/vllm"]


def test_the_code_review_reads_the_old_side_from_the_day_that_recorded_it():
    from ascender import codereview
    ch = {"object": "elm/decode/vllm", "kind": "changed", "pool": "elm", "component": "decode",
          "container": "vllm", "vllm_server": True, "code": True, "was": ["a"], "now": ["b"]}
    doc = {"compared_with": {"versions": D2},
           "versions": {"changes": [dict(ch, was_day=D1)]}}
    [unit] = codereview.code_changes(doc, cluster=None)
    assert unit["changes"][0]["was_day"] == D1
    assert codereview.old_side_day(doc, unit) == D1
    # a change compared with the day before keeps that day
    plain = {"compared_with": {"versions": D2}, "versions": {"changes": [ch]}}
    [unit] = codereview.code_changes(plain, cluster=None)
    assert "was_day" not in unit["changes"][0]
    assert codereview.old_side_day(plain, unit) == D2


def test_a_new_router_after_a_day_that_missed_its_pool_has_appeared(ws):
    later = _versions()
    later["pools"]["elm"]["router"] = [{"container": "epp",
                                        "image": "example.invalid/epp@sha256:new",
                                        "image_id": "example.invalid/epp@sha256:new"}]
    f5.write_snapshot(ws, D1, config=f5.base_config(), versions_doc=_versions())
    f5.write_snapshot(ws, D2, config=f5.base_config(), versions_doc=_versions(missing=["elm"]))
    f5.write_snapshot(ws, D3, config=f5.base_config(), versions_doc=later)
    _open(ws, "elm-goal-open", "elm")
    lines = _run(ws)
    d3 = _day(ws, D3)
    [ch] = d3["versions"]["changes"]
    assert (ch["object"], ch["kind"], ch["code"]) == ("elm/router/epp", "appeared", True)
    assert d3["versions"]["first_seen"] == []
    assert _paused(ws, D3) == ["elm-goal-open"]
    assert f"  code-diff review due: ascender changes code-review --day {D3}" in lines


def test_the_code_review_old_side_for_changes_compared_with_different_days():
    from ascender import codereview
    unit = {"changes": [{"object": "a", "was_day": D1}, {"object": "b", "was_day": D2}]}
    # the newest of their own days, not the day compared with (it recorded neither)
    assert codereview.old_side_day({"compared_with": {"versions": D3}}, unit) == D2
    unit = {"changes": [{"object": "a", "was_day": D1}, {"object": "b"}]}
    assert codereview.old_side_day({"compared_with": {"versions": D2}}, unit) == D2
    assert codereview.old_side_day({"compared_with": {}}, {"changes": []}) is None
