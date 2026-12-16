"""Issue #148, part 1: short IDs (F-33) and the measured part of a title,
on a made-up workspace."""
from __future__ import annotations

import json
import shutil
import threading

import pytest

import phase3_fakes as fk
from ascender import cli, tick, unattended
from ascender.cases import measured, numbers, store

AT = "2026-11-23T10:00:00Z"
BAD = {"oak": (10000.0, 50.0), "elm": (10000.0, 5.0), "pine": (10000.0, 5.0)}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _tick(ws, *days):
    lines: list[str] = []
    tick.run(ws, snapshots=list(days), group_mode="auto", at=AT, out=lines.append)
    return lines


def _q(ws):
    return store.LocalWorkQueue(ws)


def _counter(ws):
    return json.loads(numbers.counter_path(ws).read_text())["next"]


def _case(ws, cid, *, opened_at, pool="oak", number=None, **extra):
    """A finding written as an older Ascender wrote it: no number, no
    measured part."""
    c = store.new_case(case_id=cid, cluster_id="madeup", pool_id=pool, namespace="ns",
                       title=f"Made-up {cid}", cause_label="made-up-cause",
                       baseline={"snapshot_id": "2026-11-14"},
                       goal={"goal_id": None, "priority": None, "why": None},
                       opened_by="Avery", opened_from="signals", at=opened_at)
    for k in ("number", "first_measured"):
        c.pop(k)
    if number is not None:
        c["number"] = number
    c.update(extra)
    p = store.case_dir(ws, cid) / store.CASE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(c, indent=1, sort_keys=True) + "\n")
    return c


def _read(ws, cid):
    return json.loads((store.case_dir(ws, cid) / store.CASE_FILE).read_text())


# --------------------------------------------------------------------------- #
# Numbers
# --------------------------------------------------------------------------- #


def test_a_finding_that_opens_gets_the_next_number_and_a_measured_title(ws):
    fk.write_day(ws, "2026-11-14", errors=BAD)
    _tick(ws, "2026-11-14")
    [c] = _q(ws).all()
    assert c["number"] == 1 and numbers.short_id(c) == "F-1"
    assert _counter(ws) == 2
    m = c["first_measured"]
    assert m["from"] == "goal" and m["goal_id"] == "errors" and m["day"] == "2026-11-14"
    assert m["file"] == "snapshots/2026-11-14/verdict/goals.json" and m["hours"] is None
    w = measured.words(m)
    assert w.startswith("errors ") and " at first, goal < 0.2 %" in w
    assert measured.title("Many errors", m) == f"Many errors: {w}"
    # A second run changes neither.
    _tick(ws, "2026-11-14")
    assert _q(ws).get(c["case_id"]) == c and _counter(ws) == 2


def test_numbers_follow_the_order_findings_open_and_are_never_reused(ws):
    first = store.new_case(case_id="oak-20261114-one", cluster_id="madeup", pool_id="oak",
                           namespace="ns", title="One", cause_label="one",
                           baseline={"snapshot_id": "2026-11-14"},
                           goal={"goal_id": None, "priority": None, "why": None},
                           opened_by="Avery", opened_from="question", at=AT)
    q = _q(ws)
    q.save(first)
    assert first["number"] == 1                      # the caller's copy has it too
    second = dict(store.new_case(**{**_args("oak-20261114-two")}))
    q.save(second)
    assert second["number"] == 2
    # The newest finding's folder goes: its number is not given again.
    shutil.rmtree(store.case_dir(ws, "oak-20261114-two"))
    third = store.new_case(**_args("oak-20261114-three"))
    q.save(third)
    assert third["number"] == 3 and _counter(ws) == 4


def _args(cid):
    return dict(case_id=cid, cluster_id="madeup", pool_id="oak", namespace="ns",
                title=cid, cause_label="made-up", baseline={"snapshot_id": "2026-11-14"},
                goal={"goal_id": None, "priority": None, "why": None}, opened_by="Avery",
                opened_from="question", at=AT)


def test_a_save_from_an_old_copy_keeps_the_number_and_the_measured_part(ws):
    c = store.new_case(**_args("oak-20261114-keep"))
    q = _q(ws)
    q.save(dict(c))
    stale = dict(c)                                  # read before it was numbered
    stale["title"] = "A new title"
    q.save(stale)
    again = q.get("oak-20261114-keep")
    assert again["number"] == 1 and again["title"] == "A new title"
    assert again["first_measured"]["from"] == "pool-day"


