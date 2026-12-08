"""The page's request queue, guide/requests/ (findings guide design, owner
2026-11-25, "In the browser: the page": "'Do this now' queues the step for
the next scheduled run, in guide/requests/ (a list of steps, nothing
else)"; build step 3).

A request is a list of steps and nothing else; reading writes nothing;
the page's writer makes one file and nothing more; closing records what
the run did, once, and never changes a request file. Small made-up
workspaces (tests/guide_fakes.py) in temp folders only. No network, no
cluster, no runtime, no process started.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import guide_requests as gr
from ascender import moving_on

AT = "2026-11-25T10:02:00Z"


@pytest.fixture
def ws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


@pytest.fixture(autouse=True)
def attended(monkeypatch):
    """The CLI reads os.environ: these tests run as a session with you
    there, unless a test passes its own environ."""
    monkeypatch.delenv("ASCENDER_UNATTENDED", raising=False)
    monkeypatch.delenv("GROUNDWORK_UNATTENDED", raising=False)


def doc_bytes(doc) -> bytes:
    return json.dumps(doc).encode("utf-8")


def good(**over):
    d = {"schema": gr.REQUEST_SCHEMA, "asked_at": AT,
         "steps": [{"case_id": "oak-1", "step": "plan"}]}
    d.update(over)
    return d


def put(root: Path, name: str, data) -> Path:
    d = gr.requests_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_bytes(data if isinstance(data, bytes) else doc_bytes(data))
    return p


def handled_lines(root: Path) -> list[dict]:
    p = gr.handled_path(root)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def run_cli(argv, capsys):
    from ascender import cli
    rc = cli.main(argv)
    return rc, capsys.readouterr().out


def words(text: str) -> str:
    """Text a person reads, less IDs, keys and file names (those keep "case")."""
    return re.sub(r"\S*(case_id|cases/)\S*", "", text.lower())


# --------------------------------------------------------------------------- #
# parse_request: a list of steps, nothing else
# --------------------------------------------------------------------------- #


def test_parse_a_good_request():
    req = gr.parse_request(doc_bytes(good(steps=[
        {"case_id": "oak-1", "step": "plan"}, {"case_id": "oak-2", "step": "run"},
        {"case_id": "oak-1", "step": "plan"}])))
    assert req == {"asked_at": AT, "steps": [{"case_id": "oak-1", "step": "plan"},
                                             {"case_id": "oak-2", "step": "run"}]}


@pytest.mark.parametrize("data, why", [
    (good(note="please"), "holds more than a list of steps: note"),
    (good(go="yes"), "holds more than a list of steps: go"),
    (good(command="ascender case file oak-1"), "holds more than a list of steps: command"),
    (good(steps=[{"case_id": "oak-1", "step": "plan", "go": "yes"}]),
     "a step holds exactly case_id and step"),
    (good(steps=[{"case_id": "oak-1"}]), "a step holds exactly case_id and step"),
    (good(steps=["oak-1"]), "a step holds exactly case_id and step"),
    (good(steps=[{"case_id": "oak-1", "step": "seen"}]), "'seen' is not a step"),
    (good(steps=[{"case_id": "oak-1", "step": "file"}]), "'file' is not a step"),
    (good(steps=[{"case_id": "../x", "step": "plan"}]), "'../x' is not a finding ID"),
    (good(steps=[{"case_id": "", "step": "plan"}]), "'' is not a finding ID"),
    (good(steps=[{"case_id": 5, "step": "plan"}]), "5 is not a finding ID"),
    (good(steps=[]), "steps is not a list of steps"),
    (good(steps={"case_id": "oak-1", "step": "plan"}), "steps is not a list of steps"),
    (good(steps=[{"case_id": f"oak-{i}", "step": "plan"} for i in range(gr.MAX_STEPS + 1)]),
     f"more than {gr.MAX_STEPS} steps"),
    (b"{" + b" " * gr.MAX_REQUEST_BYTES + b"}", f"over {gr.MAX_REQUEST_BYTES} bytes"),
    (b"not json", "not JSON"),
    (b"\xff\xfe", "not JSON"),
    (b"[1, 2]", "not a JSON object"),
    (good(schema="guide-request/2"), "schema is not guide-request/1"),
    ({"asked_at": AT, "steps": [{"case_id": "oak-1", "step": "plan"}]},
     "schema is not guide-request/1"),
    ({"schema": gr.REQUEST_SCHEMA, "steps": [{"case_id": "oak-1", "step": "plan"}]},
     "asked_at is not a time"),
    (good(asked_at=""), "asked_at is not a time"),
    (good(asked_at=5), "asked_at is not a time"),
])
def test_parse_refuses_each_wrong_shape(data, why):
    raw = data if isinstance(data, bytes) else doc_bytes(data)
    with pytest.raises(gr.RequestError) as exc:
        gr.parse_request(raw)
    assert str(exc.value).startswith(why)


# --------------------------------------------------------------------------- #
# read_requests
# --------------------------------------------------------------------------- #


def test_no_queue_reads_as_empty_and_writes_nothing(ws):
    before = gf.tree(ws.root)
    assert gr.read_requests(ws.root) == {"open": [], "bad": [], "handled": 0, "problems": []}
    assert gr.requested_steps(ws.root) == {}
    assert gf.tree(ws.root) == before


def test_open_requests_oldest_first(ws):
    put(ws.root, "b-2.json", good(asked_at="2026-11-25T09:00:00Z"))
    put(ws.root, "a-1.json", good(asked_at="2026-11-25T11:00:00Z",
                                  steps=[{"case_id": "oak-2", "step": "run"}]))
    doc = gr.read_requests(ws.root)
    assert [r["request_id"] for r in doc["open"]] == ["b-2", "a-1"]
    assert doc["open"][0]["file"] == "guide/requests/b-2.json"
    assert doc["open"][0]["sha256"] == hashlib.sha256(
        (gr.requests_dir(ws.root) / "b-2.json").read_bytes()).hexdigest()
    assert gr.requested_steps(ws.root) == {
        "oak-1": [{"request_id": "b-2", "step": "plan", "asked_at": "2026-11-25T09:00:00Z"}],
        "oak-2": [{"request_id": "a-1", "step": "run", "asked_at": "2026-11-25T11:00:00Z"}]}


def test_links_folders_and_bad_names_are_not_read(ws, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_bytes(doc_bytes(good()))
    d = gr.requests_dir(ws.root)
    d.mkdir(parents=True)
    (d / "linked.json").symlink_to(outside)
    (d / "folder.json").mkdir()
    put(ws.root, "notes.txt", good())
    put(ws.root, "-dash.json", good())
    put(ws.root, "extra.json", good(note="hi"))
    put(ws.root, ".tmp-skipped.json", good())
    before = gf.tree(ws.root)
    doc = gr.read_requests(ws.root)
    assert doc["open"] == []
    bad = {b["request_id"]: b for b in doc["bad"]}
    assert set(bad) == {"linked", "folder", "notes.txt", "-dash", "extra"}
    assert bad["linked"]["why"].startswith("not a regular file")
    assert bad["linked"]["sha256"] is None
    assert bad["folder"]["why"].startswith("not a regular file")
    assert bad["notes.txt"]["why"] == "its name is not <request id>.json"
    assert bad["extra"]["why"] == "holds more than a list of steps: note"
    assert bad["extra"]["sha256"] == hashlib.sha256(doc_bytes(good(note="hi"))).hexdigest()
    assert gf.tree(ws.root) == before


def test_a_linked_queue_folder_is_not_read(ws, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "r-1.json").write_bytes(doc_bytes(good()))
    (ws.root / "guide").mkdir()
    gr.requests_dir(ws.root).symlink_to(elsewhere)
    doc = gr.read_requests(ws.root)
    assert doc["open"] == [] and doc["bad"] == []
    assert doc["problems"] == ["guide/requests is not a folder (a link?); not read"]


def test_handled_is_not_open_and_a_changed_file_is_open_again(ws):
    p = put(ws.root, "r-1.json", good())
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    gr.handled_path(ws.root).write_text(json.dumps(
        {"schema": gr.HANDLED_SCHEMA, "request_id": "r-1", "sha256": sha, "results": [],
         "handled_at": AT, "handled_by": "a test"}) + "\nnot a line\n", encoding="utf-8")
    doc = gr.read_requests(ws.root)
    assert doc["open"] == [] and doc["handled"] == 1
    assert doc["problems"] == ["guide/requests/handled.jsonl line 2 is not a handled line; "
                               "skipped"]
    p.write_bytes(doc_bytes(good(steps=[{"case_id": "oak-1", "step": "run"}])))
    doc = gr.read_requests(ws.root)
    assert [r["request_id"] for r in doc["open"]] == ["r-1"]
    assert doc["open"][0]["steps"] == [{"case_id": "oak-1", "step": "run"}]


def test_a_linked_handled_record_is_not_read(ws, tmp_path):
    put(ws.root, "r-1.json", good())
    other = tmp_path / "other.jsonl"
    other.write_text("", encoding="utf-8")
    gr.handled_path(ws.root).symlink_to(other)
    doc = gr.read_requests(ws.root)
    assert [r["request_id"] for r in doc["open"]] == ["r-1"]
    assert doc["problems"] == ["guide/requests/handled.jsonl is not a regular file; not read"]


# --------------------------------------------------------------------------- #
# write_request (the page's writer)
# --------------------------------------------------------------------------- #


def test_write_then_read_back_as_open(ws):
    before = gf.tree(ws.root)
    res = gr.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"},
                                     {"case_id": "oak-2", "step": "verdict"}], at=AT)
    assert re.match(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$", res["request_id"])
    assert gr._ID.match(res["request_id"])
    p = ws.root / res["file"]
    assert res["file"] == f"guide/requests/{res['request_id']}.json"
    assert res["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
    assert json.loads(p.read_text(encoding="utf-8")) == {
        "schema": gr.REQUEST_SCHEMA, "asked_at": AT,
        "steps": [{"case_id": "oak-1", "step": "plan"}, {"case_id": "oak-2", "step": "verdict"}]}
    doc = gr.read_requests(ws.root)
    assert doc["open"] == [{k: res[k] for k in ("request_id", "file", "sha256", "asked_at",
                                                 "steps")}]
    # Nothing outside guide/requests/: the two folders and the one file.
    after = gf.tree(ws.root)
    added = {k: v for k, v in after.items() if before.get(k) != v}
    assert set(added) == {"guide/", "guide/requests/", res["file"]}
    assert not any(k.startswith("inbox/answers") for k in added)


def test_write_says_when_it_was_asked(ws):
    res = gr.write_request(ws.root, [{"case_id": "oak-1", "step": "run"}])
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", res["asked_at"])


@pytest.mark.parametrize("steps, why", [
    ([], "steps is not a list of steps"),
    ("oak-1", "steps is not a list of steps"),
    ([{"case_id": "oak-1", "step": "plan", "note": "x"}], "a step holds exactly"),
    (["oak-1"], "a step holds exactly"),
    ([{"case_id": "oak-1", "step": "file"}], "'file' is not a step"),
    ([{"case_id": "../oak", "step": "plan"}], "'../oak' is not a finding ID"),
    ([{"case_id": "oak-1", "step": "plan"}] * 2, "the same step is asked twice"),
    ([{"case_id": f"oak-{i}", "step": "run"} for i in range(gr.MAX_STEPS + 1)],
     "more than 20 steps"),
])
def test_write_refuses_what_is_not_a_request(ws, steps, why):
    before = gf.tree(ws.root)
    with pytest.raises(gr.RequestError) as exc:
        gr.write_request(ws.root, steps, at=AT)
    assert str(exc.value).startswith(why)
    assert gf.tree(ws.root) == before


def test_write_never_goes_over_an_existing_file(ws, monkeypatch):
    first = gr.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"}], at=AT)
    old = (ws.root / first["file"]).read_bytes()
    ids = iter([first["request_id"], "20261125T100200Z-0000beef"])
    monkeypatch.setattr(gr, "_new_id", lambda: next(ids))
    second = gr.write_request(ws.root, [{"case_id": "oak-2", "step": "run"}], at=AT)
    assert second["request_id"] == "20261125T100200Z-0000beef"
    assert (ws.root / first["file"]).read_bytes() == old
    # A name always taken: refused, nothing written over, no temp left.
    monkeypatch.setattr(gr, "_new_id", lambda: first["request_id"])
    with pytest.raises(gr.RequestError, match="no free request ID"):
        gr.write_request(ws.root, [{"case_id": "oak-3", "step": "run"}], at=AT)
    assert (ws.root / first["file"]).read_bytes() == old
    assert sorted(p.name for p in gr.requests_dir(ws.root).iterdir()) == sorted(
        [f"{first['request_id']}.json", "20261125T100200Z-0000beef.json"])


def test_write_never_goes_through_a_link_at_the_new_name(ws, tmp_path, monkeypatch):
    target = tmp_path / "target"
    gr.requests_dir(ws.root).mkdir(parents=True)
    (gr.requests_dir(ws.root) / "20261125T100200Z-0000dead.json").symlink_to(target)
    ids = iter(["20261125T100200Z-0000dead", "20261125T100200Z-0000beef"])
    monkeypatch.setattr(gr, "_new_id", lambda: next(ids))
    res = gr.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"}], at=AT)
    assert res["request_id"] == "20261125T100200Z-0000beef"
    assert not target.exists()


@pytest.mark.parametrize("where", ["guide", "guide/requests"])
def test_write_refuses_a_linked_folder(ws, tmp_path, where):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if where == "guide/requests":
        (ws.root / "guide").mkdir()
    (ws.root / where).symlink_to(elsewhere, target_is_directory=True)
    before = gf.tree(ws.root)
    with pytest.raises(gr.RequestError, match="is a link or not a folder"):
        gr.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"}], at=AT)
    assert list(elsewhere.iterdir()) == []
    assert gf.tree(ws.root) == before


def test_write_refuses_a_file_where_a_folder_goes(ws):
    (ws.root / "guide").write_text("x", encoding="utf-8")
    with pytest.raises(gr.RequestError, match="guide/ is a link or not a folder"):
        gr.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"}], at=AT)


def test_write_makes_no_workspace(tmp_path):
    with pytest.raises(gr.RequestError, match="can't be opened"):
        gr.write_request(tmp_path / "none", [{"case_id": "oak-1", "step": "plan"}], at=AT)
    assert not (tmp_path / "none").exists()


# --------------------------------------------------------------------------- #
# close_requests: one handled line per request, judged from the map
# --------------------------------------------------------------------------- #


def ask(ws, *steps, at=AT):
    return gr.write_request(ws.root, [{"case_id": c, "step": s} for c, s in steps], at=at)


def listed(ws):
    """What the run's last list names: each request open now (ID:SHA)."""
    return [gr.listed_form(r) for r in gr.read_requests(ws.root)["open"]]


