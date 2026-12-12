"""A setup fix is its own kind of ask (cheap-step rules, phase 1).

An ask is a fact only a person knows (a blind spot, a try-again), a go for a
costly step, or a setup fix: a step Ascender can't do until something on
the host or in its access changes. `ascender case ask-setup ID --need N
--why W` runs the preflight, writes one `setup` item (no choice but
"fixed"), and holds the finding as stuck until the preflight says the
ability is ready (ascender.cases.stages.ask_setup, ascender.cases.holds.
setup_hold, ascender/preflight.py). `ascender move-on` says "it waits for a
setup fix", not "your input waits", and names `ascender preflight` first
while one waits, so the finding goes on by itself once the owner fixes it.

A free read is never asked: code at another version is fetched by
`ascender case checkout ID --repo R --commit C`, as Open fetches.

Made-up workspaces (tests/guide_fakes.py, tests/phase4_fakes.py) in a temp
folder. Fake env vars only, never a real key. The Prometheus reach check is
a fake connect: no network. Nothing here starts a process but git, on the
test's own made-up clone.
"""
from __future__ import annotations

import json

import pytest
import yaml

import guide_fakes as gf
from ascender import cli, guide, inbox, moving_on as M, notices, preflight, unattended
from ascender.cases import apply as apply_mod, holds, stages, store
from ascender.investigation import capture_prom
from phase4_fakes import git, world  # noqa: F401  (fixture)

KEY_ENV = "MADEUP_METRICS_KEY"
FAKE_KEY = "made-up-key-value-for-a-test-only"
UNATTENDED = {unattended.ENV: "1"}
PLAN_OK = gf.approval("plan")
WHY = "the study needs an hour of latency the daily snapshot does not keep"


class Answers:
    """A fake connect that always answers: no network."""

    def __init__(self):
        self.calls = []

    def __call__(self, host, port, timeout):
        self.calls.append((host, port))


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.setattr(preflight, "connect", Answers())
    # The preflight's test query: a fake that says the key is taken (no network).
    monkeypatch.setattr(preflight, "query", lambda base, var, timeout: {
        "kind": "ok", "status": 200, "detail": ""})
    w = gf.Workspace(tmp_path / "ws")
    p = w.root / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    doc["prometheus"] = {"url": "https://metrics.made-up.example.invalid"}
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    return w


def at_run(ws, cid, rung=1):
    return ws.case(cid, stage="run", checkouts=[gf.checkout()],
                   plan=gf.plan(rung, approved=PLAN_OK), rung=rung, approvals=[PLAN_OK])


def run(ws, *argv):
    return cli.main([*argv, "--workspace", str(ws.root)])


def entry(ws, cid, environ=None):
    doc = M.next_steps(ws.root, environ=UNATTENDED if environ is None else environ)
    return next(e for e in doc["findings"] if e["case_id"] == cid)


def setup_items(ws, state=None):
    return [it for it in inbox.walk(ws.root) if it["kind"] == "setup"
            and (state is None or it["state"] == state)]


def events(ws, cid, kind):
    return [e for e in store.LocalWorkQueue(ws.root).events(cid) if e["kind"] == kind]


# --------------------------------------------------------------------------- #
# Done when: a study that can't capture because the key is missing writes
# one setup item, not a question, and goes on by itself once it is fixed.
# --------------------------------------------------------------------------- #


