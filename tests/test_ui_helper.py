"""The helper bot (ascender/ui/helper.py) with a made-up agent: a small
script that prints what it was given (its last argument, its folder and the
ASCENDER_* variables), or one that sleeps until it is stopped.

Every process a test starts is stopped through its own handle (Popen); a
server is stopped through the handle it kept. Never anything by name or by
process ID. Every workspace is made up, under tmp_path."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

import guide_fakes as gf
from ascender import unattended
from ascender.bootstrap import guard
from ascender.ui import helper, server
from detectors.core import facts

DAY = gf.DAY

ECHO = """\
import json, os, sys
print(json.dumps({"prompt": sys.argv[-1], "cwd": os.getcwd(),
                  "unattended": os.environ.get("ASCENDER_UNATTENDED"),
                  "workspace": os.environ.get("ASCENDER_WORKSPACE")}))
"""
SLEEP = """\
import sys, time
print("thinking", flush=True)
time.sleep(60)
"""
FAIL = """\
import sys
print("no luck")
sys.exit(3)
"""


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


def _agent(tmp_path: Path, name: str, body: str) -> str:
    p = tmp_path / "bin" / name
    p.parent.mkdir(exist_ok=True)
    p.write_text(f"#!{sys.executable}\n{body}")
    p.chmod(0o755)
    return str(p)


def _set(ws: Path, argv, folder=None) -> None:
    p = ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text()) or {}
    g = doc.setdefault("guide", {})
    g["helper_command"] = argv
    if folder is not None:
        g["helper_folder"] = str(folder)
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


@pytest.fixture
def gws(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.tick(DAY)
    w.case("oak-1", title="Made-up errors on oak")
    return w.root


@pytest.fixture
def helpers():
    """Every Helper a test makes; any reply still running is stopped
    through its own handle at the end."""
    made: list[helper.Helper] = []

    def make(ws, **kw):
        h = helper.Helper(ws, environ={}, **kw)
        made.append(h)
        return h
    yield make
    for h in made:
        h.stop_all()


def _reply(h: helper.Helper, tid: str) -> tuple[str, dict]:
    text, end = [], {}
    for ev in h.stream(tid):
        if ev.get("end"):
            end = ev
        else:
            text.append(ev["text"])
    return "".join(text), end


def _files(ws: Path) -> dict[str, float]:
    return {str(p.relative_to(ws)): p.stat().st_mtime for p in ws.rglob("*") if p.is_file()}


# --------------------------------------------------------------------------- #


def test_not_set_says_how_to_set_it(gws, helpers):
    s = helper.settings(gws)
    assert s["command"] is None and s["not_set"] == helper.NOT_SET
    with pytest.raises(helper.HelperError, match="No helper command is set"):
        helpers(gws).ask("what is this?")


def _guard(ws: Path) -> None:
    """The Claude Code guard file, as setup's guard step writes it."""
    (ws / ".claude").mkdir()
    (ws / ".claude" / "settings.json").write_text("{}\n")


def test_with_none_named_the_helper_asks_the_setup_agent(gws, helpers):
    # Nothing to set up: the agent setup was run with answers, in the
    # workspace, with nothing written to cluster.yaml for it.
    _guard(gws)
    s = helper.settings(gws)
    assert s["command"] == helper.host_command("claude-code") and s["problem"] is None
    assert s["source"] == "setup" and s["host"] == "claude-code"
    assert s["folder"] == str(gws.resolve())
    seen = []

    def popen(argv, **kw):                       # never runs a real agent
        seen.append((list(argv), kw.get("cwd"), kw["env"].get(unattended.ENV)))
        raise OSError("not run in a test")
    h = helpers(gws, popen=popen)
    _, end = _reply(h, h.ask("what is this?")["turn"])
    assert end["state"] == "failed"
    argv, cwd, mark = seen[0]
    assert argv[:-1] == helper.host_command("claude-code")
    assert cwd == str(gws.resolve()) and mark == "1"


def test_a_named_helper_wins_over_the_setup_agent(gws):
    _guard(gws)
    _set(gws, ["codex", "exec"])
    s = helper.settings(gws)
    assert s["command"] == ["codex", "exec"] and s["source"] == "cluster.yaml"


def _set_folder(ws: Path, folder) -> None:
    p = ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text()) or {}
    doc.setdefault("guide", {})["helper_folder"] = str(folder)
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


def test_a_folder_named_alone_keeps_the_setup_agent_there(gws, tmp_path):
    _guard(gws)
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    _guard(folder)
    _set_folder(gws, folder)
    s = helper.settings(gws)
    assert s["command"] == helper.host_command("claude-code")
    assert s["source"] == "setup" and s["folder"] == str(folder) and s["problem"] is None
    _set_folder(gws, tmp_path / "not-there")
    assert "is not a folder" in helper.settings(gws)["problem"]


