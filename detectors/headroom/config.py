"""Loading a pool's cost model and metrics_manifest.yaml, and nothing else.

Each pool has its own cost model in the workspace, cost-models/<pool>.yaml
beside cluster.yaml (Phase 1 step 8): model, price and fleet differ. This
package holds none; `CostModel.load` needs the path.

`const("a.b.c")` walks the nested YAML with dots. It raises on a missing key
rather than returning a default, because a default is an inlined constant that
never shows up in the report's assumptions block.
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

from detectors.core import timing as core_timing
from detectors.headroom.errors import ConfigError, MissingConstant
from detectors.headroom.units import TIER_ORDER

PKG_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = PKG_DIR / "metrics_manifest.yaml"

#: The price of one GPU-hour of the pool's GPU, in the cost model. The key
#: names no GPU: the pool's GPU type is in cluster.yaml.
PRICE_KEY = "cost.usd_per_gpu_hour"
PRICE_LEAF = PRICE_KEY.split(".", 1)[1]
#: The key's old form, named after one GPU model: `cost.<gpu>_usd_per_gpu_hour`.
#: It is still read for a while; the tick rewrites a workspace's cost models
#: to PRICE_KEY (ascender/rules/costkey.py).
OLD_PRICE_LEAF = re.compile(r"^[a-z0-9]+_usd_per_gpu_hour$")

#: Headroom's own settings, each a whole number, with its standard value.
#: They are the tool's, not facts about the pool only its owner knows, so
#: `ascender rules cost-draft` writes these values into each draft (where
#: they are declared, with provenance, and the owner may change them) and a
#: cost model may not leave one empty. Nothing here fills one in: an empty
#: one is a ConfigError, never a default.
TOOL_SETTINGS: dict[str, int] = {
    "windows.window_hours": 24,
    "windows.lookback_hours": 24,
    "windows.guard_window_days": 7,
    "windows.absent_window_hours": 24,
    "pinned_config.stale_after_days": 90,
}


def _lookup(data: Any, key: str) -> tuple[bool, Any]:
    """(found, value) of a dotted key in nested mappings."""
    node = data
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def setting_problem(value: Any) -> Optional[str]:
    """What is wrong with `value` as one of headroom's settings, or None
    when it is usable: a whole number above 0. The one check every reader
    uses (CostModel.setting, headroom's load_pool_cost_model, `bootstrap
    cost`, `bootstrap status`, the recorder), so none calls a value fine
    that headroom refuses."""
    if value is None:
        return "empty"
    wrong = f"{value!r}, not a whole number above 0"
    if isinstance(value, bool):
        return wrong
    if isinstance(value, int):           # any size: never converted to a float
        return None if value > 0 else wrong
    if isinstance(value, float) and math.isfinite(value) and value.is_integer() and value > 0:
        return None
    return wrong


def setting_problems(data: Any) -> dict[str, str]:
    """{key: what is wrong} for each TOOL_SETTINGS key headroom cannot use
    in a cost model, in TOOL_SETTINGS order: missing (headroom raises
    MissingConstant on it), empty, or not a whole number above 0. A
    `data` that is not a mapping misses every one."""
    out: dict[str, str] = {}
    for key in TOOL_SETTINGS:
        found, value = _lookup(data, key)
        why = setting_problem(value) if found else "missing"
        if why:
            out[key] = why
    return out


def setting_problems_text(problems: dict[str, str]) -> str:
    """`key is <what is wrong> (headroom's standard: N)` for each, joined."""
    return ", ".join(f"{k} is {why} (headroom's standard: {TOOL_SETTINGS[k]})"
                     for k, why in problems.items())


#: The prefill throughput, the one link from tokens to GPU-seconds.
PREFILL_RATE_KEY = "throughput.prefill_tokens_per_gpu_second"

#: Headroom's per-entry model settings: the judgment constants and gate
#: levels of its own models. Like TOOL_SETTINGS they are the tool's, not
#: facts about the pool only its owner knows, so `ascender rules
#: cost-draft` writes each standard value into the draft (with provenance;
#: the owner may change it). Unlike TOOL_SETTINGS, each is needed by one
#: entry only: when a cost model leaves one empty, or gives one the entry
#: cannot use, that entry is skipped and says why (an empty HL-002 gate:
#: its saturation is unknown, so it is suppressed), and the run's other
#: entries go on (issue #19). An entry reads its settings only when it
#: has data to model, so a dark entry stays dark. Nothing here fills one in.
#: `range`: "fraction" is a number from 0 to 1, "positive" one above 0.
ENTRY_SETTINGS: dict[str, dict[str, Any]] = {
    "prefix_placement.filtered_inflation_haircut": {
        "standard": 0, "entry": "HL-001-prefix-placement", "range": "fraction"},
    "prefill_kv_imbalance.saturation_gate_max_util": {
        "standard": 0.80, "entry": "HL-002-prefill-kv-imbalance", "range": "fraction",
        "gate": True},
    "prefill_kv_imbalance.pool_saturation_gate_max": {
        "standard": 0.60, "entry": "HL-002-prefill-kv-imbalance", "range": "fraction",
        "gate": True},
    "request_waste.wasted_prefill_fraction": {
        "standard": 0.50, "entry": "HL-003-request-waste", "range": "fraction"},
    "nixl_expiry.reprefills_per_expiry": {
        "standard": 1.0, "entry": "HL-004-nixl-expiry", "range": "positive"},
}


def entry_setting_problem(key: str, value: Any) -> Optional[str]:
    """What is wrong with `value` as the ENTRY_SETTINGS `key`, or None when
    the entry can use it: "empty", or why it is not a number in range."""
    if value is None:
        return "empty"
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        return f"{value!r}, not a number"
    if ENTRY_SETTINGS[key]["range"] == "fraction" and not 0 <= value <= 1:
        return f"{value!r}, not a number from 0 to 1"
    if ENTRY_SETTINGS[key]["range"] == "positive" and value <= 0:
        return f"{value!r}, not a number above 0"
    return None


def entry_setting_problems(data: Any) -> dict[str, str]:
    """{key: why} for each ENTRY_SETTINGS key a cost model gives as
    something its entry cannot use (left empty is not listed: that is
    allowed, and empty_value_effect says what it costs)."""
    out: dict[str, str] = {}
    for key in ENTRY_SETTINGS:
        found, value = _lookup(data, key)
        why = entry_setting_problem(key, value) if found else None
        if why and why != "empty":
            out[key] = why
    return out


#: The tiers a cost model section may declare (`tier`, `decode_tier`),
#: best first: units.TIER_ORDER, the list worst_tier() checks.
TIERS = tuple(TIER_ORDER)
#: The keys in a cost model section that declare a tier.
TIER_LEAVES = ("tier", "decode_tier")


def tier_problem(value: Any) -> Optional[str]:
    """What is wrong with `value` as a section's declared tier, or None
    when it is one of TIERS. Headroom reads any other value as
    `speculative` (CostModel.tier_of)."""
    if isinstance(value, str) and value in TIERS:
        return None
    return f"{value!r}, not {', '.join(TIERS[:-1])} or {TIERS[-1]}"


#: The two run modes. `output.default_mode` in a cost model is one of them.
MODES = ("tokens_only", "tokens_and_dollars")


def price_problem(value: Any) -> Optional[str]:
    """What is wrong with `value` as the GPU-hour price, or None when
    headroom can use it (a number of 0 or more): "empty", or why not."""
    if value is None:
        return "empty"
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        return f"{value!r}, not a number of 0 or more"
    return None


def positive_problem(value: Any) -> Optional[str]:
    """What is wrong with `value` as a number headroom divides or multiplies
    by (the prefill throughput, GPUs per pod), or None when it is usable,
    a number above 0: "empty", or why not."""
    if value is None:
        return "empty"
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        return f"{value!r}, not a number above 0"
    return None


def mode_problem(value: Any) -> Optional[str]:
    """What is wrong with `value` as `output.default_mode`, or None. Left
    empty is fine: headroom then runs as tokens_only."""
    if value is None or value in MODES:
        return None
    return f"{value!r}, not {' or '.join(MODES)}"


#: The values only the owner gives that headroom reads, each with the
#: check headroom makes when it reads it (mode_for_price, units.prefill_rate,
#: guards.usable_gpus_per_pod, CostModel.default_mode). `bootstrap cost`
#: refuses a `--set` these refuse, so a value it writes is one headroom uses.
OWNER_VALUES: dict[str, Any] = {
    "cost.usd_per_gpu_hour": price_problem,
    "throughput.prefill_tokens_per_gpu_second": positive_problem,
    "fleet.gpus_per_pod": positive_problem,
    "output.default_mode": mode_problem,
}


def owner_value_problem(key: str, value: Any) -> Optional[str]:
    """Why headroom cannot use `value` for the OWNER_VALUES `key`, or None
    (also for a key it does not check). Empty is not a problem here: an
    owner's value may be left empty (empty_value_effect)."""
    check = OWNER_VALUES.get(key)
    why = check(value) if check else None
    return None if why == "empty" else why


def _short(entry_id: str) -> str:
    return entry_id.split("-", 2)[0] + "-" + entry_id.split("-", 2)[1]


#: What a value left empty in a cost model costs, for the values whose
#: loss is the same in every pool. The rest: empty_value_effect().
_EMPTY_EFFECTS: dict[str, str] = {
    PRICE_KEY: ("no dollar figure: headroom shows tokens only (a tokens_and_dollars run "
                "falls back to tokens_only and says so)"),
    PREFILL_RATE_KEY: ("no GPU-second or dollar figure: headroom shows tokens only (a "
                       "tokens_and_dollars run falls back to tokens_only and says so)"),
    "throughput.decode_tokens_per_gpu_second": "nothing today: no headroom entry reads it",
    "fleet.gpus_per_pod": ("no GPU-second or dollar figure for HL-002; it stays in "
                           "effective pods"),
    "output.default_mode": "headroom runs as tokens_only",
}


def empty_value_effect(key: str) -> str:
    """What headroom leaves out when a cost model leaves the value at the
    dotted `key` empty, in a few words, for `bootstrap cost` and status. A
    `pinned_config.values.<name>` key is that pinned value (its
    `.verified_on`: its date). A value headroom does not read costs
    nothing."""
    if key in TOOL_SETTINGS:
        return (f"headroom cannot run without it (headroom's standard: "
                f"{TOOL_SETTINGS[key]})")
    if key in ENTRY_SETTINGS:
        spec = ENTRY_SETTINGS[key]
        if spec.get("gate"):
            return (f"{_short(spec['entry'])} is suppressed, its saturation unknown "
                    f"(headroom's standard: {spec['standard']:g})")
        return (f"{_short(spec['entry'])} is skipped when it has data to model "
                f"(headroom's standard: {spec['standard']:g})")
    if key in _EMPTY_EFFECTS:
        return _EMPTY_EFFECTS[key]
    parts = key.split(".")
    if parts[:2] == ["pinned_config", "values"] and len(parts) >= 3:
        if len(parts) == 4 and parts[3] == "verified_on":
            return ("its age is not known, so it is never flagged as stale (give "
                    "the date as YYYY-MM-DD)")
        if len(parts) == 3:
            also = ("; HL-004 says the TTL is not known" if parts[2] == "engine_ttl"
                    else "")
            return f"it is listed as not given and never checked for staleness{also}"
    return "nothing: headroom does not read it"


def verified_date(value: Any) -> Optional[date]:
    """A pinned value's `verified_on` as a date, or None when it is empty or
    not a date (YYYY-MM-DD): then its age is not known."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = "" if value is None or isinstance(value, bool) else str(value).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def old_price_leaves(data: Any) -> list[str]:
    """The old-form price keys in a cost model's `cost` section."""
    cost = data.get("cost") if isinstance(data, dict) else None
    if not isinstance(cost, dict):
        return []
    return [k for k in cost if isinstance(k, str) and OLD_PRICE_LEAF.match(k)]


def _with_price_key(data: dict, where: str) -> dict:
    """`data`, with an old-form price key also read as PRICE_KEY. The new
    key wins when both are there. Two old-form keys and no new one cannot be
    told apart, so that is an error."""
    cost = data.get("cost")
    old = old_price_leaves(data)
    if not old or PRICE_LEAF in cost:
        return data
    if len(old) > 1:
        raise ConfigError(
            f"{where}: the cost section has {len(old)} old-form GPU-hour prices "
            f"({', '.join(old)}) and no {PRICE_KEY}. Keep one, named {PRICE_LEAF}.")
    return {**data, "cost": {**cost, PRICE_LEAF: cost[old[0]]}}


class _DatesAsText(yaml.SafeLoader):
    """yaml.SafeLoader, but a date that is not a real day (an unquoted
    `verified_on: 2026-02-30`, typed by hand) stays text instead of
    stopping the load with a ValueError. verified_date then reads it as
    no date: the value's age is not known, as for a quoted one."""


def _date_or_text(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    try:
        return yaml.SafeLoader.construct_yaml_timestamp(loader, node)
    except ValueError:
        return loader.construct_scalar(node)


_DatesAsText.add_constructor("tag:yaml.org,2002:timestamp", _date_or_text)


def load_yaml_text(text: str) -> Any:
    """yaml.safe_load for a cost model: the same, except that a date that is
    not a real day loads as text (_DatesAsText). Every reader of a cost
    model uses it (headroom, `bootstrap cost`, `bootstrap status`, the
    recorder), so none stops on a value the others read as undated."""
    return yaml.load(text, Loader=_DatesAsText)


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"required config file is missing: {path}")
    try:
        data = load_yaml_text(path.read_text())
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must be a mapping at the top level")
    return data


class CostModel:
    """A pool's cost model, plus a dotted-key accessor and staleness checking."""

    def __init__(self, data: dict, raw_text: str = "") -> None:
        self.data = _with_price_key(data, "the cost model") if isinstance(data, dict) else data
        self.raw_text = raw_text

    @classmethod
    def load(cls, path: Optional[Path]) -> "CostModel":
        """The cost model at `path` (the pool's cost-models/<pool>.yaml).
        There is no default: one pool's prices are never another's."""
        if path is None:
            raise ConfigError(
                "no cost model given. Each pool has its own, in the workspace: "
                "cost-models/<pool>.yaml beside cluster.yaml.")
        p = Path(path)
        text = p.read_text() if p.exists() else ""
        return cls(_load_yaml(p), text)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.raw_text.encode()).hexdigest()

    def const(self, key: str) -> Any:
        node: Any = self.data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                raise MissingConstant(
                    f"cost_model.yaml has no key {key!r}. Every constant must "
                    f"be declared there with provenance; no model may inline "
                    f"one and no default is substituted here."
                )
            node = node[part]
        return node

    def entries_off(self) -> dict[str, str]:
        """Entries turned off for this pool: entry id -> the reason, from the
        optional top-level `entries_off` mapping. Each needs a reason, so a
        reader of the output can tell "turned off" from "broken"."""
        raw = self.data.get("entries_off") or {}
        if not isinstance(raw, dict):
            raise ConfigError("entries_off must map entry ids to reasons")
        out: dict[str, str] = {}
        for entry_id, why in raw.items():
            if not isinstance(why, str) or not why.strip():
                raise ConfigError(
                    f"entries_off: {entry_id} is turned off with no reason given")
            out[str(entry_id)] = why.strip()
        return out

    def tier_of(self, key: str) -> str:
        """The declared tier of a constant, for worst_tier() chains.

        Defaults to `speculative` on purpose: an undeclared tier is an unknown
        tier, and treating an unknown as trustworthy is how a speculative
        number gets laundered into a confident one. A tier left empty or
        given as something that is not a tier (`tier: Measured`, typed by
        hand) is unknown too: `speculative`, never a crash of the run.
        """
        section = key.split(".")[0]
        leaf = key.split(".")[-1]
        sec = self.data.get(section, {})
        if not isinstance(sec, dict):
            return "speculative"
        # decode_tokens_per_gpu_second carries its own decode_tier.
        if leaf.startswith("decode_") and "decode_tier" in sec:
            tier = sec["decode_tier"]
        else:
            tier = sec.get("tier", "speculative")
        return "speculative" if tier_problem(tier) else tier

    def setting(self, key: str) -> int:
        """One of headroom's whole-number settings (TOOL_SETTINGS), such as
        `windows.lookback_hours`. A ConfigError, never a TypeError, when the
        cost model leaves it empty or gives something that is not a whole
        number above 0 (MissingConstant when it is not there at all); no
        default is substituted."""
        value = self.const(key)
        why = setting_problem(value)
        if why:
            standard = TOOL_SETTINGS.get(key)
            hint = f" (headroom's standard is {standard})" if standard is not None else ""
            raise ConfigError(
                f"the cost model's {key} is {why}. It is a headroom setting, not a "
                f"fact to look up: give a whole number above 0 in "
                f"cost-models/<pool>.yaml{hint}. None is filled in.")
        return int(value)

    @property
    def window_hours(self) -> int:
        return self.setting("windows.window_hours")

    @property
    def default_mode(self) -> str:
        """`output.default_mode`; tokens_only when the cost model leaves it
        empty: the mode that builds nothing on the owner's price."""
        mode = self.const("output.default_mode")
        return "tokens_only" if mode is None else str(mode)

    def pinned_constants(self, as_of: Optional[datetime] = None) -> list[dict]:
        """Every pinned constant with its age in days and a staleness flag.

        Age stays in DAYS here, not windows, on purpose: it measures how long
        ago a PERSON last looked at a cluster config this tool is forbidden to
        read. That is staleness of human knowledge, not an observation of the
        cluster, so observation windows are the wrong unit.

        A value the owner has not given yet (`value` empty: the cost draft
        leaves each one for them) is listed with `given` false, and one
        with no usable `verified_on` date (YYYY-MM-DD) with `dated` false.
        Neither has an age,
        so neither is ever stale, and neither is recorded in the ledger's
        pinned-constant checks (issue #19).
        """
        now = as_of or core_timing.utc_now()
        stale_after = self.setting("pinned_config.stale_after_days")
        out: list[dict] = []
        values = self.const("pinned_config.values")
        for key, body in (values.items() if isinstance(values, dict) else ()):
            if not isinstance(body, dict):
                body = {"value": body}
            verified = body.get("verified_on")
            given = body.get("value") is not None
            vd = verified_date(verified)
            dated = vd is not None
            age_days = (now.date() - vd).days if vd is not None else None
            out.append({
                "key": key,
                "value": body.get("value"),
                "verified_on": str(verified) if dated else None,
                "given": given,
                "dated": dated,
                "age_days": age_days if age_days is not None else -1,
                "is_stale": bool(given and age_days is not None
                                 and age_days > stale_after),
                "stale_after_days": stale_after,
                "used_by": body.get("used_by", []),
                "tier": body.get("tier", "modeled"),
                "provenance": body.get("provenance", ""),
                "note": body.get("note", ""),
            })
        return out

    # Sections carry several constants each, so the section name alone does
    # not tell a reader WHICH number is the weak one. `throughput` holds both
    # the speculative prefill rate and the modeled decode rate; naming only
    # the section would implicate both. These are the dotted keys that the
    # weakest_link flag actually refers to.
    WEAKEST_LINK_KEYS = {
        "throughput": "throughput.prefill_tokens_per_gpu_second",
        "cost": PRICE_KEY,
    }

    def weakest_links(self) -> list[dict]:
        """The constants flagged weakest_link: true. Printed every run.

        Each entry names the dotted key, not just its section, and carries
        `how_to_improve` — because a speculative constant that nobody can
        improve is a permanent ceiling on the whole ledger, and a reader
        deciding where to spend an afternoon needs to know which of the two it
        is. (Here: the price is one conversation with finance; the throughput
        figure cannot be improved without either a config change or a
        benchmark, and benchmarking is forbidden.)
        """
        out = []
        for section, body in self.data.items():
            if isinstance(body, dict) and body.get("weakest_link"):
                out.append({
                    "key": self.WEAKEST_LINK_KEYS.get(section, section),
                    "section": section,
                    "tier": body.get("tier", "speculative"),
                    "uncertainty": body.get("uncertainty", ""),
                    "sensitivity": body.get("sensitivity", ""),
                    "provenance": body.get("provenance", ""),
                    "how_to_improve": body.get("how_to_improve", ""),
                })
        return out


class Manifest:
    """metrics_manifest.yaml."""

    def __init__(self, data: dict) -> None:
        self.data = data

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Manifest":
        return cls(_load_yaml(path or MANIFEST_PATH))

    @property
    def metrics(self) -> list[dict]:
        return list(self.data.get("metrics", []))

    def names(self) -> list[str]:
        return [m["name"] for m in self.metrics]

    def get(self, name: str) -> dict:
        for m in self.metrics:
            if m["name"] == name:
                return m
        raise ConfigError(
            f"metric {name!r} is not in metrics_manifest.yaml. Every metric "
            f"the ledger reads must be declared there with a guard "
            f"requirement."
        )

    def required_names(self) -> list[str]:
        return [m["name"] for m in self.metrics if m.get("guard") == "required"]

    @property
    def forbidden_names(self) -> list[str]:
        return list(self.data.get("forbidden_names", []))

    @property
    def sampled_metrics(self) -> dict[str, float]:
        return dict(self.data.get("sampled_metrics", {}) or {})

    def scope_for(self, name: str) -> str:
        """The label scope a metric must be queried with.

        EPP metrics get the active EPP's selector. DCGM metrics get
        exported_namespace, because their `namespace` label is the
        exporter's. vLLM metrics get the pool's vLLM selector. Anything else
        gets the namespace. There is no unscoped option. The names come from
        cluster.yaml (promql.render).
        """
        from detectors.headroom.promql import render
        m = self.get(name)
        if m.get("scope") == "epp":
            return render("$EPP_SELECTOR")
        if m.get("scope") == "dcgm":
            return render("$DCGM_SELECTOR")
        if name.startswith("vllm:"):
            return render("$VLLM_SELECTOR")
        return render("$NAMESPACE_SELECTOR")
