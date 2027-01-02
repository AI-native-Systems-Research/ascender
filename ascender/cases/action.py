"""Action: the verdict goes out to its audience (plan Phase 6).

    Verdict -> Action -> (Follow-up) -> Close

`ascender case action ID` (the agent's step; it may run unattended, it
files nothing) drafts what the verdict's level calls for
(ascender.seams.actions.ROUTES), in `cases/<id>/action/`, and shows it:

    handoff.md   for the operators: the change, the evidence, the predicted
                 gain and the side effects to watch. An inbox item (kind
                 `handoff`) asks the owner: shipped (with the day), approved
                 (passed on, not shipped yet) or rejected.
    issue.md     for the llm-d developers (an issue) or the maintainers (a
                 question with evidence). A short header names the repo, the
                 route and the case; then the title and the body, which ends
                 in a hidden fingerprint marker. Its go card (kind `issue`,
                 groundwork G3) goes to the inbox.

The agent may edit either file and run the step again: a changed issue.md
gets a new card, and the old card is spent. The header and the marker must
stay as they are.

**Filing** (`ascender case file ID`): only after the owner's `issue` go,
checked by groundwork and used once, and never when unattended, even with
an inbox go (Q4). `--dry-run` prints the exact text and the commands, and
files nothing (no program starts). Before filing, the case records and then
GitHub are searched for the marker: if it is there, the issue is recorded
as filed before, and nothing new is filed. The repo is the case checkout's
clone's `origin` (a re-baselined case keeps its old checkout: the clone is
the same), unless the draft was made with `--repo`.

**Close.** An issue or a question closes the case once filed (`filed`). A
hand-off moves to Follow-up once the owner says it shipped: a due date
about a week later goes in the case record, and the tick does the check
(ascender.cases.followup). The owner may reject any action (`rejected`),
which closes the case. Each choice is an event that names who and where.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import checkouts, github, study_tools as tools_mod, inbox, ledger, unattended
from ascender.cases import ended_cards, stages, store
from ascender.seams import actions as actions_mod, approvals as approvals_mod
from detectors.core import files, scope

ACTION_DIR = "action"
HANDOFF = "handoff.md"
ISSUE = "issue.md"
BODY = "issue-body.md"
#: About a week after a change ships, the tick checks it (design, "Follow-up").
FOLLOW_UP_DAYS = 7
CHOICES = ("approved", "shipped", "rejected")
FP_SCHEMA = "ascender-issue/1"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_GITHUB = re.compile(r"^(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)"
                     r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")


class ActionError(stages.StageError):
    pass


def _q(ws: Path) -> store.LocalWorkQueue:
    return store.LocalWorkQueue(ws)


def action_dir(ws: Path, case_id: str) -> Path:
    return store.case_dir(ws, case_id) / ACTION_DIR


def route_of(case: Mapping[str, Any]) -> Optional[str]:
    level = (case.get("verdict") or {}).get("level")
    if level not in actions_mod.ROUTES:
        raise ActionError(f"{case['case_id']} has no verdict yet")
    return actions_mod.ROUTES[level]


def _verdict_doc(ws: Path, case: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads((Path(ws) / case["verdict"]["file"]).read_text(encoding="utf-8"))


def _answer_doc(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    a = case.get("answer")
    if not a:
        return None
    p = Path(ws) / a["file"]
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def _study(ws: Path, case: Mapping[str, Any], v: Mapping[str, Any]) -> Path:
    if case.get("answer"):
        return Path(ws) / case["answer"]["study"]
    alone = v.get("stands_alone") or {}
    if alone.get("study"):
        return Path(ws) / alone["study"]
    return stages.study_path(ws, case)


# --------------------------------------------------------------------------- #
# Where an issue goes, and its fingerprint
# --------------------------------------------------------------------------- #


def parse_origin(url: str) -> Optional[str]:
    m = _GITHUB.match(str(url or "").strip())
    return m.group(1) if m else None


def code_target(ws: Path, case: Mapping[str, Any], sp: Path) -> dict[str, Any]:
    """The repo the study read, its clone and the commit. A re-baselined case
    may hold two checkouts of one repo: the study's own one names the commit."""
    rel = str(Path(sp).relative_to(ws))
    row = next((s for s in case.get("studies") or [] if s["path"] == rel), None)
    cos = [c for c in case.get("checkouts") or [] if row is None or c["repo"] == row["repo"]]
    if not cos:
        raise ActionError(f"{case['case_id']} has no checkout, so no repo to file in "
                          "(give --repo OWNER/NAME)")
    # A reopened case keeps its earlier checkout, marked removed, at the same
    # path; the live one names the commit the study read.
    live = [c for c in cos if not c.get("removed")] or cos
    own = next((c for c in live if row is not None and c["path"] == row.get("checkout")), None)
    co = own or live[-1]
    return {"repo_name": co["repo"], "clone": co["clone"], "commit": co["commit"]}


