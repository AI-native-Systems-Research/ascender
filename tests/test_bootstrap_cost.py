"""`ascender bootstrap cost`: a pool's drafted cost model, with the values
the owner gives, written to cost-models/<pool>.yaml on the owner's yes
(setup step E). With its fit and its baselines file, that is what makes a
pool watched (ascender/pool_state.py).

Made-up workspaces in temp folders, with made-up drafts in the layout
`ascender rules cost-draft` writes. Nothing is sent.
"""
from __future__ import annotations

import json

import pytest
import yaml

import phase8_fakes as f8
from ascender import cli, ledger, pool_state, report, unattended
from ascender.bootstrap import cost
from detectors.core import facts

WHO = "Robin"
POOLS = ("maple", "oak", "elm")
DAY = "2026-09-20"
DRAFT = {
    "schema_version": 1,
    "fleet": {"gpu_model": "made-up-gpu", "gpus_per_pod": None, "servers": 4,
              "provenance": "made up", "tier": "measured"},
    "cost": {"usd_per_gpu_hour": None, "weakest_link": True, "tier": "speculative",
             "OWNER": "this pool's GPU-hour price"},
    "pinned_config": {"stale_after_days": 90, "values": {
        "engine_ttl": {"value": None, "OWNER": "give the value and the date"}}},
    "windows": {"window_hours": 24, "lookback_hours": 24, "guard_window_days": 7,
                "absent_window_hours": 24},
    "output": {"default_mode": "tokens_only", "why": "no price yet"},
}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(yaml.safe_dump(f8.CLUSTER, sort_keys=False))
    for pid in POOLS:
        _draft(w, pid, DAY)
    return w


def _draft(ws, pid, day, doc=None):
    d = ws / "rules" / "drafts" / f"onboard-{pid}-{day}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "cost-model.yaml").write_text("# DRAFT, made up\n" + yaml.safe_dump(
        doc or DRAFT, sort_keys=False))


def _yes(ws, pid, sets=(), **kw):
    p = cost.plan(ws, pid, sets)
    kw.setdefault("digest", p["code"])
    kw.setdefault("who", WHO)
    kw.setdefault("quote", f"yes, {p['code']}")
    kw.setdefault("environ", {})
    return cost.write(ws, pid, sets, **kw)


def _files(ws):
    return {str(p.relative_to(ws)): p.read_bytes() for p in sorted(ws.rglob("*")) if p.is_file()}


def test_empty_values_are_named_by_their_path():
    assert cost.empty_values(DRAFT) == ["fleet.gpus_per_pod", "cost.usd_per_gpu_hour",
                                        "pinned_config.values.engine_ttl"]


def test_the_preview_shows_the_file_and_writes_nothing(ws, capsys):
    before = _files(ws)
    argv = ["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple", "--set",
            "cost.usd_per_gpu_hour=2.5"]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    p = cost.plan(ws, "maple", ["cost.usd_per_gpu_hour=2.5"])
    assert f"short code: {p['code']}" in out
    assert "--- cost-models/maple.yaml" in out
    # Each value still empty, with what headroom leaves out while it is
    # (issue #19): headroom runs either way.
    assert "2 value(s) still empty. Each is yours to give" in out
    assert "headroom runs either way" in out
    assert ("  fleet.gpus_per_pod: no GPU-second or dollar figure for HL-002" in out)
    assert ("  pinned_config.values.engine_ttl: it is listed as not given and never "
            "checked for staleness; HL-004 says the TTL is not known") in out
    assert "issue #19" not in out and "stops a real headroom run" not in out
    assert "must be given" not in out
    assert "filled in from your answers: cost.usd_per_gpu_hour" in out
    assert "--set output.default_mode=tokens_and_dollars" in out    # price given, mode not
    # The yes command it prints runs as shown: the workspace and the values are in it.
    assert (f"ascender bootstrap cost approve --workspace {ws} --pool maple --set "
            f"cost.usd_per_gpu_hour=2.5 --digest {p['code']}") in out
    assert _files(ws) == before


