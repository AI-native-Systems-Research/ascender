"""The local page (`ascender ui`) on a made-up workspace: a finding's view,
the server's checks, and the actions writing what the CLI writes, through
the page's JSON (ascender/ui/server.py, api.py).

Each test starts its own server on a free port, in a thread, and stops only
that server (never anything by name)."""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlencode

import pytest

import phase3_fakes as fk
from ascender import cli, inbox, knowledge, ledger, tick, unattended
from ascender.cases import edit, stages, store
from ascender.rules import drafts
from ascender.ui import data, server
from ui_fakes import Running
from detectors.core import facts

AT = "2026-11-23T10:00:00Z"
OAK = "oak-20261114-goal-errors"
ELM = "elm-20261114-goal-errors"


def _make_ws(root: Path) -> Path:
    ws = fk.write_workspace(root)
    for day in ("2026-11-14", "2026-11-15"):
        fk.write_day(ws, day, errors={"oak": (10000.0, 50.0), "elm": (10000.0, 50.0),
                                      "pine": (1e4, 5.0)})
    tick.run(ws, snapshots=["2026-11-14", "2026-11-15"], group_mode="auto", at=AT,
             out=lambda s: None)
    return ws


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = _make_ws(tmp_path / "ws")
    assert {c["case_id"] for c in store.LocalWorkQueue(w).all()} == {OAK, ELM}
    return w


@pytest.fixture
def ui(ws):
    r = Running(ws)
    yield r
    r.stop()


def _digest(ws, cid):
    return data.case_digest(ws, cid)


# --------------------------------------------------------------------------- #
# Step 1: what the page reads
# --------------------------------------------------------------------------- #


def test_every_finding_is_in_all_and_the_session_names_the_cluster(ui, ws):
    # Every finding is under All, under its state (issue #148).
    shown = [c["id"] for c in ui.cards("all") if c["type"] == "finding"]
    assert sorted(shown) == sorted(c["case_id"] for c in store.LocalWorkQueue(ws).all())
    st, s = ui.get("/api/session")
    assert st == 200 and s["cluster_id"] == data.cluster_info(ws)["cluster_id"]


def test_a_closed_finding_is_under_done_with_how_it_ended(ui, ws):
    edit.close(ws, ELM, as_="nothing-to-do", reason="fine as is", who="the owner",
               source="chat", at=AT)
    done = [c for c in ui.cards("done") if c["type"] == "finding"]
    assert [c["id"] for c in done] == [ELM]
    assert "nothing to do" in done[0]["ask"].lower()


def test_the_finding_view_has_every_part_and_sends_text_as_data(ui, ws):
    q = store.LocalWorkQueue(ws)
    c = q.get(OAK)
    c["title"] = "<script>alert(1)</script>"
    q.save(c)
    inbox.write_item(ws, day="2026-11-15", kind="blind-spot", key=["x"], title="A value",
                     body="Say the value.", choices=[{"choice": "supplied", "means": "x"},
                                                     {"choice": "skip", "means": "y"}],
                     cluster_id=c["cluster_id"], pool_id="oak", case_id=OAK)
    study = store.case_dir(ws, OAK) / "studies" / OAK
    study.mkdir(parents=True)
    (study / "plan.md").write_text("# The plan\n")
    c = q.get(OAK)
    c["studies"] = [{"slug": OAK, "path": f"cases/{OAK}/studies/{OAK}", "repo": "r"}]
    q.save(c)
    v = ui.finding(OAK)
    # The title is data: the window sets it as text, so it is sent as it is.
    assert v["finding"]["title"] == "<script>alert(1)</script>"
    n_items = len([i for i in inbox.walk(ws) if i.get("case_id") == OAK])
    assert len(v["items"]) == n_items
    mine = next(i for i in inbox.items(ws) if i["kind"] == "blind-spot")
    item = v["items"][mine["item_id"]]
    assert "choice: supplied    # one of: supplied, skip" in item["words"]
    assert item["answer_file"] == str(inbox.answer_path(ws, mine["item_id"]))
    assert item["digest"] == data.item_digest(ws, mine["item_id"])
    assert v["digest"] == data.case_digest(ws, OAK)
    assert len(v["grid"]["rows"]) == 1 and v["events"]
    # The grid: one column per day.
    assert v["grid"]["days"] == ["2026-11-14", "2026-11-15"]
    # The study file is a receipt, opened read only and laid out.
    assert {"label": "plan.md", "path": f"studies/{OAK}/plan.md", "kind": "study"} \
        in v["receipts"]
    st, f = ui.get(f"/api/file/{OAK}?" + urlencode({"p": f"studies/{OAK}/plan.md"}))
    assert st == 200 and f["text"] == "# The plan\n"
    assert f["html"] == "<h3>The plan</h3>"          # laid out from its Markdown


