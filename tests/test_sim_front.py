"""front.py (`blis front`, #209 phase 6) when BLIS does not answer.

test_sim_sweep.py runs the sweep with `blis front` answering. These tests
drive Front directly with a fake process: a binary that fails the pin
check, a `blis front` that does not start, takes too long, is interrupted
or is stopped, and reports that are refused or are not a FrontReport. They
also read the odd points of a report. No process is started and nothing
is read outside tmp_path.
"""
from __future__ import annotations

import json
import math
import subprocess

import pytest

from ascender.sim import facts as F
from ascender.sim import front as FR


class FakeProc:
    """Stands in for the Popen handle of one `blis front`. `on_wait` runs
    when the Front waits for it: it may return (out, err) or raise."""

    def __init__(self, rc=0, out="", err="", on_wait=None):
        self.rc, self.out, self.err, self.on_wait = rc, out, err, on_wait
        self.returncode = None
        self.kills = 0
        self.waits = []

    def communicate(self, timeout=None):
        self.waits.append(timeout)
        if self.returncode is not None:          # killed, or already done
            return "", ""
        if self.on_wait is not None:
            fn, self.on_wait = self.on_wait, None
            out, err = fn(self)
        else:
            out, err = self.out, self.err
        if self.returncode is None:              # a stop() meanwhile keeps its kill
            self.returncode = self.rc
        return out, err

    def poll(self):
        return self.returncode

    def kill(self):
        self.kills += 1
        if self.returncode is None:
            self.returncode = -9


def report(**over):
    doc = {"kind": FR.KIND, "schema_version": FR.VERSION, "points": []}
    doc.update(over)
    return json.dumps(doc)


@pytest.fixture
def pinned(monkeypatch):
    """The binary passes the pin check; front.py asks facts at run time."""
    monkeypatch.setattr(F, "binary_problems", lambda binary, entry=None: [])


def front(tmp_path, proc, **kw):
    """A Front whose popen hands back `proc` and records each call."""
    calls = []

    def popen(cmd, **pkw):
        calls.append((cmd, pkw))
        return proc
    return FR.Front(tmp_path / "blis", popen=popen, **kw), calls


