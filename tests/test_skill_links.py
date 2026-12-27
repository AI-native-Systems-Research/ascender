"""`ascender skills link` and `unlink` (ascender/skill_links.py), on a
made-up home folder and made-up Ascender clones in tmp_path.

Each test checks first that the home it uses is not the real one, and sets
HOME to it. No test reads a workspace of the owner's, starts a process or
stops one. The person is the made-up "Avery".
"""
from __future__ import annotations

import argparse
import json
import os
import pwd
from pathlib import Path

import pytest

from ascender import cli, ledger, skill_links as sl, unattended
from words_check import old_words

REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
NAMES = ("alpha", "beta", "gamma")


def make_clone(root: Path, names=NAMES) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text('[project]\nname = "ascender"\nversion = "0"\n',
                                         encoding="utf-8")
    for n in names:
        (root / "skills" / n).mkdir(parents=True, exist_ok=True)
        (root / "skills" / n / "SKILL.md").write_text(f"---\nname: {n}\n---\nMade up.\n",
                                                     encoding="utf-8")
    return root


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    assert h.resolve() != REAL_HOME.resolve()
    assert REAL_HOME.resolve() not in h.resolve().parents
    monkeypatch.setenv("HOME", str(h))
    for name in (unattended.ENV, unattended.OLD_NAME, "ASCENDER_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    return h


@pytest.fixture
def repo(tmp_path):
    return make_clone(tmp_path / "git" / "ascender")


ENV: dict[str, str] = {}


def snapshot(root: Path) -> dict[str, str]:
    """Every path under root, with what it is (no link followed)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            p = Path(dirpath) / n
            rel = str(p.relative_to(root))
            if p.is_symlink():
                out[rel] = "link:" + os.readlink(p)
            elif p.is_dir():
                out[rel] = "folder"
            else:
                out[rel] = "file:" + p.read_text(encoding="utf-8", errors="replace")
    return out


def yes(repo, home, **kw):
    p = sl.preview(repo, home, environ=ENV, **{k: v for k, v in kw.items()
                                               if k in ("dirs", "workspace", "mode")})
    code = p["code"]
    return sl.write(repo, home, digest=code, who="Avery", quote=f"yes {code}", environ=ENV,
                    **kw)


def link_of(path: Path) -> str:
    assert path.is_symlink(), path
    return os.readlink(path)


# --------------------------------------------------------------------------- #
# Where the links go
# --------------------------------------------------------------------------- #


def test_the_plan_links_each_skill_into_agents_skills_and_makes_it(repo, home):
    p = sl.preview(repo, home, environ=ENV)
    assert [f["folder"] for f in p["folders"]] == ["~/.agents/skills"]
    [f] = p["folders"]
    assert f["state"] == "make"
    assert [(e["name"], e["kind"]) for e in f["entries"]] == [(n, "missing") for n in NAMES]
    assert p["todo"] == 3 and len(p["code"]) == 12 and not p["done"]


def test_no_claude_folder_is_made_when_claude_code_is_not_in_use(repo, home):
    res = yes(repo, home)
    assert res["state"] == "written"
    assert not (home / ".claude").exists()
    assert sorted(os.listdir(home / ".agents" / "skills")) == list(NAMES)


def test_claude_skills_is_linked_and_made_when_claude_is_there(repo, home):
    (home / ".claude").mkdir()
    p = sl.preview(repo, home, environ=ENV)
    assert [f["folder"] for f in p["folders"]] == ["~/.agents/skills", "~/.claude/skills"]
    yes(repo, home)
    for n in NAMES:
        assert link_of(home / ".claude" / "skills" / n) == str(repo / "skills" / n)


def test_a_row_whose_agent_reads_agents_skills_adds_no_folder(repo, home):
    for d in (".gemini", ".copilot", ".codex", ".config/opencode"):
        (home / d).mkdir(parents=True)
    p = sl.preview(repo, home, environ=ENV)
    assert [f["folder"] for f in p["folders"]] == ["~/.agents/skills"]


def test_the_preview_writes_nothing(repo, home, tmp_path, capsys):
    (home / ".claude").mkdir()
    before = snapshot(tmp_path)
    p = sl.preview(repo, home, environ=ENV)
    assert p["todo"] == 6
    args = cli.build_parser().parse_args(["skills", "link"])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=NotATerminal()) == 0
    out = capsys.readouterr().out
    assert f"Short code: {p['code']}" in out and "skills link approve --digest" in out
    assert old_words(out) == []
    assert snapshot(tmp_path) == before


def test_write_with_the_code_makes_full_path_links_and_a_second_run_plans_nothing(repo, home):
    (home / ".claude").mkdir()
    res = yes(repo, home)
    assert res["state"] == "written" and len(res["made"]) == 6
    for folder in (".agents/skills", ".claude/skills"):
        for n in NAMES:
            target = link_of(home / folder / n)
            assert target == str(repo / "skills" / n) and os.path.isabs(target)
    again = sl.preview(repo, home, environ=ENV)
    assert again["todo"] == 0 and again["code"] is None and again["done"]
    assert sl.write(repo, home, digest="0" * 12, who="Avery", quote="0" * 12,
                    environ=ENV)["state"] == "already"
    # Nothing was written inside the clone.
    assert sorted(os.listdir(repo)) == ["pyproject.toml", "skills"]
    assert sorted(os.listdir(repo / "skills")) == list(NAMES)


def test_a_wrong_or_old_code_writes_nothing(repo, home, tmp_path):
    p = sl.preview(repo, home, environ=ENV)
    before = snapshot(tmp_path)
    with pytest.raises(sl.SkillLinkError, match="nothing was written"):
        sl.write(repo, home, digest="abcdefabcdef", who="Avery", quote="yes abcdefabcdef",
                 environ=ENV)
    assert snapshot(tmp_path) == before
    # The folder changes after the code was shown: the old code no longer fits.
    (home / ".agents" / "skills").mkdir(parents=True)
    (home / ".agents" / "skills" / "other").mkdir()
    before = snapshot(tmp_path)
    with pytest.raises(sl.SkillLinkError, match="short code is now"):
        sl.write(repo, home, digest=p["code"], who="Avery", quote=f"yes {p['code']}",
                 environ=ENV)
    assert snapshot(tmp_path) == before


def test_the_quote_must_be_given_and_the_name_a_person(repo, home, tmp_path):
    p = sl.preview(repo, home, environ=ENV)
    before = snapshot(tmp_path)
    with pytest.raises(sl.SkillLinkError, match="the owner's own words"):
        sl.write(repo, home, digest=p["code"], who="Avery", quote=" ", environ=ENV)
    with pytest.raises(sl.SkillLinkError, match="not a person"):
        sl.write(repo, home, digest=p["code"], who="agent", quote=p["code"], environ=ENV)
    assert snapshot(tmp_path) == before


def test_a_plain_yes_links_and_the_event_says_so(repo, home, tmp_path, capsys):
    """Issue #418: --digest names the plan; the owner's words need not hold it."""
    ws = tmp_path / "ws"
    ws.mkdir()
    p = sl.preview(repo, home, environ=ENV)
    res = sl.write(repo, home, digest=p["code"], who="Avery", quote="yes, link them",
                   environ=ENV, event_workspace=ws)
    assert res["state"] == "written"
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == sl.LINKED]
    assert ev["detail"]["reply_has_code"] is False