def test_a_finding_shows_the_line_of_its_slo_flag_and_none_for_a_rule(ui, ws):
    """The evidence charts draw the line (ascender/evidence.py) of each flag
    from the SLO, shape or tier check, picked by its key, on its newest day;
    a rule pack flag has none."""
    day = "2026-11-16"
    wins = [{"start": f"{h:02d}:00", "requests": 400, "share": 0.01, "result": "met"}
            for h in range(24)]
    wins[7] = {"start": "07:00", "requests": 400, "share": 0.2, "result": "missed"}
    p = ws / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"pools": {"oak": {"goals": [{"id": "errors", "slo": {
        "window": "1h", "tiers": {
            "60": {"allowed_share": 0.05, "windows": wins,
                   "worst": {"start": "07:00", "share": 0.2}},
            "40": {"allowed_share": 0.05, "windows": wins}}}}]}}}), encoding="utf-8")
    q = store.LocalWorkQueue(ws)
    cluster_id = q.get(OAK)["cluster_id"]
    cid = "oak-20261116-made-up"
    c = store.new_case(case_id=cid, cluster_id=cluster_id, pool_id="oak", namespace=None,
                       title="Made-up finding", cause_label="made-up",
                       baseline={"snapshot_id": day}, goal={"goal_id": None},
                       opened_by="the agent", opened_from="signals", at=AT)
    for fp, key in (("sig-slo", {"source": "slo", "goal": "errors", "tier": "60",
                                 "kind": "window", "pool": "oak", "cluster": cluster_id}),
                    ("sig-rule", {"source": "rule_pack", "rule": "made-up-rule",
                                  "pool": "oak", "cluster": cluster_id}),
                    ("sig-shape", {"source": "shape", "dimension": "tier_mix", "part": "60",
                                   "pool": "oak", "cluster": cluster_id})):
        store.add_signal(c, {"fingerprint": fp, "snapshot_id": day, "key": key,
                             "source": key["source"], "pool_id": "oak",
                             "key_text": f"made-up {key['source']} flag", "level": "missed"})
    q.save(c)
    v = data.case_view(ws, cid)
    assert [(r["source"], r["day"]) for r in v["evidence"]] == [("slo", day), ("shape", day)]
    slo_row, shape_row = v["evidence"]
    assert slo_row["record"]["key"] == {"goal": "errors", "tier": "60"}
    assert slo_row["record"]["caption"].startswith("worst 07:00 UTC: 20.0% over")
    assert shape_row["record"] is None and "no line for it on 2026-11-16" in shape_row["why"]
    got = ui.finding(cid)["evidence"]
    assert [r["source"] for r in got] == ["slo", "shape"]      # the rule's flag has none
    svg = got[0]["record"]["svg"]
    assert svg.count('<svg class="ev"') == 1 and "worst 07:00 UTC: 20.0% over" in svg
    assert "style=" not in svg
    assert got[1]["record"] is None
    # a finding with only a rule pack flag (or none from these checks) shows none
    assert ui.finding(OAK)["evidence"] == []


