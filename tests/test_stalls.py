"""The stall check (ascender/stalls.py) on made-up days: pool oak, decode and
prefill servers `oak-decode-N` / `oak-prefill-N`, one EPP `oak-epp`. Each
test is one day; no test reads a workspace or real data."""
from __future__ import annotations

import json

import pytest
import yaml

import stall_fakes as sf
from ascender import cli, signals, stalls as sm
from ascender import steps as st

DAY = sf.DAY
HANG = ("03:10:30", "03:16:00")
GAP = ("03:16:00", "03:18:30")


@pytest.fixture
def ws(tmp_path):
    return tmp_path / "ws"


def check(ws, day=DAY):
    doc = sm.check_day(ws, day)
    return doc, doc["pools"][sf.POOL]


def peers(n=2, role="decode", start=2):
    return [sf.Server(f"oak-{role}-{i}", role) for i in range(start, start + n)]


def hung(pod="oak-decode-1", *, gap=True, reset=True, **kw):
    """Running held at 14 with no tokens through HANG, then (gap) no metrics
    through GAP, then (reset) its counters start again."""
    hang = sf.between(*HANG)
    return sf.Server(pod, "decode", running=lambda t: 14.0 if hang(t) else 4.0,
                     gen=lambda t: 0.0 if hang(t) or sf.between(*GAP)(t) else 100.0,
                     gone=sf.between(*GAP) if gap else (lambda t: False),
                     resets=[sf.hms(GAP[1])] if reset else [], **kw)


def kinds(p):
    return [(e["kind"], e["pod"]) for e in p["events"]]


def sign_names(ev):
    return [s["sign"] for s in ev["signs"]]


# --------------------------------------------------------------------------- #
# The day's events
# --------------------------------------------------------------------------- #


def test_a_clean_hang_is_one_stall_with_three_signs(ws):
    sf.write_day(ws, [hung()] + peers())
    doc, p = check(ws)
    assert p["result"] == "checked" and p["servers"] == {"decode": 3}
    (ev,) = p["events"]
    assert ev["kind"] == "stall" and ev["pod"] == "oak-decode-1" and ev["role"] == "decode"
    assert sign_names(ev) == ["no_progress", "metrics_gap", "restart"]
    a, b, c = ev["signs"]
    assert a["start"] == "03:10:30" and a["end"] == "03:15:30"
    assert "14 requests running, 0 tokens" in a["detail"] and a.get("frozen") is True
    assert (b["start"], b["end"]) == GAP and b["how"] == "up 0"
    assert c["at"] == "03:18:30" and c["how"] == "counter reset"
    assert ev["start"] == "03:10:30" and ev["end"] == "03:19:00"
    assert ev["scope"] == "server" and ev["flag"] is True
    assert ev["context"]["rollout"] is False
    assert p["counts"] == {"stall": 1, "restart": 0, "single sign": 0}
    text = sm.event_text(ev)
    assert text.startswith("oak-decode-1 stalled 03:10 to 03:19 UTC: 5 min with 14 requests "
                           "running and no tokens (metrics frozen), then 2.5 min with no "
                           "metrics, then a restart.")
    # the clip: context each side, the server's rows and its peers
    clip = ev["clip"]
    assert clip["from"] == "02:55:30" and clip["to"] == "03:34:00" and clip["steps"] == 77
    assert {"running", "generation_tokens", "up", "peers_median_tokens"} <= set(clip["rows"])
    i = (sf.hms("03:12:00") - sf.hms(clip["from"])) // 30
    assert clip["rows"]["running"][i] == 14 and clip["rows"]["generation_tokens"][i] == 0
    assert clip["rows"]["peers_median_tokens"][i] == 100
    raw = [s for s in ev["sources"] if s["what"] == "raw series"][0]
    assert f"snapshots/{DAY}/series/vllm_num_requests_running/0000.json.gz" in raw["files"]
    # older day: nothing collected from the cluster, and it says so
    pods = [s for s in ev["sources"] if s["what"] == "pods.json"][0]
    assert "not collected" in pods
    assert p["inputs"]["kube restarts"].startswith("not recorded")


