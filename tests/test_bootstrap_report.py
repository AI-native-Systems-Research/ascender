"""`ascender bootstrap report` and `ascender bootstrap note` (issue #426).

Made-up workspaces in temp folders, built with the status tests' Setup. No
real workspace is read and nothing is sent.
"""
from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from ascender import cli, inbox, ledger, unattended
from ascender import report as metrics
from ascender.bootstrap import setup_report as sr
from ascender.bootstrap import status as bstatus
from test_bootstrap_status import DAYS, Setup

FAKE_TOKEN = "sha256~SetupReportMadeUpTokenAbCdEf0123456"
TODAY = date.fromisoformat(DAYS[-1]) + timedelta(days=1)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    s = Setup(tmp_path, monkeypatch)
    s.upto("cost")
    return s


def build(s: Setup, **kw):
    kw.setdefault("environ", s.env)
    return sr.build(s.ws, repo=s.repo, today=TODAY, **kw)


def texts(doc, part):
    return [it["text"] for it in doc["parts"][part]]


def files_of(ws: Path) -> dict[str, tuple[int, bytes]]:
    return {str(p.relative_to(ws)): (p.stat().st_mtime_ns, p.read_bytes())
            for p in sorted(ws.rglob("*")) if p.is_file()}


def run(*argv) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli.main(list(argv))
    return code, buf.getvalue()


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #


def test_the_parts_come_in_order_and_an_empty_part_says_nothing_found(setup):
    lines = sr.words(build(setup))
    heads = [l for l in lines if l.endswith(":") and not l.startswith(" ")]
    assert heads == [f"{h}:" for _k, h in sr.PARTS]
    doc = build(setup)
    assert not doc["parts"]["not_normal"] and not doc["parts"]["in_force"]
    i = lines.index("Not the normal path:")
    assert lines[i + 1] == f"  {sr.NOTHING}"
    assert "Made again with: ascender bootstrap report --workspace" in "\n".join(lines)


def test_done_steps_are_set_up_and_the_json_is_the_same(setup):
    doc = build(setup)
    assert any(t.startswith("the guard") or "guard" in t.lower() for t in texts(doc, "set_up"))
    assert doc["schema"] == sr.SCHEMA
    assert json.loads(json.dumps(doc)) == doc
    assert doc["parts"]["cant_know"]


def test_without_write_no_file_in_the_workspace_changes(setup):
    sr.add_note(setup.ws, "moved the old snapshots folder aside", environ=setup.env)
    before = files_of(setup.ws)
    code, out = run("bootstrap", "report", "--workspace", str(setup.ws), "--json")
    assert code == 0 and json.loads(out)["schema"] == sr.SCHEMA
    code, _ = run("bootstrap", "report", "--workspace", str(setup.ws))
    assert code == 0
    assert files_of(setup.ws) == before


