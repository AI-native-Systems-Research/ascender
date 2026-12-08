"""Nothing in groundwork kills by name, by command line, or by a bare pid.

On Nov 23 a test fake in another repo cleaned up by listing every process on
the machine and SIGKILLing the ones whose command line held some text; it
killed the agent, the shell and the owner's apps, and rebooted the Mac.
Groundwork's tests did the same (tests/_runtime_util.kill_matching, now
gone). The rule, for code and tests alike:

  * stop only what you started: your own Popen handle, the process group
    you started with start_new_session=True (while its leader is not
    reaped), or a recorded pid whose recorded start time still matches
    (runtime.procid.signal_if_match / stop_process_groups; their
    refusals are tested in tests/test_procid.py, Signalling and
    StopProcessGroups)
  * never pick a process by name or by text in its command line
  * never signal this process, its group, or its parent

This scan finds every line that signals by pid or group, runs ps / pkill /
killall / pgrep, or walks the whole process table. Each such line must be
named in ALLOWED with the reason it is safe; a new one fails until someone
checks it and names it, and an ALLOWED line that no longer exists fails too.
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# groundwork's folders, where they are now; Ascender's own scan
# (tests/test_safety_scan.py) covers the rest of the repo.
SCAN_DIRS = ("ascender/investigation", "skills/investigation", "scripts",
             "tests/investigation")
SCAN_SUFFIXES = {".py", ".sh", ".bash", ".yml", ".yaml"}

KILL_PATTERNS = [
    re.compile(r"\bos\.kill(pg)?\s*\("),                  # signal by pid / group
    re.compile(r"\b(pkill|killall|pgrep)\b"),             # by name
    re.compile(r"""["']ps["']"""),                        # runs or finds ps
    re.compile(r"\bpsutil\b|\bprocess_iter\b"),
    re.compile(r"""\b(run|Popen|call|check_call|check_output|system|popen)\(\s*\[?\s*"""
               r"""["'](kill|pkill|killall)\b"""),        # the kill command
    re.compile(r"""["']-ax["']"""),                       # ps -ax: every process
    re.compile(r"""["']/proc["']|\bPROC_ROOT\.iterdir\("""),  # every process (Linux)
]

#: Every line the scan may find, by file, with why it is safe. Matched on the
#: stripped line text, so moving code does not break it but changing it does.
ALLOWED: dict[str, dict[str, str]] = {
    # --- the runtime's identity-checked helpers --------------------------------
    "ascender/investigation/runtime/procid.py": {
        'PROC_ROOT = Path("/proc")':
            "where /proc lives; reading identities and the process table",
        'return shutil.which("ps")':
            "finds ps to read start times (identity), never to pick a target",
        'text = _run_ps(["-ax", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat="])':
            "process_table(): read-only; used to find descendants of an engine "
            "whose identity was already checked",
        "for d in PROC_ROOT.iterdir():":
            "process_table() / find_by_argv() on Linux: read-only",
        "os.killpg(g, sig)":
            "signal_groups(): only called by stop_process_groups, which first "
            "checks the engine's recorded pid + start time + argv and never "
            "signals group 0, 1 or our own group",
        "os.kill(int(pid), sig)":
            "signal_if_match(): only after matches(pid, start, argv)",
        'text = _run_ps(["-ax", "-ww", "-o", "pid=", "-o", "stat=", "-o", "command="])':
            "find_by_argv(): read-only launch evidence for recovery; its result "
            "is never signalled",
    },
    "ascender/investigation/runtime/adapters/nous.py": {
        "for d in procid.PROC_ROOT.iterdir():":
            "default_list_processes(): read-only; refuses a launch while another "
            "Nous run is going; nothing is signalled",
        'text = procid._run_ps(["-ax", "-ww", "-o", "pid=", "-o", "command="])':
            "default_list_processes() off Linux: read-only, same use",
    },
    "ascender/investigation/doctor.py": {
        'if which("ps") is not None:':
            "reports whether start times can be read; runs nothing",
    },
    "ascender/investigation/capture_prom.py": {
        "os.killpg(p.pid, sig)":
            "PortForward.close(): the kubectl group it started with "
            "start_new_session=True, only while kubectl is not reaped",
        "os.killpg(p.pid, signal.SIGKILL)   # stragglers in the group":
            "same group, same rule: kubectl exited but is not reaped yet",
    },
    # --- tests -----------------------------------------------------------------
    "tests/investigation/test_runtime_exec.py": {
        "os.killpg(eng.pid, signal.SIGTERM)":
            "the R0 fixture: the group of an engine this test started with "
            "start_new_session=True, by its own unreaped Popen handle",
    },
    "tests/investigation/test_doctor.py": {
        'if shutil.which("ps"):': "links ps into a fake PATH for doctor",
        'os.symlink(shutil.which("ps"), self.bin / "ps")': "same",
        'if shutil.which("ps") or sys.platform.startswith("linux"):': "a check only",
        '(self.bin / "ps").unlink(missing_ok=True)': "removes the link again",
    },
    "tests/investigation/test_procid.py": {
        'self.assertIn("/proc", str(cm.exception))': "an error-text check",
        'ps = write_ps(self.tmp / "ps", "whatever", rc=3)':
            "a fake ps script that prints fixed text",
        'ps = write_ps(self.tmp / "ps", ps_identity_stdout())': "same",
        'for pid in os.listdir("/proc"):':
            "read-only search for the helper's own zombie child (ppid checked)",
    },
}