def github_repo(clone: str) -> Optional[str]:
    r = checkouts.git("-C", str(clone), "remote", "get-url", "origin")
    return parse_origin(r.stdout) if r.returncode == 0 else None


def fingerprint(repo: str, case: Mapping[str, Any], route: str) -> str:
    """The same finding in the same repo: the cause label and the verdict
    level, so a second case of the same cause (or the same case drafted
    twice) finds the first issue instead of filing again."""
    key = [FP_SCHEMA, repo.lower(), case["cause_label"], case["verdict"]["level"], route]
    return hashlib.sha256(json.dumps(key).encode("utf-8")).hexdigest()[:20]


def private_words(ws: Path) -> list[str]:
    """Names of this cluster (its ID, pool IDs, namespaces, EPPs): a draft
    for a public repo should not hold them unless the owner means it to."""
    try:
        cl = scope.load_cluster(Path(ws) / "cluster.yaml")
    except (OSError, ValueError, KeyError):
        return []
    words = {cl.cluster_id} | {p.id for p in cl.pools} | {p.namespace for p in cl.pools}
    try:
        raw = yaml.safe_load((Path(ws) / "cluster.yaml").read_text(encoding="utf-8")) or {}
        words |= {str(e.get("name")) for e in raw.get("epps") or [] if e.get("name")}
    except (OSError, yaml.YAMLError):
        pass
    return sorted(w for w in words if w and len(w) >= 2)


def private_hits(ws: Path, text: str) -> list[str]:
    return [w for w in private_words(ws)
            if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(w)}(?![A-Za-z0-9_-])", text)]


# --------------------------------------------------------------------------- #
# The texts
# --------------------------------------------------------------------------- #


def _claims(answer: Optional[Mapping[str, Any]]) -> list[str]:
    out = []
    for c in (answer or {}).get("claims") or []:
        if isinstance(c, Mapping):
            t = c.get("text") or c.get("claim") or c.get("statement")
            out.append(str(t) if t else json.dumps(c, sort_keys=True))
        else:
            out.append(str(c))
    return out


def _baseline_goal(ws: Path, case: Mapping[str, Any]) -> Optional[str]:
    from ascender import goals, waste
    day = (case.get("baseline") or {}).get("snapshot_id")
    gid = (case.get("goal") or {}).get("goal_id")
    if not day or not gid:
        return None
    doc = goals.read(ws, str(day)) or {}
    for g in ((doc.get("pools") or {}).get(case["pool_id"]) or {}).get("goals") or []:
        if g.get("id") == gid:
            got = g.get("value_text") or g.get("why") or "not known"
            return f"goal {gid} ({g.get('target')}) on {day}: {g.get('result')}, {got}"
    if gid == waste.GOAL_ID:
        row, _p, why = waste.row(ws, str(day), case["pool_id"])
        if row is not None:
            got = row.get("value_text") or row.get("why") or "not known"
            return f"goal {gid} on {day}: {row['result']}, {got}"
        return f"goal {gid} on {day}: not in that day's waste check ({why})"
    return f"goal {gid} on {day}: not in that day's goal check"