def test_a_closed_finding_says_how_it_ended_and_offers_only_reopen(ui, ws):
    edit.close(ws, ELM, as_="cant-tell", reason="no data", who="the owner", source="chat",
               at=AT)
    v = ui.finding(ELM)
    assert v["status"] == "closed"
    assert v["finding"]["ended"]["text"] == "can't tell from here"
    assert [b["do"] for b in v["finding"]["buttons"]] == ["reopen-finding"]


def test_a_go_item_is_a_go_with_its_other_choices(ui, ws):
    """A go on the page is one click, then Confirm: no code to type
    (findings guide design, owner 2026-11-25). The item says it is a go, and
    gives rework and deny besides."""
    inbox.write_item(ws, day="2026-11-15", kind="plan-approval", key=["p"], title="Go?",
                     body="A plan.", choices=[{"choice": "go", "means": "run"}],
                     cluster_id="c", pool_id="oak", case_id=OAK)
    iid = next(p.stem for p in inbox.inbox_dir(ws).glob("*plan-approval*.md"))
    it = ui.item(iid)["item"]
    assert it["is_go"] is True and it["state"] == "open"
    assert [c["choice"] for c in it["choice_words"]] == ["go", "rework", "deny"]
    assert it["digest"] == data.item_digest(ws, iid)


def test_an_unknown_finding_is_a_404(ui):
    for cid in ("no-such-case", ".."):
        st, res = ui.get(f"/api/finding/{cid}")
        assert st == 404 and res["kind"] == "not-found"


# --------------------------------------------------------------------------- #
# The fingerprint
# --------------------------------------------------------------------------- #


def test_the_fingerprint_changes_only_when_a_case_inbox_or_request_file_changes(ws):
    a = data.fingerprint(ws)
    assert data.fingerprint(ws) == a
    (ws / "objective.yaml").write_text((ws / "objective.yaml").read_text() + "\n")
    assert data.fingerprint(ws) == a
    p = store.case_dir(ws, OAK) / store.CASE_FILE
    p.write_text(p.read_text() + " ")
    b = data.fingerprint(ws)
    assert b != a
    inbox.write_item(ws, day="2026-11-15", kind="due", key=["d"], title="t", body="b",
                     choices=[{"choice": "ok", "means": "m"}], cluster_id="c", pool_id="oak")
    c = data.fingerprint(ws)
    assert c != b
    # A "Do this now" request queued from the page reloads it too (findings
    # guide design, owner 2026-11-25); other guide/ files do not.
    from ascender import guide_requests
    (ws / "guide").mkdir(exist_ok=True)
    (ws / "guide" / "run-costs.jsonl").write_text("{}\n")
    assert data.fingerprint(ws) == c
    guide_requests.write_request(ws, [{"case_id": OAK, "step": "plan"}])
    assert data.fingerprint(ws) != c


@pytest.mark.parametrize("linked", ["guide", "guide/requests"])
def test_the_fingerprint_does_not_follow_a_link_at_guide_or_its_requests(ws, tmp_path,
                                                                         linked):
    """A link at guide/ or guide/requests/ is not followed (as
    guide_requests does not follow it): the page's change check never reads
    names, sizes or times of files outside the workspace, so a change out
    there does not change the value (step 4 review)."""
    outside = tmp_path / "outside"
    target = outside / "requests" if linked == "guide" else outside
    target.mkdir(parents=True)
    (target / "a.json").write_text("{}")
    link = ws / linked
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() and not link.is_symlink():
        shutil.rmtree(link)
    link.symlink_to(outside, target_is_directory=True)
    a = data.fingerprint(ws)
    (target / "a.json").write_text('{"changed": true}')
    (target / "b.json").write_text("{}")
    os.utime(target / "a.json", ns=(1, 1))
    assert data.fingerprint(ws) == a


def test_the_changed_answer_is_the_fingerprints(ui, ws):
    st, res = ui.get("/api/changed")
    assert st == 200 and res == {"fingerprint": data.fingerprint(ws),
                                 "config": data.config_fingerprint(ws)}


