"""How a setting is found in BLIS's field list, and where it is written.

The part of the simulator check (ascender/investigation/sim_check.py) that
the sim code needs as well: reading BLIS's field list (`ascender sim
facts`), a setting's field and the words for where it goes, the server
count and load xk settings, and router config paths. It runs nothing and
reads no network.

It lives here, not in sim_check, so that ascender/sim never imports the
investigation's check: sim_check imports these names from here.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender.investigation import upstreams as U

FACTS_ENV = "ASCENDER_BLIS_FACTS"
#: The instance run flags, by the pool's role (BLIS's `blis run --help` at
#: the pinned release).
INSTANCE_FLAGS = {None: "--num-instances", "prefill": "--prefill-instances",
                  "decode": "--decode-instances"}
#: The loads a "load xk" run tries when the plan names no k (#209, phase 7):
#: today's traffic times each of these.
DEFAULT_LOADS = (1.2, 1.5, 2)
_COUNT = re.compile(r"^(?:num |number of )?(?:(prefill|decode) )?"
                    r"(?:instances?|servers?|replicas?|pods?)(?: count)?$")
_LOAD = re.compile(r"^(?:traffic |request )?load(?: ?[x×*] ?k)?$")
#: How many servers a server step moves, in words ("one", "two") or digits.
_NUMBERS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_STEP = re.compile(r"^(" + "|".join(_NUMBERS) + r"|[1-9][0-9]*) "
                   r"(?:(more|fewer|less) (?:(prefill|decode) )?"
                   r"(?:servers?|replicas?|pods?|instances?)"
                   r"|(?:(prefill|decode) )?(?:servers?|replicas?|pods?|instances?) "
                   r"(more|fewer|less))$")
_ROUTER_PREFIX = re.compile(r"^(?:epp|router)\s*[:.]\s*", re.I)
_CAMEL_OR_INDEX = re.compile(r"[a-z][A-Z]|\[\d+\]")
_SEGMENT = re.compile(r"^([^\[\]]+)((?:\[\d+\])*)$")
_MISSING = object()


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


def server_count(name: str) -> Optional[str]:
    """The instance flag for a server count, or None."""
    words = " ".join(name.strip().lstrip("-").replace("-", " ").replace("_", " ")
                     .lower().split())
    m = _COUNT.match(words)
    return INSTANCE_FLAGS[m.group(1)] if m else None


def capacity(name: str) -> Optional[dict[str, Any]]:
    """A capacity question (#209, phase 7), or None: {"kind": "load"}, or
    {"kind": "server-step", "step": +n | -n, "role": None | "prefill" |
    "decode"}: "one decode server fewer" is -1, "two decode servers fewer"
    -2 (a pool that keeps one spare, #492)."""
    words = " ".join(str(name).strip().strip("`'\"").replace("-", " ").replace("_", " ")
                     .lower().split())
    if _LOAD.match(words):
        return {"kind": "load"}
    m = _STEP.match(words)
    if m:
        n = _NUMBERS.index(m.group(1)) + 1 if m.group(1) in _NUMBERS else int(m.group(1))
        way, role = m.group(2) or m.group(5), m.group(3) or m.group(4)
        return {"kind": "server-step", "step": n if way == "more" else -n, "role": role}
    return None


def step_words(step: int, role: Optional[str]) -> str:
    """"one decode server fewer", "one server more", "two decode servers
    fewer"."""
    n = abs(step)
    count = _NUMBERS[n - 1] if n <= len(_NUMBERS) else str(n)
    return (f"{count} {role + ' ' if role else ''}server{'' if n == 1 else 's'} "
            f"{'more' if step > 0 else 'fewer'}")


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