def test_router_errors_rising_at_the_same_time_add_a_fourth_sign(ws):
    rise = sf.between("03:11:00", "03:19:00")
    sf.write_day(ws, [hung()] + peers(), errors=lambda t: 20.0 if rise(t) else 0.5)
    _doc, p = check(ws)
    (ev,) = p["events"]
    assert sign_names(ev) == ["no_progress", "router", "metrics_gap", "restart"]
    router = [s for s in ev["signs"] if s["sign"] == "router"][0]
    assert router["detail"] == "errors 40/min against a day median of 1/min"
    assert (router["start"], router["end"]) == ("03:11:00", "03:19:00")
    assert "Router errors rose at the same time." in sm.event_text(ev)
    assert p["router_level"]["errors_per_min_median"] == 1
    assert "router_errors" in ev["clip"]["rows"]


def test_ready_servers_falling_at_the_same_time_add_a_router_sign(ws):
    low = sf.between("03:11:00", "03:14:00")
    sf.write_day(ws, [hung()] + peers(), ready=lambda t: 2.0 if low(t) else 3.0)
    _doc, p = check(ws)
    (ev,) = p["events"]
    assert sign_names(ev) == ["no_progress", "router", "metrics_gap", "restart"]
    router = [s for s in ev["signs"] if s["sign"] == "router"][0]
    assert router["detail"] == "ready servers fell from 3 to 2"
    assert (router["start"], router["end"]) == ("03:11:00", "03:14:00")
    assert "The router saw fewer ready servers at the same time." in sm.event_text(ev)


def test_a_lasting_fall_in_ready_servers_is_a_sign_for_follow_minutes_only(ws):
    # After follow_minutes (10) the lower count is the new normal, not a sign.
    low = sf.between("03:11:00", "23:59:59")
    sf.write_day(ws, [hung()] + peers(), ready=lambda t: 2.0 if low(t) else 3.0)
    _doc, p = check(ws)
    (ev,) = p["events"]
    router = [s for s in ev["signs"] if s["sign"] == "router"][0]
    assert router["detail"] == "ready servers fell from 3 to 2"
    assert (router["start"], router["end"]) == ("03:11:00", "03:21:00")


def test_stale_servers_at_the_same_time_add_a_router_sign(ws):
    up = sf.between("03:11:00", "03:14:00")
    sf.write_day(ws, [hung()] + peers(), stale=lambda t: 2.0 if up(t) else 0.0)
    _doc, p = check(ws)
    (ev,) = p["events"]
    assert sign_names(ev) == ["no_progress", "router", "metrics_gap", "restart"]
    router = [s for s in ev["signs"] if s["sign"] == "router"][0]
    assert router["detail"] == "2 stale servers"
    assert (router["start"], router["end"]) == ("03:11:00", "03:14:00")
    assert "The router marked servers stale at the same time." in sm.event_text(ev)


def test_a_router_sign_alone_is_no_event(ws):
    # D is pool-wide: with every server making tokens it joins nothing.
    low = sf.between("03:11:00", "03:14:00")
    sf.write_day(ws, peers(), ready=lambda t: 2.0 if low(t) else 3.0,
                 stale=lambda t: 1.0 if low(t) else 0.0)
    _doc, p = check(ws)
    assert p["result"] == "checked" and p["events"] == []


def test_an_idle_pod_is_nothing(ws):
    sf.write_day(ws, [sf.Server("oak-decode-1", running=lambda t: 0.0, gen=lambda t: 0.0)])
    _doc, p = check(ws)
    assert p["events"] == [] and p["single_signs"] == []


def test_a_scale_down_is_nothing(ws):
    drain = lambda t: t >= sf.hms("11:50")  # noqa: E731
    sf.write_day(ws, [sf.Server("oak-decode-1", end=sf.hms("12:00"),
                                running=lambda t: 0.0 if drain(t) else 4.0,
                                gen=lambda t: 0.0 if drain(t) else 100.0)] + peers())
    _doc, p = check(ws)
    assert p["events"] == [] and p["single_signs"] == []


