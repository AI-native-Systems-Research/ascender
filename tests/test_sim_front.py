"""ascender/sim/front.py on its own: `blis front`'s refusals, stops and
odd reports (issue #209, phase 6).

tests/test_sim_sweep.py runs the Front inside a whole sweep with a fake
`blis`. These tests drive the Front directly with a fake Popen, so the
paths a sweep rarely takes are checked one by one: a binary that is not
the pinned one, a process that does not start, takes too long, is stopped
or interrupted, and a report that is not the one Ascender reads.

Everything is made up and lives under tmp_path. No process is started:
the fake Popen only records what it was asked to do, and the Front stops
it through its own handle.
"""
from __future__ import annotations

import json
import math
import subprocess

import pytest

from ascender.sim import facts as F
from ascender.sim import front as FR


class FakeProc:
    """Stands in for the `blis front` process. `on_communicate(proc,
    timeout)` decides what the first communicate() does."""

    def __init__(self, *, out="", err="", code=0, on_communicate=None):
        self.out, self.err, self.code = out, err, code
        self.on_communicate = on_communicate
        self.returncode = None
        self.killed = 0
        self.communicated = 0

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed += 1
        if self.returncode is None:
            self.returncode = -9

    def communicate(self, timeout=None):
        self.communicated += 1
        if self.communicated == 1 and self.on_communicate is not None:
            self.on_communicate(self, timeout)
        if self.returncode is None:
            self.returncode = self.code
        return self.out, self.err


class FakePopen:
    def __init__(self, proc=None, error=None):
        self.proc, self.error, self.calls = proc, error, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.error is not None:
            raise self.error
        return self.proc


def _report(**extra):
    return json.dumps({"kind": FR.KIND, "schema_version": FR.VERSION, "points": [], **extra})


@pytest.fixture
def pinned(monkeypatch):
    """The binary passes the pin check, without a real binary."""
    monkeypatch.setattr(F, "binary_problems", lambda binary, entry=None: [])


def _front(tmp_path, proc=None, error=None, **kw):
    popen = FakePopen(proc, error)
    return FR.Front(tmp_path / "blis", popen=popen, **kw), popen


# --------------------------------------------------------------------------- #
# The context and the Result names
# --------------------------------------------------------------------------- #


def test_lengths_are_logs_of_the_mean_prompt_and_output_tokens():
    rows = [{"prompt_tokens": 50, "output_tokens": 10},
            {"prompt_tokens": 150, "output_tokens": 30},
            # Not counted: a bool, a zero, a missing value, a string.
            {"prompt_tokens": True, "output_tokens": 0},
            {"output_tokens": "40"}]
    assert FR.lengths(rows) == {"lisl": round(math.log(100), 6),
                                "losl": round(math.log(20), 6)}


@pytest.mark.parametrize("rows", [
    [],
    [{"prompt_tokens": 100}],                        # no output tokens
    [{"output_tokens": 100}],                        # no prompt tokens
    [{"prompt_tokens": False, "output_tokens": True}],
])
def test_lengths_are_none_when_no_request_has_both(rows):
    assert FR.lengths(rows) is None


def test_result_name_reads_the_results_own_name(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"name": "pool-a-v1-seed1"}), encoding="utf-8")
    assert FR.result_name(p) == "pool-a-v1-seed1"


@pytest.mark.parametrize("text", [None, "{not json", "[1, 2]", '{"name": ""}', "{}"])
def test_result_name_is_none_for_a_file_with_no_name(tmp_path, text):
    p = tmp_path / "r.json"
    if text is not None:
        p.write_text(text, encoding="utf-8")
    assert FR.result_name(p) is None


def test_argv_gives_context_only_when_there_is_one(tmp_path):
    files = [tmp_path / "a.json", tmp_path / "b.json"]
    assert FR.argv(tmp_path / "blis", files, None) == [
        str(tmp_path / "blis"), "front", *[str(f.resolve()) for f in files]]
    ctx = tmp_path / "front-context.json"
    assert FR.argv(tmp_path / "blis", files[:1], ctx)[1:4] == ["front", "--context", str(ctx)]


