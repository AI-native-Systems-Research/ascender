"""The owner's files, the hashes each write of one logs, and the hand-edit
check (issue #426).

The owner's files are the ones setup makes and the owner answers for:

    cluster.yaml  recording.yaml  repos.yaml  collect.yaml  objective.yaml
    shape.yaml  rules/fitted.yaml  rules/watch-only.yaml
    baselines/<pool>/rule-pack.yaml  cost-models/<pool>.yaml

Every command that writes one puts `owner_files` in its event's detail: a
list with one entry per file it wrote, each the file's path in the
workspace and its sha256 before and after (`None` for a file that was not
there). An event of such a command that wrote nothing has an empty list.
Hand edits are allowed. The check only makes them show in the
record:

    edited by hand   the file is not what the last write left, or a write
                     found it changed since the write before it
    can't tell       the last write was logged before writes logged hashes
                     (an event of a kind in WRITERS with no `owner_files`)
    not written by Ascender
                     no event says Ascender wrote it

The check reads the workspace's events.jsonl and the files. It writes
nothing and starts nothing.
"""
from __future__ import annotations

import fnmatch
import hashlib
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

KEY = "owner_files"
FIXED = ("cluster.yaml", "recording.yaml", "repos.yaml", "collect.yaml", "objective.yaml",
         "shape.yaml", "rules/fitted.yaml", "rules/watch-only.yaml")
PATTERNS = ("baselines/*/rule-pack.yaml", "cost-models/*.yaml")
#: The event kinds that write an owner file, and which. An older event of
#: one of these kinds, with no `owner_files`, is why the check can't tell.
WRITERS = {
    "cluster-yaml-created": ("cluster.yaml",),
    "cluster-yaml-changed": ("cluster.yaml",),
    "epp-confirmed": ("cluster.yaml",),
    "objective-drafted": ("objective.yaml",),
    "objective-confirmed": ("objective.yaml",),
    "objective-changed": ("objective.yaml",),
    "bootstrap-files-written": ("recording.yaml", "repos.yaml", "collect.yaml", "shape.yaml",
                                "rules/watch-only.yaml"),
    "recording-start-changed": ("recording.yaml",),
    "checks-changed": ("rules/watch-only.yaml", "shape.yaml"),
    "fitted-adopted": ("rules/fitted.yaml",),
    "rule-approved": ("rules/fitted.yaml",),
    "rule-fit-changed": ("rules/fitted.yaml",),
    "bootstrap-baselines-written": ("baselines/*/rule-pack.yaml",),
    "baselines-adopted": ("baselines/*/rule-pack.yaml",),
    "bootstrap-cost-written": ("cost-models/*.yaml",),
    "cost-price-key-changed": ("cost-models/*.yaml",),
}
SAME, EDITED, CANT_TELL, NOT_ASCENDER = "same", "edited", "can't tell", "not written by Ascender"


def sha(data: Optional[bytes]) -> Optional[str]:
    return None if data is None else hashlib.sha256(data).hexdigest()


def read(path: Path) -> Optional[bytes]:
    """The file's bytes, or None when it is not there."""
    p = Path(path)
    return p.read_bytes() if p.is_file() else None


def rel(ws: Path, path: Path) -> str:
    return Path(path).resolve().relative_to(Path(ws).resolve()).as_posix()


def _match(name: str, pattern: str) -> bool:
    """`name` fits `pattern` part by part: a `*` never spans a folder."""
    a, b = name.split("/"), pattern.split("/")
    return len(a) == len(b) and all(fnmatch.fnmatchcase(x, y) for x, y in zip(a, b))


def is_owner_file(name: str) -> bool:
    return name in FIXED or any(_match(name, p) for p in PATTERNS)


def stamp(ws: Path, path: Path, before: Optional[bytes],
          after: Optional[bytes] = None) -> dict[str, Any]:
    """One `owner_files` entry: `before` is the file's bytes before the
    write (None: it was not there); `after` is read now unless given."""
    return {"file": rel(ws, path), "sha256_before": sha(before),
            "sha256_after": sha(read(path) if after is None else after)}


def on_disk(ws: Path) -> list[str]:
    ws = Path(ws)
    out = [n for n in FIXED if (ws / n).is_file()]
    for pat in PATTERNS:
        out += sorted(p.relative_to(ws).as_posix() for p in ws.glob(pat) if p.is_file())
    return out


def _stamps(ev: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The event's entries by file: the first write's before, the last's after."""
    out: dict[str, dict[str, Any]] = {}
    for s in (ev.get("detail") or {}).get(KEY) or []:
        if not isinstance(s, Mapping) or not isinstance(s.get("file"), str):
            continue
        if s["file"] in out:
            out[s["file"]]["sha256_after"] = s.get("sha256_after")
        else:
            out[s["file"]] = {"sha256_before": s.get("sha256_before"),
                              "sha256_after": s.get("sha256_after")}
    return out


def _writes(kind: Any, name: str) -> bool:
    return any(_match(name, p) for p in WRITERS.get(str(kind), ()))


def _at(ev: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    return None if ev is None else {"kind": ev.get("kind"), "at": ev.get("at"),
                                    "event": ev.get("event_id")}


def check(ws: Path, events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each owner file on disk or named by an event, oldest event first:
    {"file", "state", "edits": [{"after", "before"}], "last"}. An edit's
    `after` is the write it came after; its `before` the write that found
    it, or None when it is still there now."""
    ws = Path(ws)
    events = [e for e in events if isinstance(e, Mapping)]
    names = set(on_disk(ws))
    for ev in events:
        names |= set(n for n in _stamps(ev) if is_owner_file(n))
    out = []
    for name in sorted(names):
        known, last_sha, last, edits = None, None, None, []
        for ev in events:
            s = _stamps(ev).get(name)
            if s is not None:
                if known == "hash" and s["sha256_before"] != last_sha:
                    edits.append({"after": _at(last), "before": _at(ev)})
                known, last_sha, last = "hash", s["sha256_after"], ev
            elif KEY not in (ev.get("detail") or {}) and _writes(ev.get("kind"), name):
                known, last = "blind", ev
        now = sha(read(ws / name))
        if known is None:
            state = NOT_ASCENDER if now is not None else SAME
        elif known == "blind":
            state = EDITED if edits else CANT_TELL
        else:
            if now != last_sha:
                edits.append({"after": _at(last), "before": None})
            state = EDITED if edits else SAME
        if known is None and now is None:
            continue
        out.append({"file": name, "state": state, "edits": edits, "last": _at(last)})
    return out