def test_a_rollout_makes_no_flag_and_is_marked(ws):
    old, new = [], []
    for i in range(1, 4):
        # draining: running falls to 0 and tokens stop, then the series ends;
        # pod 1 is stopped with 2 requests still in flight (still making tokens)
        last = 2.0 if i == 1 else 0.0
        drain = lambda t: t >= sf.hms("09:50")  # noqa: E731
        old.append(sf.Server(f"oak-decode-{i}", end=sf.hms("10:00"),
                             running=lambda t, last=last: last if drain(t) else 4.0,
                             gen=lambda t, last=last: 50.0 * last if drain(t) else 100.0))
        new.append(sf.Server(f"oak-decode-{i + 3}", start=sf.hms("10:05")))
    sf.write_day(ws, old + new)
    doc, p = check(ws)
    assert sm.fires(doc) == []
    assert p["events"], "the pod stopped with requests in flight is seen"
    for ev in p["events"]:
        assert ev["context"]["rollout"] is True and ev["flag"] is False
        assert ev["kind"] == "restart" and "rollout" in ev["why_no_flag"]


def test_a_rollout_of_pods_with_several_engines_makes_no_flag(ws):
    # As above, but each pod runs 4 engines: the most servers at once is
    # counted in pods, the same as the pods that started or ended (#299).
    old, new = [], []
    drain = lambda t: t >= sf.hms("09:50")  # noqa: E731
    for i in range(1, 4):
        last = 2.0 if i == 1 else 0.0
        for e in range(4):
            old.append(sf.Server(f"oak-decode-{i}", end=sf.hms("10:00"), engine=str(e),
                                 running=lambda t, last=last: last if drain(t) else 4.0,
                                 gen=lambda t, last=last: 50.0 * last if drain(t) else 100.0))
            new.append(sf.Server(f"oak-decode-{i + 3}", start=sf.hms("10:05"), engine=str(e)))
    sf.write_day(ws, old + new)
    doc, p = check(ws)
    assert sm.fires(doc) == []
    assert p["events"], "the pod stopped with requests in flight is seen"
    for ev in p["events"]:
        assert ev["context"]["rollout"] is True and ev["flag"] is False


def test_a_crash_with_no_warning_is_one_restart(ws):
    sf.write_day(ws, [sf.Server("oak-decode-1", gone=sf.between("05:00:00", "05:00:30"),
                                resets=[sf.hms("05:00:30")])] + peers())
    doc, p = check(ws)
    (ev,) = p["events"]
    assert ev["kind"] == "restart" and ev["flag"] is True
    assert sign_names(ev) == ["restart"] and ev["signs"][0]["at"] == "05:00:30"
    (hit,) = sm.fires(doc)
    assert hit["kind"] == "restart" and hit["role"] == "decode"
    assert sm.fire_text(hit) == ("oak-decode-1 restarted at 05:00 UTC with no stall before "
                                 "it (counter reset).")


def test_a_short_pause_is_nothing_and_a_recovered_one_a_single_sign(ws):
    short = sf.between("04:00:00", "04:01:00")
    longer = sf.between("08:00:00", "08:03:00")
    sf.write_day(ws, [sf.Server("oak-decode-1", gen=lambda t: 0.0 if short(t) else 100.0),
                      sf.Server("oak-decode-2", gen=lambda t: 0.0 if longer(t) else 100.0)])
    doc, p = check(ws)
    assert p["events"] == []
    (one,) = p["single_signs"]
    assert one["pod"] == "oak-decode-2" and one["kind"] == "single sign"
    assert (one["start"], one["end"]) == ("08:00:00", "08:03:00") and one["flag"] is False
    assert sm.fires(doc) == []


def test_a_prefill_pod_making_prompt_tokens_is_nothing(ws):
    sf.write_day(ws, [sf.Server("oak-prefill-1", "prefill", running=lambda t: 2.0,
                                gen=lambda t: 0.0, prompt=lambda t: 1000.0)])
    _doc, p = check(ws)
    assert p["servers"] == {"prefill": 1} and p["events"] == [] and p["single_signs"] == []


def test_half_the_decode_pods_flat_at_once_is_pool_scope(ws):
    flat = sf.between("06:00:00", "06:05:00")
    rise = sf.between("06:00:00", "06:05:00")
    servers = [sf.Server(f"oak-decode-{i}", gen=lambda t: 0.0 if flat(t) else 100.0)
               for i in (1, 2)] + peers(2, start=3)
    sf.write_day(ws, servers, errors=lambda t: 10.0 if rise(t) else 0.5)
    doc, p = check(ws)
    assert [e["pod"] for e in p["events"]] == ["oak-decode-1", "oak-decode-2"]
    assert all(e["kind"] == "stall" and e["scope"] == "pool" for e in p["events"])
    (hit,) = sm.fires(doc)
    text = sm.fire_text(hit)
    assert "Half or more of the decode servers" in text and "1 more stall on decode pods" in text


