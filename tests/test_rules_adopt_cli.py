"""`ascender rules adopt`: a pool's first fit goes into rules/fitted.yaml on
the owner's yes (bootstrap plan, design 3). Without --digest it says what
would change and gives a short code; with the code, the owner's name and
their words, it writes. A made-up workspace only."""
from __future__ import annotations

import re

import pytest
import yaml

import phase3_fakes as fk
from ascender import cli, ledger, owner_words, unattended
from detectors.core import facts

WHO = "Robin"
DAY = "2026-02-03"
DRAFT = f"rules/drafts/onboard-pine-{DAY}"

ON = {"state": "on", "why": "Onboarding: every metric it needs is live."}

OTHER = """\
# rules/fitted.yaml. A comment the owner wrote.
schema: fitted/1
pools:
  oak:
    fitted_by: someone
    fitted_on: '2026-01-01'
    rules:
      made-up-rule:
        state: 'on'
        why: 'Onboarding: every metric it needs is live.'
        levels: {warn_above: 7}   # the owner's level
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = fk.write_workspace(tmp_path / "ws")
    _draft(w)
    return w


def _draft(ws, rules=None, folder=DRAFT):
    d = ws / folder
    d.mkdir(parents=True, exist_ok=True)
    rules = rules or {"made-up-rule": dict(ON, levels={"warn_above": 5}),
                      "made-up-off": {"state": "off", "why": "Onboarding: its metric is not "
                                                         "there."}}
    doc = {"schema": "fitted/1", "pools": {"pine": {
        "fitted_by": "ascender rules onboard (a draft; the owner approves it)",
        "fitted_on": DAY, "rules": rules}}}
    (d / "fitted.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    (d / "report.md").write_text("# made-up report\n")


def _cli(capsys, ws, *more):
    rc = cli.main(["rules", "adopt", "--workspace", str(ws), "--pool", "pine",
                   "--draft", DRAFT, *more])
    return rc, capsys.readouterr().out


def _code(out):
    m = re.search(r"short code: ([0-9a-f]{12})", out)
    assert m, out
    return m.group(1)


def _yes(capsys, ws, code, quote=None, who=WHO):
    return _cli(capsys, ws, "approve", "--digest", code, "--who", who,
                "--quote", quote if quote is not None else f"yes, {code}")


def _events(ws):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "fitted-adopted"]


def _fitted(ws):
    return ws / "rules" / "fitted.yaml"


def test_a_first_fit_makes_the_missing_file_on_the_owners_yes(ws, capsys):
    rc, out = _cli(capsys, ws)
    assert rc == 0
    assert "it is not there yet; it will be made" in out
    assert "made-up-rule: added" in out and "made-up-off: added" in out
    assert f"{DRAFT}/report.md" in out
    code = _code(out)
    assert not _fitted(ws).exists()                     # the preview changes nothing
    assert not _events(ws)
    rc, out = _yes(capsys, ws, code)
    assert rc == 0, out
    assert "rules/fitted.yaml written for pool pine" in out
    fit = facts.load_fitting(ws, "pine")
    assert fit.rules["made-up-rule"].levels == {"warn_above": 5}
    assert WHO in fit.fitted_by and fit.fitted_on == DAY
    [ev] = _events(ws)
    assert (ev["who"], ev["source"], ev["pool_id"]) == (WHO, "chat", "pine")
    d = ev["detail"]
    assert d["short_code"] == code and d["quote"] == f"yes, {code}"
    assert d["draft"] == DRAFT and d["backup"] is None
    assert d["added"] == ["made-up-off", "made-up-rule"]


def test_other_pools_and_comments_are_left_as_they_are(ws, capsys):
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text(OTHER)
    rc, out = _cli(capsys, ws)
    assert rc == 0 and "it will be made" not in out
    rc, out = _yes(capsys, ws, _code(out))
    assert rc == 0, out
    text = _fitted(ws).read_text()
    assert text.startswith(OTHER)                       # oak's lines, word for word
    doc = yaml.safe_load(text)
    assert set(doc["pools"]) == {"oak", "pine"}
    assert facts.load_fitting(ws, "oak").rules["made-up-rule"].levels == {"warn_above": 7}
    assert facts.load_fitting(ws, "pine").rules["made-up-rule"].levels == {"warn_above": 5}
    [ev] = _events(ws)
    assert (ws / ev["detail"]["backup"]).read_text() == OTHER


def test_a_wrong_code_is_refused_and_nothing_is_written(ws, capsys):
    rc, out = _cli(capsys, ws)
    code = _code(out)
    wrong = ("0" if code[0] != "0" else "1") + code[1:]
    rc, out = _yes(capsys, ws, wrong)
    assert rc == 1 and out.startswith("STOPPED:") and code in out
    rc, out = _yes(capsys, ws, code[:8], quote=f"yes {code}")    # too short
    assert rc == 1 and "STOPPED:" in out
    assert not _fitted(ws).exists() and not _events(ws)


def test_a_changed_draft_or_file_needs_a_new_code(ws, capsys):
    _, out = _cli(capsys, ws)
    code = _code(out)
    _draft(ws, rules={"made-up-rule": dict(ON, levels={"warn_above": 6})})
    rc, out = _yes(capsys, ws, code)
    assert rc == 1 and "STOPPED:" in out and not _fitted(ws).exists()
    _, out = _cli(capsys, ws)
    code2 = _code(out)
    assert code2 != code
    _fitted(ws).parent.mkdir(exist_ok=True)
    own = OTHER + "  pine:\n    rules: {}\n"
    _fitted(ws).write_text(own)                         # the pool's own block is new
    rc, out = _yes(capsys, ws, code2)
    assert rc == 1 and "STOPPED:" in out
    assert _fitted(ws).read_text() == own and not _events(ws)


def test_no_words_are_refused(ws, capsys):
    _, out = _cli(capsys, ws)
    code = _code(out)
    rc, out = _yes(capsys, ws, code, quote=" ")
    assert rc == 1 and "the owner's words" in out
    assert not _fitted(ws).exists() and not _events(ws)


def test_a_plain_yes_adopts_and_the_event_says_so(ws, capsys):
    """Issue #418: --digest names what is written; the words need not hold it."""
    _, out = _cli(capsys, ws)
    rc, out = _yes(capsys, ws, _code(out), quote="yes, go ahead")
    assert rc == 0 and owner_words.WARNING in out
    [ev] = _events(ws)
    assert ev["detail"]["reply_has_code"] is False


