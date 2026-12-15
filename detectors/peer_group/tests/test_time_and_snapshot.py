"""Phase 1 step 10: one moment, data-time folders, run kinds, the output
header, and running from a snapshot with no network and no token.

All data is made up. No network: the snapshot tests fail if anything tries
to open a socket, import `requests`, or read a token.
"""
from __future__ import annotations

import json
import socket
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from .conftest import (BASE_TS, CLUSTER, CLUSTER_ARGS, SCOPE, FakeProm, base_responses,
                      empty)
from detectors.peer_group import peer_group as pg
from detectors.core import prom as core_prom
from detectors.core import replies as core_replies
from detectors.core import timing as core_timing

END_OF_DAY = (BASE_TS // 86400) * 86400 + 86399      # 23:59:59Z of BASE_TS's day


def _state(tmp_path: Path, name: str = "s.db") -> Path:
    path = tmp_path / name
    pg.init_db(path)
    return path


def _run(tmp_path, *extra, prom=None, state=None, responses=None):
    state = state or _state(tmp_path)
    out = tmp_path / "out"
    prom = prom if prom is not None else FakeProm(responses)
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--out", str(out), *extra],
                   prom_factory=lambda: prom)
    return code, out, prom


def _findings(folder: Path) -> dict:
    return json.loads((folder / "findings.json").read_text(encoding="utf-8"))


def _rows(db: Path) -> dict[str, list]:
    conn = sqlite3.connect(str(db))
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: sorted(map(repr, conn.execute(f"SELECT * FROM {t}").fetchall()))
                for t in tables}
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# One moment
# --------------------------------------------------------------------------- #

def test_at_takes_rfc3339_or_unix_seconds(tmp_path, metrics_doc):
    iso = core_timing.format_rfc3339(datetime.fromtimestamp(END_OF_DAY, tz=timezone.utc))
    docs = []
    for i, at in enumerate((str(END_OF_DAY), iso)):
        code, out, prom = _run(tmp_path / str(i), "--at", at,
                               responses=base_responses(metrics_doc))
        assert code == pg.EXIT_OK
        docs.append(_findings(out / pg.output_tag(END_OF_DAY)))
    assert docs[0]["header"]["moment"] == docs[1]["header"]["moment"] == iso
    assert docs[0]["run"]["query_ts"] == docs[1]["run"]["query_ts"] == END_OF_DAY


def test_a_bad_at_is_a_config_error(tmp_path, capsys):
    code, _out, _prom = _run(tmp_path, "--at", "yesterday-ish")
    assert code == pg.EXIT_CONFIG
    assert "--at" in capsys.readouterr().err