def test_it_starts_no_kubectl(setup, monkeypatch):
    import subprocess
    started = []
    real = subprocess.Popen

    def spy(args, *a, **kw):
        started.append(args)
        return real(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", spy)
    build(setup)
    assert started                               # the spy sees what is started (git)
    assert not [a for a in started if Path(str(a[0])).name in ("kubectl", "oc")]


def test_write_saves_the_report_and_a_new_pool_shows_after_a_new_run(setup):
    code, out = run("bootstrap", "report", "--workspace", str(setup.ws), "--write")
    assert code == 0 and "Saved to bootstrap/setup-report.md" in out
    text = (setup.ws / sr.REPORT_FILE).read_text()
    assert text.startswith("# Setup report\n")
    assert "made " in text and "Made again with: ascender bootstrap report" in text
    assert "birch" not in text
    (setup.ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(
        {"schema": "fitted/1", "pools": {"birch": {"rules": {
            "made-up-rule": {"state": "off", "why": "made-up metric absent"}}}}}))
    run("bootstrap", "report", "--workspace", str(setup.ws), "--write")
    assert "pool birch: rule made-up-rule is off: made-up metric absent" in \
        (setup.ws / sr.REPORT_FILE).read_text()


def test_rules_off_or_blind_are_listed_with_their_reason(setup):
    (setup.ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(
        {"schema": "fitted/1", "pools": {
            "maple": {"rules": {"r-on": {"state": "on", "why": "live"},
                                "r-off": {"state": "off", "why": "metric absent"}}},
            "oak": {"rules": {"r-blind": {"state": "blind", "why": "stuck at 0"}}}}}))
    got = texts(build(setup), "in_force")
    assert "pool maple: rule r-off is off: metric absent" in got
    assert "pool oak: rule r-blind is blind: stuck at 0" in got
    assert not [t for t in got if "r-on" in t]


def test_an_inbox_card_is_named_by_id_and_state_and_its_text_is_not_repeated(setup):
    (setup.ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(
        {"schema": "fitted/1", "pools": {"oak": {"rules": {
            "r-blind": {"state": "blind", "why": "stuck at 0"}}}}}))
    path, _ = inbox.write_item(setup.ws, day=DAYS[-1], kind="early-refit", key=["oak", "k"],
                               title="Re-fit pool oak's rules from full days?",
                               body="A made-up body that must not be repeated.",
                               choices=[{"choice": "refit", "means": "refit"}],
                               cluster_id="made-up", pool_id="oak")
    iid = path.stem
    doc = build(setup)
    assert f"inbox card {iid} (open): early-refit" in texts(doc, "needs_you")
    assert f"pool oak: rule r-blind is blind (see inbox card {iid} (open))" in \
        texts(doc, "in_force")
    whole = "\n".join(sr.words(doc))
    assert "made-up body" not in whole and "Re-fit pool oak" not in whole
    assert not list((setup.ws / "inbox").glob("*.md"))[1:]      # it creates no card


def test_empty_cost_values_are_to_watch(setup):
    (setup.ws / "cost-models" / "maple.yaml").write_text(
        "fleet:\n  gpu_count: 2\nprice:\n  gpu_hour:\n    value: null\n    OWNER: you\n")
    got = texts(build(setup), "watch")
    assert any(t.startswith("cost-models/maple.yaml leaves 1 value(s) empty") for t in got)


def test_a_ca_bundle_in_the_environment_but_not_in_cluster_yaml_is_named_without_its_value(
        setup):
    env = dict(setup.env, REQUESTS_CA_BUNDLE="/made/up/ca-value.pem")
    doc = build(setup, environ=env)
    got = [t for t in texts(doc, "watch") if "REQUESTS_CA_BUNDLE" in t]
    assert got and "may fail" in got[0]
    assert "/made/up/ca-value.pem" not in json.dumps(doc)
    c = yaml.safe_load((setup.ws / "cluster.yaml").read_text())
    c["prometheus"]["ca_bundle"] = "/made/up/route-ca.pem"
    (setup.ws / "cluster.yaml").write_text(yaml.safe_dump(c))
    assert not [t for t in texts(build(setup, environ=env), "watch") if "CA_BUNDLE" in t]


def _verdicts(ws: Path, days):
    from ascender.snapshot import verdict as vd
    p = vd.state_root(ws) / "_cluster" / vd.LEDGER
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps({"day": d}) + "\n" for d in days))


def test_the_days_incomplete_not_judged_and_verdicts_with_no_folder(setup):
    setup.complete.discard(DAYS[1])
    (setup.ws / "snapshots" / "missed.jsonl").write_text(
        json.dumps({"day": DAYS[1], "why": "login token expired"}) + "\n"
        + json.dumps({"day": DAYS[0], "why": "question list not built"}) + "\n")
    _verdicts(setup.ws, [DAYS[0], "2026-08-01"])
    doc = build(setup)
    watch = texts(doc, "watch")
    assert f"day {DAYS[1]} is not complete (login token expired)" in watch
    assert f"day {DAYS[2]} is recorded but has no verdict yet" in watch
    assert f"day {DAYS[0]} is recorded but has no verdict yet" not in watch
    assert "the verdict for 2026-08-01 has no day folder in snapshots/" in watch
    # Missed, then recorded later: not shown as missing.
    assert not [t for t in watch if DAYS[0] in t]
    assert f"day {DAYS[0]} was missed (question list not built) and recorded later" in \
        texts(doc, "not_normal")


