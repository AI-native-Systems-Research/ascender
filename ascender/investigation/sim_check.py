#!/usr/bin/env python3
"""Can the simulator (BLIS) model this setting? BLIS's own answer.

    python -m ascender.investigation.sim_check [--facts FILE] [--value V]
        [--twin DIR --binary PATH] [--json] [--] SETTING

The answer is exactly one of four, on the first line of output:

  yes              a vLLM setting `blis fields` lists as modelled (with
                   where to write it), a server count (the instance run
                   flags), or a router setting when `blis run --check`
                   accepts the pool twin's router config
  no               a vLLM setting `blis fields` lists as not_modelled (with
                   its BLIS issue), or a router config `blis run --check`
                   refuses (with BLIS's own message)
  no effect        a vLLM setting BLIS proves can't change the result
                   (proven_inert): the lead can be ruled out with BLIS's
                   proof as the reason. For the exits it is like "no".
  not established  anything else: BLIS's field list is missing or from
                   another binary, BLIS thinks the setting has no effect but
                   has not proven it (inert_unproven), a KV offload setting
                   (see below), a router setting with no pool twin yet, or a
                   name that is none of these

A name nothing matches is "not established", never "no".

**What it reads.** BLIS's field list, saved by `ascender sim facts` next to
the lock (blis-facts.json, ascender/sim/facts.py), read through facts.load:
a file from another binary is refused. That file is made once per machine
and is not in git, so it may be missing; then every answer is "not
established", with the reason, and nothing is guessed. --facts (or
$ASCENDER_BLIS_FACTS) names another file, still refused unless it came from
the pinned binary.

**A vLLM setting** is given as a flag (`--max-num-batched-tokens`, also
`--flag=value`) or a field name (`max_num_batched_tokens`, an env name, a
dotted name such as `kv_transfer_config.kv_connector`). Case doesn't
matter. A value given with it (`--value`, or `--flag=value`) that is outside
the values BLIS was tested on still says yes, with a warning that the
answer carries into the draft.

**KV offload.** BLIS v0.26.0 models KV offload from the scenario's
Deployment offload block, not from vLLM's own fields, so `blis fields` lists
vLLM's kv_offloading_* and kv_connector* fields as not_modelled. Those
answer "not established", not "no": how a study writes that block waits
for the owner (open question 5 on issue #209).

**A server count** (`--num-instances`, `--prefill-instances`,
`--decode-instances`, "decode servers", "replicas", ...) is yes: the
instance run flags set it.

**A router setting** is any path in the EPP's EndpointPickerConfig
(`flowControl.priorityBands[0].maxRequests`, a plugin parameter such as
`prefix-cache-scorer.matchLengthWeight`, or anything after `epp:`). BLIS
runs the router's own code, so there is no list of router settings: the
answer is `blis run --check` on the pool's twin (--twin, with the pinned
binary). The twin is built in a later step (issue #209, phase 3); until a
twin is given, the answer is "not established".

Reads no network. Runs no process, except `blis run --check` for a router
setting with a twin.

Exit codes: 0 answered (whatever the answer); 2 bad usage.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

sys.dont_write_bytecode = True   # an installed skill must not leave __pycache__ behind

YES, NO, NO_EFFECT, NOT_ESTABLISHED = "yes", "no", "no effect", "not established"
ANSWERS = (YES, NO, NO_EFFECT, NOT_ESTABLISHED)
FACTS_ENV = "ASCENDER_BLIS_FACTS"
#: `blis fields` status -> the answer.
STATUS_ANSWER = {"modelled": YES, "not_modelled": NO, "proven_inert": NO_EFFECT,
                 "inert_unproven": NOT_ESTABLISHED}
#: The instance run flags, by the pool's role (BLIS's `blis run --help` at
#: the pinned release).
INSTANCE_FLAGS = {None: "--num-instances", "prefill": "--prefill-instances",
                  "decode": "--decode-instances"}
#: The pool twin's files (issue #209, phase 3).
TWIN_SCENARIO, TWIN_FLAGS = "scenario.yaml", "flags.json"
TWIN_LATER = "the pool twin is built in a later step"
OFFLOAD_WHY = (
    "BLIS models KV offload from the scenario's Deployment offload block (tiers, "
    "connector, spec, eviction_policy, connector_options), not from vLLM's own "
    "kv_offloading_* and kv_connector* fields. Whether a study writes that block, and how "
    "the servers' settings map onto it, waits for the owner (open question 5 on issue #209)")

_COUNT = re.compile(r"^(?:num |number of )?(?:(prefill|decode) )?"
                    r"(?:instances?|servers?|replicas?|pods?)(?: count)?$")
_ROUTER_PREFIX = re.compile(r"^(?:epp|router)\s*[:.]\s*", re.I)
_CAMEL_OR_INDEX = re.compile(r"[a-z][A-Z]|\[\d+\]")


def norm(text: str) -> str:
    """Case, outer quotes/backticks and runs of spaces don't matter."""
    return " ".join(str(text).strip().strip("`'\"").split()).lower()


