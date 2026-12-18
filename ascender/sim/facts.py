"""The facts the pinned BLIS binary gives about itself.

lock.json (`upstreams.blis`) pins one BLIS release: the binary's file under
`blis_apparatus_root` (machine config), its sha256 per platform, its source
tag and commit, and what `blis version --json` printed for it. On a
platform the lock has no sha256 for, the binary `ascender sim install`
built from the pinned commit is accepted through its install record
(ascender/investigation/upstreams.py, the one pin check). The catalog and
the registry are built into the binary, so nothing else is pinned.

`ascender sim facts` runs the pinned binary once and saves what it says to
the generated file the lock names (`blis-facts.json`, next to the lock):

  fields          `blis fields` for the vLLM engine: every setting with its
                  status (modelled, not_modelled, proven_inert,
                  inert_unproven), where to write it, its evidence (the
                  BLIS issue, the proof or the traces) and the values it
                  was tested on. The engine's `estimation` rule is left
                  out; nothing here uses it.
  router_configs  `blis router-configs --json`: the router fork, its
                  version, its index of policies, and each reference
                  config file's sha256 (the file text stays in the binary:
                  `blis router-configs --file NAME` prints it).

`blis fields` needs a scenario only to name the engine; the list is the
engine's own, the same for every scenario of that engine and release. The
lock's `fields_scenario` names a model and a chip from the built-in catalog.

The file records the sha256 of the binary it came from. load() refuses a
file whose sha256 is not the pinned one, so a moved pin can't be read with old
facts. The file holds upstream data only, never a cluster's.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from ascender.investigation import upstreams as U

SCHEMA = "blis-facts/1"
# What each field keeps from `blis fields` (see the module doc).
FIELD_KEYS = ("name", "source", "status", "write_as", "evidence", "value_classes")
RUN_TIMEOUT = 300   # seconds for one `blis` call; each takes under a second
#: The registry's coefficient sets a scenario names, as BLIS's own example
#: scenarios at the pinned release name them (examplescenarios/ at v0.26.0).
#: A cluster of more than one node names its fabric, and adds FABRIC_SET.
COEFFICIENTS = ("cost-model-primitives", "cost-model-collectives", "cost-model-host-overheads",
                "cost-model-attention", "cost-model-recurrent", "cost-model-memory")
FABRIC_SET = "cost-model-fabric"


class FactsError(Exception):
    """The facts can't be made or read; the message says why."""


def pin(entry: dict | None = None) -> dict:
    """The lock's BLIS entry."""
    return U.entry("blis") if entry is None else entry


def facts_path(entry: dict | None = None) -> Path:
    """The generated file, next to the lock."""
    return U.UPSTREAMS_DIR / pin(entry)["generated"]


def binary_problems(binary: Path, entry: dict | None = None) -> list[str]:
    """Why this file is not the pinned binary ([] = it is). The one pin
    check (upstreams.blis_pin_problems): the lock's sha256 for this
    platform, or the install record's when the lock has none for it."""
    return U.blis_pin_problems(Path(binary), ent=pin(entry))


def pinned_sha256(entry: dict | None = None) -> str:
    """The sha256 the BLIS binary must have on this machine, or "" when none
    can be told (upstreams.blis_pinned_sha256 says why)."""
    return U.blis_pinned_sha256(ent=pin(entry))[0] or ""