def test_the_tick_numbers_older_findings_once_by_when_they_opened(ws):
    _case(ws, "oak-20261114-b", opened_at="2026-11-14T09:00:00Z")
    _case(ws, "oak-20261114-a", opened_at="2026-11-14T09:00:00Z")
    _case(ws, "elm-20261113-c", opened_at="2026-11-13T09:00:00Z", pool="elm")
    before = {c["case_id"]: c for c in _q(ws).all()}
    lines = numbers.number_old(ws)
    assert lines == ["Short IDs: gave 3 older findings a number (F-1 to F-3)."]
    got = {c["case_id"]: c["number"] for c in _q(ws).all()}
    assert got == {"elm-20261113-c": 1, "oak-20261114-a": 2, "oak-20261114-b": 3}
    assert _counter(ws) == 4
    # Numbering changes no other field.
    for cid, c in before.items():
        after = _read(ws, cid)
        after.pop("number")
        assert after == c
    # A second run changes nothing.
    texts = {cid: (store.case_dir(ws, cid) / store.CASE_FILE).read_text() for cid in got}
    assert numbers.number_old(ws) == []
    assert {cid: (store.case_dir(ws, cid) / store.CASE_FILE).read_text()
            for cid in got} == texts
    # A finding that opens now comes after them.
    n, why = numbers.take(ws)
    assert (n, why) == (4, None)


def test_the_first_number_given_numbers_the_older_findings_first(ws):
    _case(ws, "oak-20261114-old", opened_at="2026-11-14T09:00:00Z")
    new = store.new_case(**_args("oak-20261120-new"))
    _q(ws).save(new)
    assert _read(ws, "oak-20261114-old")["number"] == 1 and new["number"] == 2


def test_the_tick_numbers_and_measures_older_findings(ws):
    fk.write_day(ws, "2026-11-14", errors=BAD)
    _case(ws, "pine-20261114-old", opened_at="2026-11-01T09:00:00Z", pool="pine")
    lines = _tick(ws, "2026-11-14")
    assert "Short IDs: gave 1 older finding a number (F-1)." in lines
    assert "Titles: saved the first measured value of 1 older finding." in lines
    old = _read(ws, "pine-20261114-old")
    assert old["number"] == 1
    assert old["first_measured"] == {"from": "pool-day", "pool_id": "pine",
                                     "day": "2026-11-14"}
    [new] = [c for c in _q(ws).all() if c["case_id"] != "pine-20261114-old"]
    assert new["number"] == 2