def render_handoff(ws: Path, case: Mapping[str, Any]) -> str:
    from ascender.cases import followup
    v, ans = _verdict_doc(ws, case), _answer_doc(ws, case)
    gc = followup.gain_check_of(case)
    lines = [f"# Operator hand-off: {case['title']}", "",
             f"Finding `{case['case_id']}`, pool `{case['pool_id']}` (namespace "
             f"`{case.get('namespace')}`). Verdict: {v['level']}, for {v['goes_to']}.", "",
             "Nothing here was changed on the cluster. This is what to change and why.", "",
             "## The change", "", v["reason"].strip(), ""]
    if ans and ans.get("answer"):
        lines += [str(ans["answer"]).strip(), ""]
    if v.get("conditions"):
        lines += ["Where it holds:", ""]
        lines += [f"- {k}: {val}" for k, val in sorted(v["conditions"].items())] + [""]
    lines += ["## The evidence", ""]
    for link in v.get("evidence_links") or []:
        lines.append(f"- `{link}`")
    lines += [f"- {c}" for c in _claims(ans)]
    bg = _baseline_goal(ws, case)
    if bg:
        lines.append(f"- {bg}")
    if ans and ans.get("repro"):
        lines.append(f"- How to see it again: {ans['repro']}")
    lines += ["", "## Predicted gain", "", str(v.get("predicted_gain") or "not given"), ""]
    if gc:
        lines += [f"The follow-up checks goal `{followup.gain_label(gc)}` of pool "
                  f"`{case['pool_id']}`: "
                  f"predicted change {gc['change']}; it counts as held at "
                  f"{gc['holds_if']} or better.", ""]
    else:
        lines += ["The plan gives no machine check for this gain (`gain_check`), so the "
                  "follow-up will show the numbers and ask whether it held.", ""]
    lines += ["## Side effects to watch", ""]
    lines += [f"- {s}" for s in v.get("side_effects_to_watch") or []] or ["- none named"]
    sw = v.get("shares_with") or {}
    for s in sw.get("shares") or []:
        lines.append(f"- pool `{s['pool_id']}` shares node(s) {', '.join(s['nodes'])}: its "
                     "goals are checked too")
    for s in sw.get("not_known") or []:
        lines.append(f"- not known whether pool `{s['pool_id']}` shares nodes: {s['why']}")
    lines += ["", "## After it ships", "",
              "Tell Ascender the day it shipped (the inbox item, or in chat "
              f"`ascender case act {case['case_id']} --choice shipped --day YYYY-MM-DD "
              "--who NAME`). About a week later the tick compares the real numbers with "
              "the predicted gain and checks the side effects above. If the gain did not "
              "hold, a new finding opens, linked to this one.", ""]
    return "\n".join(lines)


def render_issue(ws: Path, case: Mapping[str, Any], *, repo: str, route: str, fp: str,
                 target: Mapping[str, Any]) -> str:
    v, ans = _verdict_doc(ws, case), _answer_doc(ws, case)
    title = " ".join(str(case["title"]).split())[:200]
    head = ["---", f"repo: {repo}", f"route: {route}", f"case: {case['case_id']}", "---"]
    if route == "question":
        body = [f"# Question: {title}", "",
                "A question for the maintainers, with the evidence we have from one "
                "production cluster. We are not asking for a change yet; we would like to "
                "know how this is meant to work.", "", "## The question", "",
                v["reason"].strip(), ""]
    else:
        body = [f"# {title}", "", "## What we saw", "", v["reason"].strip(), ""]
    if ans and ans.get("answer"):
        body += [str(ans["answer"]).strip(), ""]
    body += ["## Version", "", f"`{target['repo_name']}` at commit `{target['commit']}`.", ""]
    ev = _claims(ans)
    if ans and ans.get("repro"):
        ev.append(f"How to see it again: {ans['repro']}")
    if v.get("conditions"):
        ev += [f"{k}: {val}" for k, val in sorted(v["conditions"].items())]
    if v.get("workaround"):
        ev.append("A workaround is in use on our side.")
    body += ["## Evidence", ""] + ([f"- {x}" for x in ev] or ["- see above"]) + [""]
    body += ["Written by Ascender, an operations loop, and read and approved by its owner "
             "before filing. Ask here for more detail.", "", github.marker(fp)]
    return "\n".join(head + body) + "\n"


def parse_issue(text: str) -> dict[str, Any]:
    if not text.startswith("---\n"):
        raise ActionError(f"{ISSUE} must start with its header (`repo`, `route`, `case`)")
    end = text.find("\n---\n", 3)
    if end < 0:
        raise ActionError(f"{ISSUE}: the header is not closed")
    head = yaml.safe_load(text[4:end]) or {}
    rest = text[end + 5:].lstrip("\n")
    first, _, body = rest.partition("\n")
    if not first.startswith("# ") or not first[2:].strip():
        raise ActionError(f"{ISSUE}: the line after the header is the title (`# <title>`)")
    m = re.search(r"<!-- ascender-fingerprint: ([0-9a-f]+) -->", body)
    return {"repo": str(head.get("repo") or ""), "route": head.get("route"),
            "case": head.get("case"), "title": first[2:].strip(), "body": body.strip() + "\n",
            "fingerprint": m.group(1) if m else None}


