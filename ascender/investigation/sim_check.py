#!/usr/bin/env python3
"""Can the simulator (BLIS) model this setting? Offline; reads two files.

    sim_check.py [--map FILE] [--json] SETTING

The answer is exactly one of three words, on the first line of output:

  yes              the setting map names it, with BLIS knobs the runtime
                   accepts (references/upstreams/blis.json representable_knobs)
  no               the runtime's refused list matches the text
                   (blis.json not_representable), or the map names it as "no"
  not established  anything else: the setting is in no entry, the map says
                   "not established", or the map says "yes" but a knob it
                   names is not in the runtime's representable set

An unknown setting is "not established", never "no".

The setting map is the owner's list that links serving setting names (vLLM
flags, EPP parameters) to BLIS's names. Its format is in
references/method-plan.md ("Can the simulator model this setting?"). The
default map is references/upstreams/blis-settings.json: generic names only,
accepted by the owner, and refused when an upstream it cites has a new lock
(upstreams.settings_map). --map (or $INVESTIGATION_SIM_MAP) uses another map
instead. A map whose status is not "accepted" still answers, and says it is
not accepted yet.

Order of the checks:
  1. the refused list. The runtime refuses any nous-blis request whose text
     mentions one of these, so no map entry can overrule it.
  2. the map: the text equals one of an entry's names (case and spacing
     ignored).
  3. otherwise not established.

Stdlib only, except PyYAML for a .yaml/.yml map. Reads no network.

Exit codes: 0 answered (whatever the answer); 2 bad usage, or a map that is
missing, unreadable, malformed or (the default) stale against the lock
(nothing is guessed from a bad map).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True   # an installed skill must not leave __pycache__ behind
from ascender.investigation import upstreams as U  # noqa: E402

YES, NO, NOT_ESTABLISHED = "yes", "no", "not established"
ANSWERS = (YES, NO, NOT_ESTABLISHED)
MAP_SCHEMA = "sim-setting-map/1"
MAP_STATUSES = ("draft", "accepted")
MAP_ENV = "INVESTIGATION_SIM_MAP"

# The runtime's own lists, compiled the way the Nous adapter compiles them.
REFUSED = tuple((re.compile(k["pattern"], re.I), k["label"])
                for k in U.fact("blis", "not_representable"))
REPRESENTABLE = tuple(re.compile(r"\A(?:" + k["pattern"] + r")\Z")
                      for k in U.fact("blis", "representable_knobs"))


class MapError(Exception):
    pass


def norm(text: str) -> str:
    """Case, outer quotes/backticks and runs of spaces don't matter."""
    return " ".join(str(text).strip().strip("`'\"").split()).lower()


