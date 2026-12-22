"""The workspace's BLIS lock (ascender/sim/lock.py): the guards that
tests/test_sim_run.py does not reach.

  * a lock that is a symlink is refused, and its target is left alone;
  * a record whose process ID is not a real one names no live process;
  * when the start time of a process can't be read, its lock is not live;
  * a lock file that vanishes gives no age, so it is not yet stale;
  * where the file system can't make hard links, the lock is made with
    O_EXCL instead, and a write that fails there leaves nothing behind;
  * a run that keeps finding a stale lock in its way gives up and says so;
  * a run removes the lock at the end only while it is still its own;
  * a run that clears a stale lock says so, naming the run that left it;
  * two runs that find the same stale lock do not both take it.

Everything is made under tmp_path; no process is started or stopped.
"""
from __future__ import annotations

import errno
import json
import os
import threading
import time

import pytest

from ascender.sim import lock as LK


def _lock(ws, doc):
    p = LK.lock_path(ws)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc) + "\n")
    return p


def _no_links(monkeypatch):
    """A file system that can't make hard links (some network and FAT ones)."""
    def link(src, dst, *a, **k):
        raise OSError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(os, "link", link)


# --------------------------------------------------------------------------- #
# Who holds the lock
# --------------------------------------------------------------------------- #


