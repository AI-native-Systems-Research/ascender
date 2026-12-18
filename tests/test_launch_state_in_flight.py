"""A run the runtime has not finished spawning is in flight.

The runtime's status answer has two states: `state`, what it stores
(reserved, spawning, running, exited, then the terminal ones), and
`lifecycle`, what it reports (accepted, running, cancel_requested,
recovery_required, then the terminal ones). Ascender's in-flight lists name
the reported ones. Right after a launch the stored state is often still
`spawning`, and how long it stays there depends on how busy the machine is.
These tests hold every live run at that moment, so what they check does not
depend on timing: the simulator stays one at a time, and the finding reads
as running.

Temp workspaces only (tests/phase4_fakes.World, the no-cost fake engine).
"""
from __future__ import annotations

from ascender.cases import stages, store
from phase4_fakes import world  # noqa: F401  (fixture)
from scheduled_fakes import UNDER, Session, set_limit, turn_on

LIMIT = {"hours": 1, "dollars": 5}
RUN = {"rung": 2, "estimate": UNDER, "experiment": "sleep_until_signalled"}


def _still_spawning(appr):
    """Every live run answers as one the supervisor is still starting."""
    real = appr.status

    def status(study, inv_id):
        st = real(study, inv_id)
        if st.get("terminal"):
            return st
        return dict(st, state="spawning", lifecycle="accepted")
    appr.status = status


def _launched(w, s, cids):
    out = []
    for cid in cids:
        for sd in store.LocalWorkQueue(w.ws).get(cid).get("studies") or []:
            out += [(cid, w.ws / sd["path"], a["invocation"])
                    for a in s.appr.launch_approvals(w.ws / sd["path"]) if a.get("invocation")]
    return out


def _stop_all(w, s, runs):
    for _cid, study, inv in runs:
        w.rt(study, "cancel", inv, "--reason", "test over")
        w.wait_done(study, inv)


def test_a_run_still_spawning_keeps_the_simulator_busy(world, monkeypatch):
    w = world
    turn_on(w)
    set_limit(w, LIMIT)
    other = w.add_case("p1-20261121-y", title="Replies are slow at the busiest hour")
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")
    s = Session(w, default=RUN)
    _still_spawning(s.appr)
    try:
        s.run()
    finally:
        runs = _launched(w, s, (w.case_id, other))
        _stop_all(w, s, runs)
    assert len(runs) == 1, runs
    running = runs[0][0]
    waiting = other if running == w.case_id else w.case_id
    # Its next box runs BLIS too (the twin's check, or the run): it waits.
    assert s.stops()[waiting][0] == "busy" and s.stops()[waiting][1] in ("check", "launch"), \
        s.stops()


def test_a_run_still_spawning_reads_as_running(world, monkeypatch):
    w = world
    turn_on(w)
    set_limit(w, LIMIT)
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")
    s = Session(w, default=RUN)
    _still_spawning(s.appr)
    try:
        doc = s.run()
        runs = _launched(w, s, (w.case_id,))
        assert len(runs) == 1, runs
        (_cid, _study, inv) = runs[0]
        assert stages.simulator_busy(w.ws, s.appr) == [f"{w.case_id}: {inv} (accepted)"]
        (launch,) = store.LocalWorkQueue(w.ws).get(w.case_id)["launches"]
        assert launch["state"] in stages.IN_FLIGHT, launch
        assert s.stops()[w.case_id] == ("running", None), s.done
        assert doc["simulator_busy"] == [w.case_id]
    finally:
        _stop_all(w, s, _launched(w, s, (w.case_id,)))