def test_one_hung_engine_of_two_is_found(ws):
    hang = sf.between(*HANG)
    e0 = sf.Server("oak-decode-1", engine="0")
    e1 = sf.Server("oak-decode-1", engine="1", running=lambda t: 5.0,
                   gen=lambda t: 0.0 if hang(t) else 100.0, resets=[sf.hms(HANG[1])])
    sf.write_day(ws, [e0, e1] + peers())
    _doc, p = check(ws)
    (ev,) = p["events"]
    assert ev["pod"] == "oak-decode-1" and ev["engine"] == "1" and ev["kind"] == "stall"
    assert p["servers"] == {"decode": 4} and ev["scope"] == "server"
    assert sm.event_text(ev).startswith("oak-decode-1 (engine 1) stalled")


def test_with_no_up_series_the_gap_sign_uses_vllm_gaps_and_says_so(ws):
    sf.write_day(ws, [hung()] + peers(), with_up=False)
    _doc, p = check(ws)
    assert p["signs_known"]["metrics_gap"] == "checked from vLLM gaps only: no up series stored"
    assert p["inputs"]["up"] == "not stored"
    (ev,) = p["events"]
    b = [s for s in ev["signs"] if s["sign"] == "metrics_gap"][0]
    assert b["how"] == "no points" and b["detail"] == "no metrics"
    assert "up" not in ev["clip"]["rows"]


def test_a_series_that_ends_with_requests_in_flight_and_is_replaced_is_a_stall(ws):
    sf.write_day(ws, [sf.Server("oak-decode-1", end=sf.hms("07:00"), running=lambda t: 6.0),
                      sf.Server("oak-decode-9", start=sf.hms("07:03"))] + peers(3))
    doc, p = check(ws)
    (ev,) = p["events"]
    assert ev["kind"] == "stall" and sign_names(ev) == ["metrics_gap", "restart"]
    b, c = ev["signs"]
    assert b["for_good"] is True
    assert b["detail"] == "its metrics stopped for good with 6 requests running"
    assert c["how"] == "replaced: oak-decode-9 started" and c["at"] == "07:03:00"
    text = sm.fire_text(sm.fires(doc)[0])
    assert "its metrics stopped for good, then a restart (replaced" in text


def test_a_pool_scaled_to_zero_is_not_known_never_no_stalls(ws):
    sf.write_day(ws, [])
    sf.write_workspace(ws)
    _doc, p = check(ws)
    assert p["result"] == "not known" and p["why"].startswith("no servers that day")
    assert "events" not in p


def test_no_role_label_takes_the_role_from_the_pod_name_and_says_so(ws):
    sf.write_day(ws, [sf.Server("oak-decode-1", role_label=False)])
    _doc, p = check(ws)
    assert p["servers"] == {"decode": 1}
    assert p["roles_inferred"]["pods"] == ["oak-decode-1"]


def test_a_so_far_capture_marks_an_event_at_its_end_open(ws):
    hang = lambda t: t >= sf.hms("13:50")  # noqa: E731
    sf.write_day(ws, [sf.Server("oak-decode-1", end=sf.hms("14:00"), running=lambda t: 9.0,
                                gen=lambda t: 0.0 if hang(t) else 100.0)])
    (ws / "snapshots" / DAY / "so-far.json").write_text(json.dumps(
        {"moment": f"{DAY}T14:00:00Z"}), encoding="utf-8")
    _doc, p = check(ws)
    assert p["stored_until"] == "14:00:00"
    (one,) = p["single_signs"]
    assert one["open_end"] is True and one["signs"][0]["sign"] == "no_progress"


# --------------------------------------------------------------------------- #
# Settings, the file, the CLI
# --------------------------------------------------------------------------- #


def test_stalls_yaml_changes_a_threshold_and_its_sha256_is_kept(ws):
    longer = sf.between("08:00:00", "08:03:00")
    sf.write_day(ws, [sf.Server("oak-decode-1", gen=lambda t: 0.0 if longer(t) else 100.0)])
    doc, ran = sm.run(ws, DAY)
    assert ran and len(doc["pools"][sf.POOL]["single_signs"]) == 1
    assert doc["config"] == {"file": "stalls.yaml", "sha256": None}
    again, ran = sm.run(ws, DAY)
    assert not ran and again == doc
    (ws / "stalls.yaml").write_text("pools:\n  oak: {no_progress_steps: 8}\n")
    doc2, ran = sm.run(ws, DAY)
    assert ran and doc2["pools"][sf.POOL]["single_signs"] == []
    assert doc2["pools"][sf.POOL]["settings"]["no_progress_steps"] == 8
    import hashlib
    assert doc2["config"]["sha256"] == hashlib.sha256((ws / "stalls.yaml").read_bytes()).hexdigest()


