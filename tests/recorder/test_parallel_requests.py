"""Prometheus requests open at once: the owner's setting, with a hard limit
in the code (issue #425).

`prometheus.max_parallel_requests` takes 1 to pace.HARD_MAX_PARALLEL;
missing means 1, one at a time as before. The raw data export sends its
chunks up to that many at once; every other read stays one at a time. A
fake Prometheus on this machine counts the requests open at once. Made-up
workspaces in temp folders only; nothing leaves this machine."""
from __future__ import annotations

import argparse
import gzip
import json
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from ascender import cli, cluster_change as cc, unattended
from ascender.recorder import pace, prom, rawdata
from ascender.recorder.model import Question, Reply, to_json

WHO = "Avery"
DAY = date(2026, 11, 19)
MOMENT = "2026-11-19T23:59:59Z"
METRIC = "vllm:num_requests_running"
#: 800 series a day, at the default bytes a reading: 3-hour chunks, 8 of them.
SERIES = 800
#: The fake server says "too large" to this chunk; its pieces are 1 hour.
TOO_LARGE_START = "2026-11-19T06:00:00Z"
DROP = ("captured_at", "elapsed_s")


def _cluster(url: str, extra: str = "") -> str:
    return ("# Made-up cluster facts.\ncluster_id: c\nprometheus:\n"
            f"  url: {url}\n  token_file: /made/up/token\n{extra}"
            "pools:\n  - id: p\n    namespace: ns1\n")


def _workspace(path, url="https://p.example.test", extra=""):
    w = path / "ws"
    snap = w / "snapshots" / "2026-11-17"
    snap.mkdir(parents=True)
    (w / "cluster.yaml").write_text(_cluster(url, extra))
    q = Question(tool="rule_pack", label="x", kind="instant", time=MOMENT,
                 query=f'max({METRIC}{{namespace="ns1"}})')
    (snap / "questions.jsonl").write_text(to_json(q) + "\n")
    probe = w / "snapshots" / "_probe" / "2026-11-20"
    probe.mkdir(parents=True)
    (probe / "probe.json").write_text(json.dumps({"oldest_day_fully_held": "2026-11-10"}))
    return w


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return _workspace(tmp_path)


def _matrix(start: str) -> dict:
    return {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"pod": f"p{i}", "start": start}, "values": [[0, "1"], [30, "2"]]}
        for i in range(3)]}}


def _count_body() -> dict:
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"metric": METRIC}, "value": [0, str(SERIES)]}]}}


# --------------------------------------------------------------------------- #
# A fake Prometheus on this machine that counts the requests open at once
# --------------------------------------------------------------------------- #


class FakeProm:
    """Answers the series count and every chunk; a range request takes
    `hold` seconds, so requests sent together are open together."""

    def __init__(self, hold: float = 0.05) -> None:
        self.hold, self.lock = hold, threading.Lock()
        self.open = self.most_open = 0
        self.seen: list[tuple[str, str]] = []
        self.events: list[tuple[str, str]] = []      # ("start"|"end", path)
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):               # quiet
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                args = {k: v[0] for k, v in parse_qs(parts.query).items()}
                self._path, self._closed = parts.path, False
                with fake.lock:
                    fake.open += 1
                    fake.most_open = max(fake.most_open, fake.open)
                    fake.seen.append((parts.path, json.dumps(args, sort_keys=True)))
                    fake.events.append(("start", parts.path))
                try:
                    if parts.path == prom.PATH_RANGE:
                        time.sleep(fake.hold)
                        span = (_ts(args["end"]) - _ts(args["start"]))
                        if args["start"] == TOO_LARGE_START and span > 3600:
                            self._send(413, {"status": "error", "error": "reply too large"})
                        else:
                            self._send(200, _matrix(args["start"]))
                    else:
                        self._send(200, _count_body())
                finally:
                    self._close()

            def _close(self):
                # Close before the reply goes out: once the client has the
                # reply it may send its next request at once, and that one
                # must not find this one still counted open.
                if not self._closed:
                    self._closed = True
                    with fake.lock:
                        fake.open -= 1
                        fake.events.append(("end", self._path))

            def _send(self, status, body):
                data = json.dumps(body).encode()
                self._close()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=5)


