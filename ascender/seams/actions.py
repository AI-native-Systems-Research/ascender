"""Actions out: how a verdict leaves the loop (design, "Verdicts and actions"
and "Making Hive and Crux optional"; plan Phase 6).

Each verdict level goes to its audience (stages.LEVELS), by one route:

    handoff    deployment-config, infrastructure, workload-policy,
               docs-usability: a short write-up for the operators (the
               change, the evidence, the predicted gain, the side effects to
               watch). The owner passes it on, then says when it shipped.
    issue      project-bug: an issue for the llm-d developers
    question   project-feature, project-architecture, project-direction: a
               question with evidence (with one cluster these are raised as
               questions, not as requests), filed the same way as an issue
    -          nothing-to-do (the ledger) and cant-tell (the owner): the case
               closed at Verdict

A pull request is not a route: opening one needs a branch pushed to the
code host, and Ascender never pushes. A project bug with a fix in hand
is filed as an issue that shows the fix.

Local version: the write-up and the draft are files in the case folder
(`cases/<id>/action/`), the hand-off's question to the owner is an inbox
item, and filing runs the GitHub CLI through ascender.github only, after
the owner's `issue` go. Before filing, the local case records and then
GitHub are searched for the draft's hidden fingerprint marker, so the same
thing is never filed twice. A Hive version would post through Hive's
write proxy and hold the go as a run checkpoint instead.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Protocol

from ascender import github, inbox
from ascender.cases import store

ROUTES = {
    "deployment-config": "handoff", "infrastructure": "handoff",
    "workload-policy": "handoff", "docs-usability": "handoff",
    "project-bug": "issue",
    "project-feature": "question", "project-architecture": "question",
    "project-direction": "question",
    "nothing-to-do": None, "cant-tell": None,
}
#: Routes that file on GitHub, after the owner's issue go.
FILED = ("issue", "question")
HANDOFF_CHOICES = [
    {"choice": "shipped", "means": "the change is live: give the day it shipped as "
                                   "`value: YYYY-MM-DD`; Ascender checks it about a week later"},
    {"choice": "approved", "means": "I passed it to the operators; it has not shipped yet"},
    {"choice": "rejected", "means": "we will not make this change; say why in `note:`"}]
SHIPPED_CHOICES = [HANDOFF_CHOICES[0], HANDOFF_CHOICES[2]]


class ActionsOut(Protocol):
    def hand_off(self, case: Mapping[str, Any], write_up: Path, *, day: str, by: str,
                 approved: bool = False) -> Path: ...
    def find_filed(self, repo: str, fingerprint: str, *, case_id: str
                   ) -> list[dict[str, Any]]: ...
    def file_issue(self, repo: str, title: str, body_file: Path) -> dict[str, Any]: ...
    def commands(self, repo: str, fingerprint: str, title: str, body_file: Path
                 ) -> list[list[str]]: ...


class LocalActions:
    def __init__(self, workspace: Path, environ: Optional[Mapping[str, str]] = None) -> None:
        self.workspace = Path(workspace)
        self.environ = environ

    def hand_off(self, case, write_up, *, day, by, approved=False):
        """The inbox item that asks the owner about the hand-off. Safe to run
        twice: the same write-up gives the same item."""
        rel = Path(write_up).relative_to(self.workspace)
        digest = store_digest(Path(write_up))
        if approved:
            title = "Has the change shipped?"
            body = (f"You passed the operator write-up `{rel}` on. When the change is live, "
                    "answer `shipped` with the day it shipped, so the follow-up can check it "
                    "about a week later. If it will not be made, answer `rejected`.")
            choices, key = SHIPPED_CHOICES, [case["case_id"], "shipped?", digest]
        else:
            title = "A change for the operators"
            body = (f"This finding ends in a change for the operators. The write-up is "
                    f"`{rel}`: the change, the evidence, the predicted gain and the side "
                    "effects to watch. Read it, pass it on, and say what came of it.")
            choices, key = HANDOFF_CHOICES, [case["case_id"], "handoff", digest]
        path, _ = inbox.write_item(
            self.workspace, day=day, kind="handoff", key=key, title=title, body=body,
            choices=choices, cluster_id=case["cluster_id"], pool_id=case["pool_id"],
            case_id=case["case_id"], refs=[str(rel)], created_by=f"ascender case ({by})")
        return path

    def find_filed(self, repo, fingerprint, *, case_id):
        """Filed before? The local case records first (no program starts),
        then GitHub, by the hidden marker."""
        local = []
        for c in store.LocalWorkQueue(self.workspace).all():
            f = (c.get("action") or {}).get("filed")
            if f and f.get("fingerprint") == fingerprint and f.get("repo") == repo:
                local.append({"number": f.get("number"), "url": f.get("url"),
                              "title": f.get("title"), "case_id": c["case_id"],
                              "where": "case record"})
        if local:
            return local
        return [dict(x, where="github") for x in
                github.find_marked(repo, fingerprint, environ=self.environ)]

    def file_issue(self, repo, title, body_file):
        return github.create(repo, title, Path(body_file), environ=self.environ)

    def commands(self, repo, fingerprint, title, body_file):
        return [[github.PROGRAM, *github.search_args(repo, fingerprint)],
                [github.PROGRAM, *github.create_args(repo, title, Path(body_file))]]


def store_digest(path: Path) -> str:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def local(workspace: Path, environ: Optional[Mapping[str, str]] = None) -> LocalActions:
    return LocalActions(workspace, environ)
