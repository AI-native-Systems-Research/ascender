"""What `ascender rules baselines-adopt` and `baselines-refresh` refuse, and
what they print (ascender.rules.baselines_update).

tests/test_baselines_update.py covers the writes. This file covers the
code that stops a write: a missing or broken cluster.yaml, draft or
baselines file, a yes without its code, words or a person's name, a source
that is not a person, the standing rule's write without its grant, and the
CLI's own option checks. Each refusal must leave the baselines file and the
ledger as they were. Every workspace here is a scratch folder with made-up
data."""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import inbox, ledger, standing_rule, unattended
from ascender.cli import main as cli_main
from ascender.rules import baselines_update as bu
from detectors.core import facts

import phase8_fakes as f8

WHO = "Avery"
UNATTENDED = {unattended.NAMES[0]: "1"}


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w)
    for pool in ("maple", "oak", "elm"):
        p = facts.baselines_path(w, pool)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# none yet\nschema: baselines/1\npool: {pool}\nrules: {{}}\n")
    return w


def _days(ws, n, *, first=0, cv=0.6):
    for i, d in enumerate(f8.days(n + first)[first:], start=first):
        f8.write_verdicts(ws, d, "maple", [f8.verdict("kv-utilization-cv", "ok", cv + i / 100),
                                           f8.verdict("queue-size-cv", "ok", 3.0 + i)])


def _drafted(ws, n=1):
    _days(ws, n)
    bu.bl.learn(ws, "maple")
    return bu.preview(ws, pool="maple")["code"]


def _events(ws):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == bu.ADOPTED]


def _state(ws):
    return facts.baselines_path(ws, "maple").read_bytes(), len(_events(ws))


def _open(ws):
    return [it for it in inbox.walk(ws) if it["state"] == "open" and it["kind"] == bu.KIND]


# --------------------------------------------------------------------------- #
# What adopt reads, and refuses to read
# --------------------------------------------------------------------------- #

def _approve(ws, code, pool="maple", **kw):
    """The owner's yes with a code that holds, so only the refusal under test stops it."""
    return bu.approve(ws, pool=pool, digest=code, who=WHO, quote=f"yes {code}", **kw)


def test_no_cluster_yaml_is_refused(ws):
    code = _drafted(ws)
    (ws / "cluster.yaml").unlink()
    with pytest.raises(bu.BaselinesUpdateError, match="no cluster.yaml"):
        bu.preview(ws, pool="maple")
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="no cluster.yaml"):
        _approve(ws, code)
    assert _state(ws) == before


def test_a_pool_not_in_cluster_yaml_is_refused_and_the_pools_are_named(ws):
    code = _drafted(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="pool birch is not in cluster.yaml") as e:
        bu.preview(ws, pool="birch")
    assert "maple" in str(e.value)
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="pool birch is not in cluster.yaml"):
        _approve(ws, code, pool="birch")
    assert _state(ws) == before


def test_no_draft_says_how_to_draft_one(ws):
    with pytest.raises(bu.BaselinesUpdateError,
                       match=r"no draft at baselines/maple/drafts/rule-pack.yaml.*"
                             r"ascender rules baselines --pool maple"):
        bu.preview(ws, pool="maple")
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="no draft at"):
        _approve(ws, "0" * bu.CODE_LEN)
    assert _state(ws) == before


def test_a_draft_outside_the_workspace_is_refused(ws, tmp_path):
    code = _drafted(ws)
    outside = tmp_path / "elsewhere.yaml"
    outside.write_bytes(bu.draft_path(ws, "maple").read_bytes())
    with pytest.raises(bu.BaselinesUpdateError, match="not in the workspace"):
        bu.preview(ws, pool="maple", draft=str(outside))
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="not in the workspace"):
        _approve(ws, code, draft=str(outside))
    assert _state(ws) == before


def test_a_draft_given_relative_to_the_workspace_is_read(ws):
    code = _drafted(ws)
    assert bu.preview(ws, pool="maple",
                      draft="baselines/maple/drafts/rule-pack.yaml")["code"] == code


