"""`ascender record left-out`: data a recorded day left out because cluster.yaml
was wrong then (owner, 2026-12-02). No network; made-up names only.

The story, as it happened to a real pool: on DAY, cluster.yaml declared a
second pool, beta, in alpha's namespace, so the namespace counted as holding
several pools and alpha's GPU (DCGM) questions could not be scoped. The day
was recorded without them, and is complete. cluster.yaml is fixed now (beta
is gone), and the GPU questions can be asked.
"""
from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from ascender import cli, ledger, standing_rule
from ascender.recorder import daily, leftout, rawdata, record
from ascender.recorder.model import Question, Reply, to_json
from ascender.snapshot import manifest
from detectors.core import replies as core_replies
from detectors.core.tests import helpers

DAY = date(2026, 11, 19)
FINE = date(2026, 11, 20)          # a day recorded with today's cluster.yaml: nothing left out
OLD = date(2026, 11, 2)            # Prometheus no longer holds it
MOMENT = "2026-11-19T23:59:59Z"
PROM = {"url": "https://p.example.test", "token_file": "/nonexistent"}
THEN = {"cluster_id": "madeup", "prometheus": PROM,
        "pools": [{"id": "alpha", "namespace": "ns-a"}, {"id": "beta", "namespace": "ns-a"}]}
NOW = {"cluster_id": "madeup", "prometheus": PROM,
       "pools": [{"id": "alpha", "namespace": "ns-a"}]}
UNAVAILABLE = {"$DCGM_SELECTOR": "namespace ns-a holds several pools; GPU metrics carry no "
                                 "pool label, so the pool's server names are needed"}

GPU = "DCGM_FI_DEV_GPU_UTIL"
BYTES = "vllm:estimated_read_bytes_per_gpu_total"


def q(tool, label, query, pool="alpha", day=DAY):
    return Question(tool=tool, label=label, query=query, kind="instant",
                    time=f"{day.isoformat()}T23:59:59Z", pool=pool)


def fake_build(day, ws, base, pool):
    """Stands in for the daily run's build. What it lists depends on the
    cluster.yaml it is given, as the real one does: with alpha's namespace
    shared, no GPU question (and headroom skips its MFU guard after it);
    alone, its vLLM questions are scoped by the namespace only. A rule
    added after the day is in every build."""
    assert Path(ws).is_absolute()      # the real dry runs run in other folders
    doc = yaml.safe_load(Path(base or ws / "cluster.yaml").read_text())
    shared = sum(1 for p in doc["pools"] if p["namespace"] == "ns-a") > 1
    out = [q("rule_pack", "new-rule/value[value]", 'max(vllm:new_metric{namespace="ns-a"})', day=day)]
    if shared:
        out.append(q("rule_pack", "running/value[value]",
                     'max(vllm:num_requests_running{namespace="ns-a", llm_d_ai_guide="alpha"})',
                     day=day))
    else:
        out += [q("rule_pack", "running/value[value]",
                  'max(vllm:num_requests_running{namespace="ns-a"})', day=day),
                q("rule_pack", "dcgm-available/value[value]",
                  f'count({GPU}{{exported_namespace="ns-a"}})', day=day),
                q("headroom", "D6_dcgm_avg_util",
                  f'avg(avg_over_time({GPU}{{exported_namespace="ns-a"}}[24h]))', day=day),
                q("headroom", f"G_{BYTES}.count", f'count({BYTES}{{namespace="ns-a"}})', day=day)]
    return [x for x in out if x.pool == pool]


class Client:
    """A fake Prometheus: counts every request; answers every one."""

    def __init__(self, fail_labels=()):
        self.asked = []
        self.fail = set(fail_labels)

    def ask(self, x):
        self.asked.append(x)
        if x.label in self.fail:
            return Reply(question=x, captured_at=MOMENT, ok=False, http_status=500, body=None,
                         error="boom", elapsed_s=0.01)
        if x.label in ("series_count", leftout.COUNT_LABEL):
            names = sorted(leftout.counted_names(x.query))
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": n}, "value": [0, "0" if n == BYTES else "2"]}
                for n in names]}}
        elif x.kind == "range":
            body = {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"exported_namespace": "ns-a"}, "values": [[1, "1"]]}]}}
        else:
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {}, "value": [0, "1"]}]}}
        return Reply(question=x, captured_at=MOMENT, ok=True, http_status=200, body=body,
                     elapsed_s=0.01)

    def close(self):
        pass


