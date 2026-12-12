"""The request queue: "do this now" from the page, for the next scheduled
run (findings guide design, owner 2026-11-25, "In the browser: the page":
"'Do this now' queues the step for the next scheduled run, in
`guide/requests/` (a list of steps, nothing else)").

**What a request is.** One file, `guide/requests/<request id>.json`:

    {"schema": "guide-request/1",
     "asked_at": "<when it was asked, UTC, e.g. 2026-11-25T10:02:00Z>",
     "steps": [{"case_id": "<the finding>", "step": "<one of REQUEST_STEPS>"}, ...]}

Those keys and nothing else: no text, no command, no answer, no go, no
note. A file with any other key, a step not in REQUEST_STEPS, a finding ID
that is not a plain name, more than MAX_STEPS steps, more than
MAX_REQUEST_BYTES, a symlink or anything not a regular file is not a
request: it is listed as a problem and never acted on.

**A request grants nothing.** It only says which findings the owner wants
moved on first. The scheduled run does a requested step only when it would
do that step anyway (ascender/moving_on.py, `standing_rule.session_may`):
the same gos still ask, the same commands still refuse. With the standing
rule off, a request for a step a scheduled session does not do is left,
and says why. So a forged request can only change the order of work.

**Who writes what.** Only the page writes request files (build step 4,
`write_request`). Only the scheduled run's close step writes the handled
record, `guide/requests/handled.jsonl`, one line per request it handled:

    {"schema": "guide-request-handled/1", "request_id": "<id>",
     "sha256": "<of the request file's bytes>" | null (a bad file not read),
     "results": [{"case_id", "step", "result": one of RESULTS, "why": "<plain line>"}],
     "handled_at": "<UTC>", "handled_by": "<who closed it>"}

A request is open while no handled line names its ID and sha256. Each is
handled once: the run that listed it closes it whatever happened (done,
not needed, left with why, or refused); the owner can ask again. A bad
file is closed once too, as refused, with one result whose case_id and
step are null. Request files are never changed or deleted by Ascender.

**Only what the run listed is closed.** The page may write a request
while a run is going. Closing names each request it closes by ID and
sha256 (`--listed ID:SHA`, as the run's last list gives it in its close
command, ascender/moving_on.py). A request the run never listed stays
open for the next run, so a click made during a run is never lost
(review of build step 3).

    ascender move-on requests [--json]        the open requests (reads only)
    ascender move-on requests --close --listed ID:SHA ...
                                              after the run: close each listed one,
                                              with what happened, judged from the map

Reading writes nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender import ledger
from detectors.core import files

REQUEST_SCHEMA = "guide-request/1"
HANDLED_SCHEMA = "guide-request-handled/1"
GUIDE_DIR = "guide"
REQUESTS_DIR = "requests"
HANDLED_FILE = "handled.jsonl"
#: The keys a request file holds: nothing else (design: "a list of steps,
#: nothing else").
REQUEST_KEYS = ("schema", "asked_at", "steps")
STEP_KEYS = ("case_id", "step")
#: The steps of a finding's path the page may ask for (ascender.guide.STEPS,
#: less "seen" and "grouped": those are Ascender's before a finding exists).
REQUEST_STEPS = ("checkout", "plan", "run", "answer", "verdict", "work-item")
#: What closing a request may say about each of its steps.
#:   done        the step is done now
#:   not-needed  the step is skipped for this finding, or the finding ended
#:   left        not done in this run; `why` says what it waits on
#:   refused     not a request Ascender acts on (no such finding, a bad file)
RESULTS = ("done", "not-needed", "left", "refused")
MAX_REQUEST_BYTES = 16 * 1024
MAX_STEPS = 20
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")
_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")


class RequestError(ValueError):
    """Not a request, or the queue can't be read or written; says why."""


def requests_dir(workspace: Path) -> Path:
    return Path(workspace) / GUIDE_DIR / REQUESTS_DIR