@pytest.mark.parametrize("data, match", [
    (b"rules: [unclosed\n", "can't be read"),
    (b"\xff\xfe\x00rules", "can't be read"),                 # not UTF-8
    (b"schema: baselines/1\npool: oak\nrules: {}\n", "oak"),
])
def test_a_broken_draft_is_refused(ws, data, match):
    code = _drafted(ws)
    bu.draft_path(ws, "maple").write_bytes(data)
    with pytest.raises(bu.BaselinesUpdateError, match=match):
        bu.preview(ws, pool="maple")
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match=match):
        _approve(ws, code)
    assert _state(ws) == before


def test_a_broken_baselines_file_is_refused_and_left_as_it_is(ws):
    code = _drafted(ws)
    fp = facts.baselines_path(ws, "maple")
    fp.write_text("rules: [unclosed\n")
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="can't be read"):
        bu.approve(ws, pool="maple", digest=code, who=WHO, quote=f"yes {code}")
    assert _state(ws) == before


def test_with_no_baselines_file_adopt_writes_one_and_keeps_no_backup(ws):
    code = _drafted(ws)
    facts.baselines_path(ws, "maple").unlink()
    pv = bu.preview(ws, pool="maple")
    assert pv["exists"] is False and pv["code"] != code     # the code covers the old file
    res = bu.approve(ws, pool="maple", digest=pv["code"], who=WHO, quote=pv["code"])
    assert res["changed"] and res["backup"] is None
    [ev] = _events(ws)
    assert ev["detail"]["baselines_before_sha256"] is None
    assert not list(facts.baselines_path(ws, "maple").parent.glob("rule-pack.yaml.bak-*"))


# --------------------------------------------------------------------------- #
# Whose yes it is
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("kw, match", [
    ({"digest": "", "quote": "yes"}, "names the short code"),
    ({"digest": "   ", "quote": "yes"}, "names the short code"),
    ({"digest": "abc", "quote": ""}, "owner's words"),
])
def test_a_yes_without_its_code_or_words_writes_nothing(ws, kw, match):
    _drafted(ws)
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match=match):
        bu.approve(ws, pool="maple", who=WHO, **kw)
    assert _state(ws) == before


def test_a_code_shorter_than_twelve_characters_is_refused_even_when_it_matches(ws):
    code = _drafted(ws)
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match=f"short code .* is {code}"):
        bu.approve(ws, pool="maple", digest=code[:6], who=WHO, quote=f"yes {code}")
    assert _state(ws) == before


def test_the_code_is_read_without_regard_to_case_or_spaces(ws):
    code = _drafted(ws)
    res = bu.approve(ws, pool="maple", digest=f"  {code.upper()} ", who=WHO, quote=f"ok {code}")
    assert res["changed"]


def test_a_code_from_before_the_draft_changed_is_refused(ws):
    code = _drafted(ws)
    _days(ws, 1, first=1)
    bu.bl.learn(ws, "maple")
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="nothing was written"):
        bu.approve(ws, pool="maple", digest=code, who=WHO, quote=f"yes {code}")
    assert _state(ws) == before


@pytest.mark.parametrize("who", ["", "   ", "agent", "Ascender", "tick", "<name>"])
def test_a_yes_must_name_a_person(ws, who):
    _drafted(ws)
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="say who approves it"):
        bu.adopt(ws, pool="maple", who=who, source="inbox")
    assert _state(ws) == before


def test_a_source_that_is_not_a_person_is_refused(ws):
    _drafted(ws)
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="'tick' is not one of"):
        bu.adopt(ws, pool="maple", who=WHO, source="tick")
    assert _state(ws) == before


@pytest.mark.parametrize("source", ["inbox", "ui", "chat"])
def test_a_persons_yes_is_refused_unattended(ws, source):
    _drafted(ws)
    before = _state(ws)
    with pytest.raises(unattended.Refused):
        bu.adopt(ws, pool="maple", who=WHO, source=source, environ=UNATTENDED)
    assert _state(ws) == before