def test_the_yes_writes_the_draft_with_the_owners_values(ws):
    sets = ["cost.usd_per_gpu_hour=2.5", "pinned_config.values.engine_ttl=30m",
            "pinned_config.values.engine_ttl.verified_on=2026-09-19",
            "fleet.gpus_per_pod=8"]
    res = _yes(ws, "maple", sets)
    assert res["state"] == "written"
    doc = yaml.safe_load(facts.cost_model_path(ws, "maple").read_text())
    assert doc["cost"]["usd_per_gpu_hour"] == 2.5
    assert doc["pinned_config"]["values"]["engine_ttl"]["value"] == "30m"
    assert doc["pinned_config"]["values"]["engine_ttl"]["verified_on"] == "2026-09-19"
    assert doc["fleet"]["gpus_per_pod"] == 8 and doc["fleet"]["servers"] == 4
    assert cost.empty_values(doc) == []
    ev = [json.loads(line) for line in ledger.workspace_events(ws).read_text().splitlines()]
    assert [e["kind"] for e in ev] == [cost.WRITTEN]
    assert ev[0]["who"] == WHO and ev[0]["pool_id"] == "maple"
    assert ev[0]["detail"]["set"] == [s.split("=")[0] for s in sets]
    assert ev[0]["detail"]["still_empty"] == []
    assert cost.WRITTEN in report.EVENT_KINDS
    # Run again: the file is there, and it is never replaced.
    kept = facts.cost_model_path(ws, "maple").read_bytes()
    assert cost.plan(ws, "maple")["state"] == "there"
    assert cost.write(ws, "maple", digest="0" * 12, who=WHO, quote="yes",
                      environ={})["state"] == "already"
    assert facts.cost_model_path(ws, "maple").read_bytes() == kept


def test_values_left_empty_stay_empty(ws):
    _yes(ws, "oak")
    doc = yaml.safe_load(facts.cost_model_path(ws, "oak").read_text())
    assert doc["cost"]["usd_per_gpu_hour"] is None
    assert doc["output"]["default_mode"] == "tokens_only"


def _old_draft(ws, pid="maple"):
    """A draft from before headroom's settings were drafted: they are empty."""
    old = json.loads(json.dumps(DRAFT))
    old["pinned_config"]["stale_after_days"] = None
    old["windows"]["lookback_hours"] = None
    _draft(ws, pid, DAY, old)


def test_headroom_settings_left_empty_are_not_written(ws, capsys):
    """Issue #10: headroom cannot run on a cost model that leaves its own
    settings empty, so one is never written that way."""
    _old_draft(ws)
    p = cost.plan(ws, "maple")
    assert p["settings_wrong"] == {"windows.lookback_hours": "empty",
                                   "pinned_config.stale_after_days": "empty"}
    assert cli.main(["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple"]) == 0
    out = capsys.readouterr().out
    assert "must be given before it can be written" in out
    assert "--set windows.lookback_hours=24 --set pinned_config.stale_after_days=90" in out
    # The optional values are counted apart from the required ones.
    assert "3 value(s) still empty. Each is yours to give" in out
    assert "  fleet.gpus_per_pod: no GPU-second" in out
    assert "  windows.lookback_hours:" not in out
    # No short code: a yes for a file `write` refuses is no use.
    assert "\nshort code:" not in out and "approve" not in out
    assert "no short code: this file cannot be written" in out
    assert ("ascender bootstrap cost --workspace" in out
            and "--pool maple --set windows.lookback_hours=24 "
                "--set pinned_config.stale_after_days=90" in out)
    before = _files(ws)
    with pytest.raises(cost.CostError, match="headroom setting.*nothing was written"):
        _yes(ws, "maple")
    assert _files(ws) == before
    sets = ["windows.lookback_hours=24", "pinned_config.stale_after_days=90"]
    assert _yes(ws, "maple", sets)["state"] == "written"
    doc = yaml.safe_load(facts.cost_model_path(ws, "maple").read_text())
    assert doc["windows"]["lookback_hours"] == 24
    assert doc["pinned_config"]["stale_after_days"] == 90


def test_a_wrong_setting_is_offered_its_fix_and_a_missing_one_a_hand_edit(ws, capsys):
    """--set gives a value the draft holds, a wrong one too; a key the draft
    does not hold at all is edited by hand (or the draft made again)."""
    for change, offered in ((lambda d: d["windows"].update(lookback_hours="24h"), True),
                            (lambda d: d["windows"].pop("lookback_hours"), False)):
        doc = yaml.safe_load(yaml.safe_dump(DRAFT))
        change(doc)
        _draft(ws, "maple", "2026-11-16", doc)
        assert cli.main(["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple"]) == 0
        out = capsys.readouterr().out
        assert "no short code" in out and "\nshort code:" not in out
        assert ("--set windows.lookback_hours=24" in out) is offered, out
        assert ("edit the draft by hand" in out) is not offered