def _ts(text: str) -> float:
    from datetime import datetime, timezone
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


@pytest.fixture
def fake_prom():
    f = FakeProm()
    yield f
    f.stop()


def _client(url: str) -> prom.PromClient:
    return prom.PromClient(prom.PromSettings(url=url, token_file=None))


def _export(tmp_path, name: str, url: str, parallel) -> tuple:
    w = _workspace(tmp_path / name, url=url)
    c = _client(url)
    try:
        stats = rawdata.export_day(w, DAY, client=c, pause_s=0, out=lambda s: None,
                                   parallel=parallel)
    finally:
        c.close()
    return w, stats


def _saved(w) -> tuple[dict, list]:
    """The chunk files (path -> bytes) and the export log without its
    capture times and durations, in a stable order."""
    folder = w / "snapshots" / DAY.isoformat()
    chunks = {p.relative_to(folder).as_posix(): p.read_bytes()
              for p in sorted((folder / "series").rglob("*.json.gz"))}
    log = [{k: v for k, v in json.loads(line).items() if k not in DROP}
           for line in (folder / "export.jsonl").read_text().splitlines()]
    return chunks, sorted(log, key=lambda d: json.dumps(d, sort_keys=True))


def test_with_limits_of_1_and_4_the_server_gets_the_same_requests_and_the_files_match(
        tmp_path, fake_prom):
    w1, s1 = _export(tmp_path, "one", fake_prom.url, 1)
    assert fake_prom.most_open == 1
    seen1 = sorted(fake_prom.seen)
    fake_prom.seen.clear()
    fake_prom.most_open = 0
    w4, s4 = _export(tmp_path, "four", fake_prom.url, 4)
    assert 1 < fake_prom.most_open <= 4
    assert sorted(fake_prom.seen) == seen1
    assert len(seen1) == 1 + 8 + 3             # the count, 8 chunks, 3 pieces of the big one
    assert {k: s1[k] for k in ("asked", "ok", "failed", "bytes", "split")} == \
        {k: s4[k] for k in ("asked", "ok", "failed", "bytes", "split")}
    chunks1, log1 = _saved(w1)
    chunks4, log4 = _saved(w4)
    assert chunks1 == chunks4 and len(chunks1) == 10
    assert log1 == log4
    count1 = json.loads((w1 / "snapshots" / DAY.isoformat() / "series-count.json").read_text())
    count4 = json.loads((w4 / "snapshots" / DAY.isoformat() / "series-count.json").read_text())
    assert {k: v for k, v in count1.items() if k not in DROP} == \
        {k: v for k, v in count4.items() if k not in DROP}


@pytest.mark.parametrize("asked", [5, 50, 10 ** 6])
def test_no_caller_goes_above_the_hard_limit(tmp_path, fake_prom, asked):
    _export(tmp_path, f"many-{asked}", fake_prom.url, asked)
    assert fake_prom.most_open <= pace.HARD_MAX_PARALLEL == 4


def test_the_series_count_is_in_before_any_chunk_starts(tmp_path, fake_prom):
    _export(tmp_path, "order", fake_prom.url, 4)
    first_chunk = fake_prom.events.index(("start", prom.PATH_RANGE))
    count_end = fake_prom.events.index(("end", prom.PATH_QUERY))
    assert count_end < first_chunk
    assert sum(1 for e in fake_prom.events if e == ("start", prom.PATH_QUERY)) == 1


def test_the_workspace_setting_is_read_when_no_number_is_given(tmp_path, fake_prom):
    w = _workspace(tmp_path / "set", url=fake_prom.url, extra="  max_parallel_requests: 3\n")
    c = _client(fake_prom.url)
    try:
        rawdata.export_day(w, DAY, client=c, pause_s=0, out=lambda s: None)
    finally:
        c.close()
    assert 1 < fake_prom.most_open <= 3


def test_missing_means_one_at_a_time(tmp_path, fake_prom):
    w = _workspace(tmp_path / "unset", url=fake_prom.url)
    c = _client(fake_prom.url)
    try:
        rawdata.export_day(w, DAY, client=c, pause_s=0, out=lambda s: None)
    finally:
        c.close()
    assert fake_prom.most_open == 1