class NoNetwork:
    def ask(self, x):
        raise AssertionError(f"a request was sent: {x.label}")

    def close(self):
        pass


def quiet(_s):
    pass


def _record_day(w, day, cluster_then, *, unavailable):
    """A day recorded and complete, with its own cluster.yaml and snapshot.json."""
    snap = w / "snapshots" / day.isoformat()
    (snap / "replies").mkdir(parents=True)
    (snap / "config-used" / "cluster").mkdir(parents=True)
    then_text = yaml.safe_dump(cluster_then, sort_keys=False)
    (snap / "config-used" / "cluster" / "cluster.yaml").write_text(then_text)
    own = [x for p in ("alpha",) for x in fake_build(day, w, snap / "config-used" / "cluster"
                                                     / "cluster.yaml", p)
           if x.label != "new-rule/value[value]"]             # the rule came later
    (snap / "questions.jsonl").write_text("".join(to_json(x) + "\n" for x in own))
    (snap / "variables.json").write_text("{}\n")
    # Recorded as the real day was, before every pool also recorded the daily
    # checks' inputs (DCGM_FI_DEV_GPU_UTIL among them).
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(rawdata, "check_metrics", dict)
        rawdata.export_day(w, day, client=Client(), pause_s=0, out=quiet)
    (snap / "replies" / "replies.jsonl").write_text("".join(
        to_json(Reply(question=x, captured_at=MOMENT, ok=True, http_status=200, body={})) + "\n"
        for x in record.day_questions(day.isoformat(), w)))
    # snapshot.json: what it holds for this test (the pool's variables, and the
    # fingerprints of every file), as `ascender snapshot` writes it.
    doc = {"schema": manifest.SCHEMA, "snap_id": day.isoformat(), "kind": "daily",
           "pools": [{"pool_id": "alpha", "namespace": "ns-a",
                      "variables": {"pool_id": "alpha", "unavailable": unavailable}}]}
    doc.update(files=manifest.fingerprints(snap), token_scan=manifest.token_scan(snap))
    (snap / manifest.FILE).write_text(json.dumps(doc, indent=1, sort_keys=True))
    return snap


@pytest.fixture
def ws(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(yaml.safe_dump(THEN, sort_keys=False))
    (w / "recording.yaml").write_text(f"start: {DAY}\n")
    helpers.write_test_facts(w, ["alpha", "beta"])
    probe = w / "snapshots" / "_probe" / "2026-11-21"
    probe.mkdir(parents=True)
    (probe / "probe.json").write_text(json.dumps({"held_from": "2026-11-10T00:00:00Z",
                                                  "oldest_day_fully_held": "2026-11-10"}))
    _record_day(w, DAY, THEN, unavailable=UNAVAILABLE)
    (w / "cluster.yaml").write_text(yaml.safe_dump(NOW, sort_keys=False))   # fixed now
    _record_day(w, FINE, NOW, unavailable={})
    old = _record_day(w, OLD, THEN, unavailable=UNAVAILABLE)
    assert old.is_dir()
    for d in (DAY, FINE):
        assert daily.day_complete(w, d, ["alpha"])
    monkeypatch.setattr(leftout, "dry_run_builder", lambda *a, **k: fake_build)
    monkeypatch.setattr(record, "client_from_workspace", lambda _ws: NoNetwork())
    monkeypatch.delenv("ASCENDER_UNATTENDED", raising=False)
    return w


def _files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*"))
            if p.is_file()}


def _labels(row):
    return sorted(x["question"].label for x in row["questions"])


# --------------------------------------------------------------------------- #
# 1. What a day left out
# --------------------------------------------------------------------------- #


