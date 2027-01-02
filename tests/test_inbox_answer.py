"""Answering an inbox item live: `ascender inbox answer` (chat) and the case
page's form (ui). Both go through ascender.cases.apply.answer, act on the
answer at once with the same code as `ascender inbox apply`, and write
nothing in the answers folder.

The page tests start their own server on a free port, in a thread, and stop
only that server, through its own handle (ui_fakes.Running), never anything
by name."""
from __future__ import annotations

import threading

import pytest

from ascender import cli, inbox, ledger, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.ui import data

from test_case_ui import OAK, _make_ws  # noqa: F401  (the same made-up workspace)
from ui_fakes import Running

WHO = "the owner"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return _make_ws(tmp_path / "ws")


@pytest.fixture
def ui(ws):
    r = Running(ws)
    yield r
    r.stop()


def _blind_spot(ws) -> str:
    q = store.LocalWorkQueue(ws)
    case = q.get(OAK)
    path, evs = stages.ask_value(ws, case, key="gpu-model", question="Which GPU?",
                                 why="the ceiling depends on it", by="test", day="2026-11-15")
    q.save(case)
    q.add_events(OAK, evs)
    return path.stem


def _go_item(ws, code="abc123def456") -> str:
    """A plan go item, written by hand, as groundwork writes one (short code in
    the header). Enough for the checks made before groundwork is called."""
    iid = "2026-11-15-plan-approval-0123abcd"
    p = inbox.inbox_dir(ws) / f"{iid}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\nschema: inbox-item/1\nitem_id: " + iid + "\nkind: plan-approval\n"
                 "day: '2026-11-15'\ncluster_id: c\npool_id: oak\ncase_id: " + OAK + "\n"
                 "choices: [go]\nshort_code: " + code + "\nanswer_file: inbox/answers/"
                 + iid + ".yaml\n---\n# Approve this plan\n\nThe card.\n")
    return iid


def _no_answer_files(ws) -> bool:
    d = inbox.answers_dir(ws)
    return not d.exists() or not any(d.iterdir())


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


# --------------------------------------------------------------------------- #
# The core: apply.answer
# --------------------------------------------------------------------------- #


def test_a_chat_answer_acts_at_once_and_writes_no_answer_file(ws):
    iid = _blind_spot(ws)
    res = apply_mod.answer(ws, iid, choice="supply", value="M70", who=WHO, source="chat",
                           environ={})
    assert res["result"] == "gpu-model: supply M70"
    case = store.LocalWorkQueue(ws).get(OAK)
    fact = case["supplied_facts"][-1]
    assert (fact["value"], fact["source"], fact["item_id"]) == ("M70", "chat", iid)
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"
    ev = _events(ws, "inbox-answered")[-1]
    assert (ev["source"], ev["who"], ev["detail"]["choice"]) == ("chat", WHO, "supply")
    assert _no_answer_files(ws)


def test_an_answer_is_given_once(ws):
    iid = _blind_spot(ws)
    apply_mod.answer(ws, iid, choice="unknown", who=WHO, source="chat", environ={})
    with pytest.raises(stages.StageError, match="already handled"):
        apply_mod.answer(ws, iid, choice="unknown", who=WHO, source="chat", environ={})


def _held_first_call(calls, result):
    """A stand-in for acting on an answer: records each call; the first one
    waits until the test lets it go, so a second answer can race it."""
    entered, release = threading.Event(), threading.Event()

    def fake(*args, **kwargs):
        calls.append(args[1]["item_id"])
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return result
    return fake, entered, release


def test_two_answers_at_once_to_one_item_act_on_it_once(ws, monkeypatch):
    # Issue #427: checking an item, acting on it and marking it handled are
    # one step under the inbox lock, so a second answer (another process,
    # or the page and chat at once) waits and then finds it handled.
    iid = _blind_spot(ws)
    calls: list = []
    fake, entered, release = _held_first_call(calls, "acted")
    monkeypatch.setattr(apply_mod, "act", fake)
    errors: list = []

    def answer():
        try:
            apply_mod.answer(ws, iid, choice="unknown", who=WHO, source="chat", environ={})
        except stages.StageError as exc:
            errors.append(str(exc))
    first = threading.Thread(target=answer)
    first.start()
    try:
        assert entered.wait(10)
        second = threading.Thread(target=answer)
        second.start()
        second.join(0.5)
        assert second.is_alive()       # it waits on the lock, it does not act
        assert calls == [iid]
    finally:
        release.set()
    first.join(10)
    second.join(10)
    assert calls == [iid]
    assert len(errors) == 1 and "already handled" in errors[0]
    assert len(_events(ws, "inbox-answered")) == 1


