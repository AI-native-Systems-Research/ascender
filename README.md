# Ascender

Ascender watches the inference pools of an [llm-d](https://github.com/llm-d/llm-d)
cluster and looks into what it finds.

Once a day it reads each pool's metrics and config (read-only), and flags
what looks slow, odd or wasteful. It groups the flags into findings, one
suspected cause each, and works each finding through to an answer you can
use: a hand-off for your operators, a drafted issue for llm-d, or
"nothing to do".

Ascender is a set of agent skills wrapped around a Python command line
tool, `ascender`. The skills are plain `SKILL.md` files that any coding
agent can follow. The agent does the judgment, such as grouping flags and
writing answers. The CLI does the exact work and enforces the rules. Your
agent runs it on a schedule. You step in only for a costly step or a
question only you can answer.

- **It only reads your cluster.** Nothing in Ascender writes to it.
- **Your data stays private.** Everything about your cluster lives in a
  workspace folder on your machine, never in this repo.
- **Costly steps wait for your go**, unless you choose to let small ones
  run on their own.

## Get started

You need Python 3.11 or newer, a coding agent (such as Claude Code or
Codex), read-only access to your cluster's Prometheus or Thanos, and
read-only `kubectl` access.

```
git clone https://github.com/AI-native-Systems-Research/ascender ~/git/ascender
cd ~/git/ascender
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/ascender skills link
```

`ascender skills link` shows the links it will make, from your agents'
skills folders to the skills in this clone, and a short code. Type the
code to go on.

Then start setup. In Claude Code, type `/ascender-bootstrap`. In Codex,
type `$ascender-bootstrap`. In any other agent, ask it to "follow
`~/git/ascender/skills/ascender-bootstrap/SKILL.md`". It walks you through
setup one step at a time and waits for your yes before it writes any of
your files.

The full guide is [docs/getting-started.md](docs/getting-started.md):
setup, scheduling the daily run, and what you do day to day.

## How it works

![Ascender architecture](docs/architecture.svg)

Each day the agent runs `ascender tick`: it saves the day's data, runs
the checks and turns what they see into flags. The same session then
groups the flags into findings and moves each finding on. You see the
result with `ascender map` in a terminal, `ascender ui` in your browser,
or by asking your agent to "walk me through my findings".

More in [docs/architecture.md](docs/architecture.md).

## Docs

| Doc | For |
| --- | --- |
| [docs/getting-started.md](docs/getting-started.md) | Setting up and running Ascender |
| [docs/architecture.md](docs/architecture.md) | How the parts fit together |
| [docs/reference.md](docs/reference.md) | How each part works, in detail |
| `docs/starter/index.html` | An illustrated tour (open it in a browser) |
| [references/host-setup.md](references/host-setup.md) | Guarding your agent host |

## Tests

```
.venv/bin/python -m pytest -q tests/test_starter_docs.py
```

Name the test files for the code you changed. The full suite
(`.venv/bin/python -m pytest -q`) takes about half an hour.

## License

Apache 2.0. See [LICENSE](LICENSE).
