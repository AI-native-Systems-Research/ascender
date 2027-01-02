"""The one-time checks question (issue #192, points 5 and 6): once a week of
days with flags is stored, one inbox item shows what each of the six new
checks found and asks which open findings. Asked once. The answer sets
`turned_on:` in rules/watch-only.yaml, keeping its per-pool entries.

Made-up workspaces in temp folders: a made-up cluster.yaml and hand-made
signals/<day>.json files. Nothing is sent and no program is started.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import phase8_fakes as f8
from ascender import checks_answer, checks_review as cr, inbox, ledger, report, shape, \
    signals, tick, unattended
from ascender.bootstrap import files as bfiles
from ascender.cases import apply as apply_mod, stages
from detectors.core import scope

WHO = "Avery"
#: The real trial, kept before the fixture stubs it.
TRIAL = cr.default_band_trial
DAYS = [f"2026-03-{d:02d}" for d in range(1, 9)]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(yaml.safe_dump(f8.CLUSTER, sort_keys=False))
    # No snapshots here, so trying the default bands is faked in the tests
    # that need it; by default it finds nothing.
    monkeypatch.setattr(cr, "default_band_trial", lambda ws, cluster, days: None)
    return w


def _sig(source: str, pool: str, what: str, watch: bool = True) -> dict:
    key = {"source": source, "pool": pool, "cluster": "madeup", "what": what}
    return {"fingerprint": signals.fingerprint(key), "key": key, "source": source,
            "pool_id": pool, "what": what, "title": f"made-up {what}", "watch_only": watch}


def _flags(ws: Path, day: str, sigs=()) -> None:
    p = signals.path_for(ws, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"snapshot_id": day, "signals": list(sigs)}))


def _week(ws: Path, n: int = 7, sigs_by_day=None) -> None:
    for d in DAYS[:n]:
        _flags(ws, d, (sigs_by_day or {}).get(d, ()))


def _watch_only(ws: Path, text: str) -> None:
    (ws / "rules").mkdir(exist_ok=True)
    (ws / signals.WATCH_ONLY).write_text(text)


def _set_up_by_bootstrap(ws: Path) -> None:
    _watch_only(ws, bfiles.render_watch_only("2026-03-01"))
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        bfiles.WRITTEN, who=WHO, source="chat", cluster_id="madeup", pool_id=ledger.CLUSTER,
        detail={"written": list(bfiles.FILES)})])


def _items(ws: Path) -> list[dict]:
    return [it for it in inbox.items(ws) if it.get("kind") == cr.KIND]


# --------------------------------------------------------------------------- #
# When it is asked
# --------------------------------------------------------------------------- #


def test_the_setup_event_names_match():
    assert cr.SETUP_WRITTEN == bfiles.WRITTEN
    assert str(signals.WATCH_ONLY) == bfiles.WATCH_ONLY
    assert cr.KIND in inbox.KINDS and checks_answer.CHANGED in report.EVENT_KINDS


def test_an_existing_workspace_is_asked_once_a_week_is_stored(ws):
    _week(ws, 6)
    assert cr.ask(ws, DAYS[5]) is None
    assert cr.due(ws, DAYS[5]) == (False, "6 of 7 days with flags stored")
    _flags(ws, DAYS[6])
    iid = cr.ask(ws, DAYS[6])
    assert iid and _items(ws)[0]["item_id"] == iid
    [it] = _items(ws)
    assert it["choices"] == ["keep", "all-on", "pick"] and it["pool_id"] == ledger.CLUSTER
    # Asked once: not again on a later day, even after it is answered.
    _flags(ws, DAYS[7])
    assert cr.ask(ws, DAYS[7]) is None
    apply_mod.answer(ws, iid, choice="keep", who=WHO, source="chat", environ={})
    assert cr.ask(ws, DAYS[7]) is None and len(_items(ws)) == 1


def test_all_six_on_by_hand_is_not_asked(ws):
    _watch_only(ws, f"turned_on: [{', '.join(cr.CHECKS)}]\n")
    _week(ws)
    assert cr.ask(ws, DAYS[6]) is None


def test_a_new_workspace_gets_the_look_back(ws):
    _set_up_by_bootstrap(ws)
    _week(ws)
    iid = cr.ask(ws, DAYS[6])
    text = inbox.item_text(inbox.find_item(ws, iid))
    assert ("Setup turned slo, shape, stalls, routers on, so each opens findings, and "
            "left tiers and busy only watching") in text
    assert "**tiers** (off, only watching)" in text and "**slo** (on)" in text


# --------------------------------------------------------------------------- #
# What it shows
# --------------------------------------------------------------------------- #


def test_it_lists_what_each_check_found_on_or_watch_only(ws):
    stall = _sig("stalls", "maple", "stall-a")
    _week(ws, sigs_by_day={DAYS[1]: [stall, _sig("tiers", "oak", "tier-b")],
                           DAYS[2]: [stall, _sig("tiers", "elm", "tier-c")],
                           DAYS[3]: [_sig("rule_pack", "oak", "not-one-of-six", False)]})
    _watch_only(ws, "turned_on: [tiers]\n")
    iid = cr.ask(ws, DAYS[6])
    text = inbox.item_text(inbox.find_item(ws, iid))
    assert "**stalls** (off, only watching): 1 flag on 2 days (maple 1)" in text
    assert "**tiers** (on): 2 flags on 2 days (elm 1, oak 1)" in text
    assert "**slo** (off, only watching): no flags" in text
    assert f"{DAYS[1]} maple: made-up stall-a" in text
    assert "not-one-of-six" not in text
    assert f"({DAYS[0]} to {DAYS[6]})" in text
    assert "5 checks only watch now (slo, shape, stalls, routers, busy)" in text


def test_it_shows_what_the_default_bands_would_fire_where_no_band_is_set(ws, monkeypatch):
    _week(ws)
    doc = {"pools": {"maple": {"compare": {"dimensions": {"request_rate_peak": {"parts": {
        "all": {"fires": True, "value": 9.0, "normal": 3.0, "change": 3.0, "band": 2.0}}}}}}}}
    monkeypatch.setattr(shape, "check_day", lambda *a, **k: doc)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    trial = TRIAL(ws, cluster, DAYS[:7])
    assert trial["pools"] == ["maple", "oak", "elm"]
    assert trial["fires"] == 7 and trial["days"] == 7 and len(trial["examples"]) == 3
    text = cr.body(set(), cr.found(ws, DAYS[:7]), DAYS[:7], trial, False)
    assert "it would have fired 7 times on 7 days (7 of 7 days could be judged)" in text
    assert "maple: request_rate_peak: 9, normal 3 (x3.00, band x2" in text
    # A pool with its own bands is not tried.
    (ws / "shape.yaml").write_text("pools:\n  maple:\n    bands: {tier_mix: 0.1}\n")
    assert TRIAL(ws, cluster, DAYS[:7])["pools"] == ["oak", "elm"]
    (ws / "shape.yaml").write_text(bfiles.render_shape("2026-03-01"))
    assert TRIAL(ws, cluster, DAYS[:7]) is None


def test_a_trial_with_no_normal_yet_says_so(ws):
    _week(ws)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    trial = TRIAL(ws, cluster, DAYS[:7])          # no snapshots stored here
    assert trial["judged"] == 0 and trial["fires"] == 0 and trial["why"] is None
    text = cr.body(set(), cr.found(ws, DAYS[:7]), DAYS[:7], trial, False)
    assert "The default bands could not be tried yet: each day needs 4 of the 7" in text
    broken = dict(trial, why="made-up read error")
    text = cr.body(set(), cr.found(ws, DAYS[:7]), DAYS[:7], broken, False)
    assert "could not be tried on maple, oak, elm: made-up read error" in text


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #


def _asked(ws) -> str:
    _watch_only(ws, "pools:\n  maple:\n    - {source: rule_pack, id: made-up-rule, why: noisy}\n")
    _week(ws)
    return cr.ask(ws, DAYS[6])


def test_all_on_turns_six_on_keeping_pool_entries(ws):
    iid = _asked(ws)
    res = apply_mod.answer(ws, iid, choice="all-on", who=WHO, source="chat", environ={})
    assert signals.load_turned_on(ws) == set(cr.CHECKS)
    assert signals.load_watch_only(ws)["maple"][0]["id"] == "made-up-rule"
    assert "shape.yaml written with the default bands" in res["result"]
    config, _ = shape.load_config(ws)
    assert config[shape.DEFAULTS_KEY]["bands"] == shape.DEFAULT_BANDS
    backups = list((ws / "rules").glob("watch-only.yaml.bak-*"))
    assert len(backups) == 1 and "made-up-rule" in backups[0].read_text()
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] == checks_answer.CHANGED]
    assert ev["who"] == WHO and ev["source"] == "chat"
    assert ev["detail"]["turned_on"] == list(cr.CHECKS) and ev["detail"]["item"] == iid
    from ascender import owner_files                                     # issue #426
    assert ev["detail"][owner_files.KEY] == [
        {"file": "rules/watch-only.yaml", "sha256_before": owner_files.sha(
            backups[0].read_bytes()),
         "sha256_after": owner_files.sha((ws / "rules" / "watch-only.yaml").read_bytes())},
        {"file": "shape.yaml", "sha256_before": None,
         "sha256_after": owner_files.sha((ws / "shape.yaml").read_bytes())}]
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"


def test_pick_turns_on_only_what_value_lists(ws):
    iid = _asked(ws)
    res = apply_mod.answer(ws, iid, choice="pick", value="tiers, SLO", who=WHO,
                           source="chat", environ={})
    assert signals.load_turned_on(ws) == {"slo", "tiers"}
    assert "on now: slo, tiers" in res["result"]
    assert not (ws / "shape.yaml").exists()      # shape stays off: no shape.yaml written


def test_pick_none_turns_all_off(ws):
    _watch_only(ws, "turned_on: [slo, stalls]\n")
    assert checks_answer.set_on(ws, checks_answer.picked("none"), who=WHO,
                                source="chat")["after"] == []
    assert signals.load_turned_on(ws) == set()


def test_a_wrong_pick_or_an_unattended_answer_changes_nothing(ws):
    iid = _asked(ws)
    before = (ws / signals.WATCH_ONLY).read_text()
    with pytest.raises(stages.StageError, match="not one of"):
        apply_mod.answer(ws, iid, choice="pick", value="slo, gpus", who=WHO, source="chat",
                         environ={})
    with pytest.raises(stages.StageError, match="write `value:`"):
        apply_mod.answer(ws, iid, choice="pick", who=WHO, source="chat", environ={})
    with pytest.raises(unattended.Refused):
        checks_answer.set_on(ws, ["slo"], who=WHO, source="inbox",
                             environ={unattended.NAMES[0]: "1"})
    with pytest.raises(checks_answer.ChecksError, match="person"):
        checks_answer.set_on(ws, ["slo"], who="ascender", source="chat")
    assert (ws / signals.WATCH_ONLY).read_text() == before
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


@pytest.mark.parametrize("kw, words", [
    ({"source": "tick"}, "is not one of"),             # not a person's source
    ({"who": ""}, "say who chose"),                    # no name
    ({"who": "<owner>"}, "say who chose"),             # a placeholder, not a name
    ({"on": ["slo", "gpus"]}, "gpus is not one of"),   # not one of the six
    ({"text": "- slo\n- shape\n"}, "not a mapping"),  # the file is a list
])
def test_set_on_refuses_and_changes_nothing(ws, kw, words):
    text = kw.pop("text", "turned_on: [slo]\n")
    _watch_only(ws, text)
    args = {"on": ["slo", "tiers"], "who": WHO, "source": "chat", **kw}
    on = args.pop("on")
    with pytest.raises(checks_answer.ChecksError, match=words):
        checks_answer.set_on(ws, on, **args)
    assert (ws / signals.WATCH_ONLY).read_text() == text
    assert not list((ws / "rules").glob("watch-only.yaml.bak-*"))
    assert not (ws / "shape.yaml").exists()
    assert ledger.read(ledger.workspace_events(ws)) == []


def test_a_second_change_on_the_same_day_keeps_both_old_files(ws):
    _watch_only(ws, "turned_on: [slo]\n")
    at = "2026-03-08T09:00:00Z"
    first = checks_answer.set_on(ws, ["slo", "tiers"], who=WHO, source="chat", at=at)
    assert first["backup"] == "rules/watch-only.yaml.bak-2026-03-08"
    second = checks_answer.set_on(ws, ["stalls"], who=WHO, source="chat",
                                  at="2026-03-08T10:00:00Z")
    assert second["backup"].startswith("rules/watch-only.yaml.bak-2026-03-08-")
    assert (ws / first["backup"]).read_text() == "turned_on: [slo]\n"
    assert "- tiers" in (ws / second["backup"]).read_text()
    assert signals.load_turned_on(ws) == {"stalls"}


def test_the_same_checks_again_change_nothing(ws):
    _watch_only(ws, "turned_on: [slo, tiers]\n")
    res = checks_answer.set_on(ws, ["tiers", "slo"], who=WHO, source="chat")
    assert res["changed"] is False and res["event"] is None
    assert (ws / signals.WATCH_ONLY).read_text() == "turned_on: [slo, tiers]\n"
    assert ledger.read(ledger.workspace_events(ws)) == []


def test_a_broken_watch_only_file_is_refused_not_overwritten(ws):
    _watch_only(ws, "turned_on: [not-a-check]\n")
    with pytest.raises(checks_answer.ChecksError, match="fix it by hand"):
        checks_answer.set_on(ws, ["slo"], who=WHO, source="chat")
    assert (ws / signals.WATCH_ONLY).read_text() == "turned_on: [not-a-check]\n"


def test_keep_changes_nothing(ws):
    iid = _asked(ws)
    before = (ws / signals.WATCH_ONLY).read_text()
    res = apply_mod.answer(ws, iid, choice="keep", who=WHO, source="chat", environ={})
    assert res["result"] == "recorded: each check stays as it is"
    assert (ws / signals.WATCH_ONLY).read_text() == before


# --------------------------------------------------------------------------- #
# The tick asks it
# --------------------------------------------------------------------------- #


def test_the_tick_part_asks_once_and_says_so(ws):
    _week(ws)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    lines: list[str] = []
    res: dict = {"problems": []}
    [iid] = tick._checks_question(ws, cluster, DAYS[6], res, None, lines.append)
    assert iid in lines[0] and res["problems"] == []
    assert tick._checks_question(ws, cluster, DAYS[6], res, None, lines.append) == []


def test_a_broken_watch_only_file_is_a_problem_not_a_crash(ws):
    _week(ws)
    _watch_only(ws, "turned_on: [not-a-check]\n")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    res: dict = {"problems": []}
    assert tick._checks_question(ws, cluster, DAYS[6], res, None, lambda s: None) == []
    assert res["problems"] and "checks question" in res["problems"][0]
