"""The router check's flags (source `routers`, watch-only until turned on),
the daily view, the page card, the CLI and the tick step. Made-up days in
tmp_path only."""
from __future__ import annotations

import json

import pytest

import router_fakes as rf
from ascender import routers, signals, view
from ascender.ui import api, data
from detectors.core import scope

A1, B1, B2 = "epp-a/epp-a-1", "epp-b/epp-b-1", "epp-b/epp-b-7"
T = rf.at("10:00")


@pytest.fixture
def ws(tmp_path):
    rf.write_cluster(tmp_path)
    return tmp_path


def _gap_day(ws, day=rf.DAY, to=B1):
    # A stops at T, the new router starts 3 minutes later: a gap
    rf.write_day(ws, day, {A1: lambda i: 20.0 if i < T else 0.0,
                           to: lambda i: 20.0 if i >= T + 6 else 0.0})
    routers.run(ws, day, redo=True)


def _router_sigs(ws, day=rf.DAY):
    doc = signals.build(ws, day)
    return [s for s in doc["signals"] if s["source"] == "routers"], doc


def test_routers_is_a_new_source_watch_only_until_turned_on(ws):
    assert "routers" in signals.SOURCES and "routers" in signals.NEW_SOURCES
    _gap_day(ws)
    sigs, doc = _router_sigs(ws)
    assert [s["kind"] for s in sigs] == ["gap"]
    s = sigs[0]
    assert s["watch_only"] is True and "turned_on: [routers]" in s["watch_why"]
    assert not signals.opens_case(s)
    assert doc["pools"][rf.POOL]["inputs"]["routers"]["file"].endswith("verdict/routers.json")
    (ws / "rules").mkdir()
    (ws / "rules" / "watch-only.yaml").write_text("turned_on: [routers]\n", encoding="utf-8")
    assert signals.load_turned_on(ws) == {"routers"}
    sigs, _doc = _router_sigs(ws)
    assert sigs[0]["watch_only"] is False and signals.opens_case(sigs[0])


def test_the_fingerprint_holds_no_router_or_pod_name(ws):
    _gap_day(ws)
    s1 = _router_sigs(ws)[0][0]
    assert s1["key"] == {"source": "routers", "kind": "gap", "pool": rf.POOL,
                         "cluster": "madeup"}
    assert "epp-" not in s1["key_text"] and A1 in s1["routers"]
    # another day, after a rollout: new pod names, same cause, same flag
    _gap_day(ws, day="2026-11-15", to=B2)
    s2 = _router_sigs(ws, "2026-11-15")[0][0]
    assert s2["fingerprint"] == s1["fingerprint"] and B2 in s2["routers"]


def test_clean_takeovers_raise_no_flag(ws):
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, T), (B1, T, rf.STEPS)]))
    routers.run(ws, rf.DAY)
    assert _router_sigs(ws)[0] == []


def test_a_pool_onboarding_gets_its_routers_json_but_no_flag(ws):
    _gap_day(ws)
    summary = ws / "snapshots" / rf.DAY / "verdict" / "summary.json"
    doc = json.loads(summary.read_text())
    doc["pools"][rf.POOL]["onboarding"] = {"why": "onboarding: no fit yet"}
    summary.write_text(json.dumps(doc))
    assert routers.path_for(ws, rf.DAY).is_file()
    assert _router_sigs(ws)[0] == []


def test_the_daily_view_lists_each_takeover(ws):
    _gap_day(ws)
    text = view.build(ws, rf.DAY)
    assert "- Routers (failover): 1 takeover(s), 0 clean, 1 rough" in text
    assert f"10:03:00 UTC {A1} -> {B1} (other EPP): 180 s with no router" in text