# --------------------------------------------------------------------------- #
# BLIS's field list
# --------------------------------------------------------------------------- #


def facts_file(environ: Optional[Mapping[str, str]] = None,
               given: Optional[str] = None) -> Optional[Path]:
    """The facts file named by --facts or $ASCENDER_BLIS_FACTS; None = the
    default next to the lock."""
    env = os.environ if environ is None else environ
    p = given or env.get(FACTS_ENV) or None
    return Path(p).expanduser() if p else None


def load_facts(path: Optional[Path] = None) -> tuple[Optional[dict], Optional[str]]:
    """(the facts, None), or (None, why they can't be used). Never raises
    for a missing or stale file: the answer is then "not established"."""
    from ascender.investigation import upstreams as U
    from ascender.sim import facts as F
    try:
        return F.load(path), None
    except F.FactsError as e:
        return None, str(e)
    except (U.UpstreamError, KeyError) as e:
        return None, f"the lock's BLIS entry can't be read: {e}"


def _split(text: str) -> tuple[str, Optional[str]]:
    """A setting and the value given with it (`--flag=value`)."""
    t = str(text).strip().strip("`'\"").strip()
    if "=" in t and " " not in t:
        name, _, value = t.partition("=")
        return name, value
    return t, None


def _key(name: str) -> str:
    return name.strip().lstrip("-").replace("-", "_").lower()


def find_field(name: str, facts: Mapping[str, Any]) -> Optional[dict]:
    """The `blis fields` entry for a vLLM flag or field name."""
    idx = {str(f.get("name", "")).lower(): f for f in facts.get("fields") or []
           if isinstance(f, Mapping)}
    key = _key(name)
    f = idx.get(key)
    if f is None and key.startswith("no_"):     # --no-enable-prefix-caching
        f = idx.get(key[3:])
    return dict(f) if f is not None else None


def is_kv_offload(name: str) -> bool:
    """vLLM's own KV offload fields: kv_offloading_*, and kv_connector*
    (also under kv_transfer_config.)."""
    n = name.lower()
    return n.startswith("kv_offloading") or n.rsplit(".", 1)[-1].startswith("kv_connector")


def _evidence_words(ev: Any) -> str:
    if not isinstance(ev, Mapping) or not ev:
        return "no evidence given"
    if ev.get("issue"):
        return f"BLIS issue {ev['issue']}"
    if ev.get("proof"):
        return f"BLIS's proof {ev['proof']}"
    if ev.get("traces"):
        t = [str(x) for x in ev["traces"]]
        more = f" and {len(t) - 3} more" if len(t) > 3 else ""
        return "BLIS's traces " + ", ".join(t[:3]) + more
    if ev.get("note"):
        return f"BLIS's note: {ev['note']}"
    return json.dumps(dict(ev), sort_keys=True)


def where_words(w: Any) -> str:
    """Where BLIS takes the setting (its `write_as`), in plain words."""
    if not isinstance(w, Mapping):
        return "a place BLIS does not name"
    where, path, src = w.get("in"), w.get("path"), w.get("from")
    if where == "engine":
        return f"the scenario's engine: block, as {path}"
    if where == "engine.env":
        return f"the engine's environment, as {path}"
    if where == "flag":
        return f"the run flag {path}"
    if where == "derived" or (where is None and src):
        return f"no place of its own: BLIS works it out from {src}"
    if where == "none":
        return "no place: BLIS takes no value for it"
    return f"{where}, as {path or src}"


def _class_words(i: int, th: list) -> str:
    lo = th[i - 1]["value"] if i > 0 else None
    hi = th[i]["value"] if i < len(th) else None
    if lo is None and hi is None:
        return "any value"
    if lo is None:
        return f"below {hi:g}"
    if hi is None:
        return f"{lo:g} and up"
    return f"{lo:g} to {hi:g}"


def _thresholds(vc: Mapping[str, Any]) -> list:
    return [t for t in vc.get("thresholds") or [] if isinstance(t, Mapping)
            and isinstance(t.get("value"), (int, float))]


def tested_words(vc: Any) -> Optional[str]:
    """The values BLIS was tested on, in plain words, or None."""
    if not isinstance(vc, Mapping):
        return None
    if vc.get("type") in ("enumerated", "boolean") and vc.get("covered"):
        return ", ".join(str(x) for x in vc["covered"])
    th, cov = _thresholds(vc), vc.get("covered_classes")
    if vc.get("type") == "numeric" and isinstance(cov, list) and cov:
        return "; ".join(_class_words(i, th) for i in cov
                         if isinstance(i, int) and 0 <= i <= len(th))
    return None