@pytest.mark.parametrize("text, words", [
    ("defaults: {no_progress_steps: 0}\n", "whole number"),
    ("defaults: {gap_steps: 1.5}\n", "whole number"),
    ("defaults: {router_error_rise: 0}\n", "above 0"),
    ("defaults: {nope: 1}\n", "not a setting"),
    ("pools: [a]\n", "mapping"),
])
def test_bad_settings_stop_with_why(ws, text, words):
    sf.write_day(ws, [sf.Server("oak-decode-1")])
    (ws / "stalls.yaml").write_text(text)
    with pytest.raises(sm.StallError, match=words):
        sm.run(ws, DAY)


def test_the_same_input_gives_the_same_bytes(ws):
    sf.write_day(ws, [hung()] + peers(), errors=lambda t: 0.5)
    sm.run(ws, DAY)
    first = sm.path_for(ws, DAY).read_bytes()
    sm.run(ws, DAY, redo=True)
    assert sm.path_for(ws, DAY).read_bytes() == first
    assert b"captured_at" not in first


def test_a_day_with_no_verdict_stops(ws):
    sf.write_workspace(ws)
    (ws / "snapshots" / DAY / "verdict" / "summary.json").unlink()
    with pytest.raises(sm.StallError, match="no verdict of record"):
        sm.run(ws, DAY)


def test_the_cli_checks_and_shows(ws, capsys):
    sf.write_day(ws, [hung()] + peers())
    assert cli.main(["stalls", "check", "--workspace", str(ws), "--day", DAY]) == 0
    out = capsys.readouterr().out
    assert "1 stall, 0 restarts, 0 single signs" in out and "oak-decode-1 stalled" in out
    assert cli.main(["stalls", "show", "--workspace", str(ws), "--day", DAY,
                     "--pool", sf.POOL]) == 0
    out = capsys.readouterr().out
    assert "[stall]" in out and "no_progress 03:10:30 to 03:15:30" in out
    assert "time      " in out and "03:12:00" in out
    assert cli.main(["stalls", "show", "--workspace", str(ws), "--day", "2026-11-13"]) == 1


# --------------------------------------------------------------------------- #
# Stored kube and log evidence
# --------------------------------------------------------------------------- #


def test_a_termination_inside_the_day_in_pods_json_adds_a_restart(ws):
    sf.write_day(ws, [sf.Server("oak-decode-1"), sf.Server("oak-decode-2")])
    sf.pods_json(ws, {"oak-decode-1": {"finished": sf.stamp(DAY, "09:30:10"),
                                       "reason": "OOMKilled", "exit": 137},
                      "oak-decode-2": {"finished": "2026-11-13T22:00:00Z"}})
    _doc, p = check(ws)
    (ev,) = p["events"]
    assert ev["pod"] == "oak-decode-1" and ev["kind"] == "restart"
    assert ev["signs"][0]["at"] == "09:30:00"
    assert "OOMKilled, exit code 137" in ev["signs"][0]["how"]
    assert ev["node"] == "node-7"
    pods = [s for s in ev["sources"] if s["what"] == "pods.json"][0]
    assert pods["pod"]["containers"][0]["restart_count"] == 1
    assert pods["pod"]["probes"]["vllm"]["livenessProbe"] == {"periodSeconds": 10,
                                                              "failureThreshold": 3}
    assert p["signs_known"]["restart"] == "checked from the series and pods.json"


def test_a_late_capture_says_not_collected(ws):
    sf.write_day(ws, [hung()] + peers())
    sf.not_collected(ws, [{"what": "cluster-config", "why": "captured late", "pool": "_cluster"},
                          {"what": "logs", "why": "captured late", "pool": "_cluster"}])
    _doc, p = check(ws)
    (ev,) = p["events"]
    src = {s["what"]: s for s in ev["sources"]}
    assert src["pods.json"]["not collected"] == "captured late"
    assert src["events.json"]["not collected"] == "captured late"
    assert src["log tail"]["not collected"] == "captured late"
    assert p["signs_known"]["restart"].startswith("checked from the series only")


