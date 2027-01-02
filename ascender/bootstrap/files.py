"""`ascender bootstrap files draft | approve`: setup step D's small files,
drafted, then written on the owner's yes.

    ascender bootstrap files draft --workspace W --by WHO [--clone NAME=PATH ...]
          [--components NAME=A,B ...] [--env NAME ...] [--no-clones]
          [--days N | --start DAY | --start first] [--checks-off]
    ascender bootstrap files approve --workspace W --digest CODE --who NAME --quote "..."

The step needs recording.yaml, repos.yaml and collect.yaml. Two more are
drafted with them (issue #192), and the same yes writes them:

**shape.yaml.** Cautious default bands for every pool (shape.DEFAULT_BANDS,
under `defaults:`), so the shape check can fire on a new workspace.

**rules/watch-only.yaml.** `turned_on:` with four of the six checks that
start watch-only (signals.NEW_SOURCES), so they open findings from day one:
setup_on(). The tier and busy-period checks stay watch-only for now
(signals.SETUP_OFF; owner, 2026-12-31): a pool with one tier can still be
flagged `unprotected`, and a busy-time miss of an hour or more is also an
SLO window miss. Taking one out of `turned_on:` turns it off again, and adding
one turns it on. Not drafted with
`--checks-off`. A watch-only.yaml that is there already is left as it is,
with its per-pool entries; the one-time checks question (ascender
.checks_review) asks which checks to turn on once a week of days is stored.

**recording.yaml.** The first day the daily run records (`start`), and the
day it starts to ask the EPP for its build info (`epp_info_from`), the
EPP's per-request histograms (`summed_from`), the flow-control metrics
(`flow_control_from`), the traffic question per router pod
(`pod_traffic_from`) and each EPP's endpoint list
(`endpoint_lists_from`). All six are the same day: 14 finished days back
by default (`--days N`), or the day `--start` gives. A finished day is one
before today (UTC), as the daily run counts them: 14 days back from
2026-12-07 is 2026-11-23, and the first snapshot reads 2026-11-23 to
2026-12-06.

The start is never before the oldest day the newest probe says Prometheus
fully holds (`ascender record probe`, snapshots/_probe/<day>/probe.json),
except with `--start first` (the fast path's new-cluster start, owner,
2026-12-15): recording then starts at the first finished day, so nothing
waits on a full day of data before the owner's yes.
Data ages out each day, so a probe made some days ago has its oldest day
moved on by as many days. When Prometheus holds less than asked, the start
is the oldest day held, and the draft says so. It also says which of the
first days have a 7-day look back that reaches past what is held: their
7-day numbers miss some data, and the recorder may mark them partial. With
no probe that found data, nothing is drafted.

**repos.yaml.** One repo per `--clone NAME=PATH` (or none yet, with
`--no-clones`: `repos: []`, the fast path's default). Each path must be the
top folder of a git clone. When the clone's origin ends in another name, the
draft says so. The components a repo holds are the names Ascender looks it up by
(ascender/cases/versions.py `repo_for`): a flag's component is a server
role (prefill, decode, or both as decode+prefill), vllm, epp or gpu. A repo
named vllm holds vllm and the roles; one named llm-d-router (or an older
name of it) holds epp. Any other name needs `--components NAME=A,B`.

**collect.yaml.** `env_values: []` (every env value withheld) unless the
owner names some with `--env NAME`. A name that looks like a secret
(ascender.collect.redact.is_secret_name) is refused.

A file that exists is not drafted: the owner edits that one by hand. The
draft is `bootstrap/files-draft/` (the files and `draft.json`), checked
with the readers the daily run uses. Its short code is the first 12
characters of one sha256 over the drafted files.

**The owner's yes.** `approve` writes each drafted file that is not there
yet, and never one that is (it says to edit that one by hand). It needs the
owner's name and their words word for word, holding the short code. Refused
unattended, for anyone but a person, and when the start day is no longer
held (checked only when recording.yaml is about to be written). Writes a
`bootstrap-files-written` event with who and their words, one for each
write.

Nothing here reads the cluster or Prometheus. The one program it starts
is git, on this machine, to tell whether a path is a git folder.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger, owner_files, unattended
from detectors.core import files as fileio
from detectors.core import scope
from detectors.core import cli_args

ROOT = "bootstrap"
DRAFT = "files-draft"
META = "draft.json"
#: The step's own files: setup step D is done once these are there and load.
NEEDED = ("recording.yaml", "repos.yaml", "collect.yaml")
SHAPE = "shape.yaml"
WATCH_ONLY = "rules/watch-only.yaml"
#: Every file the draft may hold. The last two are drafted with the step's
#: files, but the step does not wait on them (issue #192).
FILES = NEEDED + (SHAPE, WATCH_ONLY)
SCHEMA_DRAFT = "bootstrap-files-draft/1"
WRITTEN = "bootstrap-files-written"
CODE_LEN = 12
DEFAULT_DAYS = 14
#: The recording.yaml keys the draft sets, all to the start day.
RECORDING_KEYS = ("start", "epp_info_from", "summed_from", "flow_control_from",
                  "pod_traffic_from", "endpoint_lists_from")
#: Components by repo name: what Ascender looks a repo up by.
VLLM_COMPONENTS = ("vllm", "prefill", "decode", "decode+prefill")
ROUTER_COMPONENTS = ("epp",)
KNOWN_COMPONENTS: dict[str, tuple[str, ...]] = {
    "vllm": VLLM_COMPONENTS,
    "llm-d-router": ROUTER_COMPONENTS,
    "llm-d-inference-scheduler": ROUTER_COMPONENTS,
    "gateway-api-inference-extension": ROUTER_COMPONENTS,
}
COMPONENT = re.compile(r"^[a-z0-9][a-z0-9+_-]{0,63}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


class FilesError(ValueError):
    pass


def folder(ws: Path) -> Path:
    return Path(ws) / ROOT / DRAFT


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def code_of(shas: Mapping[str, str]) -> str:
    """The sha256 over the drafted files, by name and content."""
    text = "".join(f"{n}\0{shas[n]}\n" for n in sorted(shas))
    return _sha(text.encode("utf-8"))


def _bundle_ok(bundle: Mapping[str, Any], name: str, sha: str) -> None:
    """The fast path's own yes covers this write; this part must still be
    what the owner approved."""
    from ascender.bootstrap import fastscope
    fastscope.check_part(bundle, name, sha)


def _today(today: Optional[date]) -> date:
    return today or datetime.now(timezone.utc).date()


def _day(text: str, what: str) -> date:
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        raise FilesError(f"{what} {text!r} is not a day like YYYY-MM-DD") from None


# --------------------------------------------------------------------------- #
# recording.yaml: the start day
# --------------------------------------------------------------------------- #


def oldest_held(ws: Path, today: date) -> tuple[date, list[str]]:
    """The oldest day Prometheus fully holds today, from the newest probe
    that found data, and what to say about it."""
    from ascender.recorder import record
    try:
        doc = record.latest_probe(Path(ws))
    except (OSError, ValueError):
        raise FilesError("a probe.json under snapshots/_probe/ can't be read; run `ascender "
                         "record probe`, and `--confirm` on the owner's yes, again") from None
    if not isinstance(doc, dict) or not doc.get("held_from") or not doc.get("oldest_day_fully_held"):
        raise FilesError("no probe has found data yet, so the start day cannot be checked "
                         "against what Prometheus holds; run `ascender record probe`, and "
                         "`--confirm` on the owner's yes, first")
    oldest = _day(doc["oldest_day_fully_held"], "the probe's oldest day")
    notes = []
    taken = str(doc.get("captured_at") or "")[:10]
    try:
        taken_day = date.fromisoformat(taken) if taken else None
    except ValueError:
        taken_day = None
    if taken_day is not None and today > taken_day:
        moved = (today - taken_day).days
        oldest = oldest + timedelta(days=moved)
        notes.append(f"The probe is from {taken_day}, {moved} day(s) ago. Data ages out each "
                     f"day, so the oldest day held is taken as {oldest} now. Run `ascender "
                     "record probe` again for a fresh look.")
    return oldest, notes


def start_day(ws: Path, *, today: Optional[date] = None, days: Optional[int] = None,
              start: Optional[str] = None) -> dict[str, Any]:
    """{start, first, last, days, oldest, asked, capped, notes}: the day the
    recording starts, and the finished days the first snapshot reads."""
    today = _today(today)
    last = today - timedelta(days=1)          # the newest finished day
    if days is not None and start is not None:
        raise FilesError("give --days or --start, not both")
    if days is not None and days < 1:
        raise FilesError("--days must be 1 or more")
    if str(start or "").strip() == "first":
        # The fast path's new-cluster start (owner, 2026-12-15): nothing waits
        # for a full day before the owner's yes. Recording starts at the
        # first finished day, which is today once it ends (00:00 UTC
        # tomorrow); today's part-day stays in the so-far capture, apart.
        notes = [f"recording starts at the first finished day, {today}: the first daily "
                 f"run records it {utc_day_words(today)}. Nothing waits on a finished day "
                 "before that."]
        return {"start": today.isoformat(), "first": None, "last": last.isoformat(),
                "days": 0, "oldest": None, "asked": today.isoformat(), "capped": False,
                "partial_7d": [], "notes": notes}
    oldest, notes = oldest_held(ws, today)
    if oldest > last and notes:
        # oldest_held moved the probe's oldest day on by the probe's age: the
        # day it found may have ended since, so a probe now may find it.
        raise FilesError("the probe is from an earlier day and found no finished day then "
                         "(days are UTC); run the probe again now (`ascender record probe`, "
                         "and `--confirm` on the owner's yes) to find the first finished day")
    if oldest > last:
        from ascender import utc_days
        raise FilesError(f"the probe says Prometheus fully holds no finished day yet (the "
                         f"oldest is {oldest}; days are UTC). Run the probe again "
                         f"{utc_days.after_day_words(oldest)}. {utc_days.PART_DAY_WHY}")
    if start is not None:
        asked = _day(start, "--start")
        if asked > last:
            raise FilesError(f"--start {asked} is not a finished day; the newest is {last}")
        how = f"the day asked, {asked}"
    else:
        n = DEFAULT_DAYS if days is None else days
        try:
            asked = today - timedelta(days=n)
            how = f"{n} finished day(s) back, {asked}"
        except OverflowError:                  # further back than any calendar day
            asked, how = date.min, f"{n} finished day(s) back"
    first, capped = asked, False
    if asked < oldest:
        first, capped = oldest, True
        notes.append(f"The start asked is {how}, but Prometheus fully holds only from "
                     f"{oldest}, so the start is {oldest}.")
    n = (last - first).days + 1
    short = short_lookback(first, last, oldest)
    if short:
        notes.append(f"Each day's questions also look back 7 days. For {len(short)} day(s), "
                     f"{short[0]} to {short[-1]}, that reaches before {oldest}, which "
                     "Prometheus no longer holds, so their 7-day numbers miss some data. The "
                     "recorder may mark them partial (partial_7d). The days after them are "
                     "whole.")
    return {"start": first.isoformat(), "first": first.isoformat(), "last": last.isoformat(),
            "days": n, "oldest": oldest.isoformat(), "asked": asked.isoformat(),
            "capped": capped, "partial_7d": short, "notes": notes}


def utc_day_words(day: date) -> str:
    """When a day finishes, in plain words (a local import keeps this module
    importable without the utc_days helpers)."""
    from ascender import utc_days
    return utc_days.after_day_words(day)


def short_lookback(first: date, last: date, oldest: date) -> list[str]:
    """The days from `first` to `last` whose 7-day look back
    (record.LOOKBACK) starts before `oldest`. The recorder sets partial_7d
    from the newest probe's own held_from when it records, so its flag can
    differ from this list when that probe is old."""
    from ascender.recorder import record
    held = datetime.combine(oldest, datetime.min.time(), timezone.utc)
    out = []
    d = first
    while d <= last:
        if record._ts(record.moment_for(d.isoformat())) - record.LOOKBACK < held:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def render_recording(start: str, day: str) -> str:
    out = [f"# Drafted by `ascender bootstrap files draft` on {day}.",
           "# start: the first day the daily run records. From the same day it asks the EPP",
           "# for its build info (epp_info_from), records the EPP's per-request",
           "# histograms (summed_from) and the flow-control metrics (flow_control_from),",
           "# asks the traffic question per router pod (pod_traffic_from) and records",
           "# each EPP's endpoint list (endpoint_lists_from)."]
    out += [f"{k}: {start}" for k in RECORDING_KEYS]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- #
# shape.yaml and rules/watch-only.yaml: the new checks on (issue #192)
# --------------------------------------------------------------------------- #

def setup_on() -> tuple[str, ...]:
    """The new checks setup turns on: signals.NEW_SOURCES less signals.SETUP_OFF."""
    from ascender import signals
    return tuple(c for c in signals.NEW_SOURCES if c not in signals.SETUP_OFF)


def render_shape(day: str) -> str:
    from ascender import shape
    out = [f"# Drafted by `ascender bootstrap files draft` on {day}.",
           "# Cautious default bands for the workload shape check, for every pool. A",
           "# ratio band of 2.0 fires when a number is over 2x or under half its normal",
           "# (the median of the 7 days before); a share band of 0.15 fires when a share",
           "# moves more than 15 points. It fires only on 2 days in a row. A pool's own",
           "# `bands:` under `pools:` replace these for that pool. Try other bands on the",
           "# stored days with `ascender shape replay --bands FILE`.",
           "defaults:", "  bands:"]
    out += [f"    {k}: {v}" for k, v in shape.DEFAULT_BANDS.items()]
    return "\n".join(out) + "\n"


def render_watch_only(day: str) -> str:
    from ascender import signals
    off = " and ".join(signals.SETUP_OFF)
    return "\n".join([
        f"# Drafted by `ascender bootstrap files draft` on {day}.",
        "# These checks open findings. Take one out of turned_on to turn it off: its",
        "# flags are then only for watching.",
        f"# {off} start only watching; add one to turned_on to turn it on.",
        f"turned_on: [{', '.join(setup_on())}]"]) + "\n"


# --------------------------------------------------------------------------- #
# repos.yaml
# --------------------------------------------------------------------------- #


def _pairs(items: Sequence[str], flag: str, what: str) -> list[tuple[str, str]]:
    out = []
    for x in items:
        name, eq, value = str(x).partition("=")
        if not eq or not name.strip() or not value.strip():
            raise FilesError(f"{flag} {x!r}: give NAME={what}")
        out.append((name.strip(), value.strip()))
    return out


def _top(path: Path) -> Optional[Path]:
    """The top folder of the git clone `path` is in, or None."""
    from ascender import checkouts
    if not checkouts.is_clone(str(path)):
        return None
    r = checkouts.git("-C", str(path), "rev-parse", "--show-toplevel")
    out = r.stdout.strip() if r.returncode == 0 else ""
    return Path(out).resolve() if out else None


def repo_entries(clones: Sequence[str], components: Sequence[str] = ()) -> list[dict[str, Any]]:
    """[{name, clone, components}] from `--clone NAME=PATH` and
    `--components NAME=A,B`. Each path must be the top folder of a git
    clone."""
    from ascender import checkouts
    from ascender.cases import versions
    if not clones:
        raise FilesError("name at least one clone (--clone NAME=PATH), such as "
                         "vllm=~/git/vllm and llm-d-router=~/git/llm-d-router")
    given: dict[str, list[str]] = {}
    for name, value in _pairs(components, "--components", "A,B"):
        comps = [c.strip() for c in value.split(",") if c.strip()]
        bad = [c for c in comps if not COMPONENT.match(c)]
        if bad or not comps:
            raise FilesError(f"--components {name}: {', '.join(bad) or 'none'} is not a "
                             "component name (lower case letters, digits, `+`, `_`, `-`)")
        given[name] = comps
    out: list[dict[str, Any]] = []
    for name, path in _pairs(clones, "--clone", "PATH"):
        if not versions.REPO_NAME.match(name):
            raise FilesError(f"--clone {name}: a repo name has letters, digits, `.`, `_` and "
                             "`-` only")
        if any(r["name"] == name for r in out):
            raise FilesError(f"--clone {name} is given twice")
        p = Path(os.path.expanduser(path))
        if not p.is_absolute():
            p = Path.cwd() / p
        p = p.resolve()
        top = _top(p)
        if top is None:
            raise FilesError(f"--clone {name}: {p} is not a git folder")
        if top != p:
            raise FilesError(f"--clone {name}: {p} is inside the git folder {top}; give the "
                             "top folder of the clone")
        comps = given.get(name) or list(KNOWN_COMPONENTS.get(name, ()))
        if not comps:
            raise FilesError(f"--clone {name}: say which components it holds, with "
                             f"--components {name}=A,B (vllm and the roles prefill, decode "
                             "for vLLM's code; epp for the router's)")
        out.append({"name": name, "clone": str(p), "components": comps})
    extra = sorted(set(given) - {r["name"] for r in out})
    if extra:
        raise FilesError(f"--components names no --clone: {', '.join(extra)}")
    seen: dict[str, str] = {}
    for r in out:
        for c in r["components"]:
            if c in seen:
                raise FilesError(f"component {c} is in both {seen[c]} and {r['name']}; one "
                                 "repo holds each component")
            seen[c] = r["name"]
    return out


def repo_notes(repos: Sequence[Mapping[str, Any]]) -> list[str]:
    """A note for each clone whose origin ends in another name than the one
    given. repos.yaml names a repo as its origin ends (ascender/cases/versions.py)."""
    from ascender import checkouts
    notes = []
    for r in repos:
        url = checkouts.origin_url(str(r["clone"]))
        if not url:
            continue
        base = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        base = base[:-4] if base.endswith(".git") else base
        if base and base != r["name"]:
            notes.append(f"--clone {r['name']}: the clone at {r['clone']} has an origin that "
                         f"ends in {base}, not {r['name']}. Check that it is the right clone; "
                         f"if it is, the name is usually {base}.")
    return notes


def render_repos(repos: Sequence[Mapping[str, Any]], day: str) -> str:
    head = [f"# Drafted by `ascender bootstrap files draft` on {day}.",
            "# Each code repo, its local clone, and the components it holds."]
    body = yaml.safe_dump({"repos": [dict(r) for r in repos]}, sort_keys=False,
                          default_flow_style=None, width=10 ** 6)
    return "\n".join(head) + "\n" + body


# --------------------------------------------------------------------------- #
# collect.yaml
# --------------------------------------------------------------------------- #


def env_names(names: Sequence[str]) -> list[str]:
    """The env names whose values may be stored. A name that looks like a
    secret is refused."""
    from ascender.collect import redact
    out: list[str] = []
    for n in names:
        n = str(n).strip()
        if not ENV_NAME.match(n):
            raise FilesError(f"--env {n!r} is not an env name")
        if n not in out:
            out.append(n)
    bad = [n for n in out if redact.is_secret_name(n)]
    if bad:
        raise FilesError(f"these names look like secrets, and their values are never stored: "
                         f"{', '.join(bad)}")
    return out


def render_collect(names: Sequence[str], day: str) -> str:
    head = [f"# Drafted by `ascender bootstrap files draft` on {day}.",
            "# The env names whose values may be stored in a snapshot. Every other value is",
            "# saved as \"set, value withheld\"."]
    body = "env_values: []\n" if not names else yaml.safe_dump(
        {"env_values": list(names)}, sort_keys=False, default_flow_style=False)
    return "\n".join(head) + "\n" + body


# --------------------------------------------------------------------------- #
# Checking with the daily run's own readers
# --------------------------------------------------------------------------- #


def check_loads(texts: Mapping[str, str]) -> None:
    """Read the files with the readers the daily run uses, in a temp folder."""
    from ascender import shape, signals
    from ascender.cases import versions
    from ascender.collect import redact
    from ascender.recorder import daily, record, summed
    with tempfile.TemporaryDirectory(prefix="ascender-files-") as tmp:
        d = Path(tmp)
        for name, text in texts.items():
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(text, encoding="utf-8")
        try:
            if "recording.yaml" in texts:
                daily.recording_start(d)
                record.epp_info_from(d)
                record.pod_traffic_from(d)
                record.endpoint_lists_from(d)
                summed.summed_from(d)
                summed.flow_control_from(d)
            if "repos.yaml" in texts:
                versions.load_repos(d)
            if "collect.yaml" in texts:
                redact.load_reviewed(d)
            if SHAPE in texts:
                shape.load_config(d)
            if WATCH_ONLY in texts:
                signals.load_turned_on(d)
                signals.load_watch_only(d)
        except yaml.YAMLError:
            raise FilesError("a drafted file is not valid YAML; nothing was written") from None
        except (KeyError, TypeError, ValueError, SystemExit, signals.SignalError) as exc:
            raise FilesError(f"a drafted file does not load ({exc}); nothing was "
                             "written") from None


# --------------------------------------------------------------------------- #
# The draft
# --------------------------------------------------------------------------- #


def _repo_line(r: Mapping[str, Any]) -> str:
    return f"{r['name']} at {r['clone']} (components {', '.join(r['components'])})"


def draft(ws: Path, *, by: str, clones: Sequence[str] = (), components: Sequence[str] = (),
          envs: Sequence[str] = (), days: Optional[int] = None, start: Optional[str] = None,
          today: Optional[date] = None, at: Optional[str] = None,
          allow_empty: bool = False, checks_off: bool = False) -> dict[str, Any]:
    """Draft each file that is not there yet, in bootstrap/files-draft/.
    Writes nothing else. `allow_empty`: repos.yaml with no clone yet (the
    fast path's default; owner, 2026-12-15). `checks_off`: no
    rules/watch-only.yaml, so all six new checks stay watch-only. Once the
    step's own three files are all there, nothing is drafted: a workspace
    set up before is asked about the checks in the inbox instead."""
    ws = Path(ws)
    if not str(by or "").strip():
        raise FilesError("say who drafts it (--by)")
    today = _today(today)
    day = today.isoformat()
    have = [n for n in FILES if (ws / n).exists()]
    if all(n in have for n in NEEDED):
        raise FilesError("recording.yaml, repos.yaml and collect.yaml are all there already; "
                         "nothing to draft. Edit one by hand to change it")
    todo = [n for n in FILES if n not in have and not (checks_off and n == WATCH_ONLY)]
    texts: dict[str, str] = {}
    lines: list[str] = []
    notes: list[str] = []
    info: dict[str, Any] = {}
    if "repos.yaml" not in todo and (clones or components):
        raise FilesError("repos.yaml is there already, so --clone and --components are not "
                         "used; edit repos.yaml by hand to change it")
    if "collect.yaml" not in todo and envs:
        raise FilesError("collect.yaml is there already, so --env is not used; edit "
                         "collect.yaml by hand to change it")
    if "recording.yaml" not in todo and (days is not None or start is not None):
        raise FilesError("recording.yaml is there already, so --days and --start are not "
                         "used; to change its start, run `ascender recording set-start DAY`")
    if "recording.yaml" in todo:
        s = start_day(ws, today=today, days=days, start=start)
        texts["recording.yaml"] = render_recording(s["start"], day)
        lines.append(f"recording.yaml: the daily run records from {s['start']}. From that "
                     "day it also asks the EPP for its build info, and records the EPP's "
                     "per-request histograms and the flow-control metrics.")
        lines.append(f"The first snapshot reads {s['days']} day(s), {s['first']} to "
                     f"{s['last']}, one after the other. The oldest day Prometheus fully "
                     f"holds is {s['oldest']}.")
        notes.extend(s["notes"])
        info["recording"] = s
    if "repos.yaml" in todo:
        repos = repo_entries(clones, components) if clones or not allow_empty else []
        texts["repos.yaml"] = render_repos(repos, day)
        lines.append("repos.yaml: " + (
            "no clone yet (repos: []); a clone can be added by hand later." if not repos
            else "; ".join(_repo_line(r) for r in repos) + "."))
        notes.extend(repo_notes(repos))
        if not repos:
            notes.append("repos.yaml names no clone yet, so the case steps that read server "
                         "or router code will say so until one is added (edit repos.yaml by "
                         "hand, or name a clone next time).")
        info["repos"] = repos
    if "collect.yaml" in todo:
        names = env_names(envs)
        texts["collect.yaml"] = render_collect(names, day)
        lines.append("collect.yaml: " + (
            f"the values of {', '.join(names)} are stored; every other env value is withheld."
            if names else "no env value is stored; each is saved as \"set, value withheld\"."))
        info["env_values"] = names
    if SHAPE in todo:
        texts[SHAPE] = render_shape(day)
        lines.append("shape.yaml: cautious default bands for the traffic shape check on every "
                     "pool (the peak request rate and the p95 prompt and answer sizes at 2x, "
                     "the tier and model mix at 15 points).")
    if WATCH_ONLY in todo:
        from ascender import signals
        texts[WATCH_ONLY] = render_watch_only(day)
        lines.append(f"{WATCH_ONLY}: the checks {', '.join(setup_on())} are on, so "
                     "they open findings from the first day. Take one out of turned_on to "
                     f"turn it off. {' and '.join(signals.SETUP_OFF)} only watch for now; add one "
                     "to turned_on to turn it on.")
        notes.append("Once a week of days is stored, one inbox item shows what each check "
                     "found and asks which to keep on.")
    elif checks_off and WATCH_ONLY not in have:
        notes.append("the six new checks stay only for watching (--checks-off); once a week "
                     "of days is stored, one inbox item asks which to turn on.")
    for n in have:
        if n == WATCH_ONLY:
            notes.append(f"{n} is there already, so it is not drafted and the checks it turns "
                         "on stay as they are; once a week of days is stored, one inbox item "
                         "asks which to turn on.")
            continue
        notes.append(f"{n} is there already, so it is not drafted; edit it by hand to change "
                     "it.")
    check_loads(texts)
    shas = {n: _sha(t.encode("utf-8")) for n, t in texts.items()}
    sha = code_of(shas)
    d = folder(ws)
    for n in FILES:                            # an older draft's file must not linger
        if n not in texts and (d / n).exists():
            (d / n).unlink()
    for n, t in texts.items():
        fileio.atomic_write_text(d / n, t)
    meta = {"schema": SCHEMA_DRAFT, "at": at or ledger.now_text(), "by": str(by).strip(),
            "today": day, "sha256": sha, "files": shas, "lines": lines, "notes": notes,
            **info}
    fileio.atomic_write_text(d / META, json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return {"folder": f"{ROOT}/{DRAFT}", "sha256": sha, "code": sha[:CODE_LEN],
            "files": list(texts), "texts": texts, "lines": lines, "notes": notes}


def _read_draft(ws: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """The draft's draft.json and its files' bytes, read once, once the
    files are the ones drafted."""
    d = folder(ws)
    mp = d / META
    if not mp.is_file():
        raise FilesError(f"no draft in {ROOT}/{DRAFT}; run `ascender bootstrap files draft`")
    bad = f"{ROOT}/{DRAFT}/{META} is not a {SCHEMA_DRAFT} file; draft again"
    try:
        meta = json.loads(mp.read_text(encoding="utf-8"))
    except ValueError:                         # not UTF-8, or not JSON
        raise FilesError(bad) from None
    if not isinstance(meta, dict) or meta.get("schema") != SCHEMA_DRAFT \
            or not isinstance(meta.get("files"), dict) \
            or not all(isinstance(v, str) for v in meta["files"].values()):
        raise FilesError(bad)
    datas: dict[str, bytes] = {}
    for n, sha in meta["files"].items():
        p = d / n
        data = p.read_bytes() if n in FILES and p.is_file() else None
        if data is None or _sha(data) != sha:
            raise FilesError(f"{ROOT}/{DRAFT}/{n} is not the file that was drafted; nothing "
                             "was written. Draft again")
        datas[n] = data
    if code_of(meta["files"]) != meta.get("sha256"):
        raise FilesError(f"{ROOT}/{DRAFT}/{META} does not match its files; draft again")
    return meta, datas


def load_draft(ws: Path) -> dict[str, Any]:
    """The draft's draft.json, once its files are the ones drafted."""
    return _read_draft(ws)[0]


def _drafted_start(data: bytes) -> date:
    """The start day in the drafted recording.yaml (the bytes the code covers)."""
    try:
        doc = yaml.safe_load(data.decode("utf-8"))
    except (ValueError, yaml.YAMLError):
        doc = None
    if not isinstance(doc, dict) or not doc.get("start"):
        raise FilesError(f"{ROOT}/{DRAFT}/recording.yaml has no start day; draft again")
    return _day(doc["start"], "the drafted start")


def waiting_code(ws: Path, missing: Sequence[str] = ()) -> Optional[str]:
    """The short code of a draft whose files are still the ones drafted and
    that drafts each file in `missing`, or None."""
    try:
        meta = load_draft(ws)
    except (FilesError, OSError, ValueError):
        return None
    if not set(missing) <= set(meta["files"]):
        return None
    return str(meta["sha256"])[:CODE_LEN]


# --------------------------------------------------------------------------- #
# The owner's yes
# --------------------------------------------------------------------------- #


def _create(path: Path, data: bytes) -> bool:
    """Write a new file; never replace one. False when it is there already."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)                 # fails when the file is there
        except FileExistsError:
            return False
        return True
    finally:
        os.unlink(tmp)


def approve(ws: Path, *, digest: Optional[str] = None, who: str = "", quote: str = "",
            today: Optional[date] = None, environ: Optional[Mapping[str, str]] = None,
            at: Optional[str] = None, bundle: Optional[Mapping[str, Any]] = None,
            draft_ws: Optional[Path] = None) -> dict[str, Any]:
    """Write each drafted file that is not there yet. Never replaces one.
    The fast path passes `bundle` (its own yes covers the write, and this
    part's sha256 is checked against it) and `draft_ws` (the folder the
    draft lives in, the fast path's stage)."""
    from ascender import cluster_change
    unattended.refuse_if_set("writing the setup files", environ)
    try:
        who = cluster_change._person(who, "writing the setup files")
    except cluster_change.ClusterChangeError as exc:
        raise FilesError(str(exc)) from None
    ws = Path(ws)
    meta, datas = _read_draft(Path(draft_ws) if draft_ws else ws)
    sha = str(meta["sha256"])
    code = sha[:CODE_LEN]
    has_code = None
    if bundle is not None:
        _bundle_ok(bundle, "files", sha)
    else:
        from ascender import owner_words
        want = str(digest or "").strip().lower()
        if len(want) < CODE_LEN or not sha.startswith(want):
            raise FilesError(f"the draft's short code is {code}, the answer names "
                             f"{want or 'none'}; show the owner the newer draft")
        has_code = owner_words.check(code, quote, FilesError)
    try:
        cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    except scope.ScopeError as exc:
        raise FilesError(f"cluster.yaml first ({exc}); nothing was written") from None
    except ValueError:                         # not UTF-8
        raise FilesError("cluster.yaml first (it is not UTF-8 text); nothing was "
                         "written") from None
    try:
        texts = {n: data.decode("utf-8") for n, data in datas.items()}
    except ValueError:
        raise FilesError(f"a file in {ROOT}/{DRAFT} is not UTF-8 text; draft again") from None
    check_loads(texts)
    written, same, left, todo = [], [], [], []
    for n in FILES:
        if n not in datas:
            continue
        target = ws / n
        if target.exists():
            (same if target.is_file() and target.read_bytes() == datas[n] else left).append(n)
        else:
            todo.append(n)
    if "recording.yaml" in todo:               # only a start about to be written is checked
        start = _drafted_start(datas["recording.yaml"])
        if start <= _today(today) - timedelta(days=1):   # a finished day is still checked
            oldest, _ = oldest_held(Path(draft_ws) if draft_ws else ws, _today(today))
            if start < oldest:
                raise FilesError(f"the draft starts on {start}, but Prometheus now fully holds "
                                 f"only from {oldest}; nothing was written. Draft again")
    for n in todo:
        if _create(ws / n, datas[n]):
            written.append(n)
        else:
            left.append(n)
    if not written:
        return {"state": "already" if not left else "nothing", "written": [], "same": same,
                "left": left, "sha256": sha}
    at = at or ledger.now_text()
    # Each write is its own event: the same yes may write again once the
    # owner takes a file away.
    detail = {"draft": f"{ROOT}/{DRAFT}", "sha256": sha, "short_code": code,
              "quote": str(quote), "by": meta.get("by"), "written": written,
              "left_alone": left, "files": {n: meta["files"][n] for n in written},
              owner_files.KEY: [owner_files.stamp(ws, ws / n, None, datas[n])
                                for n in written],
              "lines": meta.get("lines") or [],
              "notes": meta.get("notes") or []}
    if bundle is not None:
        detail["source"] = f"fast path {str(bundle.get('code'))[:CODE_LEN]}"
    else:
        detail["reply_has_code"] = has_code
    ev = ledger.make(WRITTEN, who=who, source="chat", cluster_id=cid, pool_id=ledger.CLUSTER,
                     key=["written", sha, written, at], at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "written", "written": written, "same": same, "left": left,
            "sha256": sha, "event": ev["event_id"]}


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _workspace(args: Any) -> Optional[Path]:
    from detectors.core import facts
    w = args.workspace or os.environ.get("ASCENDER_WORKSPACE") or facts.workspace_here()
    if not w:
        print("STOPPED: give --workspace (or set ASCENDER_WORKSPACE), or run it from "
              "inside the workspace folder")
        return None
    p = Path(os.path.expanduser(w))
    if not p.is_dir():
        print(f"STOPPED: workspace {p} is not a folder; make it first")
        return None
    return p


def ws_arg(ws: Path) -> str:
    """`--workspace <folder>` for a command printed for the owner to run: the
    bootstrap commands never look for the workspace by themselves."""
    return f"--workspace {shlex.quote(str(ws))}"


def _left_words(left: Sequence[str]) -> str:
    return (f"left as it is, since it was there already: {', '.join(left)}. Edit it by "
            "hand to change it")


def run(args: Any) -> int:
    ws = _workspace(args)
    if ws is None:
        return 2
    try:
        if args.files_command == "draft":
            res = draft(ws, by=args.by, clones=args.clone or [],
                        components=args.components or [], envs=args.env or [],
                        days=args.days, start=args.start, allow_empty=args.no_clones,
                        checks_off=args.checks_off)
            print(f"draft {res['folder']}/ (short code {res['code']}): "
                  f"{', '.join(res['files'])}")
            for line in res["lines"]:
                print(f"  {line}")
            for n in res["notes"]:
                print(f"  - {n}")
            for name, text in res["texts"].items():
                print()
                print(f"--- {name}")
                print(text, end="")
            print()
            print(f"nothing is written until the owner says yes (the agent "
                  f"passes {res['code']} with --digest; their reply need not hold it). Then:")
            print(f"  ascender bootstrap files approve {ws_arg(ws)} --digest {res['code']} "
                  "--who <name> "
                  "--quote \"<their words>\"")
            return 0
        res = approve(ws, digest=args.digest, who=args.who, quote=args.quote)
        if res["state"] == "already":
            print("each drafted file is there already, as drafted; nothing to do")
            return 0
        if res["state"] == "nothing":
            print("nothing was written: " + _left_words(res["left"]))
            return 1
        print(f"written: {', '.join(res['written'])} (event {res['event']})")
        if res["left"]:
            print(_left_words(res["left"]))
        from ascender import owner_words
        print(owner_words.WARNING)
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (FilesError, ledger.EventError, scope.ScopeError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    except ValueError as exc:                  # a file that is not UTF-8, or the like
        print(f"STOPPED: {exc}")
        return 1


def add_parser(sub: Any) -> None:
    p = sub.add_parser("files", help="setup step D: draft recording.yaml, repos.yaml, "
                                     "collect.yaml, shape.yaml and rules/watch-only.yaml, then "
                                     "write them on the owner's yes")
    fsub = p.add_subparsers(dest="files_command", required=True)
    c = fsub.add_parser("draft", help="draft each file not there yet, in "
                                      f"{ROOT}/{DRAFT}/ (writes nothing else)")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    c.add_argument("--by", required=True, help="who drafts it")
    c.add_argument("--clone", action="append", metavar="NAME=PATH",
                   help="a code repo's local clone, such as vllm=~/git/vllm; repeat")
    c.add_argument("--no-clones", action="store_true",
                   help="draft repos.yaml with no clone yet (repos: []; add one by hand later)")
    c.add_argument("--components", action="append", metavar="NAME=A,B",
                   help="the components a repo holds, for a name Ascender does not know")
    c.add_argument("--env", action="append", metavar="NAME",
                   help="an env name whose value may be stored; repeat (default: none)")
    c.add_argument("--days", type=cli_args.at_least(1), default=None,
                   help=f"how many finished days back the recording starts (default "
                        f"{DEFAULT_DAYS}; never before the oldest day Prometheus holds)")
    c.add_argument("--start", default=None, metavar="DAY|first",
                   help="the first day to record, in place of --days; `first` starts at the "
                        "first finished day (a new cluster)")
    c.add_argument("--checks-off", action="store_true",
                   help=f"draft no {WATCH_ONLY}: the six new checks stay only for watching")
    c.set_defaults(func=run)
    c = fsub.add_parser("approve", help="the owner's yes: write each drafted file not there "
                                        "yet (never replaces one)")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    c.add_argument("--digest", required=True, help="the draft's short code (12+ characters)")
    c.add_argument("--who", required=True, help="the owner's name")
    c.add_argument("--quote", required=True, help="the owner's reply, word for word, with the "
                                                  "short code")
    c.set_defaults(func=run)