# --------------------------------------------------------------------------- #
# Step 2: token, local only, Origin
# --------------------------------------------------------------------------- #


def _raw(ui, method, path, headers, body=None):
    """A request with exactly these headers (a wrong cookie or token)."""
    c = http.client.HTTPConnection("127.0.0.1", ui.srv.port, timeout=10)
    h = {"Host": f"127.0.0.1:{ui.srv.port}", **headers}
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out[0]


def test_it_listens_on_this_machine_only(ui):
    assert ui.srv.server_address[0] == "127.0.0.1"


def test_no_token_or_a_wrong_token_is_refused(ui):
    for path in ("/", f"/api/finding/{OAK}", "/api/changed", "/web/app.js", "/api/session"):
        assert ui.get(path, cookie=False)[0] == 403, path
        assert _raw(ui, "GET", path, {"Cookie": f"{ui.srv.cookie}=wrong"}) == 403, path
    assert ui.get("/?t=wrong", cookie=False)[0] == 403


def test_the_link_sets_the_cookie_and_drops_the_token_from_the_address(ui):
    st, h, _ = ui.req("GET", f"/?t={ui.srv.token}&show=all", cookie=False)
    assert st == 303 and h["Location"] == "/?show=all"
    assert h["Set-Cookie"].startswith(f"{ui.srv.cookie}={ui.srv.token};")
    assert "HttpOnly" in h["Set-Cookie"] and "SameSite=Strict" in h["Set-Cookie"]


def test_a_wrong_host_is_refused(ui):
    assert ui.get("/", host="evil.example:80")[0] == 403
    assert ui.get("/api/inbox", host=f"127.0.0.1:{ui.srv.port + 1}")[0] == 403


def test_pages_forbid_outside_scripts_and_framing(ui):
    _, h, _ = ui.req("GET", "/")
    assert "script-src 'self'" in h["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"]
    assert h["Referrer-Policy"] == "same-origin"


def _close_form(ws):
    return {"step": "do", "digest": _digest(ws, OAK), "as": "nothing-to-do", "reason": "fine",
            "who": "the owner"}


CLOSE = Running.action_path("close", OAK)


def test_an_action_needs_post_origin_cookie_token_and_json(ui, ws):
    before = (store.case_dir(ws, OAK) / store.CASE_FILE).read_bytes()
    assert ui.get(CLOSE)[0] == 405
    assert ui.get(Running.action_path("ask"))[0] == 405
    assert ui.post(CLOSE, _close_form(ws), origin=False)[0] == 403
    assert ui.post(CLOSE, _close_form(ws), origin_value="http://evil.example")[0] == 403
    assert ui.post(CLOSE, _close_form(ws), cookie=False)[0] == 403
    assert ui.post(CLOSE, _close_form(ws), token=False)[0] == 403
    body = json.dumps(_close_form(ws)).encode()
    assert _raw(ui, "POST", CLOSE, {"Cookie": f"{ui.srv.cookie}={ui.srv.token}",
                                    "Origin": ui.srv.origin, "Content-Type": "application/json",
                                    server.TOKEN_HEADER: "wrong"}, body) == 403
    assert ui.req("POST", CLOSE, raw=body, ctype="application/x-www-form-urlencoded")[0] == 415
    assert (store.case_dir(ws, OAK) / store.CASE_FILE).read_bytes() == before


def test_a_file_outside_the_case_folder_is_not_opened(ui, ws):
    (ws / "secret.txt").write_text("no")
    other = store.case_dir(ws, ELM) / store.CASE_FILE
    (store.case_dir(ws, OAK) / "link.txt").symlink_to(ws / "secret.txt")
    (store.case_dir(ws, OAK) / "dirlink").symlink_to(store.case_dir(ws, ELM))
    for p in ("../../secret.txt", f"../{ELM}/case.json", "link.txt", "dirlink/case.json",
              str(other), "/etc/passwd", ""):
        st, res = ui.get(f"/api/file/{OAK}?" + urlencode({"p": p}))
        assert st == 404, p
        assert "text" not in res


