"""Ordering. §7.

    score = normalized_magnitude x confidence_weight x actionability_weight

The dollar bridge is used for ORDERING ONLY and is never shown as the ranking
basis, because the bridge itself runs through two speculative constants.

The confidence weight uses the WORST tier in the chain on purpose. An entry
whose dollar figure is speculative gets a 0.20 multiplier even if its token
figure is measured. This ledger would rather under-rank a real opportunity
than over-rank a guess.
"""

from __future__ import annotations

from typing import Any, Optional

from detectors.headroom.opportunities.base import DarkEntry, Opportunity

CONFIDENCE_WEIGHT = {
    "measured":    1.00,
    "modeled":     0.50,
    "speculative": 0.20,
}

ACTIONABILITY_WEIGHT = {
    "plugin_ordering": 1.00,   # config change, no rollout, reversible
    "filter_config":   1.00,
    "dashboard":       0.90,   # free, already-paid-for data
    "vllm_flag":       0.60,   # needs a rollout
    "epp_config":      0.60,   # needs a rollout
    "investigate":     0.30,   # no known fix yet
    "none":            0.10,
}

RANKING_UNIT = "usd/day"

# Guard rail 3: if a speculative entry's magnitude exceeds a measured one's by
# more than this, say so explicitly rather than letting the order imply
# confidence.
MAGNITUDE_RATIO_CAP = 100.0


def score(entry: Opportunity) -> float:
    """The ordering score. Dark entries are never passed here.

    THE HARD RULE: if a model emits both a notional idle figure and a smaller
    actionable one, the ACTIONABLE one is ranked. HL-002 ranks its $3,225.60
    scale-down figure, not its $3,635.71 idle-capacity figure, because nobody
    can bank idle capacity — you can only bank the pods you actually remove.
    """
    usd = entry.actionable_in(RANKING_UNIT)   # ordering bridge only
    if usd is None:
        return 0.0
    tier = entry.tier_for(RANKING_UNIT)       # the WORST tier, by design
    if tier is None:
        tier = "speculative"
    return (usd
            * CONFIDENCE_WEIGHT[tier]
            * ACTIONABILITY_WEIGHT[entry.action_kind])


def rank_entries(entries: list[Opportunity]) -> list[tuple[int, Opportunity, float]]:
    """Rank by score, descending. Stable on entry_id for equal scores."""
    scored = [(e, score(e)) for e in entries]
    scored.sort(key=lambda pair: (-pair[1], pair[0].entry_id))
    return [(i + 1, e, s) for i, (e, s) in enumerate(scored)]


def rank_within_unit(entries: list[Opportunity], unit: str) -> list[tuple[int, Opportunity, float]]:
    """A per-unit ranked list, confidence-weighted within itself.

    Used by tokens_only mode (§7.5), where there is no honest cross-unit
    comparison available at all, so three separate lists are printed and the
    report says plainly that no combined ranking is offered.
    """
    present = [e for e in entries if e.recoverable_in(unit) is not None]
    scored = []
    for e in present:
        value = e.recoverable_in(unit) or 0.0
        tier = e.tier_for(unit) or "speculative"
        scored.append((e, value * CONFIDENCE_WEIGHT[tier]
                       * ACTIONABILITY_WEIGHT[e.action_kind]))
    scored.sort(key=lambda pair: (-pair[1], pair[0].entry_id))
    return [(i + 1, e, s) for i, (e, s) in enumerate(scored)]


def rank_by_tier(entries: list[Opportunity]) -> dict[str, list]:
    """Guard rail 2: separate ranked lists per tier, printed alongside.

    While MFU is dark the `measured` list is EMPTY, and that emptiness is
    itself a finding the report prints.
    """
    out: dict[str, list] = {"measured": [], "modeled": [], "speculative": []}
    for e in entries:
        tier = e.tier_for(e.unit) or e.tier
        out.setdefault(tier, []).append(e)
    for tier in out:
        out[tier] = [
            (i + 1, e, score(e))
            for i, (e, _) in enumerate(
                sorted(((x, score(x)) for x in out[tier]),
                       key=lambda p: (-p[1], p[0].entry_id))
            )
        ]
    return out


def guard_rails(ranked: list[tuple[int, Opportunity, float]]) -> list[dict]:
    """The four guard rails from §7.4, as warning records."""
    warnings: list[dict] = []
    if not ranked:
        return warnings

    # 1. Tier floor on the top slot.
    _, top, _ = ranked[0]
    top_tier = top.tier_for(top.unit) or top.tier
    if top_tier == "speculative":
        warnings.append({
            "code": "top_rank_speculative",
            "severity": "warning",
            "text": (
                "The top-ranked entry is speculative. Its magnitude rests on "
                "assumptions, not measurements. Read its assumption list "
                "before acting."
            ),
        })

    # 2. The measured list being empty is a finding.
    by_tier = rank_by_tier([e for _, e, _ in ranked])
    if not by_tier.get("measured"):
        warnings.append({
            "code": "no_measured_entries",
            "severity": "info",
            "text": (
                "No entry in this ledger is fully measured. The cluster's best "
                "direct utilization metric (MFU) is dark — see "
                "HL-005-mfu-dark."
            ),
        })

    # 3. Magnitude ratio cap.
    measured = [e for _, e, _ in ranked
                if (e.tier_for(e.unit) or e.tier) == "measured"]
    spec = [e for _, e, _ in ranked
            if (e.tier_for(e.unit) or e.tier) == "speculative"]
    for s in spec:
        s_usd = s.actionable_in(RANKING_UNIT)
        for m in measured:
            m_usd = m.actionable_in(RANKING_UNIT)
            if s_usd and m_usd and m_usd > 0 and s_usd / m_usd > MAGNITUDE_RATIO_CAP:
                warnings.append({
                    "code": "magnitude_ratio_exceeded",
                    "severity": "warning",
                    "text": (
                        f"{s.entry_id} (speculative) is more than "
                        f"{MAGNITUDE_RATIO_CAP:g}x larger than {m.entry_id} "
                        f"(measured). The ordering does not imply it is more "
                        f"certain; it is only bigger."
                    ),
                })
    return warnings


def is_rankable(entry: Any) -> bool:
    """Guard rail 4: dark entries are never ranked.

    They have no magnitude, and giving them a rank of 0 would wrongly imply
    they matter least. HL-005-dcgm-unused is arguably the highest-value item
    in the document and it has no number at all.
    """
    return not isinstance(entry, DarkEntry) and getattr(entry, "status", "open") == "open"