def test_a_day_recorded_with_its_gpu_questions_unavailable_lists_exactly_those(ws):
    row = leftout.find(ws, DAY, "alpha", build=fake_build)
    assert row["status"] == "left_out" and row["namespace"] == "ns-a"
    # The GPU questions, and the guard a tool skipped with them; not the rule
    # added since the day (in both builds), not the vLLM question the day
    # asked in its own words.
    assert _labels(row) == sorted(["D6_dcgm_avg_util", "dcgm-available/value[value]",
                                   f"G_{BYTES}.count"])
    assert row["asked_differently"] == 1 and row["not_cluster_yaml"] == 1
    assert row["metrics"] == {
        BYTES: {"label": "namespace", "why": row["metrics"][BYTES]["why"]},
        GPU: {"label": "exported_namespace", "why": row["metrics"][GPU]["why"]}}
    # Why, from the day's stored variables when they say so.
    why = {x["question"].label: x["why"] for x in row["questions"]}
    assert why["dcgm-available/value[value]"].startswith("$DCGM_SELECTOR was not available")
    assert "holds several pools" in why["D6_dcgm_avg_util"]
    assert why[f"G_{BYTES}.count"].startswith("the day's own cluster.yaml does not ask it")
    assert "$DCGM_SELECTOR" in why[f"G_{BYTES}.count"]
    assert "$DCGM_SELECTOR" in row["metrics"][GPU]["why"]


def test_a_relative_workspace_path_is_made_whole_first(ws, monkeypatch):
    monkeypatch.chdir(ws.parent)
    row = leftout.find(Path(ws.name), DAY, "alpha", build=fake_build)
    assert row["status"] == "left_out" and len(row["questions"]) == 3


def test_a_day_with_nothing_left_out_lists_none(ws):
    row = leftout.find(ws, FINE, "alpha", build=fake_build)
    assert row["status"] == "nothing" and row["questions"] == [] and row["metrics"] == {}


def test_days_that_are_not_this_commands_are_skipped(ws):
    with pytest.raises(leftout.LeftOutRefused):
        leftout.find(ws, DAY, "nope", build=fake_build)
    assert "not recorded yet" in leftout.find(ws, date(2026, 11, 25), "alpha",
                                              build=fake_build)["how"]
    # a pool the day was not listed for is the R23 back-fill's
    cy = yaml.safe_load((ws / "cluster.yaml").read_text())
    cy["pools"].append({"id": "gamma", "namespace": "ns-g"})
    (ws / "cluster.yaml").write_text(yaml.safe_dump(cy))
    assert "record backfill" in leftout.find(ws, DAY, "gamma", build=fake_build)["how"]


# --------------------------------------------------------------------------- #
# 2. The preview sends nothing
# --------------------------------------------------------------------------- #


