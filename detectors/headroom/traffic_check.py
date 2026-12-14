"""One traffic check per pool, and a real stop (Ascender A5, A12, C4, C5).

Two questions, asked once per run, before any EPP question:

  1. traffic per EPP: `increase(llm_d_epp_request_total[1d])` by namespace
     and EPP (A12: the shared metric).
  2. which InferencePool each EPP reports.

Both are the exact texts of detectors.core.traffic, the same in all three
detectors, so a snapshot records them once. They cover every namespace on
purpose; they are not pool templates.

The shared core decides, for the selected pool alone (shares are within
the pool's own EPPs, never cluster-wide):

  ok / adapted / mixed  keep running, with the EPPs core says to use.
                        `$EPP_SELECTOR` is filled from them. A changed EPP
                        is reported, never silently followed.
  unknown / setup_error the pool's EPP rules stop: the run is marked
                        degraded (tiers capped at modeled, close-out
                        blocked) and every entry that needs an EPP
                        question is skipped, with the reason.

Nothing here sends a request: answers come through the run's own query
function, so recording and from-snapshot runs see the same questions.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from detectors.core import replies as core_replies
from detectors.core import traffic as core_traffic
from detectors.headroom.errors import QueryError

#: (key, query text). The label each question is asked and recorded under is
#: core's (core.traffic.QUESTION_LABELS).
#: The three texts every detector asks (core.traffic.TOOL_QUESTIONS): EPP
#: traffic, which pool each EPP reports, and that question's fallback.
QUESTIONS = core_traffic.TOOL_QUESTIONS
LABELS = core_traffic.QUESTION_LABELS
WINDOW = "1d"

#: Run-trust verdict when the pool's EPP rules stop. Same shape as
#: guards.classify_data_trust, so guards.merge_trust can combine them.
STOPPED_TRUST = {"data_trust": "degraded", "tier_cap": "modeled",
                 "blocks_close_out": True}
OK_TRUST = {"data_trust": "ok", "tier_cap": None, "reason": "",
            "blocks_close_out": False}


def _body(result: Any) -> dict:
    """A query result as an instant-vector body, for core's reader."""
    rows = [{"metric": dict(s.get("labels", {})), "value": [0, repr(float(s["value"]))]}
            for s in getattr(result, "samples", ())]
    return {"status": "success", "data": {"resultType": "vector", "result": rows}}


def ask(query_fn: Callable[[str, str, str], Any]) -> dict[str, Any]:
    """Ask the three questions. Returns {key: source} for check(): a body, or
    core's Unavailable(reason) when the question failed. Never [] for a
    failure."""
    from detectors.headroom.promql import ReplyNotRecordedError

    sources: dict[str, Any] = {}
    for key, query in QUESTIONS:
        try:
            sources[key] = _body(query_fn(LABELS[key], query, WINDOW))
        except ReplyNotRecordedError as exc:
            # From a snapshot with no saved reply: core reads this as
            # "reply not recorded", its own reason, never as no traffic.
            sources[key] = core_replies.ReplyNotRecorded(
                core_replies.Question(tool="headroom", label=LABELS[key],
                                      query=query, time=exc.at), exc.reason)
        except QueryError as exc:
            sources[key] = core_traffic.Unavailable(f"reply failed: {exc}")
    return sources


def ask_router(query_fn: Callable[[str, str, str], Any], cluster: Any,
               sources: dict[str, Any]) -> dict[str, Any]:
    """Add the per-router traffic question to `sources` when it can help
    (core.traffic.wants_router_traffic); else it is not asked."""
    from detectors.headroom.promql import ReplyNotRecordedError

    key, query = core_traffic.ROUTER_QUESTION
    if not core_traffic.wants_router_traffic(cluster, sources.get("traffic")):
        return sources
    try:
        sources[key] = _body(query_fn(LABELS[key], query, WINDOW))
    except ReplyNotRecordedError as exc:
        sources[key] = core_replies.ReplyNotRecorded(
            core_replies.Question(tool="headroom", label=LABELS[key], query=query,
                                  time=exc.at), exc.reason)
    except QueryError as exc:
        sources[key] = core_traffic.Unavailable(f"reply failed: {exc}")
    return sources


def check(cluster: Any, pool_id: str, sources: dict[str, Any], *,
          previous: Optional[dict] = None,
          min_share: float = core_traffic.DEFAULT_MIN_SHARE) -> dict[str, Any]:
    """core.traffic.check_traffic for every declared pool; the caller takes
    its own pool's block from result["pools"][pool_id]."""
    return core_traffic.check_traffic(
        cluster, sources.get("traffic"),
        [sources.get("epp_pools"), sources.get("epp_pools_fallback")],
        previous=previous, min_share=min_share,
        router_traffic=sources.get(core_traffic.ROUTER_QUESTION[0]))


def seen_epps(result: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """(namespace, EPP name) of every EPP the traffic check saw, in any
    namespace. Used to tell when an EPP name repeats across namespaces."""
    return tuple((e.get("namespace") or "", e.get("name") or "")
                 for e in result.get("cluster", {}).get("epps", []))


def stopped(block: dict[str, Any]) -> bool:
    return bool(block.get("epp_rules_stopped"))


def stop_reason(block: dict[str, Any]) -> str:
    reasons = "; ".join(block.get("reasons") or ()) or "no reason given"
    return (f"EPP rules are stopped for pool {block.get('pool_id')} (traffic "
            f"{block.get('status')}): {reasons}")


def trust(block: dict[str, Any]) -> dict[str, Any]:
    """The run-trust verdict from the pool's traffic block."""
    if not stopped(block):
        return dict(OK_TRUST)
    return {**STOPPED_TRUST,
            "reason": (stop_reason(block) + ". Every entry that needs an EPP "
                       "question is skipped this run; no entry may claim "
                       "'measured' and close-out is blocked.")}


def warnings(block: dict[str, Any], result: dict[str, Any]) -> list[dict]:
    """Plain-words warnings for the output: a stop, a change of EPP, a
    split, anything to confirm in cluster.yaml, and cluster findings in the
    pool's own namespace (a possible new pool, an EPP with traffic that
    reports no pool)."""
    out: list[dict] = []
    status = block.get("status")
    if stopped(block):
        out.append({"code": "epp_rules_stopped", "level": "warn",
                    "text": stop_reason(block)})
    elif status == "adapted":
        out.append({"code": "active_epp_changed", "level": "warn",
                    "text": "; ".join([*block.get("changes", ()),
                                       *block.get("reasons", ())])})
    elif status == "mixed":
        out.append({"code": "epp_traffic_mixed", "level": "warn",
                    "text": ("This day is mixed: " + "; ".join(
                        [*block.get("changes", ()), *block.get("reasons", ())]))})
    for item in block.get("to_confirm", ()):
        out.append({"code": "traffic_to_confirm", "level": "info", "text": item})
    ns = block.get("namespace")
    for f in result.get("cluster", {}).get("findings", ()):
        if f.get("namespace") == ns and f.get("message"):
            out.append({"code": f"traffic_{f.get('kind')}", "level": "info",
                        "text": f["message"]})
    return out