def handled_path(workspace: Path) -> Path:
    return requests_dir(workspace) / HANDLED_FILE


def parse_request(data: bytes) -> dict[str, Any]:
    """A request file's bytes -> {"asked_at", "steps": [{"case_id", "step"}]}.
    RequestError when it is not exactly a request (the module docstring)."""
    if len(data) > MAX_REQUEST_BYTES:
        raise RequestError(f"over {MAX_REQUEST_BYTES} bytes")
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RequestError(f"not JSON ({exc})") from None
    if not isinstance(doc, dict):
        raise RequestError("not a JSON object")
    extra = sorted(set(doc) - set(REQUEST_KEYS))
    if extra:
        raise RequestError(f"holds more than a list of steps: {', '.join(map(str, extra))}")
    if doc.get("schema") != REQUEST_SCHEMA:
        raise RequestError(f"schema is not {REQUEST_SCHEMA}")
    asked = doc.get("asked_at")
    if not isinstance(asked, str) or not asked.strip() or len(asked) > 40:
        raise RequestError("asked_at is not a time")
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RequestError("steps is not a list of steps")
    if len(steps) > MAX_STEPS:
        raise RequestError(f"more than {MAX_STEPS} steps")
    out = []
    for s in steps:
        if not isinstance(s, dict) or set(s) != set(STEP_KEYS):
            raise RequestError("a step holds exactly case_id and step")
        cid, step = s.get("case_id"), s.get("step")
        if not isinstance(cid, str) or not _CASE_ID.match(cid):
            raise RequestError(f"{cid!r} is not a finding ID")
        if step not in REQUEST_STEPS:
            raise RequestError(f"{step!r} is not a step the page may ask for "
                               f"({', '.join(REQUEST_STEPS)})")
        item = {"case_id": cid, "step": step}
        if item not in out:
            out.append(item)
    return {"asked_at": asked.strip(), "steps": out}


def _read_file(p: Path) -> bytes:
    """A request file's bytes: a regular file, not a link, opened with
    O_NOFOLLOW, cut at one byte over the limit (so parse_request refuses it)."""
    st = os.lstat(p)
    if not stat.S_ISREG(st.st_mode):
        raise RequestError("not a regular file (a link or a folder)")
    fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as fh:
        return fh.read(MAX_REQUEST_BYTES + 1)


def read_handled(workspace: Path, problems: Optional[list[str]] = None
                 ) -> list[dict[str, Any]]:
    """The handled record's lines (each a dict with request_id and sha256).
    sha256 is null for a bad file that could not be read (a link, a
    folder): its line still says it was handled, so it is not listed
    again. A line that does not read is skipped and named in `problems`. A
    link or anything not a regular file is not read."""
    p = handled_path(workspace)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return []
    except OSError as exc:
        if problems is not None:
            problems.append(f"{GUIDE_DIR}/{REQUESTS_DIR}/{HANDLED_FILE} can't be read ({exc})")
        return []
    if not stat.S_ISREG(st.st_mode):
        if problems is not None:
            problems.append(f"{GUIDE_DIR}/{REQUESTS_DIR}/{HANDLED_FILE} is not a regular file; "
                            "not read")
        return []
    fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as fh:
        text = fh.read().decode("utf-8", errors="replace")
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if not (isinstance(row, dict) and row.get("schema") == HANDLED_SCHEMA
                and isinstance(row.get("request_id"), str)
                and (isinstance(row.get("sha256"), str) or row.get("sha256") is None)):
            if problems is not None:
                problems.append(f"{GUIDE_DIR}/{REQUESTS_DIR}/{HANDLED_FILE} line {n} is not a "
                                "handled line; skipped")
            continue
        rows.append(row)
    return rows