@pytest.mark.parametrize("who", ["agent", "standing-rule", "<name>", " "])
def test_only_a_person_says_yes(ws, capsys, who):
    _, out = _cli(capsys, ws)
    rc, out = _yes(capsys, ws, _code(out), who=who)
    assert rc == 1 and "STOPPED:" in out
    assert not _fitted(ws).exists()


def test_the_yes_is_refused_unattended_but_the_preview_is_not(ws, capsys, monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")
    rc, out = _cli(capsys, ws)                          # read-only: allowed
    assert rc == 0
    code = _code(out)
    rc, out = _yes(capsys, ws, code)
    assert rc == 2 and out.startswith("REFUSED:")
    assert not _fitted(ws).exists() and not _events(ws)


def test_running_it_twice_changes_nothing_the_second_time(ws, capsys):
    _, out = _cli(capsys, ws)
    code = _code(out)
    assert _yes(capsys, ws, code)[0] == 0
    text = _fitted(ws).read_text()
    rc, out = _yes(capsys, ws, code)
    assert rc == 0 and "nothing to change" in out
    rc, out = _cli(capsys, ws)
    assert rc == 0 and "nothing to change" in out and "short code" not in out
    assert _fitted(ws).read_text() == text
    assert len(_events(ws)) == 1


def test_a_bare_on_or_off_typed_by_hand_is_the_same_state(ws, capsys):
    # YAML reads a bare on / off as true / false; the fit is the same as the
    # draft's, so nothing changes and the owner's own why stays.
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text(f"""\
schema: fitted/1
pools:
  pine:
    fitted_by: {WHO}
    fitted_on: '{DAY}'
    rules:
      made-up-off:
        state: off
        why: 'Avery: off until the exporter is fixed.'
      made-up-rule:
        state: on
        why: 'Onboarding: every metric it needs is live.'
        levels: {{warn_above: 5}}
""")
    text = _fitted(ws).read_text()
    rc, out = _cli(capsys, ws)
    assert rc == 0 and "nothing to change" in out and "short code" not in out, out
    assert _fitted(ws).read_text() == text and not _events(ws)


def test_a_pool_not_in_cluster_yaml_or_a_draft_outside_the_workspace_stops(ws, capsys,
                                                                           tmp_path):
    rc = cli.main(["rules", "adopt", "--workspace", str(ws), "--pool", "birch",
                   "--draft", DRAFT])
    out = capsys.readouterr().out
    assert rc == 1 and "pool birch is not in cluster.yaml" in out
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    rc = cli.main(["rules", "adopt", "--workspace", str(ws), "--pool", "pine",
                   "--draft", str(outside)])
    out = capsys.readouterr().out
    assert rc == 1 and "not in the workspace" in out


def test_who_and_quote_go_with_the_code(ws, capsys):
    rc, out = _cli(capsys, ws, "--who", WHO)
    assert rc == 2 and "`ascender rules adopt approve`" in out
    rc, out = _cli(capsys, ws, "approve", "--digest", "abcdefabcdef")
    assert rc == 2 and "--who" in out
    rc, out = _cli(capsys, ws, "approve", "--who", WHO, "--quote", "yes")
    assert rc == 2 and "--digest" in out
    assert not _fitted(ws).exists()


def test_the_old_yes_with_digest_on_the_preview_writes_nothing(ws, capsys):
    """Issue #418 part 2c: the yes has its own first words, so an ask rule
    in the agent tool can match it and not the preview. The old form, a
    preview with --digest, writes nothing and names the new command."""
    rc, out = _cli(capsys, ws)
    code = _code(out)
    rc, out = _cli(capsys, ws, "--digest", code, "--who", WHO, "--quote", f"yes {code}")
    assert rc == 2
    assert "nothing was written" in out and "`ascender rules adopt approve ...`" in out
    assert not _fitted(ws).exists()
    rc, out = _yes(capsys, ws, code)
    assert rc == 0 and _fitted(ws).exists(), out


@pytest.mark.parametrize("empty", ["pools: {}\n", "pools: null\n", "pools: ~\n",
                                   "pools: {}   # none yet\n"])
def test_a_file_with_no_pools_yet_gets_one_pools_key(ws, capsys, empty):
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text("schema: fitted/1\n" + empty)
    rc, out = _cli(capsys, ws)
    assert rc == 0, out
    rc, out = _yes(capsys, ws, _code(out))
    assert rc == 0, out
    text = _fitted(ws).read_text()
    assert len(re.findall(r"^pools:", text, re.M)) == 1, text
    assert ("# none yet" in text) == ("# none yet" in empty)
    assert facts.load_fitting(ws, "pine").rules["made-up-rule"].levels == {"warn_above": 5}


def test_a_new_pool_goes_under_pools_even_when_a_key_follows_it(ws, capsys):
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text(OTHER.replace("schema: fitted/1\n", "") + "schema: fitted/1\n")
    rc, out = _cli(capsys, ws)
    rc, out = _yes(capsys, ws, _code(out))
    assert rc == 0, out
    doc = yaml.safe_load(_fitted(ws).read_text())
    assert set(doc["pools"]) == {"oak", "pine"} and doc["schema"] == "fitted/1"


def test_a_second_pools_key_is_never_written(ws, capsys):
    _fitted(ws).parent.mkdir(exist_ok=True)
    flow = "schema: fitted/1\npools: {oak: {fitted_on: '2026-01-01', rules: {}}}\n"
    _fitted(ws).write_text(flow)
    rc, out = _cli(capsys, ws)
    assert rc == 1 and out.startswith("STOPPED:")
    assert _fitted(ws).read_text() == flow


@pytest.mark.parametrize("text", ["", "# only a comment\n"])
def test_an_empty_file_is_taken_as_not_there_yet(ws, capsys, text):
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text(text)
    rc, out = _cli(capsys, ws)
    assert rc == 0, out
    rc, out = _yes(capsys, ws, _code(out))
    assert rc == 0, out
    assert _fitted(ws).read_text().startswith(text)
    assert facts.load_fitting(ws, "pine").rules["made-up-rule"].levels == {"warn_above": 5}
    [ev] = _events(ws)
    assert (ws / ev["detail"]["backup"]).read_text() == text


@pytest.mark.parametrize("where,text", [
    ("fitted", "schema: fitted/1\npools: [a]\n"),
    ("draft", "- a\n- b\n"),
    ("draft", "schema: fitted/1\npools: [a]\n")])
def test_a_file_of_the_wrong_shape_stops_with_a_message(ws, capsys, where, text):
    p = _fitted(ws) if where == "fitted" else ws / DRAFT / "fitted.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    rc, out = _cli(capsys, ws)
    assert rc == 1 and out.startswith("STOPPED:") and "mapping" in out
    assert not _events(ws)


def test_nothing_to_change_says_when_the_owners_choices_are_kept(ws, capsys):
    _fitted(ws).parent.mkdir(exist_ok=True)
    mine = dict(ON, levels={"warn_above": 9}, why="Robin set this by hand.")
    _fitted(ws).write_text(yaml.safe_dump({"schema": "fitted/1", "pools": {"pine": {
        "fitted_on": "2026-01-01", "rules": {"made-up-rule": mine}}}}))
    _draft(ws, rules={"made-up-rule": dict(ON, levels={"warn_above": 5})})
    rc, out = _cli(capsys, ws)
    assert rc == 0 and "already has this fit" not in out
    assert "is kept as it is" in out and "made-up-rule: kept as it is" in out


def test_the_new_pools_other_keys_are_shown_and_the_clean_folder_printed(ws, capsys):
    d = ws / DRAFT / "fitted.yaml"
    doc = yaml.safe_load(d.read_text())
    doc["pools"]["pine"]["prefix_producers"] = {"from": "made-up config",
                                              "index_role": {"made-up-producer": "all"}}
    d.write_text(yaml.safe_dump(doc, sort_keys=False))
    rc = cli.main(["rules", "adopt", "--workspace", str(ws), "--pool", "pine",
                   "--draft", str(ws / DRAFT)])
    out = capsys.readouterr().out
    assert rc == 0 and "prefix_producers: added too" in out and "made-up-producer" in out
    code = _code(out)
    rc = cli.main(["rules", "adopt", "--workspace", str(ws), "--pool", "pine",
                   "--draft", str(ws / DRAFT), "approve", "--digest", code, "--who", WHO,
                   "--quote", f"yes {code}"])
    out = capsys.readouterr().out
    assert rc == 0 and f"from {DRAFT} (event" in out
    assert facts.load_fitting(ws, "pine") is not None


def test_the_yes_call_itself_needs_the_code_and_the_words(ws, capsys):
    from ascender.rules import adopt
    for digest, quote in [(None, None), ("", "yes"), (None, "yes, go ahead")]:
        with pytest.raises(adopt.AdoptError):
            adopt.approve(ws, pool="pine", folder=DRAFT, digest=digest, who=WHO, quote=quote)
    _, out = _cli(capsys, ws)
    with pytest.raises(adopt.AdoptError):
        adopt.approve(ws, pool="pine", folder=DRAFT, digest=_code(out), who=WHO, quote=" ")
    assert not _fitted(ws).exists() and not _events(ws)


@pytest.mark.parametrize("where", ["fitted", "draft"])
@pytest.mark.parametrize("data", [b"schema: fitted/1\n# \xff\npools:\n", b"schema: [\n"])
def test_a_file_that_is_not_utf8_or_not_yaml_stops_on_one_line(ws, capsys, where, data):
    p = _fitted(ws) if where == "fitted" else ws / DRAFT / "fitted.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    rc, out = _cli(capsys, ws)
    assert rc == 1 and out.startswith("STOPPED:"), out
    assert len(out.strip().splitlines()) == 1, out
    assert ("rules/fitted.yaml" if where == "fitted" else f"{DRAFT}/fitted.yaml") in out
    assert "unicode string" not in out
    assert p.read_bytes() == data and not _events(ws)


def test_a_draft_with_no_rules_for_a_new_pool_stops(ws, capsys):
    d = ws / DRAFT / "fitted.yaml"
    d.write_text(yaml.safe_dump({"schema": "fitted/1", "pools": {"pine": {
        "fitted_on": DAY, "rules": {}}}}))
    rc, out = _cli(capsys, ws)
    assert rc == 1 and out.startswith("STOPPED:") and "holds no rules" in out
    assert "already has this fit" not in out
    assert "ascender rules onboard --pool pine" in out
    assert not _fitted(ws).exists()


def test_a_new_pool_takes_the_indent_of_the_pools_already_there(ws, capsys):
    four = ("schema: fitted/1\npools:\n    oak:\n        fitted_on: '2026-01-01'\n"
            "        rules: {}\n")
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text(four)
    rc, out = _cli(capsys, ws)
    assert rc == 0, out
    rc, out = _yes(capsys, ws, _code(out))
    assert rc == 0, out
    text = _fitted(ws).read_text()
    assert text.startswith(four) and "\n    pine:\n        " in text
    assert facts.load_fitting(ws, "pine").rules["made-up-rule"].levels == {"warn_above": 5}


# --------------------------------------------------------------------------- #
# Issue #422: a short code covers its own pool only
# --------------------------------------------------------------------------- #


def _cli_for(capsys, ws, pool, *more):
    rc = cli.main(["rules", "adopt", "--workspace", str(ws), "--pool", pool,
                   "--draft", f"rules/drafts/onboard-{pool}-{DAY}", *more])
    return rc, capsys.readouterr().out


def _three_drafts(ws):
    for pool in ("oak", "elm", "pine"):
        _draft(ws, folder=f"rules/drafts/onboard-{pool}-{DAY}")
        d = ws / f"rules/drafts/onboard-{pool}-{DAY}" / "fitted.yaml"
        doc = yaml.safe_load(d.read_text())
        doc["pools"] = {pool: doc["pools"]["pine"]}
        d.write_text(yaml.safe_dump(doc, sort_keys=False))


@pytest.mark.parametrize("order", [("oak", "elm", "pine"), ("pine", "oak", "elm"),
                                   ("elm", "pine", "oak")])
@pytest.mark.parametrize("start", [None, "schema: fitted/1\npools:\n  other:\n    rules: {}\n"])
def test_three_yeses_previewed_before_any_write_all_succeed(ws, capsys, order, start):
    if start is not None:
        _fitted(ws).parent.mkdir(exist_ok=True)
        _fitted(ws).write_text(start)
    _three_drafts(ws)
    codes = {}
    for pool in ("oak", "elm", "pine"):
        rc, out = _cli_for(capsys, ws, pool)
        assert rc == 0, out
        codes[pool] = _code(out)
    for pool in order:
        code = codes[pool]
        rc, out = _cli_for(capsys, ws, pool, "approve", "--digest", code, "--who", WHO,
                           "--quote", f"yes to all three, {code}")
        assert rc == 0, out
        assert f"rules/fitted.yaml written for pool {pool}" in out
    for pool in ("oak", "elm", "pine"):
        assert facts.load_fitting(ws, pool).rules["made-up-rule"].levels == {"warn_above": 5}
    evs = _events(ws)
    assert [e["pool_id"] for e in evs] == list(order)
    assert [e["detail"]["short_code"] for e in evs] == [codes[p] for p in order]
    backups = [e["detail"]["backup"] for e in evs]
    assert len(set(b for b in backups if b)) == len([b for b in backups if b])
    assert backups[1:] and all(backups[1:])            # each write after the first backs up


@pytest.mark.parametrize("edit", ["comment", "level", "event"])
def test_a_change_to_the_pools_own_block_or_kept_choice_needs_a_new_code(ws, capsys, edit):
    mine = ("schema: fitted/1\npools:\n  pine:\n    fitted_on: '2026-01-01'\n    rules:\n"
            "      made-up-rule:\n        state: 'on'\n"
            "        why: 'Onboarding: every metric it needs is live.'\n"
            "        levels: {warn_above: 3}\n  oak:\n    rules: {}\n")
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text(mine)
    _, out = _cli(capsys, ws)
    code = _code(out)
    if edit == "comment":
        changed = mine.replace("    rules:\n      made-up-rule",
                               "    rules:   # Avery: looked at this\n      made-up-rule")
        _fitted(ws).write_text(changed)
    elif edit == "level":
        changed = mine.replace("{warn_above: 3}", "{warn_above: 4}")
        _fitted(ws).write_text(changed)
    else:
        changed = mine
        ledger.append(ledger.workspace_events(ws), [ledger.make(
            "rule-fit-changed", who="Avery", source="chat", cluster_id="madeup",
            pool_id="pine", detail={"rule": "made-up-rule"})])
    rc, out = _yes(capsys, ws, code)
    assert rc == 1 and "STOPPED:" in out and "short code" in out, out
    assert _fitted(ws).read_text() == changed and not _events(ws)


def test_a_hand_edit_to_another_pool_keeps_the_code_and_stays(ws, capsys):
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text(OTHER)
    _, out = _cli(capsys, ws)
    code = _code(out)
    edited = OTHER.replace("{warn_above: 7}   # the owner's level",
                           "{warn_above: 8}   # Avery raised it")
    _fitted(ws).write_text(edited)
    rc, out = _yes(capsys, ws, code)
    assert rc == 0, out
    text = _fitted(ws).read_text()
    assert text.startswith(edited)
    assert facts.load_fitting(ws, "oak").rules["made-up-rule"].levels == {"warn_above": 8}
    assert facts.load_fitting(ws, "pine").rules["made-up-rule"].levels == {"warn_above": 5}
    [ev] = _events(ws)
    assert (ws / ev["detail"]["backup"]).read_text() == edited


def test_two_adopts_at_the_same_time_both_end_up_in_the_file(ws, capsys, monkeypatch):
    import threading
    import time

    from ascender.rules import adopt
    _fitted(ws).parent.mkdir(exist_ok=True)
    _fitted(ws).write_text("schema: fitted/1\npools:\n  other:\n    rules: {}\n")
    _three_drafts(ws)
    pv = {p: adopt.preview(ws, pool=p, folder=f"rules/drafts/onboard-{p}-{DAY}")
          for p in ("oak", "pine")}
    real = adopt.new_text

    def slow(text, pool, p):                  # each reads the file, then waits
        out = real(text, pool, p)
        time.sleep(0.3)
        return out
    monkeypatch.setattr(adopt, "new_text", slow)
    errors = []

    def yes(pool):
        try:
            adopt.approve(ws, pool=pool, folder=pv[pool]["folder"], digest=pv[pool]["code"],
                          who=WHO, quote=f"yes {pv[pool]['code']}")
        except Exception as exc:              # noqa: BLE001 - reported below
            errors.append(exc)
    threads = [threading.Thread(target=yes, args=(p,)) for p in ("oak", "pine")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    doc = yaml.safe_load(_fitted(ws).read_text())
    assert {"oak", "pine", "other"} <= set(doc["pools"])
    assert sorted(e["pool_id"] for e in _events(ws)) == ["oak", "pine"]
