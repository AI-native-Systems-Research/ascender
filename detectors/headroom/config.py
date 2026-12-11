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


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"required config file is missing: {path}")
    try:
        data = yaml.safe_load(path.read_text())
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
        number gets laundered into a confident one.
        """
        section = key.split(".")[0]
        leaf = key.split(".")[-1]
        sec = self.data.get(section, {})
        if not isinstance(sec, dict):
            return "speculative"
        # decode_tokens_per_gpu_second carries its own decode_tier.
        if leaf.startswith("decode_") and "decode_tier" in sec:
            return sec["decode_tier"]
        return sec.get("tier", "speculative")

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
        return str(self.const("output.default_mode"))

    def pinned_constants(self, as_of: Optional[datetime] = None) -> list[dict]:
        """Every pinned constant with its age in days and a staleness flag.

        Age stays in DAYS here, not windows, on purpose: it measures how long
        ago a PERSON last looked at a cluster config this tool is forbidden to
        read. That is staleness of human knowledge, not an observation of the
        cluster, so observation windows are the wrong unit.
        """
        now = as_of or core_timing.utc_now()
        stale_after = self.setting("pinned_config.stale_after_days")
        out: list[dict] = []
        for key, body in self.const("pinned_config.values").items():
            verified = body.get("verified_on")
            age_days = None
            if verified:
                try:
                    vd = date.fromisoformat(str(verified))
                    age_days = (now.date() - vd).days
                except ValueError:
                    age_days = None
            out.append({
                "key": key,
                "value": body.get("value"),
                "verified_on": verified,
                "age_days": age_days if age_days is not None else -1,
                "is_stale": bool(age_days is not None and age_days > stale_after),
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
