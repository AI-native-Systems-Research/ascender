"""Progress lines for long runs (issue #424): `progress:` lines on stderr
from `ascender snapshot --confirm`, `ascender tick --confirm` and the so-far
read. Made-up workspaces, a fake Prometheus session and a made-up clock
only: no cluster, no network, no program started."""
from __future__ import annotations

import threading
import time

import pytest

import guide_fakes as gf
import phase3_fakes as fk
from ascender import progress, tick, unattended
from ascender.recorder import prom, record
from ascender.recorder.model import Question
from ascender.snapshot import daily

from test_collect import FakeKubectl, answers
from test_snapshot_daily import (DAYS, NOW, _add_kube_block, fake_run_detect,  # noqa: F401
                                 run_env, ws)

TOKEN = "sha256~FAKE-PROGRESS-TOKEN-0123456789abcdef"
HOST = "prom.example.test"
AT = "2026-11-23T10:00:00Z"
DAY = "2026-11-14"
CALM = {"oak": (1e4, 5.0), "elm": (1e4, 5.0), "pine": (1e4, 5.0)}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _progress(clock, interval=progress.INTERVAL_S):
    lines: list[str] = []
    return progress.Progress(say=lines.append, clock=clock, interval=interval), lines


# --------------------------------------------------------------------------- #
# The lines themselves, on a made-up clock
# --------------------------------------------------------------------------- #


def test_a_step_gives_a_line_at_once_naming_the_day_and_the_count():
    clock = Clock()
    p, lines = _progress(clock)
    p.set_day(2, 5)
    p.expect(100)
    p.step("recording 2026-11-14")
    assert lines == ["progress: day 2 of 5, recording 2026-11-14, 0 of 100 requests, "
                     "time left not known"]


def test_requests_give_a_line_at_least_every_interval_with_the_time_left():
    clock = Clock()
    p, lines = _progress(clock)
    p.set_day(1, 1)
    p.expect(100)
    p.step("recording")
    for _ in range(30):
        clock.now += 2.0            # 30 requests in 60 s
        p.request_done()
    # A line at 30 s and one at 60 s, as the requests come back.
    assert len(lines) == 3
    assert lines[-1] == ("progress: day 1 of 1, recording, 30 of 100 requests, "
                         "about 2 min left")     # 70 left at 2 s each: 140 s


def test_with_too_little_to_go_on_the_time_left_is_not_known():
    clock = Clock()
    p, lines = _progress(clock)
    p.expect(10)
    clock.now += 40.0
    p.request_done()                # one request: too little to go on
    assert lines == ["progress: 1 of 10 requests, time left not known"]


def test_no_request_planned_gives_the_step_alone():
    p, lines = _progress(Clock())
    p.step("verdict run for 2026-11-14")
    assert lines == ["progress: verdict run for 2026-11-14"]
    p.set_day(None)
    p.step("the record")
    assert lines[-1] == "progress: the record"


def test_more_requests_done_than_planned_never_reads_as_a_count_above_the_total():
    clock = Clock()
    p, lines = _progress(clock)
    p.expect(2)
    for _ in range(5):              # the series counts and the probe are not planned
        p.request_done()
    p.step("x")
    assert "5 of 5 requests, less than a minute left" in lines[-1]


def test_the_heartbeat_gives_lines_while_no_request_comes_back():
    lines: list[str] = []
    with progress.running(say=lines.append, interval=0.05) as p:
        p.expect(4)
        time.sleep(0.4)             # one slow request: nothing comes back
    assert len(lines) >= 3
    assert all(line.startswith("progress: 0 of 4 requests") for line in lines)