def _run(binary: Path, *args: str) -> str:
    try:
        r = subprocess.run([str(binary), *args], capture_output=True, text=True,
                           timeout=RUN_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FactsError(f"`blis {' '.join(args)}` did not run: {e}") from e
    if r.returncode != 0:
        why = (r.stderr or r.stdout).strip().splitlines()
        raise FactsError(f"`blis {' '.join(args)}` failed (exit {r.returncode}): "
                         f"{why[-1] if why else 'no message'}")
    return r.stdout


def _json(binary: Path, *args: str):
    out = _run(binary, *args)
    try:
        return json.loads(out)
    except ValueError as e:
        raise FactsError(f"`blis {' '.join(args)}` did not print JSON: {e}") from e


def catalog_resolve(binary: Path, kind: str, name: str) -> dict:
    """`blis catalog resolve --<kind> NAME --json` (kind: model or chip),
    from the catalog built into the binary: {"query", "identity": the
    catalog's name or None, "reason", and for a chip "packaging"}. A name
    BLIS refuses (two entries claim it) has identity None, `refused`, and
    BLIS's own message as the reason. The caller checks the binary's
    sha256 first. Raises FactsError when BLIS did not run or printed a
    shape Ascender does not know."""
    argv = [str(binary), "catalog", "resolve", f"--{kind}", str(name), "--json"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=RUN_TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FactsError(f"`blis catalog resolve --{kind}` did not run: {e}") from e
    if r.returncode != 0:
        why = (r.stderr or r.stdout).strip().splitlines()
        return {"query": name, "identity": None, "refused": True,
                "reason": why[-1] if why else f"exit {r.returncode}, no message"}
    try:
        doc = json.loads(r.stdout)
    except ValueError as e:
        raise FactsError(f"`blis catalog resolve --{kind}` did not print JSON: {e}") from e
    if not isinstance(doc, dict) or "identity" not in doc:
        raise FactsError(f"`blis catalog resolve --{kind}` printed a shape Ascender does not "
                         "know")
    return doc


def scenario_text(entry: dict | None = None) -> str:
    """The smallest scenario `blis fields` accepts for the lock's engine."""
    s = pin(entry)["fields_scenario"]
    return (
        "kind: Scenario\n"
        "name: ascender-fields\n"
        f"engine: {{kind: {s['engine']}}}\n"
        f"model: {s['model']}\n"
        f"coefficients: [{', '.join(COEFFICIENTS)}]\n"
        "cluster:\n"
        f"  hardware: {s['chip']}\n"
        "  nodes: 1\n"
        "  gpus_per_node: 1\n"
        "---\n"
        "kind: Deployment\n"
        "name: ascender-fields\n"
        "pools:\n"
        "  - role: colocated\n"
        "    nodes: 1\n"
        "    parallel: {tp: 1, pp: 1, dp: 1}\n"
        "    engine: {block_size: 16}\n")


def build(binary: Path, entry: dict | None = None) -> dict:
    """Run the pinned binary and return the facts document. The binary must
    be the pinned one, and must print the lock's `version`."""
    ent = pin(entry)
    bad = binary_problems(binary, ent)
    if bad:
        raise FactsError("; ".join(bad))
    version = _json(binary, "version", "--json")
    if version != ent["version"]:
        raise FactsError("`blis version --json` differs from the lock's blis.version; "
                         "the binary is not the build the lock describes")
    with tempfile.TemporaryDirectory(prefix="ascender-blis-fields-") as tmp:
        (Path(tmp) / "fields.yaml").write_text(scenario_text(ent), encoding="utf-8")
        fl = _json(binary, "fields", "--scenarios", tmp, "--scenario", "fields.yaml")
    rc = _json(binary, "router-configs", "--json")
    try:
        fields = [{k: f[k] for k in FIELD_KEYS if k in f} for f in fl["fields"]]
        router = {"router_module": rc["router_module"], "version": rc["version"],
                  "index": rc["index"],
                  "files": {n: f["sha256"] for n, f in sorted(rc["files"].items())}}
        engine = fl["engine"]
    except (KeyError, TypeError) as e:
        raise FactsError(f"BLIS printed a shape Ascender does not know: {e!r}") from e
    return {"schema": SCHEMA,
            "_doc": "Generated by `ascender sim facts` from the pinned BLIS binary "
                    "(lock.json upstreams.blis). Do not edit; run it again after the "
                    "pin moves.",
            "binary_sha256": pinned_sha256(ent), "ref": ent["ref"],
            "commit": ent["commit"], "engine": engine, "fields": fields,
            "router_configs": router}


def dumps(doc: dict) -> str:
    """The file's text: one field per line, so a new pin's diff reads well."""
    head = {k: v for k, v in doc.items() if k != "fields"}
    lines = json.dumps(head, indent=1, sort_keys=False).splitlines()
    rows = [json.dumps(f, sort_keys=True, separators=(",", ":")) for f in doc["fields"]]
    # Put "fields" just before the closing brace.
    body = ",\n".join("  " + r for r in rows)
    return "\n".join(lines[:-1]) + ',\n "fields": [\n' + body + "\n ]\n}\n"


def write(doc: dict, path: Path) -> None:
    path.write_text(dumps(doc), encoding="utf-8")


def load(path: Path | None = None, entry: dict | None = None) -> dict:
    """The saved facts, refused unless they came from the pinned binary."""
    ent = pin(entry)
    path = facts_path(ent) if path is None else path
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise FactsError(f"{path.name} is missing; run `ascender sim facts`") from e
    except (OSError, ValueError) as e:
        raise FactsError(f"{path.name} can't be read: {e}") from e
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise FactsError(f"{path.name} is not a {SCHEMA} file")
    want, where = U.blis_pinned_sha256(ent=ent)
    if want is None:
        raise FactsError(f"{path.name} can't be checked: {where}")
    if doc.get("binary_sha256") != want:
        raise FactsError(f"{path.name} came from BLIS binary "
                         f"{str(doc.get('binary_sha256'))[:12]}, but the {where} pins "
                         f"{want[:12]}; run `ascender sim facts` again")
    return doc


def summary(doc: dict) -> dict:
    """Counts for a short report."""
    status: dict[str, int] = {}
    for f in doc["fields"]:
        status[f.get("status", "?")] = status.get(f.get("status", "?"), 0) + 1
    return {"ref": doc["ref"], "engine": doc["engine"], "fields": len(doc["fields"]),
            "status": dict(sorted(status.items())),
            "router_configs": len(doc["router_configs"]["files"]),
            "router": f"{doc['router_configs']['router_module']} "
                      f"{doc['router_configs']['version']}"}
