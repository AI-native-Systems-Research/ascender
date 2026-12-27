"""The verdict of record and `ascender snapshot` (Phase 2). Fakes only.

A fake `run_detect` stands in for the three detectors: it writes one output
per tool that depends on the state before it, and adds the day to the
state. The recorder's "is this day complete" and "which days are due" are
replaced, so the tests are about the order of the run, not the recorder.
No network; the fake kubectl is the collector tests' one.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
import yaml

import detect_fakes as fk
from ascender.collect import kube
from ascender.recorder import daily as rdaily
from ascender.snapshot import code, daily, manifest, not_collected as nc, verdict as vd
from detectors.core import files

from test_collect import CTX, SERVER, FakeKubectl, answers, _kubeconfig

DAYS = ["2026-11-14", "2026-11-15", "2026-11-16"]


def fake_run_detect(calls=None, missing=0, fail_on=None):
    def run(*, workspace, snapshot, run_kind, state_root=None, out_root=None,
            cluster_path=None, **kw):
        workspace = Path(workspace)
        cluster_text = Path(cluster_path or workspace / "cluster.yaml").read_text()
        import hashlib
        # Like the real tools from a snapshot: the connection blocks change nothing.
        facts_doc = {k: v for k, v in yaml.safe_load(cluster_text).items()
                     if k not in ("prometheus", "kubernetes")}
        cluster_digest = hashlib.sha256(json.dumps(facts_doc, sort_keys=True)
                                        .encode()).hexdigest()
        day = Path(snapshot).name
        if calls is not None:
            calls.append(day)
        if fail_on == day:
            raise RuntimeError("stopped part way")
        st = Path(state_root or workspace / "tool-state")
        out = Path(out_root or workspace / "runs" / "detect" / run_kind)
        pools = {}
        for tool in code.TOOLS:
            h = st / "main" / tool / "history.txt"
            h.parent.mkdir(parents=True, exist_ok=True)
            seen = h.read_text().split() if h.is_file() else []
            h.write_text(" ".join(seen + [day]))
            o = out / "main" / tool / day / "out.json"
            files.atomic_write_json(o, {"header": {"moment": f"{day}T23:59:59Z"},
                                        "days_before": seen, "state": str(st),
                                        "cluster": cluster_digest,
                                        "trust": {"replies_not_recorded": ["q"] * missing}})
            pools.setdefault("main", {"detectors": {}})["detectors"][tool] = {
                "outcome": "output", "exit_code": 0, "traffic_status": "ok",
                "out": str(out / "main" / tool), "output": str(o)}
        (st / "_cluster").mkdir(parents=True, exist_ok=True)
        (st / "_cluster" / "traffic-discovery.json").write_text(json.dumps({"day": day}))
        s = files.atomic_write_json(out / f"summary-{day}.json", {"pools": pools})
        return {"pools": pools}, s
    return run


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    fk.write_cluster(w / "cluster.yaml", fk.SINGLE)
    for d in DAYS:
        fk.write_snapshot(w / "snapshots" / d, cluster_id="solo", moment=f"{d}T23:59:59Z",
                          bodies=fk.single_bodies())
    return w


# --------------------------------------------------------------------------- #
# Seeding and the verdict chain
# --------------------------------------------------------------------------- #


def test_a_fresh_workspace_starts_each_pool_from_an_empty_seed(ws):
    line = vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    sid = "2026-11-13-empty"
    assert line["state_before"] == {"seeds": {"main": sid}}
    info = vd.seed_info(ws)
    assert info["pools"] == {"main": {"seed_id": sid, "first_day": DAYS[0]}}
    assert info["first_day"] == DAYS[0]
    rec = json.loads((ws / "tool-state" / "_seeds" / "main" / sid / "seed.json").read_text())
    assert rec["kind"] == "empty" and rec["through_day"] == "2026-11-13"
    assert rec["note"].startswith("automatic")
    line = vd.run_verdict(ws, DAYS[1], run_detect=fake_run_detect())
    assert line["state_before"] == {"snapshot": DAYS[0]}       # started once only


def test_a_pool_with_state_and_no_record_is_left_alone(ws):
    (ws / "tool-state" / "main" / "rule_pack").mkdir(parents=True)
    (ws / "tool-state" / "main" / "rule_pack" / "history.txt").write_text("2026-11-13")
    line = vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    assert line["state_before"] == {}
    assert not (ws / "tool-state" / "_seeds").exists()
    assert "pools" not in vd.seed_info(ws)


def test_verdicts_run_oldest_first_each_once_and_keep_their_state(ws):
    calls = []
    for d in DAYS:
        vd.run_verdict(ws, d, run_detect=fake_run_detect(calls))
    again = vd.run_verdict(ws, DAYS[1], run_detect=fake_run_detect(calls))
    assert calls == DAYS                                         # the rerun ran nothing
    assert again == vd.ledger(ws)[1]
    lines = vd.ledger(ws)
    assert [l["day"] for l in lines] == DAYS
    assert lines[0]["state_before"] == {"seeds": {"main": "2026-11-13-empty"}}
    assert lines[2]["state_before"] == {"snapshot": DAYS[1]}
    snap = ws / "snapshots" / DAYS[2]
    assert (snap / "state-after" / "main" / "rule_pack" / "history.txt").read_text() == \
        " ".join(DAYS)
    assert (snap / "state-after" / "_cluster" / "traffic-discovery.json").is_file()
    assert not (snap / "state-after" / "_cluster" / vd.LEDGER).exists()
    assert (snap / "verdict" / "main" / "peer_group" / "out.json").is_file()
    assert (snap / "verdict" / "summary.json").is_file()


def test_an_older_day_is_refused(ws):
    vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    vd.run_verdict(ws, DAYS[2], run_detect=fake_run_detect())
    with pytest.raises(vd.VerdictError, match="out of order"):
        vd.run_verdict(ws, DAYS[1], run_detect=fake_run_detect())


def test_a_day_before_the_first_verdict_day_is_refused(ws):
    vd.run_verdict(ws, DAYS[1], run_detect=fake_run_detect())
    with pytest.raises(vd.VerdictError, match="before the state's first day"):
        vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())


def test_a_run_stopped_part_way_blocks_the_next_one(ws):
    with pytest.raises(RuntimeError):
        vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect(fail_on=DAYS[0]))
    with pytest.raises(vd.VerdictError, match="did not finish"):
        vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    assert vd.ledger(ws) == []


def test_reproduce_gives_the_verdict_of_record_and_sees_a_change(ws, tmp_path):
    for d in DAYS:
        vd.run_verdict(ws, d, run_detect=fake_run_detect())
    before = {p: p.read_bytes() for p in (ws / "tool-state").rglob("*") if p.is_file()}
    for i, d in enumerate(DAYS):
        assert vd.reproduce(ws, d, tmp_path / f"s{i}", run_detect=fake_run_detect()) == []
    after = {p: p.read_bytes() for p in (ws / "tool-state").rglob("*") if p.is_file()}
    assert after == before                                     # the real state did not move
    kept = ws / "snapshots" / DAYS[2] / "verdict" / "main" / "headroom" / "out.json"
    doc = json.loads(kept.read_text())
    doc["days_before"] = []
    kept.write_text(json.dumps(doc))
    diffs = vd.reproduce(ws, DAYS[2], tmp_path / "s9", run_detect=fake_run_detect())
    assert diffs and all(d.startswith("main/headroom/out.json/days_before") for d in diffs)


def _old_form_first_day(ws):
    """A chain whose first day's state before is the old form: a copy made
    before seeds were named, of which only the path is left."""
    for d in DAYS[:2]:
        vd.run_verdict(ws, d, run_detect=fake_run_detect())
    lines = vd.ledger(ws)
    lines[0]["state_before"] = {"seed": str(ws / "old-copy")}
    vd._write_ledger(ws, lines)
    vd.write_seed_info(ws, {"from": str(ws / "old-copy"), "pool": "main",
                            "first_day": DAYS[0], "seeded_at": "2026-11-13T00:00:00Z",
                            "digests": {}})


def test_reproduce_of_an_old_form_first_day_stops_and_says_why(ws, tmp_path):
    _old_form_first_day(ws)
    with pytest.raises(vd.VerdictError, match="cannot be rerun") as exc:
        vd.reproduce(ws, DAYS[0], tmp_path / "s0", run_detect=fake_run_detect())
    assert "Every later day still reruns from the day before" in str(exc.value)
    assert not (tmp_path / "s0").exists()
    assert vd.reproduce(ws, DAYS[1], tmp_path / "s1", run_detect=fake_run_detect()) == []


def test_snapshot_check_of_an_old_form_first_day_prints_it_and_stops(ws, capsys):
    import argparse
    _old_form_first_day(ws)
    rc = daily._cmd_check(argparse.Namespace(workspace=str(ws), day=DAYS[0]))
    assert rc == 1
    out = capsys.readouterr().out
    assert "STOPPED:" in out and "cannot be rerun" in out


def test_an_old_seed_file_still_reads_and_starts_no_new_pool_twice(ws):
    _old_form_first_day(ws)
    line = vd.run_verdict(ws, DAYS[2], run_detect=fake_run_detect())
    assert line["state_before"] == {"snapshot": DAYS[1]}
    info = vd.seed_info(ws)
    assert info["pool"] == "main" and info["first_day"] == DAYS[0] and "pools" not in info


def test_a_reply_not_recorded_is_a_bad_outcome(ws):
    line = vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect(missing=2))
    assert vd.bad_outcomes(line) == [f"main/{t}: 2 replies not recorded" for t in code.TOOLS]


def test_a_pool_a_tool_asked_nothing_for_is_named_in_the_verdict(ws):
    """Issue #415: the verdict says so, with the reason; not a quiet day."""
    from ascender.recorder import lists
    lists._set_asked_nothing(ws / "snapshots" / DAYS[0],
                             {"main": {"rule_pack": "every rule is off for this pool"}})
    line = vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    assert line["asked_nothing"] == {"main": {"rule_pack": "every rule is off for this pool"}}
    assert vd.asked_nothing_lines(line) == [
        "main/rule_pack: asked nothing (every rule is off for this pool), so this is not a "
        "quiet day for it"]
    assert vd.ledger(ws)[-1]["asked_nothing"] == line["asked_nothing"]
    other = vd.run_verdict(ws, DAYS[1], run_detect=fake_run_detect())
    assert "asked_nothing" not in other and vd.asked_nothing_lines(other) == []


