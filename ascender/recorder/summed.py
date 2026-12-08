"""Summed exports: the EPP's per-request histograms, saved without `fairness_id`.

The owner's go, 2026-11-30: record the EPP's per-request latency and token
histograms (time to first token, request time, time per output token,
prompt, answer and cached tokens), for SLOs per tier and the workload shape.

Raw, they are very large: every series carries `fairness_id`, one value per
caller (63 in one pool on the day checked), so the seven histograms were
about 66,000 series, 8 times the whole daily recording. Ascender needs the
tier (`priority`), the pod, the API type and the model, never who sent a
request. So each is asked summed over that one label:

    sum without (fairness_id) (<metric>{namespace="<ns>"})

Every other label is kept. Keeping `pod` matters: a pod restart resets all
of that pod's series together, so the summed series still reset cleanly and
a counter's increase stays right. (Summed over pods too, one pod's restart
would look like the whole pool's counter going down.) The day checked, this
was about 9,700 series for every pool together, 1.2 times the recording.
Not storing `fairness_id` also means no caller's ID is kept.

Files, beside the raw data and read the same way:

    series/<metric>/<HHMM>[.<namespace>].json.gz   the summed reply
    series-count-summed[.<namespace>].json        the day's count of summed series
    export.jsonl                                  one line per chunk, as for raw data

A summed series has no `__name__` (an aggregation drops it). Every reader
takes the metric's name from its folder, so nothing else changes.

From which day: `summed_from` in the workspace's recording.yaml. Days from
it on are recorded with the summed exports, and a day is complete only when
they are saved. Days before it keep what they were recorded with, so they
never become due again; `ascender record backfill-summed` adds them on
purpose (it needs the owner's go). Without `summed_from`, nothing is summed.

One vLLM histogram rides along, asked as it is: the time each request waited
in the server's queue (`vllm:request_queue_time_seconds`, the owner's go,
2026-11-30). It says whether a slow request waited or was slow to compute,
which nothing else saved shows. It has no per-caller label, so there is
nothing to sum: one series per server and bucket, as the other vLLM
histograms. It shares the summed list's start day, count and back-fill.

A metric a detector already reads raw is never asked here too: raw wins, so
two replies never share one file. The older EPP names (an older EPP build may
report only those) are on the list too; a name with no series costs nothing.

A second group: the router's flow-control metrics (the owner's go,
2026-12-04, for the tier check). Its own start
day (`flow_control_from`), its own count (`series-count-flow-control
[.<namespace>].json`) and its own back-fill (`ascender record
backfill-summed --group flow-control`). A day is complete only with every
group due on it. It is asked only for a namespace whose EPPs have flow
control on (ascender/flow_control.py, on the newest stored config); with
no stored config it is asked anyway, since a name with no series costs only
the count. The day's `flow-control.json` says, per namespace, whether it was
asked and why, and the later runs of that day keep that answer.

    llm_d_epp_flow_control_request_queue_duration_seconds   summed over fairness_id
    llm_d_epp_flow_control_queue_size                       summed over fairness_id
    llm_d_epp_flow_control_requests_total                   as it is
    llm_d_epp_flow_control_detector_saturation              as it is
    llm_d_epp_flow_control_capacity_utilization_requests    as it is

The queue time histogram's top edge is 60 s, but a request may wait up to
the request TTL: a longer wait lands in +Inf. `..._detector_saturation` is
not in the pinned EPP source; a build that has it gives series, one that
does not costs only the count.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Mapping, Optional

#: The one label dropped.
DROP_LABEL = "fairness_id"

#: recording.yaml key: the first data day recorded with the summed exports.
FROM_KEY = "summed_from"

#: The histograms, newest EPP names (llm-d-router pkg/epp/metrics/llm_d_router_metrics.go).
FAMILIES = (
    "llm_d_epp_request_ttft_seconds",
    "llm_d_epp_request_duration_seconds",
    "llm_d_epp_request_ntpot_seconds",
    "llm_d_epp_request_streaming_tpot_seconds",
    "llm_d_epp_request_input_tokens",
    "llm_d_epp_request_output_tokens",
    "llm_d_epp_request_cached_tokens",
)

#: The same histograms under the older EPP names (v0.10.0 and before).
OLDER_FAMILIES = (
    "inference_objective_request_duration_seconds",
    "inference_objective_normalized_time_per_output_token_seconds",
    "inference_objective_input_tokens",
    "inference_objective_output_tokens",
    "inference_objective_prompt_cached_tokens",
)

_PARTS = ("bucket", "count", "sum")

#: The summed metrics, each with the label that scopes it to a namespace.
SUMMED: dict[str, str] = {f"{fam}_{part}": "namespace"
                          for fam in FAMILIES + OLDER_FAMILIES for part in _PARTS}

#: Asked as they are (no per-caller label): vLLM's queue time per request.
AS_IS_FAMILIES = ("vllm:request_queue_time_seconds",)
AS_IS: dict[str, str] = {f"{fam}_{part}": "namespace" for fam in AS_IS_FAMILIES for part in _PARTS}

#: Every metric name on the list.
METRICS: dict[str, str] = {**SUMMED, **AS_IS}

#: The label of a summed chunk's count question.
COUNT_LABEL = "series_count_summed"
COUNT_STEM = "series-count-summed"

# --- The flow-control group (llm-d-router pkg/epp/metrics/llm_d_router_metrics.go) ---

#: recording.yaml key: the first data day recorded with the flow-control group.
FLOW_FROM_KEY = "flow_control_from"
FLOW_QUEUE = "llm_d_epp_flow_control_request_queue_duration_seconds"
#: Summed over fairness_id: they carry it.
FLOW_SUMMED: dict[str, str] = {
    **{f"{FLOW_QUEUE}_{part}": "namespace" for part in _PARTS},
    "llm_d_epp_flow_control_queue_size": "namespace",
}
#: Asked as they are: no per-caller label.
FLOW_AS_IS: dict[str, str] = {
    "llm_d_epp_flow_control_requests_total": "namespace",
    "llm_d_epp_flow_control_detector_saturation": "namespace",
    "llm_d_epp_flow_control_capacity_utilization_requests": "namespace",
}
FLOW_METRICS: dict[str, str] = {**FLOW_SUMMED, **FLOW_AS_IS}
FLOW_COUNT_LABEL = "series_count_flow_control"
FLOW_COUNT_STEM = "series-count-flow-control"
#: The day's record of where the flow-control group was asked, and why.
FLOW_RECORD = "flow-control.json"
#: Above this many flow-control series a day (every namespace), the back-fill
#: stops and asks the owner: about twice the EPP histogram group.
FLOW_SERIES_ASK = 20000

#: The groups by name: (start key, count label, count file stem).
GROUPS = {
    "epp-histograms": (FROM_KEY, COUNT_LABEL, COUNT_STEM),
    "flow-control": (FLOW_FROM_KEY, FLOW_COUNT_LABEL, FLOW_COUNT_STEM),
}


def start_day(workspace: Path, key: str) -> Optional[date]:
    """A group's first data day from recording.yaml, or None."""
    import yaml
    path = Path(workspace) / "recording.yaml"
    if not path.is_file():
        return None
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    value = cfg.get(key)
    return None if value in (None, "") else date.fromisoformat(str(value))


