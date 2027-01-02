"""Room at peak (ascender/room.py) and the "one server fewer" lead it gates
(ascender/sim/capacity.py), on made-up series: pool oak, from tier_fakes.

Each made-up day has the role's busiest 5 minutes at 10:00, where every
server runs 4 requests (1 the rest of the day), and each role's first
server runs 10 for one step at 03:00. No real names, no real data, no network.
"""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import room, steps as st
from ascender.cases import stages
from ascender.sim import capacity as CAP

import tier_fakes as tf

DAY = tf.DAY
H = 3600
PEAK = (10 * H, 10 * H + 300)
ROLE = "llm_d_ai_role"
LATENCY = "vllm:time_to_first_token_seconds (role decode) p95"


def in_peak(t):
    return PEAK[0] <= t < PEAK[1]


def pods(role, n):
    return [f"oak-{role}-{i}" for i in range(n)] if role != room.ALL else \
        [f"oak-server-{i}" for i in range(n)]


def lab(pod, role, **more):
    out = {"namespace": tf.NS, "pod": pod}
    if role != room.ALL:
        out[ROLE] = role
    return dict(out, **more)


def write_day(ws, *, roles=(("prefill", 3), ("decode", 3)), kv=0.4, waiting=None,
              preempt=0.0, load=None, skip=(), no_series=(), goals="met"):
    """Stored day of a made-up pool. kv: KV cache use per server at the
    peak (0.1 elsewhere), or {pod: value}. waiting: {pod: requests waiting
    for capacity at the peak}. preempt: preemptions per step at the peak, on
    every server. load: {pod: requests running at the peak} (else 4).
    skip: metrics not stored. no_series: (metric, pod) pairs with no series,
    while the other servers have theirs. goals: the latency goal's result, or None for
    a pool with no goal, or "no file"."""
    tf.write_cluster(ws)
    tf.write_verdict(ws, DAY, [tf.EPP])
    servers = [(p, r) for r, n in roles for p in pods(r, n)]
    series = {room.RUNNING: [], room.KV: [], room.WAITING: [], room.PREEMPT: []}
    for p, r in servers:
        at_peak = (load or {}).get(p, 4.0)
        series[room.RUNNING].append(tf.gauge(DAY, lab(p, r), lambda t, a=at_peak, p=p: (
            a if in_peak(t) else 10.0 if (p.endswith("-0") and t == 3 * H) else 1.0)))
        k = kv.get(p, 0.1) if isinstance(kv, dict) else kv
        series[room.KV].append(tf.gauge(DAY, lab(p, r), lambda t, k=k: k if in_peak(t) else 0.1))
        w = (waiting or {}).get(p, 0.0)
        series[room.WAITING].append(tf.gauge(DAY, lab(p, r, reason="capacity"),
                                             lambda t, w=w: w if in_peak(t) else 0.0))
        series[room.WAITING].append(tf.gauge(DAY, lab(p, r, reason="deferred"),
                                             lambda t: 7.0))
        series[room.PREEMPT].append(tf.counter(DAY, lab(p, r),
                                               lambda t: preempt if in_peak(t) else 0.0))
    for metric, rows in series.items():
        if metric not in skip:
            tf.write_series(ws, DAY, st.folder(metric), [
                r for r in rows if (metric, r[0]["pod"]) not in no_series])
    if goals == "no file":
        return
    rows = [] if goals is None else [{
        "id": "ttft-p95", "metric": LATENCY, "target": "< 2 s",
        "result": "not known" if goals == "not known" else "met",
        "sets": {"peak": {"result": goals}}}]
    (ws / "snapshots" / DAY / "verdict" / "goals.json").write_text(json.dumps(
        {"pools": {tf.POOL: {"goals": rows}}}), encoding="utf-8")


def roles_of(ws, **kw):
    return room.find_day(ws, DAY, **kw)["pools"][tf.POOL]["roles"]