def test_the_code_does_not_hold_the_time(repo, home, monkeypatch):
    import datetime as dt
    import types
    a = sl.preview(repo, home, environ=ENV)

    class Later(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2031, 1, 2, 3, 4, 5, tzinfo=tz)

    monkeypatch.setattr(sl, "_dt", types.SimpleNamespace(datetime=Later,
                                                         timezone=dt.timezone))
    monkeypatch.setattr(ledger, "now_text", lambda: "2031-01-02T03:04:05Z")
    b = sl.preview(repo, home, environ=ENV)
    assert a["code"] == b["code"]
    # A yes a day after the code was shown still fits.
    res = sl.write(repo, home, digest=a["code"], who="Avery", quote=a["code"], environ=ENV,
                   at="2026-12-09T10:00:00Z")
    assert res["code_used"] == a["code"]


# --------------------------------------------------------------------------- #
# What is there now
# --------------------------------------------------------------------------- #


def test_a_stale_copy_is_moved_aside_never_deleted_and_linked(repo, home):
    copy = home / ".agents" / "skills" / "alpha"
    copy.mkdir(parents=True)
    (copy / "SKILL.md").write_text("old words\n", encoding="utf-8")
    p = sl.preview(repo, home, environ=ENV)
    [e] = [e for e in p["folders"][0]["entries"] if e["name"] == "alpha"]
    assert e["kind"] == "stale_copy"
    assert "~/.local/state/ascender/stale-skills/<UTC time of the yes>/.agents/skills/alpha" \
        in e["do"]
    assert p["counts"]["stale_copy"] == 1
    res = sl.write(repo, home, digest=p["code"], who="Avery", quote=p["code"], environ=ENV,
                   at="2026-12-08T10:00:00Z")
    moved = home / ".local/state/ascender/stale-skills/20261208T100000Z/.agents/skills/alpha"
    assert (moved / "SKILL.md").read_text(encoding="utf-8") == "old words\n"
    assert res["moved_aside"] == [{"from": "~/.agents/skills/alpha",
                                   "to": "~/.local/state/ascender/stale-skills/"
                                         "20261208T100000Z/.agents/skills/alpha"}]
    assert link_of(copy) == str(repo / "skills" / "alpha")


