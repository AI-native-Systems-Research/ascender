"""`ascender bootstrap guard`: setup step C's guard rules, in the agent
host's own form, written on the owner's yes (bootstrap plan, design 5).

It only adds deny rules. It keeps every rule and every other setting a
file holds. Claude Code gets `.claude/settings.json`; Codex gets
`.codex/rules/ascender.rules`, with the rules Codex can't hold left to the
owner, who says when they are set up. `bootstrap status` then checks it.

Made-up workspaces in temp folders. Nothing is sent and nothing is started.
Status reads a made-up clone with a made-up .venv (never this checkout, so
the result does not depend on how it was set up) and a made-up home (never
the real one), where that clone's skills are linked, so the install and
skills steps are done and the guard is next.
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest
import yaml

import phase8_fakes as f8
from ascender import cli, ledger, owner_words, report, unattended
from ascender.bootstrap import guard, status
from test_bootstrap_status import fake_repo, link_skills

WHO = "Robin"
SETTINGS = Path(".claude") / "settings.json"
CODEX = Path(".codex") / "rules" / "ascender.rules"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    # Each status call here passes a made-up repo. One that leaves it out
    # reads a folder with no .venv, not this checkout, so it fails anywhere.
    monkeypatch.setattr(status, "REPO", tmp_path / "no-repo")
    w = tmp_path / "ws"
    w.mkdir()
    return w


def _write(ws, host, **kw):
    res = guard.plan(ws, host)
    kw.setdefault("digest", res["code"])
    kw.setdefault("who", WHO)
    kw.setdefault("quote", f"yes, {res['code']}")
    kw.setdefault("environ", {})
    return guard.write(ws, host, **kw)


def _set_up(ws, host, **kw):
    code = guard.set_up_code(host, guard.owner_part(ws, host))[:guard.CODE_LEN]
    kw.setdefault("digest", code)
    kw.setdefault("who", WHO)
    kw.setdefault("quote", f"done, {code}")
    kw.setdefault("environ", {})
    return guard.owner_set_up(ws, host, **kw)


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _guard_row(ws, host=None):
    # A made-up clone with a made-up .venv, and a made-up home with that
    # clone's skills linked: the skills check reads only $HOME's skills
    # folders.
    repo = fake_repo(ws.parent)                 # only adds files: safe again
    home = ws.parent / "home"
    if not home.exists():
        home.mkdir()
        link_skills(repo, home)
    doc = status.status(ws, environ={"PATH": os.environ.get("PATH", ""),
                                     "HOME": str(home)}, host=host, repo=repo)
    return next(r for r in doc["steps"] if r["step"] == "guard")


def _codex_patterns(path):
    return {tuple(tuple(x) if isinstance(x, list) else x for x in p)
            for p in guard.codex_forbidden(path)}


# --------------------------------------------------------------------------- #
# Claude Code
# --------------------------------------------------------------------------- #


def test_claude_code_makes_the_file_on_the_owners_yes(ws):
    res = guard.plan(ws, "claude-code")
    assert res["file"] == ".claude/settings.json" and not res["exists"]
    assert res["add"] == list(guard.RULES) and len(res["code"]) == guard.CODE_LEN
    assert not (ws / SETTINGS).exists()             # the preview writes nothing
    assert _guard_row(ws, "claude-code")["state"] == "next"
    out = _write(ws, "claude-code")
    assert out["state"] == "written"
    doc = json.loads((ws / SETTINGS).read_text())
    assert doc == {"permissions": {"deny": list(guard.RULES)}}
    ev = _events(ws, guard.WRITTEN)
    assert len(ev) == 1 and ev[0]["who"] == WHO and ev[0]["source"] == "chat"
    assert ev[0]["detail"]["quote"] == f"yes, {res['code']}"
    assert ev[0]["detail"]["added"] == list(guard.RULES)
    row = _guard_row(ws)                            # the host is found from the file
    assert row["state"] == "done" and "holds all 12 rules" in row["why"]


def test_the_merge_keeps_every_rule_and_every_other_setting(ws):
    old = {"model": "made-up-model",
           "env": {"MADE_UP": "1"},
           "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]},
           "permissions": {"allow": ["Bash(ls *)"], "ask": ["Bash(git push *)"],
                           "deny": ["Bash(rm -rf *)", "Bash(gh *)"],
                           "defaultMode": "default"},
           "extra": [1, 2, {"a": None}]}
    p = ws / SETTINGS
    p.parent.mkdir()
    p.write_text(json.dumps(old))
    res = guard.plan(ws, "claude-code")
    assert res["exists"] and "Bash(gh *)" not in res["add"] and len(res["add"]) == 11
    assert res["have"] == ["Bash(gh *)"]
    _write(ws, "claude-code")
    new = json.loads(p.read_text())                 # still valid JSON
    for k in ("model", "env", "hooks", "extra"):
        assert new[k] == old[k]
    perms = new["permissions"]
    assert {k: perms[k] for k in ("allow", "ask", "defaultMode")} == \
        {k: old["permissions"][k] for k in ("allow", "ask", "defaultMode")}
    # The rules that were there stay first, in their order; each rule once.
    assert perms["deny"][:2] == ["Bash(rm -rf *)", "Bash(gh *)"]
    assert sorted(perms["deny"]) == sorted(set(guard.RULES) | {"Bash(rm -rf *)"})
    assert list(new) == list(old)                   # the keys keep their order
    # The second time adds nothing and writes nothing.
    before = p.read_bytes()
    assert guard.plan(ws, "claude-code")["code"] is None
    assert _write(ws, "claude-code", digest="x" * 12)["state"] == "already"
    assert p.read_bytes() == before and len(_events(ws, guard.WRITTEN)) == 1


def test_status_sees_a_missing_rule(ws):
    _write(ws, "claude-code")
    p = ws / SETTINGS
    doc = json.loads(p.read_text())
    doc["permissions"]["deny"].remove("Bash(*reconcile*)")
    p.write_text(json.dumps(doc))
    row = _guard_row(ws)
    assert row["state"] == "next" and "lacks 1 of the 12 rules" in row["why"]
    assert "ascender bootstrap guard --host claude-code" in row["how"]
    assert guard.plan(ws, "claude-code")["add"] == ["Bash(*reconcile*)"]
    _write(ws, "claude-code")
    assert _guard_row(ws)["state"] == "done"


TOKEN_RULE = "Bash(*refresh-prom-token*)"


def test_the_token_script_rule_blocks_the_script_however_it_is_started():
    """Only the owner saves the Prometheus token (scripts/refresh-prom-token.sh)."""
    from fnmatch import fnmatchcase
    assert TOKEN_RULE in guard.RULES and guard.RULES[-1] == TOKEN_RULE
    assert TOKEN_RULE in guard.WORDS and TOKEN_RULE not in guard.DROPPED_WITH_RULE_ON
    glob = TOKEN_RULE[len("Bash("):-1]
    for cmd in ("~/git/ascender/scripts/refresh-prom-token.sh --workspace w",
                "scripts/refresh-prom-token.sh", "./refresh-prom-token.sh",
                "bash scripts/refresh-prom-token.sh --workspace w",
                "cd ~/git/ascender && scripts/refresh-prom-token.sh"):
        assert fnmatchcase(cmd, glob), cmd
    # The script it names is there.
    assert (Path(__file__).resolve().parents[1] / "scripts" / "refresh-prom-token.sh").is_file()


def test_codex_cant_hold_the_token_script_rule(ws):
    """Its first word is a path, so Codex can't hold it: it is the owner's."""
    assert TOKEN_RULE not in guard.CODEX
    assert TOKEN_RULE in guard.owner_part(ws, "codex")
    assert TOKEN_RULE in guard.owner_part(ws, "other")


def test_a_workspace_from_before_the_token_rule_lacks_only_that_one(ws):
    """An old workspace shows "lacks 1 rule"; the owner's yes adds just it."""
    p = ws / SETTINGS
    p.parent.mkdir()
    old = [r for r in guard.RULES if r != TOKEN_RULE]
    p.write_text(json.dumps({"permissions": {"deny": old}}))
    row = _guard_row(ws)
    assert row["state"] == "next" and "lacks 1 of the 12 rules" in row["why"]
    assert guard.plan(ws, "claude-code")["add"] == [TOKEN_RULE]
    _write(ws, "claude-code")
    assert json.loads(p.read_text())["permissions"]["deny"] == old + [TOKEN_RULE]
    assert _guard_row(ws)["state"] == "done"


