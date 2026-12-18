"""`blis run --check`: does BLIS accept a scenario, without simulating it?

BLIS runs its whole start-up (the scenario load, the catalog, the
Deployment, the router built from its EndpointPickerConfig, the capacity
gates) and stops before the first simulated step. It prints one JSON
document instead of a Result (inference-sim v0.26.0 cmd/check.go):

    {"valid": true|false, "refusals": ["<BLIS's own message>"], "warnings": [...]}

and exits 0 valid, 1 refused, 2 could not run.

The scenario names its router file itself (`router:
{endpoint_picker_config: <file>}` in the Deployment), so a router setting
is checked by checking the scenario whose router file holds the change.
The pool twin that holds these files is built by `ascender sim twin`
(ascender/sim/twin.py), which checks it with this; sim_check calls this
once a twin exists.

The binary must be the pinned one (its sha256 is the lock's). One process,
started and waited for here; on a timeout, subprocess.run stops the
process it started, and nothing else.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Mapping, Optional

from ascender.sim import facts as F

TIMEOUT = 120   # seconds; a check runs no simulated step
VALID, REFUSED, COULD_NOT_RUN = 0, 1, 2


def flag_args(flags: Optional[Mapping[str, object]]) -> list[str]:
    """Run flags as arguments: {"--num-instances": 4} -> ["--num-instances", "4"]."""
    out: list[str] = []
    for k, v in (flags or {}).items():
        name = str(k) if str(k).startswith("--") else f"--{k}"
        out += [name, str(v).lower() if isinstance(v, bool) else str(v)]
    return out


def run_check(binary: Path, scenarios: Path, scenario: str, *,
              flags: Optional[Mapping[str, object]] = None,
              timeout: float = TIMEOUT) -> dict:
    """Run `blis run --check` on <scenarios>/<scenario> with these run flags.

    Returns {"valid": bool, "refusals": [...], "warnings": [...], "exit": N}.
    Raises F.FactsError when the binary is not the pinned one, or BLIS did
    not run or printed no check document (a reason, never a guess)."""
    bad = F.binary_problems(Path(binary))
    if bad:
        raise F.FactsError("; ".join(bad))
    argv = [str(binary), "run", "--scenarios", str(scenarios), "--scenario", str(scenario),
            *flag_args(flags), "--check"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise F.FactsError(f"`blis run --check` did not run: {e}") from e
    try:
        doc = json.loads(r.stdout)
    except ValueError:
        why = (r.stderr or r.stdout).strip().splitlines()
        raise F.FactsError(f"`blis run --check` printed no check document (exit "
                           f"{r.returncode}): {why[-1] if why else 'no message'}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("valid"), bool):
        raise F.FactsError("`blis run --check` printed a document Ascender does not know")
    return {"valid": doc["valid"] and r.returncode == VALID,
            "refusals": [str(x) for x in doc.get("refusals") or []],
            "warnings": [str(x) for x in doc.get("warnings") or []],
            "exit": r.returncode}