def summed_from(workspace: Path) -> Optional[date]:
    """The first data day recorded with the summed exports, or None."""
    return start_day(workspace, FROM_KEY)


def flow_control_from(workspace: Path) -> Optional[date]:
    """The first data day recorded with the flow-control group, or None."""
    return start_day(workspace, FLOW_FROM_KEY)


def applies(workspace: Path, day: date) -> bool:
    """Is the day recorded with the summed exports by the daily run?"""
    first = summed_from(workspace)
    return first is not None and day >= first


def flow_applies(workspace: Path, day: date) -> bool:
    """Is the day recorded with the flow-control group by the daily run?"""
    first = flow_control_from(workspace)
    return first is not None and day >= first


def flow_metrics_for(raw: Optional[Mapping[str, str]]) -> dict[str, str]:
    """The flow-control list for a namespace, without the metrics it exports raw."""
    raw = raw or {}
    return {name: label for name, label in FLOW_METRICS.items() if name not in raw}


def metrics_for(raw: Optional[Mapping[str, str]]) -> dict[str, str]:
    """The summed list for a namespace, without the metrics it exports raw."""
    raw = raw or {}
    return {name: label for name, label in METRICS.items() if name not in raw}


def is_summed_query(query: str) -> bool:
    return query.lstrip().startswith(f"sum without ({DROP_LABEL})")


def _as_is(name: str) -> bool:
    return name in AS_IS or name in FLOW_AS_IS


def export_query(name: str, label: str, namespace: str) -> str:
    if _as_is(name):
        return f'{name}{{{label}="{namespace}"}}'
    return f'sum without ({DROP_LABEL}) ({name}{{{label}="{namespace}"}})'


def _names_regex(names: list[str]) -> str:
    return "^(" + "|".join(re.escape(n).replace("\\:", ":") for n in names) + ")$"


def count_query(metrics: Mapping[str, str], namespace: str) -> str:
    """One question: the series each metric name will give, as asked. The
    name is copied into a `metric` label first, so two metrics with the same
    other labels stay apart (a sum drops `__name__`)."""
    parts = []
    for label in sorted(set(metrics.values())):
        for names, summed_part in (
                (sorted(n for n, lab in metrics.items() if lab == label and not _as_is(n)), True),
                (sorted(n for n, lab in metrics.items() if lab == label and _as_is(n)), False)):
            if not names:
                continue
            sel = (f'label_replace({{__name__=~"{_names_regex(names)}", {label}="{namespace}"}}, '
                   f'"metric", "$1", "__name__", "(.+)")')
            if summed_part:
                sel = f"sum without ({DROP_LABEL}) ({sel})"
            parts.append(f"count by (metric) ({sel})")
    return " or ".join(parts)


def count_path(folder: Path, namespace: str, qualified: bool, stem: str = COUNT_STEM) -> Path:
    return Path(folder) / (f"{stem}.{namespace}.json" if qualified else f"{stem}.json")