def test_the_logs_and_events_that_name_the_pod_are_kept(ws):
    sf.write_day(ws, [hung()] + peers())
    sf.pods_json(ws, {"oak-decode-1": {"ip": "10.9.9.9"}})
    sf.events_json(ws, [{"involvedObject": {"name": "oak-decode-1"}, "type": "Warning",
                         "reason": "Unhealthy", "message": "Liveness probe failed",
                         "lastTimestamp": sf.stamp(DAY, "03:17:00")},
                        {"involvedObject": {"name": "oak-decode-2"}, "type": "Normal",
                         "reason": "Pulled", "message": "x"}])
    sf.log_tail(ws, "decode", "oak-decode-1", [
        f"{DAY}T01:00:00.000000001Z INFO fine",
        f"{DAY}T03:12:00.123456789Z WARNING No available shared memory broadcast block found",
        f"{DAY}T05:00:00Z INFO later"])
    sf.log_tail(ws, "epp", "oak-epp-abc12-xyz34", [
        f"{DAY}T03:11:00Z error picking 10.9.9.9:8000 timed out",
        f"{DAY}T03:11:05Z other 10.0.0.77:8000",
        f"{DAY}T09:00:00Z later 10.9.9.9"], container="epp")
    _doc, p = check(ws)
    (ev,) = p["events"]
    src = {s["what"]: s for s in ev["sources"]}
    assert src["events.json"]["lines"] == [
        f"{DAY}T03:17:00Z Warning Unhealthy: Liveness probe failed"]
    log = src["log tail"]
    assert log["path"] == f"snapshots/{DAY}/logs/oak/decode/oak-decode-1.vllm.log"
    assert len(log["lines"]) == 1 and "shared memory" in log["lines"][0]
    assert log["hang_lines"][0]["message"] == "shared memory broadcast wait"
    assert src["router log tail"]["lines"] == [f"{DAY}T03:11:00Z error picking 10.9.9.9:8000 "
                                               "timed out"]


def test_pods_the_peer_group_left_out_point_to_their_stall_events(ws):
    sf.write_day(ws, [hung()] + peers())
    pg = ws / "snapshots" / DAY / "verdict" / sf.POOL / "peer_group" / "findings.json"
    pg.parent.mkdir(parents=True)
    pg.write_text(json.dumps({"trust": {"pods_excluded_scrape": [
        {"pod": "oak-decode-1", "coverage": 0.9}, {"pod": "oak-decode-3", "coverage": 0.95}]}}))
    doc, p = check(ws)
    assert p["peer_group_dropped"] == [
        {"pod": "oak-decode-1", "events": [{"kind": "stall", "start": "03:10:30",
                                            "end": "03:19:00"}]},
        {"pod": "oak-decode-3", "events": [], "note": "no stall sign found for it"}]
    text = "\n".join(sm.show_lines(doc))
    assert ("the peer group left oak-decode-1 out (low scrape coverage); stall check: stall "
            "03:10 to 03:19") in text


def test_a_pod_that_was_not_the_sample_says_so(ws):
    sf.write_day(ws, [hung()] + peers())
    sf.log_tail(ws, "decode", "oak-decode-2", [f"{DAY}T03:12:00Z fine"])
    _doc, p = check(ws)
    src = {s["what"]: s for s in p["events"][0]["sources"]}
    assert src["log tail"]["not collected"] == "not the sample pod (the sample was oak-decode-2)"


# --------------------------------------------------------------------------- #
# Flags
# --------------------------------------------------------------------------- #


def _signals(ws, doc, turned_on=()):
    kw = dict(ws=ws, path=sm.path_for(ws, DAY), snap_id=DAY, cluster_id="madeup",
              pool_id=sf.POOL, watch=signals.load_watch_only(ws))
    return signals.stall_signals(doc, turned_on=turned_on, **kw)


