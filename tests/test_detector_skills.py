"""Each detector's SKILL.md follows the open Agent Skills spec
(agentskills.io/specification).

The spec says a skill's `name` must equal its folder's name, and may hold
only a-z, 0-9 and single hyphens. A Python package folder cannot hold a
hyphen (detectors/rule_pack), so the skills do not sit in the package
folders. They sit in skills/<name>/, beside the other skills of this repo,
and point at the tool in the same clone. The tool's rules stay in its
AGENT.md, next to its code. Each command runs with the clone's own Python,
`<repo>/.venv/bin/python`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
DETECTORS = ROOT / "detectors"

#: skill name -> the tool package it runs
TOOL_SKILLS = {"llm-d-rule-pack": "rule_pack",
               "llm-d-peer-group": "peer_group",
               "llm-d-headroom": "headroom"}
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
ALLOWED_KEYS = {"name", "description", "license", "compatibility",
                "metadata", "allowed-tools"}

pytestmark = pytest.mark.parametrize("skill", sorted(TOOL_SKILLS))


def _skill_md(skill: str) -> Path:
    return SKILLS / skill / "SKILL.md"


def _split(skill: str):
    text = _skill_md(skill).read_text(encoding="utf-8")
    assert text.startswith("---\n"), "SKILL.md must open with YAML frontmatter"
    _, front, body = text.split("---", 2)
    return yaml.safe_load(front), body


def test_frontmatter_has_only_spec_fields(skill):
    meta, _ = _split(skill)
    assert set(meta) <= ALLOWED_KEYS, set(meta) - ALLOWED_KEYS


def test_name_follows_the_spec_and_equals_the_folder(skill):
    """Exactly the folder's name, as the spec says. No rewriting."""
    meta, _ = _split(skill)
    name = meta["name"]
    assert isinstance(name, str) and 1 <= len(name) <= 64
    assert NAME_RE.match(name), name  # lowercase, digits, single hyphens
    assert name == _skill_md(skill).parent.name


def test_description_is_within_limits_and_states_the_constraints(skill):
    meta, _ = _split(skill)
    d = meta["description"]
    assert isinstance(d, str) and 1 <= len(d.strip()) <= 1024
    low = d.lower()
    assert "use when" in low  # says when to use it, not only what it does
    assert "read-only" in low
    assert "never sends inference traffic" in low
    assert "does not schedule itself" in low


def test_optional_fields_have_the_right_shape(skill):
    meta, _ = _split(skill)
    if "compatibility" in meta:
        assert 1 <= len(meta["compatibility"]) <= 500
    if "metadata" in meta:
        assert all(isinstance(k, str) and isinstance(v, str)
                   for k, v in meta["metadata"].items())
    if "allowed-tools" in meta:
        # The spec says a space-separated string, not a YAML list.
        assert isinstance(meta["allowed-tools"], str)


def test_body_is_short_and_points_at_agent_md(skill):
    _, body = _split(skill)
    assert len(body.splitlines()) < 500
    assert f"](../../detectors/{TOOL_SKILLS[skill]}/AGENT.md)" in body
    # Said plainly too: some tools read a link's ".." from the link's path.
    assert f"read `<repo>/detectors/{TOOL_SKILLS[skill]}/AGENT.md`" in body
    assert "Do not restate or summarise its rules here" in body


def test_every_link_and_command_resolves(skill):
    """Links are relative to the skill's folder and stay inside the
    checkout. Commands run from `<repo>` with the clone's own Python and
    start this skill's tool as a package."""
    _, body = _split(skill)
    folder = _skill_md(skill).parent
    links = [l for l in re.findall(r"\]\(([^)#]+)\)", body) if "://" not in l]
    assert links, "the body links to nothing"
    for link in links:
        target = (folder / link).resolve()
        assert target.exists(), link
        assert target.is_relative_to(ROOT), link
    modules = re.findall(r"<repo>/\.venv/bin/python -m (detectors\.\w+)", body)
    assert modules, "the body shows no command"
    # No other Python: a system one with a Kubernetes package makes the
    # tool refuse to start.
    assert not re.findall(r"(?<!<repo>/\.venv/bin/)\bpython3? -[mc] ", body), \
        "a command uses a Python other than the clone's .venv"
    assert "pip install" not in body, "the .venv already has what the tool needs"
    assert set(modules) == {f"detectors.{TOOL_SKILLS[skill]}"}, set(modules)
    for module in modules:
        assert (ROOT.joinpath(*module.split(".")) / "__main__.py").is_file(), module
    assert not re.findall(r"python3? (?!-m )\S+\.py", body), "a command runs a file, not -m"


def test_no_absolute_or_host_specific_paths(skill):
    text = _skill_md(skill).read_text(encoding="utf-8")
    for bad in ("/opt/", "/Users/", "/home/", "~/.claude", ".claude/"):
        assert bad not in text, bad
    # "../" only inside a link to the tool's folder, or in the find-the-clone
    # line (which starts from the skill's own folder), never in a command.
    for line in text.splitlines():
        if "../" in line:
            assert (re.search(r"\]\(\.\./\.\./detectors/", line)
                    or "`cd -P <this skill's folder>/../.. && pwd`" in line), line


def test_names_no_host_product(skill):
    """Any skills host must be able to use it, so it names none."""
    low = _skill_md(skill).read_text(encoding="utf-8").lower()
    for word in ("claude", "anthropic", "openai", "codex", "cursor",
                 "copilot", "gemini", "langchain"):
        assert word not in low, word


def test_does_not_copy_agent_md_text(skill):
    """Two copies of the rules drift. Spot-check that no long line of
    AGENT.md was pasted into SKILL.md."""
    agent_md = DETECTORS / TOOL_SKILLS[skill] / "AGENT.md"
    agent = {l.strip() for l in agent_md.read_text(encoding="utf-8").splitlines()
             if len(l.strip()) > 60}
    skill_lines = _skill_md(skill).read_text(encoding="utf-8").splitlines()
    # Command lines may match; commands are not rules.
    copied = [l for l in skill_lines if l.strip() in agent
              and "python3 " not in l and "/bin/python " not in l]
    assert not copied, copied


def test_no_skill_file_is_left_in_the_tool_folder(skill):
    """One copy only: the old SKILL.md beside the package code is gone."""
    assert not (DETECTORS / TOOL_SKILLS[skill] / "SKILL.md").exists()
