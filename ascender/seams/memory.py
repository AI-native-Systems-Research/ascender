"""Memory: what the loop already knows (design, "Memory"; plan Phase 4).

Two kinds, kept apart:

1. **The case ledger**, for exact lookups: "have we looked at this?" Local
   version: the case folders (ascender.cases.store) and their events.
2. **Knowledge facts**, lessons in plain words for an agent's context, in
   Hive's format: one markdown file per fact under `knowledge/generic/`
   and `knowledge/cluster/`. Only approved facts are given out: the file
   says `state: approved`, passes the check, and the owner's approval
   event names its bytes (ascender.knowledge, Phase 8). A generic fact
   (first tag `generic`) holds on any cluster (Q16, Q17); a cluster fact
   (first tag `cluster:<id>`) only on its own cluster. `for_case` also
   matches the case's components and conditions.

A Hive version would read beads, with the same knowledge files as a
`git_sources` entry.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Protocol

import yaml

from ascender.cases import store

KNOWLEDGE = "knowledge"


class Memory(Protocol):
    def looked_at(self, pool_id: str, *, fingerprints: Iterable[str] = (),
                  label: Optional[str] = None) -> list[dict[str, Any]]: ...
    def facts(self, cluster_id: str, *, repo: Optional[str] = None,
              tags: Iterable[str] = ()) -> list[dict[str, Any]]: ...
    def for_case(self, case: Mapping[str, Any]) -> dict[str, Any]: ...


def read_fact(path: Path) -> Optional[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return None
    try:
        _, head, body = text.split("---\n", 2)
        meta = yaml.safe_load(head) or {}
    except (ValueError, yaml.YAMLError):
        return None
    if not isinstance(meta, Mapping):
        return None
    return dict(meta, body=body.strip(), path=str(path))


class LocalMemory:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)

    def looked_at(self, pool_id, *, fingerprints=(), label=None):
        """Every case of the pool, open or closed, that holds one of these
        signal fingerprints or has this cause label, with how it ended."""
        fps = set(fingerprints)
        out = []
        for c in store.LocalWorkQueue(self.workspace).all():
            if c["pool_id"] != pool_id and pool_id not in (c.get("also_pools") or []):
                continue
            hit = sorted(fps & store.fingerprints(c))
            if hit or (label and c.get("cause_label") == label):
                out.append({"case_id": c["case_id"], "status": c["status"],
                            "stage": c["stage"], "closed": c.get("closed"),
                            "verdict": (c.get("verdict") or {}).get("level"),
                            "matched": hit or ["cause label"]})
        return out

    def facts(self, cluster_id, *, repo=None, tags=()):
        """Approved facts that hold here: generic ones, and this cluster's."""
        from ascender import knowledge
        return [{"title": r["title"], "type": r["type"], "tags": r["tags"],
                 "source": r["source"], "path": r["path"]}
                for r in knowledge.given(self.workspace, cluster_id, repo=repo, tags=tags)]

    def for_case(self, case):
        """The facts an agent on this case is given (cluster, components,
        conditions), each with the conditions the case does not state."""
        from ascender import knowledge
        return knowledge.for_case(self.workspace, case)


def local(workspace: Path) -> Memory:
    return LocalMemory(workspace)