def test_one_bad_events_line_and_one_unreadable_file_are_named_and_the_rest_prints(setup):
    sr.add_note(setup.ws, "dropped a broken day by hand", environ=setup.env)
    sr.add_note(setup.ws, "set a workaround for the route", environ=setup.env)
    path = ledger.workspace_events(setup.ws)
    first, second = path.read_text().splitlines()
    path.write_text(f"{first}\nthis is not json\n{second}\n")
    (setup.ws / "rules" / "fitted.yaml").write_bytes(b"\xff\xfe not utf-8")
    doc = build(setup)
    assert any(u.startswith("events.jsonl line ") and "not JSON" in u for u in doc["unread"])
    assert any(u.startswith("rules/fitted.yaml") for u in doc["unread"])
    said = texts(doc, "in_force")
    assert any("dropped a broken day" in t for t in said)
    assert any("workaround for the route" in t for t in said)
    assert doc["parts"]["set_up"]
    assert "Could not read (the rest is shown):" in sr.words(doc)


def test_a_missed_days_file_that_does_not_read_is_named_and_the_rest_prints(setup):
    path = setup.ws / "snapshots" / "missed.jsonl"
    path.write_bytes(b"\xff\xfe not utf-8")
    doc = build(setup)
    assert "snapshots/missed.jsonl: UnicodeDecodeError" in doc["unread"]
    assert doc["parts"]["set_up"]
    path.write_text('["not", "an object"]\n5\n'
                    + json.dumps({"day": DAYS[0], "why": "login token expired"}) + "\n")
    doc = build(setup)
    assert [u for u in doc["unread"] if "missed.jsonl" in u] == [
        "snapshots/missed.jsonl line 1: not a missed day",
        "snapshots/missed.jsonl line 2: not a missed day"]
    assert any("login token expired" in t for t in texts(doc, "not_normal"))


def test_a_day_whose_check_stops_with_a_message_is_named_and_the_rest_prints(setup):
    """The day check can end in SystemExit (here: a stored day with every
    reply in, and cluster.yaml moved aside). The report names that day and
    still prints, as `bootstrap status` does."""
    from ascender.recorder import model, record
    day = DAYS[1]
    setup.complete.discard(day)
    folder = setup.ws / "snapshots" / day
    for name, text in (("questions.jsonl", ""), ("manifest.json", "{}")):
        if not (folder / name).is_file():
            (folder / name).write_text(text)
    replies = folder / "replies" / "replies.jsonl"
    replies.parent.mkdir(parents=True, exist_ok=True)
    replies.write_text("".join(
        model.to_json(model.Reply(question=q, captured_at="2026-01-02T00:00:00Z", ok=True,
                                  body={})) + "\n"
        for q in record.day_questions(day, setup.ws)))
    (setup.ws / "cluster.yaml").rename(setup.ws / "cluster.yaml.aside")
    doc = build(setup)
    assert f"snapshots/{day}: SystemExit" in doc["unread"]
    assert f"day {day} is not complete" in texts(doc, "watch")
    assert "Could not read (the rest is shown):" in sr.words(doc)
    code, out = run("bootstrap", "report", "--workspace", str(setup.ws))
    assert code == 0 and f"  - snapshots/{day}: SystemExit" in out.splitlines()


# --------------------------------------------------------------------------- #
# Notes
# --------------------------------------------------------------------------- #


def _events(ws):
    return ledger.read(ledger.workspace_events(ws))


def test_add_and_close_each_write_one_event_and_the_same_note_twice_writes_nothing(setup):
    code, out = run("bootstrap", "note", "add", "--workspace", str(setup.ws),
                    "--text", "moved snapshots/old aside")
    assert code == 0 and out.startswith("noted: note-")
    nid = out.split()[1]
    assert [e["kind"] for e in _events(setup.ws)] == [sr.NOTE_ADDED]
    code, out = run("bootstrap", "note", "add", "--workspace", str(setup.ws),
                    "--text", "moved snapshots/old aside")
    assert code == 0 and "nothing was written" in out
    assert len(_events(setup.ws)) == 1
    code, out = run("bootstrap", "note", "close", nid, "--workspace", str(setup.ws),
                    "--why", "put back")
    assert code == 0 and out.startswith("closed: ")
    code, out = run("bootstrap", "note", "close", nid, "--workspace", str(setup.ws))
    assert "nothing was written" in out
    assert [e["kind"] for e in _events(setup.ws)] == [sr.NOTE_ADDED, sr.NOTE_CLOSED]


