"""Merge step 3, fold 7: one inbox module and one item format.

Before the merge the investigation runtime had its own inbox module, with a
stricter answer reader and a one-JSON-value-per-line header; Ascender wrote a
YAML header and read answers more loosely. Now ascender/inbox.py is the only
module, every new item has the JSON-line header, and one strict reader reads
every answer. An item Ascender wrote before (YAML header) keeps the old,
looser reading of its answer, so nothing already written stops working
(decision 5).

Each inbox kind on both sides is written and answered here once (temp
workspace only); the flows that act on each answer have their own tests.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json

import pytest

from ascender import inbox
from ascender.investigation.runtime import approval, gocheck

ASCENDER_KINDS = [k for k in inbox.KINDS if k not in inbox.GO_KINDS]
RUNTIME_GO_KINDS = ("plan", "draft", "issue", "rung3")


def _write(ws, kind, choices=("yes", "no")):
    path, written = inbox.write_item(
        ws, day="2026-11-24", kind=kind, key={"about": kind}, title=f"A {kind} item",
        body="What the owner is asked.", choices=[{"choice": c, "means": c} for c in choices],
        cluster_id="c1", pool_id="p1", case_id="case-1")
    assert written
    return path


def _answer(ws, iid, text):
    p = inbox.answer_path(ws, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


# --------------------------------------------------------------------------- #
# One module
# --------------------------------------------------------------------------- #


def test_the_runtime_uses_ascenders_inbox_module():
    assert gocheck.IB is inbox and approval.IB is inbox
    assert importlib.util.find_spec("ascender.investigation.runtime.inbox") is None


def test_ids_agree_for_a_runtime_subject():
    # The runtime's ids had no sort_keys; for its string subjects the id is
    # the same, so items written before the merge keep their ids.
    subject = "sha256:" + "ab" * 32
    old = hashlib.sha256(json.dumps(["plan-approval", subject]).encode()).hexdigest()[:8]
    assert inbox.item_id("2026-11-24", "plan-approval", subject) == \
        f"2026-11-24-plan-approval-{old}"


# --------------------------------------------------------------------------- #
# One item format
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", ASCENDER_KINDS)
def test_every_ascender_kind_is_written_in_the_one_format_and_answered(tmp_path, kind):
    ws = tmp_path / "ws"
    path = _write(ws, kind)
    text = path.read_text()
    assert inbox.json_header(text) and not inbox.is_old_item(path)
    assert text.splitlines()[1] == 'schema: "inbox-item/1"'
    item = inbox.read_item(path)
    assert (item["kind"], item["case_id"], item["choices"]) == (kind, "case-1", ["yes", "no"])
    assert f"item: {path.stem}" in text              # the how-to block names the item
    _answer(ws, path.stem, f"item: {path.stem}\nchoice: yes\nwho: Avery\nnote: fine\n")
    got = inbox.read_answer(ws, path.stem)
    assert (got["kind"], got["choice"], got["who"], got["note"]) == (kind, "yes", "Avery",
                                                                    "fine")
    assert inbox.status(ws, item) == "answered"


@pytest.mark.parametrize("kind", RUNTIME_GO_KINDS)
def test_every_runtime_go_kind_is_written_in_the_one_format_and_checked(tmp_path, kind,
                                                                         monkeypatch):
    monkeypatch.delenv("ASCENDER_UNATTENDED", raising=False)
    ws = tmp_path / "ws"
    subj = tmp_path / ("handoff.json" if kind == "rung3" else "subject.md")
    if kind == "rung3":
        subj.write_text(json.dumps({"schema": "investigation.rung3-handoff/v1",
                                    "evidence": {"cost": {"estimate": "one run",
                                                          "amount": 1, "unit": "run"}}}))
    else:
        subj.write_text(f"# The {kind}\n")
    try:
        s = gocheck.subject(kind, subj)
    except gocheck.GoCheckError as exc:      # pragma: no cover - a fixture problem
        pytest.fail(str(exc))
    path, _ = gocheck.write_item(s, inbox.inbox_dir(ws), header={"case_id": "case-1"})
    assert inbox.json_header(path.read_text())
    item = inbox.find_item(ws, path.stem)           # Ascender reads the runtime's item
    assert (item["kind"], item["case_id"], item["choices"]) == (f"{kind}-approval",
                                                                "case-1", ["go"])
    _answer(ws, path.stem, f"item: {path.stem}\nchoice: go\ncode: {s.code}\nwho: Avery\n")
    out = gocheck.check_item(s, path)
    assert (out["ok"], out["kind"], out["source"], out["who"]) == (True, kind, "inbox",
                                                                   "Avery")


# --------------------------------------------------------------------------- #
# One strict reader; old items keep the old reading
# --------------------------------------------------------------------------- #


def test_the_reader_is_strict_for_items_written_now(tmp_path):
    ws = tmp_path / "ws"
    path = _write(ws, "staleness")
    for text, why in (("```yaml\nchoice: yes\nwho: Avery\n```\n", "not `key: value`"),
                      ('choice: "yes" and more\nwho: Avery\n', "text after a quoted"),
                      ("choice: yes\nwho: Avery\nsay: hi\n", "unknown key"),
                      ("choice: yes\nchoice: no\nwho: Avery\n", "given twice"),
                      ("choice: yes\nwho: agent\n", "not a person"),
                      ("choice: yes\nwho: <your name>\n", "no `who:`"),
                      ("choice: maybe\nwho: Avery\n", "not one of")):
        _answer(ws, path.stem, text)
        with pytest.raises(inbox.InboxError, match=why):
            inbox.read_answer(ws, path.stem)


OLD_ITEM = """---
schema: inbox-item/1
item_id: {iid}
kind: staleness
day: '2026-11-20'
cluster_id: c1
pool_id: p1
case_id: case-1
created_at: '2026-11-20T10:00:00Z'
created_by: ascender tick
choices:
- close-resolved
- keep-going
refs: []
answer_file: inbox/answers/{iid}.yaml
---
# An item written before the merge

