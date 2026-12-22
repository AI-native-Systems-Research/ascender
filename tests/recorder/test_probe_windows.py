"""The retention probe asks about windows, not instants, and checks each
pool's server_label against the vLLM series. A made-up Prometheus in
memory: it knows when vLLM servers were up, where its retention edge is,
and which label sets each namespace's series carry. Nothing is sent
anywhere and only tmp folders are written."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ascender import cli
from ascender.cluster_change import parse_ops
from ascender.recorder import prom, record

TOKEN = "sha256~FAKE-PROBE-TOKEN-do-not-save-0123456789"
HOST = "prom.example.test"
CAPTURE = date(2026, 11, 21)
FAR_BACK = "2026-01-01T00:00:00Z"


def _t(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


class Resp:
    def __init__(self, status: int, body=None):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class WindowProm:
    """`up`: (start, end) stretches when vLLM servers sent samples. `edge`:
    the oldest time Prometheus still holds. `series`: each namespace's label
    sets. A bare gauge at T looks back 5 minutes, as Prometheus does; a
    `[W]` window looks back W."""

    def __init__(self, up, edge=FAR_BACK, series=None, status=200, error=None):
        self.up = [(_t(a), _t(b)) for a, b in up]
        self.edge = _t(edge)
        self.series = series or {}
        self.status, self.error = status, error
        self.calls: list[dict] = []

    def _has(self, lo: float, hi: float) -> bool:
        lo = max(lo, self.edge)
        return any(a <= hi and b > lo for a, b in self.up) and lo < hi

    def get(self, url, params=None, headers=None, timeout=None, verify=None,
            allow_redirects=None):
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        params = dict(params or {})
        self.calls.append({"url": url, "params": params})
        if self.error is not None:
            raise self.error
        if self.status != 200:
            return Resp(self.status, {"status": "error", "error": "Unauthorized"})
        if url.endswith("/buildinfo"):
            return Resp(200, {"status": "success", "data": {"version": "2.99.0"}})
        q, at = params["query"], _t(params["time"])
        m = re.search(r"\[(\d+)([dhms])\]", q)
        width = int(m.group(1)) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[m.group(2)] if m else 300
        rows = []
        if self._has(at - width, at):
            if q.startswith("group without"):
                ns = re.search(r'namespace="([^"]+)"', q).group(1)
                rows = [{"metric": dict(s), "value": [at, "1"]} for s in self.series.get(ns, [])]
            else:
                rows = [{"metric": {}, "value": [at, "4"]}]
        return Resp(200, {"status": "success", "data": {"resultType": "vector", "result": rows}})

    def _forbidden(self, *a, **k):
        raise AssertionError("only GET is ever sent")

    post = put = patch = delete = request = _forbidden

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in prom.WRITE_CREDENTIAL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def token(tmp_path):
    p = tmp_path / "token"
    p.write_text(TOKEN + "\n")
    return p


def make_ws(tmp_path: Path, token: Path, pools: str = "  - id: pool-a\n    namespace: ns-a\n"):
    w = tmp_path / "ws"
    w.mkdir(parents=True, exist_ok=True)
    (w / "cluster.yaml").write_text(
        "cluster_id: testcluster\n"
        f"prometheus:\n  url: https://{HOST}\n  token_file: {token}\n"
        f"pools:\n{pools}")
    return w


SHARED = ("  - id: pool-a\n    namespace: ns-shared\n    model: model-a\n"
          "    server_label: {name: llm_d_ai_guide, value: a-guide}\n"
          "  - id: pool-b\n    namespace: ns-shared\n    model: model-b\n"
          "    server_label: {name: llm_d_ai_guide, value: b-guide}\n"
          "  - id: pool-c\n    namespace: ns-c\n")


def probe(ws, server, token, *, labels=False, lines=None):
    client = prom.PromClient(prom.PromSettings(url=f"https://{HOST}", token_file=token),
                             session=server)
    out = lines if lines is not None else []
    return record.probe_retention(ws, client=client, capture_date=CAPTURE, pause_s=0,
                                  out=out.append, sleep=lambda s: None, server_labels=labels)


def daily(hours: tuple[int, int], first: date, last: date):
    """Up `hours` (UTC) of every day from `first` to `last`."""
    out, d = [], first
    while d <= last:
        out.append((f"{d}T{hours[0]:02d}:00:00Z", f"{d}T{hours[1]:02d}:00:00Z"))
        d += timedelta(days=1)
    return out


# --------------------------------------------------------------------------- #
# How a point is read
# --------------------------------------------------------------------------- #


def test_the_points_are_windows_that_tile_the_span():
    qs = [q for q in record.probe_questions(CAPTURE) if q.label != prom.BUILDINFO_LABEL]
    assert all(q.query.startswith(record.PROBE_PREFIX) and q.kind == "instant" for q in qs)
    times = [q.time for q in qs]
    assert times == sorted(times, reverse=True)
    # The ends of yesterday and the day before are points.
    assert times[:2] == ["2026-11-20T23:59:59Z", "2026-11-19T23:59:59Z"]
    # Each window reaches back to the next older point: no hole between them.
    for q, older in zip(qs, qs[1:]):
        days = int(re.search(r"\[(\d+)d\]", q.query).group(1))
        assert _t(q.time) - days * 86400 == _t(older.time)
    # Each target day's lookback start is a point, so full_7d is exact there.
    for d in record.probe_target_days(CAPTURE):
        assert record._fmt(record._ts(record.moment_for(d)) - record.LOOKBACK) in times
    assert len(qs) + 1 <= 12                      # still a small count for the owner


def test_a_pool_up_only_part_of_each_day_is_seen(tmp_path, token):
    """Up 10:00 to 14:00 UTC only: the old instant question at each midnight
    found nothing, the window does."""
    server = WindowProm(daily((10, 14), date(2026, 9, 1), date(2026, 11, 20)))
    bare = server.get(f"https://{HOST}/api/v1/query",
                      {"query": "count(vllm:kv_cache_usage_perc)", "time": "2026-11-20T00:00:00Z"},
                      headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert bare["data"]["result"] == []
    s = probe(make_ws(tmp_path, token), server, token)
    oldest_point = record.probe_points(CAPTURE, record.probe_target_days(CAPTURE))[-1]
    assert s["held_from"] == oldest_point
    assert all(d["full_7d"] for d in s["days"].values())
    assert s["idle_points"] == [] and s["replies"]["failed"] == 0


def test_held_from_is_never_older_than_what_a_window_proves(tmp_path, token):
    """Held from Nov 7 00:00. The window ending Nov 9 23:59:59 has data, but
    that does not prove Nov 6 is held, so held_from is Nov 9's end."""
    s = probe(make_ws(tmp_path, token), WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")],
                                                   edge="2026-11-07T00:00:00Z"), token)
    assert s["held_from"] == "2026-11-09T23:59:59Z"
    assert s["oldest_day_fully_held"] == "2026-11-10"
    assert _t(s["held_from"]) >= _t("2026-11-07T00:00:00Z")