def test_a_missing_key_writes_one_setup_item_and_the_finding_goes_on_once_fixed(
        ws, monkeypatch, capsys):
    ws.rule_on()
    at_run(ws, "oak-1")
    monkeypatch.setenv(unattended.ENV, "1")                 # the scheduled run
    e = entry(ws, "oak-1")
    assert (e["may_go_on"], e["step"]) == (True, "study")
    # The study's capture can't run: the capture tool's own check says the key is missing.
    assert capture_prom.token_env_problem(KEY_ENV) == f"env var {KEY_ENV} is unset or empty"

    assert run(ws, "case", "ask-setup", "oak-1", "--need", "capture", "--token-env", KEY_ENV, "--why", WHY) == 0
    out = capsys.readouterr().out
    assert "waits for a setup fix" in out and "not a question" in out

    # One setup item, and no question: no blind spot, no try-again.
    items = inbox.walk(ws.root)
    assert [it["kind"] for it in items] == ["setup"]
    [it] = items
    assert (it["choices"], it["case_id"], it["need"], it["state"]) == (
        ["fixed"], None, "capture", "open")
    text = inbox.item_text(it)
    assert KEY_ENV in text and WHY in text and "oak-1" in text
    assert "This is not a question" in text
    case = store.LocalWorkQueue(ws.root).get("oak-1")
    assert case["wait_setup"]["need"] == "capture" and case["wait_setup"]["item_id"] == \
        it["item_id"]
    assert not case.get("blind_spots") and case.get("waiting") is None
    [ev] = events(ws, "oak-1", stages.WAITS_FOR_SETUP)
    assert ev["source"] == "agent" and ev["detail"]["item_id"] == it["item_id"]

    # Told like a question (D5): it counts as one, never as a decision.
    w = notices.waiting(ws.root)
    assert [r["item_id"] for r in w["questions"]] == [it["item_id"]] and w["decisions"] == []

    # move-on: held in the stuck state, and says it waits for a setup fix.
    for environ in ({}, UNATTENDED):
        e = entry(ws, "oak-1", environ)
        assert (e["may_go_on"], e["stop"], e["step"]) == (False, "stuck", "study")
        assert e["hold"]["setup"] == "capture" and e["hold"]["item_id"] == it["item_id"]
        assert e["why"].startswith("it waits for a setup fix")
        assert e["items"] == []
    doc = M.next_steps(ws.root, environ=UNATTENDED)
    first = [f["command"] for f in doc["first"]]
    assert first.index(M.PREFLIGHT) < first.index("ascender inbox apply")
    text = "\n".join(M.lines(doc))
    assert "Stops: it waits for a setup fix" in text and "your input waits" not in text
    assert "ascender preflight" in text

    # The map agrees: stuck, in the rest, with the setup item waiting on the owner.
    m = guide.build_map(ws.root)
    f = next(x for x in m["findings"] if x["case_id"] == "oak-1")
    assert (f["group"], f["state"]) == ("rest", "stuck")
    assert f["state_text"].startswith("It waits for a setup fix")
    assert m["top"]["in_progress"]["stuck_why"] == [holds.SETUP_SHORT]
    assert [q["item_id"] for q in m["top"]["questions"]] == [it["item_id"]]
    other = next(x for x in m["other"] if x["item_id"] == it["item_id"])
    assert other["plain"]["choices"] == [{"choice": "fixed",
                                          "plain": "I fixed it: check again now"}]

    # The owner fixes the host; the next scheduled run's preflight sees it.
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    assert run(ws, "preflight") == 0
    out = capsys.readouterr().out
    # The scheduled run names no env var: the preflight checks the one oak-1 named.
    assert f"capture ({KEY_ENV}): ready" in out and "goes on: finding oak-1" in out
    assert FAKE_KEY not in out and FAKE_KEY not in (ws.root / preflight.FILE).read_text()
    e = entry(ws, "oak-1")
    assert (e["may_go_on"], e["step"], e["stop"], e["hold"]) == (True, "study", None, None)
    assert M.PREFLIGHT not in [f["command"] for f in M.next_steps(
        ws.root, environ=UNATTENDED)["first"]]
    assert store.LocalWorkQueue(ws.root).get("oak-1")["wait_setup"] is None
    [fixed] = events(ws, "oak-1", preflight.SETUP_FIXED)
    assert fixed["detail"]["need"] == "capture"
    assert inbox.status(ws.root, it) == "handled"
    assert "fixed" in inbox.handled(ws.root)[it["item_id"]]["result"]


def test_a_second_finding_joins_the_same_item(ws):
    at_run(ws, "oak-1")
    at_run(ws, "oak-2")
    a = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV, by="agent session")
    b = stages.ask_setup(ws.root, "oak-2", need="capture", why=WHY, token_env=KEY_ENV, by="agent session")
    assert a["item_id"] == b["item_id"]
    [it] = setup_items(ws)
    assert it["waiting"] == ["oak-1", "oak-2"]
    text = inbox.item_text(it)
    assert "oak-1" in text and "oak-2" in text
    # Asked again for the same need: nothing new.
    again = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV, by="agent session")
    assert again["state"] == "already" and len(events(ws, "oak-1",
                                                      stages.WAITS_FOR_SETUP)) == 1
    assert len(setup_items(ws)) == 1