def read_requests(workspace: Path) -> dict[str, Any]:
    """The queue, read fresh. Writes nothing.

    {"open": [{"request_id", "file" (guide/requests/<id>.json), "sha256",
               "asked_at", "steps": [{"case_id", "step"}]}],   oldest first
     "bad": [{"request_id", "file", "sha256" | None, "why"}],   not requests: never acted on
     "handled": <how many handled lines>,
     "problems": ["<text>"]}

    A request already handled (its ID and sha256 in the handled record) is
    not open. A bad file already handled is not listed again."""
    ws = Path(workspace)
    d = requests_dir(ws)
    problems: list[str] = []
    out: dict[str, Any] = {"open": [], "bad": [], "handled": 0, "problems": problems}
    try:
        dst = os.lstat(d)
    except FileNotFoundError:
        return out
    except OSError as exc:
        problems.append(f"{GUIDE_DIR}/{REQUESTS_DIR} can't be read ({exc})")
        return out
    if not stat.S_ISDIR(dst.st_mode):
        problems.append(f"{GUIDE_DIR}/{REQUESTS_DIR} is not a folder (a link?); not read")
        return out
    handled = read_handled(ws, problems)
    out["handled"] = len(handled)
    done = {(r["request_id"], r["sha256"]) for r in handled}
    for p in sorted(d.iterdir(), key=lambda x: x.name):
        if p.name == HANDLED_FILE or p.name.startswith("."):
            continue
        rid = p.name[:-len(".json")] if p.name.endswith(".json") else p.name
        rel = f"{GUIDE_DIR}/{REQUESTS_DIR}/{p.name}"
        sha = None
        try:
            if not p.name.endswith(".json") or not _ID.match(rid):
                raise RequestError("its name is not <request id>.json")
            data = _read_file(p)
            sha = hashlib.sha256(data).hexdigest()
            req = parse_request(data)
        except (RequestError, OSError) as exc:
            if (rid, sha) not in done:
                out["bad"].append({"request_id": rid, "file": rel, "sha256": sha,
                                   "why": str(exc)})
            continue
        if (rid, sha) in done:
            continue
        out["open"].append({"request_id": rid, "file": rel, "sha256": sha, **req})
    out["open"].sort(key=lambda r: (r["asked_at"], r["request_id"]))
    return out


def requested_steps(workspace: Path, read: Optional[Mapping[str, Any]] = None
                    ) -> dict[str, list[dict[str, Any]]]:
    """case_id -> [{"request_id", "step", "asked_at"}], from the open
    requests, oldest first. What `ascender move-on` puts first. `read`:
    what read_requests already gave, so the list and its order come from
    one reading of the queue."""
    out: dict[str, list[dict[str, Any]]] = {}
    for r in (read if read is not None else read_requests(workspace))["open"]:
        for s in r["steps"]:
            out.setdefault(s["case_id"], []).append(
                {"request_id": r["request_id"], "step": s["step"], "asked_at": r["asked_at"]})
    return out


# --------------------------------------------------------------------------- #
# Writing: the page's request, and the run's close step
# --------------------------------------------------------------------------- #


def _open_dir(name: str, *, dir_fd: Optional[int], create: bool) -> int:
    """A folder's fd, opened with O_NOFOLLOW, so a link there is refused
    and never followed (also when it is swapped in after a check)."""
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        if not create:
            raise
    try:
        os.mkdir(name, 0o755, dir_fd=dir_fd)
    except FileExistsError:
        pass                      # made at the same time by another writer
    return os.open(name, flags, dir_fd=dir_fd)


def _queue_fd(workspace: Path, *, create: bool) -> int:
    """guide/requests/ as an fd. RequestError when the workspace is not
    there, or guide/ or guide/requests/ is a link or not a folder. With
    `create`, the two folders are made when missing (never the workspace)."""
    ws = Path(workspace)
    try:
        ws_fd = os.open(str(ws), os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise RequestError(f"the workspace {ws} can't be opened ({exc.strerror})") from None
    try:
        try:
            g_fd = _open_dir(GUIDE_DIR, dir_fd=ws_fd, create=create)
        except OSError as exc:
            raise RequestError(f"{GUIDE_DIR}/ is a link or not a folder ({exc.strerror}); "
                               "nothing written") from None
        try:
            return _open_dir(REQUESTS_DIR, dir_fd=g_fd, create=create)
        except OSError as exc:
            raise RequestError(f"{GUIDE_DIR}/{REQUESTS_DIR}/ is a link or not a folder "
                               f"({exc.strerror}); nothing written") from None
        finally:
            os.close(g_fd)
    finally:
        os.close(ws_fd)


def _new_id() -> str:
    return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(4)}"


