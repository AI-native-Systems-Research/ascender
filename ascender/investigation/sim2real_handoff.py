#!/usr/bin/env python3
"""Rung 3 hand-off for a config-only case: check the evidence, write the hand-off.

    sim2real_handoff.py check   --study DIR --objective FILE
    sim2real_handoff.py prepare --study DIR --objective FILE --name NAME --image REF
                                [--sim2real PATH]
    sim2real_handoff.py show    --study DIR
    sim2real_handoff.py record-go --study DIR (--item ITEM | --quote Q --who W [--source chat|ui])

This script writes files in the study and prints. It never runs sim2real,
never builds an image, never contacts a registry or a cluster, never
creates a cluster and never deploys (decision A14). A person sets up a
separate test cluster and runs what the hand-off lists.

`check` enforces decision A15. A config-only case may go to rung 3 without a
simulator win only when `<study>/sim2real/rung3-case.json` makes the case:

    {"schema": "investigation.rung3-case/v1",
     "kind": "config",                      code changes stay at rung 1 (A16)
     "problem": {"measured": true, "summary": "...",
                 "evidence": ["<file in the study>", ...]},
     "setting": {"name": "...", "link": "why this setting causes it",
                 "evidence": ["<file in the study>", ...]},
     "goal": {"pool": "<pool id or null>", "id": "<goal id>",
              "predicted_gain": "..."},
     "side_effects": ["...", ...],
     "cost": {"estimate": "...", "amount": <number > 0>, "unit": "GPU-hours"}}

The five checks: (1) the problem is measured on the real cluster, not
estimated, with evidence files that exist; (2) the setting is linked to the
problem, with evidence; (3) the predicted gain names a goal that exists in
the given objective.yaml (`pools.<pool>.goals[].id`, or top-level
`goals[].id`), and that pool allows config changes when it says; (4) the
side effects to watch are named; (5) the test run's cost is stated with a
number. All five must pass. Approving the plan does not approve rung 3: the
hand-off needs its own go, with the cost in front of the owner: a G3 go of
kind `rung3` for handoff.json (`runtime go-card --kind rung3`), used once and
recorded, for its case, in the study's runtime DB by `record-go`
(runtime/goes.py). A study made before that record may hold a review
record (_review.py) instead; it still counts for a go given before then.

`prepare` needs `check` to pass and the knob bundle the agent wrote per
references/sim2real.md: `sim2real/baseline.yaml` and
`sim2real/overlays/<NAME>.yaml`. It writes `sim2real/handoff.json` and
`sim2real/HANDOFF.md`: what is in the bundle (with sha256), the commands in
order, each marked with what it needs, what the person must supply, and
the rule that test clusters live somewhere else entirely, never on the
watched cluster. Running it again with the same inputs rewrites nothing.

`show` prints handoff.json's sha256, the digest and short code G3's card
for it carries (kind `rung3`), the stated cost and the go-card command.
`record-go --case CASE` runs G3's check on the owner's go (an inbox item
naming that case, or a chat quote and name) and records it as used.

Exit codes: 0 ok, 1 refused (a check failed, a bundle file is missing),
2 usage error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from ascender.investigation import _config  # noqa: E402
from ascender.investigation import _review as R  # noqa: E402
from ascender.investigation import _study  # noqa: E402
from ascender.investigation.runtime import goes  # noqa: E402

CASE = Path("sim2real") / "rung3-case.json"
HANDOFF_JSON = Path("sim2real") / "handoff.json"
HANDOFF_MD = Path("sim2real") / "HANDOFF.md"
CASE_SCHEMA = "investigation.rung3-case/v1"
HANDOFF_SCHEMA = "investigation.rung3-handoff/v1"
REVIEW_KIND = "rung3"
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
RESERVED = ("baseline", "baselines", "default", "defaults")
CHECKS = ("problem_measured", "setting_linked", "goal_matters", "side_effects_named",
          "cost_stated")
CLUSTER_RULE = ("Test clusters live somewhere else entirely. Never run any of this on the "
                "watched cluster or in its namespaces, and never point a kube context used "
                "here at it. Results that name the watched cluster, namespace or pool are "
                "refused at import.")


class Refused(Exception):
    pass


def _load_json(path: Path, what: str):
    if not path.is_file():
        raise Refused(f"no {what} at {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"{path}: {e}") from e


def _load_objective(path: Path) -> dict:
    if not path.is_file():
        raise Refused(f"no objective file at {path}")
    try:
        data = _config.load_yaml(path)
    except _config.ConfigError as e:
        raise Refused(str(e)) from e
    if not isinstance(data, dict):
        raise Refused(f"{path}: top level must be a mapping")
    return data


def _evidence(study: Path, block, label: str) -> list[str]:
    files = block.get("evidence") if isinstance(block, dict) else None
    if not isinstance(files, list) or not files:
        return [f"{label}: evidence must list at least one file in the study"]
    out = []
    root = study.resolve()
    for f in files:
        if not isinstance(f, str) or not f:
            out.append(f"{label}: evidence entries must be paths")
            continue
        p = (study / f).resolve()
        if root not in p.parents:
            out.append(f"{label}: evidence {f!r} is outside the study")
        elif not p.is_file() or p.stat().st_size == 0:
            out.append(f"{label}: evidence {f!r} is missing or empty")
    return out


def _goal_problems(goal, objective: dict) -> list[str]:
    if not isinstance(goal, dict) or not isinstance(goal.get("id"), str) or not goal["id"]:
        return ["goal.id: required (a goal in objective.yaml)"]
    if not (isinstance(goal.get("predicted_gain"), str) and goal["predicted_gain"].strip()):
        return ["goal.predicted_gain: required (what the change should gain, in words)"]
    pool = goal.get("pool")
    pools = objective.get("pools")
    if isinstance(pools, dict) and pools:
        if pool not in pools or not isinstance(pools[pool], dict):
            return [f"goal.pool {pool!r} is not a pool in objective.yaml"]
        scope = pools[pool]
    else:
        scope = objective
    ids = [g.get("id") for g in scope.get("goals") or [] if isinstance(g, dict)]
    if goal["id"] not in ids:
        return [f"goal {goal['id']!r} is not in objective.yaml"
                + (f" for pool {pool!r}" if isinstance(pools, dict) and pools else "")]
    allowed = scope.get("changes_allowed")
    if isinstance(allowed, list) and "config" not in allowed:
        return ["objective.yaml does not allow config changes"
                + (f" for pool {pool!r}" if pool else "")]
    return []


def check_case(study: Path, objective_path: Path) -> dict:
    """{check: [problems]} for the five A15 checks, plus 'case' for the file itself."""
    case = _load_json(study / CASE, "rung 3 case")
    objective = _load_objective(objective_path)
    res = {k: [] for k in ("case", *CHECKS)}
    if not isinstance(case, dict):
        res["case"].append("rung3-case.json must be an object")
        return res
    if case.get("schema") != CASE_SCHEMA:
        res["case"].append(f"schema must be {CASE_SCHEMA!r}")
    if case.get("kind") != "config":
        res["case"].append("kind must be 'config': a code change stays at rung 1 (A16)")
    prob = case.get("problem")
    if not isinstance(prob, dict) or prob.get("measured") is not True:
        res["problem_measured"].append("problem.measured must be true: the problem is "
                                       "measured on the real cluster, not estimated")
    if not (isinstance(prob, dict) and isinstance(prob.get("summary"), str)
            and prob["summary"].strip()):
        res["problem_measured"].append("problem.summary: required")
    res["problem_measured"] += _evidence(study, prob, "problem")
    st = case.get("setting")
    for k in ("name", "link"):
        if not (isinstance(st, dict) and isinstance(st.get(k), str) and st[k].strip()):
            res["setting_linked"].append(f"setting.{k}: required")
    res["setting_linked"] += _evidence(study, st, "setting")
    res["goal_matters"] += _goal_problems(case.get("goal"), objective)
    se = case.get("side_effects")
    if not (isinstance(se, list) and se and all(isinstance(x, str) and x.strip() for x in se)):
        res["side_effects_named"].append("side_effects: name at least one, as text")
    cost = case.get("cost")
    amount = cost.get("amount") if isinstance(cost, dict) else None
    if not (isinstance(cost, dict) and isinstance(cost.get("estimate"), str)
            and cost["estimate"].strip()):
        res["cost_stated"].append("cost.estimate: required (the test run's cost, in words)")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount <= 0:
        res["cost_stated"].append("cost.amount: a number above 0")
    if not (isinstance(cost, dict) and isinstance(cost.get("unit"), str) and cost["unit"]):
        res["cost_stated"].append("cost.unit: required (e.g. GPU-hours)")
    return res


def _sim2real_path(arg: str | None) -> str:
    if arg:
        return str(Path(arg).expanduser())
    try:
        eng = (_config.load_machine_config().get("engines") or {}).get("sim2real")
    except _config.ConfigError:
        eng = None
    return str(Path(str(eng)).expanduser()) if eng else "<sim2real checkout>"


def build_handoff(study: Path, objective_path: Path, name: str, image: str,
                  sim2real: str | None) -> dict:
    res = check_case(study, objective_path)
    failed = {k: v for k, v in res.items() if v}
    if failed:
        raise Refused("not enough evidence for rung 3 (A15): " + "; ".join(
            f"{k}: {', '.join(v)}" for k, v in failed.items()))
    if not NAME_RE.fullmatch(name) or name.lower() in RESERVED:
        raise Refused(f"--name {name!r}: letters, digits, '.', '_', '-', at most 128, and "
                      f"not one of {', '.join(RESERVED)}")
    if not image or any(c.isspace() for c in image):
        raise Refused("--image: the shipped EPP image ref (a digest ref is best)")
    study = study.resolve()
    overlay = Path("sim2real") / "overlays" / f"{name}.yaml"
    baseline = Path("sim2real") / "baseline.yaml"
    files = []
    for rel in (baseline, overlay, CASE):
        p = study / rel
        if not p.is_file():
            raise Refused(f"bundle file missing: {p} (write it per references/sim2real.md)")
        if "@" in str(p):
            raise Refused(f"{p}: paths must not contain '@' (the register spec splits on it)")
        files.append({"path": rel.as_posix(), "sha256": R.sha256_file(p)})
    case = json.loads((study / CASE).read_text(encoding="utf-8"))
    s2r = _sim2real_path(sim2real)
    root = study / "sim2real" / "experiment"
    digest_ref = "@sha256:" in image
    steps = [
        {"step": "bootstrap", "needs": "the rung 3 go only (files only, nothing leaves this "
                                       "machine)",
         "run_by": "the person, or the agent after the go",
         "commands": [f"mkdir -p '{root}' && cd '{root}'",
                      f"python3 '{s2r}/.claude/skills/sim2real-bootstrap/byo.py' --byo "
                      f"--baseline '{study / baseline}' --algorithm {name} "
                      f"--algorithm-image '{name}={image}' "
                      f"--algorithm-config '{name}={study / overlay}'"]},
        {"step": "register", "needs": "its own go: it contacts the image registry"
                                      + ("" if digest_ref else
                                         " (and resolves the tag to a digest)"),
         "run_by": "the person",
         "commands": [f"cd '{s2r}' && python pipeline/sim2real.py --experiment-root "
                      f"'{root}' translation register --algorithm "
                      f"'{name}={image}@algorithms/{name}/{name}_config.yaml'"]},
        {"step": "test cluster", "needs": "a separate test cluster the person creates; "
                                          "never the watched cluster",
         "run_by": "the person only",
         "commands": ["pipeline/cluster.py init/provision, then sim2real.py assemble "
                      "--cluster <test cluster id>, then deploy.py run and deploy.py "
                      "collect, from the sim2real checkout (sim2real's own process; image "
                      "builds also run on that cluster)"]},
        {"step": "import", "needs": "the results folder and the watched cluster, "
                                    "namespace and pool names",
         "run_by": "the agent",
         "commands": [f"python -m ascender.investigation.new_study --slug <follow-up name> "
                      f"--location <case folder> --target <checkout> --parent '{study}'",
                      "python -m ascender.investigation.import_sim2real --study <follow-up study> "
                      f"--results '{root}/workspace/runs/<run>' --watched-cluster <name> "
                      "--watched-namespace <namespace> --watched-pool <pool>"]},
    ]
    supply = [
        "a test cluster that is not the watched cluster, with the GPUs the plan assumes, "
        "and a kube context for it",
        "image registry credentials for sim2real (register, and any image build)",
        "a model download token if the model needs one",
        f"the go for the cost: {case['cost']['estimate']} "
        f"({case['cost']['amount']} {case['cost']['unit']})",
        "the run name used, so the results can be imported",
    ]
    return {"schema": HANDOFF_SCHEMA, "study": _study.resolve(study).name, "name": name,
            "image": image, "bundle": files, "evidence": {
                "problem": case["problem"], "setting": case["setting"],
                "goal": case["goal"], "side_effects": case["side_effects"],
                "cost": case["cost"]},
            "steps": steps, "person_supplies": supply, "cluster_rule": CLUSTER_RULE,
            "never": ["groundwork runs none of these commands",
                      "no cluster is created and nothing is deployed by the skill or the loop",
                      "approving the plan does not approve this hand-off"]}


def render_md(h: dict) -> str:
    ev = h["evidence"]
    L = [f"# Rung 3 hand-off: {h['study']} / {h['name']}", "",
         "This needs its own go. Approving the plan did not approve it.", "",
         f"**Cost:** {ev['cost']['estimate']} ({ev['cost']['amount']} {ev['cost']['unit']})",
         "", f"**Rule:** {h['cluster_rule']}", "", "## Why rung 3", "",
         f"- Problem (measured): {ev['problem']['summary']}",
         f"- Setting: {ev['setting']['name']}: {ev['setting']['link']}",
         f"- Goal: {ev['goal']['id']}"
         + (f" (pool {ev['goal']['pool']})" if ev['goal'].get('pool') else "")
         + f": {ev['goal']['predicted_gain']}",
         "- Side effects to watch: " + "; ".join(ev["side_effects"]), "",
         "## Bundle", ""]
    L += [f"- `{f['path']}` sha256 `{f['sha256']}`" for f in h["bundle"]]
    L += ["", f"Image: `{h['image']}`", "", "## Steps", ""]
    for i, s in enumerate(h["steps"], 1):
        L += [f"{i}. **{s['step']}** ({s['run_by']}; needs {s['needs']})", "", "   ```"]
        L += [f"   {c}" for c in s["commands"]]
        L += ["   ```", ""]
    L += ["## The person supplies", ""] + [f"- {x}" for x in h["person_supplies"]]
    L += ["", "## Never", ""] + [f"- {x}" for x in h["never"]]
    return "\n".join(L) + "\n"


def write_if_changed(path: Path, text: str) -> bool:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return True


def prepare(study: Path, objective: Path, name: str, image: str,
            sim2real: str | None = None) -> dict:
    h = build_handoff(Path(study), Path(objective), name, image, sim2real)
    js = json.dumps(h, indent=2, sort_keys=True) + "\n"
    c1 = write_if_changed(Path(study) / HANDOFF_JSON, js)
    c2 = write_if_changed(Path(study) / HANDOFF_MD, render_md(h))
    return {"handoff": str(Path(study) / HANDOFF_JSON), "changed": c1 or c2,
            **show(Path(study))}


def show(study: Path) -> dict:
    p = Path(study) / HANDOFF_JSON
    if not p.is_file():
        raise Refused(f"no hand-off at {p}; run prepare first")
    sha = R.sha256_file(p)
    s = R.G.subject(REVIEW_KIND, p)
    try:
        cost = (json.loads(p.read_text(encoding="utf-8")).get("evidence") or {}).get("cost")
    except (ValueError, AttributeError):
        cost = None
    return {"sha256": sha, "review_kind": REVIEW_KIND, "file": HANDOFF_JSON.as_posix(),
            "subject_digest": s.digest, "short_code": s.code, "cost": cost,
            "go_card": f"python -m ascender.investigation.runtime go-card --kind {REVIEW_KIND} --subject {p}"}


def record_go(study: Path, *, item: Path | None, quote: str | None,
              who: str | None, case: str, source: str = "chat", env=None,
              runs: Path | None = None) -> dict:
    """Check the owner's rung 3 go with G3's check and record it as used for
    `case` (runtime/goes.py). Refused when unattended, and when used before."""
    p = Path(study) / HANDOFF_JSON
    if not p.is_file():
        raise Refused(f"no hand-off at {p}; run prepare first")
    if runs is None:
        try:
            runs = _config.runs_root()
        except _config.ConfigError as e:
            raise Refused(f"whether this go was used for another finding can't be told: "
                          f"{e}") from e
    from ascender.cases import numbers, store
    try:                                       # F-33: the go is for its long ID (#148)
        case = numbers.resolve_for_runs(runs, case)
    except store.CaseError as e:
        raise Refused(f"--case: {e}") from e
    try:
        facts = goes.check(REVIEW_KIND, p, item=item, quote=quote, who=who, source=source,
                           env=env)
        row = goes.use(Path(study), facts, case_id=case,
                       action=f"the rung 3 hand-off of {case}", runs_root=runs, env=env)
    except goes.GoError as e:
        raise Refused(str(e)) from e
    return {"go_id": row["go_id"], "sha256": R.sha256_file(p), "who": row["who"],
            "source": row["source"], "short_code": row["short_code"],
            "case_id": row["case_id"], "go": row}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "prepare", "show", "record-go"):
        p = sub.add_parser(name)
        p.add_argument("--study", required=True, type=Path)
        if name == "record-go":
            p.add_argument("--case", required=True,
                           help="the finding the go is used for, by its ID or short ID "
                                "(F-33); an inbox item must name it")
            p.add_argument("--item", type=Path, help="the inbox item go-card wrote")
            p.add_argument("--quote", help="the owner's chat reply, verbatim")
            p.add_argument("--who", help="with --quote: the owner's name")
            p.add_argument("--source", choices=("chat", "ui"), default="chat",
                           help="with --quote: where the owner typed the go: chat "
                                "(default), or ui (their local page)")
        elif name != "show":
            p.add_argument("--objective", required=True, type=Path,
                           help="the objective.yaml the predicted gain must matter for")
        if name == "prepare":
            p.add_argument("--name", required=True, help="the sim2real algorithm name")
            p.add_argument("--image", required=True, help="the shipped EPP image ref")
            p.add_argument("--sim2real", help="the sim2real checkout (default: "
                                              "engines.sim2real in the machine config)")
    a = ap.parse_args(argv)
    if not a.study.is_dir():
        print(f"sim2real_handoff: {a.study} is not a directory", file=sys.stderr)
        return 2
    if a.cmd == "record-go" and (a.item is None) == (a.quote is None):
        print("sim2real_handoff: record-go needs --item ITEM, or --quote TEXT --who NAME",
              file=sys.stderr)
        return 2
    if a.cmd == "record-go" and a.item is not None and a.source != "chat":
        print("sim2real_handoff: --source is for --quote only", file=sys.stderr)
        return 2
    try:
        if a.cmd == "record-go":
            out = record_go(a.study, item=a.item, quote=a.quote, who=a.who,
                            source=a.source, case=a.case)
            sys.stdout.write(json.dumps(out, indent=2) + "\n")
            return 0
        if a.cmd == "check":
            res = check_case(a.study, a.objective)
            ok = not any(res.values())
            sys.stdout.write(json.dumps({"enough": ok, "checks": res}, indent=2) + "\n")
            return 0 if ok else 1
        out = (prepare(a.study, a.objective, a.name, a.image, a.sim2real)
               if a.cmd == "prepare" else show(a.study))
    except (Refused, _study.StudyFileError) as e:
        print(f"sim2real_handoff: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(out, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