def test_the_preview_sends_nothing_and_counts_requests_per_day(ws, capsys):
    folder = ws / "snapshots" / DAY.isoformat()
    before = _files(folder)
    rc = cli.main(["record", "left-out", "--pool", "alpha", "--from", str(OLD), "--to", str(FINE),
                   "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 2
    rows = {r["day"]: r for r in leftout.plan(ws, ["alpha"], [OLD, DAY, FINE], build=fake_build)}
    assert rows[OLD.isoformat()]["status"] == "not_held"              # missing, never zero
    assert rows[OLD.isoformat()]["requests"] == 0
    assert rows[FINE.isoformat()]["status"] == "nothing"
    day = rows[DAY.isoformat()]
    # 3 questions + 1 series count + the chunks as on the newest day whose own
    # count holds the metrics (FINE: one GPU chunk; the bytes metric has no series)
    assert day["status"] == "to_count" and day["requests"] == 3 + 1 + 1
    assert f"chunks as on {FINE}" in day["how"]
    assert f"  {DAY}: 5 requests" in out and f"  {FINE}: 0 requests" in out
    assert "not_held" in out and "would send 5 GET requests" in out
    assert "the owner's go (A6)" in out
    assert _files(folder) == before                                    # nothing written


# --------------------------------------------------------------------------- #
# 2. --confirm is the owner's go
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("args,env,words", [
    (["--who", "Avery"], {"ASCENDER_UNATTENDED": "1"}, "REFUSED"),
    ([], {}, "say who gives the go"),
    (["--who", "ascender"], {}, "not a person"),
    (["--who", "standing-rule"], {}, "never given under the standing rule"),
])
def test_confirm_is_refused_unattended_under_the_standing_rule_and_with_no_person(
        ws, capsys, monkeypatch, args, env, words):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    before = _files(ws / "snapshots")
    rc = cli.main(["record", "left-out", "--pool", "alpha", "--from", str(DAY), "--confirm",
                   "--workspace", str(ws), *args])
    assert rc == 2 and words in capsys.readouterr().out
    assert _files(ws / "snapshots") == before
    assert not ledger.read(ledger.workspace_events(ws))


def test_the_standing_rule_never_gives_this_go(ws):
    standing_rule.turn_on(ws, who="Avery", environ={})
    rows = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    c = Client()
    with pytest.raises(leftout.LeftOutRefused):
        leftout.fetch(ws, rows, who=standing_rule.WHO, client=c, pause_s=0, out=quiet,
                      environ={})
    from ascender import unattended
    with pytest.raises(unattended.Refused):
        leftout.fetch(ws, rows, who="Avery", client=c, pause_s=0, out=quiet,
                      environ={"ASCENDER_UNATTENDED": "1"})
    assert c.asked == []
    assert not any("left" in s for s in standing_rule.STEPS)          # not on its list


# --------------------------------------------------------------------------- #
# 2-3. A confirmed run
# --------------------------------------------------------------------------- #


def test_a_confirmed_run_adds_only_what_was_left_out_and_logs_it(ws):
    folder = ws / "snapshots" / DAY.isoformat()
    before = _files(folder)
    rows = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    c = Client()
    res = leftout.fetch(ws, rows, who="Avery", client=c, pause_s=0, out=quiet,
                        max_requests=rows[0]["requests"], environ={})
    assert res["stopped"] is None and res["sent"] == len(c.asked)
    # Only the left-out questions, their count, their chunks.
    instant = sorted(x.label for x in c.asked if x.kind == "instant" and x.tool != "extra")
    assert instant == _labels(rows[0])
    counts = [x for x in c.asked if x.label == leftout.COUNT_LABEL]
    assert len(counts) == 1 and leftout.counted_names(counts[0].query) == {GPU, BYTES}
    ranges = [x for x in c.asked if x.kind == "range"]
    assert ranges and all(x.query.startswith(GPU) for x in ranges)    # BYTES has no series
    assert len(c.asked) == 3 + 1 + len(ranges)
    after = _files(folder)
    for name, data in before.items():
        if name not in ("manifest.json", manifest.FILE, "export.jsonl"):
            assert after[name] == data, name                          # the day as it was
    assert after["export.jsonl"].startswith(before["export.jsonl"])  # lines only added
    assert after["questions.jsonl"] == before["questions.jsonl"]
    assert after["replies/replies.jsonl"] == before["replies/replies.jsonl"]
    added = set(after) - set(before)
    assert {"left-out/replies.jsonl", "left-out/record.json",
            "left-out/series-count.alpha.json"} <= added            # one namespace: no ns in the name
    assert "series/DCGM_FI_DEV_GPU_UTIL/0000.json.gz" in added
    assert all(n.startswith(("left-out/", "series/DCGM_FI_DEV_GPU_UTIL/")) for n in added)
    got = [json.loads(l) for l in (folder / "left-out" / "replies.jsonl").read_text().splitlines()]
    assert sorted(r["question"]["label"] for r in got) == _labels(rows[0])
    assert all(r["ok"] for r in got)
    # The record beside the day, and the event.
    rec = json.loads((folder / "left-out" / "record.json").read_text())
    (run,) = rec["runs"]
    sha = leftout._sha((ws / "cluster.yaml").read_bytes())
    assert run["who"] == "Avery" and run["cluster_sha256"] == sha
    assert run["requests_sent"] == res["sent"] and sorted(run["metrics"]) == [GPU, BYTES]
    assert sorted(x["label"] for x in run["questions"]) == _labels(rows[0])
    assert all(x["ok"] for x in run["questions"])
    assert run["fingerprints_before"] == leftout._files_digest(
        json.loads(before[manifest.FILE])["files"])
    assert set(run["added"]) == added - {"left-out/record.json"}
    assert set(run["changed"]) == {"export.jsonl"}
    (ev,) = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == leftout.EVENT]
    assert ev["who"] == "Avery" and ev["source"] == "chat" and ev["snapshot_id"] == str(DAY)
    assert ev["detail"]["cluster_sha256"] == sha and ev["detail"]["requests_sent"] == res["sent"]
    # The day does not become due, and is still recorded for its own pools.
    assert daily.day_complete(ws, DAY, ["alpha"])
    assert record.listed_pools(ws, DAY.isoformat()) == ["alpha", "beta"]
    # Safe to run twice: everything is held, nothing is sent, nothing is written.
    again = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    assert again[0]["status"] == "held" and again[0]["requests"] == 0
    snapshot_now = _files(folder)
    c2 = Client()
    res2 = leftout.fetch(ws, again, who="Avery", client=c2, pause_s=0, out=quiet, environ={})
    assert c2.asked == [] and res2["sent"] == 0 and _files(folder) == snapshot_now
    assert len(ledger.read(ledger.workspace_events(ws))) == 1


def test_two_pools_in_one_namespace_keep_their_own_series_count(ws):
    """Each pool's count asks about its own left-out metrics; one pool's count
    must not replace the other's, or every rerun asks it again."""
    folder = ws / "snapshots" / DAY.isoformat()
    (alpha,) = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    alpha["metrics"] = {GPU: alpha["metrics"][GPU]}
    beta = dict(alpha, pool="beta", questions=[], ask=[],
                metrics={BYTES: {"label": "namespace", "why": "made up"}})
    res = leftout.fetch(ws, [alpha, beta], who="Avery", client=Client(), pause_s=0, out=quiet,
                        environ={})
    assert res["stopped"] is None
    for row, names in ((alpha, {GPU}), (beta, {BYTES})):
        unit = leftout._unit(row, folder)
        assert set(leftout._saved_count(folder, unit) or {}) == names, row["pool"]
    alpha["ask"] = []                                         # its questions were answered
    c = Client()
    leftout.fetch(ws, [alpha, beta], who="Avery", client=c, pause_s=0, out=quiet, environ={})
    assert c.asked == []                                      # safe to run twice


def test_a_count_saved_per_namespace_before_is_still_read(ws):
    """A day fetched before the count was named per pool stays held."""
    folder = ws / "snapshots" / DAY.isoformat()
    rows = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    leftout.fetch(ws, rows, who="Avery", client=Client(), pause_s=0, out=quiet, environ={})
    unit = leftout._unit(rows[0], folder)
    mine = leftout.count_file(folder, unit.namespace, unit.qualified, "alpha")
    mine.rename(leftout.count_file(folder, unit.namespace, unit.qualified))
    assert leftout._saved_count(folder, unit) == {GPU: 2, BYTES: 0}
    c = Client()
    leftout.fetch(ws, rows, who="Avery", client=c, pause_s=0, out=quiet, environ={})
    assert not [x for x in c.asked if x.label == leftout.COUNT_LABEL]


def test_the_reason_names_a_variable_only_where_its_value_stands_alone():
    gone = {"$DECODE_PODS": "no expected_pods", "$DCGM_SELECTOR": "namespace shared"}
    now = {"$DECODE_PODS": "2", "$DCGM_SELECTOR": 'exported_namespace="ns-a"'}
    x = q("rule_pack", "gpu", f'avg_over_time({GPU}{{exported_namespace="ns-a"}}[2h]) < 0.25')
    why = leftout._why(x, gone, now)
    assert "$DCGM_SELECTOR" in why and "$DECODE_PODS" not in why
    y = q("rule_pack", "pods", 'count(vllm:num_requests_running{namespace="ns-a"}) < 2')
    assert "$DECODE_PODS was not available" in leftout._why(y, gone, now)


def test_a_reason_from_variables_json_keeps_its_own_closing_parenthesis(ws):
    folder = ws / "snapshots" / DAY.isoformat()
    (folder / manifest.FILE).unlink()                           # the variables.json fallback
    why = "pool alpha does not say how many decode pods it expects (no expected_pods)"
    (folder / "variables.json").write_text(json.dumps(
        {"rule_pack.alpha.$DECODE_PODS": f"(not available: {why})"}))
    assert leftout.day_unavailable(folder, "alpha") == {"$DECODE_PODS": why}


def test_it_never_sends_more_than_the_cap_and_a_rerun_picks_up(ws):
    rows = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    c = Client()
    res = leftout.fetch(ws, rows, who="Avery", client=c, pause_s=0, out=quiet, max_requests=2,
                        environ={})
    assert len(c.asked) == 2 and "cap" in res["stopped"]
    left = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)[0]
    assert left["status"] == "to_count" and len(left["ask"]) == 1    # two saved, one to go
    res = leftout.fetch(ws, [left], who="Avery", client=Client(), pause_s=0, out=quiet,
                        environ={})
    assert res["stopped"] is None
    assert leftout.plan(ws, ["alpha"], [DAY], build=fake_build)[0]["status"] == "held"
    rec = json.loads((ws / "snapshots" / str(DAY) / "left-out" / "record.json").read_text())
    assert len(rec["runs"]) == 2
    assert manifest.verify(ws / "snapshots" / str(DAY)) == []