def test_a_folder_named_alone_needs_its_own_guard_file(gws, tmp_path):
    # The agent loads its deny rules from the folder it runs in, not from
    # the workspace: without the file there, the default is refused.
    _guard(gws)
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    _set_folder(gws, folder)
    s = helper.settings(gws)
    assert s["source"] == "setup" and s["folder"] == str(folder)
    assert "has no claude-code guard file" in s["problem"] and str(folder) in s["problem"]
    def never(*a, **k):
        raise AssertionError("the agent must not start")
    with pytest.raises(helper.HelperError, match="guard file"):
        helper.Helper(gws, environ={}, popen=never).ask("What waits on me?")
    # A Codex rules file there is not the Claude Code one.
    (folder / guard.CODEX_RULES).mkdir(parents=True)
    (folder / guard.FILES["codex"]).write_text("# made-up rules\n")
    assert "has no claude-code guard file" in helper.settings(gws)["problem"]
    _guard(folder)
    assert helper.settings(gws)["problem"] is None


def test_with_no_guard_file_there_is_no_default(gws):
    # The owner's word that Codex was set up stays in the events, but the
    # rules file is gone: the agent would run without its deny rules.
    plan = guard.plan(gws, "codex")
    guard.write(gws, "codex", digest=plan["code"], who="Avery", quote=f"yes, {plan['code']}",
                environ={})
    code = guard.set_up_code("codex", guard.owner_part(gws, "codex"))[:guard.CODE_LEN]
    guard.owner_set_up(gws, "codex", digest=code, who="Avery", quote=f"done, {code}",
                       environ={})
    assert helper.settings(gws)["source"] == "setup"
    for p in (gws / guard.CODEX_RULES).glob("*.rules"):
        p.unlink()
    assert guard.detect_host(gws) == "codex"      # the event still names it
    s = helper.settings(gws)
    assert s["command"] is None and s["source"] is None and s["not_set"] == helper.NOT_SET


def test_a_guard_file_that_cannot_be_read_gives_no_default(gws, monkeypatch):
    _guard(gws)

    def refused(ws):
        raise OSError("made-up read error")

    monkeypatch.setattr(guard, "guard_host", refused)
    s = helper.settings(gws)
    assert s["command"] is None and s["source"] is None


def test_off_is_off_even_with_a_setup_agent(gws, helpers):
    _guard(gws)
    _set(gws, False)
    s = helper.settings(gws)
    assert s["command"] is None and s["source"] == "off" and s["not_set"] == helper.OFF
    with pytest.raises(helper.HelperError, match="helper bot is off"):
        helpers(gws).ask("what is this?")


def test_a_refused_command_is_never_run(gws, helpers):
    _set(gws, ["/bin/sh", "-c", "echo hi"])
    assert "starts a shell" in helper.settings(gws)["problem"]
    with pytest.raises(helper.HelperError, match="starts a shell"):
        helpers(gws).ask("what is this?")


def test_a_folder_that_is_not_there_is_named(gws, tmp_path):
    _set(gws, ["claude"], folder=tmp_path / "not-there")
    assert "is not a folder" in helper.settings(gws)["problem"]


def test_the_agent_runs_unattended_in_its_folder_and_writes_nothing(gws, tmp_path, helpers):
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    _set(gws, [_agent(tmp_path, "fake-agent", ECHO)], folder=folder)
    before = _files(gws)
    h = helpers(gws)
    got = h.ask("Why is oak slow?", case_id="oak-1")
    assert got["key"] == "oak-1"
    text, end = _reply(h, got["turn"])
    assert end["state"] == "done", end
    seen = json.loads(text)
    assert seen["unattended"] == "1"
    assert seen["workspace"] == str(gws)
    assert Path(seen["cwd"]).resolve() == folder.resolve()
    assert "skills/ascender-helper/SKILL.md" in seen["prompt"]
    assert "The finding open in the page: oak-1" in seen["prompt"]
    assert "Made-up errors on oak" in seen["prompt"]          # from the map, not the page
    assert "Why is oak slow?" in seen["prompt"]
    assert _files(gws) == before
    turns = h.history("oak-1")
    assert [t["who"] for t in turns] == ["owner", "helper"]
    assert h.history(helper.GENERAL) == []


def test_the_next_question_carries_the_conversation(gws, tmp_path, helpers):
    _set(gws, [_agent(tmp_path, "fake-agent", ECHO)])
    h = helpers(gws)
    _reply(h, h.ask("first question")["turn"])
    text, _ = _reply(h, h.ask("second question")["turn"])
    p = json.loads(text)["prompt"]
    assert "The conversation so far:\nOwner: first question" in p
    assert p.rstrip().endswith("second question")