def result(tmp_path, name, text=None):
    p = tmp_path / f"{name}.json"
    p.write_text(text if text is not None else json.dumps({"name": name}), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# lengths and result_name
# ---------------------------------------------------------------------------

def test_lengths_are_the_logs_of_the_mean_usable_token_counts():
    rows = [{"prompt_tokens": 100, "output_tokens": 10},
            {"prompt_tokens": 300, "output_tokens": 30},
            {"prompt_tokens": True, "output_tokens": 0},       # a bool and a zero: skipped
            {"prompt_tokens": "200", "output_tokens": None},   # not numbers: skipped
            {}]
    assert FR.lengths(rows) == {"lisl": round(math.log(200), 6),
                                "losl": round(math.log(20), 6)}


@pytest.mark.parametrize("rows", [
    [],
    [{"prompt_tokens": 100}],                                   # no output tokens
    [{"output_tokens": 10}],                                    # no prompt tokens
    [{"prompt_tokens": 0, "output_tokens": -1}],
    [{"prompt_tokens": False, "output_tokens": True}],
])
def test_lengths_with_no_usable_requests_is_none(rows):
    assert FR.lengths(rows) is None


def test_result_name_reads_the_results_own_name(tmp_path):
    assert FR.result_name(result(tmp_path, "dep-a-seed-1")) == "dep-a-seed-1"


@pytest.mark.parametrize("text", [None, "{not json", "[1, 2]", '{"name": ""}', "{}"])
def test_result_name_of_a_bad_or_nameless_file_is_none(tmp_path, text):
    p = tmp_path / "r.json"
    if text is not None:
        p.write_text(text, encoding="utf-8")
    assert FR.result_name(p) is None


def test_argv_names_the_context_only_when_there_is_one(tmp_path):
    r = result(tmp_path, "a")
    assert FR.argv(tmp_path / "blis", [r], None) == [str(tmp_path / "blis"), "front",
                                                      str(r.resolve())]
    assert FR.argv(tmp_path / "blis", [r], tmp_path / "c.json")[2:4] == [
        "--context", str(tmp_path / "c.json")]


# ---------------------------------------------------------------------------
# Front.run: what is started, and the answer
# ---------------------------------------------------------------------------

def test_a_run_writes_the_context_and_returns_the_report(tmp_path, pinned):
    proc = FakeProc(out=report(points=[]))
    f, calls = front(tmp_path, proc, timeout=7)
    ctx = {"*": {"lisl": 1.0, "losl": 2.0}}
    got = f.run([result(tmp_path, "a")], ctx, tmp_path)
    assert got["kind"] == FR.KIND and got["schema_version"] == FR.VERSION
    written = tmp_path / "front-context.json"
    assert json.loads(written.read_text(encoding="utf-8")) == ctx
    cmd, kw = calls[0]
    assert cmd[1:4] == ["front", "--context", str(written)]
    assert kw["stdin"] is subprocess.DEVNULL and kw["text"] is True
    assert proc.waits == [7.0]
    assert f._proc is None                     # the handle is let go after the run


@pytest.mark.parametrize("ctx", [None, {}])
def test_a_run_with_no_context_passes_none_and_writes_no_file(tmp_path, pinned, ctx):
    f, calls = front(tmp_path, FakeProc(out=report()))
    f.run([result(tmp_path, "a")], ctx, tmp_path)
    assert "--context" not in calls[0][0]
    assert not (tmp_path / "front-context.json").exists()


def test_a_binary_that_fails_the_pin_check_is_never_started(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "binary_problems",
                        lambda binary, entry=None: ["not the pinned binary", "sha256 differs"])
    f, calls = front(tmp_path, FakeProc(out=report()))
    with pytest.raises(FR.FrontError, match="not the pinned binary; sha256 differs"):
        f.run([result(tmp_path, "a")], {"*": {}}, tmp_path)
    assert calls == []
    assert not (tmp_path / "front-context.json").exists()


def test_a_blis_front_that_does_not_start_is_no_answer(tmp_path, pinned):
    def popen(cmd, **kw):
        raise FileNotFoundError(2, "No such file or directory")
    f = FR.Front(tmp_path / "blis", popen=popen)
    with pytest.raises(FR.FrontError, match=r"^`blis front` did not start: .*No such file"):
        f.run([result(tmp_path, "a")], None, tmp_path)
    assert f._proc is None


def test_a_blis_front_that_takes_too_long_is_killed_by_its_own_handle(tmp_path, pinned):
    def too_long(proc):
        raise subprocess.TimeoutExpired(["blis", "front"], 2.5)
    proc = FakeProc(on_wait=too_long)
    f, _ = front(tmp_path, proc, timeout=2.5)
    with pytest.raises(FR.FrontError, match=r"took over 2\.5 s and was stopped"):
        f.run([result(tmp_path, "a")], None, tmp_path)
    assert proc.kills == 1 and proc.poll() is not None
    assert proc.waits == [2.5, None]           # reaped after the kill
    assert f._proc is None


def test_an_interrupted_wait_never_leaves_blis_front_running(tmp_path, pinned):
    def interrupted(proc):
        raise KeyboardInterrupt
    proc = FakeProc(on_wait=interrupted)
    f, _ = front(tmp_path, proc)
    with pytest.raises(KeyboardInterrupt):
        f.run([result(tmp_path, "a")], None, tmp_path)
    assert proc.kills == 1 and proc.poll() is not None
    assert f._proc is None


# ---------------------------------------------------------------------------
# Front.stop
# ---------------------------------------------------------------------------

def test_stop_before_a_run_starts_nothing(tmp_path, pinned):
    f, calls = front(tmp_path, FakeProc(out=report()))
    f.stop()                                   # nothing started yet: nothing to kill
    with pytest.raises(FR.FrontError, match="^the run was stopped$"):
        f.run([result(tmp_path, "a")], None, tmp_path)
    assert calls == []


def test_stop_during_a_run_kills_it_by_its_own_handle(tmp_path, pinned):
    seen = {}

    def stopped_meanwhile(proc):
        seen["handle"] = f._proc
        f.stop()                               # another thread's stop, mid-wait
        return report(), ""
    proc = FakeProc(on_wait=stopped_meanwhile)
    f, _ = front(tmp_path, proc)
    with pytest.raises(FR.FrontError, match="^the run was stopped$"):
        f.run([result(tmp_path, "a")], None, tmp_path)
    assert seen["handle"] is proc
    assert proc.kills == 1


def test_stop_after_blis_front_has_ended_kills_nothing(tmp_path):
    proc = FakeProc()
    proc.returncode = 0
    f = FR.Front(tmp_path / "blis")
    f._proc = proc
    f.stop()
    assert proc.kills == 0


# ---------------------------------------------------------------------------
# Front.run: refusals and reports that are not a FrontReport
# ---------------------------------------------------------------------------

def test_a_refusal_gives_blis_own_last_line(tmp_path, pinned):
    err = "reading context\nError: the model's figures cannot be filled\n\n"
    f, _ = front(tmp_path, FakeProc(rc=1, err=err))
    with pytest.raises(FR.FrontError) as e:
        f.run([result(tmp_path, "a")], None, tmp_path)
    assert str(e.value) == ("`blis front` refused (exit 1): "
                            "Error: the model's figures cannot be filled")


@pytest.mark.parametrize("err", ["", None, "  \n\n"])
def test_a_refusal_with_no_message_says_so(tmp_path, pinned, err):
    f, _ = front(tmp_path, FakeProc(rc=2, err=err))
    with pytest.raises(FR.FrontError, match=r"^`blis front` refused \(exit 2\): no message$"):
        f.run([result(tmp_path, "a")], None, tmp_path)


@pytest.mark.parametrize("out", ["", "not json", "[1"])
def test_output_that_is_not_json_is_no_report(tmp_path, pinned, out):
    f, _ = front(tmp_path, FakeProc(out=out))
    with pytest.raises(FR.FrontError, match="^`blis front` printed no report$"):
        f.run([result(tmp_path, "a")], None, tmp_path)


@pytest.mark.parametrize("out", ['[{"kind": "FrontReport"}]', '"FrontReport"',
                                 json.dumps({"kind": "Result", "schema_version": 2}),
                                 json.dumps({"schema_version": 2})])
def test_a_document_that_is_not_a_frontreport_is_refused(tmp_path, pinned, out):
    f, _ = front(tmp_path, FakeProc(out=out))
    with pytest.raises(FR.FrontError, match="not a FrontReport$"):
        f.run([result(tmp_path, "a")], None, tmp_path)


@pytest.mark.parametrize("version", [1, 3, "2", None])
def test_a_frontreport_of_another_schema_version_is_refused(tmp_path, pinned, version):
    f, _ = front(tmp_path, FakeProc(out=report(schema_version=version)))
    with pytest.raises(FR.FrontError) as e:
        f.run([result(tmp_path, "a")], None, tmp_path)
    assert str(e.value) == (f"`blis front` printed a FrontReport of schema version "
                            f"{version!r}; Ascender reads version 2")


# ---------------------------------------------------------------------------
# points and summary
# ---------------------------------------------------------------------------

def test_points_skips_foreign_points_and_unanswered_fronts():
    rep = {"points": [
        "not a point",
        {"name": "someone-else"},                               # not one of the sweep's
        {"name": "dep-a", "basis": "simulated", "fronts": {
            "XI": {"answered": True, "on_front": 1, "front_score": 0.75},
            "XT": {"answered": False, "on_front": True, "front_score": 9},   # unanswered
            "IT": "not a front",
            # XIT missing
        }},
    ]}
    got = FR.points(rep, {"dep-a": "v1"})
    assert got == {"v1": {"result": "dep-a", "basis": "simulated",
                          "on_front": {"XI": True}, "front_score": {"XI": 0.75},
                          "estimated": []}}


def test_points_keeps_estimated_fronts_and_why():
    rep = {"points": [
        {"name": "dep-a", "fronts": {
            "XI": {"estimated": True, "on_front": False, "front_score": 0.1},
            "XIT": {"answered": True, "estimated": True, "on_front": True,
                    "front_score": 0.4}}, "estimated_because": "throughput extrapolated"},
        {"name": "dep-b", "fronts": "not a mapping", "excluded": "no requests finished",
         "estimated_because": "ignored when excluded is given"},
    ]}
    got = FR.points(rep, {"dep-a": "v1", "dep-b": "v2"})
    assert got["v1"]["estimated"] == ["XI", "XIT"]
    assert got["v1"]["on_front"] == {"XI": False, "XIT": True}
    assert got["v1"]["why"] == "throughput extrapolated"
    assert got["v2"] == {"result": "dep-b", "basis": None, "on_front": {},
                         "front_score": {}, "estimated": [], "why": "no requests finished"}


@pytest.mark.parametrize("rep", [{}, {"points": None}, {"points": []}])
def test_points_of_a_report_with_no_points_is_empty(rep):
    assert FR.points(rep, {"dep-a": "v1"}) == {}


def test_summary_keeps_only_what_the_report_states():
    rep = {"epsilon": 0.05, "front_basis": None, "artifact": "a.json",
           "points": [{"name": "dep-a", "fronts": {}}]}
    got = FR.summary(rep, {"dep-a": "v1"})
    assert got["ran"] is True and got["note"] == FR.NOTE
    assert got["fronts"] == FR.FRONT_WORDS
    assert got["epsilon"] == 0.05 and got["artifact"] == "a.json"
    assert "front_basis" not in got and "certification" not in got
    assert set(got["points"]) == {"v1"}