@pytest.fixture
def ws(tmp_path):
    return tmp_path / "ws"


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def test_each_role_with_spare_room_at_its_busiest_time_says_room(ws):
    write_day(ws)
    roles = roles_of(ws)
    assert sorted(roles) == ["decode", "prefill"]
    for a in roles.values():
        assert a["answer"] == room.ROOM
        assert a["servers"] == 3
        assert a["window"]["start_text"] == f"{DAY} 10:00"
        assert a["window"]["end_text"] == f"{DAY} 10:05"
        n = a["numbers"]
        # 4 requests per server on 3 servers is 6 on 2; one server ran 10
        assert n["load_per_server"] == {"now": 4.0, "one_fewer": 6.0,
                                        "most_one_server_ran": 10.0, "limit": 8.0}
        assert n["kv_cache_use"] == {"now": 0.4, "one_fewer": 0.6, "limit": 0.8}
        assert n["capacity_waiting"]["most"] == 0
        assert n["preemptions"]["count"] == 0
        assert n["latency_goals"] == [{"id": "ttft-p95", "result": "met",
                                       "where": "the busiest hour"}]
    doc = room.find_day(ws, DAY)
    files = doc["pools"][tf.POOL]["files"]
    assert f"snapshots/{DAY}/series/vllm_kv_cache_usage_perc" in files
    assert f"snapshots/{DAY}/verdict/goals.json" in files
    assert doc["pools"][tf.POOL]["settings"]["kv_max"] == 0.8


def test_kv_cache_use_with_one_server_fewer_over_the_level_is_no_room(ws):
    # 0.6 on 3 servers is 0.9 on 2: the cache space a server holds is lost
    write_day(ws, kv=0.6)
    a = roles_of(ws)["decode"]
    assert a["answer"] == room.NO_ROOM
    assert any("KV cache use 90% per server with one fewer" in w for w in a["why"])


def test_load_waiting_preemptions_and_a_missed_goal_each_say_no_room(ws):
    write_day(ws, load={p: 6.0 for p in pods("decode", 3)})
    a = roles_of(ws)["decode"]
    assert a["answer"] == room.NO_ROOM and "9.0 requests running per server" in a["why"][0]
    assert roles_of(ws)["prefill"]["answer"] == room.ROOM
    write_day(ws, preempt=1.0)
    assert any("preemptions in the window" in w for w in roles_of(ws)["prefill"]["why"])
    write_day(ws, goals="missed")
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.NO_ROOM
    assert a["why"] == ["latency goal missed: ttft-p95 (in the busiest hour)"]


@pytest.mark.parametrize("metric", [room.KV, room.WAITING, room.PREEMPT])
def test_a_missing_input_is_cant_tell_never_room(ws, metric):
    write_day(ws, skip=(metric,))
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.CANT_TELL
    assert any(st.folder(metric) in w for w in a["why"])


@pytest.mark.parametrize("metric, words", [(room.KV, "KV cache use"),
                                           (room.WAITING, "capacity waiting"),
                                           (room.PREEMPT, "preemptions")])
def test_a_server_with_no_series_of_an_input_is_cant_tell_never_room(ws, metric, words):
    # The server left out could be the busy one, so the others' numbers
    # alone never say room.
    quiet = pods("prefill", 3)[1]
    write_day(ws, no_series=((metric, quiet),))
    roles = roles_of(ws)
    assert roles["prefill"]["answer"] == room.CANT_TELL
    assert roles["prefill"]["why"] == [f"{words} not read for 1 of the role's 3 servers in "
                                       f"the window: {quiet}"]
    assert roles["decode"]["answer"] == room.ROOM


def test_a_level_over_on_the_servers_read_is_still_no_room(ws):
    quiet = pods("prefill", 3)[1]
    write_day(ws, kv=0.6, no_series=((room.KV, quiet),))
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.NO_ROOM
    assert any("KV cache use not read for 1" in w for w in a["also_not_read"])