def close(ws, environ=None, names=None):
    return gr.close_requests(ws.root, by="a test", at="2026-11-26T06:00:00Z",
                             listed=listed(ws) if names is None else names,
                             environ={} if environ is None else environ)


def only_results(res):
    assert len(res["closed"]) == 1
    return res["closed"][0]["results"]


def test_close_done(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    ask(ws, ("oak-1", "checkout"))
    [r] = only_results(close(ws))
    assert r["case_id"] == "oak-1" and r["step"] == "checkout" and r["result"] == "done"
    assert r["why"].startswith("at the version oak runs")


def test_close_not_needed_a_skipped_step(ws):
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(1, approved=gf.approval("plan")), rung=1)
    ask(ws, ("oak-1", "run"))
    [r] = only_results(close(ws))
    assert r == {"case_id": "oak-1", "step": "run", "result": "not-needed",
                 "why": "not needed: no simulator"}


def test_close_not_needed_a_done_finding(ws):
    ws.case("oak-1", stage="verdict", status="closed", verdict=gf.verdict("nothing-to-do"),
            answer=gf.answer(), closed=gf.closed("nothing-to-do", "2026-11-24T08:00:00Z"))
    ask(ws, ("oak-1", "work-item"))
    [r] = only_results(close(ws))
    assert r["result"] == "not-needed"
    assert r["why"] == "the finding ended: nothing to do"