# --------------------------------------------------------------------------- #
# Steps 3 to 5: the actions write what the CLI writes, but for the source
# --------------------------------------------------------------------------- #


def _norm_case(c):
    c = json.loads(json.dumps(c))
    if c.get("closed"):
        c["closed"]["source"] = "*"
    for q in c.get("questions") or []:
        q["source"] = "*"
    return c


def _norm_events(evs):
    out = []
    for e in evs:
        e = dict(e)
        e.pop("event_id")
        e["source"] = "*"
        if "was_closed" in e["detail"]:
            e["detail"] = dict(e["detail"], was_closed=dict(e["detail"]["was_closed"],
                                                            source="*"))
        out.append(e)
    return out


def _same_as_cli(ws, tmp_path, monkeypatch, cli_argv, do_ui, ids):
    """Run the CLI on a copy of the workspace and the page on the other; the
    cases and events must match but for the source."""
    monkeypatch.setattr(ledger, "now_text", lambda: AT)
    cli_ws = tmp_path / "cli-ws"
    shutil.copytree(ws, cli_ws, symlinks=True)
    assert cli.main(cli_argv + ["--workspace", str(cli_ws)]) == 0
    do_ui()
    qa, qb = store.LocalWorkQueue(ws), store.LocalWorkQueue(cli_ws)
    assert sorted(c["case_id"] for c in qa.all()) == sorted(c["case_id"] for c in qb.all())
    ui_evs = []
    for cid in ids(qa):
        assert _norm_case(qa.get(cid)) == _norm_case(qb.get(cid)), cid
        assert _norm_events(qa.events(cid)) == _norm_events(qb.events(cid)), cid
        ui_evs += [e for e in qa.events(cid) if e["at"] == AT and e["who"] == "the owner"]
        gp = store.case_dir(ws, cid) / store.GROUPING_FILE
        if gp.is_file():
            assert gp.read_text() == (store.case_dir(cli_ws, cid) / store.GROUPING_FILE
                                      ).read_text().replace("(chat)", "(ui)")
    assert ui_evs and all(e["source"] == "ui" for e in ui_evs)


def test_close_writes_what_the_cli_writes(ui, ws, tmp_path, monkeypatch):
    def go():
        st, res = ui.act(f"/case/{OAK}/close", {"digest": _digest(ws, OAK),
                                                "as": "nothing-to-do",
                                                "reason": "fine as is", "who": "the owner"})
        assert st == 200, res
        assert res["done"]["key"] == "closed"
        assert res["done"]["open"] == {"type": "finding", "id": OAK}
    _same_as_cli(ws, tmp_path, monkeypatch,
                 ["case", "close", OAK, "--as", "nothing-to-do", "--reason", "fine as is",
                  "--who", "the owner"], go, lambda q: [OAK])
    assert store.LocalWorkQueue(ws).get(OAK)["closed"]["source"] == "ui"


def test_reopen_writes_what_the_cli_writes(ui, ws, tmp_path, monkeypatch):
    edit.close(ws, OAK, as_="nothing-to-do", reason="x", who="the owner", source="chat",
               at="2026-11-22T00:00:00Z")

    def go():
        st, res = ui.act(f"/case/{OAK}/reopen", {"digest": _digest(ws, OAK),
                                                 "reason": "it is back", "who": "the owner"})
        assert st == 200 and "done" in res, res
    _same_as_cli(ws, tmp_path, monkeypatch,
                 ["case", "reopen", OAK, "--reason", "it is back", "--who", "the owner"], go,
                 lambda q: [OAK])


def test_merge_writes_what_the_cli_writes(ui, ws, tmp_path, monkeypatch):
    def go():
        st, res = ui.act(f"/case/{OAK}/merge", {"digest": _digest(ws, OAK), "other": ELM,
                                                "keep": "this", "duplicate": "1",
                                                "reason": "one cause", "who": "the owner"})
        assert st == 200, res
        assert res["done"]["open"] == {"type": "finding", "id": OAK}
    _same_as_cli(ws, tmp_path, monkeypatch,
                 ["case", "merge", OAK, ELM, "--duplicate", "--reason", "one cause", "--who",
                  "the owner"], go, lambda q: [OAK, ELM])