@pytest.mark.parametrize("lock", [
    {"version": 3, "skills": {"alpha": {"source": "made-up/repo"}}},
    [{"name": "alpha", "source": "made-up/repo"}],
])
def test_a_copy_the_npx_lock_file_lists_is_not_moved(repo, home, lock, capsys):
    copy = home / ".agents" / "skills" / "alpha"
    copy.mkdir(parents=True)
    (home / ".agents" / ".skill-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    p = sl.preview(repo, home, environ=ENV)
    [e] = [e for e in p["folders"][0]["entries"] if e["name"] == "alpha"]
    assert e["kind"] == "lock_listed"
    assert "`npx skills remove alpha -g`" in e["do"]
    assert p["counts"]["lock_listed"] == 1
    yes(repo, home)
    assert copy.is_dir() and not copy.is_symlink()
    assert not sl.check(repo, home, environ=ENV)["done"]
    print("\n".join(sl.lines(sl.preview(repo, home, environ=ENV))))
    assert "npx skills remove alpha -g" in capsys.readouterr().out


def test_an_unreadable_lock_file_lists_nothing_and_is_reported(repo, home):
    (home / ".agents" / "skills" / "alpha").mkdir(parents=True)
    (home / ".agents" / ".skill-lock.json").write_text("{not json", encoding="utf-8")
    p = sl.preview(repo, home, environ=ENV)
    [e] = [e for e in p["folders"][0]["entries"] if e["name"] == "alpha"]
    assert e["kind"] == "stale_copy"
    assert any("lock file" in n and "can't be read" in n for n in p["notes"])


def test_other_clone_broken_gone_and_foreign_links(repo, home, tmp_path):
    other = make_clone(tmp_path / "old" / "ascender")
    foreign = tmp_path / "elsewhere" / "skills" / "gamma"
    foreign.mkdir(parents=True)
    d = home / ".agents" / "skills"
    d.mkdir(parents=True)
    os.symlink(other / "skills" / "alpha", d / "alpha")             # another clone
    os.symlink(tmp_path / "nowhere" / "beta", d / "beta")           # broken
    os.symlink(foreign, d / "gamma")                                 # not an Ascender clone
    (repo / "skills" / "delta").mkdir()
    os.symlink(repo / "skills" / "delta", d / "delta")               # gone after the rmdir
    (repo / "skills" / "delta").rmdir()
    p = sl.preview(repo, home, environ=ENV)
    kinds = {e["name"]: e["kind"] for e in p["folders"][0]["entries"]}
    assert kinds == {"alpha": "other_clone", "beta": "broken", "gamma": "left_alone",
                     "delta": "gone_skill"}
    c = sl.check(repo, home, environ=ENV)
    assert not c["done"]
    assert {k: c["counts"][k] for k in ("other_clone", "broken", "left_alone", "gone_skill")} \
        == {"other_clone": 1, "broken": 1, "left_alone": 1, "gone_skill": 1}
    yes(repo, home)
    assert link_of(d / "alpha") == str(repo / "skills" / "alpha")
    assert link_of(d / "beta") == str(repo / "skills" / "beta")
    assert link_of(d / "gamma") == str(foreign)                      # left alone
    assert not os.path.lexists(d / "delta")
    assert (other / "skills" / "alpha" / "SKILL.md").is_file()       # the other clone is kept
    c = sl.check(repo, home, environ=ENV)
    assert c["done"] and c["counts"]["left_alone"] == 1
    assert any("leaves them alone" in n for n in c["notes"])


@pytest.mark.parametrize("which", ["parent", "itself"])
def test_a_skills_folder_that_is_a_link_is_not_written_through(repo, home, tmp_path, which):
    real = tmp_path / "dotfiles" / "agents"
    (real / "skills").mkdir(parents=True)
    if which == "parent":
        os.symlink(real, home / ".agents")
    else:
        (home / ".agents").mkdir()
        os.symlink(real / "skills", home / ".agents" / "skills")
    (home / ".claude").mkdir()
    p = sl.preview(repo, home, environ=ENV)
    agents = p["folders"][0]
    shown = "~/.agents" if which == "parent" else "~/.agents/skills"
    assert agents["state"] == "link" and agents["link"] == shown
    assert all(e.get("by_hand") for e in agents["entries"])
    assert p["counts"]["folder_link"] == 1 and p["todo"] == 3     # only ~/.claude/skills
    yes(repo, home)
    assert os.listdir(real / "skills") == []
    assert sorted(os.listdir(home / ".claude" / "skills")) == list(NAMES)
    assert not sl.check(repo, home, environ=ENV)["done"]


def test_a_link_into_this_clone_to_another_skill_is_named_so_and_fixed(repo, home):
    d = home / ".agents" / "skills"
    d.mkdir(parents=True)
    os.symlink(repo / "skills" / "beta", d / "alpha")
    p = sl.preview(repo, home, environ=ENV)
    [e] = [e for e in p["folders"][0]["entries"] if e["name"] == "alpha"]
    assert e["kind"] == "wrong_skill" and "another skill" in e["now"]
    assert "another Ascender clone" not in "\n".join(sl.lines(p))
    yes(repo, home)
    assert link_of(d / "alpha") == str(repo / "skills" / "alpha")


@pytest.mark.parametrize("where", ["this", "other"])
def test_a_fixed_folder_inside_a_clone_is_skipped(tmp_path, home, where):
    if where == "this":
        repo = make_clone(home / ".agents")              # the clone's skills/ is ~/.agents/skills
        folder = "~/.agents/skills"
    else:
        repo = make_clone(tmp_path / "git" / "ascender")
        make_clone(home / ".claude")                     # ~/.claude/skills is another clone's
        folder = "~/.claude/skills"
    clone_root = home / (".agents" if where == "this" else ".claude")
    before = snapshot(clone_root)
    p = sl.preview(repo, home, environ=ENV)
    [f] = [f for f in p["folders"] if f["folder"] == folder]
    assert f["state"] == "in_clone" and f["entries"] == []
    assert p["counts"]["in_clone"] == 1
    assert any(folder in n and "writes nothing" in n for n in p["notes"])
    if where == "this":
        assert p["todo"] == 0 and p["code"] is None
        assert sl.write(repo, home, digest="0" * 12, who="Avery", quote="0" * 12,
                        environ=ENV)["state"] == "already"
    else:
        yes(repo, home)                                  # only ~/.agents/skills is linked
        assert sorted(os.listdir(home / ".agents" / "skills")) == list(NAMES)
    assert snapshot(clone_root) == before                # the clone is not touched
    assert not sl.check(repo, home, environ=ENV)["done"]


def test_a_stale_copy_is_not_moved_through_a_link(repo, home, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, home / ".local")
    copy = home / ".agents" / "skills" / "alpha"
    copy.mkdir(parents=True)
    (copy / "SKILL.md").write_text("old words\n", encoding="utf-8")
    p = sl.preview(repo, home, environ=ENV)
    [e] = [e for e in p["folders"][0]["entries"] if e["name"] == "alpha"]
    assert e["kind"] == "stale_copy" and e["by_hand"] and "~/.local is a link" in e["do"]
    assert p["todo"] == 2 and p["counts"]["stale_copy"] == 1
    assert any("Move them by hand" in n for n in p["notes"])
    yes(repo, home)
    assert copy.is_dir() and not copy.is_symlink()
    assert (copy / "SKILL.md").read_text(encoding="utf-8") == "old words\n"
    assert os.listdir(outside) == []
    assert not sl.check(repo, home, environ=ENV)["done"]


# --------------------------------------------------------------------------- #
# --dir
# --------------------------------------------------------------------------- #


def test_dir_is_refused_when_it_fails_a_check(repo, home, tmp_path):
    (home / "afile").write_text("x", encoding="utf-8")
    (home / "tools" / "plugins").mkdir(parents=True)
    (tmp_path / "outside" / "skills").mkdir(parents=True)
    ws = home / "work"
    (ws / "skills").mkdir(parents=True)
    inner = make_clone(home / "git" / "ascender")
    ws2 = home / "work2"
    ws2.mkdir()
    (home / ".x").mkdir()
    os.symlink(tmp_path / "outside" / "skills", home / ".x" / "skills")
    checks = {
        "~/missing/skills": "does not exist",
        "~/afile": "not a folder",
        str(tmp_path / "outside" / "skills"): "not under your home folder",
        "~/.x/skills": "not under your home folder",          # a link out of home
        "~/tools/plugins": "not `skills`",
        "~/git/ascender/skills": "inside another Ascender clone",
    }
    before = snapshot(tmp_path)
    for text, why in checks.items():
        with pytest.raises(sl.SkillLinkError, match=why):
            sl.preview(repo, home, dirs=[text], environ=ENV)
    with pytest.raises(sl.SkillLinkError, match="inside the Ascender clone"):
        sl.preview(inner, home, dirs=["~/git/ascender/skills"], environ=ENV)
    with pytest.raises(sl.SkillLinkError, match="inside the workspace"):
        sl.preview(repo, home, dirs=["~/work/skills"], environ={"ASCENDER_WORKSPACE": str(ws)})
    with pytest.raises(sl.SkillLinkError, match="inside the workspace"):
        sl.preview(repo, home, dirs=["~/work/skills"], workspace=ws, environ=ENV)
    # Both workspaces count when both are given.
    with pytest.raises(sl.SkillLinkError, match="inside the workspace ~/work$"):
        sl.preview(repo, home, dirs=["~/work/skills"], workspace=ws2,
                   environ={"ASCENDER_WORKSPACE": str(ws)})
    assert snapshot(tmp_path) == before


def test_a_remembered_dir_inside_another_clone_is_skipped(repo, home, tmp_path):
    other = make_clone(home / "git" / "ascender-wt" / "feature")
    cfg = home / ".config" / "ascender" / "skill-links.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"schema": "skill-links/1",
                               "folders": ["~/git/ascender-wt/feature/skills"]}),
                   encoding="utf-8")
    p = sl.preview(repo, home, environ=ENV)
    assert [f["folder"] for f in p["folders"]] == ["~/.agents/skills"]
    assert any("skipped now" in n and "another Ascender clone" in n for n in p["notes"])
    yes(repo, home)
    for n in NAMES:
        f = other / "skills" / n
        assert f.is_dir() and not f.is_symlink() and (f / "SKILL.md").is_file()


