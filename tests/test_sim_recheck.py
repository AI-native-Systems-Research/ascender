"""Moving to a new BLIS release (ascender/sim/recheck.py, `ascender sim
recheck`; issue #209, phase 9).

Everything is made up and lives under tmp_path: the workspace, finding,
twin, traffic and day of tests/test_sim_check_run.py (pool `pool-a`), and
two fake `blis` binaries (tests/blis_fakes.py): the "old" one the first
check ran on, and a "new" one whose made-up TTFT is 400 ms higher. Moving
the pin is a monkeypatch of the lock's entry (the lock file is never
edited). No workspace is read and no real binary runs. Every process a
test starts is stopped through its own handle.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from ascender import ledger
from ascender.investigation import doctor, upstreams as U
from ascender.sim import check as CK, lock as LK, recheck as RC
from blis_fakes import make_fake_blis, pin_fake
from test_sim_check_run import CASE, Ws, _cli

TOL = {"level": 100.0, "shape": -1.0}
SAID = "Avery said: yes, go ahead with {code}"


def _new_binary(tmp, *, extra_ms=400):
    """A second fake binary: the same answers, but TTFT `extra_ms` higher."""
    b = make_fake_blis(tmp / "new")
    text = b.read_text()
    old = "ttft = int((100 + 20 * rate + seed + extra) * 1000)"
    assert old in text
    b.write_text(text.replace(old, f"ttft = int((100 + 20 * rate + seed + extra + {extra_ms})"
                                   " * 1000)"))
    return b


class Moved:
    """A workspace whose twin passed its check on the old binary, then the
    owner moved the pin to the new one."""

    def __init__(self, tmp, monkeypatch, *, extra_ms=400):
        self.w = Ws(tmp, monkeypatch).measured()
        self.w.tolerance(TOL)
        assert self.w.run()["doc"]["outcome"] == "passed"
        self.old_sha = U.sha256_file(self.w.binary)
        self.old_check = (self.w.twin / CK.CHECK).read_bytes()
        self.binary = _new_binary(tmp, extra_ms=extra_ms)
        pin_fake(monkeypatch, self.binary)
        self.sha = U.sha256_file(self.binary)
        assert self.sha != self.old_sha
        self.ws = self.w.ws

    def run(self, **kw):
        return RC.run(self.ws, binary=self.binary, **kw)

    def out(self):
        return self.w.twin / RC.TWIN_SUB / self.sha[:RC.CODE_LEN]


@pytest.fixture
def m(tmp_path, monkeypatch):
    return Moved(tmp_path, monkeypatch)


# --------------------------------------------------------------------------- #
# The gate
# --------------------------------------------------------------------------- #


def test_no_move_no_wait(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch).measured()
    w.tolerance(TOL)
    w.run()
    g = RC.gate(w.ws)
    assert g["state"] == "ok" and "no check in this workspace" in g["why"]
    assert RC.moved_from(w.ws) == []
    res = RC.run(w.ws, binary=w.binary)
    assert res["state"] == "nothing" and "nothing to recheck" in res["why"]
    with pytest.raises(RC.RecheckError, match="nothing waits for a yes"):
        RC.approve(w.ws, "0" * 12, who="Avery", quote="yes 000000000000", environ={})


def test_a_moved_pin_stops_the_check_until_the_recheck(m):
    g = RC.gate(m.ws)
    assert g["state"] == "recheck"
    assert "`ascender sim recheck`" in g["why"] and m.old_sha[:12] in g["why"]
    assert g["moved_from"] == [{"sha256": m.old_sha, "ref": g["ref"]}]
    # The check refuses: the twin's check.json is the old binary's record.
    with pytest.raises(CK.CheckError, match="ascender sim recheck"):
        CK.run(m.ws, CASE, binary=m.binary, by="test")
    assert (m.w.twin / CK.CHECK).read_bytes() == m.old_check


def test_an_old_line_that_names_only_its_release_counts_as_a_move(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    ref = U.entry("blis")["ref"]
    p = CK.log_path(w.ws)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"check_id": "a1", "blis": ref}) + "\n")
    assert RC.gate(w.ws)["state"] == "ok"
    p.write_text(json.dumps({"check_id": "a1", "blis": "v0.0.1-made-up"}) + "\n")
    g = RC.gate(w.ws)
    assert g["state"] == "recheck" and "BLIS v0.0.1-made-up" in g["why"]


# --------------------------------------------------------------------------- #
# The recheck
# --------------------------------------------------------------------------- #


def test_the_recheck_writes_beside_the_old_check_and_shows_the_drop(m):
    res = m.run()
    assert res["state"] == "done"
    doc = res["doc"]
    # The old check.json stays as it was; the new one is beside it, with a copy.
    assert (m.w.twin / CK.CHECK).read_bytes() == m.old_check
    assert (m.out() / RC.OLD_COPY).read_bytes() == m.old_check
    new = json.loads((m.out() / CK.CHECK).read_text())
    old = json.loads(m.old_check)
    assert new["blis"]["binary_sha256"] == m.sha
    assert new["recheck"]["of"] == old["check_id"] and new["check_id"] != old["check_id"]
    assert new["seeds"] == old["seeds"] and new["asked"] is None
    # What was measured on the day is the old check's.
    for k, v in new["metrics"].items():
        assert [x["measured"] for x in v["windows"]] == \
            [x["measured"] for x in old["metrics"][k]["windows"]]
    # Each seed ran on the new binary.
    runs = [c for c in m.w.calls() if c[:1] == ["run"]]
    assert sum(1 for c in runs if c[0] == "run") == 10      # 5 old, 5 new
    # checks.jsonl: the old line and the recheck's, which names the old one.
    lines = CK.read_log(m.ws)
    assert [x.get("recheck_of") for x in lines] == [None, old["check_id"]]
    assert [x["binary_sha256"] for x in lines] == [m.old_sha, m.sha]
    # The summary: TTFT is 400 ms higher, so the level rose: a drop.
    (row,) = doc["twins"]
    assert row["state"] == "rechecked" and row["case_id"] == CASE
    assert row["new"]["level"] > row["old"]["level"] and row["change"]["level"] > 0
    assert any("level rose" in x for x in row["worse"])
    pool = doc["pools"]["pool-a"]
    assert pool["rechecked"] == 1 and pool["worse"] == 1 and pool["drop"]
    assert pool["change"]["level"] == row["change"]["level"]
    assert doc["drop"] and doc["complete"]
    text = "\n".join(doc["lines"])
    assert "Accuracy dropped" in text and "pool-a: 1 twins, 1 rechecked; level" in text
    assert doc["short_code"] in text and "--approve" in text
    assert json.loads(RC.summary_path(m.ws, m.sha).read_text())["sha256"] == doc["sha256"]
    g = RC.gate(m.ws)
    assert g["state"] == "approve" and g["short_code"] == doc["short_code"]
    assert "waits for the owner's yes" in g["why"]


def test_a_second_run_skips_the_twins_already_rechecked(m):
    m.run()
    n = len(m.w.calls())
    res = m.run()
    assert len(m.w.calls()) == n
    (row,) = res["doc"]["twins"]
    assert row["state"] == "rechecked" and row["resumed"]
    assert len(CK.read_log(m.ws)) == 2


def test_the_recheck_can_be_stopped_and_resumed(m):
    state = {}

    def popen(*a, **kw):        # the owner stops it while the first seed runs
        p = subprocess.Popen(*a, **kw)
        state["stopped"] = True
        state["runner"].stop()
        return p
    res = m.run(popen=popen, state=state)
    assert res["state"] == "stopped"
    doc = res["doc"]
    assert not doc["complete"] and doc["twins"][0]["state"] == "pending"
    assert "stopped part way" in "\n".join(doc["lines"])
    assert not (m.out() / CK.CHECK).exists()
    assert LK.holder(m.ws) is None
    g = RC.gate(m.ws)
    assert g["state"] == "recheck" and "stopped part way" in g["why"]
    with pytest.raises(RC.RecheckError, match="ascender sim recheck"):
        RC.approve(m.ws, doc["short_code"], who="Avery",
                   quote=SAID.format(code=doc["short_code"]), environ={})
    res = m.run()
    assert res["state"] == "done" and res["doc"]["complete"]
    assert RC.gate(m.ws)["state"] == "approve"


def test_a_twin_the_new_binary_can_t_run_is_worse(m, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_RUN", "fail")
    doc = m.run()["doc"]
    (row,) = doc["twins"]
    assert row["state"] == "failed" and "could not check it" in row["why"]
    assert doc["drop"] and doc["pools"]["pool-a"]["failed"] == 1
    assert doc["complete"]


def test_a_small_move_in_the_scores_is_not_worse():
    """A new binary nearly always moves the scores a little: a move within
    the margins is shown, but is not a drop."""
    old = {"level": 0.12, "shape": 0.85, "outcome": "passed"}
    assert RC._worse(old, {"level": 0.125, "shape": 0.86, "outcome": "passed"}) == []
    assert RC._worse(old, {"level": 0.12 + RC.LEVEL_MARGIN, "shape": 0.85 - RC.SHAPE_MARGIN,
                           "outcome": "passed"}) == []
    assert RC._worse(old, {"level": 0.14, "shape": 0.85, "outcome": "passed"}) == \
        ["level rose from 12% to 14%"]
    assert RC._worse(old, {"level": 0.12, "shape": 0.82, "outcome": "passed"}) == \
        ["shape fell from 0.85 to 0.82"]


def test_the_outcomes_are_judged_by_the_same_tolerance():
    old = {"level": 0.20, "shape": 0.80, "outcome": "passed"}
    new = {"level": 0.20, "shape": 0.80, "outcome": "failed"}
    assert RC._worse(old, new, "passed") == \
        ["by the same tolerance, its check passed and now says failed"]
    # The owner's hand-given pass is not the tolerance's: no drop by itself.
    assert RC._worse(old, dict(new, outcome="waits"), "waits") == []
    sc = {"level": 0.20, "shape": 0.80, "level_measure": "ttft_p50",
          "shape_measure": "ttft_p50", "latency_not_compared": []}
    assert RC._judged({"scores": sc}, {"set": True, "level": 0.25, "shape": 0.7}) == "passed"
    assert RC._judged({"scores": sc}, {"set": False, "level": None, "shape": None}) == "waits"
    assert RC._judged({}, {"set": True, "level": 0.25, "shape": 0.7}) is None


def test_a_twin_the_owner_passed_by_hand_is_not_a_drop(tmp_path, monkeypatch):
    """No guide.sim_tolerance (the default): the old check waited and the
    owner answered pass. The new binary scores it the same, and the recheck
    waits too, as no recheck asks the owner. That is no drop."""
    from ascender.cases import stages
    w = Ws(tmp_path, monkeypatch).measured()
    old = w.run()["doc"]
    assert old["outcome"] == "waits"
    stages.supply_value(w.ws, CASE, key=CK.fact_key(old["check_id"]), choice="supply",
                        value="pass", who="Avery", source="chat")
    assert CK.outcome(w.case(), old)["outcome"] == "passed"
    binary = _new_binary(tmp_path, extra_ms=0)
    pin_fake(monkeypatch, binary)
    doc = RC.run(w.ws, binary=binary)["doc"]
    (row,) = doc["twins"]
    assert row["state"] == "rechecked"
    assert (row["old"]["outcome"], row["new"]["outcome"]) == ("passed", "waits")
    assert row["change"] == {"level": 0.0, "shape": 0.0}
    assert row["worse"] == [] and not doc["drop"]
    assert not doc["pools"]["pool-a"]["drop"]
    text = "\n".join(doc["lines"])
    assert "Accuracy dropped" not in text and "No drop in accuracy" in text


def test_a_twin_changed_since_its_check_is_skipped(m):
    (m.w.twin / "flags.json").write_text(json.dumps({"--num-instances": 3}))
    doc = m.run()["doc"]
    (row,) = doc["twins"]
    assert row["state"] == "skipped" and "changed since" in row["why"]
    assert not doc["drop"]


def test_with_no_kept_twin_only_the_yes_is_needed(m):
    shutil.rmtree(m.w.twin)
    assert RC.kept_twins(m.ws) == []
    g = RC.gate(m.ws)
    assert g["state"] == "recheck"          # checks.jsonl still names the old binary
    doc = m.run()["doc"]
    assert doc["twins"] == [] and doc["complete"] and not doc["drop"]
    assert "no kept twins to recheck" in "\n".join(doc["lines"])
    code = RC.gate(m.ws)["short_code"]
    assert RC.approve(m.ws, code, who="Avery", quote=SAID.format(code=code),
                      environ={})["state"] == "approved"
    assert RC.gate(m.ws)["state"] == "ok"


def test_the_recheck_takes_the_blis_lock(m):
    with LK.hold(m.ws, "the check of made-up-2"):
        with pytest.raises(RC.RecheckError, match="one BLIS run at a time"):
            m.run()


def test_the_recheck_runs_only_the_pinned_binary(m):
    with pytest.raises(RC.RecheckError, match="the lock pins"):
        RC.run(m.ws, binary=m.w.binary)


def test_kept_twins_include_set_aside_rounds_and_case_folders(m):
    from ascender.cases import store
    other = m.ws / store.CASES / "made-up-case" / RC.STUDIES / "s9" / "twin"
    other.mkdir(parents=True)
    for name in ("scenario.yaml", CK.CHECK):
        (other / name).write_text((m.w.twin / name).read_text())
    got = RC.kept_twins(m.ws)
    assert got == [m.w.twin, other]


# --------------------------------------------------------------------------- #
# The owner's yes
# --------------------------------------------------------------------------- #


def test_only_the_owner_s_yes_with_the_code_opens_the_new_binary(m):
    code = m.run()["doc"]["short_code"]
    with pytest.raises(RC.RecheckError, match="not the short code"):
        RC.approve(m.ws, "f" * 12, who="Avery", quote="yes ffffffffffff", environ={})
    with pytest.raises(RC.RecheckError, match="do not hold the recheck's short code"):
        RC.approve(m.ws, code, who="Avery", quote="yes, go ahead", environ={})
    with pytest.raises(RC.RecheckError, match="own words"):
        RC.approve(m.ws, code, who="Avery", quote="", environ={})
    with pytest.raises(RC.RecheckError, match="not a person"):
        RC.approve(m.ws, code, who="agent", quote=SAID.format(code=code), environ={})
    with pytest.raises(RC.RecheckError, match="only the owner"):
        RC.approve(m.ws, code, who="Avery", quote=SAID.format(code=code), source="tick",
                   environ={})
    from ascender import unattended
    with pytest.raises(unattended.Refused):
        RC.approve(m.ws, code, who="Avery", quote=SAID.format(code=code),
                   environ={"ASCENDER_UNATTENDED": "1"})
    assert RC.gate(m.ws)["state"] == "approve"
    res = RC.approve(m.ws, code, who="Avery", quote=SAID.format(code=code), environ={})
    assert res["state"] == "approved"
    (ev,) = [e for e in ledger.read(ledger.workspace_events(m.ws))
             if e["kind"] == RC.APPROVED]
    assert ev["who"] == "Avery" and ev["source"] == "chat"
    assert ev["detail"]["binary_sha256"] == m.sha and ev["detail"]["drop"]
    assert ev["detail"]["quote"] == SAID.format(code=code)
    g = RC.gate(m.ws)
    assert g["state"] == "ok" and "Avery said yes" in g["why"]
    assert RC.approve(m.ws, code, who="Avery", quote=SAID.format(code=code),
                      environ={})["state"] == "already"
    # The check runs on the new binary now; the recheck keeps the old record.
    assert CK.run(m.ws, CASE, binary=m.binary, by="test")["doc"]["blis"]["binary_sha256"] \
        == m.sha
    assert (m.out() / RC.OLD_COPY).read_bytes() == m.old_check


# --------------------------------------------------------------------------- #
# The command and the doctor
# --------------------------------------------------------------------------- #


def test_the_command_runs_shows_and_records_the_yes(m):
    ws = str(m.ws)
    code, out, err = _cli("sim", "recheck", "--workspace", ws, "--binary", str(m.binary))
    assert code == 0, err
    assert "wrote " in out and "Accuracy dropped" in out
    short = RC.gate(m.ws)["short_code"]
    code, out, _err = _cli("sim", "recheck", "--show", "--workspace", ws)
    assert code == 0 and "approve" in out and short in out
    code, _out, err = _cli("sim", "recheck", "--approve", short, "--who", "Avery",
                           "--quote", "no code here", "--workspace", ws)
    assert code == 2 and "short code" in err
    code, out, err = _cli("sim", "recheck", "--approve", short, "--who", "Avery",
                          "--quote", SAID.format(code=short), "--workspace", ws)
    assert code == 0 and "recorded the yes" in out, err
    assert RC.gate(m.ws)["state"] == "ok"


def test_the_command_exits_2_when_it_can_t_run(m):
    with LK.hold(m.ws, "the check of made-up-2"):
        code, _out, err = _cli("sim", "recheck", "--workspace", str(m.ws), "--binary",
                               str(m.binary))
    assert code == 2 and "one BLIS run at a time" in err


def test_the_help_says_how_long_it_may_take():
    import io
    from contextlib import redirect_stdout
    from ascender import cli
    text = io.StringIO()
    with redirect_stdout(text), pytest.raises(SystemExit):
        cli.build_parser().parse_args(["sim", "recheck", "--help"])
    words = " ".join(text.getvalue().split())
    assert "can take hours" in words and "CPU" in words and "--approve" in words


def test_the_doctor_says_the_pin_moved_and_the_recheck_is_not_done(m):
    assert doctor.blis_recheck_info(None)["state"] is None
    info = doctor.blis_recheck_info(m.ws)
    assert info["state"] == "recheck" and "ascender sim recheck" in info["why"]
    m.run()
    assert doctor.blis_recheck_info(m.ws)["state"] == "approve"