## How to answer

```yaml
choice: close-resolved    # one of: close-resolved, keep-going
who: <your name>
note: <optional>
```
"""


def test_an_answer_to_an_item_written_before_the_merge_is_read_as_before(tmp_path):
    ws = tmp_path / "ws"
    iid = "2026-11-20-staleness-0123abcd"
    p = inbox.inbox_dir(ws) / f"{iid}.md"
    p.parent.mkdir(parents=True)
    p.write_text(OLD_ITEM.format(iid=iid))
    assert inbox.is_old_item(p) and not inbox.json_header(p.read_text())
    item = inbox.find_item(ws, iid)
    assert item["choices"] == ["close-resolved", "keep-going"]
    # The owner copied the whole block, fences too, and quoted a value with
    # text after it: Ascender read that before the merge, and still does.
    _answer(ws, iid, '```yaml\nchoice: "close-resolved" ok\nwho: Avery\n```\n')
    got = inbox.read_answer(ws, iid)
    assert (got["choice"], got["who"]) == ("close-resolved", "Avery")
    # The checks that are not about the format still hold for an old item.
    _answer(ws, iid, "choice: close-resolved\nwho: agent\n")
    with pytest.raises(inbox.InboxError, match="not a person"):
        inbox.read_answer(ws, iid)


def test_a_go_answer_must_name_a_person(tmp_path):
    fields = {"item": "i1", "choice": "go", "code": "c" * 12}
    for who in ("agent", "Ascender", "tick", "<your name>", " "):
        with pytest.raises(inbox.InboxError):
            inbox.check_answer(dict(fields, who=who), iid="i1", code="c" * 12)
    assert inbox.check_answer(dict(fields, who="Avery"), iid="i1", code="c" * 12) == "Avery"
    # A go carries no value: the runtime refused that key before the merge.
    with pytest.raises(inbox.InboxError, match="holds no value"):
        inbox.check_answer(dict(fields, who="Avery", value="x"), iid="i1", code="c" * 12)


def test_a_header_value_with_another_line_break_is_refused():
    for brk in ("\u2028", "\x85", "\x0b"):
        with pytest.raises(inbox.InboxError, match="one line only"):
            inbox.parse_headers([f"case_id=a{brk}b"])


def test_the_writer_still_refuses_the_answers_folder(tmp_path):
    ws = tmp_path / "ws"
    with pytest.raises(inbox.InboxError, match="only the owner writes"):
        inbox._safe_target(ws, inbox.answers_dir(ws) / "x.md")
