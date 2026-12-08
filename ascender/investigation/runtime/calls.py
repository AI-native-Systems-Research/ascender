"""What Ascender's case code calls in the runtime, in process (merge step 4).

Before the merge Ascender ran the runtime as a separate program for each of
these. Now they are plain function calls, each with the same checks the
command had:

    go_card(...)        a plan, draft, issue or rung 3 go card in the inbox
    inbox_item(...)     a launch's go card in the inbox
    approve_launch(...) the owner's launch go: from the inbox answer file,
                        or given in chat with the short code, or by one
                        click on the page, which sends the item's own code
                        (approval.approve: refused unattended unless
                        from the inbox; used once at launch)
    approve_launch_under_rule(...)
                        a launch approved under the owner's standing rule
                        (approval.approve_under_rule: only a simulator run
                        under the cost limit, as ascender/standing_rule.py
                        decides; findings guide design, owner 2026-11-25)
    approvals(...)      every launch approval in a study, read only
    show(...)           one work item, preparation, invocation or message

Not here, on purpose: launching and a launch's status (they stay a
separate program, `python -m ascender.investigation.runtime launch|status`:
the supervisor owns process groups and must outlive Ascender), and
reconcile, cancel, recover, submit, prepare and the capture tool. Nothing
outside ascender/investigation/runtime/ imports approval.py, recovery.py,
supervisor.py, preparation.py, the CLI or capture_prom.py; Ascender reaches
approve only through approve_launch here, and approval under the standing
rule only through approve_launch_under_rule (tests/test_runtime_boundary.py).

Each call takes `env`, the session's environment (the unattended flag is
read from it, as the program read its own).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ascender import inbox as IB
from . import approval as A
from . import gocheck as G
from .store import Store, StoreError, open_store

#: Where a launch go may come from (approval.SOURCES).
LAUNCH_SOURCES = ("inbox", "chat", "ui")


class CallError(Exception):
    """The runtime refused (what the program said, exit 1)."""


def _db(study: Path) -> Path:
    from ascender.investigation import _study
    try:
        info = _study.resolve(Path(study))
    except _study.StudyFileError as e:
        raise CallError(str(e)) from None
    if info.db_path is None:
        raise CallError(f"{study}: not inside a git repo, or the Ascender workspace "
                        "(whose runs/ holds the DB) cannot be told")
    return info.db_path


def _store(study: Path) -> Store:
    """The study's DB; StoreError "<path>: no runtime DB" when there is none."""
    return open_store(_db(study), create=False)


def _headers(header: Mapping[str, Any] | None) -> dict[str, str]:
    """The same checks as `--header KEY=VALUE` (no line breaks, no reserved key)."""
    try:
        return IB.parse_headers([f"{k}={v}" for k, v in (header or {}).items()])
    except IB.InboxError as e:
        raise CallError(str(e)) from None


def go_card(kind: str, subject: Path, *, inbox: Path, header: Mapping[str, Any] | None = None,
            name: str | None = None) -> dict[str, Any]:
    """`go-card --inbox`: write the go card for this exact file as an inbox item."""
    try:
        s = G.subject(kind, Path(subject), name)
        path, written = G.write_item(s, Path(inbox), header=_headers(header))
    except (G.GoCheckError, IB.InboxError) as e:
        raise CallError(str(e)) from None
    return {"item_path": str(path), "written": written, "kind": s.kind,
            "short_code": s.code, "subject_digest": s.digest}


def inbox_item(study: Path, prep_id: str, *, inbox: Path,
               header: Mapping[str, Any] | None = None,
               env: Mapping[str, str] | None = None,
               note: str | None = None) -> dict[str, Any]:
    """`inbox-item`: a launch's go card as an inbox item (`note`, when given,
    after the card: the run's cost and why it asks)."""
    hdr = _headers(header)
    st = _store(study)
    try:
        res = A.write_inbox_item(st, prep_id, Path(inbox), header=hdr, env=env, note=note)
    except (A.ApprovalError, IB.InboxError) as e:
        raise CallError(str(e)) from None
    finally:
        st.close()
    return {"item_id": res.item_id, "item_path": str(res.item_path),
            "answer_path": str(res.answer_path), "written": res.written}


def approve_launch(study: Path, prep_id: str, *, source: str, code: str | None = None,
                   quote: str | None = None, who: str | None = None,
                   env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """`approve`: the owner's go for one launch. From the inbox the code, quote
    and name come from the answer file; typed, all three are needed."""
    if source not in LAUNCH_SOURCES:
        raise CallError(f"source must be one of {', '.join(LAUNCH_SOURCES)}")
    st = _store(study)
    try:
        res = A.approve(st, prep_id, code=code, source=source, quote=quote, who=who, env=env)
    except A.ApprovalError as e:
        raise CallError(str(e)) from None
    finally:
        st.close()
    return {"approval_id": res.approval_id, "prep_id": res.prep_id,
            "material_digest": res.material_digest, "short_code": res.short_code,
            "source": source, "single_use": True}


def approve_launch_under_rule(study: Path, prep_id: str, *, workspace: Path,
                              estimate_text: Any,
                              env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """A launch approved under the owner's standing rule, when it qualifies
    (a simulator run under the cost limit; ascender/standing_rule.py
    decides). Refused otherwise: the owner's go is asked, as before."""
    st = _store(study)
    try:
        res = A.approve_under_rule(st, prep_id, workspace=Path(workspace),
                                   estimate_text=estimate_text, env=env)
    except A.ApprovalError as e:
        raise CallError(str(e)) from None
    finally:
        st.close()
    return {"approval_id": res.approval_id, "prep_id": res.prep_id,
            "material_digest": res.material_digest, "short_code": res.short_code,
            "source": A.RULE_SOURCE, "single_use": True}


def approvals(study: Path) -> list[dict[str, Any]]:
    """`approvals`: every launch approval in this study and its use, read only."""
    st = _store(study)
    try:
        return A.list_approvals(st)
    finally:
        st.close()


def lookup(store: Store, ident: str) -> tuple[str, dict] | None:
    """Resolve an id to (kind, view). Read-only."""
    w = store.get_work(ident)
    if w is not None:
        return "work", {**w,
                        "messages": [m["message_id"] for m in store.list_messages(ident)],
                        "preparations": [p["prep_id"] for p in
                                         store.list_preparations(ident)],
                        "invocations": [i["inv_id"] for i in
                                        store.list_invocations(ident)],
                        "events": store.list_events(work_id=ident)}
    p = store.get_preparation(ident)
    if p is not None:
        return "preparation", {**p, "approval": store.get_approval(ident)}
    i = store.get_invocation(ident)
    if i is not None:
        return "invocation", {**i, "events": store.list_events(entity_id=ident)}
    m = store.get_message(ident)
    if m is not None:
        return "message", m
    return None


def show(study: Path, ident: str) -> dict[str, Any]:
    """`show --json`: one work item, preparation, invocation or message."""
    try:
        st = _store(study)
    except StoreError as e:
        raise CallError(str(e)) from None
    try:
        found = lookup(st, ident)
    finally:
        st.close()
    if found is None:
        raise CallError(f"no work, preparation, invocation or message {ident!r}")
    kind, view = found
    return {"kind": kind, **view}