def test_an_environment_variable_does_not_raise_the_limit(tmp_path, fake_prom, monkeypatch):
    for name in ("ASCENDER_MAX_PARALLEL_REQUESTS", "MAX_PARALLEL_REQUESTS",
                 "PROMETHEUS_MAX_PARALLEL_REQUESTS"):
        monkeypatch.setenv(name, "64")
    _export(tmp_path, "env", fake_prom.url, None)
    assert fake_prom.most_open == 1


# --------------------------------------------------------------------------- #
# The stop rules: no new request starts once a rule says stop
# --------------------------------------------------------------------------- #


class StopClient:
    """An in-process client. The chunk at `stop_index` (in the order asked)
    comes back with `reply`, at once, or with `stop_waits_for` other
    requests open; the others take `hold` seconds, or, with `stop_waits_for`,
    until a little after the stop reply is back. No test depends on how fast
    the machine is."""

    def __init__(self, stop_index: int, reply: dict, hold: float = 0.3,
                 stop_waits_for: int = 0) -> None:
        self.stop_index, self.reply, self.hold = stop_index, reply, hold
        self.stop_waits_for = stop_waits_for
        self.lock = threading.Condition()
        self.replied = threading.Event()
        self.chunks = 0
        self.open = self.most_open = 0

    def ask(self, q):
        if q.label == "series_count":
            return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200,
                         body=_count_body(), elapsed_s=0.01)
        with self.lock:
            i = self.chunks
            self.chunks += 1
            self.open += 1
            self.most_open = max(self.most_open, self.open)
            self.lock.notify_all()
        try:
            if i == self.stop_index:
                with self.lock:
                    self.lock.wait_for(lambda: self.open > self.stop_waits_for, timeout=10)
                self.replied.set()
                return Reply(question=q, captured_at=MOMENT, **self.reply)
            if self.stop_waits_for:
                self.replied.wait(timeout=10)
                time.sleep(0.2)
            else:
                time.sleep(self.hold)
            return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200,
                         body=_matrix(q.start), elapsed_s=0.01)
        finally:
            with self.lock:
                self.open -= 1

    def close(self):
        pass


SLOW = {"ok": True, "http_status": 200, "body": None, "elapsed_s": rawdata.SLOW_REQUEST_S + 1}
FAILED = {"ok": False, "http_status": 503, "error": "HTTP 503: busy", "elapsed_s": 0.01}
TOKEN = {"ok": False, "http_status": 401, "error": "HTTP 401: no", "elapsed_s": 0.01}


def _pause_for(c):
    def pause(_s):
        c.replied.wait(timeout=10)   # the stop reply is back,
        time.sleep(0.2)              # and its request is done
    return pause


def _log(ws):
    path = ws / "snapshots" / DAY.isoformat() / "export.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()]


@pytest.mark.parametrize("reply,stop", [(SLOW, rawdata.StopExport),
                                        (FAILED, rawdata.StopExport)])
def test_a_stop_reply_that_comes_quickly_starts_nothing_more(ws, reply, stop):
    c = StopClient(0, dict(reply, body=_matrix("x")) if reply["ok"] else reply)
    with pytest.raises(stop):
        rawdata.export_day(ws, DAY, client=c, pause_s=0.05, out=lambda s: None,
                           sleep=_pause_for(c),
                           budget=[1], parallel=4)
    assert c.chunks == 1                       # the next start came after the reply was in
    assert len(_log(ws)) == 1


def test_a_refused_token_stops_every_pool_and_starts_nothing_more(tmp_path):
    w = _workspace(tmp_path)
    text = (w / "cluster.yaml").read_text() + "  - id: q\n    namespace: ns2\n"
    (w / "cluster.yaml").write_text(text)
    c = StopClient(0, TOKEN)
    with pytest.raises(rawdata.StopExport, match="turned the token down"):
        rawdata.export_day(w, DAY, client=c, pause_s=0.05, out=lambda s: None,
                           sleep=_pause_for(c),
                           parallel=4)
    assert c.chunks == 1


