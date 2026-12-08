"""Shared records for the Phase 0a recorder.

Two halves meet here:

- `lists.py` turns each detector's dry-run output into `Question`s for one
  fixed moment. It touches no network.
- `record.py` asks each `Question` once and writes one `Reply` per question.

One snapshot folder per data day: `<workspace>/snapshots/<snap_id>/`, where
`snap_id` is the data day as `YYYY-MM-DD` (named by data time, never by clock
time).

    questions.jsonl     one Question per line, in the order they will be asked
    replies/replies.jsonl  one Reply per line (one file format for all tools)
    config-used/        copies of the rule and config files the lists came from
    manifest.json       see Manifest

Every line names its pool, or `_cluster` for things that span pools.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

CLUSTER = "_cluster"

Tool = Literal["rule_pack", "peer_group", "headroom", "extra"]
Kind = Literal["instant", "range"]


@dataclass(frozen=True)
class Question:
    tool: Tool
    label: str                 # stable per tool, e.g. rule ID + query role
    query: str                 # PromQL text exactly as the tool would send it
    kind: Kind
    time: Optional[str] = None     # RFC3339 UTC, for instant queries
    start: Optional[str] = None    # RFC3339 UTC, for range queries
    end: Optional[str] = None
    step: Optional[str] = None     # e.g. "300s"
    pool: str = CLUSTER            # pool ID, or "_cluster"

    def key(self) -> str:
        """Identity of a question within one snapshot."""
        return f"{self.tool}\x1f{self.label}\x1f{self.query}\x1f{self.time or ''}" \
               f"\x1f{self.start or ''}\x1f{self.end or ''}\x1f{self.step or ''}"


@dataclass
class Reply:
    question: Question
    captured_at: str           # RFC3339 UTC wall-clock time the reply arrived
    ok: bool
    http_status: Optional[int] = None
    body: Optional[Any] = None     # the raw Prometheus JSON reply, untouched
    error: Optional[str] = None    # set when ok is False; never empty then
    elapsed_s: Optional[float] = None


@dataclass
class Manifest:
    snap_id: str
    cluster_id: str
    pools: list[str]
    moment: str                    # the fixed instant every question asks about
    captured_from: Optional[str] = None
    captured_to: Optional[str] = None
    prometheus_version: Optional[str] = None
    variables: dict[str, str] = field(default_factory=dict)
    partial_7d: bool = False       # 7-day questions reached past retention
    not_collected: list[dict[str, str]] = field(default_factory=list)  # {what, why}
    files: dict[str, str] = field(default_factory=dict)  # relpath -> sha256


def to_json(obj: Any) -> str:
    """One compact, stable JSON line."""
    if dataclasses.is_dataclass(obj):
        obj = dataclasses.asdict(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def question_from_dict(d: dict[str, Any]) -> Question:
    return Question(**d)