def test_a_failed_reply_is_kept_and_asked_again(ws):
    rows = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    res = leftout.fetch(ws, rows, who="Avery", client=Client(fail_labels={"D6_dcgm_avg_util"}),
                        pause_s=0, out=quiet, environ={})
    assert res["rows"][0]["failed"] == 1
    folder = ws / "snapshots" / str(DAY)
    errs = (folder / "left-out" / "errors.jsonl").read_text()
    assert "D6_dcgm_avg_util" in errs
    left = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)[0]
    assert [x.label for x in left["ask"]] == ["D6_dcgm_avg_util"] and left["requests"] == 1


def test_a_day_changed_by_hand_is_refused_so_the_back_fill_never_blesses_it(ws):
    folder = ws / "snapshots" / str(DAY)
    (folder / "variables.json").write_text('{"edited": "by hand"}\n')
    (row,) = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    assert row["status"] == "skipped" and "no longer match snapshot.json" in row["how"]
    assert row["requests"] == 0


# --------------------------------------------------------------------------- #
# 2b. The slow-down rules stop the run, as the export's do
# --------------------------------------------------------------------------- #


class Answering(Client):
    """A fake Prometheus whose every reply is `ok`, `status` and `elapsed_s`."""

    def __init__(self, *, ok=True, status=200, elapsed_s=0.01):
        super().__init__()
        self.reply = dict(ok=ok, http_status=status, elapsed_s=elapsed_s)

    def ask(self, x):
        self.asked.append(x)
        body = {"status": "success", "data": {"resultType": "vector", "result": []}}
        return Reply(question=x, captured_at=MOMENT, body=body if self.reply["ok"] else None,
                     error=None if self.reply["ok"] else "turned down", **self.reply)