def test_two_inbox_applies_at_once_act_on_an_answer_once(ws, monkeypatch):
    iid = _blind_spot(ws)
    inbox.answers_dir(ws).mkdir(parents=True)
    inbox.answer_path(ws, iid).write_text("choice: unknown\nwho: the owner\n")
    calls: list = []
    fake, entered, release = _held_first_call(calls, "acted")
    monkeypatch.setattr(apply_mod, "apply_one", lambda ws_, it, **kw: fake(ws_, it))
    results: list = []
    runs = [threading.Thread(target=lambda: results.append(
        apply_mod.apply(ws, tools=object(), appr=object(), out=lambda _l: None)))
        for _ in range(2)]
    runs[0].start()
    try:
        assert entered.wait(10)
        runs[1].start()
        runs[1].join(0.5)
        assert calls == [iid]
    finally:
        release.set()
    for t in runs:
        t.join(10)
    assert calls == [iid]
    assert sorted(len(r["done"]) for r in results) == [0, 1]
    assert inbox.handled(ws)[iid]["result"] == "acted"


def test_marking_an_item_handled_waits_for_the_inbox_lock(ws):
    iid = _blind_spot(ws)
    held, release = threading.Event(), threading.Event()

    def hold():
        with inbox.locked(ws):
            held.set()
            assert release.wait(10)
    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        marker = threading.Thread(target=lambda: inbox.mark_handled(
            ws, iid, by="test", result="closed", answer_digest=None))
        marker.start()
        marker.join(0.5)
        assert marker.is_alive() and iid not in inbox.handled(ws)
    finally:
        release.set()
    holder.join(10)
    marker.join(10)
    assert inbox.handled(ws)[iid]["result"] == "closed"


def test_an_item_with_an_answer_file_is_left_to_inbox_apply(ws):
    iid = _blind_spot(ws)
    inbox.answers_dir(ws).mkdir(parents=True)
    inbox.answer_path(ws, iid).write_text("choice: unknown\nwho: the owner\n")
    with pytest.raises(stages.StageError, match="already has an answer file"):
        apply_mod.answer(ws, iid, choice="unknown", who=WHO, source="chat", environ={})


@pytest.mark.parametrize("source", ["chat", "ui"])
def test_unattended_refuses_a_live_answer(ws, source):
    iid = _blind_spot(ws)
    with pytest.raises(unattended.Refused):
        apply_mod.answer(ws, iid, choice="unknown", who=WHO, source=source,
                         environ={"ASCENDER_UNATTENDED": "1"})
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


@pytest.mark.parametrize("kw, words", [
    ({"choice": "maybe"}, "not one of"),
    ({"who": "agent"}, "not a person"),
    ({"who": ""}, "say who"),
    ({"source": "inbox"}, "live answer"),
    ({"source": "tick"}, "live answer"),
])
def test_a_wrong_answer_is_refused_and_nothing_is_done(ws, kw, words):
    iid = _blind_spot(ws)
    args = dict(choice="unknown", who=WHO, source="chat")
    args.update(kw)
    with pytest.raises(stages.StageError, match=words):
        apply_mod.answer(ws, iid, environ={}, **args)
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert not _events(ws, "inbox-answered")


def test_a_kind_answered_by_its_own_command_is_refused(ws):
    path, _ = inbox.write_item(ws, day="2026-11-15", kind="goal-not-known", key=["g"],
                               title="Which goal?", body="b",
                               choices=[{"choice": "name-goal", "means": "m"}],
                               cluster_id="c", pool_id="oak", case_id=OAK)
    with pytest.raises(stages.StageError, match="command it names"):
        apply_mod.answer(ws, path.stem, choice="name-goal", who=WHO, source="chat",
                         environ={})


def test_a_go_needs_the_short_code_typed_in(ws):
    iid = _go_item(ws)
    assert apply_mod.choices_for(inbox.find_item(ws, iid)) == ["go", "rework", "deny"]
    with pytest.raises(stages.StageError, match="a go needs"):
        apply_mod.answer(ws, iid, choice="go", who=WHO, source="ui", environ={})
    with pytest.raises(stages.StageError, match="short code"):
        apply_mod.answer(ws, iid, choice="go", who=WHO, source="ui", quote="000000000000",
                         environ={})
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