def write_request(workspace: Path, steps: Sequence[Mapping[str, Any]], *,
                  at: Optional[str] = None) -> dict[str, Any]:
    """Queue one request (the page's "Do this now", build step 4). Returns
    {"request_id", "file", "sha256", "asked_at", "steps"}.

    The bytes written are checked by parse_request itself, so what the
    page writes is exactly what the run reads: a step with any key but
    case_id and step is refused, not cut. The same step twice is refused
    too (parse_request would drop it), so the file says what the page
    meant. The file is made once, never over another: a temp file (its
    name starts with ".", so the reader skips it), then os.link to the new
    name, which fails rather than replace. No link is ever followed.

    Writes nothing else: no inbox item, no event, nothing in inbox/answers/.
    A request grants nothing (the module docstring), so it needs no go."""
    if isinstance(steps, (str, bytes)) or not isinstance(steps, Sequence):
        raise RequestError("steps is not a list of steps")
    items = []
    for s in steps:
        if not isinstance(s, Mapping):
            raise RequestError("a step holds exactly case_id and step")
        items.append(dict(s))
    seen = set()
    for s in items:
        k = json.dumps(s, sort_keys=True, default=str)
        if k in seen:
            raise RequestError(f"the same step is asked twice ({s.get('case_id')}, "
                               f"{s.get('step')})")
        seen.add(k)
    asked_at = at if at is not None else ledger.now_text()
    doc = {"schema": REQUEST_SCHEMA, "asked_at": asked_at, "steps": items}
    try:
        data = (json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
                ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RequestError(f"not a request ({exc})") from None
    req = parse_request(data)
    if req["asked_at"] != asked_at or len(req["steps"]) != len(items):
        raise RequestError("asked_at is not a time")
    sha = hashlib.sha256(data).hexdigest()
    d_fd = _queue_fd(workspace, create=True)
    try:
        for _ in range(5):
            rid = _new_id()
            name = f"{rid}.json"
            tmp = f".{name}.{secrets.token_hex(4)}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=d_fd)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                try:
                    os.link(tmp, name, src_dir_fd=d_fd, dst_dir_fd=d_fd,
                            follow_symlinks=False)
                except FileExistsError:
                    continue      # that name is taken: never write over it
                break
            finally:
                os.unlink(tmp, dir_fd=d_fd)
        else:
            raise RequestError("no free request ID; nothing written")
        try:
            os.fsync(d_fd)
        except OSError:
            pass                  # not every file system syncs a folder
    finally:
        os.close(d_fd)
    return {"request_id": rid, "file": f"{GUIDE_DIR}/{REQUESTS_DIR}/{name}", "sha256": sha,
            "asked_at": req["asked_at"], "steps": req["steps"]}


#: Where a finding stops (moving_on.STOPS), as the start of a left step's why.
STOP_TEXT = {
    "go": "waits on your go",
    "question": "waits on your input",
    "running": "a test is running",
    "busy": "waits for the simulator (one run at a time)",
    "session": "needs a session with you here",
    "parked": "parked until the evidence changes",
    "stuck": "stuck: its step refused, and nothing changed since",
    "waiting-data": "waits for a day's data",
    "end": "nothing is left for Ascender",
    "unclear": "the records don't say what comes next",
}
#: The start of moving_on's why that STOP_TEXT already says.
_SAID = ("a go waits on you: ", "your input waits: ")


def _left_why(entry: Optional[Mapping[str, Any]]) -> str:
    if entry is None:
        return "the records don't say what comes next"
    why = str(entry.get("why") or "")
    for said in _SAID:
        if why.startswith(said):
            why = why[len(said):]
    stop = entry.get("stop")
    if entry.get("may_go_on") or stop is None:
        label = entry.get("label") or "its next step"
        return f"not done in this run; it goes on next with {label}: {why}".rstrip(": ")
    if (entry.get("hold") or {}).get("setup"):
        return why          # "it waits for a setup fix: ..." says it all
    return f"{STOP_TEXT.get(stop, str(stop))}: {why}".rstrip(": ")


def _judge(step: str, f: Optional[Mapping[str, Any]], done: bool,
           entry: Optional[Mapping[str, Any]], cid: str) -> tuple[str, str]:
    """(result, why) for one requested step, from the map as it is now."""
    if f is None:
        return "refused", f"no finding {cid}"
    s = next((x for x in f.get("steps") or [] if x.get("step") == step), None)
    state = (s or {}).get("state")
    if state == "done":
        return "done", str((s or {}).get("text") or "done")
    if done:
        return "not-needed", f"the finding ended: {(f.get('ended') or {}).get('text') or 'done'}"
    if state == "skipped":
        return "not-needed", str((s or {}).get("text") or "skipped")
    return "left", _left_why(entry)


#: How many hex digits of a request's sha256 its listed form holds (at
#: least; the full 64 also matches). Enough that a changed file never
#: matches by chance; short enough to copy.
LISTED_SHA = 12


def listed_form(request: Mapping[str, Any]) -> str:
    """`ID:SHA`: how the run's close command names a request it listed."""
    return f"{request['request_id']}:{str(request['sha256'])[:LISTED_SHA]}"


def close_command(requests: Sequence[Mapping[str, Any]]) -> str:
    """The close command for the requests this list shows (moving_on's
    `last`). With none, it closes only bad files."""
    return "ascender move-on requests --close" + "".join(
        f" --listed {listed_form(r)}" for r in requests)


def _parse_listed(listed: Sequence[str]) -> list[tuple[str, str]]:
    out = []
    for item in listed:
        rid, sep, sha = str(item).partition(":")
        if not sep or not _ID.match(rid) or not re.fullmatch(
                rf"[0-9a-f]{{{LISTED_SHA},64}}", sha):
            raise RequestError(f"{item!r} is not ID:SHA (a request ID, then at least "
                               f"{LISTED_SHA} hex digits of its sha256); nothing closed")
        out.append((rid, sha))
    return out


def close_requests(workspace: Path, *, by: str, listed: Sequence[str],
                   at: Optional[str] = None,
                   environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """After the scheduled run: close each open request the run listed
    (`listed`: ID:SHA, as listed_form gives; and each bad file not handled
    yet) with one handled line, judged from the map as it is now
    (ascender.guide.build_map, and moving_on.next_steps for why a step was
    left). Returns {"closed": [handled line], "kept": [request ID],
    "problems": [...]}.

    An open request not in `listed` is kept for the next run: the page
    wrote it after the run's last list, so the run never saw it (review of
    build step 3: closing it would lose the owner's click). A listed one
    already closed is passed over (closing twice is safe); one whose file
    changed or is gone is named in `problems` and closed no other way.

    Closing only records what the run did: it does no step and grants
    nothing, so a scheduled session may run it (it is the run's last step).
    Request files are never changed or deleted. Safe to run twice: a
    request whose ID and sha256 are already handled gets no second line.
    The handled record is rewritten whole, temp then rename, so a reader
    never sees half a line; a link there is refused, as guide.append_run_cost
    refuses one (the reader skips a link, so the repeat check would see no
    lines, and the rename would put a plain file where the link was)."""
    if not isinstance(by, str) or not by.strip():
        raise RequestError("who closes the requests is not given (--by)")
    if isinstance(listed, (str, bytes)) or not isinstance(listed, Sequence):
        raise RequestError("listed is a list of ID:SHA; nothing closed")
    wanted = _parse_listed(listed)
    ws = Path(workspace)
    q = read_requests(ws)
    problems = list(q["problems"])

    def is_listed(r: Mapping[str, Any]) -> bool:
        return any(r["request_id"] == rid and str(r["sha256"]).startswith(sha)
                   for rid, sha in wanted)
    kept = [r["request_id"] for r in q["open"] if not is_listed(r)]
    q["open"] = [r for r in q["open"] if is_listed(r)]
    handled = read_handled(ws)
    for rid, sha in wanted:
        if any(r["request_id"] == rid and str(r["sha256"]).startswith(sha)
               for r in q["open"]):
            continue
        if any(h["request_id"] == rid and str(h["sha256"]).startswith(sha) for h in handled):
            continue              # closed already (closing twice is safe)
        problems.append(f"request {rid} was listed but is not open now (its file changed "
                        "or is gone); not closed")
    if not q["open"] and not q["bad"]:
        return {"closed": [], "kept": kept, "problems": problems}
    from ascender import guide, moving_on   # here: moving_on imports this module
    try:
        doc = guide.build_map(ws)
        steps_doc = moving_on.next_steps(ws, environ=environ)
    except (guide.GuideError, moving_on.MoveOnError) as exc:
        raise RequestError(f"the map can't be read ({exc}); nothing closed") from None
    problems += list(doc.get("problems") or [])
    in_progress = {f["case_id"]: f for f in doc["findings"]}
    ended = {f["case_id"]: f for f in doc["done"]}
    entries = {e["case_id"]: e for e in steps_doc["findings"]}
    handled_at = at if at is not None else ledger.now_text()
    new = []
    for r in q["open"]:
        results = []
        for s in r["steps"]:
            cid, step = s["case_id"], s["step"]
            f = in_progress.get(cid) or ended.get(cid)
            result, why = _judge(step, f, cid in ended, entries.get(cid), cid)
            results.append({"case_id": cid, "step": step, "result": result, "why": why})
        new.append({"schema": HANDLED_SCHEMA, "request_id": r["request_id"],
                    "sha256": r["sha256"], "results": results, "handled_at": handled_at,
                    "handled_by": by})
    for b in q["bad"]:
        new.append({"schema": HANDLED_SCHEMA, "request_id": b["request_id"],
                    "sha256": b["sha256"],
                    "results": [{"case_id": None, "step": None, "result": "refused",
                                 "why": f"not a request: {b['why']}"}],
                    "handled_at": handled_at, "handled_by": by})
    return {"closed": _append_handled(ws, new), "kept": kept, "problems": problems}


def _append_handled(ws: Path, new: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Add the lines not handled yet to guide/requests/handled.jsonl (read
    again here, just before the write). Returns the lines added."""
    os.close(_queue_fd(ws, create=False))    # guide/ and guide/requests/: real folders
    p = handled_path(ws)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        st = None
    if st is not None and not stat.S_ISREG(st.st_mode):
        raise RequestError(f"{GUIDE_DIR}/{REQUESTS_DIR}/{HANDLED_FILE} is a link or not a "
                           "regular file; nothing closed")
    old_text = ""
    if st is not None:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            old_text = fh.read().decode("utf-8", errors="replace")
    done = {(r["request_id"], r["sha256"]) for r in read_handled(ws)}
    add = []
    for line in new:
        key = (line["request_id"], line["sha256"])
        if key in done:
            continue
        done.add(key)
        add.append(dict(line))
    if not add:
        return []
    body = old_text if not old_text or old_text.endswith("\n") else old_text + "\n"
    body += "".join(json.dumps(l, sort_keys=True, ensure_ascii=False) + "\n" for l in add)
    files.atomic_write_text(p, body)
    return add


# --------------------------------------------------------------------------- #
# Text and the command
# --------------------------------------------------------------------------- #

RESULT_TEXT = {"done": "done", "not-needed": "not needed", "left": "left",
               "refused": "refused"}


def _step_text(step: Any) -> str:
    from ascender import guide
    return guide.STEP_LABELS.get(step, str(step))


def lines(doc: Mapping[str, Any]) -> list[str]:
    """`ascender move-on requests` as text lines (open requests, bad files)."""
    out: list[str] = []
    opened = list(doc.get("open") or [])
    if opened:
        n = len(opened)
        out.append(f"{n} request{'' if n == 1 else 's'} from the page "
                   f"{'waits' if n == 1 else 'wait'} for this run:")
        for r in opened:
            out.append(f"  {r['request_id']} (asked {r['asked_at']}):")
            for s in r["steps"]:
                out.append(f"    finding {s['case_id']}: {_step_text(s['step'])}")
    else:
        out.append("No request from the page waits for this run.")
    bad = list(doc.get("bad") or [])
    if bad:
        out.append("Files in guide/requests/ that are not requests (never acted on; "
                   "--close records them as refused):")
        for b in bad:
            out.append(f"  {b['file']}: {b['why']}")
    for p in doc.get("problems") or []:
        out.append(f"Problem: {p}")
    return out


def close_lines(res: Mapping[str, Any]) -> list[str]:
    """`ascender move-on requests --close` as text lines."""
    closed = list(res.get("closed") or [])
    out: list[str] = []
    if not closed:
        out.append("No request to close.")
    else:
        n = len(closed)
        out.append(f"Closed {n} request{'' if n == 1 else 's'}:")
        for line in closed:
            out.append(f"  {line['request_id']}:")
            for r in line["results"]:
                what = (f"finding {r['case_id']}, {_step_text(r['step'])}"
                        if r["case_id"] is not None else "the file")
                out.append(f"    {what}: {RESULT_TEXT.get(r['result'], r['result'])}: "
                           f"{r['why']}")
    kept = list(res.get("kept") or [])
    if kept:
        n = len(kept)
        out.append(f"Kept for the next run ({n} request{'' if n == 1 else 's'} this run did "
                   f"not list): {', '.join(kept)}")
    for p in res.get("problems") or []:
        out.append(f"Problem: {p}")
    return out


def _cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    # SUPPRESS may leave it unset: then it is told as for every command.
    args.workspace = getattr(args, "workspace", None)
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        if args.close:
            res = close_requests(ws, by=args.by, listed=args.listed or [])
            if args.json:
                out(json.dumps(res, indent=1, sort_keys=True))
            else:
                for line in close_lines(res):
                    out(line)
            return 0
        doc = read_requests(ws)
    except RequestError as exc:
        out(f"STOPPED: {exc}")
        return 1
    if args.json:
        out(json.dumps(doc, indent=1, sort_keys=True))
    else:
        for line in lines(doc):
            out(line)
    return 0


def add_requests_parser(sub: "argparse._SubParsersAction") -> None:
    """`ascender move-on requests [--json] [--close [--listed ID:SHA ...]] [--by WHO]`,
    added under
    `move-on` by ascender.moving_on.add_parser."""
    r = sub.add_parser("requests", help="the steps queued from the page for this run; "
                                        "--close after the run says what happened to each")
    # SUPPRESS: `move-on --workspace W requests` keeps the W given before.
    r.add_argument("--workspace", default=argparse.SUPPRESS)
    r.add_argument("--json", action="store_true")
    r.add_argument("--close", action="store_true",
                   help="close each open request with what happened (after the run)")
    r.add_argument("--listed", action="append", metavar="ID:SHA", default=None,
                   help="with --close: a request this run listed (the list's close command "
                        "names each); one not named stays open for the next run")
    r.add_argument("--by", default="ascender move-on", help="who closes them")
    r.set_defaults(func=_cmd)