def test_a_token_turned_down_stops_the_whole_run_after_one_request(ws):
    (row,) = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    later = dict(row)                       # a second row the run reaches after the stop
    c = Answering(ok=False, status=401)
    res = leftout.fetch(ws, [row, later], who="Avery", client=c, pause_s=0, out=quiet,
                        environ={})
    assert len(c.asked) == 1 and res["sent"] == 1
    assert res["stopped"] == "the server turned the token down (HTTP 401)"
    first, second = res["rows"]
    assert first["result"] == f"stopped: {res['stopped']}"
    assert first["failed"] == 1 and first["ok"] == 0        # the count survives the stop
    assert second["result"] == f"not asked: the run stopped ({res['stopped']})"
    assert "sent" not in second
    folder = ws / "snapshots" / str(DAY)
    assert "turned down" in (folder / "left-out" / "errors.jsonl").read_text()
    (ev,) = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == leftout.EVENT]
    assert ev["detail"]["stopped"] == first["result"] and ev["detail"]["requests_sent"] == 1
    assert ev["detail"]["failed"] == 1 and ev["detail"]["ok"] == 0
    assert leftout.plan(ws, ["alpha"], [DAY], build=fake_build)[0]["ask"] == row["ask"]


def test_a_slow_request_stops_the_whole_run(ws):
    (row,) = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    slow = rawdata.SLOW_REQUEST_S + 1
    c = Answering(elapsed_s=slow)
    res = leftout.fetch(ws, [row, dict(row)], who="Avery", client=c, pause_s=0, out=quiet,
                        environ={})
    assert len(c.asked) == 1
    assert res["stopped"] == f"a request took {slow}s (limit {rawdata.SLOW_REQUEST_S}s)"
    assert res["rows"][1]["result"].startswith("not asked: the run stopped")
    # The slow reply was ok, so it is kept and not asked again.
    left = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)[0]
    assert len(left["ask"]) == len(row["ask"]) - 1