def test_the_requests_still_open_at_a_stop_are_saved_and_nothing_new_starts(ws):
    # The first chunk comes back slow while the next three are still open.
    c = StopClient(0, dict(SLOW, body=_matrix("slow")), stop_waits_for=3)
    with pytest.raises(rawdata.StopExport, match="a request took"):
        rawdata.export_day(ws, DAY, client=c, pause_s=0, out=lambda s: None,
                           sleep=lambda s: None, parallel=4)
    assert c.most_open == 4 and c.chunks == 4           # 4 more were left to ask
    log = _log(ws)
    # The three still open were waited for and saved; nothing started after.
    assert len(log) == 4 and sum(1 for x in log if x["ok"]) == 4
    folder = ws / "snapshots" / DAY.isoformat() / "series"
    assert len(list(folder.rglob("*.json.gz"))) == 4


def test_a_request_cap_is_never_passed_even_by_one_request(ws):
    class Quick(StopClient):
        pass
    capped = rawdata._Capped(Quick(-1, {}, hold=0.05), 4)
    with pytest.raises(rawdata.StopExport, match="request cap"):
        rawdata.export_day(ws, DAY, client=capped, pause_s=0, out=lambda s: None,
                           sleep=lambda s: None, parallel=4)
    assert capped.sent == 4                    # 1 count + 3 chunks
    assert capped.client.chunks == 3


def test_the_cap_holds_across_threads():
    class Plain:
        def __init__(self):
            self.n = 0
            self.lock = threading.Lock()

        def ask(self, q):
            with self.lock:
                self.n += 1
            time.sleep(0.01)
            return None
    capped = rawdata._Capped(Plain(), 5)
    refused = []

    def go():
        for _ in range(5):
            try:
                capped.ask(None)
            except rawdata.StopExport:
                refused.append(1)
    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert capped.sent == capped.client.n == 5 and len(refused) == 35


def test_one_at_a_time_is_as_before(ws):
    c = StopClient(-1, {}, hold=0.0)
    pauses = []
    stats = rawdata.export_day(ws, DAY, client=c, pause_s=0.5, out=lambda s: None,
                               sleep=pauses.append, parallel=1)
    assert c.most_open == 1 and stats["ok"] == 8
    assert pauses == [0.5] * 7                 # before every chunk but the first, as before


def test_the_pause_holds_between_one_start_and_the_next(ws):
    c = StopClient(-1, {}, hold=0.0)
    pauses = []
    rawdata.export_day(ws, DAY, client=c, pause_s=0.5, out=lambda s: None,
                       sleep=pauses.append, parallel=4)
    assert pauses == [0.5] * 7


# --------------------------------------------------------------------------- #
# The setting
# --------------------------------------------------------------------------- #


def test_the_hard_limit_is_one_constant():
    assert pace.HARD_MAX_PARALLEL == 4
    assert pace.open_limit(4) == 4 and pace.open_limit(5) == 4 and pace.open_limit(10 ** 9) == 4
    assert pace.open_limit(0) == pace.open_limit(-3) == 1
    assert pace.open_limit(None) == pace.open_limit("lots") == 1


def test_missing_means_one():
    assert pace.max_parallel(None) == pace.max_parallel({}) == 1
    assert pace.max_parallel({pace.MAX_PARALLEL_KEY: None}) == 1


@pytest.mark.parametrize("value", [1, 2, 3, 4])
def test_one_to_four_is_kept(value):
    assert pace.max_parallel({pace.MAX_PARALLEL_KEY: value}) == value
    assert pace.max_parallel_value(str(value)) == value


@pytest.mark.parametrize("value", [0, 5, 64, -1, 2.0, "2", True, [2]])
def test_any_other_value_is_refused_with_a_clear_message(value):
    with pytest.raises(pace.PaceError, match="whole number from 1 to 4"):
        pace.max_parallel({pace.MAX_PARALLEL_KEY: value})


@pytest.mark.parametrize("text", ["0", "5", "2.5", "two", ""])
def test_the_command_lines_value_is_checked_the_same_way(text):
    with pytest.raises(pace.PaceError, match="--set-max-parallel"):
        pace.max_parallel_value(text)


def test_the_pace_in_words():
    assert pace.words(0.5, 1) == pace.words() == "one at a time, with a pause of 0.5 s between them"
    assert pace.words(0.5, 3) == ("up to 3 open at once, with a pause of 0.5 s between one "
                                  "start and the next")
    assert pace.words(0.5, 9).startswith("up to 4 open at once")


