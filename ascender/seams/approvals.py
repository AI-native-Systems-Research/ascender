"""Approvals: how the owner's go reaches the loop (design, "Making Hive and
Crux optional"; plan Phase 4).

Local version: an inbox file the skill walks the owner through. The
investigation runtime writes every go item (a card and a short code) and
checks every answer itself:

    launch   runtime inbox-item / approve --source inbox|chat / launch
    plan, draft answer, issue, rung 3
             runtime go-card --inbox / go check (G3) / goes.use

A Hive version would use run checkpoints and notifications instead.

**Used once, one record.** G3's check keeps no memory: the same good answer
passes every time. So before acting on a go that is not a launch, the loop
records it as used in the study's runtime database
(ascender/investigation/runtime/goes.py): one row, with its case, action,
who and source. One INSERT decides; a second use is refused, for this case
or any other (every study database in the workspace's runs/ is read first,
and an inbox item must name the one case it is for). A `go-used` event is
still written in the case's log, as history only. A go used before that
record began is still found by its old `go-used` event (one with no
`go_id`), so it is never used again. The runtime makes each launch approval
single-use itself.

**The kind is in the code.** A plan's short code is not a launch's, so
approving a plan never approves a launch (G3); a test proves it.

**Under the owner's standing rule** (findings guide design, owner
2026-11-25; ascender/standing_rule.py decides what qualifies). With the rule
on, Ascender approves its own plan and draft answer (use_rule_go: one row in
the study's runtime database, `rule_goes`, used once; then a `go-used`
event in the case's log with source `standing-rule`, who `ascender`, and the
event that turned the rule on), and a simulator run under the cost limit
(approve_launch_under_rule: the runtime's approval, source `standing-rule`,
used once at launch). Anything that does not qualify asks the owner, as
before. An issue and a rung 3 hand-off always need the owner's go.

Unattended (both flags): a chat go is refused, for every kind; an inbox go
for a plan or a draft answer is checked as usual; a go to file an issue is
refused even from the inbox (Q4), and so is a rung 3 go: rung 3 needs
someone present (owner decision, 2026-11-24; the runtime's check refuses it
too, and ascender.cases.rung3 refuses it before this check). Launching a
go the owner already gave, in chat or the inbox, is allowed (A2, Q4).
"""
from __future__ import annotations

import functools
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol

from ascender import study_tools as tools_mod, inbox, ledger, unattended
from ascender.cases import store
from ascender.investigation.runtime import goes as goes_mod

GO_KINDS = ("plan", "draft", "issue", "rung3")


class ApprovalError(ValueError):
    pass


class Approvals(Protocol):
    def ask_go(self, case: Mapping[str, Any], study: Path, kind: str, subject: Path
               ) -> dict[str, Any]: ...
    def check_go(self, case: Mapping[str, Any], study: Path, kind: str, subject: Path, *,
                 item: Optional[str] = None, quote: Optional[str] = None,
                 who: Optional[str] = None, source: str = "chat") -> dict[str, Any]: ...
    def use_go(self, case: Mapping[str, Any], facts: Mapping[str, Any], *,
               for_what: str) -> dict[str, Any]: ...
    def ask_launch(self, case: Mapping[str, Any], study: Path, prep_id: str
                   ) -> dict[str, Any]: ...
    def approve_launch(self, study: Path, prep_id: str, *, source: str,
                       code: Optional[str] = None, quote: Optional[str] = None,
                       who: Optional[str] = None) -> dict[str, Any]: ...
    def launch(self, study: Path, prep_id: str) -> dict[str, Any]: ...
    def launch_approvals(self, study: Path) -> list[dict[str, Any]]: ...
    def use_rule_go(self, case: Mapping[str, Any], study: Path, kind: str, subject: Path, *,
                    for_what: str) -> dict[str, Any]: ...
    def approve_launch_under_rule(self, study: Path, prep_id: str, *,
                                  estimate_text: Any) -> dict[str, Any]: ...


_use_key = goes_mod.use_key