def test_a_broken_asked_nothing_file_stops_the_verdict_before_it_runs(ws):
    (ws / "snapshots" / DAYS[0] / "asked_nothing.json").write_text("[]")
    calls = []
    with pytest.raises(vd.VerdictError, match="asked nothing"):
        vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect(calls))
    assert calls == [] and vd.ledger(ws) == []


# --------------------------------------------------------------------------- #
# ascender snapshot
# --------------------------------------------------------------------------- #

NOW = datetime(2026, 11, 17, 1, 30, tzinfo=timezone.utc)      # newest finished day: Nov 16


@pytest.fixture
def run_env(ws, monkeypatch, tmp_path):
    """Days 14 and 15 are recorded; 16 is due. Recording it makes it complete."""
    complete = set(DAYS[:2])
    recorded = []

    def record_fn(w):
        recorded.append(sorted(set(DAYS) - complete))
        complete.update(DAYS)
        return 0

    monkeypatch.setattr(rdaily, "days_due",
                        lambda w, today=None: [date.fromisoformat(d) for d in DAYS
                                               if d not in complete])
    monkeypatch.setattr(rdaily, "day_complete", lambda w, d: d.isoformat() in complete)
    monkeypatch.setattr(rdaily, "preview_requests", lambda w, due: 100 * len(due))
    monkeypatch.setattr("ascender.recorder.record._prom_host", lambda w: "prom.example.test")
    env = _kubeconfig(tmp_path)
    return {"recorded": recorded, "complete": complete, "env": env, "record_fn": record_fn}