def test_only_the_newest_points_have_data(tmp_path, token):
    """A new pool, up since yesterday morning: data is held from about the
    end of yesterday, not "no data"; no finished day is fully held yet."""
    lines: list[str] = []
    s = probe(make_ws(tmp_path, token),
              WindowProm([("2026-11-20T08:00:00Z", "2026-11-21T00:00:00Z")]), token, lines=lines)
    assert s["held_from"] == s["newest_with_data"] == "2026-11-20T23:59:59Z"
    assert s["oldest_day_fully_held"] == "2026-11-21"
    assert not any(d["full_7d"] for d in s["days"].values())
    text = "\n".join(lines)
    assert "held from about 2026-11-20T23:59:59Z" in text
    assert "none finished yet" in text and "No data found" not in text
    # Days are UTC, and when to run it again is a clock time, not "tomorrow".
    assert "days are UTC" in text and "again after 00:00 UTC on 2026-11-22" in text
    assert "tomorrow" not in text and "a part-day would skew them" in text
    # Up since the day before: yesterday is fully held.
    s = probe(make_ws(tmp_path / "b", token),
              WindowProm([("2026-11-19T08:00:00Z", "2026-11-21T00:00:00Z")]), token)
    assert s["held_from"] == "2026-11-19T23:59:59Z" and s["oldest_day_fully_held"] == "2026-11-20"