def _files() -> list[Path]:
    here = Path(__file__).resolve()
    out = []
    for d in SCAN_DIRS:
        for p in (ROOT / d).rglob("*"):
            if (p.is_file() and p.suffix in SCAN_SUFFIXES and p.resolve() != here
                    and "__pycache__" not in p.parts and ".venv" not in p.parts):
                out.append(p)
    return sorted(out)


def kill_findings(path: Path, root: Path = ROOT) -> list[tuple[str, int, str]]:
    """(relative path, line number, stripped line) for each matching line."""
    try:
        rel = path.resolve().relative_to(root).as_posix()
    except ValueError:
        rel = str(path)
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace")
                             .splitlines(), 1):
        if any(p.search(line) for p in KILL_PATTERNS):
            out.append((rel, n, line.strip()))
    return out


class SafetyScan(unittest.TestCase):
    def test_nothing_kills_by_pid_or_name_or_lists_processes(self):
        files = _files()
        self.assertTrue(any(p.name == "procid.py" for p in files))
        found = [f for p in files for f in kill_findings(p)]
        bad = [f"{rel}:{n}: {line}" for rel, n, line in found
               if line not in ALLOWED.get(rel, {})]
        self.assertEqual(bad, [], "kills by pid or name, or lists processes, and is "
                                  "not a checked spot in ALLOWED:\n" + "\n".join(bad))

    def test_every_allowed_spot_still_exists(self):
        # A stale entry would let a new line with the same text slip through.
        found = {(rel, line) for p in _files() for rel, _, line in kill_findings(p)}
        stale = [f"{rel}: {line}" for rel, lines in ALLOWED.items() for line in lines
                 if (rel, line) not in found]
        self.assertEqual(stale, [], "ALLOWED names lines that are gone:\n" + "\n".join(stale))

    def test_kill_scan_catches_known_bad(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "bad.py"
            bad.write_text(
                'out = subprocess.run(["ps", "-ax", "-ww", "-o", "pid=", "-o", "command="])\n'
                "os.kill(p, signal.SIGKILL)\n"
                "os.killpg(2, 9)\n"
                'subprocess.run(["pkill", "-f", "w"])\n'
                'subprocess.run(["kill", "-9", str(pid)])\n'
                "os.system('killall Python')\n"
                "for p in psutil.process_iter():\n"
                'proc = Path("/proc")\n'
                'subprocess.run(["/bin/ps", "-ax"])\n')
            self.assertEqual(len(kill_findings(bad, Path(d))), 9)
            good = Path(d) / "good.py"
            good.write_text("proc.terminate()\nproc.kill()\np.send_signal(sig)\n"
                            "procid.signal_if_match(p, s, None, 9)\n"
                            "procid.stop_process_groups(pid, start, argv)\n"
                            'self.signals.append("kill")\n'
                            'mock.patch.object(procid.os, "killpg")\n')
            self.assertEqual(kill_findings(good, Path(d)), [])

    def test_the_old_kill_matching_helper_would_be_caught(self):
        # The exact shape that was removed: list every process, match a
        # token in the command line, SIGKILL the matches.
        with tempfile.TemporaryDirectory() as d:
            old = Path(d) / "old.py"
            old.write_text(
                "proc = Path(\"/proc\")\n"
                "out = subprocess.run([\"ps\", \"-ax\", \"-ww\", \"-o\", \"pid=\",\n"
                "                      \"-o\", \"command=\"], capture_output=True)\n"
                "os.kill(p, signal.SIGKILL)\n")
            self.assertEqual([n for _, n, _ in kill_findings(old, Path(d))], [1, 2, 4])


if __name__ == "__main__":
    unittest.main()
