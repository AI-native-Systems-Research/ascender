"""The after-twin: the pool twin with one change written in (#209, phase 5).

The before/after run (`python -m ascender.sim.run`) runs the twin as it is
(before) and the same twin with one change (after), on the same traffic
and seeds. This module writes the change. It takes the twin's files as
text and gives back the same files with the change in exactly one place,
and what it changed, in plain words. It never writes a file itself.

What the change may be, and where it goes (sim_check's answer says which
it is; the place comes from BLIS's own field list, `blis fields`):

  a vLLM setting   `blis fields` lists it as modelled, and says where BLIS
                   takes it (`write_as.in`):
                     engine         the Deployment's `engine:` block of each
                                    pool (or of the role given)
                     pool.parallel  the pool's `parallel:` block; the nodes
                                    are counted again for the new width
                     flag           a run flag, in flags.json
                   Anything else (a value BLIS derives, an env setting, no
                   place) is refused, with where BLIS takes it.
  a server count   the instance run flags (`--num-instances`,
                   `--prefill-instances`, `--decode-instances`); the
                   Deployment's nodes are counted again. For a pool with
                   prefill and decode servers, say which side.
  a router setting a path in the EPP's config (sim_check.router_places): the
                   router file the scenario names gets the new value there.
  load xk          (#209, phase 7) traffic.yaml: every window's requests
                   times k, whole requests, the size tables kept
                   (capacity.scale). The value is k.
  one server fewer (#209, phase 7) the instance run flag one down or up from
  or more          the twin's count, and the nodes counted again. It takes
                   no value. In a pool with prefill and decode servers, the
                   setting's name or the change's role says which side.

A value BLIS was not tested on still makes a change, with sim_check's
warning kept beside it (twin.json's warnings and the answer carry it).

For a sweep (phase 6, "what value is best?"), current() reads the value a
vLLM setting has in the twin now (the before run's), and rename() names
each value's Deployment apart, so each value's Result has its own name for
`blis front`.
"""
from __future__ import annotations

import copy
import json
from typing import Any, Mapping, Optional

import yaml

from ascender.sim import twin as T


class ChangeError(Exception):
    """The change can't be written into the twin; the message says why."""


def _docs(text: str) -> list[Any]:
    try:
        return [d for d in yaml.safe_load_all(text) if d is not None]
    except yaml.YAMLError as e:
        raise ChangeError(f"{T.SCENARIO} can't be read: {' '.join(str(e).split())}") from None


def _deployment(docs: list[Any]) -> dict[str, Any]:
    dep = [d for d in docs if isinstance(d, dict) and d.get("kind") == "Deployment"]
    if len(dep) != 1 or not isinstance(dep[0].get("pools"), list):
        raise ChangeError(f"{T.SCENARIO} has no Deployment with its pools")
    return dep[0]


def _scenario(docs: list[Any]) -> dict[str, Any]:
    sc = [d for d in docs if isinstance(d, dict) and d.get("kind") == "Scenario"]
    if len(sc) != 1:
        raise ChangeError(f"{T.SCENARIO} has no Scenario")
    return sc[0]


def router_name(scenario_text: str) -> str:
    """The router config file the scenario names (the twin's router.yaml)."""
    for d in _docs(scenario_text):
        if isinstance(d, Mapping) and isinstance(d.get("router"), Mapping) \
                and d["router"].get("endpoint_picker_config"):
            return str(d["router"]["endpoint_picker_config"])
    raise ChangeError(f"{T.SCENARIO} names no router config file "
                      "(router.endpoint_picker_config)")


def typed(value: Any) -> Any:
    """A value as YAML would type it ("8" is 8, "true" is True)."""
    if not isinstance(value, str):
        return value
    try:
        return yaml.safe_load(value)
    except yaml.YAMLError:
        return value


def _count(value: Any, what: str) -> int:
    v = typed(value)
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ChangeError(f"{what} must be a whole number of 1 or more, not {value!r}")
    return v