def test_an_idle_gap_is_not_the_retention_edge(tmp_path, token):
    """Data at 1 day back, none for two weeks, data again before that: a
    gap after older data means the pools were off; the data there is held."""
    lines: list[str] = []
    server = WindowProm([("2026-11-01T00:00:00Z", "2026-11-05T00:00:00Z"),
                         ("2026-11-20T00:00:00Z", "2026-11-21T00:00:00Z")])
    s = probe(make_ws(tmp_path, token), server, token, lines=lines)
    assert s["held_from"] == "2026-11-06T23:59:59Z"
    assert "2026-11-19T23:59:59Z" in s["idle_points"]
    assert all(d["full_7d"] for d in s["days"].values())
    assert any("pools were off then" in l for l in lines)


def test_all_success_but_empty_says_so_plainly(tmp_path, token):
    lines: list[str] = []
    s = probe(make_ws(tmp_path, token), WindowProm([]), token, lines=lines)
    assert s["held_from"] is None
    # The counts are the window questions' only (10), not the version check.
    assert s["replies"]["failed"] == 0 and s["replies"]["http_status"] == {"200": 10}
    assert any("answered every window question, but holds no vLLM data" in l
               and "(UTC days" in l and "run it again after 00:00 UTC on 2026-11-22" in l
               and "once a server has run" in l for l in lines), lines


class VersionRefused(WindowProm):
    """A proxy that lets the query paths through, and refuses buildinfo."""

    def get(self, url, params=None, headers=None, **k):
        if url.endswith("/buildinfo"):
            self.calls.append({"url": url, "params": dict(params or {})})
            return Resp(403, {"status": "error", "error": "Forbidden"})
        return super().get(url, params=params, headers=headers, **k)


def test_a_failed_version_check_is_not_why_no_data_was_found(tmp_path, token):
    lines: list[str] = []
    s = probe(make_ws(tmp_path, token), VersionRefused([]), token, lines=lines)
    assert s["replies"] == {"total": 10, "ok": 10, "failed": 0, "http_status": {"200": 10},
                            "first_error": None}
    assert [f["label"] for f in s["other_failures"]] == [prom.BUILDINFO_LABEL]
    text = "\n".join(lines)
    assert "answered every window question" in text and "questions failed" not in text
    assert "Note: " + prom.BUILDINFO_LABEL + " failed: HTTP 403" in text


@pytest.mark.parametrize("status", [401, 403])
def test_refused_token_replies_are_counted(tmp_path, token, status):
    s = probe(make_ws(tmp_path, token), WindowProm([], status=status), token)
    assert s["held_from"] is None and s["replies"]["http_status"] == {str(status): 10}
    assert s["replies"]["first_error"].startswith(f"HTTP {status}")
    assert TOKEN not in json.dumps(s)


def test_a_tls_error_is_kept_without_the_token(tmp_path, token):
    err = ConnectionError("SSLError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify "
                          f"failed (sent Bearer {TOKEN})")
    s = probe(make_ws(tmp_path, token), WindowProm([], error=err), token)
    assert s["replies"]["http_status"] == {"no reply": 10}
    assert "CERTIFICATE_VERIFY_FAILED" in s["replies"]["first_error"]
    assert TOKEN not in (tmp_path / "ws" / "snapshots").joinpath(
        "_probe", CAPTURE.isoformat(), "probe.json").read_text()


