"""detectors/core/files.py: the mode= argument and the streaming handle."""
import os
import stat

import pytest

from detectors.core import files


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def _no_temp_files(folder, keep):
    return sorted(p.name for p in folder.iterdir() if p.name not in keep) == []


def test_mode_sets_the_files_mode(tmp_path):
    target = tmp_path / "copy.txt"
    files.atomic_write_bytes(target, b"one", mode=0o444)
    assert _mode(target) == 0o444
    # Run twice: a read-only file is replaced, and stays read-only.
    files.atomic_write_bytes(target, b"two", mode=0o444)
    assert target.read_bytes() == b"two" and _mode(target) == 0o444


def test_without_mode_a_replaced_file_keeps_its_mode(tmp_path):
    target = tmp_path / "plain.txt"
    target.write_bytes(b"old")
    os.chmod(target, 0o640)
    files.atomic_write_bytes(target, b"new")
    assert _mode(target) == 0o640


def test_the_handle_streams_and_syncs_before_the_rename(tmp_path, monkeypatch):
    order = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    target = tmp_path / "day.txt"
    with files.atomic_open(target) as fh:
        for line in ("a\n", "b\n"):
            fh.write(line)
        assert not target.exists()
    assert order == ["fsync", "replace"]
    assert target.read_text(encoding="utf-8") == "a\nb\n"
    assert _mode(target) == 0o600
    assert _no_temp_files(tmp_path, {"day.txt"})


def test_the_handle_sets_mode_when_asked(tmp_path):
    target = tmp_path / "ro.txt"
    with files.atomic_open(target, binary=True, mode=0o444) as fh:
        fh.write(b"x")
    assert _mode(target) == 0o444


def test_a_failed_stream_removes_the_temp_and_keeps_the_old_file(tmp_path):
    target = tmp_path / "day.txt"
    target.write_text("old\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="stop"):
        with files.atomic_open(target) as fh:
            fh.write("half")
            raise RuntimeError("stop")
    assert target.read_text(encoding="utf-8") == "old\n"
    assert _no_temp_files(tmp_path, {"day.txt"})


def test_a_failed_rename_removes_the_temp_file(tmp_path, monkeypatch):
    def refuse(a, b):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        files.atomic_write_bytes(tmp_path / "x.bin", b"x", mode=0o444)
    assert list(tmp_path.iterdir()) == []


def test_a_failed_cleanup_does_not_hide_the_first_error(tmp_path, monkeypatch):
    def refuse(a, b):
        raise OSError("disk full")

    def refuse_unlink(path, *a, **kw):
        raise OSError("unlink failed too")
    monkeypatch.setattr(os, "replace", refuse)
    monkeypatch.setattr(os, "unlink", refuse_unlink)
    with pytest.raises(OSError, match="disk full"):
        files.atomic_write_text(tmp_path / "x.txt", "x")


def test_folder_locked_makes_the_folder_and_lets_the_same_thread_in_again(tmp_path):
    folder = tmp_path / "made-up" / "rules"
    with files.folder_locked(folder):
        assert folder.is_dir()
        with files.folder_locked(folder):  # would wait for ever if not re-entrant
            pass
    # Let go after the nested exit: a fresh take does not wait either.
    with files.folder_locked(folder):
        pass


def test_folder_locked_makes_another_thread_wait(tmp_path):
    import threading
    folder = tmp_path / "cases"
    order = []
    inside = threading.Event()

    def other():
        inside.wait()
        with files.folder_locked(folder):
            order.append("other")

    t = threading.Thread(target=other)
    t.start()
    with files.folder_locked(folder):
        inside.set()
        t.join(timeout=0.3)
        assert t.is_alive()  # still waiting on the lock
        order.append("first")
    t.join(timeout=5)
    assert not t.is_alive() and order == ["first", "other"]