def test_a_pool_with_no_latency_goal_or_no_goal_check_is_cant_tell(ws):
    write_day(ws, goals=None)
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.CANT_TELL
    assert a["why"] == ["the pool has no latency goal in objective.yaml"]
    write_day(ws, goals="not known")
    assert roles_of(ws)["prefill"]["answer"] == room.CANT_TELL
    (ws / "snapshots" / DAY / "verdict" / "goals.json").unlink()
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.CANT_TELL and "has no goal check" in a["why"][0]


def test_a_role_with_one_server_never_has_room(ws):
    write_day(ws, roles=(("prefill", 1), ("decode", 3)))
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.NO_ROOM and a["servers"] == 1
    assert "can't lose one" in a["why"][0]
    assert roles_of(ws)["decode"]["answer"] == room.ROOM


def test_uneven_load_with_no_spare_room_is_no_room(ws):
    # One server carries the work and its requests wait; the others look
    # idle. That is uneven load, not a server to spare.
    busy = pods("prefill", 3)[0]
    write_day(ws, kv={busy: 0.95}, waiting={busy: 3.0},
              load={busy: 9.0, **{p: 0.5 for p in pods("prefill", 3)[1:]}})
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.NO_ROOM
    assert any("waited for capacity" in w for w in a["why"])


def test_a_pool_with_no_split_is_judged_as_one_role(ws):
    write_day(ws, roles=((room.ALL, 4),))
    roles = roles_of(ws)
    assert list(roles) == [room.ALL]
    assert roles[room.ALL]["answer"] == room.ROOM and roles[room.ALL]["servers"] == 4


def test_the_levels_are_the_owner_s_settings_in_windows_yaml(ws):
    write_day(ws)
    (ws / "windows.yaml").write_text(yaml.safe_dump({
        "busy": {"defaults": {"min_length": "5m"}},
        "room": {"defaults": {"kv_max": 0.5}, "pools": {tf.POOL: {"load_max": 0.9}}}}))
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.NO_ROOM            # 0.6 with one fewer, over 0.5
    doc = room.find_day(ws, DAY)
    assert doc["pools"][tf.POOL]["settings"]["kv_max"] == 0.5
    assert doc["pools"][tf.POOL]["settings"]["load_max"] == 0.9
    assert doc["config"]["sha256"]
    assert "windows.yaml" in doc["pools"][tf.POOL]["files"]
    (ws / "windows.yaml").write_text(yaml.safe_dump({"room": {"defaults": {"kv_max": 2}}}))
    with pytest.raises(room.RoomError, match="room.defaults.kv_max"):
        room.find_day(ws, DAY)
    (ws / "windows.yaml").write_text(yaml.safe_dump({"room": {"defaults": {"spare": 1}}}))
    with pytest.raises(room.RoomError, match="not a setting"):
        room.find_day(ws, DAY)
    (ws / "windows.yaml").write_text(yaml.safe_dump({"room": {"defaults": {"window": "7s"}}}))
    with pytest.raises(room.RoomError, match="window"):
        room.find_day(ws, DAY)


def test_the_settings_page_shows_the_room_levels(ws):
    from ascender.ui import hand_files
    write_day(ws)
    (ws / "windows.yaml").write_text(yaml.safe_dump({"room": {"pools": {tf.POOL: {
        "kv_max": 0.7}}}}))
    secs = [s for s in hand_files.view(ws, [tf.POOL]) if s["file"] == "windows.yaml"]
    assert len(secs) == 1 and "room-at-peak" in secs[0]["what"]
    assert secs[0]["problem"] is None
    rows = {r["key"]: r for g in secs[0]["groups"] if g["name"] == f"pool {tf.POOL}"
            for r in g["rows"]}
    assert rows["room.kv_max"]["set"] == "this pool" and rows["room.window"]["value"] == "5m"
    assert rows["room.load_max"]["set"] == "default"
    assert "room.window_s" not in rows and "min_length_s" in rows
    (ws / "windows.yaml").write_text(yaml.safe_dump({"room": {"defaults": {"kv_max": 3}}}))
    sec = next(s for s in hand_files.view(ws, [tf.POOL]) if s["file"] == "windows.yaml")
    assert "room.defaults.kv_max" in sec["problem"]