def test_a_live_answer_is_kept_as_answer_file_lines_the_strict_reader_reads(ws):
    # Nothing goes in the answers folder; the inbox-answered event keeps the
    # answer as the `key: value` lines an answer file would hold.
    iid = _blind_spot(ws)
    apply_mod.answer(ws, iid, choice="supply", value="M70", who=WHO, source="chat",
                     note="from the #ops channel", environ={})
    text = _events(ws, "inbox-answered")[-1]["detail"]["answer"]
    assert inbox.parse_answer(text.encode("utf-8")) == {
        "item": iid, "choice": "supply", "who": WHO, "note": "from the #ops channel",
        "value": "M70"}
    assert _no_answer_files(ws)


def test_a_chat_answer_that_is_not_a_go_keeps_the_owners_words(ws):
    # Issue #427: the event keeps what the owner typed for every chat answer,
    # not only for a go.
    iid = _blind_spot(ws)
    words = "don't know, leave it as unknown"
    apply_mod.answer(ws, iid, choice="unknown", who=WHO, source="chat", quote=words,
                     environ={})
    d = _events(ws, "inbox-answered")[-1]["detail"]
    assert d["quote"] == words
    assert d["quote_digest"].startswith("sha256:")


def test_a_go_is_still_refused_when_the_words_lack_the_short_code(ws):
    iid = _go_item(ws)
    with pytest.raises(stages.StageError, match="short code"):
        apply_mod.answer(ws, iid, choice="go", who=WHO, source="chat", quote="yes, go",
                         environ={})
    assert not _events(ws, "inbox-answered")
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


def test_the_digest_does_not_stand_in_for_the_code_on_any_other_go(ws):
    """Issue #418: only a cluster-change go takes the code from --digest.
    Every other go still needs it in the owner's words."""
    iid = _go_item(ws, code="abc123def456")
    with pytest.raises(stages.StageError, match="short code"):
        apply_mod.answer(ws, iid, choice="go", who=WHO, source="chat", quote="yes, go",
                         digest="abc123def456", environ={})
    assert not _events(ws, "inbox-answered")
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


def test_a_blank_quote_on_an_answer_that_is_not_a_go_is_kept_as_none(ws):
    iid = _blind_spot(ws)
    apply_mod.answer(ws, iid, choice="unknown", who=WHO, source="chat", quote="  ",
                     environ={})
    d = _events(ws, "inbox-answered")[-1]["detail"]
    assert (d["quote"], d["quote_digest"]) == (None, None)


@pytest.mark.parametrize("kw, words", [
    ({"note": "two\nlines"}, "one line"),
    ({"note": "a \u2028 break"}, "one line"),
    ({"value": "x\ry"}, "one line"),
    ({"note": "\"both\" 'quotes' #"}, "both kinds of quote"),
])
def test_a_live_answer_the_strict_reader_would_refuse_is_refused(ws, kw, words):
    iid = _blind_spot(ws)
    args = dict(choice="supply", value="M70", who=WHO, source="chat")
    args.update(kw)
    with pytest.raises(stages.StageError, match=words):
        apply_mod.answer(ws, iid, environ={}, **args)
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert not _events(ws, "inbox-answered")


def test_a_live_go_holds_no_value_and_needs_an_item_with_a_short_code(ws):
    iid = _go_item(ws)
    with pytest.raises(stages.StageError, match="holds no value"):
        apply_mod.answer(ws, iid, choice="go", who=WHO, source="chat",
                         quote="go abc123def456", value="x", environ={})
    other = _go_item(ws, code="")
    assert other == iid
    with pytest.raises(stages.StageError, match="no short code"):
        apply_mod.answer(ws, iid, choice="go", who=WHO, source="chat", quote="go",
                         environ={})
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert not _events(ws, "inbox-answered")


# --------------------------------------------------------------------------- #
# The CLI: ascender inbox show / answer
# --------------------------------------------------------------------------- #