def _add_kube_block(ws):
    doc = json.loads((ws / "cluster.yaml").read_text())
    doc["kubernetes"] = {"context": CTX, "server": SERVER}
    (ws / "cluster.yaml").write_text(json.dumps(doc))


def _run(ws, run_env, *, confirm=True, now=NOW, fake=None, calls=None, out=None):
    lines = out if out is not None else []
    rc = daily.run(ws, confirm=confirm, now=now, record_fn=run_env["record_fn"],
                   kube_runner=fake or FakeKubectl(answers()), environ=run_env["env"],
                   run_detect=fake_run_detect(calls), out=lines.append)
    return rc, lines


def test_the_preview_sends_nothing_and_names_every_call(ws, run_env):
    _add_kube_block(ws)
    fake, calls = FakeKubectl(answers()), []
    rc, lines = _run(ws, run_env, confirm=False, fake=fake, calls=calls)
    assert rc == 2 and fake.calls == [] and calls == [] and run_env["recorded"] == []
    text = "\n".join(lines)
    assert "Record 2026-11-16: 100 GET requests" in text
    assert f"{len(kube.RESOURCE_TYPES)} `kubectl get` calls" in text and CTX in text
    assert "Verdict runs, no network: 2026-11-14, 2026-11-15, 2026-11-16." in text
    assert not (ws / "tool-state" / "_cluster" / vd.LEDGER).exists()