def load_map(path: Path) -> dict:
    """Read and check a setting map. Raises MapError on anything wrong."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as e:
        raise MapError(f"cannot read the setting map {path}: {e}") from e
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as e:
            raise MapError(f"{path} is YAML and PyYAML is not installed "
                           "(pip install pyyaml), or give a .json map") from e
        try:
            doc = yaml.safe_load(raw)
        except yaml.YAMLError as e:
            raise MapError(f"{path}: not valid YAML: {e}") from e
    else:
        try:
            doc = json.loads(raw)
        except ValueError as e:
            raise MapError(f"{path}: not valid JSON: {e}") from e
    check_map(doc, str(path))
    return doc


def load_default() -> dict:
    """The default map, references/upstreams/blis-settings.json. Raises
    U.UpstreamError when it is stale against the lock, MapError when bad."""
    doc = U.settings_map()
    check_map(doc, U.SETTINGS_MAP.name)
    return doc


def check_map(doc, where: str = "the setting map") -> None:
    if not isinstance(doc, dict):
        raise MapError(f"{where}: not a mapping")
    if doc.get("schema") != MAP_SCHEMA:
        raise MapError(f"{where}: schema is {doc.get('schema')!r}, want {MAP_SCHEMA!r}")
    if doc.get("status") not in MAP_STATUSES:
        raise MapError(f"{where}: status must be one of {list(MAP_STATUSES)}, "
                       f"got {doc.get('status')!r}")
    entries = doc.get("entries")
    if not isinstance(entries, list):
        raise MapError(f"{where}: entries must be a list")
    seen: dict[str, tuple[str, str]] = {}
    ids = set()
    for i, e in enumerate(entries):
        at = f"{where}: entries[{i}]"
        if not isinstance(e, dict):
            raise MapError(f"{at}: not a mapping")
        eid = e.get("id")
        if not isinstance(eid, str) or not eid.strip():
            raise MapError(f"{at}: id is required")
        if eid in ids:
            raise MapError(f"{at}: id {eid!r} is used twice")
        ids.add(eid)
        if e.get("answer") not in ANSWERS:
            raise MapError(f"{at} ({eid}): answer must be one of {list(ANSWERS)}, "
                           f"got {e.get('answer')!r}")
        names = list(e.get("names") or []) + list(e.get("names_cluster_local") or [])
        if not names or not all(isinstance(n, str) and n.strip() for n in names):
            raise MapError(f"{at} ({eid}): names must be a non-empty list of strings")
        for n in names:
            key = norm(n)
            if key in seen and seen[key][1] != e["answer"]:
                raise MapError(f"{at} ({eid}): name {n!r} is also in {seen[key][0]!r} "
                               "with a different answer")
            seen.setdefault(key, (eid, e["answer"]))
        blis = e.get("blis") or []
        if not isinstance(blis, list) or not all(isinstance(b, dict) for b in blis):
            raise MapError(f"{at} ({eid}): blis must be a list of mappings")


def knobs_of(entry: dict) -> list[str]:
    return [b["knob"] for b in entry.get("blis") or [] if isinstance(b.get("knob"), str)]


def find_entry(setting: str, doc: dict):
    key = norm(setting)
    for e in doc.get("entries") or []:
        names = list(e.get("names") or []) + list(e.get("names_cluster_local") or [])
        if key in (norm(n) for n in names):
            return e
    return None


def check(setting: str, doc: dict | None = None, map_path: str | None = None) -> dict:
    """The answer for one setting, with the reason and what it came from."""
    out = {"setting": setting, "answer": NOT_ESTABLISHED, "why": "", "entry": None,
           "refused_by_runtime": [], "map": None}
    if doc is not None:
        out["map"] = {"path": map_path, "status": doc.get("status"),
                      "accepted": doc.get("status") == "accepted"}
    hits = [label for rx, label in REFUSED if rx.search(setting)]
    if hits:
        out["answer"] = NO
        out["refused_by_runtime"] = hits
        out["why"] = ("the runtime refuses any nous-blis request that mentions "
                      + ", ".join(hits) + " (references/upstreams/blis.json "
                      "not_representable)")
        return out
    if doc is None:
        out["why"] = ("no setting map was given, and the runtime's refused list does "
                      "not name it; only a map can say yes")
        return out
    e = find_entry(setting, doc)
    if e is None:
        out["why"] = "the setting map has no entry for it"
        return out
    out["entry"] = e["id"]
    if e["answer"] == YES:
        knobs = knobs_of(e)
        bad = [k for k in knobs if not any(rx.fullmatch(k) for rx in REPRESENTABLE)]
        if not knobs:
            out["why"] = (f"the map says yes ({e['id']}) but names no BLIS knob, so the "
                          "runtime could not accept a request for it")
            return out
        if bad:
            out["why"] = (f"the map says yes ({e['id']}) but {', '.join(bad)} is not in the "
                          "runtime's representable set (references/upstreams/blis.json "
                          "representable_knobs)")
            return out
        out["answer"] = YES
        out["knobs"] = knobs
        out["why"] = f"the map says yes ({e['id']}); BLIS knob(s): {', '.join(knobs)}"
        return out
    out["answer"] = e["answer"]
    out["why"] = f"the map says {e['answer']} ({e['id']})"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Can the simulator model this setting? Answers yes, no or "
                    "not established. Offline.")
    ap.add_argument("setting", help="a setting name, as vLLM, the EPP or BLIS spells it")
    ap.add_argument("--map", default=None,
                    help=f"a setting map (.json, .yaml or .yml) to use instead of the "
                         f"default; default ${MAP_ENV}, else "
                         "references/upstreams/blis-settings.json")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = ap.parse_args(argv)
    if not args.setting.strip():
        print("sim_check: the setting is empty", file=sys.stderr)
        return 2
    map_path = args.map or os.environ.get(MAP_ENV) or None
    try:
        if map_path:
            doc = load_map(Path(map_path).expanduser())
        else:
            doc, map_path = load_default(), str(U.SETTINGS_MAP)
    except (MapError, U.UpstreamError) as e:
        print(f"sim_check: {e}", file=sys.stderr)
        return 2
    res = check(args.setting, doc, map_path)
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0
    print(res["answer"])
    print(f"  why: {res['why']}")
    if res["map"] and not res["map"]["accepted"]:
        print(f"  note: the setting map is {res['map']['status']!r}, not yet accepted "
              "by its owner")
    return 0


if __name__ == "__main__":
    sys.exit(main())