@pytest.mark.parametrize("raw", ["0", "-1", "1.5", "true", "a day"])
def test_a_headroom_setting_is_a_whole_number(ws, raw):
    _old_draft(ws)
    with pytest.raises(cost.CostError, match="whole number above 0"):
        cost.plan(ws, "maple", [f"windows.lookback_hours={raw}"])


@pytest.mark.parametrize("kw,word", [
    ({"digest": "0" * 12}, "short code"),
    ({"quote": ""}, "the owner's own words"),
    ({"who": "agent"}, "not a person"),
    ({"who": ""}, "say who"),
])
def test_no_yes_no_write(ws, kw, word):
    before = _files(ws)
    with pytest.raises(cost.CostError, match=word):
        _yes(ws, "maple", **kw)
    assert _files(ws) == before


def test_a_plain_yes_writes_and_the_event_says_so(ws):
    """Issue #418: --digest names the version; the words need not hold it."""
    assert _yes(ws, "maple", quote="yes, go ahead")["state"] == "written"
    ev = [json.loads(line) for line in ledger.workspace_events(ws).read_text().splitlines()]
    assert ev[0]["detail"]["reply_has_code"] is False


def test_a_yes_for_other_values_writes_nothing(ws):
    code = cost.plan(ws, "maple", ["cost.usd_per_gpu_hour=2.5"])["code"]
    before = _files(ws)
    with pytest.raises(cost.CostError, match="short code"):
        cost.write(ws, "maple", ["cost.usd_per_gpu_hour=25"], digest=code, who=WHO,
                   quote=f"yes {code}", environ={})
    assert _files(ws) == before


def test_refused_unattended(ws, monkeypatch, capsys):
    p = cost.plan(ws, "maple")
    before = _files(ws)
    with pytest.raises(unattended.Refused):
        _yes(ws, "maple", environ={unattended.ENV: "1"})
    monkeypatch.setenv(unattended.ENV, "1")
    rc = cli.main(["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple", "approve",
                   "--digest", p["code"], "--who", WHO, "--quote", f"yes {p['code']}"])
    assert rc == 2 and capsys.readouterr().out.startswith("REFUSED:")
    assert _files(ws) == before


@pytest.mark.parametrize("item,word", [
    ("cost.no_such_key=1", "the draft has no cost.no_such_key"),
    ("cost.OWNER=mine", "not a note"),
    ("pinned_config.values=1", "a group of values"),
    ("cost.usd_per_gpu_hour=[1, 2]", "give one value"),
    ("cost.usd_per_gpu_hour=null", "give one value"),
    ("cost.usd_per_gpu_hour=", "give a value"),
    ("cost.usd_per_gpu_hour", "KEY=VALUE"),
    # A date that is not a real day: refused in words, never a traceback.
    ("pinned_config.values.engine_ttl.verified_on=2026-02-30", "YYYY-MM-DD"),
    ("pinned_config.values.engine_ttl.verified_on=2026-13-01", "YYYY-MM-DD"),
    # An owner's value headroom reads but could not use (it would read it
    # as not given, or, for the mode, stop every run).
    ("output.default_mode=dollars", "not tokens_only or tokens_and_dollars"),
    ("cost.usd_per_gpu_hour=$2.50", "not a number of 0 or more"),
    ("cost.usd_per_gpu_hour=-3", "not a number of 0 or more"),
    ("fleet.gpus_per_pod=0", "not a number above 0"),
    ("fleet.gpus_per_pod=eight", "not a number above 0"),
])
def test_a_wrong_value_stops_on_one_line(ws, capsys, item, word):
    before = _files(ws)
    rc = cli.main(["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple",
                   "--set", item])
    out = capsys.readouterr().out
    assert rc == 1 and out.startswith("STOPPED:") and word in out, out
    assert len(out.strip().splitlines()) == 1
    assert _files(ws) == before


def test_the_same_value_twice_stops(ws):
    with pytest.raises(cost.CostError, match="twice"):
        cost.plan(ws, "maple", ["cost.usd_per_gpu_hour=1", "cost.usd_per_gpu_hour=2"])