def test_a_symlink_lock_is_refused_and_its_target_left_alone(tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text("keep me\n")
    p = LK.lock_path(tmp_path / "ws")
    p.parent.mkdir(parents=True)
    p.symlink_to(target)
    assert LK.holder(tmp_path / "ws") is None
    with pytest.raises(LK.Busy, match="is a symlink"):
        with LK.hold(tmp_path / "ws", "a run"):
            pytest.fail("the block must not run")
    assert p.is_symlink() and target.read_text() == "keep me\n"


@pytest.mark.parametrize("pid", [None, True, "12", 1.5, 0, -3])
def test_a_record_with_no_real_process_id_names_no_live_process(tmp_path, pid):
    assert LK.alive({"pid": pid, "start": None}) is False
    _lock(tmp_path, {"pid": pid, "what": "odd run"})
    assert LK.holder(tmp_path) is None
    with LK.hold(tmp_path, "a new run") as rec:      # cleared as stale
        assert LK.holder(tmp_path)["pid"] == rec["pid"]


def test_a_process_whose_start_time_cannot_be_read_is_not_live(tmp_path, monkeypatch):
    from ascender.investigation.runtime import procid

    def broken(pid, **k):
        raise RuntimeError("no /proc and no ps")

    monkeypatch.setattr(procid, "start_time", broken)
    assert LK._start(os.getpid()) is None
    assert LK.alive({"pid": os.getpid(), "start": None}) is False
    _lock(tmp_path, {"pid": os.getpid(), "start": None, "what": "this run"})
    assert LK.holder(tmp_path) is None


def test_a_record_without_a_start_time_is_live_while_its_process_runs(tmp_path):
    _lock(tmp_path, {"pid": os.getpid(), "what": "an older Ascender's run"})
    assert LK.holder(tmp_path)["what"] == "an older Ascender's run"


def test_a_lock_file_that_is_gone_has_no_age_so_is_not_stale(tmp_path):
    p = LK.lock_path(tmp_path)
    assert LK._unreadable_stale(p) is False
    assert LK._unreadable_stale(p, now=time.time() + 10 * LK.GRACE_S) is False


def test_words_name_the_run_even_with_an_empty_record():
    assert LK.words({}) == "a BLIS run (process None, since a moment ago)"


# --------------------------------------------------------------------------- #
# Taking the lock where the file system can't make hard links
# --------------------------------------------------------------------------- #


def test_without_hard_links_the_lock_is_made_with_o_excl(tmp_path, monkeypatch):
    _no_links(monkeypatch)
    with LK.hold(tmp_path, "a run") as rec:
        held = LK.holder(tmp_path)
        assert held["pid"] == rec["pid"] and held["what"] == "a run"
        # Only the lock itself: the temporary file is gone.
        assert [q.name for q in LK.lock_path(tmp_path).parent.iterdir()] == [LK.LOCK_FILE]
    assert list(LK.lock_path(tmp_path).parent.iterdir()) == []


def test_without_hard_links_a_live_lock_still_stops_the_next_run(tmp_path, monkeypatch):
    _no_links(monkeypatch)
    with LK.hold(tmp_path, "the first run"):
        with pytest.raises(LK.Busy, match="the first run"):
            with LK.hold(tmp_path, "the second run"):
                pytest.fail("the block must not run")
        assert LK.holder(tmp_path)["what"] == "the first run"


def test_without_hard_links_a_failed_write_leaves_no_lock(tmp_path, monkeypatch):
    """The temporary file is written fine; the write into the O_EXCL lock
    file fails. The half-made lock file is removed and the error goes on."""
    _no_links(monkeypatch)
    real = os.fdopen
    calls = []

    class Full:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def write(self, _text):
            raise OSError(errno.ENOSPC, "No space left on device")

    def fdopen(fd, *a, **k):
        calls.append(fd)
        f = real(fd, *a, **k)
        return f if len(calls) == 1 else Full(f)

    monkeypatch.setattr(os, "fdopen", fdopen)
    with pytest.raises(OSError, match="No space"):
        with LK.hold(tmp_path, "a run"):
            pytest.fail("the block must not run")
    assert len(calls) == 2
    monkeypatch.setattr(os, "fdopen", real)
    assert list(LK.lock_path(tmp_path).parent.iterdir()) == []
    assert LK.holder(tmp_path) is None


# --------------------------------------------------------------------------- #
# Giving up, and letting go only of our own lock
# --------------------------------------------------------------------------- #


def test_a_run_that_keeps_meeting_a_stale_lock_gives_up(tmp_path, monkeypatch):
    """Each try finds a stale lock (its process gone) that comes back after
    it is cleared: after two tries the run stops and says to try again."""
    tries = []

    def create(p, text):
        tries.append(text)
        p.write_text(json.dumps({"pid": 0, "what": "a run that is gone"}))
        raise FileExistsError(str(p))

    monkeypatch.setattr(LK, "_create", create)
    with pytest.raises(LK.Busy, match="could not be taken; try again"):
        with LK.hold(tmp_path, "a run"):
            pytest.fail("the block must not run")
    assert len(tries) == 2


@pytest.mark.parametrize("change", ["start", "pid"])
def test_a_lock_taken_over_by_another_run_is_left_in_place(tmp_path, change):
    """If the lock is no longer ours when the block ends (another run
    cleared it and took it), it is that run's and stays. Either a
    different start time or a different process ID makes it not ours."""
    with LK.hold(tmp_path, "a run") as rec:
        other = {"pid": rec["pid"], "start": rec["start"], "what": "another run"}
        other[change] = "another start" if change == "start" else rec["pid"] + 1
        p = _lock(tmp_path, other)
    assert json.loads(p.read_text()) == other


def test_a_lock_removed_during_the_run_is_no_error_at_the_end(tmp_path):
    with LK.hold(tmp_path, "a run"):
        LK.lock_path(tmp_path).unlink()
    assert not LK.lock_path(tmp_path).exists()


# --------------------------------------------------------------------------- #
# Saying so when a stale lock is taken over (#252)
# --------------------------------------------------------------------------- #


def test_a_free_lock_is_taken_with_nothing_to_say(tmp_path):
    with LK.hold(tmp_path, "a run") as rec:
        assert rec["took_over"] is None


def test_a_run_that_clears_a_stale_lock_says_which_run_left_it(tmp_path, monkeypatch):
    """A check killed with its BLIS run leaves its lock behind. The next run
    clears it, takes it, and says so, naming the run that left it."""
    monkeypatch.setattr(LK, "alive", lambda doc: doc.get("what") != "the check of case-1")
    _lock(tmp_path, {"pid": 4242, "start": "earlier", "what": "the check of case-1",
                     "at": "2026-01-10T09:00:00Z"})
    with LK.hold(tmp_path, "the check of case-2") as rec:
        assert rec["took_over"] == (
            "cleared a stale BLIS lock left by the check of case-1 (process 4242, since "
            "2026-01-10T09:00:00Z): that process is no longer running (it may have been "
            "stopped or killed), so this run took the lock")
        assert LK.holder(tmp_path)["what"] == "the check of case-2"
    assert not LK.lock_path(tmp_path).exists()


def test_a_run_that_clears_an_unreadable_old_lock_says_so(tmp_path):
    p = LK.lock_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text("")
    old = time.time() - 10 * LK.GRACE_S
    os.utime(p, (old, old))
    with LK.hold(tmp_path, "a run") as rec:
        assert rec["took_over"].startswith("cleared a stale BLIS lock: sim/blis.lock could "
                                           "not be read and was over 60 s old")


# --------------------------------------------------------------------------- #
# Two runs that find the same stale lock
# --------------------------------------------------------------------------- #


def test_two_runs_that_find_the_same_stale_lock_do_not_both_take_it(tmp_path, monkeypatch):
    """Run B starts while run A is reading a stale lock, before A clears
    it. B waits until A has cleared it, then finds A's lock and stops.
    Without the wait, B clears the stale lock and takes it, A then removes
    B's lock and takes it too, and both run BLIS at once."""
    _lock(tmp_path, {"pid": 0, "what": "a run that is gone"})
    real_read = LK._read
    b_in, let_go, got = threading.Event(), threading.Event(), {}

    def run_b():
        try:
            with LK.hold(tmp_path, "run B"):
                got["b"] = "holds the lock"
                b_in.set()
                let_go.wait(10)
        except LK.Busy as e:
            got["b"] = str(e)

    b = threading.Thread(target=run_b)

    def read(path):
        doc = real_read(path)
        if b.ident is None:         # A's first read of the stale lock
            b.start()
            b_in.wait(1.0)          # as far as B can get while A reads
        return doc

    monkeypatch.setattr(LK, "_read", read)
    try:
        with LK.hold(tmp_path, "run A") as rec:
            assert rec["took_over"].startswith("cleared a stale BLIS lock left by a run "
                                               "that is gone")
            b.join(10)
            assert got["b"].startswith("another BLIS run holds this workspace's lock")
            assert real_read(LK.lock_path(tmp_path))["what"] == "run A"
    finally:
        let_go.set()
        b.join(10)
    assert not LK.lock_path(tmp_path).exists()