def test_old_instant_replies_in_the_same_folder_are_not_read(tmp_path, token):
    """A probe folder from before the change holds replies to the bare
    instant question: they say nothing about the windows and are skipped."""
    ws = make_ws(tmp_path, token)
    old = record.Reply(question=record.Question(
        tool="extra", label="retention.midnight-7d", query="count(vllm:kv_cache_usage_perc)",
        kind="instant", time="2026-10-01T00:00:00Z"), captured_at="2026-11-21T00:00:00Z", ok=True,
        body={"status": "success", "data": {"result": [{"metric": {}, "value": [0, "1"]}]}})
    folder = ws / "snapshots" / "_probe" / CAPTURE.isoformat() / "replies"
    record._write_jsonl(folder / "replies.jsonl", [old])
    s = probe(ws, WindowProm([]), token)
    assert s["held_from"] is None


def test_an_old_probe_json_still_works(tmp_path):
    """probe.json files saved before the change: held_from and
    oldest_day_fully_held are read as before."""
    ws = tmp_path / "ws"
    (ws / "snapshots" / "_probe" / "2026-11-20").mkdir(parents=True)
    (ws / "cluster.yaml").write_text("cluster_id: c\npools:\n  - id: p\n    namespace: ns1\n")
    (ws / "snapshots" / "_probe" / "2026-11-20" / "probe.json").write_text(json.dumps(
        {"captured_at": "2026-11-20T01:00:00Z", "held_from": "2026-11-07T00:00:00Z",
         "oldest_day_fully_held": "2026-11-07", "first_missing_point": None, "days": {}}))
    assert record.latest_probe(ws)["oldest_day_fully_held"] == "2026-11-07"
    assert record.newest_probe(ws)["held_from"] == "2026-11-07T00:00:00Z"
    assert record.latest_server_labels(ws) == {}
    (ws / "snapshots" / "2026-11-17").mkdir(parents=True)
    assert record.build_manifest("2026-11-17", ws, []).partial_7d is False
    assert record.build_manifest("2026-11-10", ws, []).partial_7d is True


# --------------------------------------------------------------------------- #
# The server-label check
# --------------------------------------------------------------------------- #


def _series(*rows):
    base = {"container": "vllm", "endpoint": "metrics", "engine": "0", "job": "ns-shared/vllm",
            "namespace": "ns-shared", "prometheus": "monitoring/k8s"}
    return [{**base, **r} for r in rows]


def test_one_check_per_namespace_and_the_preview_counts_it(tmp_path, token, capsys, monkeypatch):
    ws = make_ws(tmp_path, token, SHARED)
    checks = record.server_label_questions(CAPTURE, ws)
    assert [q.label for q in checks] == ["server_label.ns-shared"]
    assert 'namespace="ns-shared"' in checks[0].query and "[7d]" in checks[0].query
    assert checks[0].time == "2026-11-20T23:59:59Z"

    def boom(*a, **k):
        raise AssertionError("client built without --confirm")
    monkeypatch.setattr(record, "client_from_workspace", boom)
    assert cli.main(["record", "probe", "--workspace", str(ws)]) == record.REFUSED
    n = len(record.probe_questions(datetime.now(timezone.utc).date(), workspace=ws))
    out = capsys.readouterr().out
    assert f"would send {n} GET requests" in out and "1 server-label check" in out
    points = sum(1 for q in record.probe_questions(datetime.now(timezone.utc).date())
                 if q.label.startswith(record.PROBE_POINT_LABEL))
    assert f"1 version question, {points} small questions, each about a window" in out
    assert "1 role-label check" in out          # ns-c has no server-label check
    assert points + 3 == n