def test_a_wait_for_another_ability_replaces_the_old_one(ws, monkeypatch):
    from ascender.investigation import doctor
    monkeypatch.setattr(doctor, "tool", lambda name, version_args=None: {"path": None,
                                                                         "version": None})
    at_run(ws, "oak-1")
    first = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV, by="x")["item_id"]
    res = stages.ask_setup(ws.root, "oak-1", need="code-fetch", why="read the code", by="x")
    assert res["state"] == "waiting" and res["item_id"] != first
    assert inbox.status(ws.root, {"item_id": first}) == "handled"
    assert [it["need"] for it in setup_items(ws, "open")] == ["code-fetch"]
    assert entry(ws, "oak-1", {})["hold"]["setup"] == "code-fetch"


# --------------------------------------------------------------------------- #
# Answering "fixed"
# --------------------------------------------------------------------------- #


def test_fixed_in_chat_runs_the_preflight_and_is_refused_while_still_broken(ws, monkeypatch):
    at_run(ws, "oak-1")
    iid = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV,
                           by="agent session")["item_id"]
    with pytest.raises(stages.StageError, match="still says capture is not ready"):
        apply_mod.answer(ws.root, iid, choice="fixed", who="Avery", source="chat",
                         environ={})
    assert inbox.status(ws.root, {"item_id": iid}) == "open"
    assert entry(ws, "oak-1")["stop"] == "stuck"
    with pytest.raises(stages.StageError, match="not one of"):
        apply_mod.answer(ws.root, iid, choice="yes", who="Avery", source="chat", environ={})
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    res = apply_mod.answer(ws.root, iid, choice="fixed", who="Avery", source="chat",
                           environ={KEY_ENV: FAKE_KEY})
    assert res["result"] == "fixed: the preflight says capture is ready; 1 finding goes on"
    h = inbox.handled(ws.root)[iid]
    assert h["answer_digest"] == res["answer_digest"]         # recorded with the answer
    assert entry(ws, "oak-1", {})["hold"] is None


def test_an_answer_file_waits_until_the_fix_is_real(ws, monkeypatch, capsys):
    at_run(ws, "oak-1")
    iid = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV,
                           by="agent session")["item_id"]
    p = inbox.answer_path(ws.root, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"item: {iid}\nchoice: fixed\nwho: Avery\n")
    res = apply_mod.apply(ws.root, environ={}, out=lambda s: None)
    assert res["done"] == [] and "still says capture is not ready" in res["left"][0]
    assert inbox.status(ws.root, {"item_id": iid}) == "answered"
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    res = apply_mod.apply(ws.root, environ={KEY_ENV: FAKE_KEY}, out=lambda s: None)
    assert res["done"] == [f"{iid}: fixed: the preflight says capture is ready; 1 finding "
                           "goes on"]
    assert inbox.status(ws.root, {"item_id": iid}) == "handled"
    assert store.LocalWorkQueue(ws.root).get("oak-1")["wait_setup"] is None


# --------------------------------------------------------------------------- #
# Refusals, and ending a wait
# --------------------------------------------------------------------------- #


def test_ask_setup_is_refused_when_the_ability_is_ready(ws, monkeypatch, capsys):
    at_run(ws, "oak-1")
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    assert run(ws, "case", "ask-setup", "oak-1", "--need", "capture", "--token-env", KEY_ENV, "--why", WHY) == 1
    out = capsys.readouterr().out
    assert "preflight says capture is ready now" in out and "Nothing was recorded" in out
    # The preflight tries the key, so a key that ran out needs no --seen; --seen
    # is for what it can't check.
    assert "A metrics key that ran out or has no access shows here as not ready" in out
    assert "so it needs no --seen" in out and "log-read login that was refused" in out
    assert "a key or login that ran out" not in out
    assert FAKE_KEY not in out
    assert setup_items(ws) == []
    assert store.LocalWorkQueue(ws.root).get("oak-1").get("wait_setup") is None


