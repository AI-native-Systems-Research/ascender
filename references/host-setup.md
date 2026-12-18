# Setting up the host for scheduled ticks

Ascender keeps its safety rules in its own commands. The host that starts
agent sessions adds two more guards (plan Phase 3, decisions A2 and A3).
They are host settings, so they look different for each agent product.
None of them makes a forged choice impossible: an agent runs as you. They
make one deliberate and visible.

## 1. The unattended flag

Start every scheduled session with `ASCENDER_UNATTENDED=1` in its
environment. With it set, `ascender` refuses every command that records the
owner's choice (merge, split, close, reopen, ask, and `ascender inbox
answer`, which may carry a go). The investigation runtime reads the same
flag (G2) and refuses approving from a chat quote and reconcile. Its
capture tool refuses too, unless the owner's standing rule is on and covers
capture, and the study lies inside the workspace (findings guide design,
owner 2026-11-25). `ascender standing-rule show` says what the rule
covers.

Do not set groundwork's old name for the flag (`INVESTIGATION_UNATTENDED`).
If it is in the environment at all, even empty, every Ascender and runtime
command stops with an error that says to use `ASCENDER_UNATTENDED`.

## 2. No agent writes inbox answers (every session)

Every session in the workspace, scheduled or not, must be blocked from
writing in `<workspace>/inbox/answers/`. Only the owner writes there, from
their own editor. Phase 4 reads those files, and from then on a scheduled
run may act on a launch go found there (A2), so this guard matters.

## 3. The block list (scheduled sessions)

What a scheduled session may do is listed in the `ascender-tick` skill
and by `ascender move-on`, and kept in code (`standing_rule.SESSION_STEPS`
in `ascender/standing_rule.py`). The block list covers what it must never
do, whatever the standing rule says.

A scheduled session must not run: the GitHub CLI (`gh`), Ascender's filing
step (`ascender case file`, which runs the GitHub CLI after the owner's go;
it refuses by itself when the unattended flag is set, decision Q4),
the investigation capture tool (`python -m ascender.investigation.capture_prom`;
but see "With the standing rule on" below), the runtime's `reconcile`, the
local page (`ascender ui`, which shows real names and records the owner's
choices; it refuses by itself when the unattended flag is set),
`ascender standing-rule on` and `off` (the owner's choice; both refuse by
themselves when the unattended flag is set), or `ascender standing-rule
set`. `set` is how an attended agent turns the rule on or off for the
owner, only on the owner's reply with its short code. It refuses by itself
when the unattended flag is set, and the scheduled sessions' folder blocks
it too ("The scheduled sessions' folder", at the end). The workspace's own
list does not block it, because the owner's sessions start there.

No agent session, scheduled or not, runs the owner's token script
(`scripts/refresh-prom-token.sh`). It saves the owner's own login token, so
only the owner runs it, from their own terminal.

It must not write in `<workspace>/guide/requests/` either. Only the owner's
page writes requests there. The session reads them and closes them through
its own command (`ascender move-on requests --close`), which never names
that folder in its command line.

## 4. The owner's notify command (optional)

The scheduled run's last step, `ascender move-on notify`, may run a command
the owner chose, to tell them a decision waits (findings guide design,
owner 2026-11-25, "Telling you"). It is set in the workspace's
`cluster.yaml`, for example `guide: {notify_command: ["notify-send",
"Ascender"]}`. Ascender ships none, and nothing runs unless the owner sets
one. When a decision starts waiting, it runs once, with no shell, with one
short line ("2 decisions wait on you: <titles>"), and is stopped after 30
seconds. Each run is recorded in `guide/notified.jsonl`, so the same
decision is not told twice. Nothing leaves the machine unless the command
sends it.

Ascender starts that command itself, so the host's block list below does
not see it. Ascender refuses it when it is a shell, kubectl, the GitHub CLI
or Ascender itself, or a program that runs another one from its arguments
(such as `env`, `nohup` or `sudo`), or when a later part names a shell,
kubectl or the GitHub CLI. The block list must not stop
`ascender move-on notify`: it approves nothing and records no choice.

A scheduled session should not edit `cluster.yaml`: its `guide:` section
holds the owner's cost limit and notify command. The `ascender-tick` skill
tells the session never to edit it. Since 2026-12-02 an agent may draft a
change (`ascender cluster change draft`: a proposed file beside it and a go
card), and the file changes only with the owner's go on that card
(`ascender cluster change approve`, or the card answered in chat, on the
page or in an answer file), which `ascender` refuses in any unattended
session; or by the owner's own hand. The example below does not block it;
adding a rule such as `"Edit(/cluster.yaml)"` to the scheduled sessions'
settings is a second guard we recommend, and it is the owner's choice.

## 5. Ascender writes the guard: `ascender bootstrap guard`

At setup, the agent writes the guard rules into the workspace for the
owner, after the owner's yes (setup step C in `docs/starter/setup.html`).
It comes right after the workspace folder is made, before `cluster.yaml`,
so the guard is in place before any command writes into the workspace.
The `ascender-bootstrap` skill runs it.

```
ascender bootstrap guard --host claude-code --workspace ~/ascender-workspaces/my-cluster
ascender bootstrap guard --host claude-code --workspace ~/ascender-workspaces/my-cluster --write --digest CODE --who NAME --quote "yes CODE"
```

- **The first command writes nothing.** It shows the rules in the host's
  own form, the file they go in, and a short code: the first 12
  characters of a sha256 over the host, the file as it is now, and the
  file as it would be.
- **`--write` is the owner's yes:** their name, and their words word for
  word, holding the code. If the file changed since the code was shown,
  the code no longer fits, and nothing is written.
- **It only adds rules.** It never removes a rule, or any other setting the
  file holds. It writes nothing when every rule is there. It does not write
  through a linked folder or file (a symlink); add the rules by hand there.
- **The rules are the example list below** (the standing rule off). The
  command always adds the capture rule. Dropping it later, once the
  standing rule covers capture, is the owner's choice ("With the standing
  rule on", below). While the rule covers capture, `ascender bootstrap
  status` does not ask for that line.
- **Refused** when the unattended flag is set, and for any name that is not
  a person's (such as "agent" or "tick"). Each write is recorded in the
  workspace's `events.jsonl` as a `bootstrap-guard-written` event.
- **`ascender bootstrap status`** then checks the file, and says what
  is missing.

Each host:

- **Claude Code** (`--host claude-code`):
  `<workspace>/.claude/settings.json`, under `permissions.deny`. Missing
  rules are added at the end of that list, and every other key stays. The
  file is written out again as JSON with a two-space indent, so its
  spacing may change, but nothing in it does. A file that writing back
  would change (a key there twice, a number too large) stops the command;
  add the rules to that one by hand.
- **Codex** (`--host codex`): `<workspace>/.codex/rules/ascender.rules`.
  Codex holds only part of the list (see below). The command writes that
  part and lists the rest, which is the owner's to set up.
- **Another host** (`--host other`): the command lists the rules in plain
  words, and the owner sets them up there.

For the rules Ascender can't write (Codex's rest, or every rule for
another host), the owner says when they are set up, with a second short
code:

```
ascender bootstrap guard --host codex --workspace ~/ascender-workspaces/my-cluster --owner-set-up --digest CODE --who NAME --quote "yes CODE"
```

Ascender can't check those rules. It records the owner's word as a
`bootstrap-guard-set-up` event, and `ascender bootstrap status` counts the
step done only then, and says Ascender can't check them.

### What Codex can hold

From Codex's own docs on rules (checked when the command was built):

- Codex keeps command rules in `.rules` files, written in Starlark, in the
  `rules/` folder of each config layer: `~/.codex/rules/` for the user,
  and `.codex/rules/` in a project. Not in `config.toml`. A rule looks like
  `prefix_rule(pattern = ["gh"], decision = "forbidden")`. Ascender writes
  its own file there, `ascender.rules`, and only adds to it.
- Codex reads a project's `.codex/` folder only once the owner trusts the
  project in Codex, and reads rules only when it starts. Restart Codex
  after the guard is written.
- A Codex rule matches only a command's **first words**, exactly. It does
  not cover the agent's own file edits. So of the list:
  - **Held whole:** `Bash(gh *)`.
  - **Held in part,** only for a command that starts with those words:
    `ascender case file`, `ascender ui`, `ascender standing-rule on` and
    `off`, and the capture tool run as
    `python -m ascender.investigation.capture_prom` (or `python3`). Not for
    `.venv/bin/ascender ...`, a path to the program, or a command inside
    a script Codex does not split (one with a redirect, a `$(...)`, a
    variable, a wildcard, or an `if` or `for`). Codex does split a plain
    script joined with `;`, `&&`, `||` or `|`, and checks each command.
    (Each of those `ascender` commands also refuses
    by itself when the unattended flag is set.)
  - **Not held at all:** the two file-edit rules (`inbox/answers/`,
    `guide/requests/`) and the four that match words anywhere in a
    command (`*inbox/answers*`, `*reconcile*`, `*guide/requests*`,
    `*refresh-prom-token*`).
- What Codex can't hold is the owner's to cover: Codex's sandbox (it keeps
  writes inside the folders the owner lists; `docs/getting-started.md`,
  section 3, Option B), or their own setup.
- One rules file Codex can't read may stop all of its rules. So Ascender
  reads every file in `.codex/rules/` strictly: only plain
  `prefix_rule(...)` lines count. When it can't be sure Codex reads a file,
  the command stops and names that file. Codex can check a file itself:
  `codex execpolicy check --rules FILE -- ascender ui`.

## 6. The skill links, and where a session starts

`ascender skills link` puts a link (a "symlink": a small file that points
at a folder somewhere else) to each Ascender skill in the agents' user
skills folders:

- `~/.agents/skills/`, always. It is made if it is missing.
- `~/.claude/skills/`, only when `~/.claude` is there (Claude Code is in
  use). Then it is made if it is missing.
- Any folder the owner approved with `ascender skills link --dir <folder>`,
  remembered in `~/.config/ascender/skill-links.json`.

Each link points into the owner's clone. The command writes only on the
owner's yes with its short code, and refuses in an unattended session.

With a link in a user skills folder, the agent sees the skills in
**every** folder it starts in, not only in the workspace. The guard rules
are different. They live only in the workspace's own settings (section 5).
A session started in another folder does not read them. So start the
owner's sessions in the workspace. Start scheduled sessions in the
scheduled runs' folder, which has the same rules (`docs/getting-started.md`,
section 3). A skill that can be called anywhere does not bring the guard
with it.

## Example: an agent host with project permission rules

For a host that reads permission rules from a project settings file in the
folder the session starts in, such as `.claude/settings.json` in the
workspace:

```json
{
  "permissions": {
    "deny": [
      "Edit(/inbox/answers/**)",
      "Bash(*inbox/answers*)",
      "Bash(gh *)",
      "Bash(*ascender case file*)",
      "Bash(*capture_prom*)",
      "Bash(*reconcile*)",
      "Bash(*ascender ui*)",
      "Edit(/guide/requests/**)",
      "Bash(*guide/requests*)",
      "Bash(*ascender standing-rule on*)",
      "Bash(*ascender standing-rule off*)",
      "Bash(*refresh-prom-token*)"
    ]
  }
}
```

This block is for the standing rule off, the default. Keep it as it is
until the owner turns the rule on. `ascender bootstrap guard --host
claude-code` writes it into the workspace, on the owner's yes (section 5).

Caveats, from that host's documentation:

- `/inbox/answers/**` and `/guide/requests/**` are relative to the folder
  holding the settings file.
  An `Edit` rule covers every built-in tool that writes files.
- Text rules on shell commands can be got round (a script that opens the
  file itself, `sh -c '...'`). For a hard guarantee, run scheduled sessions
  in the host's sandbox.
- A session started in another folder (for example this repo) does not
  read the workspace's file. Put the same rules in that folder's settings,
  or in the user's own settings, to cover it too.
- `Bash(*reconcile*)` also blocks any command with that word in it.
- `Bash(*ascender ui*)` keeps a scheduled session from starting its own copy
  of the page and learning its token. `ascender ui` also refuses by
  itself when the unattended flag is set.
- The page's helper bot runs the owner's own agent command
  (`guide.helper_command` in `cluster.yaml`, set only on the owner's go)
  once per question, with `ASCENDER_UNATTENDED=1`. So every command that
  records the owner's choice refuses there, and it only reads
  (`skills/ascender-helper/SKILL.md`). It runs in `guide.helper_folder`,
  with that folder's guards: point it at the scheduled run's folder, so
  this same list holds for it.
- These rules apply to every session that reads the file. If the owner
  files issues from an attended session in the same folder, keep the `gh`
  and `ascender case file` rules in the scheduled sessions' settings only.
  The owner starts `ascender ui` from their own terminal, not through an
  agent, so that rule does not get in their way.
- `Bash(*guide/requests*)` also blocks reading that folder from the shell.
  The session lists requests with `ascender move-on requests` instead.
- `Bash(*refresh-prom-token*)` blocks any shell command that names the
  owner's token script, also reading it with `cat`. The owner runs it from
  their own terminal, not through an agent, so it does not get in their way.

## With the standing rule on

With the standing rule on and covering capture (`ascender standing-rule
show` lists it), the scheduled sessions' list matches what they may now do
(findings guide design, owner 2026-11-25: the host block list "matches the
new list of what a scheduled session may do"). It is the list above with
`"Bash(*capture_prom*)"` dropped, and every other line kept:

```json
{
  "permissions": {
    "deny": [
      "Edit(/inbox/answers/**)",
      "Bash(*inbox/answers*)",
      "Bash(gh *)",
      "Bash(*ascender case file*)",
      "Bash(*reconcile*)",
      "Bash(*ascender ui*)",
      "Edit(/guide/requests/**)",
      "Bash(*guide/requests*)",
      "Bash(*ascender standing-rule on*)",
      "Bash(*ascender standing-rule off*)",
      "Bash(*refresh-prom-token*)"
    ]
  }
}
```

Switch to it yourself, after you turn the rule on; switch back if you turn
it off. The capture tool still refuses by itself unless the rule covers
capture and the study lies inside the workspace, so a scheduled session
can capture read-only telemetry for a study, as the design allows. You may
keep the capture line anyway, as a second guard; the session then only
cites data already in the workspace's snapshots. That choice is yours.
No other line changes with the rule: filing, reconcile, the page, the
inbox answers, the page's requests, the bare `ascender standing-rule on`
and `off` and the owner's token script stay blocked.

## The scheduled sessions' folder

Scheduled sessions start in a folder of their own
(`docs/getting-started.md`, section 3), not in the workspace. Its settings
hold the list above, with the workspace's full path in the two file-edit
rules, and this line for scheduled sessions only:

```
"Bash(*ascender standing-rule set*)"
```

`ascender standing-rule set` is how an attended agent turns the standing
rule on or off for the owner, on the owner's reply with its short code
(owner, 2026-12-17). A scheduled session never may: the command refuses
when the unattended flag is set, and this line is a second lock. For
Codex, the folder's own rules file holds it as
`prefix_rule(pattern=["ascender", "standing-rule", "set"],
decision="forbidden")` (in part, like the others). `ascender bootstrap
guard` writes only the workspace's list; the owner writes this folder's
settings, from `docs/getting-started.md`. The list is `SCHEDULED` in
`ascender/bootstrap/guard.py`, and a test keeps the docs in step with it.