def test_a_matching_server_label(tmp_path, token):
    ws = make_ws(tmp_path, token, SHARED)
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")], series={"ns-shared": _series(
        {"llm_d_ai_guide": "a-guide", "model_name": "model-a"},
        {"llm_d_ai_guide": "b-guide", "model_name": "model-b"})})
    lines: list[str] = []
    s = probe(ws, server, token, labels=True, lines=lines)
    assert len(server.calls) == len(record.probe_questions(CAPTURE, workspace=ws))
    assert {p: c["state"] for p, c in s["server_labels"].items()} == {
        "pool-a": "matches", "pool-b": "matches"}
    assert any("pool-a: server label llm_d_ai_guide=a-guide matches" in l for l in lines)


def test_a_server_label_the_metrics_do_not_carry(tmp_path, token):
    """The pod selector's label is not copied onto the metrics: the check
    lists the labels the series carry and suggests one that tells the pools
    apart, with the pool's own value where its model names it."""
    ws = make_ws(tmp_path, token, SHARED)
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")], series={"ns-shared": _series(
        {"model_name": "model-a"}, {"model_name": "model-b"})})
    lines: list[str] = []
    s = probe(ws, server, token, labels=True, lines=lines)
    a = s["server_labels"]["pool-a"]
    assert a["state"] == "no_match"
    assert "model_name" in a["labels"] and "llm_d_ai_guide" not in a["labels"]
    assert a["suggest"] == {"name": "model_name", "value": "model-a",
                            "values": ["model-a", "model-b"]}
    assert "--set-server-label pool-a=model_name=model-a" in a["fix"]
    flag = a["fix"].split("--set-server-label ", 1)[1]
    assert parse_ops(set_server_label=[flag]) == [
        {"op": "set_server_label", "pool": "pool-a", "name": "model_name", "value": "model-a"}]
    assert s["server_labels"]["pool-b"]["suggest"]["value"] == "model-b"
    assert any(l.startswith("Pool pool-a: PROBLEM") and "--set-server-label" in l for l in lines)


def test_a_suggestion_without_a_known_model_lists_the_values(tmp_path, token):
    rows = _series({"model_name": "x-1"}, {"model_name": "x-2"})
    c = record.check_server_label("p", "ns-shared", "guide", "g1", _reply(rows))
    assert c["state"] == "no_match" and c["suggest"]["value"] is None
    assert "p=model_name=VALUE" in c["fix"] and "x-1, x-2" in c["why"]
    # Only pod-level labels differ: nothing is suggested.
    c = record.check_server_label("p", "ns-shared", "guide", "g1", _reply(_series({}, {})))
    assert c["suggest"] is None and "p=LABEL=VALUE" in c["fix"]


def test_a_pool_off_all_week_beside_a_running_one_is_not_called_wrong(tmp_path, token):
    """pool-a scaled to 0 all week, pool-b up: the series carry the label,
    only with pool-b's value. pool-a may just be off: not_seen, not no_match."""
    ws = make_ws(tmp_path, token, SHARED)
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")], series={"ns-shared": _series(
        {"llm_d_ai_guide": "b-guide", "model_name": "model-b"})})
    lines: list[str] = []
    s = probe(ws, server, token, labels=True, lines=lines)
    a = s["server_labels"]["pool-a"]
    assert a["state"] == "not_seen" and a["seen_values"] == ["b-guide"] and "fix" not in a
    assert s["server_labels"]["pool-b"]["state"] == "matches"
    assert not any("PROBLEM" in l for l in lines)
    assert any("pool-a: server label llm_d_ai_guide=a-guide was not seen" in l for l in lines)
    # Its own model is there under another label: the label is wrong after all.
    c = record.check_server_label("pool-a", "ns-shared", "llm_d_ai_guide", "a-guide", _reply(
        _series({"llm_d_ai_guide": "b-guide", "model_name": "model-b"},
                {"llm_d_ai_guide": "other", "model_name": "model-a"})), "model-a")
    assert c["state"] == "no_match" and "pool-a=model_name=model-a" in c["fix"]