def test_ask_setup_with_no_probe_says_the_key_was_not_tried(ws, monkeypatch, capsys):
    """With --no-probe the key is not tried, so the refusal says to ask
    again without --no-probe first, and --seen only when it can't probe."""
    at_run(ws, "oak-1")
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    assert run(ws, "case", "ask-setup", "oak-1", "--need", "capture", "--token-env", KEY_ENV,
               "--why", WHY, "--no-probe") == 1
    out = capsys.readouterr().out
    assert "This ran with --no-probe, so the metrics key was not tried" in out
    assert "ask again without --no-probe" in out
    assert "If you can't probe, ask again with --seen" in out
    assert "shows here as not ready" not in out and "Nothing was recorded" in out
    assert FAKE_KEY not in out
    assert setup_items(ws) == []


def test_the_seen_help_says_a_refused_key_needs_no_seen(capsys):
    with pytest.raises(SystemExit):
        cli.main(["case", "ask-setup", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert ("A metrics key that ran out or has no access shows in the preflight as not "
            "ready, so it needs no --seen") in out
    assert "log-read login that was refused" in out and "--no-probe (the key is not tried)" in out
    assert "a key or login that ran out" not in out
    assert ("send nothing: don't check that Prometheus answers on its port, and don't try "
            "the metrics key with a small read-only query") in out


def test_ask_setup_refuses_a_bad_need_no_reason_or_a_done_finding(ws):
    at_run(ws, "oak-1")
    for need, why in (("logs", WHY), ("capture", " ")):
        with pytest.raises(stages.StageError):
            stages.ask_setup(ws.root, "oak-1", need=need, why=why, by="x")
    ws.case("oak-2", stage="verdict", status="closed",
            closed=gf.closed("nothing-to-do", "2026-11-24T00:00:00Z"))
    with pytest.raises(stages.StageError, match="is done"):
        stages.ask_setup(ws.root, "oak-2", need="capture", why=WHY, token_env=KEY_ENV, by="x")
    assert setup_items(ws) == []


def test_clear_ends_the_wait_and_closes_an_item_no_finding_waits_for(ws, capsys):
    at_run(ws, "oak-1")
    assert run(ws, "case", "ask-setup", "oak-1", "--need", "capture", "--token-env", KEY_ENV, "--why", WHY) == 0
    [it] = setup_items(ws)
    assert run(ws, "case", "ask-setup", "oak-1", "--clear", "--why", "another way") == 0
    out = capsys.readouterr().out
    assert "waits for no setup fix now" in out and f"closed: setup item {it['item_id']}" in out
    assert entry(ws, "oak-1", {})["hold"] is None
    assert events(ws, "oak-1", stages.SETUP_WAIT_ENDED)
    assert run(ws, "case", "ask-setup", "oak-1", "--clear", "--why", "w") == 1  # nothing to end
    assert run(ws, "case", "ask-setup", "oak-1", "--why", "w") == 1             # no --need


def test_an_older_preflight_saying_ready_does_not_end_a_newer_wait(ws):
    at_run(ws, "oak-1")
    stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV, by="x")
    doc = json.loads((ws.root / preflight.FILE).read_text())
    doc["abilities"]["capture"]["ready"] = True
    doc["at"] = "2000-01-01T00:00:00Z"
    (ws.root / preflight.FILE).write_text(json.dumps(doc))
    assert entry(ws, "oak-1", {})["hold"]["setup"] == "capture"


class Refuses:
    """A fake connect that never answers: no network."""

    def __call__(self, host, port, timeout):
        raise ConnectionRefusedError("made-up refusal")


def test_a_preflight_with_no_probe_does_not_end_a_wait_for_a_host_that_did_not_answer(
        ws, monkeypatch):
    """Prometheus did not answer, so the finding waits. A preflight with the
    probe off never checks whether it answers now: that is not a fix, so
    the wait, the hold and the setup item stay."""
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    monkeypatch.setattr(preflight, "connect", Refuses())
    at_run(ws, "oak-1")
    res = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, by="t",
                           token_env=KEY_ENV)
    assert "does not answer" in res["found"]["why"]
    out = preflight.run(ws.root, by="t", probe=False)
    assert out["released"] == [] and out["closed"] == []
    ab = out["doc"]["capture_env"][KEY_ENV]
    assert ab["ready"] is True and ab["not_checked"] == ["reach", "access"]
    c = store.LocalWorkQueue(ws.root).get("oak-1")
    assert c["wait_setup"] and holds.setup_hold(ws.root, c)
    assert events(ws, "oak-1", preflight.SETUP_FIXED) == []
    assert len(setup_items(ws, "open")) == 1
    # A probed preflight that finds the host answering now does end it.
    monkeypatch.setattr(preflight, "connect", Answers())
    assert preflight.run(ws.root, by="t", token_env=KEY_ENV)["released"] == ["oak-1"]