def test_close_left_at_a_go(ws):
    ws.case("oak-1", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2),
            rung=2)
    ws.go_item("plan-approval", case_id="oak-1", code="PLAN42")
    entry = moving_on.next_steps(ws.root, case_id="oak-1", environ={})["findings"][0]
    assert entry["stop"] == "go"
    ask(ws, ("oak-1", "plan"))
    [r] = only_results(close(ws))
    assert r["result"] == "left"
    assert r["why"] == "waits on your go: approve a test plan"


def test_close_left_unattended_with_the_rule_off(ws):
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(1, approved=gf.approval("plan")), rung=1)
    env = {"ASCENDER_UNATTENDED": "1"}
    entry = moving_on.next_steps(ws.root, case_id="oak-1", environ=env)["findings"][0]
    assert entry["step"] == "study" and entry["stop"] == "session"
    ask(ws, ("oak-1", "answer"))
    [r] = only_results(close(ws, environ=env))
    assert r["result"] == "left"
    assert r["why"] == f"needs a session with you here: {entry['why']}"
    # The same finding with you here: it may go on, so it was just not done.
    p = gf.Workspace(ws.root.parent / "ws2")
    p.case("oak-1", stage="run", checkouts=[gf.checkout()],
           plan=gf.plan(1, approved=gf.approval("plan")), rung=1)
    ask(p, ("oak-1", "answer"))
    [r] = only_results(close(p))
    assert r["result"] == "left"
    assert r["why"].startswith("not done in this run; it goes on next with doing the study")