def test_the_error_budget_spent_stops_this_pool_but_not_the_run(ws):
    (row,) = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    assert len(row["ask"]) == rawdata.MAX_ERRORS
    c = Answering(ok=False, status=500)
    res = leftout.fetch(ws, [row], who="Avery", client=c, pause_s=0, out=quiet, environ={})
    # Every question failed: the raw series count and chunks are never asked.
    assert len(c.asked) == rawdata.MAX_ERRORS
    assert all(x.kind == "instant" and x.label != leftout.COUNT_LABEL for x in c.asked)
    assert res["stopped"] is None
    (got,) = res["rows"]
    assert got["result"] == (f"stopped for this pool: {rawdata.MAX_ERRORS} failed requests; "
                             "last: turned down")
    assert got["failed"] == rawdata.MAX_ERRORS and got["ok"] == 0
    errs = (ws / "snapshots" / str(DAY) / "left-out" / "errors.jsonl").read_text()
    assert len(errs.splitlines()) == rawdata.MAX_ERRORS
    (ev,) = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == leftout.EVENT]
    assert ev["detail"]["failed"] == rawdata.MAX_ERRORS


class CountRefused(Client):
    """Answers like Client, but the raw part's series count gets HTTP 500."""

    def ask(self, x):
        if x.label == leftout.COUNT_LABEL:
            self.asked.append(x)
            return Reply(question=x, captured_at=MOMENT, ok=False, http_status=500,
                         error="HTTP 500", elapsed_s=0.01)
        return super().ask(x)


def test_a_failed_series_count_is_counted_as_a_failed_request(ws):
    (row,) = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    assert row["metrics"]
    c = CountRefused()
    res = leftout.fetch(ws, [row], who="Avery", client=c, pause_s=0, out=quiet, environ={})
    (got,) = res["rows"]
    assert res["stopped"] is None
    assert got["result"].startswith("stopped for this pool: series count failed")
    assert got["failed"] == 1


@pytest.mark.parametrize("client", [lambda: Answering(ok=False, status=500), CountRefused])
def test_confirm_exits_1_when_a_stop_ends_the_pool(no_pause_floor, ws, capsys, monkeypatch, client):
    c = client()
    monkeypatch.setattr(record, "client_from_workspace", lambda _ws: c)
    rc = cli.main(["record", "left-out", "--pool", "alpha", "--from", str(DAY), "--confirm",
                   "--who", "Avery", "--workspace", str(ws), "--pause", "0"])
    out = capsys.readouterr().out
    assert rc == 1 and "stopped for this pool" in out


def test_files_changed_after_the_preview_are_checked_again_before_any_request(ws):
    (row,) = leftout.plan(ws, ["alpha"], [DAY], build=fake_build)
    assert row["status"] in ("to_fetch", "to_count")
    folder = ws / "snapshots" / str(DAY)
    before = _files(folder)
    (folder / "variables.json").write_text('{"edited": "by hand"}\n')
    res = leftout.fetch(ws, [row], who="Avery", client=NoNetwork(), pause_s=0, out=quiet,
                        environ={})
    assert res["sent"] == 0 and res["stopped"] is None
    (got,) = res["rows"]
    assert got["result"].startswith("skipped: the day's files no longer match snapshot.json")
    assert "variables.json" in got["result"]
    after = _files(folder)
    assert set(after) == set(before) and not (folder / "left-out").exists()
    assert not [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == leftout.EVENT]


# --------------------------------------------------------------------------- #
# 3. `ascender snapshot check` after a back-fill
# --------------------------------------------------------------------------- #