def test_without_a_kubernetes_block_kubectl_is_never_run(ws, run_env):
    fake = FakeKubectl(answers())
    rc, lines = _run(ws, run_env, fake=fake)
    assert fake.calls == []
    nc_items = json.loads((ws / "snapshots" / DAYS[2] / nc.FILE).read_text())
    why = {e["what"]: e["why"] for e in nc_items}
    assert why["cluster-config"] == why["logs"] == why["versions"] == daily.NO_BLOCK


def test_a_full_run_records_collects_and_gives_verdicts(ws, run_env):
    _add_kube_block(ws)
    fake, calls = FakeKubectl(answers()), []
    rc, lines = _run(ws, run_env, fake=fake, calls=calls)
    assert rc == 0, lines
    assert run_env["recorded"] == [[DAYS[2]]]
    assert calls == DAYS
    gets = [c for c in fake.calls if c[5] == "get"]
    assert len(gets) == len(kube.RESOURCE_TYPES)
    newest = ws / "snapshots" / DAYS[2]
    doc = manifest.read(newest)
    assert doc["kind"] == "daily" and doc["captured"]["cluster_config_at"]
    for part in ("replies", "cluster-config", "logs", "versions", "state-after"):
        assert doc["parts"][part] == "present", part
    assert doc["verdict"]["state_before"] == {"snapshot": DAYS[1]}
    assert any(x["what"] == "epp_pool_name" and x["inferred"] for x in doc["inferred"])
    assert manifest.verify(newest) == []
    assert any("To confirm" in l and "main-epp-v99" in l for l in lines)


def test_the_daily_run_says_which_tool_asked_nothing_under_the_verdict(ws, run_env):
    from ascender.recorder import lists
    lists._set_asked_nothing(ws / "snapshots" / DAYS[0], {"main": {"headroom": "made up"}})
    rc, lines = _run(ws, run_env)
    assert rc == 0, lines
    at = lines.index(f"Verdict {DAYS[0]}: every detector gave its output from the snapshot.")
    assert lines[at + 1] == ("  main/headroom: asked nothing (made up), so this is not a quiet "
                             "day for it.")


def test_running_twice_does_nothing_new(ws, run_env):
    _add_kube_block(ws)
    _run(ws, run_env)
    newest = ws / "snapshots" / DAYS[2]
    first = (newest / "snapshot.json").read_bytes()
    fake, calls = FakeKubectl(answers()), []
    rc, lines = _run(ws, run_env, fake=fake, calls=calls)
    assert rc == 0, lines
    assert fake.calls == [] and calls == [] and run_env["recorded"] == [[DAYS[2]]]
    assert (newest / "snapshot.json").read_bytes() == first


def test_a_late_day_is_captured_late_and_kubectl_is_not_run(ws, run_env):
    _add_kube_block(ws)
    fake = FakeKubectl(answers())
    late = datetime(2026, 11, 18, 3, 0, tzinfo=timezone.utc)   # Nov 16 is > 24 h old
    rc, lines = _run(ws, run_env, now=late, fake=fake)
    # Nov 17 is fresh: collected, though it is not recorded yet. Nov 16 is late.
    assert [c[6] for c in fake.calls if c[5] == "get"] == list(kube.RESOURCE_TYPES)
    assert (ws / "snapshots" / "2026-11-17" / "cluster-config").is_dir()
    why = {e["what"]: e["why"] for e in json.loads((ws / "snapshots" / DAYS[2] / nc.FILE)
                                                   .read_text())}
    assert why["cluster-config"] == nc.CAPTURED_LATE
    assert why["logs"] == why["versions"] == nc.CAPTURED_LATE
    assert manifest.read(ws / "snapshots" / DAYS[2])["captured"]["late"] is True


def test_an_incomplete_day_holds_back_every_later_verdict(ws, run_env):
    run_env["complete"].discard(DAYS[1])
    run_env["record_fn"] = lambda w: 1                          # recording fails
    calls = []
    rc, lines = _run(ws, run_env, calls=calls)
    assert rc == 1 and calls == [DAYS[0]]
    assert any("later verdicts wait" in l for l in lines)


def test_a_day_held_back_by_a_left_out_pool_says_which_and_why(ws, run_env):
    """Review of #10: the tick says why a day waits, not only variables.json."""
    from ascender.recorder import lists
    run_env["complete"].discard(DAYS[1])
    (ws / "snapshots" / DAYS[1]).mkdir(parents=True, exist_ok=True)
    lists._set_pool_notes(ws / "snapshots" / DAYS[1],
                          {"maple": "cost-models/maple.yaml has 1 headroom setting(s) "
                                    "headroom cannot use"})
    run_env["record_fn"] = lambda w: 1
    rc, lines = _run(ws, run_env)
    assert rc == 1
    assert any("later verdicts wait" in l and "pool maple is left out of its list" in l
               and "headroom setting" in l for l in lines), lines


