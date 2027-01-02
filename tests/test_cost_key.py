"""The GPU-hour price key names no GPU (owner's answer, 2026-12-04).

Headroom reads `cost.usd_per_gpu_hour`, and for a while still reads the old
form `cost.<gpu>_usd_per_gpu_hour`; the tick renames the old form in the
workspace's cost models, keeping the value, the comments and the layout.
Made-up temp workspaces only; the GPU names here are invented.
"""
from __future__ import annotations

import pytest
import yaml

import guide_fakes as gf
from ascender import tick, unattended
from ascender.rules import costkey
from detectors.headroom.config import PRICE_KEY, CostModel
from detectors.headroom.errors import ConfigError

OLD = """\
schema_version: 1
# The price is a round test number.
cost:
  m70_usd_per_gpu_hour: 2.50   # a public rate, not a bill
  weakest_link: true
  tier: speculative
"""


def _model(text: str) -> CostModel:
    return CostModel(yaml.safe_load(text), text)


def test_the_new_key_is_read():
    assert _model(OLD.replace("m70_usd_per_gpu_hour", "usd_per_gpu_hour")).const(PRICE_KEY) == 2.5


def test_the_old_form_is_still_read_as_the_new_key():
    m = _model(OLD)
    assert m.const(PRICE_KEY) == 2.5
    assert m.const("cost.m70_usd_per_gpu_hour") == 2.5     # the old key is still there too
    assert {w["key"] for w in m.weakest_links()} == {PRICE_KEY}


def test_the_new_key_wins_over_the_old_form():
    m = _model(OLD + "  usd_per_gpu_hour: 3.00\n")
    assert m.const(PRICE_KEY) == 3.0


def test_two_old_forms_and_no_new_key_cannot_be_told_apart():
    with pytest.raises(ConfigError, match="2 old-form GPU-hour prices"):
        _model(OLD + "  q9_usd_per_gpu_hour: 1.00\n")


def test_a_rename_changes_only_the_keys_own_line():
    new, why_not = costkey.rename_in_text(OLD)
    assert why_not is None
    assert new == OLD.replace("  m70_usd_per_gpu_hour: 2.50", "  usd_per_gpu_hour: 2.50")
    assert costkey.rename_in_text(new) == (new, None)          # nothing left to do


@pytest.mark.parametrize("text, why", [
    (OLD + "  usd_per_gpu_hour: 3.00\n", "both"),
    (OLD + "  q9_usd_per_gpu_hour: 1.00\n", "2 old-form price keys"),
    # The same words on two lines (one in another section): which is the key?
    (OLD + "other:\n  m70_usd_per_gpu_hour: 9\n", "could not be found for sure"),
])
def test_a_file_ascender_cannot_be_sure_of_is_left_as_it_is(text, why):
    new, why_not = costkey.rename_in_text(text)
    assert new == text and why in why_not


def test_text_with_no_price_or_bad_yaml_is_left_quietly():
    assert costkey.rename_in_text("cost: {weakest_link: true}\n") == (
        "cost: {weakest_link: true}\n", None)
    assert costkey.rename_in_text("cost: [\n") == ("cost: [\n", None)


@pytest.fixture
def w(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return gf.Workspace(tmp_path / "ws")


def test_the_tick_renames_the_key_in_the_workspace_once(w):
    folder = w.root / "cost-models"
    folder.mkdir(exist_ok=True)
    (folder / "oak.yaml").write_text(OLD)
    (folder / "elm.yaml").write_text(OLD + "  usd_per_gpu_hour: 3.00\n")

    def snap(ws, *, confirm, no_kube, out):
        return 0

    # Without --confirm the tick only says what it would do: nothing is written.
    out: list[str] = []
    tick.run(w.root, snapshot_run=snap, out=out.append)
    assert (folder / "oak.yaml").read_text() == OLD

    out = []
    tick.run(w.root, confirm=True, snapshot_run=snap, out=out.append)
    assert ("Cost model cost-models/oak.yaml: the GPU-hour price key is now "
            "cost.usd_per_gpu_hour (the value is kept).") in out
    assert any(line.startswith("Cost model cost-models/elm.yaml: left as it is, since it has "
                               "both") for line in out)
    assert "usd_per_gpu_hour: 2.50   # a public rate" in (folder / "oak.yaml").read_text()

    out = []
    tick.run(w.root, confirm=True, snapshot_run=snap, out=out.append)
    assert not [line for line in out if "cost-models/oak.yaml" in line]
    # One event for the file renamed, with its hashes, so the hand-edit
    # check does not take the tick's write for a hand edit (issue #426).
    from ascender import ledger, owner_files, report
    evs = [e for e in ledger.read(ledger.workspace_events(w.root))
           if e["kind"] == costkey.RENAMED]
    assert costkey.RENAMED in report.EVENT_KINDS
    assert len(evs) == 1 and evs[0]["source"] == "tick" and evs[0]["pool_id"] == "oak"
    assert evs[0]["detail"][owner_files.KEY] == [{
        "file": "cost-models/oak.yaml", "sha256_before": owner_files.sha(OLD.encode()),
        "sha256_after": owner_files.sha((folder / "oak.yaml").read_bytes())}]
    [got] = [f for f in owner_files.check(w.root, evs) if f["file"] == "cost-models/oak.yaml"]
    assert got["state"] == owner_files.SAME