def test_a_wrong_code_or_no_words_are_refused(ws):
    res = guard.plan(ws, "claude-code")
    with pytest.raises(guard.GuardError, match="the short code is now"):
        _write(ws, "claude-code", digest="0" * 12)
    with pytest.raises(guard.GuardError, match="the short code is now"):
        _write(ws, "claude-code", digest=res["code"][:6])
    with pytest.raises(guard.GuardError, match="the owner's own words"):
        _write(ws, "claude-code", quote="")
    assert not (ws / SETTINGS).exists() and not _events(ws, guard.WRITTEN)


def test_a_file_changed_after_the_code_was_shown_is_refused(ws):
    p = ws / SETTINGS
    p.parent.mkdir()
    p.write_text('{"permissions": {"deny": []}}')
    res = guard.plan(ws, "claude-code")
    p.write_text('{"permissions": {"deny": ["Bash(rm *)"]}}')
    with pytest.raises(guard.GuardError, match="the short code is now"):
        _write(ws, "claude-code", digest=res["code"], quote=f"yes {res['code']}")
    assert json.loads(p.read_text()) == {"permissions": {"deny": ["Bash(rm *)"]}}


def test_unattended_and_not_a_person_are_refused(ws):
    with pytest.raises(unattended.Refused):
        _write(ws, "claude-code", environ={unattended.ENV: "1"})
    with pytest.raises(guard.GuardError, match="not a person"):
        _write(ws, "claude-code", who="agent")
    with pytest.raises(unattended.Refused):
        _set_up(ws, "other", environ={unattended.ENV: "1"})
    assert not (ws / SETTINGS).exists()
    assert not ledger.read(ledger.workspace_events(ws))