def test_the_unattended_mark_wins_over_the_servers_own(gws, tmp_path):
    h = helper.Helper(gws, environ={unattended.ENV: "0", "KEEP": "x"})
    env = h.env()
    assert env[unattended.ENV] == "1"
    assert env[facts.WORKSPACE_ENV] == str(gws)
    assert env["KEEP"] == "x"


def test_one_helper_at_a_time(gws, tmp_path, helpers):
    _set(gws, [_agent(tmp_path, "slow-agent", SLEEP)])
    h = helpers(gws)
    first = h.ask("one")
    with pytest.raises(helper.HelperError) as exc:
        h.ask("two")
    assert exc.value.busy
    assert h.stop(first["turn"])
    text, end = _reply(h, first["turn"])
    assert end["state"] == "stopped"
    assert h.turns[first["turn"]].proc.poll() is not None


def test_the_timeout_stops_only_its_own_process(gws, tmp_path, helpers):
    _set(gws, [_agent(tmp_path, "slow-agent", SLEEP)])
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        h = helpers(gws, timeout=0.5)
        got = h.ask("one")
        text, end = _reply(h, got["turn"])
        assert end["state"] == "timeout" and "stopped after 0.5 seconds" in end["error"]
        assert "thinking" in text
        assert h.turns[got["turn"]].proc.poll() is not None
        assert other.poll() is None                  # another program is left alone
    finally:
        other.terminate()
        other.wait(5)


def test_a_failed_agent_says_so(gws, tmp_path, helpers):
    _set(gws, [_agent(tmp_path, "bad-agent", FAIL)])
    h = helpers(gws)
    text, end = _reply(h, h.ask("one")["turn"])
    assert end["state"] == "failed" and "code 3" in end["error"]
    assert "no luck" in text


def test_questions_and_findings_are_checked(gws, tmp_path, helpers):
    _set(gws, [_agent(tmp_path, "fake-agent", ECHO)])
    h = helpers(gws)
    with pytest.raises(helper.HelperError, match="ask a question"):
        h.ask("  ")
    with pytest.raises(helper.HelperError, match="at most"):
        h.ask("x" * (helper.MAX_QUESTION_CHARS + 1))
    with pytest.raises(helper.HelperError):
        h.ask("hi", case_id="../../etc")


def test_history_is_cut_oldest_first():
    turns = [{"who": "owner", "text": f"q{i} " + "x" * 2000} for i in range(30)]
    text = helper.history_text(turns)
    assert len(text) <= helper.MAX_HISTORY_CHARS
    assert "q29" in text and "q0 " not in text


# --------------------------------------------------------------------------- #
# Through the server
# --------------------------------------------------------------------------- #


