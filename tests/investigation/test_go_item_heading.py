"""A go item names its finding in its first line (findings guide design,
owner 2026-11-25, "Inbox items"), and the runtime's checks hold as before:
the card, the code and the answer block must still match down to the last
character, and an item written before (no `finding` in its header) keeps
its old heading and still checks."""
import json
import os
from pathlib import Path

import pytest

from . import _runtime_util  # noqa: F401
from ascender import inbox as IB
from ascender.investigation.runtime import gocheck as G
from .test_runtime_inbox import InboxBase, answer

HEAD = {"case_id": "c-1", "cluster_id": "k1", "pool_id": "oak",
        "finding": "Slow first replies on oak"}


@pytest.fixture(autouse=True)
def attended(monkeypatch):
    monkeypatch.delenv("ASCENDER_UNATTENDED", raising=False)


def _subject(tmp_path: Path, kind: str = "plan"):
    p = tmp_path / ("handoff.json" if kind == "rung3" else "plan.md")
    if kind == "rung3":
        p.write_text(json.dumps({"schema": "investigation.rung3-handoff/v1",
                                 "evidence": {"cost": {"estimate": "one run", "amount": 1,
                                                       "unit": "run"}}}))
    else:
        p.write_text("# The plan\n")
    return G.subject(kind, p)


def _heading(path: Path) -> str:
    return next(l for l in path.read_text(encoding="utf-8").split("\n---\n", 1)[1].splitlines()
                if l.startswith("# "))


def _answer(path: Path, code: str) -> None:
    ap = path.parent / "answers" / f"{path.stem}.yaml"
    ap.parent.mkdir(parents=True, exist_ok=True)
    ap.write_bytes(answer(path.stem, code))


@pytest.mark.parametrize("kind", ["plan", "draft", "issue", "rung3"])
def test_a_go_item_names_its_finding_and_still_checks(tmp_path, kind):
    s = _subject(tmp_path, kind)
    path, _ = G.write_item(s, tmp_path / "ws" / "inbox", header=HEAD)
    assert _heading(path).startswith('# Finding "Slow first replies on oak" (c-1): ')
    assert _heading(path).endswith(G.title(s))
    _answer(path, s.code)
    assert G.check_item(s, path)["ok"] is True


def test_an_item_written_before_keeps_its_heading_and_still_checks(tmp_path):
    s = _subject(tmp_path)
    old = {k: v for k, v in HEAD.items() if k != "finding"}
    path, _ = G.write_item(s, tmp_path / "ws" / "inbox", header=old)
    assert _heading(path) == f"# {G.title(s)}"
    assert G.title(s, old) == G.title(s)
    _answer(path, s.code)
    assert G.check_item(s, path)["ok"] is True


def test_a_changed_card_is_still_refused(tmp_path):
    s = _subject(tmp_path)
    path, _ = G.write_item(s, tmp_path / "ws" / "inbox", header=HEAD)
    text = path.read_text(encoding="utf-8")
    os.chmod(path, 0o644)
    path.write_text(text.replace("- kind: plan", "- kind: plan!"), encoding="utf-8")
    _answer(path, s.code)
    with pytest.raises(G.GoCheckError, match="last character"):
        G.check_item(s, path)


def test_a_heading_that_does_not_match_its_header_is_refused(tmp_path):
    """The heading is rebuilt from the item's own header: an edited heading
    (or an edited `finding`) no longer matches and the go is refused."""
    s = _subject(tmp_path)
    path, _ = G.write_item(s, tmp_path / "ws" / "inbox", header=HEAD)
    text = path.read_text(encoding="utf-8")
    os.chmod(path, 0o644)
    path.write_text(text.replace("(c-1): Approve", "(c-2): Approve"), encoding="utf-8")
    _answer(path, s.code)
    with pytest.raises(G.GoCheckError, match="last character"):
        G.check_item(s, path)


class LaunchHeading(InboxBase):
    def test_a_launch_item_names_its_finding(self):
        prep, res = self.item(case_id="c-1", pool_id="oak",
                              finding="Slow first replies on oak")
        h = _heading(res.item_path)
        self.assertTrue(h.startswith('# Finding "Slow first replies on oak" (c-1): '
                                     "Approve a launch: "), h)
        self.assertIn(prep, h)

    def test_a_launch_item_with_no_finding_keeps_its_heading(self):
        prep, res = self.item(case_id="c-1", pool_id="oak")
        self.assertTrue(_heading(res.item_path).startswith("# Approve a launch: "))


def test_ascender_puts_the_finding_in_the_go_items_header():
    from ascender.seams import approvals
    a = approvals.LocalApprovals(Path("/nonexistent-ws"))
    head = a._header({"case_id": "c-1", "cluster_id": "k1", "pool_id": "oak",
                      "title": "Slow\nfirst replies " + "z" * 300})
    assert head["finding"].startswith("Slow first replies ")
    assert "\n" not in head["finding"] and len(head["finding"]) <= IB.MAX_HEADING_TITLE
    assert IB.parse_headers([f"{k}={v}" for k, v in head.items()]) == head
    assert "finding" not in a._header({"case_id": "c-1", "cluster_id": "k1",
                                       "pool_id": "oak"})