def test_no_draft_or_no_such_pool_stops(ws, capsys):
    rc = cli.main(["bootstrap", "cost", "--workspace", str(ws), "--pool", "birch"])
    assert rc == 1 and "not in cluster.yaml" in capsys.readouterr().out
    for d in (ws / "rules" / "drafts").iterdir():
        (d / "cost-model.yaml").unlink()
    rc = cli.main(["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple"])
    assert rc == 1 and "`ascender rules cost-draft --pool maple`" in capsys.readouterr().out


def test_the_newest_draft_is_read(ws):
    newer = json.loads(json.dumps(DRAFT))
    newer["fleet"]["servers"] = 6
    _draft(ws, "maple", "2026-09-21", newer)
    p = cost.plan(ws, "maple")
    assert p["draft"] == "rules/drafts/onboard-maple-2026-09-21/cost-model.yaml"
    assert yaml.safe_load(p["text"])["fleet"]["servers"] == 6


def test_with_its_fit_and_baselines_the_pool_is_watched(ws):
    (ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(
        {"schema": "fitted/1", "pools": {p: {"rules": {}} for p in POOLS}}))
    for p in POOLS:
        f = ws / "baselines" / p / "rule-pack.yaml"
        f.parent.mkdir(parents=True)
        f.write_text(f"schema: baselines/1\npool: {p}\nrules: {{}}\n")
    assert pool_state.pool_state(ws, "maple").missing == ("cost model",)
    for p in POOLS:
        _yes(ws, p)
    assert all(pool_state.pool_state(ws, p).watched for p in POOLS)


def test_the_command_needs_every_part_of_the_yes(ws, capsys):
    base = ["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple"]
    assert cli.main([*base, "approve", "--digest", "x"]) == 2
    assert "needs --digest" in capsys.readouterr().out
    assert cli.main([*base, "--who", WHO]) == 2
    assert "go with `ascender bootstrap cost approve`" in capsys.readouterr().out
    assert not (ws / "cost-models").exists()


def test_the_old_yes_form_writes_nothing_and_names_the_new_one(ws, capsys):
    """Issue #418 part 2c: the yes has its own first words, so an ask rule
    in the agent tool can match it and never the preview."""
    p = cost.plan(ws, "maple")
    base = ["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple"]
    before = _files(ws)
    assert cli.main([*base, "--write", "--digest", p["code"], "--who", WHO,
                     "--quote", "yes"]) == 2
    out = capsys.readouterr().out
    assert "nothing was written" in out and "`ascender bootstrap cost approve ...`" in out
    assert _files(ws) == before
    assert cli.main(["bootstrap", "cost", "approve", *base[2:], "--digest", p["code"],
                     "--who", WHO, "--quote", "yes"]) == 0
    assert (ws / "cost-models" / "maple.yaml").exists()


# --------------------------------------------------------------------------- #
# Issue #19: what each empty value costs, and the --set checks it needs.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("item, says", [
    ("nixl_expiry.reprefills_per_expiry=0", "not a number above 0"),
    ("nixl_expiry.reprefills_per_expiry=many", "not a number"),
    ("request_waste.wasted_prefill_fraction=1.5", "not a number from 0 to 1"),
])
def test_a_per_entry_setting_headroom_cannot_use_is_refused(item, says):
    doc = {"nixl_expiry": {"reprefills_per_expiry": 1.0},
           "request_waste": {"wasted_prefill_fraction": 0.5}}
    with pytest.raises(cost.CostError, match=says):
        cost._set(doc, item)
    assert cost._set(doc, "nixl_expiry.reprefills_per_expiry=2") == \
        "nixl_expiry.reprefills_per_expiry"
    assert doc["nixl_expiry"]["reprefills_per_expiry"] == 2


@pytest.mark.parametrize("pair", [
    {"value": None, "verified_on": None, "OWNER": "give it"},    # the draft now
    {"value": None, "OWNER": "give it"},                          # an older draft
])
def test_a_pinned_value_and_its_date(pair):
    doc = {"pinned_config": {"values": {"engine_ttl": dict(pair)}}}
    assert cost.empty_values(doc) == ["pinned_config.values.engine_ttl"]
    cost._set(doc, "pinned_config.values.engine_ttl=-1")
    # Given, its date is the one value still empty.
    assert cost.empty_values(doc) == ["pinned_config.values.engine_ttl.verified_on"]
    for bad in ("Dec 1", "2026-1-5", "TODO", "2026-02-30", "2026-13-01"):
        with pytest.raises(cost.CostError, match="YYYY-MM-DD"):
            cost._set(doc, f"pinned_config.values.engine_ttl.verified_on={bad}")
    cost._set(doc, "pinned_config.values.engine_ttl.verified_on=2026-09-19")
    assert doc["pinned_config"]["values"]["engine_ttl"]["verified_on"] == "2026-09-19"
    assert cost.empty_values(doc) == []