def test_two_findings_opening_at_once_never_get_the_same_number(ws):
    got: list = []

    def grab():
        for _ in range(10):
            got.append(numbers.take(ws)[0])

    threads = [threading.Thread(target=grab) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(got) == list(range(1, 41)) and _counter(ws) == 41


def test_no_number_is_given_when_the_counter_is_lost_or_bad(ws):
    _case(ws, "oak-20261114-x", opened_at=AT, number=5)
    _case(ws, "oak-20261114-y", opened_at=AT)
    n, why = numbers.take(ws)
    assert n is None and "missing" in why and "F-5" in why
    [line] = numbers.number_old(ws)
    assert line.startswith("Short IDs: 1 finding not numbered:")
    assert "number" not in _read(ws, "oak-20261114-y")
    numbers.counter_path(ws).write_text("not json")
    assert numbers.take(ws)[0] is None
    numbers.counter_path(ws).write_text('{"next": 3}')
    n, why = numbers.take(ws)
    assert n is None and "F-5 is already given" in why
    numbers.counter_path(ws).write_text('{"next": 0}')
    assert "no next number" in numbers.take(ws)[1]
    # A finding that opens meanwhile opens without a number.
    c = store.new_case(**_args("oak-20261114-z"))
    _q(ws).save(c)
    assert c["number"] is None and _read(ws, "oak-20261114-z")["number"] is None
    # Fixed by hand, the tick numbers the rest.
    numbers.counter_path(ws).write_text('{"next": 6}')
    numbers.number_old(ws)
    assert {_read(ws, i)["number"] for i in ("oak-20261114-y", "oak-20261114-z")} == {6, 7}


def test_an_unreadable_finding_stops_numbering_while_the_counter_is_missing(ws):
    _case(ws, "oak-20261114-y", opened_at=AT)
    bad = store.case_dir(ws, "oak-20261114-bad") / store.CASE_FILE
    bad.parent.mkdir(parents=True)
    bad.write_text("{")
    n, why = numbers.take(ws)
    assert n is None and "can't be read" in why


# --------------------------------------------------------------------------- #
# F-33 or the long ID, in the commands
# --------------------------------------------------------------------------- #


def test_resolve_turns_a_short_id_into_the_long_id(ws):
    _case(ws, "oak-20261114-a", opened_at=AT, number=33)
    assert numbers.resolve(ws, "F-33") == "oak-20261114-a"
    assert numbers.resolve(ws, " f-33 ") == "oak-20261114-a"
    assert numbers.resolve(ws, "oak-20261114-a") == "oak-20261114-a"
    assert numbers.resolve(ws, "F33") == "F33"          # not a short ID: left as it is
    with pytest.raises(store.CaseError, match="no finding F-34"):
        numbers.resolve(ws, "F-34")
    _case(ws, "oak-20261114-b", opened_at=AT, number=33)
    with pytest.raises(store.CaseError, match="use the long ID"):
        numbers.resolve(ws, "F-33")


def test_f33_and_the_long_id_reach_the_same_finding_in_the_commands(ws, capsys):
    _case(ws, "oak-20261114-a", opened_at=AT, number=33)
    assert cli.main(["case", "show", "F-33", "--workspace", str(ws)]) == 0
    short = capsys.readouterr().out
    assert cli.main(["case", "show", "oak-20261114-a", "--workspace", str(ws)]) == 0
    assert capsys.readouterr().out == short and '"case_id": "oak-20261114-a"' in short
    assert cli.main(["map", "--case", "f-33", "--workspace", str(ws)]) == 0
    assert "oak-20261114-a" in capsys.readouterr().out
    assert cli.main(["case", "show", "F-34", "--workspace", str(ws)]) == 2
    assert "no finding F-34" in capsys.readouterr().err


def test_every_finding_argument_name_is_resolved(ws):
    import argparse
    _case(ws, "oak-20261114-a", opened_at=AT, number=1)
    _case(ws, "oak-20261114-b", opened_at=AT, number=2)
    args = argparse.Namespace(workspace=str(ws), case_id="F-1", case="F-2", keep="F-1",
                              other="oak-20261114-b", who="F-1")
    assert numbers.resolve_args(args) is None
    assert (args.case_id, args.case, args.keep, args.other, args.who) == (
        "oak-20261114-a", "oak-20261114-b", "oak-20261114-a", "oak-20261114-b", "F-1")


def test_a_short_id_with_no_workspace_says_so(tmp_path, monkeypatch):
    import argparse
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ASCENDER_WORKSPACE", raising=False)
    from detectors.core import facts
    monkeypatch.setattr(facts, "find_workspace",
                        lambda *a, **k: (_ for _ in ()).throw(facts.FactsError("no workspace")))
    assert numbers.resolve_args(argparse.Namespace(case_id="F-1")) == "no workspace"
    assert numbers.resolve_args(argparse.Namespace(case_id="oak-x")) is None


# --------------------------------------------------------------------------- #
# The measured part
# --------------------------------------------------------------------------- #


def _goals_day(ws, day, row):
    p = ws / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"pools": {"oak": {"goals": [row]}}}))


def _flag(fp, days, **key):
    return {"fingerprint": fp, "key": key, "what": key.get("what", fp), "days": days,
            "first_seen": days[0], "last_seen": days[-1]}


