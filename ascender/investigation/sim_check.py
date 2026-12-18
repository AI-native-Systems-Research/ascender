#!/usr/bin/env python3
"""Can the simulator (BLIS) model this setting? BLIS's own answer.

    python -m ascender.investigation.sim_check [--facts FILE] [--value V]
        [--twin DIR --binary PATH] [--json] [--] SETTING

The answer is exactly one of four, on the first line of output:

  yes              a vLLM setting `blis fields` lists as modelled (with
                   where to write it), a server count (the instance run
                   flags; also one server fewer or more), load xk, or a
                   router setting when `blis run --check` accepts the pool
                   twin with the change written into its router config
  no               a vLLM setting `blis fields` lists as not_modelled (with
                   its BLIS issue), or a router change `blis run --check`
                   refuses while it accepts the twin as it is (with BLIS's
                   own message)
  no effect        a vLLM setting BLIS proves can't change the result
                   (proven_inert): the lead can be ruled out with BLIS's
                   proof as the reason. For the exits it is like "no".
  not established  anything else: BLIS thinks the setting has no effect but
                   has not proven it (inert_unproven), a KV offload setting
                   (see below), a router setting that can't be checked yet
                   (no pool twin, no value, a path the twin's router config
                   does not have), or a name that is none of these

A name nothing matches is "not established", never "no".

**What it reads.** BLIS's field list, saved by `ascender sim facts` next to
the lock (blis-facts.json, ascender/sim/facts.py), read through facts.load:
a file from another binary is refused. That file is made once per machine
and is not in git, so it may be missing. Then there is no answer at all,
not "not established": the reason says to run `ascender sim facts`, and
the command exits 1 (NoFacts). A setup gap is never taken for BLIS's
answer. --facts (or $ASCENDER_BLIS_FACTS) names another file, still
refused unless it came from the pinned binary.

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

**Capacity questions** (#209, phase 7) are not vLLM fields:

  load xk          "load", "load xk", "load ×k", "traffic load": every
                   window of the twin's traffic carries k times its
                   requests (the sizes kept). Yes: the answer does not
                   depend on what the twin holds. The run needs the
                   finding's pool twin and its traffic, as every run does;
                   move-on builds them before the launch, and the run's
                   checks refuse to start without them. A k given (--value)
                   must be a number above 0, else not established. With no
                   k, the run tries DEFAULT_LOADS (1.2, 1.5 and 2), each
                   with BLIS's settle detector, as one run.
  one server fewer "one server fewer", "one decode server more", "one fewer
  or more         prefill server", ...: the instance run flags, one up or
                   down. Yes. In a pool with prefill and decode servers, the
                   name (or the run's role) says which side. The run covers
                   one 5-minute window: the day's busiest, with its warm-up
                   (the busiest of the problem's windows when the saved day
                   can't be read whole, and the answer says so).

The plan's row and the run's change are matched by setting_key (each way
of writing a setting gives one key) and covers: a server step whose row
names no side covers either side, as a vLLM setting's row covers each
role.

**A router setting** is any path in the EPP's EndpointPickerConfig
(`flowControl.priorityBands[0].maxRequests`), a plugin's parameter
(`prefix-cache-scorer.matchLengthWeight`, the plugin named by its name or
type), a scorer's weight (`weight.prefix-cache-scorer`, in every scheduling
profile that uses it), or anything after `epp:`. BLIS runs the router's own
code, so there is no list of router settings: the answer is `blis run
--check` on the pool's twin (--twin, with the pinned binary), with the
change written in. The twin's scenario names its router config file
(`router: {endpoint_picker_config: FILE}`, a file in the twin's folder).
The path must be there already; only a plugin parameter BLIS's router index
names may be new. First the twin as it is is checked: when BLIS refuses
it, the change can't be checked (not established). Then a copy of the twin,
in a temporary folder, with the value written at the path: yes when BLIS
accepts it, no when it refuses it. The twin itself is never changed. After
the owner moved the BLIS pin, there is no answer for a router setting
until `ascender sim recheck` has run and the owner said yes to it
(ascender/sim/recheck.py): the check would run the new binary (Held, exit
1), so it is not "not established" either.
`ascender sim twin --case ID --day D` builds the twin in the finding's
study folder (ascender/sim/twin.py), and the exits pass it here when it is
there; until a twin is given, the answer is "not established".

Reads no network. Runs no process, except `blis run --check` (twice) for a
router setting with a twin.

Exit codes: 0 answered (whatever the answer); 1 no answer, because BLIS's
field list can't be used, or BLIS may not run yet (Held); 2 bad usage.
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
from ascender.investigation import upstreams as U  # noqa: E402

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
#: The loads a "load xk" run tries when the plan names no k (#209, phase 7):
#: today's traffic times each of these.
DEFAULT_LOADS = (1.2, 1.5, 2)
#: The pool twin's files (ascender/sim/twin.py). The scenario names its
#: router config file itself (`router: {endpoint_picker_config: FILE}`).
TWIN_SCENARIO, TWIN_FLAGS = "scenario.yaml", "flags.json"
ROUTER_FILE_KEY = "endpoint_picker_config"
NO_TWIN = ("no pool twin was given: `ascender sim twin --case ID --day D` builds one in the "
           "finding's study folder, for the finding's problem day (its baseline snapshot), "
           "from the saved config and `blis run --check` only, and `ascender move-on` names "
           "that step before the simulator exit; then ask again")
OFFLOAD_WHY = (
    "BLIS models KV offload from the scenario's Deployment offload block (tiers, "
    "connector, spec, eviction_policy, connector_options), not from vLLM's own "
    "kv_offloading_* and kv_connector* fields. Whether a study writes that block, and how "
    "the servers' settings map onto it, waits for the owner (open question 5 on issue #209)")

_COUNT = re.compile(r"^(?:num |number of )?(?:(prefill|decode) )?"
                    r"(?:instances?|servers?|replicas?|pods?)(?: count)?$")
_LOAD = re.compile(r"^(?:traffic |request )?load(?: ?[x×*] ?k)?$")
_STEP = re.compile(r"^one (?:(more|fewer|less) (?:(prefill|decode) )?"
                   r"(?:servers?|replicas?|pods?|instances?)"
                   r"|(?:(prefill|decode) )?(?:servers?|replicas?|pods?|instances?) "
                   r"(more|fewer|less))$")
_ROUTER_PREFIX = re.compile(r"^(?:epp|router)\s*[:.]\s*", re.I)
_CAMEL_OR_INDEX = re.compile(r"[a-z][A-Z]|\[\d+\]")
_SEGMENT = re.compile(r"^([^\[\]]+)((?:\[\d+\])*)$")


class Held(Exception):
    """BLIS may not run yet: the owner moved the BLIS pin and has not said
    yes to the recheck (ascender/sim/recheck.py). No answer, never "not
    established"."""