def test_the_default_moment_is_the_end_of_the_last_complete_day(tmp_path, metrics_doc,
                                                                 monkeypatch):
    now = datetime(2026, 11, 18, 9, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(core_timing, "utc_now", lambda: now)
    code, out, prom = _run(tmp_path, responses=base_responses(metrics_doc))
    assert code == pg.EXIT_OK
    doc = _findings(out / "2026-11-17")
    assert doc["header"]["moment"] == "2026-11-17T23:59:59Z"
    assert doc["run"]["window_id"] == "W24-20261117"


def test_every_question_asks_about_the_one_moment(tmp_path, metrics_doc):
    class AtProm(FakeProm):
        ats: list = []

        def prom_get(self, query, at=None, timeout=None):
            self.ats.append(at)
            return super().prom_get(query, at, timeout)

    code, _out, prom = _run(tmp_path, "--at", str(END_OF_DAY), prom=AtProm(
        base_responses(metrics_doc)))
    assert code == pg.EXIT_OK
    assert prom.ats and set(prom.ats) == {END_OF_DAY}


# --------------------------------------------------------------------------- #
# Output folders and the header
# --------------------------------------------------------------------------- #

def test_out_folders_are_named_by_data_time(tmp_path, metrics_doc):
    state = _state(tmp_path)
    for at in (END_OF_DAY, END_OF_DAY + 86400, BASE_TS):
        code, out, _ = _run(tmp_path, "--at", str(at), state=state,
                            responses=base_responses(metrics_doc))
        assert code in (pg.EXIT_OK, pg.EXIT_PARTIAL)
    # The layout all three detectors keep (core.timing.output_dir): the
    # data day, whatever the moment of that day.
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    day = core_timing.data_day(END_OF_DAY)
    next_day = core_timing.data_day(END_OF_DAY + 86400)
    assert names == sorted([day, next_day])
    assert _findings(tmp_path / "out" / day)["header"]["moment"] == \
        core_timing.format_rfc3339(core_timing.parse_moment(BASE_TS))
    for name in names:
        assert sorted(p.name for p in (tmp_path / "out" / name).iterdir()) == [
            "findings.json", "raw_queries.jsonl", "report.md"]


def test_output_header(tmp_path, metrics_doc):
    code, out, _ = _run(tmp_path, "--at", str(END_OF_DAY),
                        responses=base_responses(metrics_doc))
    assert code == pg.EXIT_OK
    head = _findings(out / pg.output_tag(END_OF_DAY))["header"]
    # findings.json sorts every key; the set is core's header.
    assert set(head) == {"schema", "cluster_id", "pool_id", "moment", "data_day",
                         "run_kind", "counts_for_history", "snapshot_id", "tool",
                         "versions", "traffic"}
    assert head["schema"] == "detector-header/1"
    assert head["cluster_id"] == CLUSTER.cluster_id and head["pool_id"] == SCOPE.pool_id
    assert head["run_kind"] == "live" and head["counts_for_history"] is True
    assert head["snapshot_id"] is None and head["tool"] == "peer_group"
    assert head["versions"] == {"core": "1.0.0", "tool": pg.PACKAGE_VERSION}
    assert head["traffic"]["schema"] == "traffic/1"
    assert head["traffic"]["pool_id"] == SCOPE.pool_id


def test_status_carries_the_header(tmp_path, config):
    doc, _code = pg.build_status(_state(tmp_path), config, no_prom_check=True,
                                 at=END_OF_DAY, scope=SCOPE)
    assert doc["header"]["schema"] == "detector-header/1"
    assert doc["header"]["pool_id"] == SCOPE.pool_id
    assert doc["header"]["traffic"] is None          # status runs no traffic check


# --------------------------------------------------------------------------- #
# Run kinds
# --------------------------------------------------------------------------- #

def test_a_whatif_run_writes_no_state(tmp_path, metrics_doc):
    """A what-if runs only from a snapshot, writes in <out>/<day>/whatif/
    and never changes the real state."""
    live = AnswerLog(base_responses(metrics_doc))
    code, _out, _ = _run(tmp_path / "rec", "--at", str(END_OF_DAY), prom=live)
    assert code == pg.EXIT_OK
    snap = make_snapshot(tmp_path / "snap", live.answered, END_OF_DAY)
    state = _state(tmp_path)
    before = _rows(state)
    out = tmp_path / "out"
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--out", str(out),
                    "--from-snapshot", str(snap), "--run-kind", "whatif"])
    assert code == pg.EXIT_OK
    assert _rows(state) == before
    day = out / pg.output_tag(END_OF_DAY)
    assert not (day / "findings.json").exists()           # never over the real output
    doc = _findings(day / "whatif")
    assert doc["header"]["run_kind"] == "whatif"
    assert doc["header"]["counts_for_history"] is False
    # A live run afterwards still finds the window unclaimed.
    code, out, _ = _run(tmp_path / "again", "--at", str(END_OF_DAY), state=state,
                        responses=base_responses(metrics_doc))
    assert _findings(out / pg.output_tag(END_OF_DAY))["run"]["window_outcome"] == "claimed"


@pytest.mark.parametrize("extra,msg", [
    (["--run-kind", "snapshot"], "needs --from-snapshot"),
    (["--run-kind", "live", "--from-snapshot", "x"], "not a live run"),
    (["--run-kind", "whatif"], "what-if run needs --from-snapshot"),
])
def test_run_kind_must_fit_the_source(tmp_path, capsys, extra, msg):
    code, _out, _ = _run(tmp_path, *extra)
    assert code == pg.EXIT_CONFIG
    assert msg in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --traffic-previous
# --------------------------------------------------------------------------- #

def test_traffic_previous_makes_a_change_a_change(tmp_path, metrics_doc):
    active = CLUSTER.active_epps(SCOPE.pool_id)[0].name
    spare = sorted(e.name for e in CLUSTER.epps_for(SCOPE.pool_id, roles=("spare",)))[0]
    prev = tmp_path / "previous.json"
    prev.write_text(json.dumps({"schema": "traffic-discovery-file/1", "discovery": {
        "schema": "traffic-discovery/1", "active_epps": {SCOPE.pool_id: [spare]},
        "inference_pools": {}, "epp_pools": {}, "pool_share": {SCOPE.pool_id: 0.5}}}))
    code, out, _ = _run(tmp_path, "--at", str(END_OF_DAY), "--traffic-previous", str(prev),
                        responses=base_responses(metrics_doc))
    assert code == pg.EXIT_OK
    tr = _findings(out / pg.output_tag(END_OF_DAY))["header"]["traffic"]
    # A live run is the pods form: what it expected came from the last
    # stored day (here, the discovery given).
    assert tr["expected_from"] == "last_stored_day" and tr["expected_epps"] == [spare]
    assert tr["status"] == "adapted" and tr["epps"] == [active]
    assert tr["changes"] == [f"active EPP changed from {spare} to {active}"]
    assert tr["previous_pool_share_of_cluster"] == 0.5