def _recount(docs: list[Any], flags: Mapping[str, Any], record: Mapping[str, Any]) -> None:
    """Each pool's nodes, and the cluster's, from the server counts in
    `flags` and each pool's parallel width (twin.nodes_for)."""
    dep, sc = _deployment(docs), _scenario(docs)
    gpn = int(((record.get("gpus_per_node") or {}).get("value")) or 0)
    if gpn < 1:
        raise ChangeError(f"{T.RECORD} gives no GPUs per node, so the nodes can't be counted "
                          "again")
    counts = {"colocated": flags.get("--num-instances"),
              "prefill": flags.get("--prefill-instances"),
              "decode": flags.get("--decode-instances")}
    total = 0
    for pool in dep["pools"]:
        role = pool.get("role")
        n = counts.get(role)
        if not isinstance(n, int) or isinstance(n, bool):
            raise ChangeError(f"flags.json gives no server count for the {role} servers")
        w = T.width(pool.get("parallel") or {})
        need = T.nodes_for(n, w, gpn)
        pool["nodes"] = need
        total += need
    cl = sc.get("cluster")
    if isinstance(cl, dict):
        cl["nodes"] = total


def _dump(docs: list[Any], head: str) -> str:
    return head + yaml.safe_dump_all(docs, sort_keys=False)


def _head(text: str) -> str:
    return "".join(line + "\n" for line in text.splitlines() if line.startswith("#"))


def apply(files: Mapping[str, str], change: Mapping[str, Any], *,
          facts: Mapping[str, Any], record: Mapping[str, Any]) -> tuple[dict[str, str],
                                                                     dict[str, Any]]:
    """(the after-twin's files, what changed). `files` maps each twin file
    name (scenario.yaml, its router file, flags.json, traffic.yaml) to its
    text; `change` is {"setting", "value", "role"?}; `facts` BLIS's field
    list; `record` the twin's twin.json. Raises ChangeError with why."""
    from ascender.sim import fields as FD
    setting = str(change.get("setting") or "").strip()
    value = change.get("value")
    role = change.get("role")
    if not setting:
        raise ChangeError("the change names no setting")
    name, given = FD._split(setting)
    if given is not None:
        raise ChangeError(f"give the setting ({name}) and its value apart, not {setting!r}")
    out = dict(files)
    scen = files[T.SCENARIO]
    docs = _docs(scen)
    flags = json.loads(files[T.FLAGS]) if files.get(T.FLAGS) else {}
    roles = [p.get("role") for p in _deployment(docs)["pools"]]
    cap = FD.capacity(name)
    if cap is not None and cap["kind"] == "server-step":
        return _server_step(out, docs, flags, roles, cap, setting, role, value, record, scen)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ChangeError(f"the change gives no value for {setting}: a before/after run "
                          "needs the value the after-run sets")
    if cap is not None:
        return _load(out, files, setting, value)
    if role is not None and role not in roles:
        raise ChangeError(f"the twin has no {role} servers (it has {', '.join(map(str, roles))})")
    f = FD.find_field(name, facts)
    if f is not None:
        if f.get("status") != "modelled":
            raise ChangeError(f"BLIS does not model {f.get('name')} ({f.get('status')}), so the "
                              "twin can't take a change to it")
        w = f.get("write_as") or {}
        where = w.get("in")
        path = str(w.get("path") or "")
        v = typed(value)
        if where in ("engine", "pool.parallel"):
            for pool in _deployment(docs)["pools"]:
                if role is not None and pool.get("role") != role:
                    continue
                block = pool.setdefault("engine" if where == "engine" else "parallel", {})
                if where == "engine":
                    T._set_path(block, path, v)
                else:
                    block[path] = v
            if where == "pool.parallel":
                _recount(docs, flags, record)
            out[T.SCENARIO] = _dump(docs, _head(scen))
            what = (f"{f.get('name')} set to {v!r} in the "
                    + ("engine block" if where == "engine" else "parallel block")
                    + f" of the {role or ' and '.join(map(str, roles))} servers")
        elif where == "flag":
            if role is not None:
                raise ChangeError(f"{f.get('name')} is a run flag: one value for every server, "
                                  "so it takes no role")
            flags[path] = v
            out[T.FLAGS] = json.dumps(flags, indent=1) + "\n"
            what = f"{f.get('name')} set to {v!r} (the run flag {path})"
        else:
            raise ChangeError(f"{f.get('name')} is written {FD.where_words(w)}; the twin "
                              "can't take a change there yet")
        return out, {"kind": "vllm", "setting": setting, "field": f.get("name"),
                     "where": where, "path": path, "value": v, "role": role, "what": what}
    flag = FD.server_count(name)
    if flag:
        pd = "prefill" in roles
        n = _count(value, setting)
        if pd and flag == FD.INSTANCE_FLAGS[None]:
            raise ChangeError("the twin has prefill and decode servers: say which side the "
                              "count is for (prefill servers or decode servers)")
        if not pd and flag != FD.INSTANCE_FLAGS[None]:
            raise ChangeError(f"the twin has no prefill/decode split, so {setting} does not "
                              "apply; change the number of servers")
        # The flag says which side the count is for. The record names that
        # side, so the prediction check counts that side's servers only.
        side = next((r for r, f in FD.INSTANCE_FLAGS.items() if f == flag), None) if pd \
            else role
        if pd and role is not None and role != side:
            raise ChangeError(f"{setting} counts the {side} servers, and the change's role is "
                              f"{role}")
        flags[flag] = n
        if pd:
            flags["--num-instances"] = (int(flags.get("--prefill-instances") or 0)
                                        + int(flags.get("--decode-instances") or 0))
        _recount(docs, flags, record)
        out[T.FLAGS] = json.dumps(flags, indent=1) + "\n"
        out[T.SCENARIO] = _dump(docs, _head(scen))
        return out, {"kind": "server-count", "setting": setting, "flag": flag, "value": n,
                     "role": side, "what": f"{flag} set to {n}"}
    path = FD.router_path(name, facts)
    if path:
        rname = router_name(scen)
        if rname not in files:
            raise ChangeError(f"the twin's router file {rname} is not there")
        try:
            cfg = yaml.safe_load(files[rname])
        except yaml.YAMLError as e:
            raise ChangeError(f"{rname} can't be read: {' '.join(str(e).split())}") from None
        cfg = copy.deepcopy(cfg)
        places, bad = FD.router_places(cfg, path, facts)
        if bad:
            raise ChangeError(bad)
        v = typed(value)
        for block, key in places:
            block[key] = v
        out[rname] = yaml.safe_dump(cfg, sort_keys=False)
        return out, {"kind": "router", "setting": setting, "path": path, "file": rname,
                     "value": v, "role": None, "what": f"{path} set to {v!r} in {rname}"}
    raise ChangeError(f"{setting} is not a vLLM setting BLIS lists, a server count or a router "
                      "setting, so the twin can't take it")