@pytest.mark.parametrize("text,word", [
    ("{not json", "is not valid JSON"),
    ("[1]", "must be a JSON object"),
    ('{"permissions": {"deny": "Bash(gh *)"}}', "must be a list of rules"),
    # Writing these back would change them, so they are the owner's to fix.
    ('{"a": 1, "a": 2}', "there twice"),
    ('{"x": 1e400}', "too large"),
    ('{"x": NaN}', "is not JSON"),
])
def test_a_file_of_the_wrong_shape_is_left_alone(ws, text, word):
    p = ws / SETTINGS
    p.parent.mkdir()
    p.write_text(text)
    with pytest.raises(guard.GuardError, match=word):
        guard.plan(ws, "claude-code")
    assert p.read_text() == text


def test_a_link_is_not_written_through(ws, tmp_path):
    real = tmp_path / "elsewhere.json"
    real.write_text("{}")
    (ws / ".claude").mkdir()
    (ws / SETTINGS).symlink_to(real)
    with pytest.raises(guard.GuardError, match="is a link"):
        guard.plan(ws, "claude-code")
    assert real.read_text() == "{}"


@pytest.mark.parametrize("linked", [".claude", "settings.json"])
def test_a_link_on_the_way_to_the_file_is_not_written_through(ws, tmp_path, linked):
    other = tmp_path / "other"
    other.mkdir()
    (other / "settings.json").write_text("{}")
    if linked == ".claude":
        (ws / ".claude").symlink_to(other, target_is_directory=True)
    else:
        (ws / ".claude").mkdir()
        (ws / SETTINGS).symlink_to(other / "settings.json")
    with pytest.raises(guard.GuardError, match="is a link"):
        guard.plan(ws, "claude-code")
    with pytest.raises(guard.GuardError, match="is a link"):
        _write(ws, "claude-code", digest="x" * 12)
    assert (other / "settings.json").read_text() == "{}"
    assert sorted(x.name for x in other.iterdir()) == ["settings.json"]


