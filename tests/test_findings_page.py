"""The page's folders and a finding's view (issue #148, which changes on
purpose the owner's "Your findings and All findings are one page",
2026-12-02; findings guide design, owner 2026-11-25, "In the browser: the
page"; build step 4), on made-up workspaces.

Everything the page shows comes from the map (`ascender map --json`,
ascender.guide.build_map): these tests hold the page's JSON to it. Each test
starts its own server on a free port, in a thread, and stops only that
server, through the handle it kept (Running.stop), never anything by name."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import pytest

import guide_fakes as gf
from ascender import guide, guide_requests, inbox, unattended
from ascender.ui import api, data, lists
from test_case_ui import ELM, OAK, Running, _make_ws

TITLE = "<script>alert(\"x\")</script> & 'quoted' finding"
NOTES = ("It looks real. <script>alert(1)</script> \"quoted\"\n"
         "Ascender recommends: run it, because the gain is large\n")


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


def rich(root: Path) -> gf.Workspace:
    """A go at the plan, a go at the run (with Ascender's recommendation), a
    question, one moving on by itself, a done one with a "File it" go, a
    closed one, and an item that belongs to no finding."""
    ws = gf.Workspace(root)
    ws.tick("2026-11-25", signals=3, attached=1)
    ws.case("oak-plan", stage="plan-review", plan=gf.plan(2), rung=2,
            checkouts=[gf.checkout()])
    ws.go_item("plan-approval", case_id="oak-plan", code="P1")
    ws.case("oak-run", title=TITLE, stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan"), gain="up to 14 GPU-hours a day"),
            rung=2)
    ws.go_item("launch-approval", case_id="oak-run", code="RUN77")
    ws.notes("oak-run", NOTES)
    ws.case("oak-open", stage="open", waiting="blind-spot")
    ws.item("blind-spot", case_id="oak-open", key=["other"])
    ws.case("oak-move", stage="checkout")
    ws.case("oak-issue", stage="action", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("project-bug"), action=gf.action("issue"))
    ws.go_item("issue-approval", case_id="oak-issue")
    ws.case("oak-shut", stage="closed", status="closed",
            closed=gf.closed("nothing-to-do", "2026-11-22T00:00:00Z"))
    ws.item("traffic-stop", key=["traffic-stop", "nobody"])
    return ws


@pytest.fixture
def made(tmp_path):
    return rich(tmp_path / "ws")


@pytest.fixture
def ui(made):
    r = Running(made.root)
    yield r
    r.stop()


def item_lists(ui) -> dict[str, str]:
    """Each item card in Needs you and Hand-offs: its ID and its list."""
    out: dict[str, str] = {}
    for folder in ("needs", "handoffs"):
        for g in ui.inbox(folder)["groups"]:
            for c in g["cards"]:
                if c["type"] == "item":
                    assert c["item_id"] not in out, c
                    out[c["item_id"]] = g["key"]
    return out


def every(doc):
    return list(doc["findings"]) + list(doc["done"])


def waits(doc):
    return [w for f in every(doc) for s in f["steps"] for w in s["waits"]]


def finding_cards(ui, folder="all") -> dict[str, tuple[str, dict]]:
    """A folder's finding cards: case ID -> (its list, the card)."""
    return {c["id"]: (g["key"], c) for g in ui.inbox(folder)["groups"] for c in g["cards"]
            if c["type"] == "finding"}


# --------------------------------------------------------------------------- #
# The folders
# --------------------------------------------------------------------------- #


def test_each_folder_has_its_count_and_the_latest_data(ui, made):
    v = ui.inbox("needs")
    doc = guide.build_map(made.root)
    assert v["latest_data"] == doc["latest_data"]
    assert [f["key"] for f in v["folders"]] == list(api.FOLDERS)
    counts = {f["key"]: f["count"] for f in v["folders"]}
    for key in api.FOLDERS:
        assert ui.inbox(key)["total"] == counts[key], key


def test_every_open_item_is_once_in_needs_you_under_its_list(ui, made):
    doc = guide.build_map(made.root)
    want = {w["item_id"]: w["list"] for w in waits(doc)}
    want.update({w["item_id"]: w["list"] for w in doc["other"]})
    assert item_lists(ui) == want
    # Nothing waits on the finding that moves on, or on the closed one.
    assert not any(c["case_id"] in ("oak-move", "oak-shut") for c in ui.cards("needs"))


def test_an_item_with_no_finding_is_a_card_too(ui, made):
    doc = guide.build_map(made.root)
    assert doc["other"]
    for w in doc["other"]:
        c = next(c for c in ui.cards("needs") if c.get("item_id") == w["item_id"])
        assert c["list"] == w["list"] and c["case_id"] is None
        assert w["item_id"] in [c["id"] for c in ui.cards("all")]


def test_each_ask_is_in_its_findings_view_with_its_digest(ui, made):
    doc = guide.build_map(made.root)
    for f in every(doc):
        v = ui.finding(f["case_id"])
        for s in f["steps"]:
            for w in s["waits"]:
                assert v["items"][w["item_id"]]["digest"] == data.item_digest(
                    made.root, w["item_id"])


def test_a_card_says_where_its_finding_is(ui, made):
    doc = guide.build_map(made.root)
    cards = finding_cards(ui)
    for f in doc["findings"]:
        key, c = cards[f["case_id"]]
        assert c["state"] == f["state"] and c["state_words"] == lists.NAMES[f["state"]]
        assert c["ask"] == (f["next"] or f["state_text"])
        assert ui.finding(f["case_id"])["finding"]["steps"] == f["steps"]
    shut = next(f for f in doc["done"] if f["case_id"] == "oak-shut")
    assert finding_cards(ui, "done")["oak-shut"][1]["ask"] == shut["ended"]["text"]


def test_all_lists_every_finding_once_in_the_maps_order(ui, made):
    doc = guide.build_map(made.root)
    order = [f["case_id"] for f in every(doc)]
    got: list[str] = []
    for g in ui.inbox("all")["groups"]:
        rows = [c["id"] for c in g["cards"] if c["type"] == "finding"]
        assert rows == [c for c in order if c in rows], g["key"]
        got += rows
    assert sorted(got) == sorted(order)


def test_an_empty_workspace_has_no_cards(tmp_path):
    ws = gf.Workspace(tmp_path / "empty")
    r = Running(ws.root)
    try:
        for folder in api.FOLDERS:
            assert r.inbox(folder)["total"] == 0, folder
    finally:
        r.stop()


def test_the_ticks_own_workspace_shows_its_findings(tmp_path):
    ws = _make_ws(tmp_path / "ws")
    r = Running(ws)
    try:
        assert {OAK, ELM} <= set(finding_cards(r))
    finally:
        r.stop()


def test_a_queued_request_is_shown_and_not_offered_again(made):
    doc = guide.build_map(made.root)
    f = next(x for x in doc["findings"] if x["case_id"] == "oak-move")
    b = next(x for x in f["buttons"] if x["do"] == "do-now")
    guide_requests.write_request(made.root, [{"case_id": "oak-move", "step": b["step"]}])
    r = Running(made.root)
    try:
        got = r.finding("oak-move")["finding"]
    finally:
        r.stop()
    assert [x["step"] for x in got["requested"]] == [b["step"]]
    assert got["requested"][0]["asked_at"]
    assert not any(x["do"] == "do-now" and x["step"] == b["step"] for x in got["buttons"])


def test_a_long_list_shows_every_card(tmp_path):
    """A folder pages at api.PAGE_SIZE cards; 30 done findings are one page."""
    ws = gf.Workspace(tmp_path / "many")
    ws.tick("2026-11-25", signals=1)
    for i in range(30):
        ws.case(f"oak-done-{i:02d}", stage="closed", status="closed",
                closed=gf.closed("nothing-to-do", f"2026-11-{i % 28 + 1:02d}T{i % 24:02d}:00:00Z"))
    r = Running(ws.root)
    try:
        v = r.inbox("done")
        assert len(finding_cards(r, "done")) == 30 and v["pages"] == 1
    finally:
        r.stop()


# --------------------------------------------------------------------------- #
# The actions a finding offers
# --------------------------------------------------------------------------- #


def test_a_go_is_one_click_then_confirm_with_no_code(ui, made):
    """A go on the page is one click, then Confirm: no code to type
    (findings guide design, owner 2026-11-25)."""
    doc = guide.build_map(made.root)
    gos = [w for w in waits(doc) if w["need"] == "go"]
    assert len(gos) >= 3
    for w in gos:
        it = ui.item(w["item_id"])["item"]
        assert it["is_go"] is True
    w = next(w for w in gos if w["case_id"] == "oak-plan")
    c = ui.confirm(f"/inbox/{w['item_id']}/answer",
                   {"digest": data.item_digest(made.root, w["item_id"]), "choice": "go",
                    "who": "Avery", "back": "finding"})
    assert "no code to type" in c["summary"]
    assert "code" not in c["fields"] and c["fields"]["choice"] == "go"
    assert c["action"] == {"name": "answer", "id": w["item_id"]}
    assert w["item_id"] in [i["item_id"] for i in inbox.items(made.root)]   # a preview only


def test_each_finding_offers_exactly_the_buttons_the_map_gives(ui, made):
    doc = guide.build_map(made.root)
    seen = set()
    for f in every(doc):
        got = ui.finding(f["case_id"])["finding"]["buttons"]
        assert got == f["buttons"], f["case_id"]
        for b in got:
            assert b["label"] and b["why"]
            seen.add(b["do"])
    # The made-up workspace has every kind of button, and some undo ones (on
    # done findings; the undo of a fact needs one the rule approved:
    # tests/test_guide_undo.py).
    assert set(guide.BUTTONS) - set(guide.UNDO) <= seen


def test_a_go_card_has_its_fields(ui, made):
    doc = guide.build_map(made.root)
    f = next(x for x in doc["findings"] if x["case_id"] == "oak-run")
    want = next(w["card"] for s in f["steps"] for w in s["waits"] if w["need"] == "go")
    v = ui.finding("oak-run")["finding"]
    card = next(w["card"] for s in v["steps"] for w in s["waits"] if w["need"] == "go")
    for k in ("ask", "found", "worth", "cost", "needs_you", "recommendation", "plan", "limit",
              "cost_history", "plan_file"):
        assert card[k] == want[k], k
    assert card["plan"] and card["worth"] == "up to 14 GPU-hours a day"


def test_ascenders_recommendation_from_its_notes_is_shown(ui):
    def rec(cid):
        f = ui.finding(cid)["finding"]
        return next(w["card"] for s in f["steps"] for w in s["waits"]
                    if w["need"] == "go")["recommendation"]["said"]
    assert rec("oak-run").startswith("Ascender recommends: run it, because the gain is large")
    # With no such line, the card says none is written; nothing is made up.
    assert rec("oak-plan") == guide.NO_RECOMMENDATION


def test_the_finding_actions_take_the_case_digest_and_their_fields(ui, made):
    digest = data.case_digest(made.root, "oak-run")
    assert ui.finding("oak-run")["digest"] == digest
    c = ui.confirm("/finding/oak-run/not-worth-it", {"digest": digest, "reason": "too small",
                                                     "who": "Avery"})
    assert c["action"] == {"name": "not-worth-it", "id": "oak-run"}
    assert c["fields"]["digest"] == digest and c["fields"]["reason"] == "too small"
    c = ui.confirm("/finding/oak-run/change-plan", {"digest": digest, "note": "smaller",
                                                    "who": "Avery"})
    assert c["fields"]["note"] == "smaller"
    # A request names no person.
    doc = guide.build_map(made.root)
    step = next(b["step"] for f in doc["findings"] if f["case_id"] == "oak-move"
                for b in f["buttons"] if b["do"] == "do-now")
    st, res = ui.preview("/finding/oak-move/do-now",
                         {"digest": data.case_digest(made.root, "oak-move"), "what": step})
    assert st == 200 and "confirm" in res, res
    assert "who" not in res["confirm"]["fields"] or not res["confirm"]["fields"]["who"]
    # An answer on the finding's own question goes back to the finding.
    w = next(x for x in waits(doc) if x["case_id"] == "oak-open")
    c = ui.confirm(f"/inbox/{w['item_id']}/answer",
                   {"digest": data.item_digest(made.root, w["item_id"]), "choice": "yes",
                    "note": "", "who": "Avery", "back": "finding"})
    assert c["fields"]["back"] == "finding" and c["fields"]["choice"] == "yes"


# --------------------------------------------------------------------------- #
# The finding view
# --------------------------------------------------------------------------- #


def test_the_finding_view_is_the_maps_finding(ui, made):
    v = ui.finding("oak-run")
    f = guide.build_map(made.root, case_id="oak-run")["findings"][0]
    got = v["finding"]
    for k in ("steps", "found", "worth", "buttons", "next", "state", "state_text", "plain"):
        assert got[k] == f[k], k
    assert v["notes"]["date"] == f["notes"]["date"]
    card = next(w["card"] for s in got["steps"] for w in s["waits"] if w["need"] == "go")
    assert card["recommendation"]["said"] == next(
        w["card"] for s in f["steps"] for w in s["waits"]
        if w["need"] == "go")["recommendation"]["said"]
    assert [b["label"] for b in got["buttons"] if b["do"] == "go"] == ["Run it"]
    assert "change-plan" in [b["do"] for b in got["buttons"]]


def test_a_finding_with_no_notes_has_none(ui):
    v = ui.finding("oak-plan")
    assert v["finding"]["notes"] is None and v["notes"] is None


def test_a_done_finding_says_how_it_ended(ui, made):
    got = ui.finding("oak-issue")["finding"]
    f = guide.build_map(made.root, case_id="oak-issue")["done"][0]
    assert got["ended"] == f["ended"] and got["ended"]["text"]
    assert "File it" in [b["label"] for b in got["buttons"]]
    assert "not-worth-it" not in [b["do"] for b in got["buttons"]]


# --------------------------------------------------------------------------- #
# Text as data, safety, and no writes
# --------------------------------------------------------------------------- #


def test_titles_and_notes_arrive_as_text(ui, made):
    """The window sets every value as text: the server sends titles and notes
    as they are, never as HTML it made."""
    for folder in ("needs", "all"):
        titles = [c["title"] for c in ui.cards(folder) if c.get("case_id") == "oak-run"]
        assert titles and all(t.startswith(TITLE) for t in titles), folder
    v = ui.finding("oak-run")
    assert v["title"].startswith(TITLE) and v["finding"]["title"] == TITLE
    assert '<script>alert(1)</script> "quoted"' in v["notes"]["details"]


@pytest.mark.parametrize("path", ["/", "/api/inbox"])
def test_token_and_localhost_checks_still_hold(ui, path):
    assert ui.get(path)[0] == 200
    assert ui.get(path, cookie=False)[0] == 403
    assert ui.get(path + "?t=wrong", cookie=False)[0] == 403
    assert ui.get(path, host="evil.example:80")[0] == 403
    assert ui.get(path, host=f"127.0.0.1:{ui.srv.port + 1}")[0] == 403


def test_the_finding_actions_are_post_only(ui):
    for name in ("not-worth-it", "change-plan", "do-now"):
        assert ui.get(Running.action_path(name, "oak-run"))[0] == 405


def test_the_views_write_nothing(ui, made):
    before = gf.tree(made.root)
    doc = guide.build_map(made.root)
    paths = ["/", "/api/find?q=oak", "/api/changed", "/api/config", "/api/session"] + [
        f"/api/inbox?folder={k}" for k in api.FOLDERS] + [
        f"/api/finding/{c['case_id']}" for c in made.q.all()] + [
        f"/api/item/{quote(w['item_id'])}" for w in waits(doc) + list(doc["other"])]
    for path in paths:
        assert ui.get(path)[0] == 200, path
    assert gf.tree(made.root) == before
    assert not (inbox.inbox_dir(made.root) / "answers").exists() or not any(
        (inbox.inbox_dir(made.root) / "answers").iterdir())
