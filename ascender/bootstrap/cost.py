"""`ascender bootstrap cost`: a pool's cost model, put in use on the owner's
yes (setup step E).

    ascender bootstrap cost --workspace W --pool P [--set KEY=VALUE ...]
    ascender bootstrap cost approve --workspace W --pool P [--set KEY=VALUE ...]
                                    --digest CODE --who NAME --quote "..."

A pool is watched (ascender/pool_state.py) only when its fit, its
baselines file and its cost model are all there. `ascender rules
cost-draft --pool P` drafts the cost model in
rules/drafts/onboard-<pool>-<day>/cost-model.yaml: what the stored data
gives, and an empty value for each thing only the owner can give (the GPU
price, and the rest).

This command reads the newest of those drafts. Each `--set KEY=VALUE`
fills in one value, with the owner's answer: KEY is the value's dotted
path in the draft, such as `cost.usd_per_gpu_hour`. A value left empty
stays empty, and the preview says, for each, what headroom leaves out
while it is (detectors/headroom/config.py empty_value_effect). With no
price or no prefill throughput, headroom shows tokens only, never a
dollar figure built on a missing value. A pinned value not given, or
given with no date, is never checked for staleness. Headroom runs either
way (issue #19). A pinned value's date is its own `--set`, such as
`--set pinned_config.values.engine_ttl.verified_on=2026-09-19`, and must
be a date (YYYY-MM-DD).

Headroom's own settings are the tool's, not facts only the owner knows,
and the draft gives their standard values. The run-wide ones (the
observation windows and `pinned_config.stale_after_days`, TOOL_SETTINGS):
headroom cannot run without them, so a file that would leave one
missing, empty or not a whole number above 0 (an older draft, a hand
edit) is not written, and its preview gives no short code. The
per-entry ones (ENTRY_SETTINGS) may be left empty: the entry that needs
one is then skipped (an HL-002 gate: HL-002 is suppressed). A `--set` of
either kind that headroom could not use is refused, and so is one of the
owner's values that headroom reads but could not use (a price below 0, a
throughput or GPUs per pod of 0, an `output.default_mode` that is not a
mode: hconfig.OWNER_VALUES, the checks headroom itself makes).

The first form changes nothing: it shows the file that would be written,
the values still empty, and a short code, the first 12 characters of a
sha256 over the pool, the file's place and its text. The second form, with
the same --set values, writes cost-models/<pool>.yaml. It never replaces a
file that is there: that one is the owner's to edit by hand. The old yes,
`--write` on the first form, writes nothing: it names the second form.

Refused unattended and for anyone but a person. Writes one
`bootstrap-cost-written` event with who and their words.

Nothing here reads the cluster or Prometheus.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger, owner_files, unattended
from ascender.bootstrap import files as bfiles
from detectors.core import facts, scope
from detectors.headroom import config as hconfig

WRITTEN = "bootstrap-cost-written"
CODE_LEN = 12
DRAFTS = Path("rules") / "drafts"
DRAFT_FILE = "cost-model.yaml"


class CostError(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def drafts(ws: Path, pool_id: str) -> list[str]:
    """The onboarding draft folders that hold a cost draft, oldest first."""
    root = Path(ws) / DRAFTS
    pat = re.compile(rf"^onboard-{re.escape(pool_id)}-\d{{4}}-\d\d-\d\d(-so-far)?$")
    if not root.is_dir():
        return []
    # A day's full-day draft is newer than its so-far one (made the day after).
    return sorted((d.name for d in root.iterdir()
                   if d.is_dir() and pat.match(d.name) and (d / DRAFT_FILE).is_file()),
                  key=lambda n: (n.removesuffix("-so-far"), not n.endswith("-so-far")))


def _is_note(key: str) -> bool:
    return key == "OWNER" or key.endswith("_OWNER")


def empty_values(doc: Any, at: str = "") -> list[str]:
    """The dotted path of each value a cost model still leaves empty (null).
    A `{value: null, OWNER: ...}` pair is one value, named by its key; once
    its value is given, a `verified_on` beside it (the date it was checked)
    that is missing, empty or not a date (YYYY-MM-DD) is listed as
    `<key>.verified_on`: headroom reads it as undated too
    (hconfig.verified_date)."""
    if isinstance(doc, Mapping):
        if "OWNER" in doc and "value" in doc:
            if doc.get("value") is None:
                return [at]
            return ([f"{at}.verified_on"]
                    if hconfig.verified_date(doc.get("verified_on")) is None else [])
        out: list[str] = []
        for k, v in doc.items():
            if _is_note(str(k)):
                continue
            path = f"{at}.{k}" if at else str(k)
            out += [path] if v is None else empty_values(v, path)
        return out
    if isinstance(doc, list):
        return [p for i, v in enumerate(doc) for p in empty_values(v, f"{at}[{i}]")]
    return []


def _parse(key: str, raw: str) -> Any:
    raw = raw.strip()
    if not raw:
        raise CostError(f"--set {key}=: give a value after the =")
    try:
        # A date that is not a real day (2026-02-30) loads as text; the
        # date check below then refuses it in words.
        val = hconfig.load_yaml_text(raw)
    except (yaml.YAMLError, ValueError):
        val = raw
    if isinstance(val, (date, datetime)):
        val = raw
    if val is None or not isinstance(val, (bool, int, float, str)):
        raise CostError(f"--set {key}={raw}: give one value (a number, true or false, or "
                        "words), not a list, a group or null")
    return val


def _set(doc: dict, item: str) -> str:
    """Fill in one value. Returns the key."""
    key, sep, raw = item.partition("=")
    key = key.strip()
    if not sep or not key:
        raise CostError(f"--set {item}: write it as KEY=VALUE, such as "
                        "cost.usd_per_gpu_hour=2.5")
    parts = key.split(".")
    if any(not p for p in parts) or any(_is_note(p) for p in parts):
        raise CostError(f"--set {key}: name a value in the draft, not a note")
    node: Any = doc
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            raise CostError(f"--set {key}: the draft has no {key}; the values still empty are "
                            "listed in the preview")
        node = node[part]
    last = parts[-1]
    # A value's date goes beside it, also in a draft made before the date
    # had its own place.
    dating = (last == "verified_on" and isinstance(node, dict)
              and "OWNER" in node and "value" in node)
    if not isinstance(node, dict) or (last not in node and not dating):
        raise CostError(f"--set {key}: the draft has no {key}; the values still empty are "
                        "listed in the preview")
    val = _parse(key, raw)
    if dating:
        if hconfig.verified_date(val) is None:
            raise CostError(f"--set {key}={raw}: give the date it was checked as YYYY-MM-DD, "
                            "such as 2026-09-19")
        node[last] = str(val)
        return key
    if key in hconfig.TOOL_SETTINGS and hconfig.setting_problem(val):
        raise CostError(f"--set {key}={raw}: a headroom setting is a whole number above 0 "
                        f"(the standard is {hconfig.TOOL_SETTINGS[key]})")
    if key in hconfig.ENTRY_SETTINGS:
        why = hconfig.entry_setting_problem(key, val)
        if why:
            raise CostError(f"--set {key}={raw}: headroom cannot use {why} (the standard "
                            f"is {hconfig.ENTRY_SETTINGS[key]['standard']:g})")
    if last in hconfig.TIER_LEAVES and hconfig.tier_problem(val):
        raise CostError(f"--set {key}={raw}: a tier is {', '.join(hconfig.TIERS[:-1])} or "
                        f"{hconfig.TIERS[-1]}; headroom would read {raw!r} as speculative")
    why = hconfig.owner_value_problem(key, val)
    if why:
        raise CostError(f"--set {key}={raw}: headroom cannot use {why}; it would read it "
                        "as not given")
    here = node[last]
    if isinstance(here, dict):
        if "OWNER" in here and "value" in here:
            here["value"] = val
            return key
        raise CostError(f"--set {key}: {key} is a group of values; name one value in it")
    if isinstance(here, list):
        raise CostError(f"--set {key}: {key} is a list; edit it by hand")
    node[last] = val
    return key


def _cluster_id(ws: Path, pool_id: str) -> str:
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
    except scope.ScopeError as exc:
        raise CostError(f"cluster.yaml first ({exc}); nothing was written") from None
    except ValueError:                         # not UTF-8
        raise CostError("cluster.yaml first (it is not UTF-8 text); nothing was "
                        "written") from None
    if pool_id not in cluster.pool_ids():
        raise CostError(f"pool {pool_id!r} is not in cluster.yaml; nothing was written")
    return cluster.cluster_id


def plan(ws: Path, pool_id: str, sets: Sequence[str] = (),
         drafts_ws: Optional[Path] = None) -> dict[str, Any]:
    """What `write` would do. `state`: `there` (the pool has its cost model
    already) or `todo` (with the text to write). `drafts_ws`: the folder the
    drafts live in, when it is not the workspace itself (the fast path's
    stage)."""
    ws = Path(ws)
    cluster_id = _cluster_id(ws, pool_id)
    target = ws / facts.COST_MODELS_DIR / f"{pool_id}.yaml"
    rel = str(target.relative_to(ws))
    if target.exists() or target.is_symlink():
        return {"state": "there", "cluster_id": cluster_id, "file": rel}
    found = drafts(Path(drafts_ws) if drafts_ws else ws, pool_id)
    if not found:
        raise CostError(f"no cost draft for pool {pool_id} yet; run `ascender rules "
                        f"cost-draft --pool {pool_id}` first")
    src = DRAFTS / found[-1] / DRAFT_FILE
    read_from = (Path(drafts_ws) if drafts_ws else ws) / src
    try:
        doc = hconfig.load_yaml_text(read_from.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        raise CostError(f"{src} does not load as YAML; run `ascender rules cost-draft --pool "
                        f"{pool_id}` again") from None
    if not isinstance(doc, dict):
        raise CostError(f"{src} must be a mapping; run `ascender rules cost-draft --pool "
                        f"{pool_id}` again")
    given = [_set(doc, item) for item in sets]
    if len(set(given)) != len(given):
        raise CostError("--set names the same value twice; give each value once")
    empty = empty_values(doc)
    wrong = hconfig.setting_problems(doc)
    # A hand edit of the draft is checked too: headroom runs on it, and
    # reads each of these as not given (or skips the entry).
    unusable = {**hconfig.entry_setting_problems(doc),
                **{k: why for k in hconfig.OWNER_VALUES
                   if (why := hconfig.owner_value_problem(k, _get(doc, k)))}}
    body = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    text = (f"# Cost model for pool {pool_id}, from {src}.\n"
            "# Put in use by `ascender bootstrap cost` on the owner's yes. "
            + (f"{len(empty)} value(s) still empty.\n" if empty else "Every value is filled in.\n")
            + body)
    hconfig.load_yaml_text(text)               # it must load as written
    sha = _sha(json.dumps({"pool": pool_id, "file": rel, "text": _sha(text.encode("utf-8"))},
                          sort_keys=True).encode("utf-8"))
    return {"state": "todo", "cluster_id": cluster_id, "file": rel, "draft": str(src),
            "text": text, "set": given, "empty": empty, "settings_wrong": wrong,
            "unusable": unusable,
            "doc": doc,
            "sha256": sha, "code": sha[:CODE_LEN]}


def write(ws: Path, pool_id: str, sets: Sequence[str] = (), *, digest: Optional[str] = None,
          who: str = "", quote: str = "", environ: Optional[Mapping[str, str]] = None,
          at: Optional[str] = None, bundle: Optional[Mapping[str, Any]] = None,
          drafts_ws: Optional[Path] = None) -> dict[str, Any]:
    """The owner's yes: write cost-models/<pool>.yaml, only when it is not
    there yet. The fast path passes `bundle` (its own yes covers the write,
    and this part's sha256 is checked against it) and `drafts_ws` (the
    folder the draft lives in)."""
    from ascender import cluster_change
    unattended.refuse_if_set("writing a cost model", environ)
    try:
        who = cluster_change._person(who, "writing a cost model")
    except cluster_change.ClusterChangeError as exc:
        raise CostError(str(exc)) from None
    ws = Path(ws)
    p = plan(ws, pool_id, sets, drafts_ws=drafts_ws)
    if p["state"] == "there":
        return {"state": "already", "plan": p}
    if p["settings_wrong"]:
        raise CostError(required_text(p["settings_wrong"]) + "; nothing was written")
    has_code = None
    if bundle is not None:
        from ascender.bootstrap import fastscope
        fastscope.check_part(bundle, f"cost:{pool_id}", str(p["sha256"]))
    else:
        want = str(digest or "").strip().lower()
        if len(want) < CODE_LEN or not p["sha256"].startswith(want):
            raise CostError(f"the short code of what would be written is {p['code']}, the answer "
                            f"names {want or 'none'}; nothing was written. Show the owner the file "
                            "now (`ascender bootstrap cost`, with the same --set values)")
        from ascender import owner_words
        has_code = owner_words.check(p["code"], quote, CostError)
    if not bfiles._create(ws / p["file"], p["text"].encode("utf-8")):
        return {"state": "already", "plan": p}
    at = at or ledger.now_text()
    detail = {"sha256": p["sha256"], "short_code": p["code"],
              "quote": str(quote), "file": p["file"], "draft": p["draft"],
              "set": p["set"], "still_empty": p["empty"],
              owner_files.KEY: [owner_files.stamp(ws, ws / p["file"], None,
                                                  p["text"].encode("utf-8"))]}
    if bundle is not None:
        detail["source"] = f"fast path {str(bundle.get('code'))[:CODE_LEN]}"
    else:
        detail["reply_has_code"] = has_code
    ev = ledger.make(WRITTEN, who=who, source="chat", cluster_id=p["cluster_id"],
                     pool_id=pool_id, at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "written", "plan": p, "event": ev["event_id"]}


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _get(doc: Any, key: str) -> Any:
    """The value at a dotted key, or None when it is not there."""
    for part in key.split("."):
        if not isinstance(doc, Mapping):
            return None
        doc = doc.get(part)
    return doc


def _price_note(doc: Mapping[str, Any]) -> list[str]:
    price_ok = hconfig.price_problem(_get(doc, hconfig.PRICE_KEY)) is None
    rate_ok = hconfig.positive_problem(_get(doc, hconfig.PREFILL_RATE_KEY)) is None
    mode = _get(doc, "output.default_mode")
    if price_ok and mode in (None, "tokens_only"):
        return ["The price is given, but output.default_mode is still tokens_only, so "
                "headroom shows no dollar figure. To show them, also "
                "--set output.default_mode=tokens_and_dollars"
                + ("." if rate_ok else
                   ", and give throughput.prefill_tokens_per_gpu_second: headroom shows "
                   "dollar figures only when both are given.")]
    return []


def _unusable_effect(key: str) -> str:
    """What headroom does with a value it cannot use, at the dotted `key`."""
    if key == "output.default_mode":
        return "every headroom run for the pool stops on it"
    if key in hconfig.ENTRY_SETTINGS:
        entry = hconfig.ENTRY_SETTINGS[key]["entry"]
        return f"{entry} is skipped, and says why"
    return f"headroom reads it as not given ({hconfig.empty_value_effect(key)})"


def empty_lines(keys: Sequence[str]) -> list[str]:
    """One line per value left empty: its key, and what headroom leaves out
    while it is."""
    return [f"  {k}: {hconfig.empty_value_effect(k)}" for k in keys]


def required_text(wrong: Mapping[str, str]) -> str:
    """Why a file with a headroom setting headroom cannot use (missing,
    empty, or not a whole number above 0) is not written, and how to give
    them: --set for a value the draft holds, a hand edit for one it lacks."""
    sets = " ".join(f"--set {k}={hconfig.TOOL_SETTINGS[k]}"
                    for k, why in wrong.items() if why != "missing")
    lacks = [k for k, why in wrong.items() if why == "missing"]
    how = []
    if sets:
        how.append(f"the standard ones: {sets}")
    if lacks:
        how.append(f"the draft has no {', '.join(lacks)}: add each to the draft by hand")
    return (f"the file would have {len(wrong)} headroom setting(s) headroom cannot use: "
            f"{hconfig.setting_problems_text(dict(wrong))}. Headroom cannot run without "
            f"them, so each must be given ({'; '.join(how)}), or run "
            "`ascender rules cost-draft` again, which drafts them")


def run(args: Any) -> int:
    ws = bfiles._workspace(args)
    if ws is None:
        return 2
    from ascender import owner_words
    approve = owner_words.is_yes(args)
    if args.write and not approve:
        print(owner_words.old_form("ascender bootstrap cost"))
        return 2
    yes = (args.digest, args.who, args.quote)
    if not approve and any(x is not None for x in yes):
        print("STOPPED: --digest, --who and --quote go with `ascender bootstrap cost approve` "
              "(the owner's yes)")
        return 2
    if approve and any(x is None for x in yes):
        print("STOPPED: the owner's yes needs --digest (the short code), --who (their name) "
              "and --quote (their words; they need not hold the code)")
        return 2
    sets = list(args.set or [])
    try:
        if approve:
            res = write(ws, args.pool, sets, digest=args.digest, who=args.who,
                        quote=args.quote)
            if res["state"] == "already":
                print(f"{res['plan']['file']} is there already; nothing was written. It is "
                      "yours to edit by hand")
                return 0
            p = res["plan"]
            print(f"written: {p['file']}, from {p['draft']} (event {res['event']})")
            print(owner_words.WARNING)
            if p["empty"]:
                print(f"{len(p['empty'])} value(s) still empty. Headroom runs, and leaves "
                      "out only what needs them:")
                for line in empty_lines(p["empty"]):
                    print(line)
            return 0
        p = plan(ws, args.pool, sets)
        if p["state"] == "there":
            print(f"{p['file']} is there already; nothing to write. It is yours to edit by "
                  "hand")
            return 0
        print(f"A pool is watched only when its fit, its baselines file and its cost model "
              f"are there. This puts the draft {p['draft']} in use as {p['file']}.")
        if p["set"]:
            print(f"filled in from your answers: {', '.join(p['set'])}")
        optional = [k for k in p["empty"] if k not in p["settings_wrong"]]
        if p["settings_wrong"]:
            print(f"must be given before it can be written: {required_text(p['settings_wrong'])}")
        if optional:
            print(f"{len(optional)} value(s) still empty. Each is yours to give "
                  "(--set KEY=VALUE), or to leave empty: headroom runs either way, and "
                  "leaves out only what needs it:")
            for line in empty_lines(optional):
                print(line)
        elif not p["settings_wrong"]:
            print("every value is filled in")
        for key, why in p["unusable"].items():
            print(f"headroom cannot use {key}: it is {why}; {_unusable_effect(key)}. "
                  "Give it with --set")
        for line in _price_note(p["doc"]):
            print(line)
        print()
        print(f"--- {p['file']}")
        print(p["text"], end="")
        print()
        flags = "".join(f" --set {shlex.quote(s)}" for s in sets)
        if p["settings_wrong"]:
            # No short code: `write` refuses this file, so a yes for it is no use.
            # --set gives any value the draft has; a missing one is a hand edit.
            fix = "".join(f" --set {k}={hconfig.TOOL_SETTINGS[k]}"
                          for k, why in p["settings_wrong"].items() if why != "missing")
            print("no short code: this file cannot be written until each headroom setting "
                  "is given. Show it again with them" + (", such as:" if fix else
                                                         " (edit the draft by hand, or run "
                                                         "`ascender rules cost-draft` again)"))
            if fix:
                print(f"  ascender bootstrap cost {bfiles.ws_arg(ws)} --pool "
                      f"{shlex.quote(args.pool)}{flags}{fix}")
            return 0
        print(f"short code: {p['code']}")
        print(f"nothing is written until the owner says yes (the agent "
              f"passes {p['code']} with --digest; their reply need not hold it). Then:")
        print(f"  ascender bootstrap cost approve {bfiles.ws_arg(ws)} --pool "
              f"{shlex.quote(args.pool)}{flags} --digest {p['code']} "
              "--who <name> --quote \"<their words>\"")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (CostError, facts.FactsError, ledger.EventError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(sub: Any) -> None:
    from ascender import owner_words
    c = sub.add_parser("cost", help="setup step E: a pool's cost model, from its draft, "
                                    "with your values, written on your yes")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    c.add_argument("--pool", required=True)
    c.add_argument("--set", action="append", default=None, metavar="KEY=VALUE",
                   help="fill in one value of the draft, such as cost.usd_per_gpu_hour=2.5 "
                        "(again for each value; give the same ones with approve)")
    owner_words.add_approve(c)
    c.add_argument("--write", action="store_true",
                   help="the old form of the yes: it writes nothing and names `ascender "
                        "bootstrap cost approve`")
    c.add_argument("--digest", default=None, help="the short code (12+ characters)")
    c.add_argument("--who", default=None, help="the owner's name")
    c.add_argument("--quote", default=None, help="the owner's reply, word for word (it need "
                                                 "not hold the short code)")
    c.set_defaults(func=run)
