"""Where each agent reads the user's skills: the table `ascender skills link`
uses.

Agent skill folders: the rows come from the "Supported agents" table in
docs/agents.md of the open `skills` installer
(https://github.com/vercel-labs/skills, at commit fe7ff9a, checked
2026-12-08), MIT License, Copyright (c) 2026 Vercel, Inc. Each row is
checked against the agent's own docs (the `source` field).

The folder names are facts, not a portion of the installer's code. Still,
to remove any doubt, here is its license notice in full:

    MIT License

    Copyright (c) 2026 Vercel, Inc.

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

What each row says:

- `agent`: the agent's name.
- `id`: the installer's `--agent` name for it.
- `folder`: its user skills folder, in "~/..." form.
- `in_use`: the folder whose presence means the agent is in use on this
  machine (its own settings folder), in "~/..." form.
- `reads_agents`: True when the agent's own docs say it also reads
  `~/.agents/skills`.
- `source`: the agent's own docs page that says so.
- `checked`: the day the row was checked.

How `ascender skills link` uses it: `~/.agents/skills` is always linked.
A row whose agent does not read `~/.agents/skills` gets links in its own
folder, but only when its `in_use` folder exists (owner, 2026-12-08: no
`~/.claude` folder is made for someone who does not use Claude Code).
Today that is only Claude Code. The other rows add no links. They tell the
bootstrap skill not to ask those agents where they read skills, and they
are where a new row goes.

Cursor is left out: its own skills docs could not be read on 2026-12-08.

Refresh, by hand, when a new agent is added or an agent moves its folder:

1. Open docs/agents.md at the installer's main branch. Read the rows
   between `<!-- supported-agents:start -->` and
   `<!-- supported-agents:end -->` for the agents in the table. Save a copy
   and run `scripts/compare_agent_folders.py <the copy>`: it prints the
   rows that differ. It fetches nothing.
2. Check each row against the agent's own docs (the `source` field). The
   agent's own docs win where they differ.
3. Update the rows, the commit and the date above. Commit as usual.

This module is stdlib only and reads nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: The installer's docs/agents.md: where the rows come from.
INSTALLER = "https://github.com/vercel-labs/skills"
INSTALLER_COMMIT = "fe7ff9a"
CHECKED = "2026-12-08"

#: The folder most agents read. Always linked, and made if missing.
AGENTS_FOLDER = "~/.agents/skills"


@dataclass(frozen=True)
class Row:
    agent: str
    id: str
    folder: str
    in_use: str
    reads_agents: bool
    source: str
    checked: str


ROWS: tuple[Row, ...] = (
    Row("Claude Code", "claude-code", "~/.claude/skills", "~/.claude", False,
        "https://code.claude.com/docs/en/skills", CHECKED),
    Row("Codex", "codex", "~/.agents/skills", "~/.codex", True,
        "https://learn.chatgpt.com/docs/build-skills", CHECKED),
    Row("Gemini CLI", "gemini-cli", "~/.gemini/skills", "~/.gemini", True,
        "https://geminicli.com/docs/cli/skills/", CHECKED),
    Row("GitHub Copilot", "github-copilot", "~/.copilot/skills", "~/.copilot", True,
        "https://docs.github.com/en/copilot/concepts/agents/about-agent-skills", CHECKED),
    Row("OpenCode", "opencode", "~/.config/opencode/skills", "~/.config/opencode", True,
        "https://opencode.ai/docs/skills", CHECKED),
)


def under_home(folder: str, home: Path) -> Path:
    """A "~/..." folder of the table, under the given home folder."""
    if folder == "~":
        return Path(home)
    if not folder.startswith("~/"):
        raise ValueError(f"{folder} is not a folder under ~/")
    return Path(home) / folder[2:]


def by_id(agent_id: str) -> Row:
    for r in ROWS:
        if r.id == agent_id:
            return r
    raise KeyError(agent_id)