def test_stall_flags_are_watch_only_until_turned_on_and_name_no_pod(ws):
    flat = sf.between("06:00:00", "06:05:00")
    servers = [sf.Server("oak-decode-1", gen=lambda t: 0.0 if flat(t) else 100.0,
                         resets=[sf.hms("06:05:00")]), hung("oak-decode-2")] + peers(2, start=3)
    sf.write_day(ws, servers)
    doc, _ran = sm.run(ws, DAY)
    (s,) = _signals(ws, doc)
    assert s["key"] == {"source": "stalls", "kind": "stall", "role": "decode", "pool": "oak",
                        "cluster": "madeup"}
    assert "oak-decode" not in json.dumps(s["key"]) and "oak-decode" not in s["key_text"]
    assert s["level"] == "incident" and s["watch_only"] is True
    assert s["watch_why"] == signals.NEW_SOURCES["stalls"]
    assert s["pods"] == ["oak-decode-1", "oak-decode-2"] and len(s["windows"]) == 2
    (on,) = _signals(ws, doc, turned_on=["stalls"])
    assert on["watch_only"] is False and on["fingerprint"] == s["fingerprint"]
    (ws / "rules").mkdir(parents=True, exist_ok=True)
    (ws / "rules" / "watch-only.yaml").write_text(yaml.safe_dump({"turned_on": ["stalls"]}))
    assert signals.load_turned_on(ws) == {"stalls"}


def test_a_per_pool_watch_only_entry_silences_one_kind(ws):
    sf.write_day(ws, [hung(), sf.Server("oak-decode-2", gone=sf.between("05:00:00", "05:00:30"),
                                        resets=[sf.hms("05:00:30")])] + peers(1, start=3))
    doc, _ran = sm.run(ws, DAY)
    (ws / "rules").mkdir(parents=True, exist_ok=True)
    (ws / "rules" / "watch-only.yaml").write_text(yaml.safe_dump({
        "turned_on": ["stalls"],
        "pools": {"oak": [{"source": "stalls", "id": "restart", "why": "Avery: expected"}]}}))
    got = {s["key"]["kind"]: s for s in _signals(ws, doc, turned_on=["stalls"])}
    assert got["stall"]["watch_only"] is False and got["stall"]["level"] == "incident"
    assert got["restart"]["watch_only"] is True and got["restart"]["level"] == "warn"
    assert got["restart"]["watch_why"] == "Avery: expected"


def test_signals_build_reads_the_stall_file(ws):
    sf.write_day(ws, [hung()] + peers())
    sm.run(ws, DAY)
    doc = signals.build(ws, DAY)
    assert doc["pools"][sf.POOL]["inputs"]["stalls"]["file"].endswith("verdict/stalls.json")
    stall = [s for s in doc["signals"] if s["source"] == "stalls"]
    assert len(stall) == 1 and stall[0]["watch_only"] is True
    assert "stalled 03:10 to 03:19 UTC" in stall[0]["summary"]


# --------------------------------------------------------------------------- #
# The tick, the daily view and the page
# --------------------------------------------------------------------------- #


def _tick(ws, lines):
    from ascender import tick
    from detectors.core import scope
    return tick.process_day(ws, DAY, cluster=scope.load_cluster(ws / "cluster.yaml"),
                            at="2026-11-15T01:00:00Z", out=lines.append)


def test_the_tick_runs_the_stall_check_after_the_tier_check(ws):
    sf.write_day(ws, [hung()] + peers())
    lines: list[str] = []
    res = _tick(ws, lines)
    tiers_at = next(i for i, x in enumerate(lines) if x.startswith("  tiers "))
    stalls_at = next(i for i, x in enumerate(lines) if x.startswith("  stalls "))
    assert stalls_at > tiers_at
    assert ("  stalls oak: 1 stall, 0 restarts, 0 single signs; 1 stall flag(s); servers 3 "
            "decode") in lines
    assert sm.path_for(ws, DAY).is_file() and res["watch_only"] >= 1
    view = (ws / "views" / f"{DAY}.md").read_text(encoding="utf-8")
    assert "- Stalls (only for watching): 1 stall, 0 restarts, 0 single signs." in view
    assert "  - oak-decode-1 stalled 03:10 to 03:19 UTC" in view


def test_a_bad_stalls_yaml_stops_only_the_stall_check(ws):
    sf.write_day(ws, [hung()] + peers())
    (ws / "stalls.yaml").write_text("defaults: {gap_steps: 0}\n")
    lines: list[str] = []
    res = _tick(ws, lines)
    assert any(x.startswith("  stall check: STOPPED:") for x in lines)
    assert any(p.startswith("stall check:") for p in res["problems"])
    assert (ws / "views" / f"{DAY}.md").is_file()


