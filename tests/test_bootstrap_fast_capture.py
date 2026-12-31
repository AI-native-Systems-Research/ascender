"""The fast path's second capture, as a command of its own (issue #424).

`ascender bootstrap fast approve` returns once the owner's files and the
`fast-approved` event are written, and names `ascender bootstrap fast
capture`. That command captures today's data again under the owner's read
yes, with the same scope and expiry checks as before, is refused
unattended, and can run again after a stop. Everything is made up, with
the fakes of test_bootstrap_fast.py: no real Prometheus or kubectl.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from ascender import ledger, unattended
from ascender.bootstrap import fast
from ascender.recorder import so_far

from test_bootstrap_fast import (FAKE_KUBE_TOKEN, FAKE_PROM_TOKEN, OWNER, _approve_argv,
                                 _draft, _yes1, files_in, owner)  # noqa: F401 - a fixture

pytestmark = pytest.mark.usefixtures("no_pause_floor")

CAPTURE = ["bootstrap", "fast", "capture", "--pause", "0"]


def _kinds(o) -> list[str]:
    return [e["kind"] for e in ledger.read(ledger.workspace_events(o.ws))]


def _approved(o) -> str:
    _yes1(o)
    o.make_token()
    code = _draft(o)["code"]
    asked = len(o.prom.calls)
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0")
    assert rc == 0, out
    assert len(o.prom.calls) == asked, "approve sends no Prometheus question"
    return out


def test_approve_returns_before_the_capture_and_names_its_command(owner):
    o = owner
    out = _approved(o)
    kinds = _kinds(o)
    assert "fast-approved" in kinds and "so-far-captured" not in kinds, kinds
    assert f"`ascender bootstrap fast capture --workspace {o.ws}`" in out, out
    assert "The read yes covers it until" in out
    assert not (o.ws / "so-far").exists()

    rc, out = o.run(*CAPTURE)
    assert rc == 0, out
    assert "the rules ran on it" in out, out
    assert "pool app:" in out and "pool solo:" in out, out
    assert _kinds(o).count("so-far-captured") == 1
    day = datetime.now(timezone.utc).date().isoformat()
    for pid in ("app", "solo"):
        assert (o.ws / "so-far" / "ws" / "snapshots" / day / "verdict" / pid /
                "rule_pack").is_dir()
    assert FAKE_KUBE_TOKEN not in out and FAKE_PROM_TOKEN not in out

    # Again: safe, a second capture of the same day.
    rc, out = o.run(*CAPTURE)
    assert rc == 0 and "the rules ran on it" in out, out


def test_the_capture_is_refused_before_yes2_and_unattended(owner):
    o = owner
    _yes1(o)
    o.make_token()
    code = _draft(o)["code"]
    asked, before = len(o.prom.calls), files_in(o.ws)
    rc, out = o.run(*CAPTURE)
    assert rc == 1 and out.startswith("STOPPED") and "not approved yet" in out, out
    assert len(o.prom.calls) == asked and files_in(o.ws) == before

    rc, out = o.run(*_approve_argv(o, code))
    assert rc == 0, out
    asked, before = len(o.prom.calls), files_in(o.ws)
    with o.mp.context() as m:
        m.setenv(unattended.ENV, "1")
        rc, out = o.run(*CAPTURE)
    assert rc == 2 and out.startswith("REFUSED:"), out
    assert len(o.prom.calls) == asked and files_in(o.ws) == before


def test_the_capture_is_refused_once_the_read_yes_ran_out(owner):
    o = owner
    _approved(o)
    reads = fast.reads_event(o.ws)
    late = fast._parse_at(reads["at"]) + timedelta(hours=fast.HOURS, minutes=1)
    asked, before = len(o.prom.calls), files_in(o.ws)
    with pytest.raises(fast.FastError, match="read yes ran out"):
        fast.capture(o.ws, now=late, pause_s=0, environ={})
    assert len(o.prom.calls) == asked and files_in(o.ws) == before
    # Yes 2 says so too, when it comes after that.
    words = fast._capture_next(o.ws, late)
    assert "needs a new read yes" in words[0] and "ascender record so-far" in words[0]


def test_a_capture_stopped_part_way_runs_again(owner):
    """The rules' first run freezes an empty seed in the scratch workspace
    (snapshot/seeds.py makes seeds read-only). A capture that stops after
    that, and the next capture, still clear it."""
    o = owner
    _approved(o)
    rc, out = o.run(*CAPTURE)
    assert rc == 0, out
    seeds = list((so_far.scratch(o.ws) / "tool-state" / so_far.SEEDS).glob("*/*"))
    assert seeds and not os.access(seeds[0], os.W_OK), "the case: a frozen seed"
    first = so_far.latest(o.ws)["moment"]

    def stop(*a, **k):
        raise RuntimeError("made up stop")

    with o.mp.context() as m:
        m.setattr(so_far, "data_hours", stop)    # after the rules ran, before it is whole
        rc, out = o.run(*CAPTURE)
    assert rc == 1 and "the second capture failed: made up stop" in out, out
    assert f"`ascender bootstrap fast capture --workspace {o.ws}` again" in out, out
    assert so_far.latest(o.ws)["moment"] == first          # the last capture is back
    assert _kinds(o).count("so-far-captured") == 1
    rc, out = o.run(*CAPTURE)
    assert rc == 0 and "the rules ran on it" in out, out
    assert _kinds(o).count("so-far-captured") == 2


def test_a_frozen_seed_is_clearable_and_other_folders_are_not(tmp_path):
    from ascender.snapshot import seeds as snap_seeds
    assert so_far.SEEDS == snap_seeds.SEEDS
    top = tmp_path / "tool-state"
    seed = top / so_far.SEEDS / "app" / "2026-01-01-empty"
    (seed / "state").mkdir(parents=True)
    (seed / "state" / "x.json").write_text("{}")
    other = top / "app" / "locked"
    other.mkdir(parents=True)
    snap_seeds._read_only(seed)
    other.chmod(0o500)
    try:
        assert so_far._uncleared(top) == [other]
        other.chmod(0o700)
        assert so_far._uncleared(top) == []
        so_far._rmtree(top)
        assert not top.exists()
    finally:
        if other.exists():
            other.chmod(0o700)


def test_the_capture_asks_prometheus_the_same_questions_as_before(owner):
    """The command asks what the capture inside approve asked: the same
    so_far.capture call, under the read yes. Same moment, same questions,
    in the same order."""
    o = owner
    _approved(o)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = len(o.prom.calls)
    fast.capture(o.ws, now=now, pause_s=0, environ={})
    ours = o.prom.calls[start:]
    reads = fast.reads_event(o.ws)
    start = len(o.prom.calls)
    # The call approve made before issue #424.
    so_far.capture(o.ws, who=str(reads.get("who") or OWNER), covered_by=reads, now=now,
                   pause_s=0, out=lambda *_: None)
    before = o.prom.calls[start:]
    assert ours and ours == before
