"""When one part of a tick fails, the tick says so and goes on: each check's
"STOPPED" line, the problem it records, and the day still ticked. Also the
tick's own refusals (a day with no snapshot, no --confirm) and the rung 3
lines. Made-up temp workspaces and stand-in checks only: no cluster, no
network, no program started."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

import guide_fakes as gf
import phase3_fakes as fk
from ascender import busy as busymod
from ascender import checks_review
from ascender import goals as goalmod
from ascender import routers as routersmod
from ascender import shape as shapemod
from ascender import stalls as stallsmod
from ascender import tick, unattended
from ascender import tiers as tiersmod
from ascender.cases import followup, main_goal
from ascender.changes import objective_watch, run as changes_run
from ascender.sim import prediction as predmod

AT = "2026-11-23T10:00:00Z"
DAY = "2026-11-14"
CALM = {"oak": (1e4, 5.0), "elm": (1e4, 5.0), "pine": (1e4, 5.0)}


@pytest.fixture
def w(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    ws = gf.Workspace(tmp_path / "ws")
    fk.write_day(ws.root, DAY, errors=CALM)
    return ws


def _tick(ws, **kw) -> tuple[int, list[str]]:
    out: list[str] = []
    rc = tick.run(ws, snapshots=[DAY], at=AT, out=out.append, **kw)
    return rc, out


def _raise(exc: BaseException):
    def boom(*_a, **_k):
        raise exc
    return boom


# --------------------------------------------------------------------------- #
# One check fails: the tick says so, records it, and goes on
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mod, exc, label", [
    (busymod, busymod.BusyError("no busy data"), "busy periods"),
    (goalmod, goalmod.GoalError("no goal data"), "goal check"),
    (shapemod, shapemod.ShapeError("no shape data"), "shape check"),
    (tiersmod, tiersmod.TierError("no tier data"), "tier check"),
    (routersmod, routersmod.RouterError("no router data"), "router check"),
    (stallsmod, stallsmod.StallError("no stall data"), "stall check"),
])
def test_a_check_that_fails_is_stopped_and_the_day_still_ticked(w, monkeypatch, mod, exc,
                                                                 label):
    monkeypatch.setattr(mod, "run", _raise(exc))
    rc, out = _tick(w.root)
    assert rc == 1
    assert f"  {label}: STOPPED: {exc}" in out
    assert f"  problem: {label}: {exc}" in out
    row = tick.ticked(w.root)[DAY]
    assert f"{label}: {exc}" in row["problems"]
    # The checks after it still ran: the daily view is still written.
    assert any(line.startswith("  This day took") for line in out)


def test_busy_rules_that_cannot_be_read_are_not_a_problem(w, monkeypatch):
    monkeypatch.setattr(busymod, "rules_due", _raise(busymod.BusyError("rules unreadable")))
    rc, out = _tick(w.root)
    assert "  busy rules: not checked (rules unreadable)" in out
    assert not any("rules unreadable" in p for p in tick.ticked(w.root)[DAY]["problems"])


def test_a_change_check_that_fails_is_stopped(w, monkeypatch):
    monkeypatch.setattr(changes_run, "process_day", _raise(ValueError("bad change file")))
    rc, out = _tick(w.root)
    assert rc == 1
    assert "  change check: STOPPED: bad change file" in out
    assert "  problem: change check: ValueError: bad change file" in out


def test_an_objective_check_that_fails_is_stopped_after_the_change_check(w, monkeypatch):
    monkeypatch.setattr(objective_watch, "check", _raise(KeyError("goal")))
    rc, out = _tick(w.root)
    assert rc == 1
    assert any(line.startswith("  change check: ") and "STOPPED" not in line for line in out)
    assert "  objective check: STOPPED: 'goal'" in out
    assert "  problem: objective check: KeyError: 'goal'" in out


def test_a_day_with_no_snapshot_json_skips_the_change_check(w, monkeypatch):
    monkeypatch.setattr(changes_run, "snapshot_days", lambda ws: [])
    rc, out = _tick(w.root)
    assert f"  change check: skipped, snapshots/{DAY} has no snapshot.json" in out
    assert "change_signals" not in tick.ticked(w.root)[DAY]


def test_a_code_change_asks_for_a_code_diff_review(w, monkeypatch):
    real = changes_run.process_day

    def with_code(*a, **k):
        doc = real(*a, **k)
        doc["versions"] = {"changes": [{"code": "abc123"}]}
        return doc
    monkeypatch.setattr(changes_run, "process_day", with_code)
    _rc, out = _tick(w.root)
    assert f"  code-diff review due: ascender changes code-review --day {DAY}" in out


def test_a_checks_question_that_fails_is_stopped(w, monkeypatch):
    monkeypatch.setattr(checks_review, "ask", _raise(checks_review.ChecksError("no week")))
    rc, out = _tick(w.root)
    assert rc == 1
    assert "  checks question: STOPPED: no week" in out
    assert "  problem: checks question: no week" in out


def test_a_checks_question_asked_is_said_and_counted(w, monkeypatch):
    monkeypatch.setattr(checks_review, "ask", lambda *a, **k: "I-checks")
    _rc, out = _tick(w.root)
    assert ("  checks question: a week of days is stored; I-checks asks which checks open "
            "findings.") in out
    assert tick.ticked(w.root)[DAY]["inbox"] >= 1


def test_main_goals_that_cannot_be_refreshed_are_stopped(w, monkeypatch):
    monkeypatch.setattr(main_goal, "refresh_open", _raise(OSError("goals unreadable")))
    rc, out = _tick(w.root)
    assert rc == 1
    assert "  main goals: STOPPED: goals unreadable" in out
    assert "goals_changed" not in tick.ticked(w.root)[DAY]


def test_main_goals_that_changed_are_listed_and_counted(w, monkeypatch):
    monkeypatch.setattr(main_goal, "refresh_open", lambda ws, at=None: ["F-1: now 2% errors"])
    _rc, out = _tick(w.root)
    assert "  goal changed: F-1: now 2% errors" in out
    assert tick.ticked(w.root)[DAY]["goals_changed"] == 1


# --------------------------------------------------------------------------- #
# Prediction checks and follow-ups, with a stand-in work queue
# --------------------------------------------------------------------------- #


class _Queue:
    def __init__(self, cases: list[dict[str, Any]]) -> None:
        self.cases = cases

    def all(self) -> list[dict[str, Any]]:
        return self.cases

    def open_cases(self) -> list[dict[str, Any]]:
        return self.cases


def _queue(monkeypatch, cases: list[dict[str, Any]]) -> None:
    monkeypatch.setattr(tick.work_queue, "local", lambda ws: _Queue(cases))


def test_a_prediction_check_that_fails_is_a_problem(tmp_path, monkeypatch):
    _queue(monkeypatch, [{"case_id": "C1", "prediction": {}}])
    monkeypatch.setattr(predmod, "due", lambda case: True)
    monkeypatch.setattr(predmod, "check", _raise(ValueError("no live days")))
    res: dict[str, Any] = {"problems": []}
    out: list[str] = []
    tick._prediction_checks(tmp_path, DAY, res, AT, out.append)
    assert res["problems"] == ["prediction check of C1: ValueError: no live days"]
    assert "prediction_checks" not in res and out == []


def test_a_prediction_check_says_only_a_new_state(tmp_path, monkeypatch):
    _queue(monkeypatch, [{"case_id": "C1", "prediction": {"check": {"state": "held"}}},
                         {"case_id": "C2", "prediction": {"check": {"state": "waiting"}}},
                         {"case_id": "C3", "prediction": {}}])
    monkeypatch.setattr(predmod, "due", lambda case: case["case_id"] != "C3")
    monkeypatch.setattr(predmod, "check",
                        lambda ws, cid, day, at: {"state": "held", "why": "within range"})
    res: dict[str, Any] = {"problems": []}
    out: list[str] = []
    tick._prediction_checks(tmp_path, DAY, res, AT, out.append)
    assert res["prediction_checks"] == [{"case_id": "C1", "state": "held"},
                                        {"case_id": "C2", "state": "held"}]
    assert out == ["  prediction C2: held: within range"]


def test_a_follow_up_that_fails_is_a_problem(tmp_path, monkeypatch):
    _queue(monkeypatch, [{"case_id": "C1", "stage": "follow-up"},
                         {"case_id": "C2", "stage": "action"}])
    monkeypatch.setattr(followup, "due_entry", lambda case, day: {"on": day})
    monkeypatch.setattr(followup, "check", _raise(OSError("no measure")))
    res: dict[str, Any] = {"problems": []}
    out: list[str] = []
    assert tick._follow_ups(tmp_path, DAY, res, AT, out.append) == []
    assert res["problems"] == ["follow-up of C1: OSError: no measure"]
    assert out == []


def test_a_follow_up_says_its_outcome_new_finding_and_question(tmp_path, monkeypatch):
    _queue(monkeypatch, [{"case_id": "C1", "stage": "follow-up"},
                         {"case_id": "C2", "stage": "follow-up"}])
    monkeypatch.setattr(followup, "due_entry", lambda case, day: {"on": day})
    answers = {"C1": {"state": "done", "measured": {"outcome": "better"}},
               "C2": {"state": "asked", "measured": {"outcome": "worse"},
                      "new_case": "C9", "item_id": "I-7"}}
    monkeypatch.setattr(followup, "check", lambda ws, cid, day, at: answers[cid])
    res: dict[str, Any] = {"problems": []}
    out: list[str] = []
    items = tick._follow_ups(tmp_path, DAY, res, AT, out.append)
    assert out == ["  follow-up C1: better",
                   "  follow-up C2: worse; new finding C9; asked the owner"]
    assert [i.rsplit("/", 1)[-1] for i in items] == ["I-7.md"]
    assert res["follow_ups"][1] == {"case_id": "C2", "outcome": "worse", "new_case": "C9"}


# --------------------------------------------------------------------------- #
# Rung 3: shown, never acted on
# --------------------------------------------------------------------------- #


def test_rung3_lines_name_a_go_waiting_and_results_waiting(tmp_path, monkeypatch):
    _queue(monkeypatch, [
        {"case_id": "C1", "waiting": "waiting-rung3",
         "rung3": {"prepared_at": "2026-11-20", "cost_text": "about 2 GPU hours",
                   "item_id": "I-1"}},
        {"case_id": "C2", "waiting": "waiting-rung3",
         "rung3": {"approved": {"who": "Avery"}, "results_item": "I-2"}},
        {"case_id": "C3", "waiting": "waiting-owner"},
    ])
    assert tick.rung3_lines(tmp_path) == [
        "Finding C1 waits for the owner's rung 3 go (since 2026-11-20; cost about 2 GPU "
        "hours): item I-1",
        "Finding C2 waits for its rung 3 results (since an earlier session; go by Avery): "
        "when the owner's test run is done, answer item I-2",
        "2 findings wait at rung 3. The tick does nothing about them; they wait until the "
        "owner answers.",
    ]


def test_one_finding_at_rung3_waits(tmp_path, monkeypatch):
    _queue(monkeypatch, [{"case_id": "C1", "waiting": "waiting-rung3", "rung3": {}}])
    lines = tick.rung3_lines(tmp_path)
    assert lines[0] == ("Finding C1 waits for the owner's rung 3 go (since an earlier session; "
                        "cost in the item): item None")
    assert lines[-1].startswith("1 finding waits at rung 3.")


def test_no_finding_at_rung3_gives_no_lines(tmp_path, monkeypatch):
    _queue(monkeypatch, [])
    assert tick.rung3_lines(tmp_path) == []


# --------------------------------------------------------------------------- #
# The tick's own refusals
# --------------------------------------------------------------------------- #


def test_a_day_with_no_snapshot_folder_stops_the_tick(w):
    out: list[str] = []
    rc = tick.run(w.root, snapshots=["2026-01-01"], at=AT, out=out.append)
    assert rc == 2
    assert "STOPPED: no snapshot 2026-01-01" in out
    assert tick.ticked(w.root) == {}


def test_without_confirm_the_tick_only_prints_its_plan(w):
    calls: list[dict[str, Any]] = []

    def snap(ws, *, confirm, no_kube, out):
        calls.append({"confirm": confirm, "no_kube": no_kube})
        return 0
    out: list[str] = []
    rc = tick.run(w.root, no_kube=True, at=AT, snapshot_run=snap, out=out.append)
    assert rc == 2
    assert calls == [{"confirm": False, "no_kube": True}]
    assert "Re-run with --confirm to do it." in out
    assert any(line.startswith("4. Tick, no network: ") for line in out)
    assert tick.ticked(w.root) == {}


def test_a_failed_snapshot_step_makes_the_tick_fail(w, monkeypatch):
    monkeypatch.setattr(tick, "days_to_tick", lambda ws: [])
    out: list[str] = []
    rc = tick.run(w.root, confirm=True, at=AT, snapshot_run=lambda ws, **k: 1,
                  out=out.append)
    assert rc == 1
    assert "Tick: no new day to go through." in out


def test_an_unattended_tick_says_so(w, monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")
    _rc, out = _tick(w.root)
    assert any(line.startswith(f"Unattended ({unattended.ENV} is set)") for line in out)


def test_the_cli_refuses_without_a_workspace(monkeypatch):
    from ascender.recorder import cli as rcli
    monkeypatch.setattr(rcli, "resolve_workspace", lambda args: False)
    args = SimpleNamespace(workspace=None, snapshot=None, confirm=False, no_kube=False,
                           group="agent")
    assert tick._cmd(args) == 2