def _load(out: dict[str, str], files: Mapping[str, str], setting: str, value: Any
          ) -> tuple[dict[str, str], dict[str, Any]]:
    """load xk: traffic.yaml with every window's requests times k."""
    from ascender.sim import fields as FD
    from ascender.sim import capacity as CAP, traffic as TR
    k = FD.load_k(value)
    if k is None:
        raise ChangeError(f"load xk takes k, a number above 0, not {value!r}")
    if k == 1:
        raise ChangeError("load x1 is today's traffic, the before run itself")
    if TR.TRAFFIC not in files:
        raise ChangeError(f"the twin's {TR.TRAFFIC} is not there")
    try:
        out[TR.TRAFFIC], got = CAP.scale(files[TR.TRAFFIC], k)
    except CAP.CapacityError as e:
        raise ChangeError(str(e)) from None
    return out, {"kind": "load", "setting": setting, "value": k, "role": None,
                 "requests": {"before": got["before"], "after": got["after"]},
                 "what": (f"load x{k:g}: every window's requests times {k:g}, rounded to whole "
                          f"requests ({got['before']} to {got['after']} requests in all), the "
                          "sizes kept")}


def _server_step(out: dict[str, str], docs: list[Any], flags: dict[str, Any], roles: list,
                 cap: Mapping[str, Any], setting: str, role: Any, value: Any,
                 record: Mapping[str, Any], scen: str
                 ) -> tuple[dict[str, str], dict[str, Any]]:
    """One server fewer or more: the instance flag one down or up (or by
    the step's count: two servers fewer, for a pool that keeps one spare)."""
    from ascender.sim import fields as FD
    if value is not None and not (isinstance(value, str) and not value.strip()):
        raise ChangeError(f"{setting} takes no value: it is a server step, from the twin's count")
    named = cap.get("role")
    if named and role is not None and role != named:
        raise ChangeError(f"{setting} names the {named} servers, and the change's role is {role}")
    role = named or role
    pd = "prefill" in roles
    if pd and role not in ("prefill", "decode"):
        raise ChangeError("the twin has prefill and decode servers: say which side gets one "
                          "server fewer or more (one prefill server fewer, one decode server "
                          "fewer, ...)")
    if not pd and role in ("prefill", "decode"):
        raise ChangeError(f"the twin has no prefill/decode split, so {setting} does not apply; "
                          "say one server fewer or more")
    flag = FD.INSTANCE_FLAGS[role if pd else None]
    n = flags.get(flag)
    if not isinstance(n, int) or isinstance(n, bool):
        raise ChangeError(f"flags.json gives no server count ({flag}), so one server fewer or "
                          "more can't be counted from it")
    new = n + int(cap["step"])
    if new < 1:
        many = FD.step_words(int(cap["step"]), None).split()[0]      # "one", "two"
        raise ChangeError(f"the twin has only {n} {role + ' ' if pd else ''}server"
                          f"{'' if n == 1 else 's'} ({flag}), so {many} fewer "
                          f"leave{'s' if many == 'one' else ''} none")
    flags[flag] = new
    if pd:
        flags["--num-instances"] = (int(flags.get("--prefill-instances") or 0)
                                    + int(flags.get("--decode-instances") or 0))
    _recount(docs, flags, record)
    out[T.FLAGS] = json.dumps(flags, indent=1) + "\n"
    out[T.SCENARIO] = _dump(docs, _head(scen))
    words = FD.step_words(int(cap["step"]), role if pd else None)
    return out, {"kind": "server-step", "setting": setting, "flag": flag, "step": cap["step"],
                 "value": new, "from": n, "role": role if pd else None,
                 "what": f"{words}: {flag} {n} to {new}"}