def test_requests_from_several_threads_are_each_counted_once():
    p, _ = _progress(Clock(), interval=1e9)

    def send():
        for _ in range(250):
            p.request_done()
    threads = [threading.Thread(target=send) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert p.done == 1000


def test_outside_a_run_nothing_is_said(capsys):
    assert progress.current() is None
    progress.set_day(1, 2)
    progress.expect(3)
    progress.step("recording")
    progress.request_done()
    assert capsys.readouterr().err == ""


def test_a_run_inside_a_run_keeps_the_outer_one():
    lines: list[str] = []
    with progress.running(say=lines.append, heartbeat=False) as outer:
        with progress.running(say=lambda line: None, heartbeat=False) as inner:
            assert inner is outer
            progress.step("inner")
        assert progress.current() is outer
    assert progress.current() is None
    assert lines == ["progress: inner"]


# --------------------------------------------------------------------------- #
# The Prometheus client counts each request; no token or URL in a line
# --------------------------------------------------------------------------- #


class _Reply:
    status_code = 200
    text = ""

    def json(self):
        return {"status": "success", "data": {"resultType": "vector", "result": []}}


class _Session:
    def __init__(self, clock: Clock, seconds: float) -> None:
        self.clock, self.seconds, self.calls = clock, seconds, 0

    def get(self, url, **kw):
        self.calls += 1
        self.clock.now += self.seconds
        return _Reply()

    def close(self):
        pass


def test_each_request_the_client_sends_counts_and_no_line_holds_a_token_or_url(tmp_path,
                                                                               monkeypatch):
    for name in prom.WRITE_CREDENTIAL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    clock = Clock()
    session = _Session(clock, 11.0)
    client = prom.PromClient(prom.PromSettings(url=f"https://{HOST}", token_file=token),
                             session=session)
    qs = [Question(tool="rule_pack", label=f"r{i}", query=f"sum(up{{job=\"j{i}\"}})",
                   kind="instant", time=f"{DAY}T23:59:59Z", pool="poolA") for i in range(12)]
    (tmp_path / "replies").mkdir()
    lines: list[str] = []
    with progress.running(say=lines.append, clock=clock, heartbeat=False) as p:
        progress.set_day(1, 1)
        progress.step("recording")
        stats = record.ask_all(client, qs, tmp_path / "replies", pause_s=0,
                               out=lambda line: None, sleep=lambda s: None)
    assert stats["asked"] == session.calls == p.done == p.expected == 12
    assert len(lines) >= 4          # the step, then one every 30 s of 132 s
    assert lines[-1].startswith("progress: day 1 of 1, recording, 12 of 12 requests")
    for line in lines:
        assert line.startswith("progress: ")
        assert TOKEN not in line and HOST not in line and "http" not in line
        assert "query" not in line and "sum(" not in line


# --------------------------------------------------------------------------- #
# The commands: lines on stderr while the run is on, none in a preview
# --------------------------------------------------------------------------- #


def _progress_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line]


def test_a_confirmed_snapshot_run_says_each_slow_step_on_stderr(ws, run_env, capsys):
    _add_kube_block(ws)
    out: list[str] = []
    daily.run(ws, confirm=True, now=NOW, record_fn=run_env["record_fn"],
              kube_runner=FakeKubectl(answers()), environ=run_env["env"],
              run_detect=fake_run_detect(), out=out.append)
    got = _progress_lines(capsys.readouterr().err)
    assert got and all(line.startswith("progress: ") for line in got)
    assert any(line.startswith("progress: cluster config for ") for line in got)
    for d in DAYS:
        assert f"progress: verdict run for {d}" in got
    assert got[-1] == "progress: the record"
    assert not any(line.startswith("progress:") for line in out)     # stdout stays as before
    assert progress.current() is None


def test_a_snapshot_preview_says_nothing_on_stderr(ws, run_env, capsys):
    daily.run(ws, confirm=False, now=NOW, record_fn=run_env["record_fn"],
              kube_runner=FakeKubectl(answers()), environ=run_env["env"],
              run_detect=fake_run_detect(), out=lambda line: None)
    assert capsys.readouterr().err == ""


@pytest.fixture
def w(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return gf.Workspace(tmp_path / "ws")


def test_the_tick_says_each_check_before_it_runs(w, capsys):
    fk.write_day(w.root, DAY, errors=CALM)
    tick.run(w.root, snapshots=[DAY], at=AT, out=lambda line: None)
    got = _progress_lines(capsys.readouterr().err)
    for words in ("busy periods", "goal and waste checks", "shape check", "tier check",
                  "router check", "stall check"):
        assert f"progress: day 1 of 1, {words} for {DAY}" in got
    assert progress.current() is None


def test_a_confirmed_tick_runs_its_snapshot_step_inside_one_run(w, capsys, monkeypatch):
    fk.write_day(w.root, DAY, errors=CALM)
    monkeypatch.setattr(tick, "days_to_tick", lambda ws: [DAY])
    seen = []

    def snap(ws, *, confirm, no_kube, out, timings):
        seen.append(progress.current())
        progress.step("recording")
        return 0
    monkeypatch.setattr(daily, "run", snap)
    tick.run(w.root, confirm=True, at=AT, out=lambda line: None)
    assert seen and seen[0] is not None
    got = _progress_lines(capsys.readouterr().err)
    assert got[0] == "progress: recording"
    assert f"progress: day 1 of 1, stall check for {DAY}" in got


def test_a_tick_preview_says_nothing_on_stderr(w, capsys, monkeypatch):
    def snap(ws, *, confirm, no_kube, out):
        progress.step("recording")          # would show if a run were on
        return 2
    monkeypatch.setattr(daily, "run", snap)
    tick.run(w.root, confirm=False, at=AT, out=lambda line: None)
    assert capsys.readouterr().err == ""