def test_the_page_card_shows_takeovers_standby_and_watch_only(ws):
    _gap_day(ws)
    signals.write(ws, signals.build(ws, rf.DAY))
    st = data._router_status(ws, rf.POOL, [rf.DAY], [], [], False)
    assert st["day"] == rf.DAY and st["summary"]["rough"] == 1
    assert st["standby"] == [A1]
    assert st["on"] is False                                   # watch only
    assert [t["verdict"] for t in st["takeovers"]] == ["rough"]
    assert A1 in st["takeovers"][0]["text"]
    lanes = st["lanes"]
    assert lanes["check"] == "routers" and [ln["name"] for ln in lanes["lines"]] == [A1, B1]
    assert len(lanes["marks"]) == 1


def test_the_page_card_with_no_check_yet(ws):
    st = data._router_status(ws, rf.POOL, [rf.DAY], [], [], False)
    assert st["day"] is None


def test_the_watching_panel_has_a_router_card(ws):
    _gap_day(ws)
    w = data._watching(ws, [rf.DAY], [rf.POOL], {}, set(), [])
    assert w[rf.POOL]["routers"]["day"] == rf.DAY
    assert len(w[rf.POOL]) == 5
    # the lanes: one line per router at its own height, a tick at the takeover
    lanes = w[rf.POOL]["routers"]["lanes"]
    assert len(lanes["lines"]) == 2 and len(lanes["marks"]) == 1
    assert len({p["value"] for ln in lanes["lines"] for p in ln["points"]}) == 2
    # The Configuration view's JSON carries the card, its lanes drawn.
    shown = api.config_view(ws, {})["rules"]["watching"][rf.POOL]["routers"]
    assert shown["day"] == rf.DAY and shown["standby"] == [A1]
    svg = shown["lanes"]["svg"]
    assert '<svg class="ev"' in svg and 'class="ev-mark"' in svg
    assert svg.count('class="ev-name"') == 2 and 'class="ev-line"' in svg


def test_cli_check_and_show(ws, capsys):
    from ascender import cli
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, T), (B1, T, rf.STEPS)]))
    assert cli.main(["routers", "check", "--workspace", str(ws), "--day", rf.DAY]) == 0
    out = capsys.readouterr().out
    assert "Router check for 2026-11-14:" in out and f"{A1} -> {B1}" in out
    assert cli.main(["routers", "check", "--workspace", str(ws), "--day", rf.DAY,
                     "--pool", "pool-z"]) == 1
    assert cli.main(["routers", "show", "--workspace", str(ws), "--days", "3"]) == 0
    out = capsys.readouterr().out
    assert "2026-11-14:" in out and "1 takeover(s)" in out


def test_cli_show_refuses_a_days_count_below_one(ws, capsys):
    """--days 0 or a negative count is refused, never read as "every day"
    (a [-0:] slice) or "all but the oldest" (a negative one)."""
    from ascender import cli
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, T), (B1, T, rf.STEPS)]))
    assert cli.main(["routers", "check", "--workspace", str(ws), "--day", rf.DAY]) == 0
    capsys.readouterr()
    for n in ("0", "-1"):
        assert cli.main(["routers", "show", "--workspace", str(ws), "--days", n]) == 1
        out = capsys.readouterr().out
        assert "STOPPED: --days must be 1 or more" in out and "2026-11-14:" not in out


def test_cli_check_stops_on_a_day_with_no_verdict(ws, capsys):
    from ascender import cli
    assert cli.main(["routers", "check", "--workspace", str(ws), "--day", rf.DAY]) == 1
    assert "STOPPED" in capsys.readouterr().out


def test_the_tick_runs_the_router_check_after_the_tier_check(ws):
    from ascender import tick
    _gap_day(ws)
    routers.path_for(ws, rf.DAY).unlink()
    out: list[str] = []
    cluster = scope.load_cluster(ws / "cluster.yaml")
    tick.process_day(ws, rf.DAY, cluster=cluster, at="2026-11-15T06:00:00Z", out=out.append)
    assert routers.path_for(ws, rf.DAY).is_file()
    text = "\n".join(out)
    assert "routers pool-a: 1 takeover(s)" in text
    assert text.index("tier") < text.index("routers pool-a")
    doc = json.loads((ws / "signals" / f"{rf.DAY}.json").read_text())
    assert [s["kind"] for s in doc["signals"] if s["source"] == "routers"] == ["gap"]