def outside_tested(value: Any, vc: Any) -> Optional[str]:
    """Why `value` is outside the values BLIS was tested on, or None.
    A numeric field's classes are the ranges between the values BLIS
    compares it with (`thresholds`); `closed` says which side takes the
    value equal to one (inference-sim substrate/contracts/spec/fields/
    classes.go)."""
    if value is None or not isinstance(vc, Mapping):
        return None
    words = tested_words(vc)
    if vc.get("type") in ("enumerated", "boolean"):
        cov = [str(x).lower() for x in vc.get("covered") or []]
        if cov and str(value).strip().lower() not in cov:
            return f"{value} is not a value BLIS was tested on ({words})"
        return None
    if vc.get("type") != "numeric":
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return f"{value} is not a number, and BLIS was tested on numbers ({words})"
    th = _thresholds(vc)
    cls = sum(1 for t in th if v > t["value"] or (v == t["value"]
                                                 and t.get("closed") == "above"))
    cov = vc.get("covered_classes")
    if isinstance(cov, list) and cov and cls not in cov:
        return (f"{value} is in the range {_class_words(cls, th)}, and BLIS was tested on "
                f"{words} only")
    return None


# --------------------------------------------------------------------------- #
# Server counts and router settings
# --------------------------------------------------------------------------- #


def server_count(name: str) -> Optional[str]:
    """The instance flag for a server count, or None."""
    words = " ".join(name.strip().lstrip("-").replace("-", " ").replace("_", " ")
                     .lower().split())
    m = _COUNT.match(words)
    return INSTANCE_FLAGS[m.group(1)] if m else None


def _router_names(facts: Mapping[str, Any]) -> tuple[set, set]:
    """The plugin types and knob ids BLIS's router index names."""
    plugins, knobs = set(), set()
    idx = (facts.get("router_configs") or {}).get("index") or {}
    for p in idx.get("policies") or []:
        if not isinstance(p, Mapping):
            continue
        for k in p.get("knobs") or []:
            if isinstance(k, Mapping):
                if k.get("plugin"):
                    plugins.add(str(k["plugin"]))
                if k.get("id"):
                    knobs.add(str(k["id"]))
    return plugins, knobs


def router_path(name: str, facts: Mapping[str, Any]) -> Optional[str]:
    """The EndpointPickerConfig path a router setting names, or None: a
    name after `epp:` (or `router:`), a path with a camelCase part or an
    index (vLLM's names are snake_case), or a plugin's parameter or knob
    that BLIS's router index names."""
    t = name.strip()
    m = _ROUTER_PREFIX.match(t)
    if m:
        return t[m.end():].strip() or None
    if not t or " " in t:
        return None
    if _CAMEL_OR_INDEX.search(t):
        return t
    plugins, knobs = _router_names(facts)
    if t in knobs or ("." in t and t.split(".", 1)[0] in plugins):
        return t
    return None


def _twin_flags(twin: Path) -> dict:
    p = twin / TWIN_FLAGS
    if not p.is_file():
        return {}
    doc = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(doc, Mapping) and isinstance(doc.get("flags"), Mapping):
        doc = doc["flags"]
    if not isinstance(doc, Mapping):
        raise ValueError(f"{p} is not a mapping of run flags")
    return dict(doc)


def _router_answer(out: dict, path: str, twin: Optional[Path],
                   binary: Optional[Path]) -> dict:
    out.update(kind="router", path=path)
    if twin is None:
        out["why"] = (f"{path} is a router setting: BLIS runs the router's own code, and "
                      "`blis run --check` on this pool's twin says whether it takes it, but "
                      f"{TWIN_LATER}")
        return out
    twin = Path(twin)
    if not (twin / TWIN_SCENARIO).is_file():
        out["why"] = f"{path} is a router setting, but {twin} holds no {TWIN_SCENARIO}"
        return out
    if binary is None:
        out["why"] = (f"{path} is a router setting, but Ascender can't find the pinned BLIS "
                      "binary (blis_apparatus_root in the machine config) to check the twin")
        return out
    from ascender.sim import facts as F, runcheck
    try:
        res = runcheck.run_check(Path(binary), twin, TWIN_SCENARIO, flags=_twin_flags(twin))
    except (F.FactsError, OSError, ValueError) as e:
        out["why"] = f"{path} is a router setting, but the twin's check did not run: {e}"
        return out
    out["check"] = res
    out["warnings"] += res["warnings"]
    msg = "; ".join(res["refusals"]) or "no message"
    if res["valid"]:
        out["answer"] = YES
        out["why"] = (f"{path} is a router setting: BLIS runs the router's own code, and "
                      "`blis run --check` accepts this pool's twin with its router config")
    elif res["exit"] == 1:
        out["answer"] = NO
        out["why"] = f"`blis run --check` refuses this pool's twin: {msg}"
    else:
        out["why"] = (f"`blis run --check` could not run on this pool's twin (exit "
                      f"{res['exit']}): {msg}")
    return out


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #


def _field_answer(out: dict, f: Mapping[str, Any], value: Any) -> dict:
    st, fname = f.get("status"), f.get("name")
    out.update(kind="vllm", field=fname, status=st, write_as=f.get("write_as"),
               evidence=f.get("evidence"), tested=f.get("value_classes"))
    ev = _evidence_words(f.get("evidence"))
    if st == "not_modelled" and is_kv_offload(str(fname)):
        out["why"] = f"`blis fields` lists {fname} as not_modelled ({ev}). {OFFLOAD_WHY}"
        return out
    if st not in STATUS_ANSWER:
        out["why"] = f"`blis fields` gives {fname} a status Ascender does not know: {st!r}"
        return out
    out["answer"] = STATUS_ANSWER[st]
    if st == "modelled":
        tested = tested_words(f.get("value_classes"))
        out["why"] = (f"BLIS models {fname}: write it in {where_words(f.get('write_as'))}"
                      + (f"; tested on {tested}" if tested else "") + f" ({ev})")
        warn = outside_tested(value, f.get("value_classes"))
        if warn:
            out["warnings"].append(f"{warn}, so BLIS's answer for it is less sure")
    elif st == "not_modelled":
        out["why"] = f"BLIS does not model {fname} ({ev})"
    elif st == "proven_inert":
        out["why"] = (f"BLIS proves {fname} can't change the result ({ev}), so a lead about "
                      "it can be ruled out with that proof")
    else:
        out["why"] = f"BLIS thinks {fname} has no effect, but has not proven it ({ev})"
    return out


def check(setting: str, facts: Optional[Mapping[str, Any]] = None, *,
          facts_problem: Optional[str] = None, value: Any = None,
          twin: Optional[Path] = None, binary: Optional[Path] = None) -> dict:
    """The answer for one setting, with the reason and what it came from.
    `facts` is BLIS's field list (load_facts); None gives "not established"
    with `facts_problem` as the reason."""
    name, given = _split(setting)
    value = value if value is not None else given
    out: dict[str, Any] = {"setting": setting, "answer": NOT_ESTABLISHED, "why": "",
                           "kind": None, "warnings": [], "facts": None}
    if value is not None:
        out["value"] = value
    if facts is None:
        out["why"] = ("BLIS's own field list can't be used, so nothing is guessed: "
                      f"{facts_problem or 'none was given'}. Run `ascender sim facts` once "
                      "on this machine (doctor says whether it is there)")
        return out
    out["facts"] = {"ref": facts.get("ref"), "binary_sha256": facts.get("binary_sha256")}
    f = find_field(name, facts)
    if f is not None:
        return _field_answer(out, f, value)
    flag = server_count(name)
    if flag:
        out.update(kind="server-count", answer=YES, flag=flag,
                   why=f"a server count: BLIS sets it with the run flag {flag}")
        return out
    path = router_path(name, facts)
    if path:
        return _router_answer(out, path, twin, binary)
    out["why"] = (f"`blis fields` has no vLLM setting named {name}, and it is not a server "
                  "count or a router setting path")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Can the simulator model this setting? Answers yes, no, no effect or "
                    "not established, from BLIS's own field list (`ascender sim facts`).")
    ap.add_argument("setting", help="a vLLM flag or field name, a server count, or a router "
                                    "setting path")
    ap.add_argument("--facts", default=None,
                    help=f"BLIS's field list to read; default ${FACTS_ENV}, else the one "
                         "`ascender sim facts` saved next to the lock")
    ap.add_argument("--value", default=None, help="the value the change would set: a value "
                    "outside the ones BLIS was tested on adds a warning")
    ap.add_argument("--twin", default=None, help="the pool twin's folder, for a router "
                    "setting (built in a later step)")
    ap.add_argument("--binary", default=None, help="the pinned BLIS binary, for --twin")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = ap.parse_args(argv)
    if not args.setting.strip():
        print("sim_check: the setting is empty", file=sys.stderr)
        return 2
    facts, problem = load_facts(facts_file(given=args.facts))
    res = check(args.setting, facts, facts_problem=problem, value=args.value,
                twin=Path(args.twin) if args.twin else None,
                binary=Path(args.binary) if args.binary else None)
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0
    print(res["answer"])
    print(f"  why: {res['why']}")
    for w in res["warnings"]:
        print(f"  warning: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