def test_a_value_out_of_range_stops_a_command_before_it_does_anything(ws, capsys):
    (ws / "cluster.yaml").write_text(_cluster("https://p.example.test",
                                              "  max_parallel_requests: 9\n"))
    args = argparse.Namespace(pause=0.5, workspace=str(ws))
    assert "max_parallel_requests is 9" in cli.pause_refusal(args)
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    assert cli.main(["record", "export", "--from", "2026-11-19", "--workspace", str(ws),
                     "--confirm"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("STOPPED: cluster.yaml's prometheus.max_parallel_requests is 9")
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before


def _out_of_range(ws, value="9"):
    (ws / "cluster.yaml").write_text(_cluster("https://p.example.test",
                                              f"  max_parallel_requests: {value}\n"))


def _tree(ws):
    return sorted((p.relative_to(ws).as_posix(), p.stat().st_mtime_ns) for p in ws.rglob("*"))


@pytest.mark.parametrize("argv", [
    ["tick"], ["tick", "--confirm"],
    ["record", "so-far"],
    ["record", "so-far", "--digest", "0" * 12, "--who", WHO, "--quote", "yes"]])
@pytest.mark.parametrize("value", ["9", "0", "many"])
def test_a_command_with_no_pause_flag_refuses_it_too(ws, capsys, argv, value):
    # `cli.pause_refusal` looks only at commands with --pause; these have none.
    _out_of_range(ws, value)
    before = _tree(ws)
    assert cli.main([*argv, "--workspace", str(ws)]) == 2
    out = capsys.readouterr().out
    assert "STOPPED: cluster.yaml's prometheus.max_parallel_requests is" in out
    assert "whole number from 1 to 4" in out and "Traceback" not in out
    assert _tree(ws) == before


@pytest.mark.parametrize("confirm", [False, True])
def test_the_daily_snapshot_refuses_it_when_called_in_process(ws, confirm):
    from ascender.snapshot import daily
    _out_of_range(ws)
    said = []
    assert daily.run(ws, confirm=confirm, no_kube=True, out=said.append,
                     record_fn=lambda w: pytest.fail("nothing is recorded")) == 2
    assert len(said) == 1 and said[0].startswith("STOPPED: cluster.yaml's prometheus.")


def test_a_capture_called_in_process_refuses_it_before_it_moves_anything(ws):
    from ascender.recorder import so_far
    _out_of_range(ws)
    before = _tree(ws)
    with pytest.raises(so_far.SoFarError, match="max_parallel_requests is 9.*nothing was read"):
        so_far.capture(ws, digest="0" * 12, who=WHO, quote="yes", client=object())
    assert _tree(ws) == before


def test_the_exports_preview_states_the_most_open_at_once(ws, capsys):
    assert cli.main(["record", "export", "--from", "2026-11-19", "--workspace", str(ws)]) == 2
    assert "one at a time, with a pause of 0.5 s between them" in capsys.readouterr().out
    (ws / "cluster.yaml").write_text(_cluster("https://p.example.test",
                                              "  max_parallel_requests: 3\n"))
    assert cli.main(["record", "export", "--from", "2026-11-19", "--workspace", str(ws)]) == 2
    assert ("up to 3 open at once, with a pause of 0.5 s between one start and the next"
            in capsys.readouterr().out)


def test_a_read_that_stays_one_at_a_time_says_so(ws, capsys):
    (ws / "cluster.yaml").write_text(_cluster("https://p.example.test",
                                              "  max_parallel_requests: 3\n"))
    assert cli.main(["record", "measure", "--day", "2026-11-19", "--workspace", str(ws)]) == 2
    assert "one at a time, with a pause of 0.5 s between them" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Only the owner's go changes it
# --------------------------------------------------------------------------- #


def _draft(ws, **kw):
    return cc.draft(ws, why="a made-up reason", by=WHO, ops=cc.parse_ops(**kw), ask=False)


def test_a_cluster_change_sets_it_and_says_it_presses_harder(ws):
    assert cc.parse_ops(set_max_parallel="3") == [{"op": "set_max_parallel", "requests": 3}]
    res = _draft(ws, set_max_parallel="3")
    assert any("prometheus.max_parallel_requests): 1 (the default) -> 3" in x
               for x in res["explain"]["lines"])
    assert any("more Prometheus requests open at once: up to 3" in x
               for x in res["explain"]["widens"])
    cc.decide(ws, res["name"], "approve", digest=res["sha256"], who=WHO, source="chat",
              quote=f"go {res['code']}")
    text = (ws / "cluster.yaml").read_text()
    assert "# Made-up cluster facts." in text
    assert yaml.safe_load(text)["prometheus"][pace.MAX_PARALLEL_KEY] == 3
    assert pace.workspace_parallel(ws) == 3


def test_fewer_at_once_does_not_widen(ws):
    (ws / "cluster.yaml").write_text(_cluster("https://p.example.test",
                                              "  max_parallel_requests: 4\n"))
    res = _draft(ws, set_max_parallel="2")
    assert not any("open at once" in x for x in res["explain"]["widens"])


@pytest.mark.parametrize("value", ["0", "5", "2.5", "many", ""])
def test_a_value_out_of_range_is_never_drafted(ws, value):
    with pytest.raises(cc.ClusterChangeError, match="--set-max-parallel"):
        cc.parse_ops(set_max_parallel=value)


@pytest.mark.parametrize("value", ["0", "9", "2.5", "many", "true"])
def test_a_whole_file_with_a_value_out_of_range_is_never_drafted(ws, tmp_path, value):
    f = tmp_path / "p.yaml"
    f.write_text(_cluster("https://p.example.test", f"  max_parallel_requests: {value}\n"))
    with pytest.raises(cc.ClusterChangeError, match="not drafted.*max_parallel_requests"):
        cc.draft(ws, why="w", by=WHO, file=f, ask=False, name="bad-file")
    assert not cc.folder(ws, "bad-file").exists()


def test_a_draft_with_a_value_out_of_range_is_never_written(ws, tmp_path, monkeypatch):
    # A draft made before the value was checked: the write checks it again.
    f = tmp_path / "p.yaml"
    f.write_text(_cluster("https://p.example.test", "  max_parallel_requests: 9\n"))
    with monkeypatch.context() as m:
        m.setattr(cc, "_check_parallel", lambda doc, so: None)
        res = cc.draft(ws, why="w", by=WHO, file=f, ask=False, name="old-draft")
    before = (ws / "cluster.yaml").read_bytes()
    with pytest.raises(cc.ClusterChangeError, match="nothing was written.*max_parallel_requests"):
        cc.decide(ws, res["name"], "approve", digest=res["sha256"], who=WHO, source="chat",
                  quote=f"go {res['code']}")
    assert (ws / "cluster.yaml").read_bytes() == before
    assert not list(ws.glob("cluster.yaml.bak-*"))


def test_the_standing_rule_and_the_pick_up_never_change_it(ws, tmp_path):
    assert "set_max_parallel" in cc.OWNER_ONLY_OPS
    assert ("prometheus", pace.MAX_PARALLEL_KEY) in cc.OWNER_ONLY_KEYS
    grant = type("G", (), {"ok": True, "record": lambda self: {"who": "ascender",
                                                                "source": "standing-rule"}})()
    res = cc.draft(ws, why="w", by=WHO, ops=cc.parse_ops(set_max_parallel="4"), ask=False,
                   name="rule-op")
    with pytest.raises(cc.ClusterChangeError, match="only the owner's go"):
        cc.apply_under_rule(ws, res["name"], grant=grant)
    f = tmp_path / "p.yaml"                          # a whole-file draft: read by what it says
    f.write_text(_cluster("https://p.example.test", "  max_parallel_requests: 4\n"))
    res = cc.draft(ws, why="w", by=WHO, file=f, ask=False, name="rule-file")
    with pytest.raises(cc.ClusterChangeError,
                       match="changes prometheus.max_parallel_requests: only"):
        cc.apply_under_rule(ws, res["name"], grant=grant)
    assert pace.workspace_parallel(ws) == 1


def test_the_flag_from_the_command_line(ws):
    assert cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO, "--workspace",
                     str(ws), "--set-max-parallel", "2"]) == 0
    [d] = cc.status(ws)
    assert cc.load(ws, d["name"])["ops"] == [{"op": "set_max_parallel", "requests": 2}]
    assert d["name"].endswith("prometheus-parallel")