def held_by_move(twin: Path, ws: Optional[Path] = None) -> Optional[str]:
    """Why BLIS may not run on this twin yet (the workspace's recheck gate),
    or None. The workspace is `ws`, else the nearest folder above the twin
    that holds a cluster.yaml (none found: None)."""
    if ws is None:
        ws = next((p for p in Path(twin).resolve().parents
                   if (p / "cluster.yaml").is_file()), None)
    if ws is None:
        return None
    from ascender.sim import recheck as RC
    g = RC.gate(Path(ws))
    return None if g["state"] == "ok" else g["why"]


class NoFacts(Exception):
    """BLIS's field list can't be used, so there is no answer: a setup gap
    (`ascender sim facts` not run on this machine, or a file from another
    binary), never BLIS's own answer."""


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
    for a missing or stale file: check() then raises NoFacts, with why."""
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


def capacity(name: str) -> Optional[dict[str, Any]]:
    """A capacity question (#209, phase 7), or None: {"kind": "load"}, or
    {"kind": "server-step", "step": +1 | -1, "role": None | "prefill" |
    "decode"}."""
    words = " ".join(str(name).strip().strip("`'\"").replace("-", " ").replace("_", " ")
                     .lower().split())
    if _LOAD.match(words):
        return {"kind": "load"}
    m = _STEP.match(words)
    if m:
        way, role = m.group(1) or m.group(4), m.group(2) or m.group(3)
        return {"kind": "server-step", "step": 1 if way == "more" else -1, "role": role}
    return None


def step_words(step: int, role: Optional[str]) -> str:
    """"one decode server fewer", "one server more"."""
    return f"one {role + ' ' if role else ''}server {'more' if step > 0 else 'fewer'}"


def setting_key(text: str, role: Optional[str] = None) -> str:
    """One key for each way of writing a setting: a vLLM flag or field name
    as _key gives it, "load" for load xk, and "server-1:decode" (the step and
    the side; `role` when the name gives none) for one server fewer or
    more. A server step with no side, or the role "colocated" (a pool with
    no prefill/decode split), is "server-1:all"."""
    name = _split(str(text))[0]
    cap = capacity(name)
    if cap is None:
        return _key(name)
    if cap["kind"] == "load":
        return "load"
    side = cap["role"] or (role if role in ("prefill", "decode") else None)
    return f"server{cap['step']:+d}:{side or 'all'}"


def covers(row: str, change: str, *, row_role: Optional[str] = None,
           change_role: Optional[str] = None) -> bool:
    """Whether the setting a plan (or an exit) names covers the change: the
    same key (setting_key), or a server step that names no side and the same
    step on either side. A plan row "one server fewer" covers a run's "one
    decode server fewer" (or "one server fewer" with role decode), as a
    vLLM setting's row covers the change on each role; a row "one prefill
    server fewer" does not cover the decode side."""
    a, b = setting_key(row, row_role), setting_key(change, change_role)
    if a == b:
        return True
    if capacity(_split(str(row))[0]) is None or not a.endswith(":all"):
        return False
    return capacity(_split(str(change))[0]) is not None and \
        b.split(":", 1)[0] == a.split(":", 1)[0]


def load_k(value: Any) -> Optional[float]:
    """A load's k as a number above 0, or None."""
    try:
        k = float(str(value).strip().lstrip("x×*").strip())
    except (TypeError, ValueError):
        return None
    return k if k > 0 and k == k and k != float("inf") else None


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


_MISSING = object()


def _parse_path(path: str) -> Optional[list]:
    """A router path as keys and list indexes: "a.b[0].c" -> ["a", "b", 0, "c"]."""
    parts: list = []
    for seg in path.split("."):
        m = _SEGMENT.match(seg.strip())
        if not m:
            return None
        parts.append(m.group(1))
        parts += [int(i) for i in re.findall(r"\[(\d+)\]", m.group(2))]
    return parts


def _child(node: Any, key: Any) -> Any:
    if isinstance(key, int):
        return node[key] if isinstance(node, list) and 0 <= key < len(node) else _MISSING
    return node[key] if isinstance(node, Mapping) and key in node else _MISSING


def _place(node: Any, parts: list, *, new_ok: bool = False) -> Optional[tuple]:
    """(the block, the key) to write the path's last part in, or None when
    the path is not there. The last key may be new only when `new_ok`."""
    for k in parts[:-1]:
        node = _child(node, k)
        if node is _MISSING:
            return None
    last = parts[-1]
    if _child(node, last) is _MISSING and not (new_ok and isinstance(node, dict)
                                               and isinstance(last, str)):
        return None
    return node, last


def router_places(cfg: Any, path: str, facts: Mapping[str, Any]
                  ) -> tuple[list, Optional[str]]:
    """Where a router setting goes in an EndpointPickerConfig: [(block,
    key)], or ([], why not). A path from the config's top must be there; a
    plugin's parameter (`<plugin>.<parameter>`, by the plugin's name, else
    its type) must be there, or be one BLIS's router index names; a
    scorer's weight (`weight.<plugin>`) goes in every scheduling profile
    that uses the plugin."""
    parts = _parse_path(path)
    if not parts or not isinstance(cfg, dict):
        return [], f"{path} is not a path Ascender can read in the router config"
    head = parts[0]
    if head in cfg:
        place = _place(cfg, parts)
        return ([place], None) if place else ([], f"the twin's router config has no {path}")
    if head == "weight" and len(parts) == 2 and isinstance(parts[1], str):
        places = [(x, "weight") for prof in cfg.get("schedulingProfiles") or []
                  if isinstance(prof, Mapping) for x in prof.get("plugins") or []
                  if isinstance(x, dict) and x.get("pluginRef") == parts[1]]
        return (places, None) if places else (
            [], f"no scheduling profile in the twin's router config uses the plugin {parts[1]}")
    plugins = [x for x in cfg.get("plugins") or [] if isinstance(x, dict)]
    mine = ([x for x in plugins if x.get("name") == head]
            or [x for x in plugins if x.get("type") == head])
    if not mine:
        return [], (f"the twin's router config has no {head}: not a key at its top, nor a "
                    "plugin's name or type")
    if len(mine) > 1:
        return [], (f"the twin's router config has {len(mine)} plugins of the type {head}: "
                    "name the plugin by its name")
    if len(parts) < 2:
        return [], f"{path} names a plugin, not one of its parameters"
    params = mine[0].get("parameters")
    if params is None:
        params = mine[0]["parameters"] = {}
    _plugins, knobs = _router_names(facts)
    place = _place(params, parts[1:], new_ok=len(parts) == 2 and path in knobs)
    if place is None:
        return [], (f"the plugin {head} in the twin's router config has no parameter "
                    f"{path.split('.', 1)[1]}, and BLIS's router index does not name it")
    return [place], None


def _router_file(twin: Path) -> tuple[Optional[Path], str]:
    """The router config file the twin's scenario names (router.
    endpoint_picker_config, from the scenario's folder), or (None, why)."""
    import yaml
    sc = twin / TWIN_SCENARIO
    try:
        docs = list(yaml.safe_load_all(sc.read_text(encoding="utf-8")))
    except (OSError, ValueError, yaml.YAMLError) as e:
        return None, f"{sc} can't be read: {' '.join(str(e).split())}"
    names = [d["router"][ROUTER_FILE_KEY] for d in docs if isinstance(d, Mapping)
             and isinstance(d.get("router"), Mapping) and d["router"].get(ROUTER_FILE_KEY)]
    if not names:
        return None, f"{sc} names no router config file (router.{ROUTER_FILE_KEY})"
    root = twin.resolve()
    p = (root / str(names[0])).resolve()
    if root not in p.parents:
        return None, f"{sc} names the router config file {names[0]}, which is not in the twin"
    if not p.is_file():
        return None, f"{sc} names the router config file {names[0]}, which is not there"
    return p, str(p.relative_to(root))


def _typed(value: Any) -> Any:
    """A value as the router config's YAML would type it ("8" is 8)."""
    if not isinstance(value, str):
        return value
    import yaml
    try:
        return yaml.safe_load(value)
    except yaml.YAMLError:
        return value


def _router_answer(out: dict, path: str, value: Any, facts: Mapping[str, Any],
                   twin: Optional[Path], binary: Optional[Path],
                   held: Optional[str] = None) -> dict:
    out.update(kind="router", path=path)
    head = f"{path} is a router setting"
    if twin is None:
        out["why"] = (f"{head}: BLIS runs the router's own code, and `blis run --check` on "
                      f"this pool's twin, with the change, says whether it takes it, and "
                      f"{NO_TWIN}")
        return out
    twin = Path(twin)
    if not (twin / TWIN_SCENARIO).is_file():
        out["why"] = f"{head}, but {twin} holds no {TWIN_SCENARIO}"
        return out
    if binary is None:
        out["why"] = (f"{head}, but Ascender can't find the pinned BLIS binary "
                      "(blis_apparatus_root in the machine config, then `ascender sim "
                      "install`) to check the twin")
        return out
    import shutil
    import tempfile
    import yaml
    rfile, name = _router_file(twin)
    if rfile is None:
        out["why"] = f"{head}, but {name}"
        return out
    out["router_file"] = name
    try:
        cfg = yaml.safe_load(rfile.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as e:
        out["why"] = f"{head}, but the twin's {name} can't be read: {' '.join(str(e).split())}"
        return out
    places, bad = router_places(cfg, path, facts)
    if bad:
        out["why"] = f"{head}, but {bad}, so there is no change to check"
        return out
    if value is None:
        out["why"] = (f"{head}: give the value the change would set (--value V, or "
                      f"{path}=V), so `blis run --check` can check the changed router config")
        return out
    if held:
        raise Held(f"{head}, and its answer is `blis run --check` on the twin, which may not "
                   f"run yet: {held}")
    for block, key in places:
        block[key] = _typed(value)
    from ascender.sim import facts as F, runcheck
    try:
        flags = _twin_flags(twin)
        base = runcheck.run_check(Path(binary), twin, TWIN_SCENARIO, flags=flags)
        out["baseline_check"] = base
        if not base["valid"]:
            how = "refuses" if base["exit"] == 1 else "could not run on"
            out["why"] = (f"{head}, but `blis run --check` {how} this pool's twin as it is "
                          f"(exit {base['exit']}): "
                          f"{'; '.join(base['refusals']) or 'no message'}. So the change "
                          "can't be checked")
            return out
        with tempfile.TemporaryDirectory(prefix="ascender-router-check-") as tmp:
            copy = Path(tmp) / "twin"
            shutil.copytree(twin, copy)
            (copy / name).write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
            res = runcheck.run_check(Path(binary), copy, TWIN_SCENARIO, flags=flags)
    except (F.FactsError, OSError, ValueError) as e:
        out["why"] = f"{head}, but the twin's check did not run: {e}"
        return out
    out["check"] = res
    out["warnings"] += res["warnings"]
    msg = "; ".join(res["refusals"]) or "no message"
    change = f"{path} set to {value} in {name}"
    if res["valid"]:
        out["answer"] = YES
        out["why"] = (f"{head}: BLIS runs the router's own code, and `blis run --check` "
                      f"accepts this pool's twin with {change}")
    elif res["exit"] == 1:
        out["answer"] = NO
        out["why"] = (f"`blis run --check` accepts this pool's twin as it is, but refuses it "
                      f"with {change}: {msg}")
    else:
        out["why"] = (f"`blis run --check` could not run on this pool's twin with {change} "
                      f"(exit {res['exit']}): {msg}")
    return out


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #


def _load_answer(out: dict, value: Any, twin: Optional[Path]) -> dict:
    """load xk: yes (a k given must be a number above 0). The answer does
    not depend on the twin's files: the run needs them, as every run does,
    and its own checks refuse to start without them."""
    from ascender.sim import traffic as TR
    ks = DEFAULT_LOADS
    out.update(kind="load")
    head = ("load xk is a capacity question: every window of the twin's traffic carries k "
            "times its requests, the sizes kept")
    if value is not None:
        k = load_k(value)
        if k is None:
            out["why"] = f"{head}, and k must be a number above 0, not {value!r}"
            return out
        ks = (k,)
    out["loads"] = list(ks)
    out["answer"] = YES
    there = twin is not None and all((Path(twin) / n).is_file()
                                     for n in (TWIN_SCENARIO, TR.TRAFFIC, TR.RECORD))
    out["why"] = (f"{head}; the run tries k = " + ", ".join(f"{k:g}" for k in ks)
                  + ", each with BLIS's settle detector (--detectors settle), as one run. "
                  + ("The finding's pool twin and its traffic are there" if there else
                     "It runs on the finding's pool twin and its traffic: `ascender sim twin` "
                     "and `ascender sim traffic --case ID --day D` build them before the "
                     "launch (move-on names them)"))
    return out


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
          twin: Optional[Path] = None, binary: Optional[Path] = None,
          held: Optional[str] = None) -> dict:
    """The answer for one setting, with the reason and what it came from.
    `facts` is BLIS's field list (load_facts); None raises NoFacts, with
    `facts_problem` as the reason: no answer, never "not established".
    `held`: why BLIS may not run yet (held_by_move); a router setting then
    raises Held instead of running `blis run --check`."""
    name, given = _split(setting)
    value = value if value is not None else given
    out: dict[str, Any] = {"setting": setting, "answer": NOT_ESTABLISHED, "why": "",
                           "kind": None, "warnings": [], "facts": None}
    if value is not None:
        out["value"] = value
    if facts is None:
        raise NoFacts("BLIS's own field list can't be used, so there is no answer (a setup "
                      f"gap, not BLIS's answer): {facts_problem or 'none was given'}. Run "
                      "`ascender sim facts` once on this machine (doctor says whether it is "
                      "there)")
    out["facts"] = {"ref": facts.get("ref"), "binary_sha256": facts.get("binary_sha256")}
    f = find_field(name, facts)
    if f is not None:
        return _field_answer(out, f, value)
    cap = capacity(name)
    if cap is not None and cap["kind"] == "load":
        return _load_answer(out, value, twin)
    if cap is not None:
        flag = INSTANCE_FLAGS[cap["role"]]
        out.update(kind="server-step", answer=YES, step=cap["step"], role=cap["role"],
                   flag=flag,
                   why=(f"{step_words(cap['step'], cap['role'])}: a server count, which BLIS "
                        f"sets with the run flag {flag}"
                        + ("" if cap["role"] else " (or the prefill or decode flag, in a pool "
                                                  "with both)")
                        + "; the run covers one 5-minute window only: the day's busiest, with "
                          "its warm-up hour (the busiest of the problem's windows when the "
                          "saved day can't be read whole)"))
        return out
    flag = server_count(name)
    if flag:
        out.update(kind="server-count", answer=YES, flag=flag,
                   why=f"a server count: BLIS sets it with the run flag {flag}")
        return out
    path = router_path(name, facts)
    if path:
        return _router_answer(out, path, value, facts, twin, binary, held)
    out["why"] = (f"`blis fields` has no vLLM setting named {name}, and it is not a server "
                  "count or a router setting path")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Can the simulator model this setting? Answers yes, no, no effect or "
                    "not established, from BLIS's own field list (`ascender sim facts`).")
    ap.add_argument("setting", help="a vLLM flag or field name, a server count (also \"one "
                                    "server fewer\" or \"one server more\"), \"load\" (load xk), "
                                    "or a router setting path")
    ap.add_argument("--facts", default=None,
                    help=f"BLIS's field list to read; default ${FACTS_ENV}, else the one "
                         "`ascender sim facts` saved next to the lock")
    ap.add_argument("--value", default=None, help="the value the change would set: a value "
                    "outside the ones BLIS was tested on adds a warning; a router setting "
                    "needs it; for load xk, the k")
    ap.add_argument("--twin", default=None, help="the pool twin's folder, for a router "
                    "setting or load xk (`ascender sim twin` builds it)")
    ap.add_argument("--binary", default=None, help="the pinned BLIS binary, for --twin")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = ap.parse_args(argv)
    if not args.setting.strip():
        print("sim_check: the setting is empty", file=sys.stderr)
        return 2
    facts, problem = load_facts(facts_file(given=args.facts))
    try:
        res = check(args.setting, facts, facts_problem=problem, value=args.value,
                    twin=Path(args.twin) if args.twin else None,
                    binary=Path(args.binary) if args.binary else None,
                    held=held_by_move(Path(args.twin)) if args.twin else None)
    except (NoFacts, Held) as e:
        print(f"sim_check: {e}", file=sys.stderr)
        return 1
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