class _App:
    def __init__(self, ws):
        self.srv = server.AppServer(ws, environ={})
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)

    def req(self, method, path, body=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        h = {"Host": f"127.0.0.1:{self.srv.port}",
             "Cookie": f"{self.srv.cookie}={self.srv.token}"}
        data = None
        if body is not None:
            h.update({"Content-Type": "application/json", "Origin": self.srv.origin,
                      server.TOKEN_HEADER: self.srv.token})
            data = json.dumps(body).encode()
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read().decode()
        c.close()
        return out


@pytest.fixture
def app(gws):
    a = _App(gws)
    yield a
    a.stop()


def test_the_server_asks_and_streams_the_reply(gws, tmp_path, app):
    _set(gws, [_agent(tmp_path, "fake-agent", ECHO)])
    st, _, body = app.req("POST", "/api/helper", {"text": "What next?", "case_id": "oak-1"})
    assert st == 200, body
    turn = json.loads(body)["turn"]
    st, h, body = app.req("GET", f"/api/helper/{turn}")
    assert st == 200 and h["Content-Type"].startswith("text/event-stream")
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[-1]["end"] and events[-1]["state"] == "done"
    said = json.loads("".join(e.get("text", "") for e in events[:-1]))
    assert said["unattended"] == "1"
    st, _, body = app.req("GET", "/api/talk?case_id=oak-1")
    assert [t["who"] for t in json.loads(body)["turns"]] == ["owner", "helper"]


def test_the_server_says_when_no_helper_is_set(app):
    st, _, body = app.req("POST", "/api/helper", {"text": "hi"})
    assert st == 400
    assert json.loads(body)["kind"] == "helper"
    assert "No helper command is set" in json.loads(body)["error"]


def test_the_server_stops_a_reply_through_its_handle(gws, tmp_path, app):
    _set(gws, [_agent(tmp_path, "slow-agent", SLEEP)])
    st, _, body = app.req("POST", "/api/helper", {"text": "one"})
    turn = json.loads(body)["turn"]
    st, _, body = app.req("POST", "/api/helper", {"text": "two"})
    assert st == 409 and json.loads(body)["kind"] == "busy"
    st, _, body = app.req("POST", f"/api/helper/{turn}/stop", {})
    assert st == 200 and json.loads(body)["stopped"] is True
    deadline = time.monotonic() + 5
    while app.srv.helper.turns[turn].proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert app.srv.helper.turns[turn].proc.poll() is not None


# --------------------------------------------------------------------------- #
# What the setup agent may read and run, the prompt, and "New chat".


def test_the_claude_default_allows_only_the_read_commands_and_the_docs(gws):
    _guard(gws)
    argv = helper.settings(gws)["command"]
    assert argv[:4] == list(helper.HELPER_COMMANDS["claude-code"]) and argv[4] == "--settings"
    perms = json.loads(argv[5])["permissions"]
    assert perms["additionalDirectories"] == [str(helper.DOCS)]
    asc = helper.ascender_command()
    assert asc and Path(asc).is_file()
    assert perms["allow"] == [f"Bash({asc} {r})" for r in helper.READ_RULES]
    # Never a rule that would let it answer, apply or record.
    for word in ("answer", "apply", "set", "on", "off", "decide", "approve"):
        assert not any(f" {word}" in r.split(asc, 1)[1] for r in perms["allow"])
    assert len(argv) == 6                 # the question goes after it, on its own


def test_the_codex_default_is_left_as_it_is():
    assert helper.host_command("codex") == list(helper.HELPER_COMMANDS["codex"])
    assert helper.host_command("other") is None


def test_with_no_ascender_beside_python_nothing_is_allowed(monkeypatch):
    monkeypatch.setattr(helper, "ascender_command", lambda: None)
    perms = json.loads(helper.host_command("claude-code")[5])["permissions"]
    assert perms["allow"] == []


def test_the_prompt_holds_the_skill_the_command_and_the_docs(gws):
    p = helper.prompt(gws, "what is this?", [], case_id=None, card=None)
    skill = helper.skill_text()
    assert skill and skill in p and "name: ascender-helper" not in p
    assert helper.ascender_command() in p and str(helper.DOCS) in p
    assert p.endswith("The owner asks now:\nwhat is this?")


def test_the_welcome_is_in_the_settings(gws):
    s = helper.settings(gws)
    assert s["welcome"] == helper.WELCOME and "can't record, approve or change" in s["welcome"]


def test_new_chat_forgets_only_that_conversation(gws, tmp_path, helpers):
    _set(gws, [_agent(tmp_path, "echo-agent", ECHO)])
    h = helpers(gws)
    _reply(h, h.ask("one", case_id="oak-1")["turn"])
    _reply(h, h.ask("two")["turn"])
    assert h.clear("oak-1") == 2
    assert h.history("oak-1") == [] and len(h.history(helper.GENERAL)) == 2
    assert h.clear("oak-1") == 0
    # The next question starts again: no old turns in its prompt.
    text, _ = _reply(h, h.ask("three", case_id="oak-1")["turn"])
    assert "The conversation so far" not in json.loads(text)["prompt"]


def test_new_chat_waits_while_its_reply_runs(gws, tmp_path, helpers):
    _set(gws, [_agent(tmp_path, "slow-agent", SLEEP)])
    h = helpers(gws)
    first = h.ask("one")
    with pytest.raises(helper.HelperError) as exc:
        h.clear(helper.GENERAL)
    assert exc.value.busy
    assert h.clear("oak-1") == 0          # another conversation is fine
    h.stop(first["turn"])
    _reply(h, first["turn"])
    n = len(h.history(helper.GENERAL))
    assert n >= 1 and h.clear(helper.GENERAL) == n


def test_the_server_clears_a_conversation(gws, tmp_path, app):
    _set(gws, [_agent(tmp_path, "echo-agent", ECHO)])
    st, _, body = app.req("POST", "/api/helper", {"text": "hi"})
    turn = json.loads(body)["turn"]
    app.req("GET", f"/api/helper/{turn}")
    st, _, body = app.req("POST", "/api/talk/clear", {"case_id": None})
    assert st == 200 and json.loads(body) == {"key": helper.GENERAL, "cleared": 2}
    st, _, body = app.req("GET", "/api/talk")
    assert json.loads(body)["turns"] == []
    assert app.req("GET", "/api/talk/clear")[0] == 405


def test_new_chat_needs_the_pages_token(gws):
    from ui_fakes import Running
    r = Running(gws)
    try:
        assert r.req("POST", "/api/talk/clear", body={}, token=False)[0] == 403
        assert r.req("POST", "/api/talk/clear", body={}, origin=False)[0] == 403
    finally:
        r.stop()
