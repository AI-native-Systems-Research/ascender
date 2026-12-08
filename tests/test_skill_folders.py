"""The table of agent skill folders (ascender/skill_folders.py) and the
helper that compares it with the npx installer's table
(scripts/compare_agent_folders.py), on a made-up sample file.
Nothing here reads the home folder, fetches anything or starts a process."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

from ascender import skill_folders

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "compare_agent_folders.py"


def _script():
    spec = importlib.util.spec_from_file_location("compare_agent_folders", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_each_row_says_all_it_should():
    assert skill_folders.ROWS
    ids = [r.id for r in skill_folders.ROWS]
    assert len(ids) == len(set(ids))
    for r in skill_folders.ROWS:
        assert r.agent and re.fullmatch(r"[a-z][a-z0-9-]*", r.id), r
        assert r.folder.startswith("~/") and r.folder.rstrip("/").endswith("/skills"), r
        assert r.in_use.startswith("~/") and r.in_use != "~/", r
        assert isinstance(r.reads_agents, bool), r
        assert r.source.startswith("https://"), r
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", r.checked), r


def test_the_rows_are_the_owners_five_and_no_cursor():
    assert [r.agent for r in skill_folders.ROWS] == [
        "Claude Code", "Codex", "Gemini CLI", "GitHub Copilot", "OpenCode"]
    assert not any("cursor" in r.id or "Cursor" in r.agent for r in skill_folders.ROWS)


def test_only_claude_code_needs_its_own_folder():
    """Every other agent reads ~/.agents/skills, which is always linked."""
    assert [r.id for r in skill_folders.ROWS if not r.reads_agents] == ["claude-code"]
    cc = skill_folders.by_id("claude-code")
    assert (cc.folder, cc.in_use) == ("~/.claude/skills", "~/.claude")
    assert skill_folders.by_id("codex").folder == skill_folders.AGENTS_FOLDER


def test_the_header_holds_the_credit_and_the_mit_notice():
    doc = skill_folders.__doc__
    assert "https://github.com/vercel-labs/skills" in doc
    assert f"commit {skill_folders.INSTALLER_COMMIT}" in doc
    assert "MIT License" in doc
    assert "Copyright (c) 2026 Vercel, Inc." in doc
    assert "Permission is hereby granted, free of charge" in doc
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in doc
    assert "<!-- supported-agents:start -->" in doc and "scripts/compare_agent_folders.py" in doc


def test_under_home_takes_only_tilde_folders(tmp_path):
    got = skill_folders.under_home("~/.claude/skills", tmp_path)
    assert got == tmp_path / ".claude" / "skills"
    with pytest.raises(ValueError):
        skill_folders.under_home("/etc/skills", tmp_path)


SAMPLE = """# Agents

A made-up copy, for the test.

| Agent | `--agent` | Project Path | Global Path |
|-------|-----------|--------------|-------------|
| Not In Table | `outside` | `.x/skills/` | `~/.x/skills/` |

<!-- supported-agents:start -->
| Agent | `--agent` | Project Path | Global Path |
|-------|-----------|--------------|-------------|
| Made Up | `made-up` | `.made/skills/` | `~/.made/skills/` |
| Claude Code | `claude-code` | `.claude/skills/` | `~/.claude/skills/` |
| Alpha Tool, Codex, Beta Tool | `alpha`, `codex`, `beta` | `.agents/skills/` | `~/.agents/skills/` |
| Gemini CLI | `gemini-cli` | `.agents/skills/` | `~/.gemini/skills/` |
| GitHub Copilot | `github-copilot` | `.agents/skills/` | `~/.copilot/skills/` |
| OpenCode | `opencode` | `.agents/skills/` | `~/.config/opencode/skills/` |
<!-- supported-agents:end -->
"""


def test_compare_finds_nothing_when_the_rows_agree():
    mod = _script()
    rows = mod.rows_of(SAMPLE)
    assert rows["codex"] == ("Codex", "~/.agents/skills/")
    assert "outside" not in rows                       # outside the markers
    assert mod.differences(SAMPLE) == []


def test_compare_finds_a_changed_row(tmp_path, capsys):
    mod = _script()
    changed = SAMPLE.replace("`~/.gemini/skills/`", "`~/.gemini/agent-skills/`")
    changed = changed.replace("| OpenCode | `opencode`", "| Open Code | `opencode`")
    changed = changed.replace("| GitHub Copilot | `github-copilot` | `.agents/skills/` | "
                              "`~/.copilot/skills/` |\n", "")
    found = mod.differences(changed)
    assert len(found) == 3, found
    assert any("gemini-cli" in f and "~/.gemini/agent-skills/" in f for f in found)
    assert any("opencode" in f and "Open Code" in f for f in found)
    assert any("github-copilot" in f and "not in" in f for f in found)
    sample = tmp_path / "agents.md"
    sample.write_text(changed, encoding="utf-8")
    assert mod.main([str(sample)]) == 1
    assert "gemini-cli" in capsys.readouterr().out


def test_compare_stops_without_the_markers(tmp_path):
    mod = _script()
    sample = tmp_path / "agents.md"
    sample.write_text("| Agent | `--agent` | a | b |\n", encoding="utf-8")
    assert mod.main([str(sample)]) == 2
    assert mod.main([str(tmp_path / "missing.md")]) == 2
    good = tmp_path / "good.md"
    good.write_text(SAMPLE, encoding="utf-8")
    assert mod.main([str(good)]) == 0


def test_compare_fetches_nothing():
    text = SCRIPT.read_text(encoding="utf-8")
    for word in ("urllib", "requests", "http.client", "socket", "subprocess"):
        assert word not in text