def test_a_pool_alone_in_its_namespace_is_not_a_problem(tmp_path, token):
    """Its questions use the namespace only, so a label that matches
    nothing is said, not flagged."""
    ws = make_ws(tmp_path, token, "  - id: pool-a\n    namespace: ns-a\n    model: model-a\n"
                 "    server_label: {name: llm_d_ai_guide, value: a-guide}\n")
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")],
                        series={"ns-a": [{"namespace": "ns-a", "model_name": "model-a"}]})
    lines: list[str] = []
    s = probe(ws, server, token, labels=True, lines=lines)
    a = s["server_labels"]["pool-a"]
    assert a["state"] == "no_match" and a["shared"] is False
    assert not any("PROBLEM" in l for l in lines)
    assert any("alone in its namespace" in l for l in lines)


def test_a_namespace_with_no_vllm_series_is_not_called_wrong(tmp_path, token):
    """Every pool scaled to 0 for the whole window: the label cannot be
    checked yet, which is not the same as wrong."""
    ws = make_ws(tmp_path, token, SHARED)
    server = WindowProm([(FAR_BACK, "2026-11-01T00:00:00Z")],
                        series={"ns-shared": _series({"model_name": "model-a"})})
    s = probe(ws, server, token, labels=True)
    assert {c["state"] for c in s["server_labels"].values()} == {"no_series"}
    assert s["held_from"]                         # the older data is still held


def test_a_failed_check_is_unknown(tmp_path, token):
    ws = make_ws(tmp_path, token, SHARED)
    s = probe(ws, WindowProm([], status=403), token, labels=True)
    assert {c["state"] for c in s["server_labels"].values()} == {"unknown"}


def _reply(rows):
    q = record.Question(tool="extra", label="server_label.ns-shared", query="x", kind="instant",
                        time="2026-11-20T23:59:59Z")
    return record.Reply(question=q, captured_at="2026-11-21T00:00:00Z", ok=True, body={
        "status": "success", "data": {"result": [{"metric": r, "value": [0, "1"]} for r in rows]}})


# --------------------------------------------------------------------------- #
# The role-label check (issue #239)
# --------------------------------------------------------------------------- #

ROLES = ("  - id: pool-a\n    namespace: ns-a\n"
         "    expected_pods: {prefill: 1, decode: 2}\n"
         "  - id: pool-b\n    namespace: ns-b\n")


def _ns(ns, *rows):
    base = {"container": "vllm", "job": ns + "/vllm", "namespace": ns}
    return [{**base, **r} for r in rows]


def test_one_role_check_per_namespace_without_a_server_label_check(tmp_path, token):
    ws = make_ws(tmp_path, token, SHARED)
    qs = record.role_label_questions(CAPTURE, ws)
    assert [q.label for q in qs] == ["role_label.ns-c"]
    assert 'namespace="ns-c"' in qs[0].query and "group without (instance, pod)" in qs[0].query
    assert qs[0].time == "2026-11-20T23:59:59Z"


def test_a_role_in_another_label_is_a_problem_with_its_fix(tmp_path, token):
    """The servers carry their role as pd_role, and cluster.yaml names no
    role_label: every role-filtered rule reads nothing."""
    ws = make_ws(tmp_path, token, ROLES)
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")], series={
        "ns-a": _ns("ns-a", {"pd_role": "prefill"}, {"pd_role": "decode"}),
        "ns-b": _ns("ns-b", {"model_name": "model-b"})})
    lines: list[str] = []
    s = probe(ws, server, token, labels=True, lines=lines)
    assert len(server.calls) == len(record.probe_questions(CAPTURE, workspace=ws))
    a = s["role_labels"]["pool-a"]
    assert (a["state"], a["name"]) == ("no_match", "llm_d_ai_role")
    assert a["suggest"] == {"name": "pd_role", "values": ["decode", "prefill"]}
    assert "`role_label: pd_role` on pool pool-a" in a["fix"]
    assert s["role_labels"]["pool-b"]["state"] == "no_roles"
    (line,) = [l for l in lines if l.startswith("Pool pool-a: PROBLEM")]
    assert "pd_role" in line and "reads nothing" in line
    assert not any(l.startswith("Pool pool-b") for l in lines)