def test_the_dollar_note_asks_for_the_throughput_too():
    doc = {"cost": {"usd_per_gpu_hour": 2.5},
           "throughput": {"prefill_tokens_per_gpu_second": None},
           "output": {"default_mode": "tokens_only"}}
    [note] = cost._price_note(doc)
    assert "throughput.prefill_tokens_per_gpu_second" in note and "both are given" in note
    doc["throughput"]["prefill_tokens_per_gpu_second"] = 1000
    [note] = cost._price_note(doc)
    assert "throughput" not in note


@pytest.mark.parametrize("verified_on", [None, "", "2026/09/19", "2026-02-30", "TODO"])
def test_an_undated_value_is_listed_as_headroom_reads_it(verified_on):
    """empty_values lists a given value's date whenever headroom reads it as
    undated (config.verified_date), not only when it is missing."""
    from detectors.headroom.config import verified_date
    doc = {"pinned_config": {"values": {"engine_ttl": {
        "value": -1, "verified_on": verified_on, "OWNER": "give it"}}}}
    assert verified_date(verified_on) is None
    assert cost.empty_values(doc) == ["pinned_config.values.engine_ttl.verified_on"]


@pytest.mark.parametrize("item", [
    "output.default_mode=tokens_and_dollars", "output.default_mode=tokens_only",
    "cost.usd_per_gpu_hour=0", "cost.usd_per_gpu_hour=2.5",
    "throughput.prefill_tokens_per_gpu_second=2600", "fleet.gpus_per_pod=8",
])
def test_an_owners_value_headroom_can_use_is_taken(item):
    doc = {"output": {"default_mode": "tokens_only"}, "cost": {"usd_per_gpu_hour": None},
           "throughput": {"prefill_tokens_per_gpu_second": None},
           "fleet": {"gpus_per_pod": None}}
    assert cost._set(doc, item) == item.split("=")[0]


@pytest.mark.parametrize("item", ["cost.tier=Measured", "cost.tier=guess", "cost.tier=1",
                                  "throughput.decode_tier=fast"])
def test_a_tier_that_is_not_one_is_refused(item):
    """A tier headroom would read as speculative is never written."""
    doc = {"cost": {"tier": "speculative"},
           "throughput": {"tier": "speculative", "decode_tier": "modeled"}}
    with pytest.raises(cost.CostError, match="a tier is measured, modeled or speculative"):
        cost._set(doc, item)
    assert doc["cost"]["tier"] == "speculative"
    assert doc["throughput"]["decode_tier"] == "modeled"
    assert cost._set(doc, "cost.tier=measured") == "cost.tier"
    assert doc["cost"]["tier"] == "measured"


@pytest.mark.parametrize("raw", ["0", "-5", "fast", "true"])
def test_a_throughput_headroom_cannot_use_is_refused(raw):
    doc = {"throughput": {"prefill_tokens_per_gpu_second": None}}
    with pytest.raises(cost.CostError, match="not a number above 0"):
        cost._set(doc, f"throughput.prefill_tokens_per_gpu_second={raw}")
    assert doc["throughput"]["prefill_tokens_per_gpu_second"] is None


def test_a_hand_edited_value_headroom_cannot_use_is_named_in_the_preview(ws, capsys):
    import copy
    doc = copy.deepcopy(DRAFT)
    doc["fleet"]["gpus_per_pod"] = 0
    doc["nixl_expiry"] = {"reprefills_per_expiry": -1}
    _draft(ws, "maple", "2099-01-01", doc)
    p = cost.plan(ws, "maple")
    assert set(p["unusable"]) == {"fleet.gpus_per_pod", "nixl_expiry.reprefills_per_expiry"}
    cli.main(["bootstrap", "cost", "--workspace", str(ws), "--pool", "maple"])
    out = capsys.readouterr().out
    assert "headroom cannot use fleet.gpus_per_pod" in out
    assert "HL-004-nixl-expiry is skipped" in out