def test_an_empty_dir_is_planned_with_the_warning_and_remembered_on_yes(repo, home):
    d = home / ".madeup" / "skills"
    d.mkdir(parents=True)
    p = sl.preview(repo, home, dirs=["~/.madeup/skills"], environ=ENV)
    f = p["folders"][-1]
    assert f["folder"] == "~/.madeup/skills" and f["new"]
    assert f["warning"] == ("this folder holds no skills yet; is it really where your agent "
                            "reads them?")
    assert p["remember"] == ["~/.madeup/skills"] and p["todo"] == 7
    assert not (home / ".config").exists()
    res = sl.write(repo, home, digest=p["code"], who="Avery", quote=p["code"],
                   dirs=["~/.madeup/skills"], environ=ENV)
    assert res["remembered"] == ["~/.madeup/skills"]
    saved = json.loads((home / ".config/ascender/skill-links.json").read_text(encoding="utf-8"))
    assert saved == {"schema": "skill-links/1", "folders": ["~/.madeup/skills"]}
    assert link_of(d / "alpha") == str(repo / "skills" / "alpha")
    # A later run plans it with no --dir.
    (repo / "skills" / "epsilon").mkdir()
    (repo / "skills" / "epsilon" / "SKILL.md").write_text("x\n", encoding="utf-8")
    later = sl.preview(repo, home, environ=ENV)
    f = later["folders"][-1]
    assert f["folder"] == "~/.madeup/skills" and not f["new"] and "warning" not in f
    assert [e["name"] for e in f["entries"] if e["kind"] == "missing"] == ["epsilon"]