def test_the_cli_shows_and_answers(ws, capsys):
    iid = _blind_spot(ws)
    assert cli.main(["inbox", "show", iid, "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert "choices: supply, unknown" in out and "Which GPU?" in out
    assert cli.main(["inbox", "answer", iid, "--choice", "supply", "--value", "M70",
                     "--who", WHO, "--workspace", str(ws)]) == 0
    assert "done:" in capsys.readouterr().out
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"


def _shown_digest(ws, iid, capsys) -> str:
    import json
    assert cli.main(["inbox", "show", iid, "--json", "--workspace", str(ws)]) == 0
    return json.loads(capsys.readouterr().out)["digest"]


def test_the_cli_answer_takes_the_digest_show_gave(ws, capsys):
    iid = _blind_spot(ws)
    seen = _shown_digest(ws, iid, capsys)
    assert seen == data.item_digest(ws, iid)        # the same version code as the page's
    assert cli.main(["inbox", "answer", iid, "--choice", "supply", "--value", "M70",
                     "--who", WHO, "--seen", seen, "--workspace", str(ws)]) == 0
    assert "done:" in capsys.readouterr().out
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"


def test_the_cli_refuses_an_item_rewritten_after_it_was_shown(ws, capsys):
    # Issue #427: a card rewritten after `inbox show` is refused by `inbox
    # answer --seen` with the old digest: no event, nothing handled.
    iid = _blind_spot(ws)
    seen = _shown_digest(ws, iid, capsys)
    path = inbox.find_item(ws, iid)["path"]
    with open(path, "a", encoding="utf-8") as f:
        f.write("\nA line added after the owner saw it.\n")
    before = len(_events(ws, "inbox-answered"))
    assert cli.main(["inbox", "answer", iid, "--choice", "supply", "--value", "M70",
                     "--who", WHO, "--seen", seen, "--workspace", str(ws)]) != 0
    assert "changed since it was shown" in capsys.readouterr().out
    assert len(_events(ws, "inbox-answered")) == before
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert store.LocalWorkQueue(ws).get(OAK)["supplied_facts"] == []
    assert _no_answer_files(ws)


def test_the_cli_refuses_unattended(ws, capsys, monkeypatch):
    iid = _blind_spot(ws)
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")
    assert cli.main(["inbox", "answer", iid, "--choice", "unknown", "--who", WHO,
                     "--workspace", str(ws)]) == 2
    assert "REFUSED" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# The case page
# --------------------------------------------------------------------------- #


def test_the_page_answers_in_two_steps_with_source_ui(ui, ws):
    iid = _blind_spot(ws)
    choices = [c["choice"] for c in ui.item(iid)["item"]["plain"]["choices"]]
    assert "supply" in choices
    fields = {"digest": data.item_digest(ws, iid), "choice": "supply", "value": "M70",
              "who": WHO, "back": "only-you"}
    c = ui.confirm(f"/inbox/{iid}/answer", fields)
    assert c["command"].startswith("ascender inbox answer") and "M70" in c["command"]
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"     # only checked so far
    st, res = ui.do(c)
    # The only item in its list: back to the list, saying what was recorded
    # (issue #148).
    assert st == 200, res
    assert res["done"]["key"] == "answered"
    assert res["done"]["open"] == {"type": "list", "list": "only-you"}
    assert res["done"]["msg"].startswith("Answered.")
    assert store.LocalWorkQueue(ws).get(OAK)["supplied_facts"][-1]["source"] == "ui"
    assert _events(ws, "inbox-answered")[-1]["source"] == "ui"
    assert _no_answer_files(ws)
    # What came of it is on the item.
    assert ui.item(iid)["item"]["handled"]["result"] == "gpu-model: supply M70"


def test_the_page_refuses_an_item_that_changed(ui, ws):
    iid = _blind_spot(ws)
    st, res = ui.post(f"/api/action/answer/{iid}", {
        "step": "do", "digest": "0" * 64, "choice": "unknown", "who": WHO})
    assert st == 409 and res["kind"] == "stale" and "changed since you opened it" in res["error"]
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


def test_the_page_go_takes_the_items_own_code(ui, ws, monkeypatch):
    # A go on the page is one click, then Confirm: no code is typed (findings
    # guide design, owner 2026-11-25). The page passes the item's own short
    # code to apply.answer, with source ui; the go checks stay apply's and
    # groundwork's.
    iid = _go_item(ws)
    c = ui.confirm(f"/inbox/{iid}/answer", {"digest": data.item_digest(ws, iid),
                                            "choice": "go", "who": WHO})
    assert "go abc123def456" in c["command"]                    # the chat command, shown
    assert "code" not in c["fields"]
    seen = []
    real = apply_mod.answer
    monkeypatch.setattr(apply_mod, "answer", lambda *a, **kw: (seen.append(kw), real(*a, **kw)))
    st, res = ui.do(c)
    (kw,) = seen
    assert kw["source"] == "ui" and kw["choice"] == "go"
    assert "abc123def456" in kw["quote"]
    # The hand-made item has no preparation behind it: the go reaches the
    # go check and is refused there, never for a missing typed code.
    assert st == 400, res
    assert "a go needs" not in res["error"] and "does not hold this item" not in res["error"]
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert _no_answer_files(ws)


def test_the_page_refuses_a_go_on_an_item_with_no_short_code(ui, ws):
    iid = _go_item(ws, code="")
    for step in ("preview", "do"):
        st, res = ui.post(f"/api/action/answer/{iid}", {
            "step": step, "digest": data.item_digest(ws, iid), "choice": "go", "who": WHO})
        assert st == 400 and "no short code" in res["error"]
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


def test_the_page_refuses_an_unknown_or_odd_item_id(ui):
    for bad in ("nope", "..%2F..%2Fcluster"):
        st, res = ui.post(f"/api/action/answer/{bad}", {"step": "preview"})
        assert st == 404 and res["kind"] == "not-found"


def test_unattended_refuses_an_answer_on_the_page(ws):
    iid = _blind_spot(ws)
    r = Running(ws, environ={unattended.ENV: "1"})
    try:
        st, res = r.post(f"/api/action/answer/{iid}", {
            "step": "do", "digest": data.item_digest(ws, iid), "choice": "unknown", "who": WHO})
        assert st == 403 and "unattended" in res["error"]
        assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    finally:
        r.stop()


def test_an_answer_is_a_post_only(ui, ws):
    iid = _blind_spot(ws)
    st, _ = ui.get(f"/api/action/answer/{iid}")
    assert st == 405


# --------------------------------------------------------------------------- #
# A go, end to end, with the investigation runtime's test engine (no cost)
# --------------------------------------------------------------------------- #

from phase4_fakes import world  # noqa: E402,F401  (fixture)
from test_phase4_cases import _case, planned  # noqa: E402


def test_a_plan_go_given_in_chat_through_answer(world):
    w = world
    res = planned(w)
    code = w.item(res["item_id"])["short_code"]
    out = apply_mod.answer(w.ws, res["item_id"], choice="go", who="Avery", source="chat",
                           quote=f"yes, go {code}", tools=w.tools(), environ=w.env)
    assert out["result"] == "plan approved"
    assert _case(w)["plan"]["approved"]["source"] == "chat"
    # Kept as answer-file lines with `item:` and `code:`, as the strict
    # reader and the go check read them.
    ev = [e for e in ledger.read(ledger.workspace_events(w.ws))
          if e["kind"] == "inbox-answered"][-1]
    fields = inbox.parse_answer(ev["detail"]["answer"].encode("utf-8"))
    assert fields == {"item": res["item_id"], "choice": "go", "code": code, "who": "Avery"}
    assert inbox.check_answer(fields, iid=res["item_id"], code=code) == "Avery"
    assert inbox.status(w.ws, inbox.find_item(w.ws, res["item_id"])) == "handled"
    assert _no_answer_files(w.ws)


def test_a_plan_rework_needs_no_code(world):
    w = world
    res = planned(w)
    out = apply_mod.answer(w.ws, res["item_id"], choice="rework", who="Avery", source="ui",
                           note="add a baseline", tools=w.tools(), environ=w.env)
    assert out["result"] == "plan sent back for rework"


def test_a_plan_go_given_on_the_page_is_recorded_as_ui_and_used_once(world):
    w = world
    res = planned(w)
    code = w.item(res["item_id"])["short_code"]
    out = apply_mod.answer(w.ws, res["item_id"], choice="go", who="Avery", source="ui",
                           quote=code, tools=w.tools(), environ=w.env)
    assert out["result"] == "plan approved"
    c = _case(w)
    assert c["plan"]["approved"]["source"] == "ui"
    used = [e for e in store.LocalWorkQueue(w.ws).events(w.case_id) if e["kind"] == "go-used"]
    assert len(used) == 1 and used[0]["source"] == "ui"
    assert _no_answer_files(w.ws)


def test_a_launch_go_given_on_the_page(world):
    from ascender.seams import approvals as approvals_mod
    w = world
    res = planned(w)
    apply_mod.answer(w.ws, res["item_id"], choice="go", who="Avery", source="ui",
                     quote=w.item(res["item_id"])["short_code"], tools=w.tools(), environ=w.env)
    prep = w.prepared()
    item = stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                             appr=approvals_mod.local(w.ws, w.tools()))
    out = apply_mod.answer(w.ws, item["item_id"], choice="go", who="Avery", source="ui",
                           quote=prep["short_code"], tools=w.tools(), environ=w.env)
    assert out["result"].startswith("approved"), out
    rows = approvals_mod.local(w.ws, w.tools()).launch_approvals(w.study())
    assert [r.get("source") for r in rows] == ["ui"]


# --------------------------------------------------------------------------- #
# A go given in chat closes its card (owner, 2026-11-30: a plan and a draft
# approved in chat left their cards open; the page then offered "Approve the
# plan" on a finding at Verdict, and the click was refused)
# --------------------------------------------------------------------------- #


def _handled(ws, iid):
    return inbox.handled(ws).get(iid)


def test_a_plan_go_in_chat_closes_its_card(world):
    w = world
    res = planned(w)
    code = w.item(res["item_id"])["short_code"]
    stages.review_plan(w.ws, w.case_id, "approve", source="chat", who="Avery",
                       quote=f"go {code}", tools=w.tools())
    assert inbox.status(w.ws, inbox.find_item(w.ws, res["item_id"])) == "handled"
    h = _handled(w.ws, res["item_id"])
    assert h["result"] == f"plan approved by Avery in chat with code {code}"
    assert h["answer_digest"] is None


def test_a_draft_go_in_chat_closes_its_card(world):
    import json as json_mod
    from test_phase4_cases import ANSWER, approved_plan
    w = world
    approved_plan(w)
    d = w.study() / "draft"
    d.mkdir()
    (d / "answer.json").write_text(json_mod.dumps(ANSWER, indent=1))
    res = stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools())
    code = w.item(res["item_id"])["short_code"]
    stages.finalize(w.ws, w.case_id, source="chat", quote=f"go {code}", who="Avery",
                    tools=w.tools())
    assert _case(w)["stage"] == "verdict"
    h = _handled(w.ws, res["item_id"])
    assert h and h["result"] == f"draft approved by Avery in chat with code {code}"


