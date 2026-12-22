"""The busy rules pass: the unchanged rule pack on a pool's busy windows.

Every test here is offline. The unit tests stand in for the local Prometheus
(promlocal.build_tsdb, serve, check_day) and the rule pack (replay.run_day);
the end-to-end tests run only where the pinned prometheus/promtool are
installed (`ascender rules tools install`), like test_phase8_promlocal.py.
Nothing here downloads, and no test reads a real workspace.
"""
from __future__ import annotations

import contextlib
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from ascender import busy as busymod, busy_rules as br
from ascender.rules import promlocal, replay as rp

from detectors.core.tests import helpers

import phase8_fakes as f8

DAY = f8.days(2)[1]
H = 3600
RULE = "made-up-running"


def _day_start(day: str = DAY) -> int:
    return int(datetime.combine(date.fromisoformat(day), datetime.min.time(),
                                tzinfo=timezone.utc).timestamp())


def _win(start_h: float, end_h: float) -> dict:
    s, e = _day_start() + int(start_h * H), _day_start() + int(end_h * H)
    text = lambda t: datetime.fromtimestamp(t, tz=timezone.utc).strftime("%H:%M")  # noqa: E731
    return {"id": f"pressure-{text(s).replace(':', '')}", "start": s, "end": e,
            "start_text": text(s), "end_text": text(e), "steps": int((e - s) // 30)}


def _write_busy(ws: Path, wins, *, result="found", why=None):
    doc = {"schema": busymod.SCHEMA, "snapshot_id": DAY, "cluster_id": "madeup",
           "pools": {"maple": {"result": result, "why": why,
                               "sets": {"pressure": list(wins), "peak": []}}}}
    p = busymod.path_for(ws, DAY)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w)
    helpers.write_test_facts(w)
    for d in f8.days(2):
        f8.write_day(w, d, {
            "llm_d_epp_request_total": {"maple": "live"},
            "vllm:kv_cache_usage_perc": {"maple": "gauge"},
            "vllm:num_requests_running": {"maple": "gauge"}})
    return w


@pytest.fixture
def made_up_rule(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "new.yaml").write_text(
        f"- id: {RULE}\n  title: Busiest server's running requests\n"
        "  family: imbalance\n  query: 'max(avg_over_time(vllm:num_requests_running"
        "{$VLLM_SELECTOR}[$LOOKBACK]))'\n  unit: count\n  confidence: high\n"
        "  explain: 'Value {value}.'\n  tags: [headroom]\n", encoding="utf-8")
    fit = tmp_path / "fit.yaml"
    fit.write_text(f"schema: fitted/1\npools:\n  maple:\n    rules:\n      {RULE}:\n"
                   "        state: 'on'\n        why: test\n        levels: {warn_above: 5}\n"
                   "        threshold_source: hand_picked\n"
                   "        threshold_note: made up for a test\n",
                   encoding="utf-8")
    return rules, fit


# --- the parts -------------------------------------------------------------

def test_the_longest_windows_are_chosen_and_kept_in_time_order():
    wins = [{"id": "a", "start": 0, "end": 10}, {"id": "b", "start": 20, "end": 50},
            {"id": "c", "start": 60, "end": 70}, {"id": "d", "start": 80, "end": 110}]
    assert [w["id"] for w in br.choose(wins, 2)] == ["b", "d"]
    assert [w["id"] for w in br.choose(wins, 3)] == ["a", "b", "d"]   # a tie: the earliest
    assert br.choose([], 3) == []


@pytest.mark.parametrize("check, alike, words", [
    (None, False, "no saved reply"),
    ({"exact": {"asked": 0, "same": 0}}, False, "not checked"),
    ({"exact": {"asked": 4, "same": 3}}, False, "1 of 4 saved counter-rate answers differ"),
    ({"exact": {"asked": 4, "same": 4}}, True, "4 of 4"),
])
def test_the_local_copy_counts_only_when_every_counter_answer_is_the_same(check, alike, words):
    ok, said = br._alike(check)
    assert ok is alike and words in said


def _w(verdict, value=None, fmt=None):
    return {"verdict": verdict, "value": value, "value_fmt": fmt}


def test_a_judge_rule_is_flagged_when_busy_windows_are_worse_than_the_day():
    modes = {"r-ok": "judge", "r-warn-day": "judge", "r-soft": "judge", "r-none": "judge"}
    day = {"r-ok": _w("ok", 0.1, "10%"), "r-warn-day": _w("warn", 0.4),
           "r-soft": dict(_w("warn", 0.5), downgraded=True), "r-none": _w("ok", 0.1)}
    per_window = {"pressure-1400": {"r-ok": _w("warn", 0.3, "30%"), "r-warn-day": _w("crit", 0.9),
                                    "r-soft": _w("crit", 0.9), "r-none": _w("ok", 0.1)},
                  "pressure-1700": {"r-ok": _w("ok", 0.1), "r-warn-day": _w("ok"),
                                    "r-soft": _w("ok"), "r-none": None}}
    catalog = {"r-ok": {"id": "r-ok", "component": "vllm", "title": "A share"}}
    rules, flags = br.judge_rules(modes, day, per_window, catalog)
    by = {f["rule"]: f for f in flags}
    assert sorted(by) == ["r-ok", "r-soft"]
    assert by["r-ok"]["level"] == "warn" and by["r-ok"]["windows"] == ["pressure-1400"]
    assert by["r-ok"]["component"] == "vllm"
    assert by["r-ok"]["summary"] == ("warn in a busy window, ok over the day: day 10%; "
                                     "busy pressure-1400 30%")
    assert by["r-soft"]["component"] == "unknown-rule"
    assert "softened to warn" in rules["r-soft"]["flag"]
    assert "flag" not in rules["r-warn-day"] and rules["r-warn-day"]["worst"] == "crit"
    assert rules["r-none"]["worst"] == "ok" and "flag" not in rules["r-none"]


def test_a_context_rule_says_how_much_of_the_day_fell_in_busy_windows_and_raises_no_flag():
    modes = {"count": "context", "count-gone": "context"}
    day = {"count": _w("warn", 12.0), "count-gone": None}
    per_window = {"a": {"count": _w("info", 7.0), "count-gone": _w("info", 1.0)},
                  "b": {"count": _w("info", 2.0), "count-gone": None}}
    rules, flags = br.judge_rules(modes, day, per_window, {})
    assert flags == []
    assert rules["count"]["words"] == "9 of the day's 12 fell in busy windows"
    assert rules["count-gone"]["words"].startswith("not known")


def test_a_context_rule_with_a_window_that_gave_no_count_is_not_known():
    # A window with no output, no row or no number is not a count of 0 (#339).
    modes = {"c": "context"}
    day = {"c": _w("warn", 12.0)}
    per_window = {"a": {"c": _w("info", 7.0)}, "b": {"c": None}, "c": {}, "d": {"c": _w(None)},
                  "e": {"c": _w("info")}}
    rules, flags = br.judge_rules(modes, day, per_window, {})
    assert flags == []
    assert rules["c"]["words"] == "not known: no value from b, c, d, e"
    assert "in_busy" not in rules["c"] and "of_day" not in rules["c"]


def test_only_judge_and_context_rules_of_the_library_run():
    modes = br.rule_modes()
    assert set(modes.values()) <= {"judge", "context", "skip", "not yet"}
    assert "judge" in modes.values() and "context" in modes.values()


def _main_questions() -> dict[str, dict[str, str]]:
    """rule ID -> {name: PromQL} of each rule-pack rule's own questions (not
    its guards or cross-checks)."""
    from detectors.rule_pack import run_rules
    from detectors.rule_pack.tests.conftest import RULES_DIR
    out = {}
    for rule in run_rules.load_rules(RULES_DIR):
        qs = dict(rule.queries or {})
        if rule.query:
            qs["query"] = rule.query
        out[rule.id] = qs
    return out


def test_a_rule_run_on_busy_windows_asks_about_a_window_not_one_moment():
    """Issue #242: a rule that reads one moment (23:59:59) gives a quiet
    moment's spread, not the day's. A rule judged or counted on busy windows
    must ask about a window; a `not yet` rule is one that still reads one
    moment."""
    modes = br.rule_modes()
    for rid, qs in _main_questions().items():
        one_moment = sorted(k for k, q in qs.items() if "[" not in q)
        if modes.get(rid) in ("judge", "context"):
            assert not one_moment, (rid, one_moment)
        if modes.get(rid) == "not yet":
            assert one_moment, rid


@pytest.mark.parametrize("rid", ["kv-utilization-cv", "queue-size-cv",
                                 "running-requests-cv", "gpu-util-spread-dcgm"])
def test_the_spread_rules_read_the_day_average_not_23_59_59(rid):
    """Issue #242: each server's (or the router's) average over the window,
    so one idle moment does not set the spread."""
    assert br.rule_modes()[rid] == "judge"
    for name, q in _main_questions()[rid].items():
        assert "avg_over_time(" in q and "[$LOOKBACK])" in q, (rid, name)


# --- the pass, with stand-ins for the local Prometheus and the rule pack ---

class _Fake:
    def __init__(self, check):
        self.check = check
        self.runs = []

    def install(self, monkeypatch):
        def build_tsdb(tools, workspace, cluster, pool_id, days, metrics, work, say=None):
            Path(work).mkdir(parents=True, exist_ok=True)
            return {"tsdb": str(Path(work) / "tsdb")}

        @contextlib.contextmanager
        def serve(tools, tsdb, work, port=None):
            yield "http://127.0.0.1:1"

        def check_day(url, workspace, day, pool_id, loaded, first):
            return self.check

        def run_day(**kw):
            base = Path(kw["cluster_yaml"]).parent / "baselines" / "maple" / "rule-pack.yaml"
            self.runs.append(dict(kw, baselines=base.read_text()))
            lookback_s = int(kw["lookback"].rstrip("s"))
            verdict = "warn" if lookback_s >= 2 * H else "ok"
            return ({"header": {"run_kind": "live"},
                     "verdicts": [{"id": RULE, "verdict": verdict, "value": 10.5,
                                   "value_fmt": "10.5"}]}, "log\n")
        monkeypatch.setattr(promlocal, "build_tsdb", build_tsdb)
        monkeypatch.setattr(promlocal, "serve", serve)
        monkeypatch.setattr(promlocal, "check_day", check_day)
        monkeypatch.setattr(rp, "run_day", run_day)


TOOLS = {"prometheus": Path("not-run"), "promtool": Path("not-run")}


def test_the_pass_runs_the_pack_per_window_with_its_end_and_length(ws, made_up_rule, tmp_path,
                                                                   monkeypatch):
    rules, fit = made_up_rule
    f8.write_verdicts(ws, DAY, "maple", [f8.verdict(RULE, "ok", 3.0)])
    wins = [_win(1.5, 3.5), _win(5, 5.5), _win(8, 8.25), _win(10, 11)]
    _write_busy(ws, wins)
    fake = _Fake({"exact": {"asked": 2, "same": 2}, "approximate": {}})
    fake.install(monkeypatch)
    res = br.run(ws, DAY, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit,
                 only=[RULE], tools=TOOLS)
    assert res["result"] == "judged" and res["rules_run"] == [RULE]
    # up to 3 windows, longest first, in time order; the shortest is left out
    assert [w["id"] for w in res["windows"]] == ["pressure-0130", "pressure-0500",
                                                 "pressure-1000"]
    assert res["windows_left_out"] == ["pressure-0800"]
    assert [(r["moment"], r["lookback"]) for r in fake.runs] == [
        (f"{DAY}T03:30:00Z", "7200s"), (f"{DAY}T05:30:00Z", "1800s"),
        (f"{DAY}T11:00:00Z", "3600s")]
    assert all("rules: {}" in r["baselines"] for r in fake.runs)   # no drift test
    assert res["check"]["alike"] and res["day_verdicts"] == "verdict of record"
    [flag] = res["flags"]
    assert flag["rule"] == RULE and flag["windows"] == ["pressure-0130"]
    assert flag["level"] == "warn"
    for w in res["windows"]:
        out = ws / "snapshots" / DAY / "verdict" / "maple" / br.OUT_DIR / w["id"] / "verdicts.json"
        assert json.loads(out.read_text())["verdicts"][0]["id"] == RULE
    saved = busymod.read_rules(ws, DAY)
    assert saved["schema"] == br.SCHEMA and saved["pools"]["maple"]["flags"] == [flag]
    assert any("flag made-up-running" in line for line in br.lines("maple", res))


def test_a_local_copy_that_answers_differently_makes_every_busy_result_not_known(
        ws, made_up_rule, tmp_path, monkeypatch):
    rules, fit = made_up_rule
    _write_busy(ws, [_win(1.5, 3.5)])
    fake = _Fake({"exact": {"asked": 3, "same": 1}, "approximate": {}})
    fake.install(monkeypatch)
    res = br.run(ws, DAY, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit,
                 only=[RULE], tools=TOOLS)
    assert res["result"] == "not known" and br.NOT_ALIKE in res["why"]
    assert res["rules"][RULE]["result"] == "not known" and res["flags"] == []
    assert fake.runs == []                                   # never assumed
    assert not (ws / "snapshots" / DAY / "verdict" / "maple" / br.OUT_DIR).exists()
    assert br.lines("maple", res)[0].startswith("maple: busy rules not known")


def test_no_busy_window_runs_nothing_and_needs_no_tools(ws, monkeypatch):
    monkeypatch.setattr(promlocal, "installed", lambda *a, **k: None)
    _write_busy(ws, [], result="none")
    res = br.run(ws, DAY, "maple")
    assert (res["result"], res["why"], res["flags"]) == ("none", "no busy period today", [])
    _write_busy(ws, [], result="not known", why="no saturation reading")
    res = br.run(ws, DAY, "maple")
    assert res["result"] == "not known" and "no saturation reading" in res["why"]


def _to_pods_day(ws: Path, day: str) -> None:
    """Make a made-up stored day one that recorded the per-pod traffic text."""
    from detectors.core import replies, traffic
    path = ws / "snapshots" / day / "replies" / "replies.jsonl"
    out = []
    for r in replies.read_replies(path):
        if " ".join(r.question.query.split()) == traffic.TRAFFIC_QUERY:
            q = r.question
            r = replies.Reply(question=replies.Question(
                tool=q.tool, label=traffic.POD_TRAFFIC_LABEL, query=traffic.POD_TRAFFIC_QUERY,
                kind=q.kind, time=q.time, pool=q.pool), captured_at=r.captured_at, ok=r.ok,
                http_status=r.http_status, body=r.body)
        out.append(r)
    replies.write_replies(path, out)


def test_local_replays_keep_each_days_traffic_form(ws, made_up_rule, tmp_path, monkeypatch):
    """A legacy day is replayed live with the old traffic text and no
    history, as before Step 0; a pods day with its carry."""
    from detectors.core import traffic
    rules, fit = made_up_rule
    legacy_day, pods_day = f8.days(2)
    _to_pods_day(ws, pods_day)
    fake = _Fake({"exact": {"asked": 2, "same": 2, "worst_rel_diff": 0.0},
                  "approximate": {"asked": 0, "same": 0, "worst_rel_diff": 0.0}})
    fake.install(monkeypatch)
    # The busy pass, on the pods day.
    _write_busy(ws, [_win(1.5, 3.5)])
    br.run(ws, DAY, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit, only=[RULE],
           tools=TOOLS)
    assert DAY == pods_day
    [busy] = fake.runs
    assert busy["traffic_form"] == "pods"
    prev = json.loads(Path(busy["traffic_previous"]).read_text())
    assert prev["discovery"]["schema"] == traffic.CARRY_SCHEMA
    assert prev["discovery"]["from_day"] == legacy_day
    # rules replay --local, on both days.
    seen = []
    monkeypatch.setattr(rp, "run_day", lambda **kw: (seen.append(kw), (None, "log\n"))[1])
    promlocal.replay_local(ws, "maple", scratch=tmp_path / "r", rules=rules, fitted=fit,
                           only=[RULE], days=[legacy_day, pods_day], tools=TOOLS)
    forms = {Path(kw["out"]).name: (kw["traffic_form"], kw["traffic_previous"]) for kw in seen}
    assert forms[legacy_day] == ("legacy", None)
    assert forms[pods_day][0] == "pods"
    assert json.loads(Path(forms[pods_day][1]).read_text())["discovery"]["day"] == pods_day
    # The scratch copies only: the stored days hold no new file.
    assert not (ws / "snapshots" / legacy_day / traffic.CARRY_FILE).exists()


def test_busy_windows_without_the_tools_are_refused_plainly(ws, monkeypatch, tmp_path):
    monkeypatch.setattr(promlocal, "installed", lambda *a, **k: None)
    _write_busy(ws, [_win(1.5, 3.5)])
    with pytest.raises(promlocal.ToolError, match="rules tools install"):
        br.run(ws, DAY, "maple")
    assert busymod.read_rules(ws, DAY) is None


def test_the_scratch_folder_is_never_inside_the_snapshots(ws, made_up_rule, monkeypatch):
    rules, fit = made_up_rule
    _write_busy(ws, [_win(1.5, 3.5)])
    _Fake({"exact": {"asked": 1, "same": 1}}).install(monkeypatch)
    with pytest.raises(rp.ReplayError, match="must not be inside"):
        br.run(ws, DAY, "maple", scratch=ws / "snapshots" / "x", rules=rules, fitted=fit,
               only=[RULE], tools=TOOLS)


def test_an_unknown_pool_is_refused(ws):
    with pytest.raises(br.BusyRulesError, match="not in cluster.yaml"):
        br.run(ws, DAY, "birch")


def test_the_cli_says_not_run_without_the_tools(ws, monkeypatch, capsys):
    from ascender import cli
    monkeypatch.setattr(promlocal, "installed", lambda *a, **k: None)
    _write_busy(ws, [_win(1.5, 3.5)])
    rc = cli.main(["busy", "rules", "--workspace", str(ws), "--day", DAY, "--pool", "maple"])
    assert rc != 0 and "Not run" in capsys.readouterr().out


# --- end to end, through the pinned local Prometheus -----------------------

INSTALLED = promlocal.installed()


@pytest.mark.skipif(not INSTALLED, reason="the pinned prometheus/promtool are not installed")
def test_through_a_local_prometheus_a_rule_is_judged_on_a_busy_window(
        ws, made_up_rule, tmp_path, monkeypatch):
    rules, fit = made_up_rule
    f8.write_verdicts(ws, DAY, "maple", [f8.verdict(RULE, "ok", 3.0)])
    _write_busy(ws, [_win(1.5, 3.5)])
    # The saved traffic reply is made up, so the real check would differ:
    # stand in for the check only, and run the rest for real.
    monkeypatch.setattr(promlocal, "check_day",
                        lambda *a, **k: {"exact": {"asked": 1, "same": 1}, "approximate": {}})
    res = br.run(ws, DAY, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit,
                 only=[RULE], tools=INSTALLED)
    assert res["result"] == "judged", res
    row = res["rules"][RULE]["windows"]["pressure-0130"]
    assert row["verdict"] == "warn" and row["value"] == pytest.approx(10.5), res
    [flag] = res["flags"]
    assert flag["rule"] == RULE and flag["level"] == "warn"


@pytest.mark.skipif(not INSTALLED, reason="the pinned prometheus/promtool are not installed")
def test_through_a_local_prometheus_a_check_that_differs_is_not_known(
        ws, made_up_rule, tmp_path):
    rules, fit = made_up_rule
    _write_busy(ws, [_win(1.5, 3.5)])
    res = br.run(ws, DAY, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit,
                 only=[RULE], tools=INSTALLED)
    assert res["result"] == "not known" and br.NOT_ALIKE in res["why"]
    assert res["flags"] == []