def _get_path(block: Any, path: str) -> tuple[bool, Any]:
    for k in str(path).split("."):
        if not isinstance(block, Mapping) or k not in block:
            return False, None
        block = block[k]
    return True, block


def current(files: Mapping[str, str], setting: str, *, facts: Mapping[str, Any],
            role: Optional[str] = None) -> dict[str, Any]:
    """The value a vLLM setting has in the twin now (the before run's), for
    a sweep (#209, phase 6): {"value", "set", "words"}. `set` is False when
    the twin does not set it (BLIS then uses its own default, which Ascender
    does not know) or its servers' roles set it to different values."""
    from ascender.sim import fields as FD
    name, _given = FD._split(setting)
    f = FD.find_field(name, facts)
    if f is None:
        raise ChangeError(f"{setting} is not a vLLM setting BLIS lists, so it has no current "
                          "value in the twin to read")
    w = f.get("write_as") or {}
    where, path = w.get("in"), str(w.get("path") or "")
    fname = f.get("name")
    if where == "flag":
        flags = json.loads(files[T.FLAGS]) if files.get(T.FLAGS) else {}
        if path in flags:
            return {"value": flags[path], "set": True,
                    "words": f"{fname} is {flags[path]!r} in the twin (the run flag {path})"}
        return {"value": None, "set": False,
                "words": f"the twin does not set {fname} (the run flag {path}), so BLIS uses "
                         "its own default"}
    if where not in ("engine", "pool.parallel"):
        raise ChangeError(f"{fname} is written {FD.where_words(w)}; the twin has no value of "
                          "it to read")
    got = []
    for pool in _deployment(_docs(files[T.SCENARIO]))["pools"]:
        if role is not None and pool.get("role") != role:
            continue
        block = pool.get("engine" if where == "engine" else "parallel") or {}
        got.append(_get_path(block, path) if where == "engine"
                   else (path in block, block.get(path)))
    vals = [v for ok, v in got if ok]
    if got and len(vals) == len(got) and all(v == vals[0] for v in vals):
        return {"value": vals[0], "set": True, "words": f"{fname} is {vals[0]!r} in the twin"}
    if vals:
        return {"value": None, "set": False,
                "words": f"the twin's servers set {fname} to different values "
                         f"({', '.join(map(repr, vals))}), or not at all"}
    return {"value": None, "set": False,
            "words": f"the twin does not set {fname}, so BLIS uses its own default"}


def rename(scenario_text: str, suffix: str) -> str:
    """The scenario with its Deployment named apart (`<name>-<suffix>`), so
    each candidate's Result has its own name (BLIS names a Result after its
    Deployment; `blis front` refuses two points with one name). The name
    changes nothing BLIS simulates."""
    docs = _docs(scenario_text)
    dep = _deployment(docs)
    base = str(dep.get("name") or "twin")
    dep["name"] = f"{base}-{suffix}"
    return _dump(docs, _head(scenario_text))


def describe(change: Optional[Mapping[str, Any]]) -> str:
    if not change:
        return "no change"
    return str(change.get("what") or change.get("setting"))