@pytest.mark.parametrize("source", ["chat", "ui"])
def test_a_go_answered_on_its_card_keeps_the_answers_own_record(world, source):
    """apply.answer marks the card it answers, with the answer's digest; the
    plan step does not mark it first."""
    w = world
    res = planned(w)
    code = w.item(res["item_id"])["short_code"]
    out = apply_mod.answer(w.ws, res["item_id"], choice="go", who="Avery", source=source,
                           quote=f"go {code}", tools=w.tools(), environ=w.env)
    h = _handled(w.ws, res["item_id"])
    assert h["result"] == "plan approved"
    assert h["answer_digest"] == out["answer_digest"]


def test_a_value_hint_is_a_commented_line_the_reader_skips_until_taken_in(tmp_path):
    """Issue 177 step 3: a card whose choice needs a value shows its form."""
    kw = dict(day="2026-11-22", kind="pool-change", key=["server-in-no-pool", "ns", "p-0"],
              title="t", body="b", choices=[{"choice": "fix", "means": "m"},
                                            {"choice": "wait", "means": "w"}],
              cluster_id="c1", pool_id="_cluster", at="2026-11-22T00:00:00Z")
    path, _ = inbox.write_item(tmp_path, value_hint="server_label <POOL>=l=v    # for fix: "
                               "put the pool's ID in place of <POOL>", **kw)
    block = path.read_text().split("```yaml\n", 1)[1].split("```", 1)[0]
    hint = "# value: server_label <POOL>=l=v    # for fix: put the pool's ID in place of <POOL>"
    assert hint in block.splitlines()
    assert "value" not in inbox.parse_answer(block.encode())
    taken = block.replace(hint, hint[2:]).replace("<POOL>", "pine", 1)
    assert inbox.parse_answer(taken.encode())["value"] == "server_label pine=l=v"
    with pytest.raises(inbox.InboxError, match="one line"):
        inbox.write_item(tmp_path, value_hint="a\nb", **dict(kw, key=["x"]))