def test_an_unreadable_traffic_previous_is_a_config_error(tmp_path, capsys):
    code, _out, _ = _run(tmp_path, "--traffic-previous", str(tmp_path / "nope.json"))
    assert code == pg.EXIT_CONFIG
    assert "--traffic-previous" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# From a snapshot: no network, no token
# --------------------------------------------------------------------------- #

@pytest.fixture()
def no_network(monkeypatch):
    """Any attempt to reach a server, or to read a token, fails the test."""
    def refuse(*_a, **_k):
        raise AssertionError("a network call or a token read was attempted")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setitem(sys.modules, "requests", None)      # `import requests` fails
    monkeypatch.setattr(core_prom.PromClient, "send", refuse)
    monkeypatch.setattr(core_prom, "resolve_token", refuse)
    monkeypatch.setattr(pg, "make_prom_client", refuse)
    for name in ("PROM_URL", "PROM_TOKEN", "PROM_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")


def make_snapshot(folder: Path, answers: dict[str, dict], at: int,
                  snap_id: str = "made-up-day") -> Path:
    """A snapshot folder in the recorder's layout, from {query: reply body}."""
    moment = core_timing.format_rfc3339(datetime.fromtimestamp(at, tz=timezone.utc))
    lines = [core_replies.Reply(
        question=core_replies.Question(tool="peer_group", label=f"q{i}", query=q,
                                       kind="instant", time=moment, pool="_cluster"),
        captured_at=moment, ok=True, http_status=200, body=body, elapsed_s=0.1)
        for i, (q, body) in enumerate(answers.items())]
    core_replies.write_replies(folder / "replies" / "replies.jsonl", lines)
    (folder / "manifest.json").write_text(json.dumps({"snap_id": snap_id, "moment": moment}))
    return folder