def test_an_item_no_finding_waits_for_is_closed_by_the_next_preflight(ws):
    """The finding was closed another way: its item does not wait forever."""
    at_run(ws, "oak-1")
    iid = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV,
                           by="x")["item_id"]
    q = store.LocalWorkQueue(ws.root)
    case = q.get("oak-1")
    store.mark_closed(case, gf.closed("nothing-to-do", "2026-11-24T00:00:00Z"))
    q.save(case)
    # No finding is held now, but the open item still names the preflight first.
    first = [f["command"] for f in M.next_steps(ws.root, environ=UNATTENDED)["first"]]
    assert M.PREFLIGHT in first
    res = preflight.run(ws.root, environ={}, connect_=Answers())       # still not fixed
    assert res["closed"] == [iid] and res["released"] == []
    assert inbox.handled(ws.root)[iid]["result"] == "no finding waits for it now"
    first = [f["command"] for f in M.next_steps(ws.root, environ=UNATTENDED)["first"]]
    assert M.PREFLIGHT not in first


def test_an_answered_item_no_finding_waits_for_is_done_when_applied(ws):
    at_run(ws, "oak-1")
    iid = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV,
                           by="x")["item_id"]
    p = inbox.answer_path(ws.root, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"item: {iid}\nchoice: fixed\nwho: Avery\n")
    stages.clear_setup(ws.root, "oak-1", why="the study found another way", by="x")
    assert inbox.status(ws.root, {"item_id": iid}) == "answered"     # left for apply
    res = apply_mod.apply(ws.root, environ={}, out=lambda s: None)
    assert res["done"] == [f"{iid}: no finding waits for it now; nothing to do"]


def test_a_refused_permission_the_preflight_cant_see_waits_for_the_owners_fixed(
        ws, monkeypatch, capsys):
    """The key is set and the preflight's test query is taken, so it says
    ready, but the step was refused (a permission one of its queries needs
    that the test query does not). The step says what it saw; the wait ends
    on the owner's `fixed`, not on the preflight alone."""
    at_run(ws, "oak-1")
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    seen = "capture_prom: HTTP 403 Forbidden for one range query"
    assert run(ws, "case", "ask-setup", "oak-1", "--need", "capture", "--token-env", KEY_ENV,
               "--why", WHY, "--seen", seen) == 0
    out = capsys.readouterr().out
    assert "the step saw" in out and FAKE_KEY not in out
    [it] = setup_items(ws)
    text = inbox.item_text(it)
    assert seen in text and "can't check it" in text and "You need not answer" not in text
    w = store.LocalWorkQueue(ws.root).get("oak-1")["wait_setup"]
    assert w["seen"] == seen and w["token_env"] == KEY_ENV
    e = entry(ws, "oak-1")
    assert e["stop"] == "stuck" and e["hold"]["setup"] == "capture"
    assert "can't see it" in e["hold"]["clears"]
    # The scheduled run's preflight says ready, and the finding still waits.
    assert preflight.run(ws.root, connect_=Answers())["released"] == []
    assert entry(ws, "oak-1")["stop"] == "stuck"
    assert inbox.status(ws.root, it) == "open"
    # The owner logs in again and says so: it goes on.
    res = apply_mod.answer(ws.root, it["item_id"], choice="fixed", who="Avery",
                           source="chat", environ={KEY_ENV: FAKE_KEY})
    assert res["result"] == "fixed: the preflight says capture is ready; 1 finding goes on"
    assert entry(ws, "oak-1", {})["hold"] is None
    assert events(ws, "oak-1", preflight.SETUP_FIXED)