def test_a_role_label_on_the_series_matches(tmp_path, token):
    ws = make_ws(tmp_path, token, ROLES.replace("    expected_pods",
                                                "    role_label: pd_role\n    expected_pods"))
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")], series={
        "ns-a": _ns("ns-a", {"pd_role": "prefill"}, {"pd_role": "decode"})})
    lines: list[str] = []
    s = probe(ws, server, token, labels=True, lines=lines)
    a = s["role_labels"]["pool-a"]
    assert (a["state"], a["name"], a["values"]) == ("matches", "pd_role", ["decode", "prefill"])
    assert any("Pool pool-a: role label pd_role matches" in l for l in lines)
    assert s["role_labels"]["pool-b"]["state"] == "no_series"


def test_expected_roles_with_no_role_on_the_series_is_a_problem():
    q = record.Question(tool="extra", label="role_label.ns-a", query="x", kind="instant",
                        time="2026-11-20T23:59:59Z")
    r = record.Reply(question=q, captured_at="2026-11-21T01:00:00Z", ok=True, body={
        "status": "success", "data": {"result": [
            {"metric": m, "value": [0, "1"]} for m in _ns("ns-a", {"model_name": "m"})]}})
    c = record.check_role_label("pool-a", "ns-a", "llm_d_ai_role", r,
                                expected_roles=["decode", "prefill"])
    assert c["state"] == "no_match" and c["suggest"] is None
    assert "expects decode, prefill servers" in c["why"] and "model_name" in c["why"]
    assert record.check_role_label("pool-a", "ns-a", "llm_d_ai_role", r)["state"] == "no_roles"


def test_the_role_check_reads_the_server_label_reply_and_only_the_pools_series(tmp_path, token):
    """A shared namespace: no second question, and the other pool's role
    label does not make this pool's check pass."""
    pools = SHARED.replace("    server_label: {name: llm_d_ai_guide, value: b-guide}\n",
                           "    server_label: {name: llm_d_ai_guide, value: b-guide}\n"
                           "    role_label: pd_role\n")
    ws = make_ws(tmp_path, token, pools)
    assert [q.label for q in record.role_label_questions(CAPTURE, ws)] == ["role_label.ns-c"]
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")], series={"ns-shared": _series(
        {"llm_d_ai_guide": "a-guide", "llm_d_ai_role": "decode"},
        {"llm_d_ai_guide": "b-guide", "llm_d_ai_role": "decode"})})
    s = probe(ws, server, token, labels=True)
    assert s["role_labels"]["pool-a"]["state"] == "matches"
    b = s["role_labels"]["pool-b"]
    assert b["state"] == "no_match" and b["suggest"]["name"] == "llm_d_ai_role"
    assert s["role_labels"]["pool-c"]["state"] == "no_series"


def test_without_labels_the_probe_asks_no_role_check(tmp_path, token):
    ws = make_ws(tmp_path, token, ROLES)
    server = WindowProm([(FAR_BACK, "2026-11-21T00:00:00Z")])
    s = probe(ws, server, token)
    assert "role_labels" not in s
    assert not any("group without" in str(c["params"].get("query", ""))
                   for c in server.calls)
    assert record.latest_role_labels(ws) == {}


def test_the_newest_answered_check_per_pool_is_used(tmp_path):
    ws = tmp_path / "ws"
    for day, state in (("2026-11-19", "no_match"), ("2026-11-20", "unknown")):
        p = ws / "snapshots" / "_probe" / day
        p.mkdir(parents=True)
        (p / "probe.json").write_text(json.dumps({"captured_at": f"{day}T01:00:00Z",
                                                  "held_from": None, "server_labels": {
            "pool-a": {"name": "n", "value": "v", "state": state}}}))
    got = record.latest_server_labels(ws)["pool-a"]
    assert got["state"] == "no_match" and got["captured_at"] == "2026-11-19T01:00:00Z"