def test_a_dir_already_planned_is_not_remembered(repo, home):
    (home / ".agents" / "skills").mkdir(parents=True)
    p = sl.preview(repo, home, dirs=["~/.agents/skills"], environ=ENV)
    assert p["remember"] == [] and len(p["folders"]) == 1
    assert any("planned already" in n for n in p["notes"])


# --------------------------------------------------------------------------- #
# unlink
# --------------------------------------------------------------------------- #


def test_unlink_removes_only_links_into_this_clone(repo, home, tmp_path):
    (home / ".claude").mkdir()
    yes(repo, home)
    other = make_clone(tmp_path / "old" / "ascender", names=("zeta",))
    d = home / ".agents" / "skills"
    os.symlink(other / "skills" / "zeta", d / "zeta")
    (d / "mine").mkdir()
    p = sl.preview(repo, home, environ=ENV, mode="unlink")
    assert p["todo"] == 6
    res = sl.write(repo, home, digest=p["code"], who="Avery", quote=p["code"], environ=ENV,
                   mode="unlink")
    assert len(res["removed"]) == 6
    assert sorted(os.listdir(d)) == ["mine", "zeta"]
    assert os.listdir(home / ".claude" / "skills") == []
    assert (repo / "skills" / "alpha" / "SKILL.md").is_file()