def test_the_wait_is_for_the_env_var_the_study_names(ws, monkeypatch):
    """The default env var is set, but the study's capture reads another."""
    at_run(ws, "oak-1")
    monkeypatch.setenv(preflight.DEFAULT_TOKEN_ENV, FAKE_KEY)
    res = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV,
                           by="x")
    assert res["state"] == "waiting" and KEY_ENV in res["found"]["why"]
    [it] = setup_items(ws)
    assert it["token_envs"] == [KEY_ENV] and KEY_ENV in inbox.item_text(it)
    # The scheduled run's plain `ascender preflight`: the default var is ready,
    # the study's is not, so the finding still waits.
    doc = preflight.run(ws.root, connect_=Answers())
    assert doc["doc"]["abilities"]["capture"]["ready"] is True and doc["released"] == []
    assert entry(ws, "oak-1")["stop"] == "stuck"
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    assert preflight.run(ws.root, connect_=Answers())["released"] == ["oak-1"]
    with pytest.raises(stages.StageError, match="for --need capture only"):
        stages.ask_setup(ws.root, "oak-1", need="code-fetch", why=WHY, token_env=KEY_ENV,
                         by="x")


def test_a_second_finding_joins_an_answered_item_and_makes_no_second_one(ws):
    at_run(ws, "oak-1")
    at_run(ws, "oak-2")
    iid = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV,
                           by="x")["item_id"]
    p = inbox.answer_path(ws.root, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"item: {iid}\nchoice: fixed\nwho: Avery\n")
    apply_mod.apply(ws.root, environ={}, out=lambda s: None)          # refused: not fixed
    assert inbox.status(ws.root, {"item_id": iid}) == "answered"
    b = stages.ask_setup(ws.root, "oak-2", need="capture", why=WHY, token_env=KEY_ENV, by="x")
    assert b["item_id"] == iid and len(setup_items(ws)) == 1
    res = apply_mod.apply(ws.root, environ={KEY_ENV: FAKE_KEY}, out=lambda s: None)
    assert res["done"] == [f"{iid}: fixed: the preflight says capture is ready; 2 findings "
                           "go on"]


def test_a_wait_holds_only_at_the_stage_it_was_asked_at(ws):
    at_run(ws, "oak-1")
    stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV, by="x")
    assert entry(ws, "oak-1", {})["hold"]["setup"] == "capture"
    q = store.LocalWorkQueue(ws.root)
    case = q.get("oak-1")
    case["stage"] = "draft"                       # moved on another way
    q.save(case)
    assert (entry(ws, "oak-1", {}).get("hold") or {}).get("setup") is None
    res = preflight.run(ws.root, environ={}, connect_=Answers())
    assert res["released"] == [] and len(res["closed"]) == 1
    assert q.get("oak-1")["wait_setup"] is None
    [ev] = events(ws, "oak-1", preflight.SETUP_WAIT_ENDED)
    assert "at draft now" in ev["detail"]["why"]
    assert preflight.SETUP_WAIT_ENDED == stages.SETUP_WAIT_ENDED


# --------------------------------------------------------------------------- #
# The skills say free reads are done, and a blocked ability is a setup ask
# --------------------------------------------------------------------------- #


def _code_fetch_ready(monkeypatch):
    """The preflight says code-fetch is ready (git and a repo, faked)."""
    monkeypatch.setattr(preflight, "check_code_fetch", lambda ws: preflight._result(
        "code-fetch", [preflight._check("repos", True, "repos.yaml names 1 repo (made up)")],
        "made-up fix"))