# --------------------------------------------------------------------------- #
# Running `blis front`
# --------------------------------------------------------------------------- #


def test_a_binary_that_is_not_the_pinned_one_is_never_started(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "binary_problems",
                        lambda binary, entry=None: ["its sha256 is not the pinned one",
                                                    "it is not executable"])
    front, popen = _front(tmp_path, FakeProc(out=_report()))
    with pytest.raises(FR.FrontError) as e:
        front.run([tmp_path / "a.json"], {"*": {"lisl": 1.0}}, tmp_path)
    assert str(e.value) == "its sha256 is not the pinned one; it is not executable"
    assert popen.calls == []
    assert not (tmp_path / "front-context.json").exists()


def test_a_run_with_context_writes_it_and_passes_it(tmp_path, pinned):
    front, popen = _front(tmp_path, FakeProc(out=_report(epsilon=0.1)))
    ctx = {"*": {"lisl": 4.6, "losl": 3.0}}
    doc = front.run([tmp_path / "a.json"], ctx, tmp_path)
    assert doc["kind"] == FR.KIND and doc["epsilon"] == 0.1
    written = tmp_path / "front-context.json"
    assert json.loads(written.read_text(encoding="utf-8")) == ctx
    cmd, kw = popen.calls[0]
    assert cmd[2:4] == ["--context", str(written)]
    assert kw["stdin"] is subprocess.DEVNULL and kw["text"] is True


def test_a_run_without_context_writes_no_file(tmp_path, pinned):
    front, popen = _front(tmp_path, FakeProc(out=_report()))
    front.run([tmp_path / "a.json"], None, tmp_path)
    assert "--context" not in popen.calls[0][0]
    assert not (tmp_path / "front-context.json").exists()


def test_a_front_stopped_before_it_runs_starts_nothing(tmp_path, pinned):
    front, popen = _front(tmp_path, FakeProc(out=_report()))
    front.stop()                         # nothing started yet: nothing to kill
    with pytest.raises(FR.FrontError, match="the run was stopped"):
        front.run([tmp_path / "a.json"], None, tmp_path)
    assert popen.calls == []


def test_a_process_that_does_not_start_is_no_answer(tmp_path, pinned):
    front, _ = _front(tmp_path, error=FileNotFoundError("no such file"))
    with pytest.raises(FR.FrontError, match=r"`blis front` did not start: no such file"):
        front.run([tmp_path / "a.json"], None, tmp_path)
    assert front._proc is None


def test_a_process_that_takes_too_long_is_killed_by_its_own_handle(tmp_path, pinned):
    def too_long(proc, timeout):
        assert timeout == 2.5
        raise subprocess.TimeoutExpired("blis", timeout)

    proc = FakeProc(on_communicate=too_long)
    front, _ = _front(tmp_path, proc, timeout=2.5)
    with pytest.raises(FR.FrontError, match=r"took over 2.5 s and was stopped"):
        front.run([tmp_path / "a.json"], None, tmp_path)
    assert proc.killed >= 1 and proc.communicated == 2 and front._proc is None


def test_an_interrupt_never_leaves_the_process_running(tmp_path, pinned):
    def interrupted(proc, timeout):
        raise KeyboardInterrupt

    proc = FakeProc(on_communicate=interrupted)
    front, _ = _front(tmp_path, proc)
    with pytest.raises(KeyboardInterrupt):
        front.run([tmp_path / "a.json"], None, tmp_path)
    assert proc.killed == 1 and proc.communicated == 2 and front._proc is None


