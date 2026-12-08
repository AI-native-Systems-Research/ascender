"""Event logs are added to, never rewritten (ascender/ledger.py, owner
2026-12-04: the tick's helpers may work on findings at the same time).

- two processes adding events at the same time both keep all of theirs;
- an add leaves the lines already there byte for byte;
- the same event ID twice is kept once (by append, and by read when two
  writers raced);
- read skips an unfinished last line, and a line a crash cut off (with the
  blank line the next add puts after it), but still fails on any other
  line that is not JSON;
- a new log is 0600, and a link is refused.
"""
from __future__ import annotations

import json
import multiprocessing
import os
import stat

import pytest

from ascender import ledger

PER_WRITER = 200


def _ev(n: int, who: str) -> dict:
    return ledger.make("note", who=who, source="agent", cluster_id="c", pool_id="p",
                       key=[who, n], detail={"n": n, "pad": "x" * 300})


def _writer(path: str, who: str, start) -> None:
    start.wait()
    for n in range(PER_WRITER):
        ledger.append(path, [_ev(n, who)])


def test_two_writers_at_once_keep_every_event(tmp_path):
    path = tmp_path / "events.jsonl"
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    procs = [ctx.Process(target=_writer, args=(str(path), who, start)) for who in ("a", "b")]
    for p in procs:
        p.start()
    start.set()
    for p in procs:
        p.join(120)
    for p in procs:                       # only the processes this test started
        if p.is_alive():
            p.terminate()
            p.join(10)
        assert p.exitcode == 0
    rows = ledger.read(path)
    assert len(rows) == 2 * PER_WRITER
    for who in ("a", "b"):
        assert [r["detail"]["n"] for r in rows if r["who"] == who] == list(range(PER_WRITER))


def test_append_keeps_the_old_bytes(tmp_path):
    path = tmp_path / "events.jsonl"
    ledger.append(path, [_ev(1, "a")])
    before = path.read_bytes()
    assert ledger.append(path, [_ev(2, "a")])
    after = path.read_bytes()
    assert after.startswith(before) and after.endswith(b"\n")
    assert [r["detail"]["n"] for r in ledger.read(path)] == [1, 2]


def test_the_same_event_twice_is_kept_once(tmp_path):
    path = tmp_path / "events.jsonl"
    e = _ev(1, "a")
    assert ledger.append(path, [e, e]) == [e]
    assert ledger.append(path, [e]) == []
    with open(path, "a", encoding="utf-8") as fh:   # two writers raced
        fh.write(json.dumps(e, sort_keys=True) + "\n")
    assert ledger.read(path) == [e]


def test_an_unfinished_last_line_is_skipped(tmp_path):
    path = tmp_path / "events.jsonl"
    ledger.append(path, [_ev(1, "a")])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"event_id": "ev-half", "at"')
    assert [r["detail"]["n"] for r in ledger.read(path)] == [1]


def test_a_line_cut_off_by_a_crash_does_not_break_the_log(tmp_path):
    path = tmp_path / "events.jsonl"
    ledger.append(path, [_ev(1, "a")])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"event_id": "ev-cut", "at"')
    ledger.append(path, [_ev(2, "a")])
    assert [r["detail"]["n"] for r in ledger.read(path)] == [1, 2]
    ledger.append(path, [_ev(3, "a")])
    assert [r["detail"]["n"] for r in ledger.read(path)] == [1, 2, 3]


def test_a_bad_line_in_the_middle_is_still_an_error(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text(json.dumps(_ev(1, "a")) + "\nnot json\n" + json.dumps(_ev(2, "a")) + "\n")
    with pytest.raises(ValueError):
        ledger.read(path)


def test_a_new_log_is_private_and_a_link_is_refused(tmp_path):
    path = tmp_path / "events.jsonl"
    ledger.append(path, [_ev(1, "a")])
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    other = tmp_path / "elsewhere.txt"
    other.write_text("")
    link = tmp_path / "linked.jsonl"
    os.symlink(other, link)
    with pytest.raises(ledger.EventError):
        ledger.append(link, [_ev(1, "a")])
    assert other.read_text() == ""