def test_snapshot_check_passes_after_a_back_fill_and_still_catches_a_real_change(
        ws, capsys, monkeypatch):
    from ascender.snapshot import verdict as vd
    monkeypatch.setattr(vd, "reproduce", lambda *a, **k: [])    # the verdict rerun: see below
    folder = ws / "snapshots" / str(DAY)
    leftout.fetch(ws, leftout.plan(ws, ["alpha"], [DAY], build=fake_build), who="Avery",
                  client=Client(), pause_s=0, out=quiet, environ={})
    assert manifest.verify(folder) == []
    notes, problems = leftout.check(folder)
    assert problems == [] and "by Avery for pool alpha: 3 question(s)" in notes[0]
    assert cli.main(["snapshot", "check", "--workspace", str(ws), "--day", str(DAY)]) == 0
    out = capsys.readouterr().out
    assert "left out, fetched later" in out and "every file matches" in out
    # The verdict reruns from replies/*.jsonl: the added replies are not there,
    # so a rerun of the day's verdict sees the same replies as before.
    client = core_replies.SnapshotClient.from_snapshot(folder)
    rec = json.loads((folder / "left-out" / "record.json").read_text())
    for x in rec["runs"][0]["questions"]:
        text = next(r.question.query for r in record._read_replies(
            folder / "left-out" / "replies.jsonl") if r.question.key() == x["key"])
        assert client.find(core_replies.Question(tool=x["tool"], label=x["label"], query=text,
                                                 time=MOMENT)) is None
    # A real change to an added file is caught...
    chunk = folder / "series" / "DCGM_FI_DEV_GPU_UTIL" / "0000.json.gz"
    chunk.write_bytes(gzip.compress(b'{"data": {"result": []}}', mtime=0))
    assert cli.main(["snapshot", "check", "--workspace", str(ws), "--day", str(DAY)]) == 1
    assert "changed: series/DCGM_FI_DEV_GPU_UTIL/0000.json.gz" in capsys.readouterr().out
    # ...even when snapshot.json is re-fingerprinted by hand: the back-fill's
    # own record still says what it added.
    manifest.refresh_files(folder)
    assert manifest.verify(folder) == []
    _notes, problems = leftout.check(folder)
    assert problems == ["left-out: series/DCGM_FI_DEV_GPU_UTIL/0000.json.gz no longer "
                        "matches its back-fill record"]
    # ...and so is a change to a file the day held before.
    (folder / "questions.jsonl").write_text("")
    assert "changed: questions.jsonl" in manifest.verify(folder)


# --------------------------------------------------------------------------- #
# End to end: the daily run's own build (the real dry runs), made-up cluster
# --------------------------------------------------------------------------- #


def test_the_real_build_lists_the_gpu_questions_a_shared_namespace_left_out(tmp_path,
                                                                            monkeypatch):
    """alpha and beta shared a namespace on the made-up day, so alpha's GPU
    questions could not be scoped. cluster.yaml is fixed the way the real
    pool's was: beta's InferencePool is declared as alpha's second one."""
    import copy

    import made_up_cluster as mu
    from ascender.recorder import lists
    ws = tmp_path / "ws"
    mu.write_workspace(ws)
    mu.write_snapshot(ws, [])
    day = date.fromisoformat(mu.DAY)
    lists.write_snapshot(day, ws, lists.DEFAULT_DETECTORS)        # the day's list, as recorded
    folder = ws / "snapshots" / mu.DAY
    day_list = record.read_questions(folder / "questions.jsonl")
    assert not any("DCGM_" in x.query for x in day_list if x.pool == "alpha")
    now = copy.deepcopy(mu.CLUSTER)
    now["pools"] = [p for p in now["pools"] if p["id"] != "beta"]
    now["pools"][0]["inference_pool"] = ["alpha-pool", "beta-pool"]
    for e in now["epps"]:
        if e["pool"] == "beta":
            e["pool"] = "alpha"
    (ws / "cluster.yaml").write_text(yaml.safe_dump(now, sort_keys=False))
    # The made-up day holds the traffic replies only; it counts as complete here.
    monkeypatch.setattr(daily, "day_complete", lambda *a, **k: True)

    row = leftout.find(ws, day, "alpha")
    assert row["status"] == "left_out"
    today = leftout.dry_run_builder()(day, ws, None, "alpha")
    gpu_today = sorted(x.label for x in today if "DCGM_" in x.query)
    assert gpu_today
    why = {x["question"].label: x["why"] for x in row["questions"]}
    for lab in gpu_today:                       # every GPU question, with the day's reason
        assert why[lab].startswith("$DCGM_SELECTOR was not available that day"), lab
        assert "holds several pools" in why[lab]
    for x in row["questions"]:                  # the rest: guards the tools skipped with them
        if "DCGM_" not in x["question"].query:
            assert x["why"].startswith("the day's own cluster.yaml does not ask it")
            assert x["question"].tool == "headroom"
    texts = {lists.normalize(x.query) for x in day_list}
    assert not any(lists.normalize(x["question"].query) in texts for x in row["questions"])
    assert row["metrics"][GPU]["label"] == "exported_namespace"
    assert row["asked_differently"] > 0         # re-scoped today; asked that day already
    assert leftout.find(ws, day, "gamma")["status"] == "nothing"    # its own namespace