def test_stop_while_running_kills_it_and_the_run_gives_no_answer(tmp_path, pinned):
    holder = {}

    def stopped_meanwhile(proc, timeout):
        holder["front"].stop()           # another thread's stop, while it runs

    proc = FakeProc(out=_report(), on_communicate=stopped_meanwhile)
    front, _ = _front(tmp_path, proc)
    holder["front"] = front
    with pytest.raises(FR.FrontError, match="the run was stopped"):
        front.run([tmp_path / "a.json"], None, tmp_path)
    assert proc.killed == 1
    front.stop()                         # already over: nothing more to kill
    assert proc.killed == 1


@pytest.mark.parametrize("err, said", [
    ("loading artifact\nmodel figures cannot be filled: chip-x\n\n", "chip-x"),
    ("", "no message"),
    ("  \n", "no message"),
])
def test_a_refusal_says_blis_last_line(tmp_path, pinned, err, said):
    front, _ = _front(tmp_path, FakeProc(err=err, code=3))
    with pytest.raises(FR.FrontError) as e:
        front.run([tmp_path / "a.json"], None, tmp_path)
    assert str(e.value).startswith("`blis front` refused (exit 3): ")
    assert str(e.value).endswith(said)


@pytest.mark.parametrize("out, said", [
    ("not json", "printed no report"),
    ("[1, 2]", "not a FrontReport"),
    (json.dumps({"kind": "Result", "schema_version": FR.VERSION}), "not a FrontReport"),
    (json.dumps({"kind": FR.KIND, "schema_version": 1}), "schema version 1; Ascender reads "
                                                         f"version {FR.VERSION}"),
    (json.dumps({"kind": FR.KIND}), "schema version None"),
])
def test_a_report_ascender_cannot_read_is_no_answer(tmp_path, pinned, out, said):
    front, _ = _front(tmp_path, FakeProc(out=out))
    with pytest.raises(FR.FrontError, match=said):
        front.run([tmp_path / "a.json"], None, tmp_path)


# --------------------------------------------------------------------------- #
# Reading the report
# --------------------------------------------------------------------------- #


def test_points_keep_only_the_sweeps_points_and_their_answered_fronts():
    report = {"points": [
        "not a point",
        {"name": "someone-else", "fronts": {"XI": {"answered": True}}},
        {"name": "r-v1", "basis": "measured", "excluded": "no TTFT",
         "fronts": {"XI": {"answered": True, "on_front": 1, "front_score": 0.7},
                    "XT": {"answered": False, "on_front": True, "front_score": 0.9},
                    "IT": "not a front",
                    "XIT": {"estimated": True, "on_front": False, "front_score": 0.2}}},
        {"name": "r-v2", "fronts": ["not", "a", "mapping"],
         "estimated_because": "one seed only"},
        {"name": "r-v3", "fronts": {}},
    ]}
    got = FR.points(report, {"r-v1": "v1", "r-v2": "v2", "r-v3": "v3"})
    assert set(got) == {"v1", "v2", "v3"}
    assert got["v1"] == {"result": "r-v1", "basis": "measured",
                         "on_front": {"XI": True, "XIT": False},
                         "front_score": {"XI": 0.7, "XIT": 0.2},
                         "estimated": ["XIT"], "why": "no TTFT"}
    assert got["v2"]["on_front"] == {} and got["v2"]["why"] == "one seed only"
    assert "why" not in got["v3"]


def test_points_of_a_report_with_none():
    assert FR.points({}, {"r": "v1"}) == {}
    assert FR.points({"points": None}, {"r": "v1"}) == {}


def test_summary_keeps_the_reports_own_words_and_the_note():
    report = {"points": [], "epsilon": 0.05, "extrapolated": False,
              "certification": None, "artifact": "v0.26.0", "ignored": 1}
    got = FR.summary(report, {})
    assert got == {"ran": True, "fronts": FR.FRONT_WORDS, "points": {},
                   "epsilon": 0.05, "extrapolated": False, "artifact": "v0.26.0",
                   "note": FR.NOTE}
