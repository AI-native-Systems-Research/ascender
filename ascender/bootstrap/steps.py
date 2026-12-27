"""The setup steps, in the order they are done. The one list: the
`ascender-bootstrap` skill, `ascender bootstrap status` and the checklist
in docs/starter/setup.html follow it, so they cannot drift apart.

Two things to know about the order:

- **Guard first.** The guard (phase C) comes right after the workspace
  folder is made, before cluster.yaml, so it is in place before any
  command writes into the workspace. Its phase letter stays C, so phase B
  comes in two parts on the setup page: the folder, then the guard (C),
  then cluster.yaml and the logins.
- **A pool is watched only at the end.** ascender/pool_state.py watches a
  pool (runs its detectors) only when its fit, its baselines file and its
  cost model are all there. So each is a step of its own in phase E, and
  setup is done only when every pool is watched.
- **Each step lists what it needs.** Other steps, and for the files step
  "a finished day" (`FINISHED_DAY`): Prometheus must fully hold a whole
  UTC day before recording can start. A step whose needs are all met is
  ready even when an earlier step is not done, so setup never waits on a
  step it does not need: on a new cluster, goals and baselines need only
  cluster.yaml, and are done on day one while the files step waits for
  the first finished day. A need is met only when that step's own needs
  are met too, so the guard stays first for every step after it.
- **The skills step does not hold up the rest.** It comes right after
  install, and the workspace step needs install, not skills: a skill
  still works when the owner follows its path in chat, so no later step
  waits on the links. Setup is done only when they are there, though.
  If the owner says no, the skill does not ask again that session; it
  goes on to the other steps, and this step stays not done.
  After a `git pull` that adds or removes a skill, it is `next` again.
- **Starting from today's data so far.** On a fresh cluster the owner may
  choose not to wait for the first finished day: `ascender record so-far`
  records today up to now, apart from the days of record. The fit and cost
  steps (`SO_FAR_OK`) then count that capture as their stored day, and are
  done with `ascender rules onboard|cost-draft --so-far`. The files and
  snapshot steps still wait for the first finished day.
- **No separate clones step.** The llm-d and vLLM clones are named in
  repos.yaml, which is written in step D files, so they are checked there.
  Before repos.yaml exists there is nothing to check them against.

A step's `name` is what the skill and `--json` use, and each setup step
on the setup page and in its checklist carries it as `data-step`
(tests/test_starter_docs.py checks that they match). Changing a name, or
the order, changes the skill and the setup page too.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    name: str       # used by the skill and in --json
    phase: str      # the letter in setup.html: A to E
    title: str      # short, for people
    who: str        # who does it, in plain words
    what: str       # done when, in plain words
    how: str        # what to run or do next; <repo> is the Ascender clone
    #: what must be met first: other steps' names, or FINISHED_DAY
    needs: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return f"{self.phase} {self.title}"


#: The need for a whole UTC day that Prometheus fully holds.
FINISHED_DAY = "a finished day"

STEPS: tuple[Step, ...] = (
    Step("tools", "A", "tools", "you",
         "Python 3.11 or newer and git are on this machine (kubectl is optional)",
         "install what is missing; `python -m ascender.investigation.doctor` lists the "
         "optional tools",
         needs=()),
    Step("install", "A", "install", "agent",
         "the clone's .venv runs Ascender, and the kubernetes package is not in it",
         "in your Ascender clone (<repo>): `python3 -m venv .venv`, then "
         "`.venv/bin/pip install -e '.[test]'`",
         needs=("tools",)),
    Step("skills", "A", "skills", "agent shows the links, you approve",
         "every Ascender skill is linked from the clone into each skills folder this "
         "machine's agents read (~/.agents/skills always, ~/.claude/skills when ~/.claude "
         "is there)",
         "`ascender skills link` (it shows the links and a short code), then `ascender "
         "skills link approve` with the same options, --digest, --who and --quote after your "
         "yes",
         needs=("install",)),
    Step("workspace", "B", "workspace", "you give the path, the agent makes the folder",
         "the private workspace folder exists",
         "pick a private folder (never pushed); make it, and pass it as --workspace",
         needs=("install",)),
    Step("guard", "C", "guard", "agent writes, you approve",
         "the agent host holds every guard rule: the ones Ascender writes in its guard "
         "file, and the ones it can't, set up by you",
         "`ascender bootstrap guard --host claude-code|codex|other` (it shows the rules "
         "and a short code), then the same with --write, --digest, --who and --quote after "
         "your yes",
         needs=("workspace",)),
    Step("cluster-yaml", "B", "cluster.yaml", "agent drafts, you pick and approve",
         "cluster.yaml exists and loads",
         "follow <repo>/skills/ascender-cluster-setup/SKILL.md",
         needs=("guard",)),
    Step("logins", "B", "logins", "you",
         "the token file is there and only you can read it, kubectl knows the context "
         "cluster.yaml names, and no write credential is set",
         "make the token file yourself (`chmod 600` it), log kubectl in read-only, unset "
         "any write credential",
         needs=("cluster-yaml",)),
    Step("probe", "D", "probe", "agent, after your yes",
         "a probe found how far back Prometheus keeps data",
         "`ascender record probe`, then `ascender record probe --confirm` after your yes",
         needs=("logins",)),
    Step("files", "D", "files", "agent drafts, you approve",
         "recording.yaml, repos.yaml and collect.yaml exist and load, and each clone "
         "repos.yaml names is a git folder",
         "`ascender bootstrap files draft --by WHO --clone REPO=PATH ...`, then "
         "`ascender bootstrap files approve` after your yes",
         needs=("probe", FINISHED_DAY)),
    Step("snapshot", "D", "snapshot", "agent, after your yes",
         "at least one stored day is complete",
         "`ascender snapshot`, then `ascender snapshot --confirm` after your yes",
         needs=("files",)),
    Step("pools", "D", "pools", "agent checks, a change needs your go",
         "the pools the EPPs report match cluster.yaml's pools and active EPPs",
         "`ascender rules pools`; on a mismatch, `ascender cluster change draft`",
         needs=("snapshot",)),
    Step("fit", "E", "fit", "agent fits, you approve each pool",
         "each pool in cluster.yaml has its fit in rules/fitted.yaml",
         "`ascender rules onboard --pool P`, then `ascender rules adopt --pool P --draft "
         "FOLDER` (it shows the change and a short code), then `ascender rules adopt "
         "approve` with the same options, --digest, --who and --quote after your yes",
         needs=("snapshot",)),
    Step("baselines", "E", "baselines", "agent writes, you approve",
         "each pool has its baselines file; a new pool's says it has none yet",
         "`ascender bootstrap baselines` (it shows the files and a short code), then "
         "`ascender bootstrap baselines approve` with --digest, --who and --quote after "
         "your yes",
         needs=("cluster-yaml",)),
    Step("goals", "E", "goals", "agent asks, you answer and approve",
         "objective.yaml has every pool's goals, passes `ascender objective check`, and "
         "is confirmed",
         "`ascender objective questions`, `draft`, `check`, then `ascender objective "
         "confirm` (it reads the goals back and gives a short code), then the same with "
         "--digest, --who and --quote after your yes",
         needs=("cluster-yaml",)),
    Step("cost", "E", "cost model", "agent drafts, you give the values and approve",
         "each pool has its cost model in cost-models/<pool>.yaml",
         "`ascender rules cost-draft --pool P`, then `ascender bootstrap cost --pool P --set "
         "KEY=VALUE ...` with your values (it shows the file and a short code), then "
         "`ascender bootstrap cost approve` with the same options, --digest, --who and "
         "--quote after your yes",
         needs=("snapshot",)),
)

NAMES: tuple[str, ...] = tuple(s.name for s in STEPS)
#: Steps whose need for a stored day (`snapshot`) a so-far capture also
#: meets, when the owner chose to start from today's data so far
#: (`ascender record so-far`, then `--so-far`; owner, 2026-12-09).
SO_FAR_OK = ("fit", "cost")
#: What those steps need in place of the stored day then: the capture reads
#: Prometheus, so the logins (and through them the guard) come first.
SO_FAR_NEEDS = "logins"
#: What comes after setup (phase F, not part of it).
AFTER = "the first tick: follow <repo>/skills/ascender-tick/SKILL.md"


def check_needs() -> None:
    """Each need names an earlier step, or FINISHED_DAY. Run on import, so
    a wrong name or a loop cannot ship."""
    seen: set[str] = set()
    for s in STEPS:
        for n in s.needs:
            if n != FINISHED_DAY and n not in seen:
                raise ValueError(f"step {s.name} needs {n!r}, which is not an earlier step")
        seen.add(s.name)


check_needs()


def step(name: str) -> Step:
    for s in STEPS:
        if s.name == name:
            return s
    raise KeyError(name)