def test_the_reason_a_day_waits_names_only_the_watched_pools(ws):
    """A note for a pool the verdicts do not wait for (`watched`) is not
    given as the reason; with watched None, every pool's is."""
    from ascender.recorder import lists
    from ascender.snapshot import daily as sd
    lists._set_pool_notes(ws / "snapshots" / DAYS[1],
                          {"maple": "broken here", "oak": "broken there"})
    waits = lambda s: s != DAYS[1]                       # noqa: E731
    for watched, named, not_named in ((["maple"], "maple", "oak"),
                                      (["oak"], "oak", "maple")):
        days, why = sd.verdict_plan(ws, waits, NOW, watched=watched)
        assert days == DAYS[:1] and why.startswith(f"{DAYS[1]} is not complete yet")
        assert f"pool {named} is left out" in why and f"pool {not_named}" not in why
    _, why = sd.verdict_plan(ws, waits, NOW)
    assert "pool maple is left out" in why and "pool oak is left out" in why
    _, why = sd.verdict_plan(ws, waits, NOW, watched=[])
    assert why == f"{DAYS[1]} is not complete yet; later verdicts wait for it"


def test_an_expired_kubectl_login_is_reported_and_the_rest_still_runs(ws, run_env):
    _add_kube_block(ws)
    a = answers()
    a[("get", "pods")] = kube.Result((), 1, "", "error: You must be logged in to the server "
                                     "(Unauthorized)", None)
    calls = []
    rc, lines = _run(ws, run_env, fake=FakeKubectl(a), calls=calls)
    assert rc == 1 and calls == DAYS
    assert any("login looks expired" in l for l in lines)
    why = {e["what"]: e["why"] for e in json.loads((ws / "snapshots" / DAYS[2] / nc.FILE)
                                                   .read_text())}
    assert why["cluster-config:main-serving/pods"] == kube.LOGIN_EXPIRED


def test_versions_are_never_asked_for_when_kubectl_did_not_run(ws, run_env):
    _, lines = _run(ws, run_env)                         # no kubernetes block
    assert not [l for l in lines if l.startswith("Question for the owner")]
    a = answers()
    a[("get", "pods")] = kube.Result((), 1, "", "error: You must be logged in (Unauthorized)",
                                     None)
    _add_kube_block(ws)
    _, lines = _run(ws, run_env, fake=FakeKubectl(a))    # an expired login: not full
    assert not [l for l in lines if l.startswith("Question for the owner")]


def test_versions_are_asked_for_once_when_kubectl_ran_and_found_none(ws, run_env):
    _add_kube_block(ws)
    a = answers()
    a[("get", "pods")] = {"items": []}                   # no pods: no images to read
    _, lines = _run(ws, run_env, fake=FakeKubectl(a))
    assert len([l for l in lines if l.startswith("Question for the owner")]) == 1
    (ws / "snapshots" / DAYS[2] / "collect.json").unlink()
    _, lines = _run(ws, run_env, fake=FakeKubectl(a))
    assert not [l for l in lines if l.startswith("Question for the owner")]


def test_a_later_cluster_yaml_edit_does_not_change_an_old_verdict(ws, tmp_path):
    doc = json.loads((ws / "cluster.yaml").read_text())
    doc["prometheus"] = {"url": "https://prom.example.test"}
    doc["kubernetes"] = {"context": CTX, "server": SERVER}
    (ws / "cluster.yaml").write_text(json.dumps(doc))
    vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    saved = ws / "snapshots" / DAYS[0] / "verdict" / "config" / "cluster.yaml"
    text = saved.read_text()
    assert "kubernetes" not in text and "prometheus" not in text and "main-serving" in text
    doc["pools"][0]["inference_pool"] = "main-prod"           # the owner edits it later
    (ws / "cluster.yaml").write_text(json.dumps(doc))
    assert vd.reproduce(ws, DAYS[0], tmp_path / "r", run_detect=fake_run_detect()) == []


def test_a_bad_reviewed_list_stops_only_kubectl(ws, run_env):
    _add_kube_block(ws)
    (ws / "collect.yaml").write_text("env_values: [HF_TOKEN]\n")
    fake, calls = FakeKubectl(answers()), []
    rc, lines = _run(ws, run_env, fake=fake, calls=calls)
    assert fake.calls == [] and calls == DAYS
    assert any("collect.yaml was refused" in l for l in lines)