def test_an_open_note_is_in_force_and_a_closed_one_is_not_the_normal_path(setup):
    n, _ = sr.add_note(setup.ws, "edited recording.yaml by hand", environ=setup.env)
    doc = build(setup)
    item = next(it for it in doc["parts"]["in_force"] if n["id"] in it["text"])
    assert item["from"] == "the agent said"
    assert any(l.startswith("  - the agent said: " + n["id"]) for l in sr.words(doc))
    sr.close_note(setup.ws, n["id"], why="undone", environ=setup.env)
    doc = build(setup)
    assert not [t for t in texts(doc, "in_force") if n["id"] in t]
    assert any(n["id"] in t and "undone" in t for t in texts(doc, "not_normal"))
    # What it checked is not "the agent said".
    assert all(it["from"] == "checked" for it in doc["parts"]["set_up"])


@pytest.mark.parametrize("text", [f"used the token {FAKE_TOKEN}", "password = hunter2hunter2"])
def test_text_that_looks_like_a_secret_is_refused_and_not_shown(setup, text):
    code, out = run("bootstrap", "note", "add", "--workspace", str(setup.ws), "--text", text)
    assert code == 1 and "refused" in out
    assert FAKE_TOKEN not in out and "hunter2" not in out
    assert not _events(setup.ws)


def test_a_secret_from_the_environment_is_refused(setup):
    env = dict(setup.env, MADE_UP_TOKEN="made-up-secret-value-0123456789")
    with pytest.raises(sr.NoteError) as e:
        sr.add_note(setup.ws, "set it to made-up-secret-value-0123456789", environ=env)
    assert "made-up-secret-value" not in str(e.value)
    assert not _events(setup.ws)


def test_closing_a_note_that_is_not_there_is_refused(setup):
    code, out = run("bootstrap", "note", "close", "note-00000000", "--workspace", str(setup.ws))
    assert code == 1 and "no note note-00000000" in out


def test_the_note_events_are_official_kinds():
    assert {sr.NOTE_ADDED, sr.NOTE_CLOSED} <= set(metrics.EVENT_KINDS)


def test_a_note_is_not_added_to_an_events_file_that_does_not_read(setup):
    ledger.workspace_events(setup.ws).write_text("this is not json\n{}\n")
    code, out = run("bootstrap", "note", "add", "--workspace", str(setup.ws),
                    "--text", "moved a folder aside")
    assert code == 1 and out.startswith("STOPPED:") and "events.jsonl" in out


def test_adding_or_closing_a_note_is_refused_unattended(setup, monkeypatch):
    n, _ = sr.add_note(setup.ws, "moved a folder aside", environ=setup.env)
    before = files_of(setup.ws)
    monkeypatch.setenv(unattended.ENV, "1")
    for argv in (("add", "--text", "moved another folder"), ("close", n["id"])):
        code, out = run("bootstrap", "note", *argv, "--workspace", str(setup.ws))
        assert code == 1 and out.startswith("STOPPED:") and "unattended" in out
    assert files_of(setup.ws) == before


# --------------------------------------------------------------------------- #
# Status's one line
# --------------------------------------------------------------------------- #


def test_status_adds_no_line_when_nothing_is_off_the_normal_path(setup):
    doc = setup.status(today=TODAY)
    assert doc["off_path"] is None
    assert not [l for l in bstatus.words(doc) if "off the normal path" in l]


def test_status_adds_one_line_with_the_count_and_done_does_not_change(setup):
    before = setup.status(today=TODAY)
    (setup.ws / "snapshots" / "missed.jsonl").write_text(
        json.dumps({"day": DAYS[0], "why": "login token expired"}) + "\n")
    open_note, _ = sr.add_note(setup.ws, "set a workaround for the route", environ=setup.env)
    closed, _ = sr.add_note(setup.ws, "moved snapshots/old aside", environ=setup.env)
    sr.close_note(setup.ws, closed["id"], why="put back", environ=setup.env)
    doc = setup.status(today=TODAY)
    report = build(setup)
    shown = len(texts(report, "not_normal")) + len(
        [t for t in texts(report, "in_force") if t.startswith(sr.NOTE_PREFIX)])
    assert doc["off_path"] == {"count": 3, "report": report["again"]} and shown == 3
    lines = [l for l in bstatus.words(doc) if "off the normal path" in l]
    assert lines == [f"3 things are off the normal path in the records; "
                     f"to see them: {report['again']}"]
    assert doc["done"] == before["done"]
    assert [r["state"] for r in doc["steps"]] == [r["state"] for r in before["steps"]]