def test_close_refused_no_such_finding(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    ask(ws, ("oak-9", "plan"), ("oak-1", "checkout"))
    res = close(ws)
    assert [(r["case_id"], r["result"], r["why"]) for r in only_results(res)] == [
        ("oak-9", "refused", "no finding oak-9"), ("oak-1", "done", res["closed"][0][
            "results"][1]["why"])]


def test_close_refused_a_bad_file(ws, tmp_path):
    p = put(ws.root, "bad-1.json", good(go="yes"))
    (tmp_path / "t.json").write_bytes(doc_bytes(good()))
    (gr.requests_dir(ws.root) / "linked.json").symlink_to(tmp_path / "t.json")
    res = close(ws)
    by_id = {l["request_id"]: l for l in res["closed"]}
    assert set(by_id) == {"bad-1", "linked"}
    assert by_id["bad-1"]["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
    assert by_id["bad-1"]["results"] == [
        {"case_id": None, "step": None, "result": "refused",
         "why": "not a request: holds more than a list of steps: go"}]
    assert by_id["linked"]["sha256"] is None
    assert by_id["linked"]["results"][0]["result"] == "refused"
    # Handled once: not listed again, and no second line.
    doc = gr.read_requests(ws.root)
    assert doc["bad"] == [] and doc["problems"] == []
    assert close(ws)["closed"] == []
    assert len(handled_lines(ws.root)) == 2
    # A bad file needs no listing: it is never acted on, so it is closed anyway.
    put(ws.root, "bad-2.json", b"not json")
    assert [l["request_id"] for l in close(ws, names=[])["closed"]] == ["bad-2"]


def test_close_writes_the_handled_line_and_is_safe_twice(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"))
    f = ws.root / req["file"]
    old = f.read_bytes()
    first = close(ws)
    assert handled_lines(ws.root) == first["closed"]
    line = first["closed"][0]
    assert line["schema"] == gr.HANDLED_SCHEMA and line["request_id"] == req["request_id"]
    assert line["sha256"] == req["sha256"]
    assert line["handled_at"] == "2026-11-26T06:00:00Z" and line["handled_by"] == "a test"
    assert all(r["result"] in gr.RESULTS for r in line["results"])
    assert gr.read_requests(ws.root)["open"] == []
    before = gf.tree(ws.root)
    assert close(ws) == {"closed": [], "kept": [], "problems": []}
    # The same listed command again: closed already, so nothing and no problem.
    assert close(ws, names=[gr.listed_form(req)]) == {"closed": [], "kept": [],
                                                       "problems": []}
    assert gf.tree(ws.root) == before
    # The request file is never changed or deleted.
    assert f.read_bytes() == old


def test_close_with_nothing_open_writes_nothing(ws):
    before = gf.tree(ws.root)
    assert close(ws) == {"closed": [], "kept": [], "problems": []}
    assert gf.tree(ws.root) == before


def test_close_keeps_a_request_asked_after_the_runs_last_list(ws):
    """The page wrote a request after the run's last list: the run never
    saw it, so closing keeps it open for the next run (review of build
    step 3: it used to be closed as "left", and the click was lost)."""
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    ws.case("elm-2", stage="plan", checkouts=[gf.checkout()])
    seen = ask(ws, ("elm-2", "checkout"))
    doc = moving_on.next_steps(ws.root, environ={})
    assert doc["requests"] == [r for r in gr.read_requests(ws.root)["open"]]
    close_cmd = doc["last"][0]
    assert close_cmd == f"ascender move-on requests --close --listed {gr.listed_form(seen)}"
    late = ask(ws, ("oak-1", "plan"), at="2026-11-25T10:05:00Z")    # during the run
    names = close_cmd.split("--listed ")[1:]
    res = close(ws, names=[n.strip() for n in names])
    assert [l["request_id"] for l in res["closed"]] == [seen["request_id"]]
    assert res["kept"] == [late["request_id"]] and res["problems"] == []
    # The next run sees it, puts its finding first, and closes it.
    q = gr.read_requests(ws.root)
    assert [r["request_id"] for r in q["open"]] == [late["request_id"]]
    doc = moving_on.next_steps(ws.root, environ={})
    assert doc["findings"][0]["case_id"] == "oak-1"
    assert doc["last"][0].endswith(f"--listed {gr.listed_form(late)}")
    res = close(ws)
    assert [l["request_id"] for l in res["closed"]] == [late["request_id"]]
    assert gr.read_requests(ws.root)["open"] == []


def test_close_with_none_listed_closes_no_request(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"))
    before = gf.tree(ws.root)
    assert close(ws, names=[]) == {"closed": [], "kept": [req["request_id"]],
                                   "problems": []}
    assert gf.tree(ws.root) == before
    assert moving_on.next_steps(ws.root, environ={})["last"][0] == gr.close_command(
        [req])


def test_close_a_listed_request_whose_file_changed_is_not_closed(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"))
    name = gr.listed_form(req)
    f = ws.root / req["file"]
    f.write_bytes(doc_bytes(good(steps=[{"case_id": "oak-1", "step": "plan"}])))
    res = close(ws, names=[name])
    assert res["closed"] == [] and res["kept"] == [req["request_id"]]
    assert res["problems"] == [f"request {req['request_id']} was listed but is not open "
                               "now (its file changed or is gone); not closed"]
    assert not gr.handled_path(ws.root).exists()


@pytest.mark.parametrize("bad", ["oak", "oak:", "r-1:abc", "r-1:" + "A" * 12,
                                 "../x:" + "a" * 12, "r-1:" + "a" * 65])
def test_close_refuses_a_listed_name_that_is_not_id_sha(ws, bad):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    ask(ws, ("oak-1", "checkout"))
    before = gf.tree(ws.root)
    with pytest.raises(gr.RequestError, match="is not ID:SHA"):
        close(ws, names=[bad])
    with pytest.raises(gr.RequestError, match="is a list of ID:SHA"):
        close(ws, names="r-1:" + "a" * 12)
    assert gf.tree(ws.root) == before


def test_the_full_sha256_is_a_listed_form_too(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"))
    res = close(ws, names=[f"{req['request_id']}:{req['sha256']}"])
    assert [l["request_id"] for l in res["closed"]] == [req["request_id"]]


def test_close_refuses_a_linked_handled_record(ws, tmp_path):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"))
    other = tmp_path / "other.jsonl"
    other.write_text("", encoding="utf-8")
    gr.handled_path(ws.root).symlink_to(other)
    with pytest.raises(gr.RequestError, match="is a link or not a regular file"):
        close(ws)
    assert other.read_text(encoding="utf-8") == ""
    assert gr.handled_path(ws.root).is_symlink()
    assert [r["request_id"] for r in gr.read_requests(ws.root)["open"]] == [req["request_id"]]


def test_close_keeps_the_old_lines(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    gr.requests_dir(ws.root).mkdir(parents=True)
    gr.handled_path(ws.root).write_text("an old line that does not read", encoding="utf-8")
    ask(ws, ("oak-1", "checkout"))
    res = close(ws)
    text = gr.handled_path(ws.root).read_text(encoding="utf-8")
    assert text.startswith("an old line that does not read\n")
    assert text.endswith("\n") and len(text.splitlines()) == 2
    assert len(res["closed"]) == 1


def test_close_needs_who(ws):
    with pytest.raises(gr.RequestError, match="who closes"):
        gr.close_requests(ws.root, by=" ", listed=[])


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("before_sub", [True, False])
def test_cli_lists_and_writes_nothing(ws, capsys, before_sub):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"), ("oak-1", "plan"))
    put(ws.root, "bad-1.json", good(note="hi"))
    argv = (["move-on", "--workspace", str(ws.root), "requests"] if before_sub
            else ["move-on", "requests", "--workspace", str(ws.root)])
    before = gf.tree(ws.root)
    rc, out = run_cli(argv + ["--json"], capsys)
    assert rc == 0 and json.loads(out) == gr.read_requests(ws.root)
    rc, out = run_cli(argv, capsys)
    assert rc == 0
    assert out.rstrip("\n").split("\n") == gr.lines(gr.read_requests(ws.root))
    assert f"  {req['request_id']} (asked {AT}):" in out
    assert "    finding oak-1: Code checked out" in out
    assert "    finding oak-1: Test plan" in out
    assert "  guide/requests/bad-1.json: holds more than a list of steps: note" in out
    assert "case" not in words(out)
    assert gf.tree(ws.root) == before


@pytest.mark.parametrize("before_sub", [True, False])
def test_cli_close(ws, capsys, before_sub):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"), ("oak-9", "plan"))
    put(ws.root, "bad-1.json", b"not json")
    late = ask(ws, ("oak-1", "plan"), at="2026-11-25T10:09:00Z")
    argv = (["move-on", "--workspace", str(ws.root), "requests", "--close"] if before_sub
            else ["move-on", "requests", "--close", "--workspace", str(ws.root)])
    rc, out = run_cli(argv + ["--by", "the scheduled run", "--listed",
                              gr.listed_form(req)], capsys)
    assert rc == 0
    assert "Closed 2 requests:" in out
    assert (f"Kept for the next run (1 request this run did not list): "
            f"{late['request_id']}") in out
    assert f"  {req['request_id']}:" in out
    assert "    finding oak-1, Code checked out: done: at the version oak runs" in out
    assert "    finding oak-9, Test plan: refused: no finding oak-9" in out
    assert "    the file: refused: not a request: not JSON" in out
    assert "case" not in words(out)
    assert {l["handled_by"] for l in handled_lines(ws.root)} == {"the scheduled run"}
    rc, out = run_cli(argv + ["--json"], capsys)
    assert rc == 0 and json.loads(out) == {"closed": [], "kept": [late["request_id"]],
                                           "problems": []}
    rc, out = run_cli(argv + ["--listed", gr.listed_form(late)], capsys)
    assert rc == 0 and "Closed 1 request:" in out
    rc, out = run_cli(argv, capsys)
    assert rc == 0 and out == "No request to close.\n"
    rc, out = run_cli(argv + ["--listed", "nope"], capsys)
    assert rc == 1 and out.startswith("STOPPED: 'nope' is not ID:SHA")


def test_cli_empty(ws, capsys):
    rc, out = run_cli(["move-on", "requests", "--workspace", str(ws.root)], capsys)
    assert rc == 0 and out == "No request from the page waits for this run.\n"


def test_cli_stops_on_a_linked_handled_record(ws, capsys, tmp_path):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    req = ask(ws, ("oak-1", "checkout"))
    (tmp_path / "other.jsonl").write_text("", encoding="utf-8")
    gr.handled_path(ws.root).symlink_to(tmp_path / "other.jsonl")
    rc, out = run_cli(["move-on", "requests", "--close", "--workspace", str(ws.root),
                       "--listed", gr.listed_form(req)], capsys)
    assert rc == 1 and out.startswith("STOPPED: guide/requests/handled.jsonl is a link")


def test_cli_with_no_workspace_to_tell(capsys, monkeypatch, tmp_path):
    from detectors.core import facts

    def none():
        raise facts.FactsError("no workspace here")
    monkeypatch.setattr(facts, "find_workspace", none)
    from ascender import cli
    assert cli.main(["move-on", "requests"]) == 2


def test_the_request_steps_are_map_steps():
    from ascender import guide
    assert set(gr.REQUEST_STEPS) <= set(guide.STEPS)
    assert set(gr.REQUEST_STEPS) == set(guide.STEPS) - {"seen", "grouped"}