def _in_workspace(fn):
    """The go record's calls see this workspace's runs/ (an old study with
    no study.json finds its runtime DB there), whatever the environment
    names, as the study tools do."""
    @functools.wraps(fn)
    def call(self, *args, **kw):
        from ascender.investigation import _config
        with _config.workspace(self.workspace):
            return fn(self, *args, **kw)
    return call


def used_goes(ws: Path) -> list[dict[str, Any]]:
    """Every go-used event, in every case and in the workspace log."""
    out = [e for e in ledger.read(ledger.workspace_events(ws)) if e.get("kind") == "go-used"]
    d = store.cases_dir(ws)
    for p in sorted(d.glob(f"*/{store.EVENTS_FILE}")) if d.is_dir() else []:
        out += [e for e in ledger.read(p) if e.get("kind") == "go-used"]
    return out


def old_uses(ws: Path) -> list[dict[str, Any]]:
    """go-used events written before the runtime's go record began: they
    name no go_id. Each still marks its go as used. A newer event is history
    only (its go's row decides)."""
    return [e for e in used_goes(ws) if not (e.get("detail") or {}).get("go_id")]


def _old_use(ws: Path, key: list[Any]) -> Optional[dict[str, Any]]:
    for e in old_uses(ws):
        if (e.get("detail") or {}).get("use_key") == list(key):
            return e
    return None