def test_the_standing_rules_write_needs_its_grant(ws):
    _drafted(ws)
    before = _state(ws)
    with pytest.raises(bu.BaselinesUpdateError, match="does not cover baselines-refresh"):
        bu.adopt(ws, pool="maple", who=WHO, source=standing_rule.SOURCE)
    off = standing_rule.covers(ws, standing_rule.BASELINES_REFRESH)
    assert not off.ok
    with pytest.raises(bu.BaselinesUpdateError, match="does not cover baselines-refresh"):
        bu.adopt(ws, pool="maple", who=WHO, source=standing_rule.SOURCE, grant=off)
    assert _state(ws) == before


def test_the_standing_rules_write_is_recorded_as_ascender_whoever_is_named(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _drafted(ws)
    grant = standing_rule.covers(ws, standing_rule.BASELINES_REFRESH)
    bu.adopt(ws, pool="maple", who=WHO, source=standing_rule.SOURCE, grant=grant,
             environ=UNATTENDED)
    [ev] = _events(ws)
    assert ev["who"] == standing_rule.WHO


def test_nothing_to_take_writes_nothing_and_records_nothing(ws):
    code = _drafted(ws)
    bu.approve(ws, pool="maple", digest=code, who=WHO, quote=code)
    before = _state(ws)
    res = bu.adopt(ws, pool="maple", who=WHO, source="chat")
    assert res == {"changed": False, "plan": res["plan"], "lines": [], "backup": None,
                   "event": None}
    assert _state(ws) == before


def test_a_second_write_on_one_day_keeps_both_old_files(ws):
    at = "2026-12-10T09:00:00Z"
    _days(ws, 1)
    bu.bl.learn(ws, "maple")
    fp = facts.baselines_path(ws, "maple")
    first = fp.read_bytes()
    bu.adopt(ws, pool="maple", who=WHO, source="chat", at=at)
    bak = fp.with_name("rule-pack.yaml.bak-2026-12-10")
    assert bak.read_bytes() == first
    second = fp.read_bytes()
    _days(ws, 1, first=1)
    bu.bl.learn(ws, "maple")
    res = bu.adopt(ws, pool="maple", who=WHO, source="chat", at=at)
    assert bak.read_bytes() == first                        # never overwritten
    assert res["backup"].startswith("baselines/maple/rule-pack.yaml.bak-2026-12-10-")
    assert (ws / res["backup"]).read_bytes() == second


# --------------------------------------------------------------------------- #
# Refresh
# --------------------------------------------------------------------------- #

def test_refresh_dry_run_says_what_it_would_write_and_writes_nothing(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _days(ws, 1)
    before = _state(ws)
    said = []
    doc = bu.refresh(ws, pool="maple", dry_run=True, out=said.append)
    assert doc["dry_run"] and [d["pool"] for d in doc["done"]] == ["maple"]
    assert doc["done"][0]["would"] is True and doc["done"][0]["lines"]
    assert said[0].startswith("would update pool maple's baselines: ")
    assert _state(ws) == before and _open(ws) == []


def test_refresh_with_no_days_says_so_and_changes_nothing(ws):
    said = []
    doc = bu.refresh(ws, pool="maple", out=said.append)
    assert doc["done"] == [] and doc["asked"] == []
    assert "maple" in doc["nothing"][0]["why"]
    assert said == ["baselines refresh: nothing to update"]
    assert _open(ws) == []


def test_refresh_when_the_new_draft_changes_nothing(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _days(ws, 1)
    bu.refresh(ws, pool="maple", out=lambda s: None)
    doc = bu.refresh(ws, pool="maple", out=lambda s: None)
    assert doc["nothing"] == [{"pool": "maple", "why": "the new draft changes nothing"}]


def test_refresh_without_a_pool_walks_every_declared_pool(ws):
    facts.baselines_path(ws, "elm").unlink()
    _days(ws, 1)
    doc = bu.refresh(ws, out=lambda s: None)
    assert [a["pool"] for a in doc["asked"]] == ["maple"]
    nothing = {n["pool"]: n["why"] for n in doc["nothing"]}
    assert set(nothing) == {"oak", "elm"} and "setup" in nothing["elm"]


def test_turning_the_step_on_closes_the_open_ask(ws):
    _days(ws, 1)
    [asked] = bu.refresh(ws, pool="maple", out=lambda s: None)["asked"]
    assert [it["item_id"] for it in _open(ws)] == [asked["item"]]
    assert asked["why"] and asked["why_asks"]
    standing_rule.turn_on(ws, who=WHO, environ={})
    _days(ws, 1, first=1)
    said = []
    doc = bu.refresh(ws, pool="maple", out=said.append)
    assert [d["pool"] for d in doc["done"]] == ["maple"]
    assert _open(ws) == []
    assert said[0].startswith("updated pool maple's early baselines under your standing rule")


def test_refresh_asks_with_a_line_naming_the_item(ws):
    _days(ws, 1)
    said = []
    doc = bu.refresh(ws, pool="maple", out=said.append)
    iid = doc["asked"][0]["item"]
    assert said == [f"waits on you: {iid}: pool maple's early baselines can be updated "
                    f"({doc['asked'][0]['why']})"]
    assert [it["item_id"] for it in _open(ws)] == [iid]


# --------------------------------------------------------------------------- #
# The inbox answer
# --------------------------------------------------------------------------- #

def test_an_approve_whose_pool_has_no_data_stops_with_the_pool_named(ws):
    item = {"pool_id": "maple", "item_id": "x"}
    before = _state(ws)
    with pytest.raises(ValueError, match="^pool maple: "):
        bu.answer(ws, item, {"choice": "approve", "who": WHO}, "inbox")
    assert _state(ws) == before


def test_an_approve_without_a_name_stops_and_writes_nothing(ws):
    _days(ws, 1)
    before = _state(ws)
    with pytest.raises(ValueError, match="pool maple: say who approves it"):
        bu.answer(ws, {"pool_id": "maple", "item_id": "x"}, {"choice": "approve"}, "inbox")
    assert _state(ws) == before


def test_an_approve_unattended_is_refused(ws):
    _days(ws, 1)
    before = _state(ws)
    with pytest.raises(unattended.Refused):
        bu.answer(ws, {"pool_id": "maple", "item_id": "x"},
                  {"choice": "approve", "who": WHO}, "inbox", environ=UNATTENDED)
    assert _state(ws) == before


def test_an_approve_with_nothing_left_to_change_says_so(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _days(ws, 1)
    bu.refresh(ws, pool="maple", out=lambda s: None)
    before = _state(ws)
    got = bu.answer(ws, {"pool_id": "maple", "item_id": "x"},
                    {"choice": "approve", "who": WHO}, "inbox")
    assert got == "pool maple: nothing to change in its baselines"
    assert _state(ws) == before


# --------------------------------------------------------------------------- #
# The commands
# --------------------------------------------------------------------------- #

def _adopt(ws, *extra):
    return cli_main(["rules", "baselines-adopt", "--workspace", str(ws), "--pool", "maple",
                     *extra])


def test_adopt_without_a_code_shows_the_change_and_the_command(ws, capsys):
    code = _drafted(ws)
    before = _state(ws)
    assert _adopt(ws) == 0
    out = capsys.readouterr().out
    assert "would put these baselines from baselines/maple/drafts/rule-pack.yaml" in out
    assert "add kv-utilization-cv: " in out
    assert f"short code: {code}" in out
    assert (f"ascender rules baselines-adopt approve --pool maple --digest {code} --who <name> "
            "--quote \"<their words>\"") in out
    assert _state(ws) == before


@pytest.mark.parametrize("extra", [["--who", WHO], ["--quote", "yes"]])
def test_adopt_refuses_who_or_quote_without_a_code(ws, capsys, extra):
    _drafted(ws)
    before = _state(ws)
    assert _adopt(ws, *extra) == 2
    assert ("STOPPED: --who and --quote go with `ascender rules baselines-adopt approve`"
            in capsys.readouterr().out)
    assert _state(ws) == before


@pytest.mark.parametrize("extra", [[], ["--who", WHO], ["--quote", "yes"]])
def test_adopt_refuses_a_code_without_who_and_quote(ws, capsys, extra):
    code = _drafted(ws)
    before = _state(ws)
    assert _adopt(ws, "approve", "--digest", code, *extra) == 2
    assert "STOPPED: the owner's yes needs --digest" in capsys.readouterr().out
    assert _state(ws) == before


def test_adopt_with_the_owners_yes_writes_and_names_the_old_file(ws, capsys):
    code = _drafted(ws)
    assert _adopt(ws, "approve", "--digest", code, "--who", WHO, "--quote", f"yes {code}") == 0
    out = capsys.readouterr().out
    assert "pool maple's baselines written: add kv-utilization-cv" in out
    assert "the old file is kept as baselines/maple/rule-pack.yaml.bak-" in out
    [ev] = _events(ws)
    assert ev["who"] == WHO and ev["source"] == "chat"


def test_adopt_with_the_old_yes_form_writes_nothing(ws, capsys):
    """Issue #418 part 2c: the preview with --digest was the yes. It now
    writes nothing and names `baselines-adopt approve`, so an ask rule on
    the yes's first words can't be gone round."""
    code = _drafted(ws)
    before = _state(ws)
    assert _adopt(ws, "--digest", code, "--who", WHO, "--quote", f"yes {code}") == 2
    out = capsys.readouterr().out
    assert "nothing was written" in out
    assert "`ascender rules baselines-adopt approve ...`" in out
    assert _state(ws) == before and _events(ws) == []


def test_adopt_with_nothing_to_change_says_so(ws, capsys):
    code = _drafted(ws)
    bu.approve(ws, pool="maple", digest=code, who=WHO, quote=code)
    capsys.readouterr()
    assert _adopt(ws) == 0
    assert capsys.readouterr().out.startswith("nothing to change in pool maple's baselines")
    assert _adopt(ws, "approve", "--digest", code, "--who", WHO, "--quote", code) == 0
    assert capsys.readouterr().out == "nothing to change in pool maple's baselines\n"


@pytest.mark.parametrize("why, extra, said", [
    ("wrong code", ["approve", "--digest", "000000000000", "--who", WHO, "--quote", "000000000000"],
     "STOPPED: the short code of what would be written is"),
    ("no draft", None, "STOPPED: there is no draft"),
])
def test_adopt_stops_with_exit_2_and_writes_nothing(ws, capsys, why, extra, said):
    if extra is not None:
        _drafted(ws)
    before = _state(ws)
    assert _adopt(ws, *(extra or [])) == 2
    assert capsys.readouterr().out.startswith(said)
    assert _state(ws) == before


def test_adopt_is_stopped_unattended(ws, capsys, monkeypatch):
    code = _drafted(ws)
    before = _state(ws)
    monkeypatch.setenv(unattended.NAMES[0], "1")
    assert _adopt(ws, "approve", "--digest", code, "--who", WHO, "--quote", code) == 2
    assert capsys.readouterr().out.startswith("STOPPED: ")
    assert _state(ws) == before


def test_refresh_json_prints_the_whole_answer(ws, capsys):
    _days(ws, 1)
    before = _state(ws)
    rc = cli_main(["rules", "baselines-refresh", "--workspace", str(ws), "--pool", "maple",
                   "--dry-run", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    doc = json.loads(out[out.index("{"):])
    assert doc["dry_run"] is True and doc["done"][0]["would"] is True
    assert _state(ws) == before and _open(ws) == []


def test_refresh_stops_on_a_broken_cluster_yaml(ws, capsys):
    standing_rule.turn_on(ws, who=WHO, environ={})          # so a run would write, not ask
    _days(ws, 1)
    before = _state(ws)
    (ws / "cluster.yaml").write_text(yaml.safe_dump({"cluster_id": 3, "pools": "none"}))
    rc = cli_main(["rules", "baselines-refresh", "--workspace", str(ws)])
    assert rc == 2
    assert capsys.readouterr().out.startswith("STOPPED: ")
    assert _state(ws) == before and _open(ws) == []