def test_split_writes_what_the_cli_writes(ui, ws, tmp_path, monkeypatch):
    edit.merge(ws, OAK, ELM, who="the owner", source="chat", reason="r",
               at="2026-11-22T00:00:00Z")
    fp = next(s["fingerprint"] for s in store.LocalWorkQueue(ws).get(OAK)["signals"]
              if s["pool_id"] == "elm")

    def go():
        st, res = ui.act(f"/case/{OAK}/split", {"digest": _digest(ws, OAK),
                                                "signals": [fp], "title": "Elm errors",
                                                "cause_label": "elm-errors",
                                                "reason": "two causes", "who": "the owner"})
        assert st == 200, res
        # It opens the new finding, not the old one.
        opened = res["done"]["open"]
        assert opened["type"] == "finding" and opened["id"] not in (OAK, ELM)
    _same_as_cli(ws, tmp_path, monkeypatch,
                 ["case", "split", OAK, "--signals", fp, "--cause-label", "elm-errors",
                  "--title", "Elm errors", "--reason", "two causes", "--who", "the owner"],
                 go, lambda q: [c["case_id"] for c in q.all()])


def test_ask_writes_what_the_cli_writes(ui, ws, tmp_path, monkeypatch):
    def go():
        st, res = ui.act("/ask", {"question": "why is oak slow at noon each day",
                                  "pool": "oak", "goal": "", "cause_label": "",
                                  "who": "the owner"})
        assert st == 200 and res["done"]["key"] == "asked", res
    _same_as_cli(ws, tmp_path, monkeypatch,
                 ["ask", "why is oak slow at noon each day", "--pool", "oak", "--who",
                  "the owner"], go, lambda q: [c["case_id"] for c in q.all()])


def test_the_confirm_names_the_cli_command(ui, ws):
    c = ui.confirm(f"/case/{OAK}/close", {"digest": _digest(ws, OAK), "as": "cant-tell",
                                          "reason": "no data here", "who": "Sam"})
    assert f"Close finding {OAK} as can't tell from here, by Sam, because: no data here" \
        in c["summary"]
    assert f"ascender case close {OAK} --as cant-tell --who Sam --reason 'no data here'" \
        in c["command"]
    assert c["action"] == {"name": "close", "id": OAK} and c["fields"]["step"] == "do"
    assert store.LocalWorkQueue(ws).get(OAK)["status"] == "open"


# --------------------------------------------------------------------------- #
# Refusals on actions
# --------------------------------------------------------------------------- #