class AnswerLog(FakeProm):
    """A live fake that notes what it answered, to build a snapshot from."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.answered: dict[str, dict] = {}

    def prom_get(self, query, at=None, timeout=None):
        body = super().prom_get(query, at, timeout)
        self.answered[query] = body
        return body


def _comparable(doc: dict) -> dict:
    doc = json.loads(json.dumps(doc))
    for key in ("started_at", "finished_at", "duration_seconds", "prom_url"):
        doc["run"].pop(key, None)
    for key in ("run_kind", "counts_for_history", "snapshot_id"):
        doc["header"].pop(key, None)
    return doc


def test_a_snapshot_run_needs_no_network_and_no_token(tmp_path, metrics_doc, monkeypatch):
    live = AnswerLog(base_responses(metrics_doc))
    code, out, _ = _run(tmp_path / "live", "--at", str(END_OF_DAY), prom=live)
    assert code == pg.EXIT_OK
    live_doc = _findings(out / pg.output_tag(END_OF_DAY))
    snap = make_snapshot(tmp_path / "snap", live.answered, END_OF_DAY)

    def refuse(*_a, **_k):
        raise AssertionError("a network call or a token read was attempted")
    for target, name in ((socket, "socket"), (socket, "create_connection"),
                         (core_prom.PromClient, "send"), (core_prom, "resolve_token"),
                         (pg, "make_prom_client")):
        monkeypatch.setattr(target, name, refuse)
    monkeypatch.setitem(sys.modules, "requests", None)
    for name in ("PROM_URL", "PROM_TOKEN", "PROM_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")

    state = _state(tmp_path, "snap.db")
    out2 = tmp_path / "snap-out"
    # No --at: the snapshot's own moment. No prom_factory: nothing to fall back on.
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--out", str(out2),
                    "--from-snapshot", str(snap)])
    assert code == pg.EXIT_OK
    doc = _findings(out2 / pg.output_tag(END_OF_DAY))
    assert doc["header"]["run_kind"] == "snapshot"
    assert doc["header"]["counts_for_history"] is True
    assert doc["header"]["snapshot_id"] == "made-up-day"
    assert doc["run"]["prom_url"] == "snapshot://made-up-day"
    assert _comparable(doc) == _comparable(live_doc)


def test_saved_replies_are_found_by_text_ignoring_spacing(tmp_path, metrics_doc, no_network):
    responses = base_responses(metrics_doc)
    # Saved with other spacing: runs of spaces and line breaks.
    spaced = {"  " + q.replace(" ", "  \n   ") + "\n": body
              for q, body in responses.items()}
    snap = make_snapshot(tmp_path / "snap", spaced, END_OF_DAY)
    sp = pg.SnapshotProm(snap)
    for q, body in list(responses.items())[:8]:
        assert sp.prom_get(q, at=END_OF_DAY) == body
    with pytest.raises(pg.ReplyNotRecordedError):
        sp.prom_get("up{never_asked}", at=END_OF_DAY)
    with pytest.raises(pg.ReplyNotRecordedError):      # same text, other moment
        sp.prom_get(next(iter(responses)), at=END_OF_DAY - 86400)


def test_a_saved_failure_comes_back_as_that_failure(tmp_path, no_network):
    moment = core_timing.format_rfc3339(datetime.fromtimestamp(END_OF_DAY, tz=timezone.utc))
    folder = tmp_path / "snap"
    core_replies.write_replies(folder / "replies" / "replies.jsonl", [
        core_replies.Reply(question=core_replies.Question(
            tool="peer_group", label="x", query="up{a}", time=moment),
            captured_at=moment, ok=False, http_status=503, body=None,
            error="HTTP 503: busy")])
    sp = pg.SnapshotProm(folder)
    with pytest.raises(pg.PromError, match="HTTP 503"):
        sp.prom_get("up{a}", at=END_OF_DAY)


def test_a_snapshot_with_no_replies_is_a_config_error(tmp_path, capsys, no_network):
    (tmp_path / "empty").mkdir()
    state = _state(tmp_path)
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state),
                    "--from-snapshot", str(tmp_path / "empty")])
    assert code == pg.EXIT_CONFIG
    assert "no reply files" in capsys.readouterr().err


def test_empty_is_not_a_missing_reply(tmp_path, no_network):
    """A saved empty result is an answer (a metric with no series), not a
    missing reply."""
    snap = make_snapshot(tmp_path / "snap", {"up{a}": empty()}, END_OF_DAY)
    assert pg.SnapshotProm(snap).prom_get("up{a}", at=END_OF_DAY) == empty()


# --------------------------------------------------------------------------- #
# A new pool's state folder (the per-pool runner makes one, never init-state)
# --------------------------------------------------------------------------- #

def test_a_new_empty_state_folder_is_set_up_by_the_run(tmp_path, metrics_doc, capsys):
    """Same rule as the headroom tool: a missing or empty --state folder is
    a new pool's, and is set up; one that holds other files is refused."""
    new = tmp_path / "new-pool-state"
    new.mkdir()
    code, out, _ = _run(tmp_path / "a", "--at", str(END_OF_DAY), state=new,
                        responses=base_responses(metrics_doc))
    assert code == pg.EXIT_OK
    assert (new / pg.STATE_FILENAME).is_file()
    assert "new state for pool" in capsys.readouterr().err
    assert _findings(out / pg.output_tag(END_OF_DAY))["run"]["window_outcome"] == "claimed"

    other = tmp_path / "not-a-state"
    other.mkdir()
    (other / "notes.txt").write_text("hello")
    code, _out, _ = _run(tmp_path / "b", "--at", str(END_OF_DAY), state=other,
                         responses=base_responses(metrics_doc))
    assert code != pg.EXIT_OK
    assert "Run `init-state` first" in capsys.readouterr().err
    assert sorted(p.name for p in other.iterdir()) == ["notes.txt"]


def test_a_whatif_on_a_new_state_folder_creates_nothing(tmp_path, metrics_doc):
    live = AnswerLog(base_responses(metrics_doc))
    code, _out, _ = _run(tmp_path / "rec", "--at", str(END_OF_DAY), prom=live)
    assert code == pg.EXIT_OK
    snap = make_snapshot(tmp_path / "snap", live.answered, END_OF_DAY)
    new = tmp_path / "scratch-pool-state"
    new.mkdir()
    out = tmp_path / "out"
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(new), "--out", str(out),
                    "--from-snapshot", str(snap), "--run-kind", "whatif"])
    assert code == pg.EXIT_OK
    assert list(new.iterdir()) == []
    assert _findings(out / pg.output_tag(END_OF_DAY) / "whatif")["header"]["run_kind"] == "whatif"