class LocalApprovals:
    def __init__(self, workspace: Path, tools: Optional[tools_mod.StudyTools] = None,
                 environ: Optional[Mapping[str, str]] = None) -> None:
        self.workspace = Path(workspace)
        self.environ = environ if environ is not None else (
            tools.environ if tools is not None else None)
        self._tools = tools

    @property
    def tools(self) -> tools_mod.StudyTools:
        if self._tools is None:
            self._tools = tools_mod.StudyTools(workspace=self.workspace, environ=self.environ)
        return self._tools

    def _header(self, case: Mapping[str, Any]) -> dict[str, str]:
        """The go item's header. `finding` (the finding's title, one line)
        lets the runtime name the finding in the item's first line
        (findings guide design, owner 2026-11-25)."""
        head = {"case_id": case["case_id"], "cluster_id": case["cluster_id"],
                "pool_id": case["pool_id"]}
        title = inbox.heading_title(case.get("title"))
        if title:
            head["finding"] = title
        return head

    # -- goes that are not launches ---------------------------------------- #

    def ask_go(self, case, study, kind, subject):
        if kind not in GO_KINDS:
            raise ApprovalError(f"kind must be one of {GO_KINDS}")
        return self.tools.go_card(Path(study), kind, Path(subject),
                               inbox=inbox.inbox_dir(self.workspace),
                               header=self._header(case))

    def runs_root(self) -> Path:
        return self.workspace / "runs"

    @_in_workspace
    def check_go(self, case, study, kind, subject, *, item=None, quote=None, who=None,
                 source="chat"):
        """G3's check, then Ascender's: the item names this case, and the go
        was not used before (its row in any study database, or an old go-used
        event). Returns the facts use_go records; acts on nothing. A typed go
        (quote) comes from chat or the case page (`source` ui)."""
        if kind not in GO_KINDS:
            raise ApprovalError(f"kind must be one of {GO_KINDS}")
        if (item is None) == (quote is None):
            raise ApprovalError("a go comes from an inbox item, or a chat quote with who")
        if quote is not None:
            if source not in ledger.LIVE_SOURCES:
                raise ApprovalError(f"a typed go comes from {ledger.LIVE_SOURCES}, not "
                                    f"{source!r}")
            unattended.refuse_if_set(f"a {kind} go typed in {source}", self.environ)
            if not str(who or "").strip():
                raise ApprovalError("a chat go needs who gave it (--who)")
        item_path = None
        if item is not None:
            it = inbox.find_item(self.workspace, item)
            # Stricter since the one go record: an item that names no case
            # is refused too (every go card Ascender asks for names its case).
            if it.get("case_id") != case["case_id"]:
                raise ApprovalError(f"item {item} is for finding {it.get('case_id')!r}, not "
                                    f"{case['case_id']}: an inbox go names the one finding "
                                    "it is for")
            item_path = Path(it["path"])
        try:
            facts = goes_mod.check(kind, Path(subject), item=item_path, quote=quote, who=who,
                                   source=source if quote is not None else "chat",
                                   env=self.environ)
        except goes_mod.GoError as exc:
            raise ApprovalError(f"the {kind} go is refused: {exc}") from None
        self._not_used(Path(study), facts)
        return dict(facts, study=str(study))

    @_in_workspace
    def _case_dbs(self) -> list[Path]:
        """The runtime DB of every study of every case, wherever it is (most
        are under runs/, which goes.py reads anyway; an old study may keep its
        DB elsewhere)."""
        out = []
        for c in store.LocalWorkQueue(self.workspace).all():
            for s in c.get("studies") or []:
                try:
                    db = goes_mod.db_path(self.workspace / s["path"])
                except goes_mod.GoError:
                    continue
                if db.is_file():
                    out.append(db)
        return out

    @_in_workspace
    def _not_used(self, study: Path, facts: Mapping[str, Any]) -> None:
        key = facts["use_key"]
        old = _old_use(self.workspace, key)
        if old is not None:
            raise ApprovalError(
                f"this {facts.get('kind')} go was already used (event {old['event_id']} at "
                f"{old['at']}, for {(old.get('detail') or {}).get('for')}); a go is used "
                "once")
        try:
            row = goes_mod.used(study, key, runs_root=self.runs_root(),
                                also=self._case_dbs(), facts=facts)
        except goes_mod.GoError as exc:
            raise ApprovalError(str(exc)) from None
        if row is not None:
            raise ApprovalError(
                f"this {facts.get('kind')} go was already used (go {row.get('go_id')} at "
                f"{row['used_at']}, for finding {row['case_id']}: {row['action']}); a go is "
                "used once")

    @_in_workspace
    def use_go(self, case, facts, *, for_what):
        """Record the go as used, before acting on it: its row in the study's
        runtime database (one INSERT decides; a go used before, here or for
        another case, is refused). Then a go-used event in the case's log,
        as history. Returns that event; its detail names the go_id."""
        study = Path(str(facts.get("study") or ""))
        if not facts.get("study"):
            raise ApprovalError("use_go needs check_go's facts (they name the study)")
        self._not_used(study, facts)
        try:
            row = goes_mod.use(study, facts, case_id=case["case_id"], action=for_what,
                               runs_root=self.runs_root(), env=self.environ,
                               also=self._case_dbs())
        except goes_mod.GoError as exc:
            raise ApprovalError(str(exc)) from None
        key = facts["use_key"]
        ev = ledger.make("go-used", who=str(row["who"]), source=str(row["source"]),
                         cluster_id=case["cluster_id"], pool_id=case["pool_id"],
                         case_id=case["case_id"], key=["go-used", row["go_id"]],
                         detail={"go_id": row["go_id"], "use_key": key, "for": for_what,
                                 "kind": row["kind"], "short_code": row["short_code"],
                                 "subject": row["subject"],
                                 "subject_digest": row["subject_digest"],
                                 "item_id": row["item_id"],
                                 "answer_digest": row["answer_digest"],
                                 "quote_digest": row["quote_digest"],
                                 "study": str(study), "go": row})
        store.LocalWorkQueue(self.workspace).add_events(case["case_id"], [ev])
        return ev

    @_in_workspace
    def use_rule_go(self, case, study, kind, subject, *, for_what):
        """Approve a plan or a draft answer under the owner's standing rule,
        and record it as used, before acting on it: its row in the study's
        runtime database (goes.use_rule asks ascender/standing_rule.py; it
        refuses when the rule does not approve it, or the file was approved
        under the rule before, for any case). Then a go-used event in the
        case's log, as history. Returns that event; its detail names the
        go_id and the event that turned the rule on."""
        if kind not in ("plan", "draft"):
            raise ApprovalError(f"only a plan or a draft is approved under the standing rule, "
                                f"not a {kind}")
        try:
            row = goes_mod.use_rule(Path(study), kind=kind, subject=Path(subject),
                                    case_id=case["case_id"], action=for_what,
                                    workspace=self.workspace, runs_root=self.runs_root(),
                                    env=self.environ, also=self._case_dbs())
        except goes_mod.GoError as exc:
            raise ApprovalError(f"the {kind} is not approved under the standing rule: "
                                f"{exc}") from None
        key = goes_mod.rule_key(kind, row["subject_digest"], case["case_id"])
        ev = ledger.make("go-used", who=str(row["who"]), source=str(row["source"]),
                         cluster_id=case["cluster_id"], pool_id=case["pool_id"],
                         case_id=case["case_id"], key=["go-used", row["go_id"]],
                         detail={"go_id": row["go_id"], "use_key": key, "for": for_what,
                                 "kind": row["kind"], "subject": row["subject"],
                                 "subject_digest": row["subject_digest"],
                                 "rule_event": row["rule_event"], "rule_by": row["rule_by"],
                                 "rule_on_at": row["rule_on_at"], "why": row["why"],
                                 "study": str(study), "go": row})
        store.LocalWorkQueue(self.workspace).add_events(case["case_id"], [ev])
        return ev

    @_in_workspace
    def goes(self, study: Path) -> list[dict[str, Any]]:
        """Every go used in this study (its rows), read only."""
        try:
            return goes_mod.list_used(Path(study))
        except goes_mod.GoError:
            return []

    # -- launches ----------------------------------------------------------- #

    def ask_launch(self, case, study, prep_id, *, note=None):
        """A launch's go card in the inbox; `note` (the run's cost, and why it
        asks) goes after the card."""
        return self.tools.inbox_item(Path(study), prep_id, inbox=inbox.inbox_dir(self.workspace),
                                  header=self._header(case), note=note)

    def approve_launch_under_rule(self, study, prep_id, *, estimate_text):
        """A launch approved under the owner's standing rule (the one path from
        Ascender's cases to the runtime's approve_under_rule; runtime/calls.py
        approve_launch_under_rule). Refused when it does not qualify."""
        try:
            return self.tools.approve_launch_under_rule(Path(study), prep_id,
                                                        estimate_text=estimate_text)
        except tools_mod.Refused as exc:
            raise ApprovalError(f"the launch is not approved under the standing rule: "
                                f"{exc.text.strip()}") from None

    def approve_launch(self, study, prep_id, *, source, code=None, quote=None, who=None):
        """The owner's launch go: the one path from Ascender's cases to the
        runtime's approve (runtime/calls.py approve_launch)."""
        if source == "inbox":
            typed = {}
        elif source in ledger.LIVE_SOURCES:
            unattended.refuse_if_set(f"a launch go typed in {source}", self.environ)
            typed = {"code": str(code), "quote": str(quote), "who": str(who)}
        else:
            raise ApprovalError("source must be chat, ui or inbox")
        try:
            return self.tools.approve_launch(Path(study), prep_id, source=source, **typed)
        except tools_mod.Refused as exc:
            raise ApprovalError(f"the launch go is refused: {exc.text.strip()}") from None

    def launch(self, study, prep_id):
        try:
            return self.tools.launch(Path(study), prep_id)
        except tools_mod.Refused as exc:
            raise ApprovalError(f"the launch is refused: {exc.text.strip()}") from None

    def launch_approvals(self, study):
        try:
            return self.tools.approvals(Path(study))
        except tools_mod.ToolError as exc:
            if "no runtime DB" in str(exc) or "not found" in str(exc).lower():
                return []
            raise

    def status(self, study: Path, inv_id: str) -> dict[str, Any]:
        return self.tools.status(Path(study), inv_id)

    def show(self, study: Path, ident: str) -> dict[str, Any]:
        return self.tools.show(Path(study), ident)


def local(workspace: Path, tools: Optional[tools_mod.StudyTools] = None,
          environ: Optional[Mapping[str, str]] = None) -> LocalApprovals:
    return LocalApprovals(workspace, tools, environ)
