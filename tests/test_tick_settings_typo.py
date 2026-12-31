"""A typo in a hand-edited settings file of one daily check stops that
check only. The tick still goes through the day, says which file and line,
and writes the day's view. Made-up temp workspaces only: no cluster, no
network, no program started."""
from __future__ import annotations

import pytest

import guide_fakes as gf
import phase3_fakes as fk
from ascender import routers, shape, stalls, tick, tiers, unattended

AT = "2026-11-23T10:00:00Z"
DAY = "2026-11-14"
CALM = {"oak": (1e4, 5.0), "elm": (1e4, 5.0), "pine": (1e4, 5.0)}
# a flow list that is never closed: not valid YAML, its problem is on line 3
TYPO = "pools:\n  oak: {levels: [\n"


@pytest.fixture
def w(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return gf.Workspace(tmp_path / "ws")


@pytest.mark.parametrize("mod, error, check", [
    (shape, shape.ShapeError, "shape check"),
    (tiers, tiers.TierError, "tier check"),
    (routers, routers.RouterError, "router check"),
    (stalls, stalls.StallError, "stall check"),
])
def test_a_typo_in_a_checks_settings_stops_only_that_check(w, mod, error, check):
    fk.write_day(w.root, DAY, errors=CALM)
    (w.root / mod.CONFIG).write_text(TYPO, encoding="utf-8")
    with pytest.raises(error, match=rf"^{mod.CONFIG} is not valid YAML \(line 3\)$"):
        mod.load_config(w.root)
    out: list[str] = []
    tick.run(w.root, snapshots=[DAY], at=AT, out=out.append)
    assert f"  {check}: STOPPED: {mod.CONFIG} is not valid YAML (line 3)" in out
    assert f"  problem: {check}: {mod.CONFIG} is not valid YAML (line 3)" in out
    assert (w.root / "views" / f"{DAY}.md").is_file()
    assert DAY in tick.ticked(w.root)