def test_the_first_day_that_still_has_a_goal_check_is_used(ws):
    c = _case(ws, "oak-20261116-slow", opened_at=AT, goal={"goal_id": "e2e-p95"},
              baseline={"snapshot_id": "2026-11-16"},
              signals=[_flag("sig-a", ["2026-11-15", "2026-11-16"], source="goal",
                             goal="e2e-p95")])
    _goals_day(ws, "2026-11-16", {"id": "e2e-p95", "target": "< 30 s", "value": 72.0,
                                  "value_text": "72.00 s", "result": "missed"})
    m = measured.first(ws, c)
    assert m["day"] == "2026-11-16" and m["value_text"] == "72.00 s"
    _goals_day(ws, "2026-11-15", {"id": "e2e-p95", "target": "< 30 s", "value": 40.0,
                                  "value_text": "40.00 s", "result": "missed"})
    assert measured.first(ws, c)["day"] == "2026-11-15"
    assert measured.words(measured.first(ws, c)) == "e2e-p95 40.00 s at first, goal < 30 s"


def test_hours_show_only_when_a_saved_busy_set_has_them(ws):
    c = _case(ws, "oak-20261116-eve", opened_at=AT, goal={"goal_id": "e2e-p95"},
              baseline={"snapshot_id": "2026-11-16"},
              signals=[_flag("sig-b", ["2026-11-16"], source="busy", goal="e2e-p95",
                             set="pressure")])
    row = {"id": "e2e-p95", "target": "< 30 s", "value": 20.0, "value_text": "20.00 s",
           "result": "met", "sets": {"pressure": {
               "result": "missed", "value_text": "50.00 s",
               "worst": {"start_text": "18:00", "end_text": "20:00", "value_text": "72.00 s"}}}}
    _goals_day(ws, "2026-11-16", row)
    assert measured.words(measured.first(ws, c)) == \
        "e2e-p95 72.00 s at first, goal < 30 s, 18:00-20:00 UTC"
    row["sets"]["pressure"]["worst"].pop("end_text")
    _goals_day(ws, "2026-11-16", row)
    m = measured.first(ws, c)
    assert m["hours"] is None and m["value_text"] == "20.00 s"
    row["sets"] = {"peak": {"result": "missed", "value_text": "9.00 s",
                            "per_window": [{"start_text": "19:00", "end_text": "20:00"}]}}
    _goals_day(ws, "2026-11-16", row)
    c["signals"][0]["key"]["set"] = "peak"
    assert measured.first(ws, c)["hours"] == "19:00-20:00 UTC"


def test_with_no_goal_the_first_flags_own_number_else_the_pool_and_day(ws):
    c = _case(ws, "oak-20261116-kv", opened_at=AT,
              signals=[_flag("sig-c", ["2026-11-16"], source="rule_pack", what="kv-high")])
    sig_dir = ws / "signals"
    sig_dir.mkdir()
    (sig_dir / "2026-11-16.json").write_text(json.dumps({"signals": [
        {"fingerprint": "sig-c", "what": "kv-high", "value": "0.97"}]}))
    assert measured.words(measured.first(ws, c)) == "kv-high 0.97 at first"
    for value, text in ((12, "12"), (0.123456, "0.1235")):
        (sig_dir / "2026-11-16.json").write_text(json.dumps({"signals": [
            {"fingerprint": "sig-c", "value": value}]}))
        assert measured.first(ws, c)["value_text"] == text
    for value in ("not collected", {"unit": "pods"}, True, None, float("nan")):
        (sig_dir / "2026-11-16.json").write_text(json.dumps({"signals": [
            {"fingerprint": "sig-c", "value": value}]}))
        assert measured.first(ws, c) == {"from": "pool-day", "pool_id": "oak",
                                         "day": "2026-11-16"}
    assert measured.words(measured.first(ws, c)) == "pool oak, first seen 2026-11-16"
    # No flag and no snapshot: the day it opened.
    q = _case(ws, "oak-20261116-ask", opened_at=AT, baseline={"snapshot_id": None})
    assert measured.first(ws, q)["day"] == "2026-11-23"


def test_for_case_reads_the_saved_part_and_never_writes(ws):
    c = _case(ws, "oak-20261116-r", opened_at=AT)
    text = (store.case_dir(ws, c["case_id"]) / store.CASE_FILE).read_text()
    assert measured.for_case(ws, c)["from"] == "pool-day"
    assert (store.case_dir(ws, c["case_id"]) / store.CASE_FILE).read_text() == text
    saved = dict(c, first_measured={"from": "flag", "what": "x", "value_text": "1"})
    assert measured.for_case(ws, saved)["what"] == "x"
    (ws / "snapshots" / "2026-11-14" / "verdict").mkdir(parents=True)
    (ws / "snapshots" / "2026-11-14" / "verdict" / "goals.json").write_text("{")
    assert measured.for_case(ws, dict(c, goal={"goal_id": "g"})) is None
    assert measured.words(None) is None and measured.words({"from": "?"}) is None
    assert measured.title("Plain", None) == "Plain"