def test_the_stall_card_shows_each_event_with_its_strip(ws):
    """The Configuration view's JSON (ascender.ui.api.config_view) carries
    each pool's stall check: its day, counts and events, each event's strip
    drawn as SVG (charts.stall_strip), and the words the owner reads."""
    from ascender.ui import api
    from words_check import old_words
    pause = sf.between("08:00:00", "08:03:00")
    sf.write_day(ws, [hung(), sf.Server("oak-decode-2", gen=lambda t: 0.0 if pause(t) else 100.0)]
                 + peers(1, start=3))
    sm.run(ws, DAY)
    v = api.config_view(ws)["rules"]
    w = v["watching"][sf.POOL]
    s = w["stalls"]
    assert s["day"] == DAY and s["counts"] == {"stall": 1, "restart": 0, "single sign": 1}
    assert [x["kind"] for x in s["events"]] == ["stall", "single sign"]
    assert sum(1 for x in s["events"] if x.get("flag")) == 1
    assert "oak-decode-1 stalled 03:10 to 03:19 UTC" in s["events"][0]["text"]
    strips = [x["strip_svg"] for x in s["events"]]
    assert len(strips) == 2 and all(x.startswith('<svg class="strip"') for x in strips)
    assert 'class="gap"' in strips[0]
    assert all('class="run"' in x and 'class="tok"' in x and "style=" not in x for x in strips)
    assert s["on"] is False                # watch only: not in turned_on
    assert {"slo", "shape", "tiers", "stalls", "routers"} <= set(w)
    assert old_words(" ".join([s.get("words") or ""] + [x["text"] for x in s["events"]])) == []


def test_the_watched_checks_come_as_cards_with_their_words(ws):
    """"Also watched every day" (api.watch_cards): one card per check, with
    its status words, figures, lines and strips drawn as SVG."""
    from ascender.ui import api
    pause = sf.between("08:00:00", "08:03:00")
    sf.write_day(ws, [hung(), sf.Server("oak-decode-2", gen=lambda t: 0.0 if pause(t) else 100.0)]
                 + peers(1, start=3))
    sm.run(ws, DAY)
    rules = api.config_view(ws)["rules"]
    cards = {c["key"]: c for c in rules["watch_cards"][sf.POOL]}
    assert list(cards) == ["slo", "shape", "tiers", "stalls", "routers"]
    st = cards["stalls"]
    assert (st["title"], st["kind"], st["status"]) == ("Stalls", "crit", "1 flagged")
    assert [f["n"] for f in st["figures"]] == [1, 0, 1]
    assert "oak-decode-1 stalled 03:10 to 03:19 UTC" in st["lines"][0]["text"]
    assert st["lines"][1]["kind"] == "none"                     # a single sign
    assert all(x["svg"].startswith('<svg class="strip"') for x in st["lines"])
    assert st["on"] is False and st["foot"] == f"Checked {DAY} · 30 s steps"
    assert "ascender stalls show" in rules["watch_help"]
    for c in cards.values():
        assert c["kind"] in ("ok", "warn", "crit", "none") and c["status"]


def test_a_check_with_no_day_says_not_checked():
    from ascender.ui import api
    cards = api.watch_cards({"slo": {"listed": True, "goals": 0}, "shape": {},
                             "routers": {"day": DAY, "why": "no router metrics"}})
    assert [(c["key"], c["kind"], c["status"]) for c in cards] == [
        ("slo", "none", "not checked"), ("shape", "none", "not checked"),
        ("routers", "none", "not known")]
    assert cards[2]["words"] == f"{DAY}: no router metrics"


def test_a_pool_not_known_shows_why_on_its_card(ws):
    from ascender.ui import api
    sf.write_day(ws, [])
    sm.run(ws, DAY)
    s = api.config_view(ws)["rules"]["watching"][sf.POOL]["stalls"]
    assert s["day"] == DAY and "no servers that day" in s["why"]


def test_the_words_a_person_reads_say_flag_and_finding(ws):
    from words_check import old_words
    sf.write_day(ws, [hung()] + peers(), errors=lambda t: 0.5)
    doc, _ran = sm.run(ws, DAY)
    text = "\n".join(sm.lines(doc) + sm.show_lines(doc))
    assert old_words(text) == []