def test_status_exit_code_is_the_same_with_a_note(setup, monkeypatch):
    for k, v in setup.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(bstatus, "REPO", setup.repo)
    code, out = run("bootstrap", "status", "--workspace", str(setup.ws))
    assert "off the normal path" not in out
    sr.add_note(setup.ws, "edited recording.yaml by hand", environ=setup.env)
    code2, out2 = run("bootstrap", "status", "--workspace", str(setup.ws))
    assert code2 == code
    assert "1 thing is off the normal path in the records; to see them: " \
        "ascender bootstrap report --workspace " in out2


# --------------------------------------------------------------------------- #
# The hand-edit check (ascender/owner_files.py)
# --------------------------------------------------------------------------- #


def _logged_write(ws: Path, name: str, text: str, kind: str, *, hashed: bool = True,
                  at: str = "2026-10-01T00:00:00Z") -> None:
    """Write an owner's file as an Ascender command does, with its event."""
    from ascender import owner_files
    p = ws / name
    before = owner_files.read(p)
    p.write_text(text)
    detail = {owner_files.KEY: [owner_files.stamp(ws, p, before)]} if hashed else {}
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        kind, who="Avery", source="chat", cluster_id="made-up", pool_id=ledger.CLUSTER,
        at=at, detail=detail)])


def test_a_file_no_event_names_is_to_watch_in_one_line(setup):
    [line] = [t for t in texts(build(setup), "watch") if "not written by Ascender" in t]
    assert "cluster.yaml" in line and "cost-models/maple.yaml" in line
    assert "baselines/oak/rule-pack.yaml" in line
    assert not [t for t in texts(build(setup), "not_normal") if "by hand" in t]


def test_a_hand_edit_is_off_the_normal_path_and_counted_in_status(setup):
    text = (setup.ws / "cluster.yaml").read_text()
    _logged_write(setup.ws, "cluster.yaml", text + "# by Ascender\n", "cluster-yaml-changed")
    assert setup.status(today=TODAY)["off_path"] is None
    (setup.ws / "cluster.yaml").write_text(text + "# by hand\n")
    doc = build(setup)
    assert texts(doc, "not_normal") == [
        "cluster.yaml was edited by hand after cluster-yaml-changed at 2026-10-01T00:00:00Z "
        "(it is still so now)"]
    watch = [t for t in texts(doc, "watch") if "not written by Ascender" in t]
    assert watch and "cluster.yaml," not in watch[0] and "recording.yaml" in watch[0]
    assert setup.status(today=TODAY)["off_path"]["count"] == 1


def test_an_edit_between_two_writes_names_both(setup):
    _logged_write(setup.ws, "recording.yaml", f"start: {DAYS[0]}\n", "bootstrap-files-written")
    (setup.ws / "recording.yaml").write_text(f"start: {DAYS[0]}\n# by hand\n")
    _logged_write(setup.ws, "recording.yaml", f"start: {DAYS[1]}\n", "recording-start-changed",
                  at="2026-10-02T00:00:00Z")
    assert texts(build(setup), "not_normal") == [
        "recording.yaml was edited by hand after bootstrap-files-written at "
        "2026-10-01T00:00:00Z and before recording-start-changed at 2026-10-02T00:00:00Z"]


def test_a_write_logged_with_no_hash_is_what_the_report_cant_know(setup):
    _logged_write(setup.ws, "objective.yaml", "status: confirmed\npools: {}\n",
                  "objective-confirmed", hashed=False)
    doc = build(setup)
    assert "whether objective.yaml was edited by hand: its last write (objective-confirmed at " \
        "2026-10-01T00:00:00Z) was logged before writes logged hashes" in texts(doc, "cant_know")
    assert not texts(doc, "not_normal")