# --------------------------------------------------------------------------- #
# The agent's step: draft and show
# --------------------------------------------------------------------------- #


def _ev(kind: str, case: Mapping[str, Any], **kw: Any) -> dict[str, Any]:
    return ledger.make(kind, cluster_id=case["cluster_id"], pool_id=case["pool_id"],
                       case_id=case["case_id"], **kw)


def draft(ws: Path, case_id: str, *, by: str, redraft: bool = False,
          repo: Optional[str] = None, tools: Optional[tools_mod.StudyTools] = None,
          appr: Optional[approvals_mod.LocalApprovals] = None,
          actions: Optional[actions_mod.LocalActions] = None,
          environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Draft the action for a case at Verdict (or redo it at Action) and put
    its question or go card in the inbox. Files nothing. Safe to run twice."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    stages._need(case, "verdict", "action")
    route = route_of(case)
    if route is None:
        raise ActionError(f"{case_id}'s verdict ({case['verdict']['level']}) has no action; "
                          "it is done at Verdict")
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    appr = appr or approvals_mod.local(ws, tools, environ)
    actions = actions or actions_mod.local(ws, environ)
    d = action_dir(ws, case_id)
    old = case.get("action") or {}
    today = ledger.now_text()[:10]
    if route == "handoff":
        path = d / HANDOFF
        if redraft or not path.is_file():
            files.atomic_write_text(path, render_handoff(ws, case))
        digest = stages._sha(path)
        if old.get("sha256") == digest and old.get("item_id"):
            return {"state": "already", "route": route, "file": str(path),
                    "item_id": old["item_id"], "case": case}
        item = actions.hand_off(case, path, day=today, by=by,
                                approved=bool(old.get("approved")))
        extra: dict[str, Any] = {}
    else:
        v = _verdict_doc(ws, case)
        sp = _study(ws, case, v)
        target = code_target(ws, case, sp)
        path = d / ISSUE
        if redraft or not path.is_file():
            r = repo or old.get("repo") or github_repo(target["clone"])
            if not r:
                raise ActionError(f"the clone {target['clone']}'s origin is not on GitHub; "
                                  "name the repo (--repo OWNER/NAME)")
            fp = fingerprint(r, case, route)
            files.atomic_write_text(path, render_issue(ws, case, repo=r, route=route, fp=fp,
                                                       target=target))
        doc = parse_issue(path.read_text(encoding="utf-8"))
        try:
            github.check(github.create_args(doc["repo"], doc["title"], path))
        except github.NotAllowed as exc:
            raise ActionError(f"{path}: {exc}") from None
        want = fingerprint(doc["repo"], case, route)
        if doc["case"] != case_id or doc["route"] != route:
            raise ActionError(f"{path}: the header must say `case: {case_id}` and "
                              f"`route: {route}`")
        if doc["fingerprint"] != want:
            raise ActionError(f"{path}: the body must end with the fingerprint marker "
                              f"{github.marker(want)!r}; keep it as drafted")
        digest = stages._sha(path)
        if old.get("sha256") == digest and old.get("item_id"):
            return {"state": "already", "route": route, "file": str(path),
                    "item_id": old["item_id"], "case": case, "text": show(ws, case_id)}
        card = appr.ask_go(case, sp, "issue", path)
        item = Path(card["item_path"])
        stages._own_item(ws, case, item.stem, "issue text")
        extra = {"repo": doc["repo"], "title": doc["title"], "fingerprint": want,
                 "study": str(sp.relative_to(ws)), "short_code": card.get("short_code")}
    iid = item.stem
    if old.get("item_id") and old["item_id"] != iid:
        stages._supersede(ws, old["item_id"], by=f"ascender case action ({by})",
                          result=f"superseded: the {route} draft changed (now {iid})")
    hist = list(old.get("history") or []) + ([{"sha256": old["sha256"],
                                                "item_id": old.get("item_id")}]
                                              if old.get("sha256") else [])
    case["action"] = dict(old, route=route, goes_to=stages.LEVELS[case["verdict"]["level"]],
                          file=str(path.relative_to(ws)), sha256=digest, item_id=iid,
                          drafted_by=by, drafted_at=ledger.now_text(), history=hist,
                          **extra)
    case["action"].setdefault("approved", None)
    case["action"].setdefault("rejected", [])
    case["action"].setdefault("filed", None)
    case["action"].setdefault("shipped", None)
    evs = [_ev("action-drafted", case, who=by, source="agent", key=["action", digest],
               detail={"route": route, "file": case["action"]["file"], "sha256": digest,
                       "item_id": iid, **extra})]
    ev = stages._stage(ws, case, "action", by=by, why=f"{route} drafted; it waits on the owner")
    q.save(case)
    q.add_events(case_id, evs + ([ev] if ev else []))
    out = {"state": "drafted", "route": route, "file": str(path), "item_id": iid, "case": case}
    if route != "handoff":
        out["text"] = show(ws, case_id)
    return out


def show(ws: Path, case_id: str, *, actions: Optional[actions_mod.LocalActions] = None
         ) -> dict[str, Any]:
    """The exact text that would be filed and the commands, with words that
    name this cluster. Starts no program and writes nothing (the dry run)."""
    ws = Path(ws)
    case = _q(ws).get(case_id)
    a = case.get("action") or {}
    if a.get("route") not in actions_mod.FILED:
        raise ActionError(f"{case_id} has no issue or question drafted "
                          f"(`ascender case action {case_id}`)")
    path = ws / a["file"]
    doc = parse_issue(path.read_text(encoding="utf-8"))
    actions = actions or actions_mod.local(ws)
    body_file = action_dir(ws, case_id) / BODY
    return {"repo": doc["repo"], "title": doc["title"], "body": doc["body"],
            "fingerprint": doc["fingerprint"], "file": str(path),
            "changed_since_card": stages._sha(path) != a.get("sha256"),
            "short_code": a.get("short_code"), "item_id": a.get("item_id"),
            "commands": actions.commands(doc["repo"], doc["fingerprint"] or "0" * 20,
                                         doc["title"], body_file),
            "names_this_cluster": private_hits(ws, doc["title"] + "\n" + doc["body"]),
            "filed": a.get("filed")}


def show_lines(s: Mapping[str, Any]) -> list[str]:
    out = [f"Repo: {s['repo']}", f"Title: {s['title']}", "----- body -----",
           s["body"].rstrip("\n"), "----- end of body -----"]
    if s.get("names_this_cluster"):
        out.append("Check: the text names this cluster (" + ", ".join(s["names_this_cluster"])
                   + "). Edit the draft unless you mean to share these names.")
    if s.get("changed_since_card"):
        out.append("The draft changed since its card was made: run `ascender case action` "
                   "again before any go.")
    out.append("After the owner's go, filing runs:")
    out += ["  " + " ".join(json.dumps(x) if (" " in x or not x) else x for x in cmd)
            for cmd in s["commands"]]
    return out


# --------------------------------------------------------------------------- #
# Filing, after the owner's issue go
# --------------------------------------------------------------------------- #


def _close(ws: Path, case: dict[str, Any], *, as_: str, reason: str, who: str, source: str,
           tools: tools_mod.StudyTools, at: Optional[str] = None) -> list[str]:
    try:
        return stages._close(ws, case, as_=as_, reason=reason, who=who, source=source, tools=tools,
                             at=at)
    except tools_mod.ToolError as exc:
        # The checkouts stay; the case still closes.
        at = at or ledger.now_text()
        store.mark_closed(case, {"as": as_, "reason": reason, "who": who, "source": source,
                                 "at": at})
        q = _q(ws)
        q.save(case)
        note = f"checkouts kept: groundwork can't tell they are safe to remove ({exc})"
        ended = ended_cards.end(ws, case, by=f"{who} (finding closed)", at=at)
        detail: dict[str, Any] = {"as": as_, "reason": reason, "checkouts": [note]}
        if ended:
            detail["ended_items"] = ended
        q.add_events(case["case_id"], [ledger.make(
            "closed", who=who, source=source, cluster_id=case["cluster_id"],
            pool_id=case["pool_id"], case_id=case["case_id"], key=["closed", as_, at], at=at,
            detail=detail)])
        return [note]


def file(ws: Path, case_id: str, *, source: str, item: Optional[str] = None,
         quote: Optional[str] = None, who: Optional[str] = None, dry_run: bool = False,
         tools: Optional[tools_mod.StudyTools] = None,
         appr: Optional[approvals_mod.LocalApprovals] = None,
         actions: Optional[actions_mod.LocalActions] = None,
         environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    ws = Path(ws)
    actions = actions or actions_mod.local(ws, environ)
    if dry_run:
        return dict(show(ws, case_id, actions=actions), state="dry-run")
    # Q4: never when unattended, even with an inbox go. Before anything else.
    unattended.refuse_if_set("filing an issue", environ)
    stages._human(source, who, "filing an issue", environ)
    q = _q(ws)
    case = q.get(case_id)
    a = case.get("action") or {}
    if a.get("filed"):
        return {"state": "already", "filed": a["filed"], "case": case}
    stages._need(case, "action")
    if a.get("route") not in actions_mod.FILED:
        raise ActionError(f"{case_id}'s action is a {a.get('route')}, not an issue")
    path = ws / a["file"]
    if stages._sha(path) != a["sha256"]:
        raise ActionError(f"{path} changed since its card was made; run `ascender case action "
                          f"{case_id}` again and get a new go")
    doc = parse_issue(path.read_text(encoding="utf-8"))
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    appr = appr or approvals_mod.local(ws, tools, environ)
    facts = appr.check_go(case, ws / a["study"], "issue", path, item=item, quote=quote,
                          who=who, source=source)
    fp = doc["fingerprint"]
    found = actions.find_filed(doc["repo"], fp, case_id=case_id)
    appr.use_go(case, facts, for_what=f"filing the {a['route']} of {case_id}")
    at = ledger.now_text()
    case = q.get(case_id)
    approved = {"who": facts["who"], "source": facts["source"], "at": at,
                "short_code": facts["short_code"], "item_id": facts.get("item_id")}
    case["action"]["approved"] = approved
    case["approvals"].append(dict(approved, kind="issue"))
    evs = [_ev("action-approved", case, who=facts["who"], source=facts["source"], at=at,
               detail={"route": a["route"], "sha256": a["sha256"],
                       "short_code": facts["short_code"], "item_id": facts.get("item_id")})]
    if found:
        f = found[0]
        filed = {"repo": doc["repo"], "fingerprint": fp, "url": f.get("url"),
                 "number": f.get("number"), "title": f.get("title"), "found_existing": True,
                 "where": f.get("where"), "at": at, "who": facts["who"]}
    else:
        body_file = action_dir(ws, case_id) / BODY
        files.atomic_write_text(body_file, doc["body"])
        q.save(case)
        q.add_events(case_id, evs)
        evs = []
        try:
            got = actions.file_issue(doc["repo"], doc["title"], body_file)
        except (github.GitHubError, github.NotAllowed, OSError) as exc:
            case["action"].setdefault("attempts", []).append({"at": at, "error": str(exc)})
            q.save(case)
            q.add_events(case_id, [_ev("filing-failed", case, who=facts["who"],
                                       source=facts["source"], at=ledger.now_text(),
                                       detail={"repo": doc["repo"], "error": str(exc),
                                               "fingerprint": fp})])
            raise ActionError(f"not filed: {exc}. The go is used; the next try searches for "
                              "the marker first, and needs a new go.") from None
        filed = {"repo": doc["repo"], "fingerprint": fp, "url": got["url"],
                 "number": got.get("number"), "title": doc["title"], "found_existing": False,
                 "where": "github", "at": at, "who": facts["who"]}
    case["action"]["filed"] = filed
    evs.append(_ev("filed", case, who=facts["who"], source=facts["source"], at=at,
                   key=["filed", doc["repo"], fp], detail=filed))
    q.save(case)
    q.add_events(case_id, evs)
    what = "found already filed" if filed["found_existing"] else "filed"
    notes = _close(ws, q.get(case_id), as_="filed",
                   reason=f"{a['route']} {what}: {filed['url']}", who=facts["who"],
                   source=facts["source"], tools=tools, at=at)
    return {"state": "found" if filed["found_existing"] else "filed", "filed": filed,
            "checkouts": notes, "case": q.get(case_id)}


def decline_issue(ws: Path, case_id: str, *, who: str, source: str, note: Optional[str],
                  item: Optional[str] = None,
                  environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner's `no` on an issue's go: recorded, the case stays at Action
    for a new draft, or the owner rejects the action."""
    stages._human(source, who, "a no on an issue", environ)
    q = _q(ws)
    case = q.get(case_id)
    stages._need(case, "action")
    a = case.get("action") or {}
    at = ledger.now_text()
    case["action"].setdefault("rejected", []).append(
        {"who": who, "source": source, "at": at, "note": note, "sha256": a.get("sha256"),
         "item_id": item})
    q.save(case)
    q.add_events(case_id, [_ev("action-rejected", case, who=who, source=source, at=at,
                               detail={"route": a.get("route"), "sha256": a.get("sha256"),
                                       "note": note, "item_id": item, "closes": False})])
    return {"state": "declined", "case": case}


# --------------------------------------------------------------------------- #
# The owner's choice on an action: approved, shipped, rejected
# --------------------------------------------------------------------------- #


def parse_day(day: Optional[str]) -> str:
    """The day a hand-off shipped (YYYY-MM-DD, a real day); ActionError
    otherwise. The page checks it before it records anything."""
    return _parse_day(day)


def _parse_day(day: Optional[str]) -> str:
    d = str(day or "").strip()
    if not _DAY.match(d):
        raise ActionError("shipped: give the day it shipped (YYYY-MM-DD)")
    try:
        date.fromisoformat(d)
    except ValueError:
        raise ActionError(f"shipped: {d!r} is not a day") from None
    return d


def choose(ws: Path, case_id: str, choice: str, *, who: str, source: str,
           day: Optional[str] = None, note: Optional[str] = None, item: Optional[str] = None,
           tools: Optional[tools_mod.StudyTools] = None,
           actions: Optional[actions_mod.LocalActions] = None,
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    if choice not in CHOICES:
        raise ActionError(f"choice is one of {CHOICES}")
    stages._human(source, who, f"an action choice ({choice})", environ)
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    stages._need(case, "action")
    a = case.get("action") or {}
    route = a.get("route")
    at = ledger.now_text()
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    actions = actions or actions_mod.local(ws, environ)
    who = who.strip()
    if choice == "rejected":
        if not str(note or "").strip():
            raise ActionError("rejected: say why (--note)")
        case["action"].setdefault("rejected", []).append(
            {"who": who, "source": source, "at": at, "note": note, "item_id": item,
             "sha256": a.get("sha256")})
        q.save(case)
        q.add_events(case_id, [_ev("action-rejected", case, who=who, source=source, at=at,
                                   detail={"route": route, "note": note, "item_id": item,
                                           "sha256": a.get("sha256"), "closes": True})])
        _spend_items(ws, case, except_=item, result=f"the owner rejected the {route}")
        notes = _close(ws, q.get(case_id), as_="rejected", reason=f"{who}: {note}", who=who,
                       source=source, tools=tools, at=at)
        return {"state": "rejected", "checkouts": notes, "case": q.get(case_id)}
    if route != "handoff":
        raise ActionError(f"an {route} is approved by its go (`ascender case file {case_id}`),"
                          " not by this choice")
    evs = []
    if not a.get("approved"):
        case["action"]["approved"] = {"who": who, "source": source, "at": at, "item_id": item}
        evs.append(_ev("action-approved", case, who=who, source=source, at=at,
                       detail={"route": route, "sha256": a.get("sha256"), "item_id": item,
                               "note": note}))
    if choice == "approved":
        if not evs:
            return {"state": "already", "case": case}
        q.save(case)
        q.add_events(case_id, evs)
        _spend_items(ws, case, except_=item, result="the owner passed the hand-off on")
        path = actions.hand_off(case, ws / a["file"], day=at[:10], by=f"after {who}'s "
                                "approval", approved=True)
        case = q.get(case_id)
        case["action"]["item_id"] = path.stem
        q.save(case)
        return {"state": "approved", "item_id": path.stem, "case": case}
    shipped = _parse_day(day)
    due = (date.fromisoformat(shipped) + timedelta(days=FOLLOW_UP_DAYS)).isoformat()
    case["action"]["shipped"] = {"day": shipped, "who": who, "source": source, "at": at,
                                 "note": note, "item_id": item}
    entry = {"kind": "follow-up", "on": due, "why": f"the change shipped on {shipped}; "
             "check the real numbers against the predicted gain", "noted": False}
    if not any(d.get("kind") == "follow-up" and d.get("on") == due for d in case["due"]):
        case["due"].append(entry)
    evs.append(_ev("shipped", case, who=who, source=source, at=at,
                   detail={"day": shipped, "follow_up_on": due, "note": note,
                           "item_id": item}))
    ev = stages._stage(ws, case, "follow-up", by=who, source=source, at=at,
                       why=f"shipped on {shipped}; follow-up due {due}")
    q.save(case)
    q.add_events(case_id, evs + ([ev] if ev else []))
    _spend_items(ws, case, except_=item, result=f"shipped on {shipped}")
    return {"state": "shipped", "follow_up_on": due, "case": case}


def _spend_items(ws: Path, case: Mapping[str, Any], *, except_: Optional[str],
                 result: str) -> None:
    """The case's open hand-off and issue items are spent once the owner
    chose (in chat or another item)."""
    for it in inbox.items(ws):
        if it.get("case_id") != case["case_id"] or it.get("kind") not in ("handoff",
                                                                          "issue-approval"):
            continue
        if it["item_id"] == except_ or it["item_id"] in inbox.handled(ws):
            continue
        if inbox.status(ws, it) == "open":
            inbox.mark_handled(ws, it["item_id"], by="ascender case act", result=result,
                               answer_digest=None)


# --------------------------------------------------------------------------- #
# The owner's judge of a follow-up, and tidying checkouts after a close
# --------------------------------------------------------------------------- #


def judge(ws: Path, case_id: str, choice: str, *, who: str, source: str,
          day: Optional[str] = None, note: Optional[str] = None, item: Optional[str] = None,
          tools: Optional[tools_mod.StudyTools] = None,
          environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """held, not-held or check-again, on a case at Follow-up."""
    from ascender.cases import followup
    if choice not in followup.JUDGE:
        raise ActionError(f"choice is one of {followup.JUDGE}")
    stages._human(source, who, f"a follow-up judge ({choice})", environ)
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    stages._need(case, "follow-up")
    at = ledger.now_text()
    who = who.strip()
    if choice == "check-again":
        d = str(day or "").strip()
        if not _DAY.match(d):
            raise ActionError("check-again: give the day to check again (YYYY-MM-DD)")
        _parse_day(d)
    fu = case.get("follow_up") or {}
    case["follow_up"] = dict(fu, judged={"choice": choice, "who": who, "source": source,
                                         "at": at, "note": note, "item_id": item,
                                         "day": day})
    ev = _ev("follow-up", case, who=who, source=source, at=at,
             key=["judge", choice, item, at],
             detail={"judge": choice, "note": note, "item_id": item, "day": day})
    asked = fu.get("item_id")
    if asked and asked != item and asked not in inbox.handled(ws):
        inbox.mark_handled(ws, asked, by="ascender case follow-up",
                           result=f"{who} judged it in {source}: {choice}", answer_digest=None)
    if choice == "check-again":
        if not any(x.get("kind") == "follow-up" and x.get("on") == day and not x.get("noted")
                   for x in case["due"]):
            case["due"].append({"kind": "follow-up", "on": day, "noted": False,
                                "why": f"{who} asked to check again"})
        q.save(case)
        q.add_events(case_id, [ev])
        return {"state": "check-again", "on": day, "case": case}
    q.save(case)
    q.add_events(case_id, [ev])
    m = fu.get("measured") or {
        "gain": {"held": None, "why": "not measured"}, "side_effects": [],
        "shipped": ((case.get("action") or {}).get("shipped") or {}).get("day")}
    res = followup.finish(ws, case, m, choice, day=day or at[:10], who=who, source=source,
                          at=at, note=note)
    notes = tidy(ws, case_id, by=who, tools=tools, environ=environ)
    return dict(res, state="closed", checkouts=notes, case=q.get(case_id))


def tidy(ws: Path, case_id: str, *, by: str, tools: Optional[tools_mod.StudyTools] = None,
         environ: Optional[Mapping[str, str]] = None) -> list[str]:
    """Remove a closed case's checkouts that groundwork says are safe to
    remove (A19). A close made by the tick keeps them; this removes them
    later. Safe to run twice."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    if case["status"] != "closed":
        raise ActionError(f"{case_id} is still in progress; its checkouts are removed when "
                          "it is done")
    if not [c for c in list(case.get("checkouts") or []) + list(case.get("extra_checkouts")
                                                             or []) if not c.get("removed")]:
        return []
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    try:
        notes, evs = stages.remove_checkouts(ws, case, tools=tools, by=by)
    except tools_mod.ToolError as exc:
        return [f"checkouts kept: groundwork can't tell they are safe to remove ({exc})"]
    q.save(case)
    q.add_events(case_id, evs)
    return notes