def test_fixed_for_one_ability_never_ends_a_wait_for_another(ws, monkeypatch):
    """oak-1's fetch was refused (the preflight can't see that), oak-2 lacks
    the metrics key. The owner fixes the key and answers the capture item
    `fixed`: oak-2 goes on, and oak-1 still waits for its own item's answer."""
    _code_fetch_ready(monkeypatch)
    at_run(ws, "oak-1")
    at_run(ws, "oak-2")
    fetch = stages.ask_setup(ws.root, "oak-1", need="code-fetch", why="read the code",
                             seen="git fetch: permission denied", by="agent session",
                             environ={})["item_id"]
    cap = stages.ask_setup(ws.root, "oak-2", need="capture", why=WHY, token_env=KEY_ENV,
                           by="agent session", environ={})["item_id"]
    assert fetch != cap
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    res = apply_mod.answer(ws.root, cap, choice="fixed", who="Avery", source="chat",
                           environ={KEY_ENV: FAKE_KEY})
    assert res["result"] == "fixed: the preflight says capture is ready; 1 finding goes on"
    q = store.LocalWorkQueue(ws.root)
    assert q.get("oak-2")["wait_setup"] is None
    assert q.get("oak-1")["wait_setup"]["need"] == "code-fetch"
    assert not events(ws, "oak-1", preflight.SETUP_FIXED)
    assert entry(ws, "oak-1", {})["hold"]["setup"] == "code-fetch"
    assert inbox.status(ws.root, {"item_id": fetch}) == "open"
    # Its own item's `fixed` ends it.
    res = apply_mod.answer(ws.root, fetch, choice="fixed", who="Avery", source="chat",
                           environ={KEY_ENV: FAKE_KEY})
    assert res["result"] == "fixed: the preflight says code-fetch is ready; 1 finding goes on"
    assert q.get("oak-1")["wait_setup"] is None


def test_a_refused_fixed_in_chat_is_kept_so_the_scheduled_run_lets_it_go(ws, monkeypatch):
    """The step's key was refused, and the key is only in the scheduled
    run's session. The owner answers `fixed` in chat, where the preflight
    still says not ready: refused, but their `fixed` is kept on the wait,
    so the scheduled run's preflight lets the finding go on by itself."""
    at_run(ws, "oak-1")
    iid = stages.ask_setup(ws.root, "oak-1", need="capture", why=WHY, token_env=KEY_ENV,
                           seen="capture_prom: HTTP 401 Unauthorized", by="agent session",
                           environ={})["item_id"]
    with pytest.raises(stages.StageError, match="still says capture is not ready") as exc:
        apply_mod.answer(ws.root, iid, choice="fixed", who="Avery", source="chat", environ={})
    assert "is kept" in str(exc.value) and "answer file" not in str(exc.value)
    assert inbox.status(ws.root, {"item_id": iid}) == "open"
    w = store.LocalWorkQueue(ws.root).get("oak-1")["wait_setup"]
    assert w["owner_fixed"]["who"] == "Avery" and w["owner_fixed"]["source"] == "chat"
    [said] = events(ws, "oak-1", preflight.SETUP_SAID_FIXED)
    assert (said["who"], said["source"], said["detail"]["item_id"]) == ("Avery", "chat", iid)
    hold = entry(ws, "oak-1", {})["hold"]
    assert hold["setup"] == "capture" and "The owner said it is fixed" in hold["clears"]
    # The scheduled run, with the key in its session.
    res = preflight.run(ws.root, environ={KEY_ENV: FAKE_KEY}, connect_=Answers())
    assert res["released"] == ["oak-1"] and res["closed"] == [iid]
    assert entry(ws, "oak-1", {})["hold"] is None
    assert inbox.status(ws.root, {"item_id": iid}) == "handled"


def test_a_scheduled_run_lets_the_finding_go_on_and_does_its_step(world, monkeypatch):
    """The finding asked for a capture setup fix. The next scheduled run
    has no key: it stays held. Once the key is in the scheduled run's
    session, one run's `first` steps (`ascender preflight`) let it go on,
    and the same run does its step."""
    from scheduled_fakes import Session, set_limit, turn_on
    w = world
    p = w.ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    doc["prometheus"] = {"url": "https://metrics.made-up.example.invalid"}
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    w.env.pop(KEY_ENV, None)
    turn_on(w)
    set_limit(w, {"hours": 1, "dollars": 5})
    monkeypatch.setenv(unattended.ENV, "1")
    stage = store.LocalWorkQueue(w.ws).get(w.case_id)["stage"]
    stages.ask_setup(w.ws, w.case_id, need="capture", why=WHY, token_env=KEY_ENV,
                     by="agent session", environ=w.environ(True), connect_=Answers())
    s = Session(w)
    s.run()
    assert M.PREFLIGHT in s.firsts and s.done == []
    assert s.stops()[w.case_id][0] == "stuck"
    w.env[KEY_ENV] = FAKE_KEY                       # the owner put the key in the session
    s2 = Session(w)
    s2.run()
    assert M.PREFLIGHT in s2.firsts
    assert s2.done and s2.done[0][0] == w.case_id
    assert store.LocalWorkQueue(w.ws).get(w.case_id)["stage"] != stage
    assert events_of(w.ws, w.case_id, preflight.SETUP_FIXED)
    assert [it for it in inbox.walk(w.ws) if it["kind"] == "setup"
            and inbox.status(w.ws, it) == "open"] == []