# --------------------------------------------------------------------------- #
# Attended only
# --------------------------------------------------------------------------- #


def test_unattended_is_refused_even_for_the_preview(repo, home, tmp_path, capsys):
    before = snapshot(tmp_path)
    env = {unattended.ENV: "1"}
    with pytest.raises(unattended.Refused):
        sl.preview(repo, home, environ=env)
    with pytest.raises(unattended.Refused):
        sl.write(repo, home, digest="a" * 12, who="Avery", quote="a" * 12, environ=env)
    for argv in (["skills", "link"], ["skills", "unlink"],
                 ["skills", "link", "approve", "--digest", "a" * 12, "--who", "Avery",
                  "--quote", "a" * 12]):
        args = cli.build_parser().parse_args(argv)
        assert sl.run_with(args, repo=repo, home=home, environ=env,
                           stdin=Terminal("x")) == 2
        assert "REFUSED" in capsys.readouterr().out
    assert snapshot(tmp_path) == before


def test_the_old_flag_name_stops_it_also_when_called_directly(repo, home, tmp_path):
    before = snapshot(tmp_path)
    env = {unattended.OLD_NAME: ""}
    with pytest.raises(unattended.OldFlagName):
        sl.preview(repo, home, environ=env)
    with pytest.raises(unattended.OldFlagName):
        sl.write(repo, home, digest="a" * 12, who="Avery", quote="a" * 12, environ=env)
    assert snapshot(tmp_path) == before