def test_a_case_changed_since_the_page_loaded_is_not_acted_on(ui, ws):
    form = _close_form(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get(OAK)
    c["title"] = "changed by a tick"
    q.save(c)
    st, res = ui.post(CLOSE, form)
    assert st == 409 and res["kind"] == "stale"
    assert "changed since you opened it" in res["error"]
    assert q.get(OAK)["status"] == "open"


def test_an_agent_name_is_refused(ui, ws):
    st, res = ui.post(CLOSE, dict(_close_form(ws), who="agent"))
    assert st == 400 and "name the person" in res["error"]
    assert store.LocalWorkQueue(ws).get(OAK)["status"] == "open"


def test_the_codes_own_refusal_is_shown(ui, ws):
    edit.merge(ws, OAK, ELM, who="the owner", source="chat", reason="r", at=AT)
    st, res = ui.post(Running.action_path("reopen", ELM),
                      {"step": "do", "digest": _digest(ws, ELM), "reason": "x",
                       "who": "the owner"})
    assert st == 400 and f"was merged into {OAK}" in res["error"]


def test_unattended_refuses_each_action(ws):
    r = Running(ws, environ={unattended.ENV: "1"})
    try:
        before = (store.case_dir(ws, OAK) / store.CASE_FILE).read_bytes()
        st, res = r.post(CLOSE, _close_form(ws))
        assert st == 403 and res["kind"] == "unattended" and "unattended" in res["error"]
        assert (store.case_dir(ws, OAK) / store.CASE_FILE).read_bytes() == before
    finally:
        r.stop()


def test_unattended_refuses_to_start(ws):
    out: list[str] = []
    args = server.argparse.Namespace(workspace=str(ws), port=0, no_open=True)
    for name in unattended.NAMES:
        assert server.serve(args, out=out.append, environ={name: "yes"}) == 2
        assert "REFUSED" in out[-1] and name in out[-1]


def test_the_old_flag_name_stops_the_page_before_it_starts(ws):
    # groundwork's old name is refused, whatever its value, even empty.
    args = server.argparse.Namespace(workspace=str(ws), port=0, no_open=True)
    for value in ("1", ""):
        with pytest.raises(unattended.OldFlagName):
            server.serve(args, out=lambda _t: None, environ={unattended.OLD_NAME: value})


# --------------------------------------------------------------------------- #
# Which workspace
# --------------------------------------------------------------------------- #


def test_no_workspace_or_two_stop_with_the_same_words_as_other_commands(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    for n in (0, 2):
        for i in range(n):
            (home / f"w{i}").mkdir(exist_ok=True)
            (home / f"w{i}" / "cluster.yaml").write_text("x")
        with pytest.raises(facts.FactsError) as want:
            facts.find_workspace({}, home)
        with pytest.raises(facts.FactsError) as got:
            server.find_workspace(None, {}, str(home))
        assert str(got.value) == str(want.value)


def test_a_folder_with_no_cluster_yaml_is_refused(tmp_path, capsys):
    args = server.argparse.Namespace(workspace=str(tmp_path), port=0, no_open=True)
    assert server.serve(args, out=lambda s: None, environ={}) == 2
    assert "no cluster.yaml" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# `ui` never counts as a go or an approval
# --------------------------------------------------------------------------- #


def test_ui_is_a_live_owner_source():
    """The owner on the case page counts as the owner in chat: a person, there
    now, refused when unattended."""
    assert "ui" in edit.CASE_SOURCES and "ui" in ledger.HUMAN_SOURCES
    assert ledger.LIVE_SOURCES == ("chat", "ui")
    for fn, err in ((knowledge._human, knowledge.KnowledgeError),
                    (drafts._human, drafts.DraftError), (stages._human, stages.StageError)):
        fn("ui", "the owner", "approving", {})
        with pytest.raises(unattended.Refused):
            fn("ui", "the owner", "approving", {"ASCENDER_UNATTENDED": "1"})
        with pytest.raises(err):
            fn("tick", "the owner", "approving", {})


def test_a_ui_event_counts_as_a_fact_or_rule_approval(tmp_path):
    ev = ledger.make("fact-approved", who="the owner", source="ui", cluster_id="c",
                     pool_id=ledger.CLUSTER, detail={"fact": "f.md", "sha256": "x"})
    got = knowledge.approval(tmp_path, "f.md", b"", events=[ev])
    assert "came from ui" not in got["why"]


def test_the_ui_code_never_names_the_answers_folder():
    """The repo-wide check (test_phase3_tick_safety) covers ascender/ui/ too;
    this says so, so moving the package out of ascender/ would show."""
    root = Path(server.__file__).resolve().parent
    assert root.parent.name == "ascender"
    for f in root.rglob("*"):
        if f.is_file() and f.suffix in (".py", ".js", ".css", ".html"):
            assert "inbox/answers" not in f.read_text(encoding="utf-8"), f


def test_the_host_block_list_names_ascender_ui():
    text = (Path(__file__).resolve().parents[1] / "references" / "host-setup.md").read_text()
    block = re.search(r"```json\n(.*?)\n```", text, re.S)
    assert "Bash(*ascender ui*)" in json.loads(block.group(1))["permissions"]["deny"]