def events_of(root, cid, kind):
    return [e for e in store.LocalWorkQueue(root).events(cid) if e["kind"] == kind]


def test_the_skills_say_free_reads_are_never_asked_and_name_the_setup_ask():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "skills"
    for name in ("investigation", "ascender-tick", "ascender-case"):
        text = " ".join((root / name / "SKILL.md").read_text(encoding="utf-8").split())
        assert "free read" in text.lower(), name
        assert "ascender case ask-setup ID --need N --why W" in text, name
    tick = " ".join((root / "ascender-tick" / "SKILL.md").read_text().split())
    assert "ascender preflight" in tick


# --------------------------------------------------------------------------- #
# Code at another version is a free read: `ascender case checkout`
# --------------------------------------------------------------------------- #


def test_a_second_checkout_at_another_commit_is_made_and_removed_with_the_finding(world):
    w = world
    assert stages.open_case(w.ws, w.case_id, by="test agent",
                            tools=w.tools())["state"] == "opened"
    later = git(w.clone, "rev-parse", "HEAD")
    assert later != w.commit
    res = stages.checkout_version(w.ws, w.case_id, repo="router", commit=later[:10],
                                  by="test agent", why="the router another day ran")
    assert res["state"] == "made" and res["commit"] == later
    wt = w.ws / res["path"]
    assert git(wt, "rev-parse", "HEAD") == later
    case = store.LocalWorkQueue(w.ws).get(w.case_id)
    assert [c["commit"] for c in case["checkouts"]] == [w.commit]     # its own is as it was
    assert [c["commit"] for c in case["extra_checkouts"]] == [later]
    assert len([e for e in store.LocalWorkQueue(w.ws).events(w.case_id)
                if e["kind"] == stages.EXTRA_CHECKOUT]) == 1
    # Safe to run twice; the finding's own commit is its own checkout.
    assert stages.checkout_version(w.ws, w.case_id, repo="router", commit=later,
                                   by="test agent")["state"] == "already"
    same = stages.checkout_version(w.ws, w.case_id, repo="router", commit=w.commit,
                                   by="test agent")
    assert same["state"] == "same"
    assert len(store.LocalWorkQueue(w.ws).get(w.case_id)["extra_checkouts"]) == 1
    # Removed with the finding's own checkouts.
    notes, _evs = stages.remove_checkouts(w.ws, case, tools=w.tools(), by="test agent")
    assert any(res["path"] in n and "removed" in n for n in notes), notes
    assert not wt.exists()


def test_checkout_refuses_at_open_an_unknown_repo_and_a_commit_it_cant_get(world, capsys):
    w = world
    cid = w.case_id
    argv = ["case", "checkout", cid, "--repo", "router", "--commit", "abcdef1",
            "--workspace", str(w.ws)]
    assert cli.main(argv) == 1
    assert "Open makes the finding's own checkout first" in capsys.readouterr().out
    stages.open_case(w.ws, cid, by="test agent", tools=w.tools())
    for repo, commit, said in (("nope", "abcdef1", "no repo 'nope'"),
                               ("router", "not-a-commit", "is not a commit"),
                               ("router", "f" * 40, "could not fetch it")):
        with pytest.raises(stages.StageError, match=said):
            stages.checkout_version(w.ws, cid, repo=repo, commit=commit, by="test agent")
    assert not store.LocalWorkQueue(w.ws).get(cid).get("extra_checkouts")
