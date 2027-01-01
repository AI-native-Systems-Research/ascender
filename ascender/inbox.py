"""The inbox: items for the owner (Phase 3), and reading their answers (Phase 4).

An inbox item is one question for the owner, written when the loop runs
while nobody is there. Each item is a file `inbox/<item-id>.md`: a header
(`---`, one `key: <JSON value>` line per field, `---`; JSON is also YAML, so
any YAML reader can read it), then the question in plain words, then how to
answer. Items written before the merge with groundwork have a YAML header
(`yaml.safe_dump`); they are read as they are.

The owner answers in a separate file, `inbox/answers/<item-id>.yaml`, from
their own editor:

    choice: <one of the item's choices>
    who: <your name>
    note: <optional>

Ascender never writes in `inbox/answers/`, and no agent session may either
(A3). This module builds the path to show it, and reads what the owner
wrote there (Phase 4); a test proves no code writes there.

The owner may also answer live, with no answer file: in chat
(`ascender inbox answer`) or on the case page (`ascender ui`). Both go
through ascender.cases.apply.answer, which acts on the answer at once and
marks the item handled; a go then needs the item's short code typed in.

Approval items (a launch, a plan, a draft answer, an issue, a rung 3
hand-off) are written by the investigation runtime with this module's
`render_item`, with a card and a short code; the owner's answer to those
adds `item:` and `code:` lines, and the runtime's own check reads it with
this module's parser and `check_answer` (ascender.seams.approvals). Before
the merge the runtime had its own copy of this module; there is one now.
A change to cluster.yaml (`cluster-change`, ascender.cluster_change) is a
go card rendered the same way, written and checked by Ascender itself.

The answer file holds `key: value` lines and nothing else, read by one
strict reader (`parse_answer`): unknown keys, repeated keys, text after a
quoted value and any line that is not `key: value` (a ``` fence too) are
refused, and every value stays text (a YAML reader would turn a code made
only of digits into a number). An answer to an item with the old YAML
header is read as Ascender read it before the merge: ``` fence lines are
skipped and text after a quoted value is ignored (decision 5: what is
already written stays readable). `who:` must name a person (not empty, not
`<...>`, not tick, agent or ascender), for every kind.

An item is `open` until its answer file exists, `answered` once it does,
and `handled` once Ascender has acted on the answer: `inbox/handled.json`
records when, by which command, and what came of it. Acting twice on one
answer is refused. Checking an item, acting on it and marking it handled
happen under one lock on the inbox folder (`locked`), so two processes
answering the same item act on it once (issue #427).

Writing is safe to run twice: an item's ID comes from its day, its kind and
what it is about, and an item that exists is left as it is.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence

from ascender import ledger
from detectors.core import files

INBOX = "inbox"
ANSWERS = "answers"
SCHEMA = "inbox-item/1"
#: Phase 3's own kinds; Phase 5's change signals (change-recheck, metric-change,
#: pool-change, epp-rollout) and the staleness pause of an open case; and the owner's goes on a launch, a plan, a draft
#: answer and an issue. `launch-approval` is the name groundwork's runtime
#: gives its own launch item (same `inbox-item/1` header), so both agree.
#: Phase 4 adds a blind spot (a value the case needs that was not collected,
#: or was only inferred) and the hand-score (the eleven rows, filled in the
#: study's hand-score.md). `rung3-approval` is groundwork's G6 go item.
#: Phase 5's code-diff review (ascender.codereview) adds `code-review`: what
#: the review of a new llm-d or vLLM version is missing, or the agent's draft.
#: Phase 7 adds `rung3-results`: after the rung 3 go, the owner says the
#: test run's results are ready (and where), or that none will come.
#: Phase 8 adds the owner's approval of a draft fact (`fact-approval`), of a
#: draft rule (`rule-approval`) and of a rule proposed for the generic
#: library (`rule-promotion`); each names the draft's sha256. The owner's
#: change to an existing rule's fit for one pool (on, off, its levels) is
#: `rule-change` (ascender.rules.change), named the same way. `try-again`
#: (2026-12-02) asks at a "can't tell" verdict whether the owner knows what
#: is missing, whether to try again, or to end the finding. A change to
#: cluster.yaml (ascender.cluster_change) is the owner's go, `cluster-change`
#: (owner, 2026-12-02): a card with a short code, like a launch; it names no
#: finding, and Ascender checks it itself (not the investigation runtime).
#: `setup` (cheap-step rules, phase 1): Ascender can't do a step until
#: something on the host or in its access changes (a metrics key missing
#: from the session, a tool or a login). It is not a question: its one
#: choice is `fixed`, and answering it runs the preflight again
#: (ascender.preflight). It names no finding; its text lists those that wait.
#: `checks-review` (issue #192) asks once which of the six new checks open
#: findings (ascender.checks_review).
#: `rule-lint` (issue #414): a rule the daily run left out on every pool
#: because its rule file fails the lint. One card per rule, not per pool or
#: day; nothing to choose, and it closes by itself once the rule runs again
#: (ascender.rule_lint).
#: `no-effect` and `waste-goal` (#494) are the questions for a finding with
#: no goal and for a pool's waste flags while nobody has said whether waste
#: is a goal there (ascender.cases.no_goal).
#: `pool-onboarding` (issue #423) says what a pool that joined after setup
#: still needs, once its fit and cost model are drafted
#: (ascender.rules.early_refit).
KINDS = ("traffic-stop", "merge-offer", "which-case", "grouping-unsure", "due",
         "goal-not-known",
         "change-recheck", "metric-change", "pool-change", "epp-rollout", "staleness",
         "launch-approval", "plan-approval", "draft-approval", "issue-approval",
         "rung3-approval", "blind-spot", "hand-score", "code-review", "objective-change",
         "handoff", "follow-up", "rung3-results", "fact-approval", "rule-approval",
         "rule-promotion", "rule-change", "try-again", "cluster-change", "baselines-update",
         "early-refit", "setup", "checks-review", "rule-lint", "no-effect",
         "waste-goal", "pool-onboarding")
#: Go kinds: a card with a short code; the answer is `go` with that code.
#: All but `cluster-change` are checked by groundwork's runtime, not read
#: here; `cluster-change` by ascender.cluster_change.
GO_KINDS = ("launch-approval", "plan-approval", "draft-approval", "issue-approval",
            "rung3-approval", "cluster-change")
HANDLED = "handled.json"
#: Keys an answer file may hold. Every value is read as text.
ANSWER_KEYS = ("item", "choice", "code", "who", "note", "value")
MAX_ANSWER_BYTES = 4096


class InboxError(ValueError):
    pass


def inbox_dir(workspace: Path) -> Path:
    return Path(workspace) / INBOX


def answers_dir(workspace: Path) -> Path:
    """Where the owner writes answers. Shown in items; never written here."""
    return inbox_dir(workspace) / ANSWERS


def item_id(day: str, kind: str, key: Any) -> str:
    digest = hashlib.sha256(json.dumps([kind, key], sort_keys=True).encode("utf-8")).hexdigest()
    return f"{day}-{kind}-{digest[:8]}"


def _safe_target(workspace: Path, path: Path) -> Path:
    path = Path(path).resolve()
    answers = answers_dir(workspace).resolve()
    if path == answers or answers in path.parents:
        raise InboxError(f"refused: {path} is in {answers}, where only the owner writes")
    return path


def render_header(head: Mapping[str, Any]) -> list[str]:
    """The item header: `---`, one `key: <JSON value>` line per field, `---`."""
    return ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in head.items()] \
        + ["---"]


def json_header(text: str) -> bool:
    """True when an item's header is the one-JSON-value-per-line form (every
    item since the merge, and every runtime item); False for the YAML header
    Ascender wrote before."""
    if not text.startswith("---\n"):
        return False
    head = text[4:].split("\n---\n", 1)[0]
    for line in head.split("\n"):
        k, sep, v = line.partition(": ")
        if not sep or not k or not k.replace("_", "").isalnum():
            return False
        try:
            json.loads(v)
        except ValueError:
            return False
    return True


def read_item(path: Path) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise InboxError(f"{path}: not an inbox item")
    _, head, _body = text.split("---\n", 2)
    import yaml   # here, not at the top: the runtime imports this module with the stdlib only
    return yaml.safe_load(head) or {}


def _yaml_error() -> type:
    import yaml
    return yaml.YAMLError


def items(workspace: Path) -> list[dict[str, Any]]:
    d = inbox_dir(workspace)
    out = []
    for p in sorted(d.glob("*.md")) if d.is_dir() else []:
        try:
            out.append(dict(read_item(p), path=str(p)))
        except (InboxError, _yaml_error()):
            continue
    return out


#: An item's first line names its finding (findings guide design, owner
#: 2026-11-25, "Inbox items: each names its finding in its first line").
FINDING_HEADING = 'Finding "{title}" ({case_id}): {text}'
FINDING_HEADING_NO_TITLE = "Finding {case_id}: {text}"
#: A finding's title is cut to this many characters in a heading.
MAX_HEADING_TITLE = 120


def _heading_part(text: Any, limit: int) -> str:
    s = " ".join(str(text or "").split())
    for b in _OTHER_BREAKS:
        s = s.replace(b, " ")
    return s if len(s) <= limit else s[:limit - 3].rstrip() + "..."


def heading_title(finding_title: Any) -> str:
    """A finding's title as a heading shows it: one line, cut at
    MAX_HEADING_TITLE characters. Empty when there is none."""
    return _heading_part(finding_title, MAX_HEADING_TITLE)


def finding_heading(case_id: str, finding_title: Optional[str], text: str) -> str:
    """The item's heading (its first line after the header) for an item
    about one finding: 'Finding "<title>" (<case_id>): <text>'. With no
    title known: 'Finding <case_id>: <text>'. One line."""
    t = heading_title(finding_title)
    text = _heading_part(text, 400)
    if t:
        return FINDING_HEADING.format(title=t, case_id=case_id, text=text)
    return FINDING_HEADING_NO_TITLE.format(case_id=case_id, text=text)


def finding_title(workspace: Path, case_id: Optional[str]) -> Optional[str]:
    """The finding's title from cases/<id>/case.json; None when there is
    no such finding or it can't be read (stdlib only: the runtime imports
    this module)."""
    if not case_id or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$", str(case_id)):
        return None
    p = Path(workspace) / "cases" / str(case_id) / "case.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    t = doc.get("title") if isinstance(doc, dict) else None
    return str(t) if isinstance(t, str) and t.strip() else None


def write_item(workspace: Path, *, day: str, kind: str, key: Any, title: str, body: str,
               choices: Sequence[Mapping[str, str]], cluster_id: str, pool_id: str,
               case_id: Optional[str] = None, refs: Iterable[str] = (),
               created_by: str = "ascender tick", at: Optional[str] = None,
               header: Optional[Mapping[str, Any]] = None, replace: bool = False,
               value_hint: Optional[str] = None) -> tuple[Path, bool]:
    """(path, written). An item with the same ID is left as it is.

    With `case_id`, the heading names the finding first
    (`finding_heading`, the title read from its case.json), so `title`
    says only what is asked: do not repeat the finding's ID or title in it.
    An item with no finding keeps `title` as given.

    `header`: more fields for the item's header (a lower-case key the
    writer does not set itself). `replace`: an item with the same ID that
    still waits on the owner (no answer file, not handled) is written
    again with this text, keeping when it was made; one the owner answered
    is left as it is. Only for an item that is not a go: a go card is
    locked to its bytes.

    `value_hint`: the form of the answer's `value:` line, shown in the
    answer template as one commented line after `choice:` (the reader skips
    it until the owner takes the `#` away). A hint that is not one line is
    refused."""
    if kind not in KINDS:
        raise InboxError(f"kind must be one of {KINDS}, not {kind!r}")
    if not choices:
        raise InboxError("an inbox item needs at least one choice")
    if replace and kind in GO_KINDS:
        raise InboxError("a go item is never written again: its go is locked to its bytes")
    if value_hint is not None and (kind in GO_KINDS or "\n" in value_hint
                                   or "\r" in value_hint):
        raise InboxError("a value hint is one line, and a go item takes no value")
    iid = item_id(day, kind, key)
    path = _safe_target(workspace, inbox_dir(workspace) / f"{iid}.md")
    if path.is_file():
        if not replace or status(workspace, {"item_id": iid}) != "open":
            return path, False
        at = str(read_item(path).get("created_at") or "") or at
    answer = answers_dir(workspace) / f"{iid}.yaml"
    head = {"schema": SCHEMA, "item_id": iid, "kind": kind, "day": day,
            "cluster_id": cluster_id, "pool_id": pool_id, "case_id": case_id,
            "created_at": at or ledger.now_text(), "created_by": created_by,
            "choices": [str(c["choice"]) for c in choices], "refs": list(refs),
            "answer_file": str(answer.relative_to(Path(workspace)))}
    for k, v in (header or {}).items():
        if k in head or not HEADER_KEY_RE.match(str(k)):
            raise InboxError(f"header field {k!r}: the writer sets it, or it is not a "
                             "lower-case key")
        head[str(k)] = v
    heading = (finding_heading(str(case_id), finding_title(workspace, case_id), title)
               if case_id else title)
    lines = render_header(head) + [f"# {heading}", "", body.rstrip(), "", "## Choices", ""]
    for c in choices:
        lines.append(f"- `{c['choice']}`: {c['means']}")
    lines += ["", "## How to answer", "",
              f"Write your answer in `{head['answer_file']}`, from your own editor:", "",
              "```yaml", f"item: {iid}",
              f"choice: {choices[0]['choice']}    # one of: "
              + ", ".join(str(c["choice"]) for c in choices),
              *([f"# value: {value_hint}"] if value_hint else []),
              "who: <your name>", "note: <optional>", "```", "",
              "Write only the lines between the ``` marks.", "",
              "No agent writes that file. Ascender reads it the next time a session runs "
              "`ascender inbox apply`. You can also answer on the page "
              f"(`ascender ui`), or in chat (`ascender inbox answer {iid}`, which the "
              "ascender-guide and ascender-inbox skills run for you).", ""]
    files.atomic_write_text(path, "\n".join(lines))
    return path, True


# --------------------------------------------------------------------------- #
# Reading answers (Phase 4)
# --------------------------------------------------------------------------- #

_LINE = re.compile(r"^([a-z]+):(.*)$")


def answer_path(workspace: Path, iid: str) -> Path:
    return answers_dir(workspace) / f"{iid}.yaml"


def _regular(path: Path, what: str) -> bytes:
    return read_regular(path, what, MAX_ANSWER_BYTES)


def read_regular(path: Path, what: str, limit: Optional[int] = None) -> bytes:
    """A regular file's bytes. A symlink, or a symlinked parent folder (the
    answers folder), is refused: it could point at a file an agent may
    write. Over `limit` bytes: refused."""
    path = Path(path)
    for p in (path, path.parent):
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            raise InboxError(f"{what} {path} does not exist") from None
        if stat.S_ISLNK(st.st_mode):
            raise InboxError(f"{what} {p} is a symlink; refused")
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise InboxError(f"{what} {path} is not a regular file")
    data = path.read_bytes()
    if limit is not None and len(data) > limit:
        raise InboxError(f"{what} {path} is over {limit} bytes")
    return data


def _value(raw: str, *, old_item: bool = False) -> str:
    v = raw.strip()
    if v[:1] in ("'", '"'):
        end = v.find(v[0], 1)
        if end < 0:
            raise InboxError("an answer value has an opening quote and no closing one")
        rest = v[end + 1:].strip()
        if rest and not rest.startswith("#") and not old_item:
            raise InboxError("text after a quoted answer value")
        return v[1:end]
    # A comment starts at a '#' at the start or after a space.
    m = re.search(r"(^|\s)#", v)
    return (v[:m.start()] if m else v).strip()


def parse_answer(data: bytes, *, old_item: bool = False) -> dict[str, str]:
    """The answer file's fields: `key: value` lines only (see the module
    docstring). `old_item`: the answer is to an item with the old YAML
    header, read as before the merge (``` fences skipped, text after a
    quoted value ignored)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise InboxError("the answer file is not UTF-8 text") from None
    out: dict[str, str] = {}
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#") or (old_item and s.startswith("```")):
            continue
        m = _LINE.match(s)
        if not m:
            raise InboxError(f"answer line {n}: not `key: value`")
        key = m.group(1)
        if key not in ANSWER_KEYS:
            raise InboxError(f"answer line {n}: unknown key {key!r} "
                             f"(allowed: {', '.join(ANSWER_KEYS)})")
        if key in out:
            raise InboxError(f"answer line {n}: {key!r} is given twice")
        out[key] = _value(m.group(2), old_item=old_item)
    return out


def render_answer(fields: Mapping[str, Optional[str]]) -> bytes:
    """An answer as the owner would write it in its answer file: one
    `key: value` line per field, in ANSWER_KEYS order (None is left out).
    Used for an answer given live (in chat or on the case page), which is
    kept as these lines and read back with `parse_answer`, so it meets the
    same rules as a file. A value that is not one line, or that the reader
    would not read back as given, is refused."""
    extra = sorted(k for k in fields if k not in ANSWER_KEYS)
    if extra:
        raise InboxError(f"an answer holds no {', '.join(extra)}")
    lines = []
    for k in ANSWER_KEYS:
        v = fields.get(k)
        if v is None:
            continue
        v = str(v)
        if "\n" in v or "\r" in v or any(c in v for c in _OTHER_BREAKS):
            raise InboxError(f"the answer's {k} must be one line")
        plain = v.strip() == v and v[:1] not in ("'", '"') and not re.search(r"(^|\s)#", v)
        if plain:
            lines.append(f"{k}: {v}")
        elif '"' not in v:
            lines.append(f'{k}: "{v}"')
        elif "'" not in v:
            lines.append(f"{k}: '{v}'")
        else:
            raise InboxError(f"the answer's {k} holds both kinds of quote")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    if len(data) > MAX_ANSWER_BYTES:
        raise InboxError(f"the answer is over {MAX_ANSWER_BYTES} bytes")
    back = parse_answer(data)
    want = {k: str(v) for k, v in fields.items() if v is not None}
    if back != want:
        raise InboxError("the answer would not read back as given")
    return data


def check_who(who: Optional[str]) -> str:
    """The person an answer names; refused when it names nobody."""
    who = (who or "").strip()
    if not who or who.startswith("<"):
        raise InboxError("the answer has no `who:`: name the person who chose")
    if who.lower() in ("tick", "agent", "ascender"):
        raise InboxError(f"`who: {who}` is not a person")
    return who


def is_old_item(path: Path) -> bool:
    """An item written before the merge, with Ascender's YAML header."""
    return not json_header(Path(path).read_text(encoding="utf-8"))


def find_item(workspace: Path, iid: str) -> dict[str, Any]:
    p = inbox_dir(workspace) / f"{iid}.md"
    if not p.is_file():
        raise InboxError(f"no inbox item {iid!r} (looked for {p})")
    return dict(read_item(p), path=str(p))


def read_answer(workspace: Path, iid: str) -> Optional[dict[str, Any]]:
    """The owner's answer to an item that is not a go, checked; None when
    there is no answer yet. A go item's answer is checked by the runtime."""
    item = find_item(workspace, iid)
    path = answer_path(workspace, iid)
    if not os.path.lexists(path):
        return None
    data = _regular(path, "answer")
    fields = parse_answer(data, old_item=is_old_item(item["path"]))
    if fields.get("item") and fields["item"] != iid:
        raise InboxError(f"the answer is for item {fields['item']!r}, not {iid!r}")
    who = check_who(fields.get("who"))
    choice = (fields.get("choice") or "").strip()
    allowed = [str(c) for c in item.get("choices") or []]
    if item.get("kind") == "grouping-unsure":
        # The same choices as chat and the page: a card written before
        # watch-only was added still offers it (issue #517).
        from ascender.cases import group
        allowed = group.unsure_choices(item)
    if item.get("kind") not in GO_KINDS and choice not in allowed:
        raise InboxError(f"the answer's choice {choice!r} is not one of {allowed}")
    return {"item_id": iid, "kind": item.get("kind"), "case_id": item.get("case_id"),
            "choice": choice, "who": who, "note": fields.get("note") or None,
            "value": fields.get("value") or None,
            "answer_digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "fields": fields}


def answer_text(workspace: Path, iid: str) -> Optional[str]:
    """The owner's answer file as text, to show it; None when there is none.
    The same checks as reading it (no symlink, a regular file, not too big)."""
    path = answer_path(workspace, iid)
    if not os.path.lexists(path):
        return None
    return _regular(path, "answer").decode("utf-8", errors="replace")


def item_digest(item: Mapping[str, Any]) -> str:
    """The sha256 of an item's file as it is now (hex, as the page's). `inbox
    show --json` gives it, and `inbox answer --seen` refuses an item whose
    file no longer has it: the answer is tied to the card the owner saw."""
    return hashlib.sha256(Path(str(item["path"])).read_bytes()).hexdigest()


def item_text(item: Mapping[str, Any]) -> str:
    """An item's words: everything after its YAML header."""
    text = Path(str(item["path"])).read_text(encoding="utf-8")
    parts = text.split("---\n", 2)
    return parts[2] if len(parts) == 3 else text


def handled(workspace: Path) -> dict[str, dict[str, Any]]:
    p = inbox_dir(workspace) / HANDLED
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


@contextlib.contextmanager
def locked(workspace: Path) -> Iterator[None]:
    """An exclusive lock on the inbox folder (issue #427): held while an
    answer is checked, acted on and its item marked handled (cases/apply's
    `answer` and `apply`, so chat and the page too), and by every
    `mark_handled`, so two processes answering the same item act on it
    once and no handled row is lost. It is a flock on the folder, as
    cases/store.locked, because each write swaps handled.json itself. The
    same thread may take it again inside; other threads and processes wait.
    Take it before the cases/ or rules/ lock, never inside one."""
    with files.folder_locked(inbox_dir(workspace)):
        yield


def mark_handled(workspace: Path, iid: str, *, by: str, result: str,
                 answer_digest: Optional[str], at: Optional[str] = None) -> bool:
    """Record that an answer was acted on. False (and nothing written) when
    the same answer was already handled; a different answer to a handled
    item is refused. handled.json is read and written back under `locked`."""
    with locked(workspace):
        rows = handled(workspace)
        old = rows.get(iid)
        if old is not None:
            if old.get("answer_digest") == answer_digest:
                return False
            raise InboxError(f"item {iid} was already acted on (by {old.get('by')} at "
                             f"{old.get('at')}); a changed answer is not acted on again")
        rows[iid] = {"at": at or ledger.now_text(), "by": by, "result": result,
                     "answer_digest": answer_digest}
        files.atomic_write_text(_safe_target(workspace, inbox_dir(workspace) / HANDLED),
                                json.dumps(rows, indent=1, sort_keys=True) + "\n")
        return True


def status(workspace: Path, item: Mapping[str, Any]) -> str:
    iid = str(item["item_id"])
    if iid in handled(workspace):
        return "handled"
    if os.path.lexists(answer_path(workspace, iid)):
        return "answered"
    return "open"


def walk(workspace: Path) -> list[dict[str, Any]]:
    """Every item with its state, the ones that need the owner first."""
    order = {"answered": 0, "open": 1, "handled": 2}
    out = [dict(it, state=status(workspace, it)) for it in items(workspace)]
    return sorted(out, key=lambda it: (order[it["state"]], str(it.get("day")),
                                       str(it["item_id"])))


# --------------------------------------------------------------------------- #
# Approval items: the investigation runtime's go cards (Ascender plan G2, G3)
# --------------------------------------------------------------------------- #
#
# The runtime writes one approval card per go as an item in this inbox, and
# checks the owner's answer itself: the item must be unchanged down to the
# last character, the code must be the card's, and the answer must be a go
# for this item. It never writes in `answers/`. Before the merge this was
# the runtime's own inbox module (same format, same rules).

ITEM_SCHEMA = SCHEMA
CREATED_BY_RUNTIME = "investigation runtime"
REQUIRED_GO_KEYS = ("item", "choice", "code", "who")
#: The keys a go answer may hold (no `value`: a go carries no value).
GO_ANSWER_KEYS = ("item", "choice", "code", "who", "note")
#: Line breaks other than \n and \r that str.splitlines() also splits on.
_OTHER_BREAKS = ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")
GO = "go"
#: Header fields the runtime owns; --header may not set them.
RESERVED = ("schema", "item_id", "kind", "day", "created_at", "created_by",
            "choices", "refs", "answer_file", "short_code")
HEADER_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def sha256_hex(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def today() -> str:
    return ledger.now_text()[:10]


def answer_rel(inbox: Path, iid: str) -> str:
    """The answer file's path as the item names it: relative to the folder
    that holds the inbox, like `inbox/answers/<id>.yaml`."""
    return f"{Path(inbox).name}/{ANSWERS}/{iid}.yaml"


def answer_path_in(inbox: Path, iid: str) -> Path:
    """The answer file of item `iid` in the inbox folder `inbox`."""
    return Path(inbox) / ANSWERS / f"{iid}.yaml"


def parse_headers(pairs: Optional[Sequence[str]]) -> dict[str, str]:
    """--header KEY=VALUE pairs: extra text fields for the item's header
    (for example the case, pool and cluster a caller tracks)."""
    out: dict[str, str] = {}
    for p in pairs or []:
        k, sep, v = p.partition("=")
        if not sep or not HEADER_KEY_RE.match(k):
            raise InboxError(f"--header {p!r}: give KEY=VALUE with a lower-case key")
        if k in RESERVED:
            raise InboxError(f"--header {k}: the runtime writes that field itself")
        if k in out:
            raise InboxError(f"--header {k}: given twice")
        if "\n" in v or "\r" in v or any(c in v for c in _OTHER_BREAKS):
            raise InboxError(f"--header {k}: one line only")
        out[k] = v
    return out


def answer_block(iid: str, *, choice_hint: str) -> list[str]:
    return ["```yaml",
            f"item: {iid}",
            f"choice:     # write `{GO}` {choice_hint}",
            "code:       # the short code from the card above",
            "who:        # your name",
            "```"]


def render_item(*, iid: str, kind: str, day: str, title: str, card: str,
                code: str, inbox: Path, refs: list[str], header: Mapping[str, Any],
                approves: str, created_at: Optional[str] = None) -> str:
    """The whole approval item file. `card` is copied in exactly as given.
    Its bytes must stay exactly as they are: the runtime rebuilds an item to
    check it, so a change here would refuse every item already written."""
    head: dict[str, Any] = {
        "schema": ITEM_SCHEMA, "item_id": iid, "kind": kind, "day": day,
        "created_at": created_at or ledger.now_text(), "created_by": CREATED_BY_RUNTIME,
        "choices": [GO], "refs": list(refs), "answer_file": answer_rel(inbox, iid),
        "short_code": code,
    }
    head.update(header)
    lines = render_header(head) + [f"# {title}", ""]
    tail = ["", "## How to answer", "",
            f"Write your answer in `{head['answer_file']}`, from your own editor:", ""]
    tail += answer_block(iid, choice_hint=approves)
    tail += ["",
             "To say no, write `choice: no`, or leave the file out. "
             "Only you write that file; no agent may.",
             "",
             "The runtime accepts the answer only if this item is unchanged, "
             "down to the last character, the code is this card's, and the "
             "answer was not used before.", ""]
    return "\n".join(lines) + "\n" + card.rstrip("\n") + "\n" + "\n".join(tail)


def check_answer(fields: Mapping[str, str], *, iid: str, code: str) -> str:
    """Refuse unless the answer is a go for this item with this code, from a
    person. Returns who gave it."""
    extra = sorted(k for k in fields if k not in GO_ANSWER_KEYS)
    if extra:
        raise InboxError(f"a go answer holds no {', '.join(extra)}")
    missing = [k for k in REQUIRED_GO_KEYS if not fields.get(k)]
    if missing:
        raise InboxError(f"the answer has no {', '.join(missing)}")
    if fields["item"] != iid:
        raise InboxError(f"the answer is for item {fields['item']!r}, not {iid!r}")
    if fields["choice"].lower() != GO:
        raise InboxError(f"the answer says {fields['choice']!r}, not {GO!r}: "
                         "nothing is approved")
    if fields["code"] != code:
        raise InboxError("the answer's code is not this card's short code")
    return check_who(fields["who"])


def write_read_only(path: Path, data: bytes) -> None:
    """Write a read-only copy, safe to run twice (temp file, then rename)."""
    files.atomic_write_bytes(path, data, mode=0o444)


def write_text_atomic(path: Path, data: bytes) -> None:
    files.atomic_write_bytes(path, data)