def test_the_command_reads_the_day_and_writes_nothing(ws, capsys):
    from ascender import cli
    write_day(ws)
    before = sorted((p, p.stat().st_mtime_ns) for p in ws.rglob("*"))
    assert cli.main(["room", "--workspace", str(ws), "--day", DAY]) == 0
    out = capsys.readouterr().out
    assert f"{tf.POOL} prefill servers (3): room at {DAY} 10:00-10:05 UTC" in out
    assert "nothing is sent or written" in out
    assert cli.main(["room", "--workspace", str(ws), "--day", DAY, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == room.SCHEMA
    assert cli.main(["room", "--workspace", str(ws), "--day", DAY, "--pool", "nope"]) == 1
    assert sorted((p, p.stat().st_mtime_ns) for p in ws.rglob("*")) == before


# --------------------------------------------------------------------------- #
# The lead
# --------------------------------------------------------------------------- #


def _case(*, title="made-up idle prefill"):
    return {"case_id": "F-0001", "title": "Made-up", "pool_id": tf.POOL, "signals": [{
        "fingerprint": "fp-1", "source": "headroom", "title": title, "what": title,
        "key": {"source": "headroom", "entry": "HL-002-prefill-kv-imbalance"},
        "first_seen": DAY, "last_seen": DAY, "days": [DAY], "levels": {DAY: "x"}}]}


def test_one_server_fewer_is_offered_only_for_a_role_with_room(ws):
    write_day(ws, kv={**{p: 0.4 for p in pods("prefill", 3)},
                      **{p: 0.7 for p in pods("decode", 3)}})
    leads = CAP.leads_for(ws, _case())
    assert [x["setting"] for x in leads] == ["one prefill server fewer"]
    assert "the room check on" in leads[0]["saw"] and "prefill servers (3): room" in \
        leads[0]["saw"]
    assert leads[0]["state"] == "open" and leads[0]["cost"] == "simulator"
    from ascender.investigation import sim_check as SC
    assert SC.capacity(leads[0]["setting"]) is not None
    q = stages._question(_case(), ws)
    assert "\"one prefill server fewer\"" in q and "start nothing" in q
    assert "no \"one server fewer\" lead" not in q


def test_an_idle_flag_with_no_room_leads_to_nothing_and_says_why(ws):
    write_day(ws, kv=0.6)
    assert CAP.leads_for(ws, _case()) == []
    q = stages._question(_case(), ws)
    assert "server fewer\" (" not in q
    assert "is no \"one server fewer\" lead: no role has room" in q
    assert f"`ascender room --day {DAY}`" in q


def test_an_idle_flag_on_a_day_not_stored_is_no_lead(ws):
    tf.write_cluster(ws)
    assert CAP.leads_for(ws, _case()) == []
    words = CAP.room_words(CAP.room_for(ws, _case()))
    assert "can't tell: no stored day" in words


def test_a_pool_with_no_split_leads_to_one_server_fewer(ws):
    write_day(ws, roles=((room.ALL, 3),))
    assert [x["setting"] for x in CAP.leads_for(ws, _case())] == ["one server fewer"]


def _keep_spare(ws, spare):
    (ws / "objective.yaml").write_text(yaml.safe_dump({"pools": {tf.POOL: {
        "waste": {"state": "on", "keep_spare": spare}}}}), encoding="utf-8")


def test_a_pool_that_keeps_one_spare_gets_two_fewer_never_one(ws):
    """With 1 kept spare, "one fewer" would take the spare; the lead tests
    two fewer, so a run that holds leaves one spare (#492)."""
    write_day(ws, kv={**{p: 0.4 for p in pods("prefill", 3)},
                      **{p: 0.7 for p in pods("decode", 3)}})
    _keep_spare(ws, {"prefill": 1})
    leads = CAP.leads_for(ws, _case())
    assert [x["setting"] for x in leads] == ["two prefill servers fewer"]
    assert "one server is not needed then and 1 still stays spare" in leads[0]["shows"]
    assert "keeps 1 prefill server spare (keep_spare)" in leads[0]["saw"]
    from ascender.investigation import sim_check as SC
    assert SC.capacity(leads[0]["setting"]) == {"kind": "server-step", "step": -2,
                                                "role": "prefill"}
    _keep_spare(ws, 1)                  # one number for every role
    assert [x["setting"] for x in CAP.leads_for(ws, _case())] == ["two prefill servers fewer"]
    _keep_spare(ws, {"decode": 2})      # another role's spare
    assert [x["setting"] for x in CAP.leads_for(ws, _case())] == ["one prefill server fewer"]


def test_no_lead_when_every_server_it_could_take_is_kept_spare(ws):
    write_day(ws, kv={**{p: 0.4 for p in pods("prefill", 3)},
                      **{p: 0.7 for p in pods("decode", 3)}})
    _keep_spare(ws, {"prefill": 2})     # 3 servers, 2 kept: none can go
    assert CAP.leads_for(ws, _case()) == []


def test_a_pool_with_no_split_keeps_every_role_s_spare(ws):
    write_day(ws, roles=((room.ALL, 4),))
    _keep_spare(ws, {"prefill": 1, "decode": 1})
    assert [x["setting"] for x in CAP.leads_for(ws, _case())] == ["three servers fewer"]


def test_a_waste_key_that_cant_be_read_keeps_one_server_fewer(ws):
    write_day(ws, roles=((room.ALL, 3),))
    _keep_spare(ws, -1)                 # `objective check` names it
    assert [x["setting"] for x in CAP.leads_for(ws, _case())] == ["one server fewer"]
    (ws / "objective.yaml").write_text("pools: [", encoding="utf-8")
    assert [x["setting"] for x in CAP.leads_for(ws, _case())] == ["one server fewer"]


def test_a_finding_with_no_idle_flag_gets_no_room_check(ws):
    write_day(ws)
    assert CAP.room_for(ws, {"pool_id": tf.POOL, "signals": []}) is None
    assert CAP.leads_for(ws, {"pool_id": tf.POOL, "signals": []}) == []
    assert CAP.room_words(None) == ""


# --------------------------------------------------------------------------- #
# What can't be read
# --------------------------------------------------------------------------- #


def test_a_pool_whose_servers_cant_be_told_apart_or_were_not_read_is_cant_tell(ws):
    write_day(ws)
    doc = dict(tf.CLUSTER, pools=tf.CLUSTER["pools"] + [{"id": "elm", "namespace": tf.NS}])
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    p = room.find_day(ws, DAY)["pools"][tf.POOL]
    assert p["roles"] == {} and "cannot be told apart" in p["why"]
    assert any(line.startswith(f"{tf.POOL}: can't tell: the pool shares its namespace")
               for line in room.lines(room.find_day(ws, DAY)))
    tf.write_cluster(ws)
    import shutil
    shutil.rmtree(ws / "snapshots" / DAY / "series" / st.folder(room.RUNNING))
    p = room.find_day(ws, DAY)["pools"][tf.POOL]
    assert p["roles"] == {} and p["why"].startswith("no servers read that day")
    assert "can't tell" in CAP.room_words(CAP.room_for(ws, _case()))


def test_servers_of_neither_role_in_a_split_pool_are_left_out_and_named(ws):
    write_day(ws, roles=(("prefill", 2), ("decode", 2), ("both", 1)))
    p = room.find_day(ws, DAY)["pools"][tf.POOL]
    assert sorted(p["roles"]) == ["decode", "prefill"]
    assert p["notes"] == ["1 server of neither prefill nor decode left out: oak-both-0"]
    assert f"{tf.POOL}: note: 1 server of neither" in "\n".join(room.lines(
        room.find_day(ws, DAY)))


def test_a_window_with_too_few_steps_read_is_cant_tell(ws):
    write_day(ws, kv=0.1)
    (ws / "windows.yaml").write_text(yaml.safe_dump({"room": {"defaults": {
        "window": "1d", "min_read": 1}}}))
    # a calm day whose servers report only until noon: half the day's steps
    rows = [tf.gauge(DAY, lab(p, r), lambda t, p=p: 10.0 if (p.endswith("-0") and t == 3 * H)
                     else 1.0, end_s=12 * H)
            for r, n in (("prefill", 3), ("decode", 3)) for p in pods(r, n)]
    tf.write_series(ws, DAY, st.folder(room.RUNNING), rows)
    a = roles_of(ws)["prefill"]
    assert a["answer"] == room.CANT_TELL
    assert a["why"] == [f"only 1440 of the window's {st.STEPS} steps were read (at least 1 "
                        "of them must be)"]


def test_a_day_not_stored_or_a_pool_not_declared_is_refused_or_cant_tell(ws, capsys):
    from ascender import cli
    tf.write_cluster(ws)
    with pytest.raises(room.RoomError, match="no stored day"):
        room.find_day(ws, DAY)
    assert cli.main(["room", "--workspace", str(ws), "--day", DAY]) == 1
    assert "STOPPED: no stored day" in capsys.readouterr().out
    write_day(ws)
    other = dict(_case(), pool_id="elm")
    assert "is not in cluster.yaml" in CAP.room_for(ws, other)["why"]
    (ws / "windows.yaml").write_text("room: [unclosed\n")
    assert "could not run" in CAP.room_for(ws, _case())["why"]
    with pytest.raises(room.RoomError, match="not YAML"):
        room.load_config(ws)


def test_servers_fixed_offers_no_server_fewer_and_says_why(ws):
    """`servers: fixed` (#491): the number of servers may not change, so a
    role with room is no "one server fewer" lead, and the question says so."""
    write_day(ws, kv={**{p: 0.4 for p in pods("prefill", 3)},
                      **{p: 0.7 for p in pods("decode", 3)}})
    (ws / "objective.yaml").write_text(yaml.safe_dump({"pools": {tf.POOL: {
        "waste": {"state": "on", "servers": "fixed"}}}}), encoding="utf-8")
    assert CAP.leads_for(ws, _case()) == []
    q = stages._question(_case(), ws)
    assert "server fewer\" (" not in q
    assert "says `servers: fixed`" in q and "no \"one server fewer\" lead" in q
    (ws / "objective.yaml").write_text(yaml.safe_dump({"pools": {tf.POOL: {
        "waste": {"state": "on", "servers": "may-change"}}}}), encoding="utf-8")
    assert [x["setting"] for x in CAP.leads_for(ws, _case())] == ["one prefill server fewer"]
    assert "servers: fixed" not in stages._question(_case(), ws)


def test_servers_fixed_is_read_for_the_finding_s_own_pool(ws):
    write_day(ws, roles=((room.ALL, 3),))
    (ws / "objective.yaml").write_text(yaml.safe_dump({"pools": {tf.POOL: {
        "waste": {"state": "on", "servers": "fixed"}}}}), encoding="utf-8")
    assert CAP.servers_fixed(ws, tf.POOL) and not CAP.servers_fixed(ws, "nope")
    assert CAP.leads_for(ws, _case()) == []


# --------------------------------------------------------------------------- #
# The room flag (#492): a role with room raises a flag about waste
# --------------------------------------------------------------------------- #


def _room_flags(ws):
    from ascender import signals
    doc = signals.build(ws, DAY)
    return doc, [s for s in doc["signals"] if s["source"] == "room"]


def test_a_role_with_room_raises_a_flag_and_no_room_raises_none(ws):
    from ascender import signals
    write_day(ws, kv={**{p: 0.4 for p in pods("prefill", 3)},
                      **{p: 0.7 for p in pods("decode", 3)}})
    doc, flags = _room_flags(ws)
    (s,) = flags                           # decode: 0.7 on 3 is 1.05 on 2, no room
    assert s["key"] == {"source": "room", "role": "prefill", "pool": tf.POOL,
                        "cluster": s["cluster_id"]}
    assert s["fingerprint"] == signals.fingerprint(s["key"])
    assert s["level"] == "open" and not s["watch_only"]
    assert s["title"] == "Prefill servers have room for one fewer at their busiest time"
    assert s["value"] == 3 and s["window"]["start_text"] == f"{DAY} 10:00"
    assert "prefill servers (3): room" in s["summary"]
    assert {e["file"] for e in s["evidence"]} >= {
        f"snapshots/{DAY}/series/vllm_kv_cache_usage_perc", f"snapshots/{DAY}/verdict/goals.json"}
    assert doc["pools"][tf.POOL]["inputs"]["room"]["check"] == "ascender room"


def test_can_t_tell_raises_no_flag(ws):
    write_day(ws, skip=(room.KV,))
    assert {a["answer"] for a in roles_of(ws).values()} == {room.CANT_TELL}
    assert _room_flags(ws)[1] == []


def test_a_pool_with_no_split_raises_one_flag_for_all_servers(ws):
    write_day(ws, roles=((room.ALL, 3),))
    (s,) = _room_flags(ws)[1]
    assert s["key"]["role"] == room.ALL
    assert s["title"] == "All servers have room for one fewer at their busiest time"


def test_the_room_flag_is_about_waste_and_an_idle_server_flag(ws):
    """It links to waste: the pool's waste key decides whether it opens a
    finding (no_goal), and its finding gets the "one server fewer" lead."""
    from ascender.cases import no_goal
    write_day(ws, kv={**{p: 0.4 for p in pods("prefill", 3)},
                      **{p: 0.7 for p in pods("decode", 3)}})
    (s,) = _room_flags(ws)[1]
    assert no_goal.about_waste(s, {}) is True
    assert no_goal.monitoring_gap(s, {}) is False
    case = {"case_id": "F-0001", "title": "Made-up", "pool_id": tf.POOL, "signals": [
        dict(s, first_seen=DAY, last_seen=DAY, days=[DAY])]}
    assert CAP.has_problem(case)
    assert [x["setting"] for x in CAP.leads_for(ws, case)] == ["one prefill server fewer"]
    assert CAP.room_for(ws, case)["titles"] == [f"the room flag {s['title']}"]


def test_servers_fixed_or_every_server_kept_spare_only_watches(ws):
    from ascender import signals
    write_day(ws, roles=(("prefill", 3), ("decode", 3)))

    def waste(**w):
        (ws / "objective.yaml").write_text(yaml.safe_dump({"pools": {tf.POOL: {
            "waste": {"state": "on", **w}}}}), encoding="utf-8")
        return {s["key"]["role"]: s for s in _room_flags(ws)[1]}

    got = waste(servers="fixed")
    assert sorted(got) == ["decode", "prefill"]
    assert all(s["watch_only"] and s["watch_why"] == signals.ROOM_FIXED_WHY
               for s in got.values())
    got = waste(keep_spare={"decode": 2})      # 2 kept of 3: none can go
    assert got["decode"]["watch_why"] == signals.ROOM_SPARE_WHY
    assert not got["prefill"]["watch_only"]
    got = waste(keep_spare=1)                  # 1 kept of 3: one can still go
    assert not any(s["watch_only"] for s in got.values())


def test_the_owner_can_make_one_role_s_room_flag_watch_only(ws):
    write_day(ws, roles=(("prefill", 3), ("decode", 3)))
    (ws / "rules").mkdir(parents=True, exist_ok=True)
    (ws / "rules" / "watch-only.yaml").write_text(yaml.safe_dump({"pools": {tf.POOL: [
        {"source": "room", "id": "decode", "why": "Avery keeps decode as it is"}]}}))
    got = {s["key"]["role"]: s for s in _room_flags(ws)[1]}
    assert got["decode"]["watch_why"] == "Avery keeps decode as it is"
    assert not got["prefill"]["watch_only"]


def test_a_room_check_that_can_t_run_leaves_the_other_flags(ws):
    write_day(ws)
    (ws / "windows.yaml").write_text("room: [unclosed\n")
    doc, flags = _room_flags(ws)
    assert flags == []
    assert "the room check could not run" in doc["pools"][tf.POOL]["inputs"]["room"]["why"]