# --------------------------------------------------------------------------- #
# The yes at a terminal, and in a session
# --------------------------------------------------------------------------- #


class NotATerminal:
    def isatty(self):
        return False

    def readline(self):
        raise AssertionError("it must not ask when its input is not a terminal")


class Terminal:
    def __init__(self, line):
        self.line = line
        self.asked = 0

    def isatty(self):
        return True

    def readline(self):
        self.asked += 1
        return self.line + "\n"


def test_the_terminal_prompt_takes_the_code(repo, home, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sl.getpass, "getuser", lambda: "Avery")
    ws = tmp_path / "ws"
    ws.mkdir()
    p = sl.preview(repo, home, environ=ENV)
    term = Terminal(p["code"])
    args = cli.build_parser().parse_args(["skills", "link", "--workspace", str(ws)])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=term) == 0
    out = capsys.readouterr().out
    assert term.asked == 1 and "Type the code to go on" in out
    assert link_of(home / ".agents" / "skills" / "alpha") == str(repo / "skills" / "alpha")
    # No --who: the login name is the owner's name.
    [ev] = ledger.read(ledger.workspace_events(ws))
    assert ev["who"] == "Avery" and ev["detail"]["quote"] == p["code"]
    # Nothing left to do: it does not ask again.
    term = Terminal(p["code"])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=term) == 0
    assert term.asked == 0


def test_a_wrong_code_at_the_terminal_writes_nothing(repo, home, tmp_path, monkeypatch,
                                                      capsys):
    monkeypatch.setattr(sl.getpass, "getuser", lambda: "Avery")
    before = snapshot(tmp_path)
    args = cli.build_parser().parse_args(["skills", "link"])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV,
                       stdin=Terminal("123456789abc")) == 1
    assert "nothing was written" in capsys.readouterr().out
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=Terminal("")) == 0
    assert snapshot(tmp_path) == before


def test_the_session_form_records_an_event_in_the_workspace(repo, home, tmp_path, capsys):
    ws = tmp_path / "ws"
    ws.mkdir()
    p = sl.preview(repo, home, environ=ENV)
    args = cli.build_parser().parse_args(
        ["skills", "link", "--workspace", str(ws), "approve", "--digest", p["code"], "--who",
         "Avery", "--quote", f"yes, go ahead {p['code']}"])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=NotATerminal()) == 0
    [ev] = ledger.read(ledger.workspace_events(ws))
    assert ev["kind"] == sl.LINKED and ev["who"] == "Avery" and ev["source"] == "chat"
    assert ev["detail"]["short_code"] == p["code"]
    assert ev["detail"]["quote"] == f"yes, go ahead {p['code']}"
    assert len(ev["detail"]["made"]) == 3
    assert "Linked 3." in capsys.readouterr().out


