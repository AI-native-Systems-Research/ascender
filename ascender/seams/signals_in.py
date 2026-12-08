"""Signals in: where a day's signals come from.

Local version: built from the snapshot's verdict outputs and goal check
(ascender.signals), written to `signals/<snap-id>.json`. A Crux version
would publish the same records to a lane, with pointers to the evidence.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from ascender import signals


class SignalsIn(Protocol):
    def signals_for(self, snapshot_id: str) -> dict[str, Any]:
        """Every signal of one snapshot, recorded where the loop keeps them."""
        ...


class LocalSignalsIn:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)

    def signals_for(self, snapshot_id: str) -> dict[str, Any]:
        doc = signals.build(self.workspace, snapshot_id)
        signals.write(self.workspace, doc)
        return doc


def local(workspace: Path) -> SignalsIn:
    return LocalSignalsIn(workspace)