def test_a_linked_codex_rules_folder_is_not_written_through(ws, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (ws / ".codex").mkdir()
    (ws / ".codex" / "rules").symlink_to(other, target_is_directory=True)
    with pytest.raises(guard.GuardError, match=r"\.codex/rules is a link"):
        guard.plan(ws, "codex")
    assert not list(other.iterdir())


def _rule_on(monkeypatch):
    from ascender import standing_rule
    monkeypatch.setattr(standing_rule, "covers", lambda w, step: standing_rule.Grant(
        step == standing_rule.CAPTURE, step, "made up"))


def test_with_the_standing_rule_on_the_capture_rule_is_the_owners_choice(ws, monkeypatch,
                                                                        capsys):
    _rule_on(monkeypatch)
    # --write still adds it: dropping it is the owner's call, not the agent's.
    assert cli.main(["bootstrap", "guard", "--workspace", str(ws), "--host",
                     "claude-code"]) == 0
    assert "Bash(*capture_prom*) is your choice" in capsys.readouterr().out
    _write(ws, "claude-code")
    p = ws / SETTINGS
    doc = json.loads(p.read_text())
    assert doc["permissions"]["deny"] == list(guard.RULES)
    assert _guard_row(ws)["state"] == "done"
    # The owner takes it out by hand: status still counts the step done.
    doc["permissions"]["deny"].remove("Bash(*capture_prom*)")
    p.write_text(json.dumps(doc))
    row = _guard_row(ws)
    assert row["state"] == "done" and "your choice" in row["why"]


# --------------------------------------------------------------------------- #
# Codex
# --------------------------------------------------------------------------- #


def test_codex_gets_its_rules_file_and_the_rest_waits_on_the_owner(ws):
    res = guard.plan(ws, "codex")
    assert res["file"] == ".codex/rules/ascender.rules"
    assert res["add"] == [r for r in guard.RULES if r in guard.CODEX]
    assert "Bash(*inbox/answers*)" in res["owner"] and "Edit(/inbox/answers/**)" in res["owner"]
    assert "Bash(gh *)" not in res["owner"]
    row = _guard_row(ws, "codex")
    assert row["state"] == "next" and "lacks the Codex form of 6 rule(s)" in row["why"]
    _write(ws, "codex")
    p = ws / CODEX
    text = p.read_text()
    ast.parse(text)                                 # Starlark, in Python's syntax
    assert text.count("prefix_rule(") == 6 and text.count('decision = "forbidden"') == 6
    assert _codex_patterns(p) == {pat for pats in guard.CODEX.values() for pat in pats}
    # Ascender wrote what Codex can hold; the rest is the owner's, so it waits.
    row = _guard_row(ws)                            # the host is found from the folder
    assert row["state"] == "waiting on you" and row["who"] == "you"
    assert "Codex can't hold 11 rule(s)" in row["why"]
    assert "Bash(*inbox/answers*)" in row["how"]
    # The owner's word that they set up the rest.
    out = _set_up(ws, "codex")
    assert out["rules"] == guard.owner_part(ws, "codex")
    ev = _events(ws, guard.SET_UP)
    assert len(ev) == 1 and ev[0]["detail"]["host"] == "codex" and ev[0]["who"] == WHO
    row = _guard_row(ws)
    assert row["state"] == "done" and "Ascender can't check those" in row["why"]


def test_codex_keeps_the_owners_rules_and_adds_only_what_is_missing(ws):
    d = ws / ".codex" / "rules"
    d.mkdir(parents=True)
    mine = ('# my own rules\nprefix_rule(pattern = ["rm", "-rf"], decision = "forbidden")\n'
            'prefix_rule(pattern = ["ascender"], decision = "prompt")\n')
    (d / "default.rules").write_text('prefix_rule(pattern = ["gh"], decision = "forbidden")\n')
    (d / "ascender.rules").write_text(mine)
    res = guard.plan(ws, "codex")
    assert "Bash(gh *)" in res["have"] and "Bash(gh *)" not in res["add"]
    _write(ws, "codex")
    text = (d / "ascender.rules").read_text()
    assert text.startswith(mine)                    # kept as it was, word for word
    assert (d / "default.rules").read_text() == \
        'prefix_rule(pattern = ["gh"], decision = "forbidden")\n'
    pats = _codex_patterns(d / "ascender.rules")
    assert ("rm", "-rf") in pats and ("gh",) not in pats
    assert guard.plan(ws, "codex")["add"] == []


def test_a_broader_codex_rule_covers_a_narrower_one(ws):
    d = ws / ".codex" / "rules"
    d.mkdir(parents=True)
    (d / "mine.rules").write_text(
        'prefix_rule(pattern = ["ascender"], decision = "forbidden")\n'
        'prefix_rule(pattern = [["python", "python3", "py"]], decision = "forbidden")\n')
    assert guard.plan(ws, "codex")["add"] == ["Bash(gh *)"]


def test_codex_status_sees_a_rule_taken_away(ws):
    _write(ws, "codex")
    _set_up(ws, "codex")
    assert _guard_row(ws)["state"] == "done"
    p = ws / CODEX
    text = p.read_text()
    cut = text.index('prefix_rule(\n    pattern = ["ascender", "ui"]')
    p.write_text(text[:cut] + text[text.index(")\n", cut) + 2:])
    row = _guard_row(ws)
    assert row["state"] == "next" and "lacks the Codex form of 1 rule(s)" in row["why"]


def test_a_plain_yes_writes_the_rules_and_the_event_says_so(ws):
    """Issue #418: no code in the owner's reply; --digest still names it."""
    assert _write(ws, "claude-code", quote="yes, go ahead")["state"] == "written"
    [ev] = _events(ws, guard.WRITTEN)
    assert ev["detail"]["reply_has_code"] is False


def test_the_owners_word_needs_their_words_not_the_code(ws):
    _write(ws, "codex")
    with pytest.raises(guard.GuardError, match="the owner's own words"):
        _set_up(ws, "codex", quote=" ")
    _set_up(ws, "codex", quote="done, I set them up")
    [ev] = _events(ws, guard.SET_UP)
    assert ev["detail"]["reply_has_code"] is False


def test_the_owners_word_comes_after_the_codex_file_and_needs_the_code(ws):
    with pytest.raises(guard.GuardError, match="write Codex's rules file first"):
        _set_up(ws, "codex")
    _write(ws, "codex")
    with pytest.raises(guard.GuardError, match="the short code is now"):
        _set_up(ws, "codex", digest="f" * 12)
    with pytest.raises(guard.GuardError, match="nothing is left to you"):
        _set_up(ws, "claude-code")
    assert not _events(ws, guard.SET_UP)


@pytest.mark.parametrize("text", [
    # An argument Codex does not take: Codex can't read the file at all.
    'prefix_rule(pattern = ["gh"], decision = "forbidden", foo = 1)\n',
    # Inside a def: Codex never makes the rule.
    'def f():\n    prefix_rule(pattern = ["gh"], decision = "forbidden")\n',
    # Anything but prefix_rule lines.
    'x = ["gh"]\nprefix_rule(pattern = x, decision = "forbidden")\n',
    'prefix_rule(pattern = [w for w in ["gh"]], decision = "forbidden")\n',
    'prefix_rule(pattern = {["gh"]: 1}, decision = "forbidden")\n',
    'prefix_rule(pattern = ["g" + "h"], decision = "forbidden")\n',
    'prefix_rule(pattern = ["gh"], decision = "forbid")\n',
    'prefix_rule(pattern = [], decision = "forbidden")\n',
    # A match example the rule does not fit: Codex can't read the file.
    'prefix_rule(pattern = ["gh"], decision = "forbidden", match = ["ls x"])\n',
    'prefix_rule(pattern = ["gh"], decision = "forbidden", not_match = ["gh pr"])\n',
])
def test_a_codex_rule_ascender_cant_be_sure_of_is_not_counted(ws, text):
    d = ws / ".codex" / "rules"
    d.mkdir(parents=True)
    (d / "mine.rules").write_text(text)
    with pytest.raises(guard.GuardError, match="mine.rules"):
        guard.plan(ws, "codex")
    row = _guard_row(ws)
    assert row["state"] == "next" and "mine.rules" in row["why"]


def test_the_command_stops_on_one_line_for_a_codex_file_it_cant_read(ws, capsys):
    d = ws / ".codex" / "rules"
    d.mkdir(parents=True)
    (d / "mine.rules").write_text('prefix_rule(pattern = {["gh"]: 1}, decision = "forbidden")\n')
    assert cli.main(["bootstrap", "guard", "--workspace", str(ws), "--host", "codex"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("STOPPED:") and out.count("\n") == 1


def test_plain_codex_rules_in_the_forms_codex_takes_are_counted(ws):
    d = ws / ".codex" / "rules"
    d.mkdir(parents=True)
    (d / "mine.rules").write_text(
        "# a comment\n"
        'prefix_rule(["gh"], "forbidden")\n'
        "prefix_rule(pattern = ['ascender', 'ui'], decision = 'forbidden', "
        'justification = "mine", match = ["ascender ui x"], not_match = ["ascender case"],)\n'
        'prefix_rule(pattern = ["ls"])\n')
    assert _codex_patterns(d / "mine.rules") == {("gh",), ("ascender", "ui")}
    res = guard.plan(ws, "codex")
    assert "Bash(gh *)" in res["have"] and "Bash(*ascender ui*)" in res["have"]


def test_a_codex_file_that_is_not_a_rules_file_is_named(ws):
    d = ws / ".codex" / "rules"
    d.mkdir(parents=True)
    (d / "ascender.rules").write_text("prefix_rule(\n")
    with pytest.raises(guard.GuardError, match="can't be read as a Codex rules file"):
        guard.plan(ws, "codex")
    row = _guard_row(ws)
    assert row["state"] == "next" and "can't be read" in row["why"]


# --------------------------------------------------------------------------- #
# Another host
# --------------------------------------------------------------------------- #


def test_another_host_gets_the_list_and_waits_on_the_owner(ws):
    res = guard.plan(ws, "other")
    assert res["file"] is None and res["owner"] == list(guard.RULES)
    with pytest.raises(guard.GuardError, match="only for claude-code and codex"):
        guard.write(ws, "other", digest="x" * 12, who=WHO, quote="x", environ={})
    row = _guard_row(ws, "other")
    assert row["state"] == "waiting on you" and "Bash(gh *)" in row["how"]
    _set_up(ws, "other")
    assert guard.detect_host(ws) == "other"
    row = _guard_row(ws)
    assert row["state"] == "done" and "set up the other 12 yourself" in row["why"]


def test_another_host_says_the_standing_rule_only_when_it_is_on(ws, monkeypatch, capsys):
    base = ["bootstrap", "guard", "--workspace", str(ws), "--host", "other"]
    assert cli.main(base) == 0
    out = capsys.readouterr().out
    assert "standing rule" not in out and "Set up these 12 deny rule(s)" in out
    _rule_on(monkeypatch)
    assert cli.main(base) == 0
    out = capsys.readouterr().out
    assert "The standing rule is on and covers capture" in out
    assert "Set up these 12 deny rule(s)" in out and "Bash(*capture_prom*)" in out


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def test_the_command_shows_the_rules_and_writes_on_the_yes(ws, capsys):
    base = ["bootstrap", "guard", "--workspace", str(ws), "--host", "claude-code"]
    assert cli.main(base) == 0
    out = capsys.readouterr().out
    code = guard.plan(ws, "claude-code")["code"]
    assert f"short code: {code}" in out and '"Bash(gh *)"' in out
    assert not (ws / SETTINGS).exists()
    assert cli.main(base + ["--write", "--digest", code]) == 2      # no --who, --quote
    assert "needs --digest" in capsys.readouterr().out
    assert cli.main(base + ["--write", "--digest", code, "--who", WHO,
                            "--quote", "yes"]) == 0
    out = capsys.readouterr().out
    assert "written:" in out and owner_words.WARNING in out
    assert _guard_row(ws)["state"] == "done"


def test_the_command_for_codex_says_what_codex_cant_hold(ws, capsys):
    base = ["bootstrap", "guard", "--workspace", str(ws), "--host", "codex"]
    assert cli.main(base) == 0
    out = capsys.readouterr().out
    assert "prefix_rule(" in out and "Codex can't hold these at all:" in out
    assert "Bash(*inbox/answers*)" in out and "--owner-set-up --digest" in out
    assert "trust the workspace" in out


def test_the_command_is_refused_unattended(ws, capsys, monkeypatch):
    code = guard.plan(ws, "claude-code")["code"]
    monkeypatch.setenv(unattended.ENV, "1")
    assert cli.main(["bootstrap", "guard", "--workspace", str(ws), "--host", "claude-code",
                     "--write", "--digest", code, "--who", WHO, "--quote", f"yes {code}"]) == 2
    assert "REFUSED" in capsys.readouterr().out
    assert not (ws / SETTINGS).exists()


def test_the_events_are_known_to_the_report():
    assert guard.WRITTEN in report.EVENT_KINDS and guard.SET_UP in report.EVENT_KINDS


def test_the_event_names_the_cluster_once_cluster_yaml_is_there(ws):
    (ws / "cluster.yaml").write_text(yaml.safe_dump(f8.CLUSTER, sort_keys=False))
    _write(ws, "claude-code")
    assert _events(ws, guard.WRITTEN)[0]["cluster_id"] == f8.CLUSTER["cluster_id"]


# --------------------------------------------------------------------------- #
# The standing rule: the bare on/off stay blocked; `set` only where scheduled
# --------------------------------------------------------------------------- #


SET_RULE = "Bash(*ascender standing-rule set*)"


def _blocked(cmd: str, rules) -> bool:
    from fnmatch import fnmatchcase
    return any(fnmatchcase(cmd, r[len("Bash("):-1]) for r in rules if r.startswith("Bash("))


def _codex_blocked(cmd: str, table) -> bool:
    words = cmd.split()
    for pats in table.values():
        for pat in pats:
            if len(words) >= len(pat) and all(
                    (w in p) if isinstance(p, tuple) else w == p for w, p in zip(words, pat)):
                return True
    return False


ON_OFF = ("ascender standing-rule on --who Avery",
          "ascender standing-rule off --who Avery",
          ".venv/bin/ascender standing-rule on --who Avery --workspace w")
SET = ("ascender standing-rule set on --workspace w",
       "ascender standing-rule set on --workspace w --write --digest abc --who Avery "
       "--by Helper --quote \"yes abc\"",
       "ascender standing-rule set off --workspace w")


def test_the_bare_on_and_off_are_still_blocked_everywhere():
    for cmd in ON_OFF:
        assert _blocked(cmd, guard.RULES) and _blocked(cmd, guard.SCHEDULED), cmd
    for cmd in ON_OFF[:2]:
        assert _codex_blocked(cmd, guard.CODEX), cmd


def test_set_is_not_blocked_in_the_attended_list():
    assert SET_RULE not in guard.RULES and SET_RULE not in guard.CODEX
    for cmd in SET:
        assert not _blocked(cmd, guard.RULES), cmd
        assert not _codex_blocked(cmd, guard.CODEX), cmd


def test_set_is_blocked_in_the_scheduled_list():
    assert guard.SCHEDULED_ONLY == (SET_RULE,)
    assert guard.SCHEDULED == guard.RULES + guard.SCHEDULED_ONLY
    assert SET_RULE in guard.WORDS and set(guard.SCHEDULED_CODEX) == {SET_RULE}
    for cmd in SET:
        assert _blocked(cmd, guard.SCHEDULED), cmd
        assert _codex_blocked(cmd, guard.SCHEDULED_CODEX), cmd
    assert not _codex_blocked("ascender standing-rule show", guard.SCHEDULED_CODEX)


def test_the_scheduled_folder_docs_hold_the_scheduled_list():
    """docs/getting-started.md's scheduled folder settings (Option A) block
    every rule of SCHEDULED, and its Codex rules file blocks `set`."""
    import re
    root = Path(__file__).resolve().parents[1]
    text = (root / "docs" / "getting-started.md").read_text(encoding="utf-8")
    block = re.search(r"### Option A.*?```json\n(.*?)```", text, re.S).group(1)
    deny = json.loads(block)["permissions"]["deny"]
    for r in guard.SCHEDULED:
        if r.startswith("Edit("):
            continue  # the scheduled folder names the workspace's full path
        assert r in deny, r
    codex = re.search(r"### Option B.*?### Option C", text, re.S).group(0)
    assert 'prefix_rule(pattern=["ascender", "standing-rule", "set"], ' \
           'decision="forbidden")' in codex
    host = (root / "references" / "host-setup.md").read_text(encoding="utf-8")
    assert SET_RULE in host