def test_unlink_in_a_session_records_an_event(repo, home, tmp_path):
    yes(repo, home)
    ws = tmp_path / "ws"
    ws.mkdir()
    p = sl.preview(repo, home, environ=ENV, mode="unlink")
    args = cli.build_parser().parse_args(
        ["skills", "unlink", "--workspace", str(ws), "approve", "--digest", p["code"], "--who",
         "Avery", "--quote", f"yes {p['code']}"])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=NotATerminal()) == 0
    [ev] = ledger.read(ledger.workspace_events(ws))
    assert ev["kind"] == sl.UNLINKED and ev["who"] == "Avery"
    assert len(ev["detail"]["removed"]) == 3
    assert os.listdir(home / ".agents" / "skills") == []


def test_the_json_plan_for_an_agent(repo, home, capsys):
    args = cli.build_parser().parse_args(["skills", "link", "--json"])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=Terminal("x")) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["todo"] == 3 and len(doc["code"]) == 12 and doc["mode"] == "link"


def test_the_old_yes_form_writes_nothing_and_names_the_new_one(repo, home, tmp_path,
                                                             capsys):
    """Issue #418 part 2c: the yes has its own first words, so an ask rule
    in the agent tool can match it and never the plan."""
    p = sl.preview(repo, home, environ=ENV)
    before = snapshot(tmp_path)
    for mode in ("link", "unlink"):
        args = cli.build_parser().parse_args(["skills", mode, "--write", "--digest",
                                              p["code"], "--who", "Avery", "--quote", "yes"])
        assert sl.run_with(args, repo=repo, home=home, environ=ENV,
                           stdin=NotATerminal()) == 2
        out = capsys.readouterr().out
        assert "nothing was written" in out and f"`ascender skills {mode} approve ...`" in out
    assert snapshot(tmp_path) == before


def test_write_needs_all_three_parts_of_the_yes(repo, home, capsys):
    args = cli.build_parser().parse_args(["skills", "link", "approve", "--digest", "a" * 12])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=NotATerminal()) == 2
    args = cli.build_parser().parse_args(["skills", "link", "--digest", "a" * 12])
    assert sl.run_with(args, repo=repo, home=home, environ=ENV, stdin=NotATerminal()) == 2


def test_not_an_ascender_clone_is_refused(home, tmp_path):
    notone = tmp_path / "notone"
    (notone / "skills" / "alpha").mkdir(parents=True)
    (notone / "skills" / "alpha" / "SKILL.md").write_text("x\n", encoding="utf-8")
    with pytest.raises(sl.SkillLinkError, match="not an Ascender clone"):
        sl.preview(notone, home, environ=ENV)
    assert sl.check(notone, home, environ=ENV)["done"] is False


def test_check_is_done_only_when_every_link_is_there(repo, home):
    (home / ".claude").mkdir()
    c = sl.check(repo, home, environ=ENV)
    assert not c["done"] and c["counts"]["missing"] == 6
    assert set(c["counts"]) >= {"missing", "broken", "other_clone", "stale_copy",
                                "lock_listed", "left_alone", "gone_skill", "folder_link"}
    yes(repo, home)
    c = sl.check(repo, home, environ=ENV)
    assert c["done"] and c["counts"]["fine"] == 6 and c["todo"] == 0


# --------------------------------------------------------------------------- #
# The parser
# --------------------------------------------------------------------------- #


def _sub(parser: argparse.ArgumentParser, name: str) -> argparse.ArgumentParser:
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction) and name in a.choices:
            return a.choices[name]
    raise AssertionError(name)


def test_the_parser_has_skills_link_and_unlink_with_their_flags():
    skills = _sub(cli.build_parser(), "skills")
    want = {"--workspace", "--json", "--write", "--digest", "--who", "--quote"}
    for name, extra in (("link", {"--dir"}), ("unlink", set())):
        flags = {o for a in _sub(skills, name)._actions for o in a.option_strings}
        assert want | extra <= flags, (name, flags)
    a = cli.build_parser().parse_args(["skills", "link", "--dir", "~/a/skills", "--dir",
                                       "~/b/skills", "approve", "--digest", "abc", "--who",
                                       "Avery", "--quote", "q"])
    assert a.dir == ["~/a/skills", "~/b/skills"] and a.func is sl.run