def test_fill_old_says_which_finding_it_could_not_read(ws):
    _case(ws, "oak-20261114-g", opened_at=AT, goal={"goal_id": "g"})
    p = ws / "snapshots" / "2026-11-14" / "verdict" / "goals.json"
    p.parent.mkdir(parents=True)
    p.write_text("{")
    [line] = measured.fill_old(ws)
    assert line.startswith("Titles: not saved for oak-20261114-g:")
    assert "first_measured" not in _read(ws, "oak-20261114-g")


# --------------------------------------------------------------------------- #
# The page and the map
# --------------------------------------------------------------------------- #


def _ctx(ws):
    from ascender.ui import pages
    return pages.Ctx(workspace=str(ws), cluster_id="madeup", token="t", fingerprint="f",
                     loaded_at="10:00:00")


def _files(ws):
    return {str(p.relative_to(ws)): p.read_bytes() for p in ws.rglob("*") if p.is_file()}


def test_the_page_shows_the_short_id_and_the_measured_title_and_escapes_them(ws):
    from ascender.ui import data, pages
    fk.write_day(ws, "2026-11-14", errors=BAD)
    _tick(ws, "2026-11-14")
    [c] = _q(ws).all()
    c["title"] = "<b>Many errors</b>"
    c["first_measured"] = {"from": "flag", "what": "<i>x</i>", "value_text": "3 <&>"}
    _q(ws).save(c)
    page = pages.findings_page(_ctx(ws), data.findings_view(ws, {}), {})
    assert f'<span class="sid">F-1</span> · <span class="cid">{c["case_id"]}</span>' in page
    assert ("&lt;b&gt;Many errors&lt;/b&gt;: &lt;i&gt;x&lt;/i&gt; 3 &lt;&amp;&gt; at first"
            in page)
    assert "<b>Many errors</b>" not in page and "<i>x</i>" not in page
    one = pages.case_page(_ctx(ws), data.case_view(ws, c["case_id"]))
    assert f'<span class="sid">F-1</span> · <span class="cid">{c["case_id"]}</span>' in one
    assert "<i>x</i>" not in one
    assert "&lt;i&gt;x&lt;/i&gt; 3 &lt;&amp;&gt; at first</h1>" in one
    # The list's filter finds it by its short ID.
    shown = data.filter_rows(data.case_rows(ws), {"q": "f-1"})
    assert [r["case_id"] for r in shown["open"]] == [c["case_id"]]
    # The inbox names it by its short ID too.
    assert all(i.get("finding_short_id") == "F-1" for i in data.inbox_view(ws)
               if i.get("case_id") == c["case_id"])


def test_the_page_writes_nothing_and_shows_the_long_id_until_numbered(ws):
    from ascender.ui import data, pages
    _case(ws, "oak-20261114-old", opened_at=AT)
    before = _files(ws)
    page = pages.findings_page(_ctx(ws), data.findings_view(ws, {}), {})
    one = pages.case_page(_ctx(ws), data.case_view(ws, "oak-20261114-old"))
    assert _files(ws) == before
    assert '<span class="cid">oak-20261114-old</span>' in page and 'class="sid"' not in page
    assert "Made-up oak-20261114-old: pool oak, first seen 2026-11-14" in one


def test_the_map_and_the_case_list_name_the_short_id(ws, capsys):
    fk.write_day(ws, "2026-11-14", errors=BAD)
    _tick(ws, "2026-11-14")
    [c] = _q(ws).all()
    assert cli.main(["map", "--case", "F-1", "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert f"(finding F-1, {c['case_id']})" in out
    assert "  Measured: errors " in out and " at first, goal < 0.2 %" in out
    assert cli.main(["cases", "--workspace", str(ws)]) == 0
    line = capsys.readouterr().out.strip()
    assert line.startswith(f"F-1  {c['case_id']}  [oak]") and " at first, goal " in line
