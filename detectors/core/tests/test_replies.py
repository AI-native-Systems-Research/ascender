import json
import threading

import pytest

from detectors.core import replies
from detectors.core.replies import Question, Reply, ReplyNotRecorded, SnapshotClient
from detectors.core.tests.helpers import MOMENT, vector

SECRET = "sha256~ReplyTestTokenAbCdEfGhIjKlMnOp0123"


def q(query="sum(up)", label="l", tool="rule_pack", time=MOMENT, pool="alpha", **kw):
    return Question(tool=tool, label=label, query=query, kind=kw.pop("kind", "instant"), time=time,
                    pool=pool, **kw)


def ok(question, body=None, at="2026-11-20T10:00:00Z"):
    return Reply(question=question, captured_at=at, ok=True, http_status=200,
                 body=body or vector([({"pod": "p1"}, 1)]), error=None, elapsed_s=0.1)


def failed(question, error="HTTP 503: busy", at="2026-11-20T10:00:01Z"):
    return Reply(question=question, captured_at=at, ok=False, http_status=503, body=None,
                 error=error, elapsed_s=0.2)


# --- the record format ----------------------------------------------------------

def test_record_line_is_the_recorder_format():
    line = replies.record_line(ok(q()))
    d = json.loads(line)
    assert list(d) == sorted(d) and ": " not in line and ", " not in line.split('"query"')[0]
    assert set(d) == set(replies.REPLY_FIELDS)
    assert list(d["question"]) == sorted(replies.QUESTION_FIELDS)


def test_same_bytes_as_the_ascender_recorder():
    model = pytest.importorskip("ascender.recorder.model")
    RQ, RR, to_json = model.Question, model.Reply, model.to_json
    rq = RQ(tool="extra", label="traffic_check.request_total", query="sum(x)", kind="instant",
            time=MOMENT, pool="_cluster")
    rr = RR(question=rq, captured_at="2026-11-20T10:12:01Z", ok=True, http_status=200,
            body=vector([]), error=None, elapsed_s=0.4)
    cq = Question(**{k: getattr(rq, k) for k in replies.QUESTION_FIELDS})
    cr = Reply(question=cq, captured_at=rr.captured_at, ok=True, http_status=200, body=rr.body,
               error=None, elapsed_s=0.4)
    assert replies.record_line(cr) == to_json(rr)
    assert cq.key() == rq.key()


def test_round_trip_and_failure_not_written():
    r = failed(q())
    r.failure = replies.Failure(kind="http", detail="x")
    d = json.loads(replies.record_line(r))
    assert "failure" not in d
    back = Reply.from_record(d)
    assert back == Reply(question=r.question, captured_at=r.captured_at, ok=False, http_status=503,
                         body=None, error="HTTP 503: busy", elapsed_s=0.2)


def test_failed_reply_always_has_error_text():
    r = Reply(question=q(), captured_at="t", ok=False)
    assert json.loads(replies.record_line(r))["error"] == "query failed (no detail)"


def test_unsaveable_body_becomes_a_loud_failure():
    r = ok(q(), body={"status": "success", "data": {"value": float("nan")}})
    d = json.loads(replies.record_line(r))
    assert d["ok"] is False and d["body"] is None and "could not be saved" in d["error"]


def test_secrets_scrubbed_everywhere():
    r = ok(q(query=f"up{{x=\"{SECRET}\"}}"), body={"status": "success", SECRET: [SECRET]})
    line = replies.record_line(r, secrets=[SECRET])
    assert SECRET not in line and "***" in line


def test_unknown_fields_are_refused():
    with pytest.raises(ValueError):
        Reply.from_record({"question": q().to_dict(), "ok": True, "surprise": 1})
    with pytest.raises(ValueError):
        Question.from_dict({**q().to_dict(), "extra": 1})


def test_reply_result_helper():
    assert ok(q()).result() == [{"metric": {"pod": "p1"}, "value": [1794959999, "1"]}]
    assert failed(q()).result() == []


def test_vector_rows_missing_is_none_and_nan_is_none():
    assert replies.vector_rows(failed(q())) is None
    assert replies.vector_rows({"status": "error"}) is None
    assert replies.vector_rows({"status": "success", "data": {"resultType": "matrix", "result": []}}) is None
    rows = replies.vector_rows(vector([({"a": "1"}, "NaN"), ({"a": "2"}, 3)]))
    assert rows == [({"a": "1"}, None), ({"a": "2"}, 3.0)]
    assert replies.vector_rows(vector([])) == []


# --- the writer ------------------------------------------------------------------

def test_writer_is_safe_to_run_twice(tmp_path):
    path = tmp_path / "replies" / "replies.jsonl"
    for _ in range(2):
        with replies.ReplyWriter(path) as w:
            w.write(ok(q(label="a")))
            w.write(ok(q(label="b")))
    lines = path.read_text().splitlines()
    assert [json.loads(x)["question"]["label"] for x in lines] == ["a", "b"]


def test_writer_newest_wins_but_failure_never_replaces_ok(tmp_path):
    path, errs = tmp_path / "r.jsonl", tmp_path / "e.jsonl"
    w = replies.ReplyWriter(path, errors_path=errs)
    w.write(failed(q(label="a")))
    w.write(ok(q(label="a")))           # success replaces the failure
    w.write(failed(q(label="a")))       # failure does not replace the success
    w.close()
    saved = replies.read_replies(path)
    assert len(saved) == 1 and saved[0].ok
    assert len(replies.read_replies(errs)) == 2 and w.kept_ok == 1


def test_writer_keep_ok_false_takes_newest(tmp_path):
    w = replies.ReplyWriter(tmp_path / "r.jsonl", keep_ok=False)
    w.write(ok(q()))
    w.write(failed(q()))
    w.close()
    assert not replies.read_replies(tmp_path / "r.jsonl")[0].ok


def test_writer_writes_atomically(tmp_path):
    path = tmp_path / "r.jsonl"
    w = replies.ReplyWriter(path, flush_every=2)
    w.write(ok(q(label="a")))
    assert not path.exists()            # nothing half-written in between
    w.write(ok(q(label="b")))
    assert len(path.read_text().splitlines()) == 2
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_writer_that_wrote_nothing_leaves_no_file(tmp_path):
    replies.ReplyWriter(tmp_path / "r.jsonl", errors_path=tmp_path / "e.jsonl").close()
    assert list(tmp_path.iterdir()) == []


def test_writer_thread_safe(tmp_path):
    w = replies.ReplyWriter(tmp_path / "r.jsonl", flush_every=10)
    threads = [threading.Thread(target=lambda n=n: [w.write(ok(q(label=f"{n}-{i}"))) for i in range(25)])
               for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    w.close()
    assert len(replies.read_replies(tmp_path / "r.jsonl")) == 100


def test_writer_scrubs(tmp_path):
    w = replies.ReplyWriter(tmp_path / "r.jsonl", secrets=SECRET)
    w.write(failed(q(), error=f"echo {SECRET}"))
    w.close()
    assert SECRET not in (tmp_path / "r.jsonl").read_text()


def test_read_replies_refuses_a_bad_line(tmp_path):
    p = tmp_path / "r.jsonl"
    p.write_text(replies.record_line(ok(q())) + "\n{not json\n")
    with pytest.raises(ValueError, match="line 2"):
        replies.read_replies(p)
    assert replies.read_replies(tmp_path / "missing.jsonl") == []


# --- query normalisation ----------------------------------------------------------

def test_normalize_and_strip():
    assert replies.normalize_query("  sum (\n  up )  ") == "sum ( up )"
    assert replies.strip_query('sum by (pod) (up{a="x y"})') == 'sumby(pod)(up{a="x y"})'
    assert replies.strip_query("a{b='c d'}") == "a{b='c d'}"
    assert replies.strip_query('a{b="c\\" d"}') == 'a{b="c\\" d"}'


# --- SnapshotClient ---------------------------------------------------------------

def snap(*items, **kw):
    return SnapshotClient(list(items), **kw)


def test_snapshot_finds_by_text_ignoring_spacing_and_by_moment():
    stored = ok(q(query="sum by (pod) (\n  rate(x[5m])\n)"))
    c = snap(stored)
    assert c.query("sum by (pod) (rate(x[5m]))", at=MOMENT) is stored
    assert c.query("sum by(pod)(rate(x[5m]))", at=1794959999) is stored      # looser key, unique
    assert c.query("sum by (pod) (rate(x[5m]))", at="2026-11-18T01:59:59+02:00") is stored
    assert c.request_count == 0


def test_snapshot_missing_is_loud():
    c = snap(ok(q()))
    with pytest.raises(ReplyNotRecorded) as exc:
        c.query("sum(up)", at="2026-11-16T23:59:59Z")       # other moment
    assert "reply not recorded" in str(exc.value)
    with pytest.raises(ReplyNotRecorded):
        c.query("sum(down)", at=MOMENT)
    assert len(c.missing) == 2 and c.asked == 2


def test_not_recorded_is_not_an_empty_result():
    assert not issubclass(ReplyNotRecorded, (ValueError, TypeError))
    assert issubclass(ReplyNotRecorded, LookupError)


def test_snapshot_default_moment():
    stored = ok(q())
    assert snap(stored, default_at=MOMENT).query("sum(up)") is stored
    with pytest.raises(ReplyNotRecorded, match="no moment"):
        snap(stored).query("sum(up)")


def test_snapshot_prefers_ok_then_latest():
    a, b, c_ = failed(q()), ok(q(), at="t1"), ok(q(), at="t2")
    assert snap(a, b).query("sum(up)", at=MOMENT) is b
    assert snap(b, a).query("sum(up)", at=MOMENT) is b
    assert snap(b, c_).query("sum(up)", at=MOMENT) is c_


def test_snapshot_returns_a_saved_failure_as_a_failure():
    stored = failed(q())
    r = snap(stored).query("sum(up)", at=MOMENT)
    assert r is stored and not r.ok


def test_snapshot_label_and_tool_do_not_matter_unless_filtered():
    stored = ok(q(tool="extra", pool="_cluster", label="traffic_check.request_total"))
    assert snap(stored).query("sum(up)", at=MOMENT, label="other") is stored
    with pytest.raises(ReplyNotRecorded):
        snap(stored, tool="rule_pack").query("sum(up)", at=MOMENT)
    with pytest.raises(ReplyNotRecorded):
        snap(stored, pool="alpha").query("sum(up)", at=MOMENT)


def test_snapshot_range_questions():
    rq = q(kind="range", time=None, start="2026-11-17T00:00:00Z", end=MOMENT, step="300s")
    stored = ok(rq)
    c = snap(stored)
    assert c.query_range("sum(up)", start=1794873600, end=MOMENT, step="5m") is stored
    assert c.query_range("sum(up)", start="2026-11-17T00:00:00Z", end=MOMENT, step=300) is stored
    with pytest.raises(ReplyNotRecorded):
        c.query_range("sum(up)", start="2026-11-17T00:00:00Z", end=MOMENT, step="60s")


def test_snapshot_buildinfo():
    bi = Reply(question=Question(tool="extra", label=replies.BUILDINFO_LABEL, query=""),
               captured_at="t", ok=True, http_status=200,
               body={"status": "success", "data": {"version": "2.99"}})
    assert snap(bi).buildinfo() is bi
    with pytest.raises(ReplyNotRecorded):
        snap(ok(q())).buildinfo()


def test_snapshot_from_folder(tmp_path):
    folder = tmp_path / "2026-11-17"
    replies.write_replies(folder / "replies" / "replies.jsonl", [ok(q())])
    replies.write_replies(folder / "replies" / "errors.jsonl", [failed(q(query="never"))])
    (folder / "manifest.json").write_text(json.dumps({"moment": MOMENT}))
    c = SnapshotClient.from_snapshot(folder)
    assert c.default_at == MOMENT and c.query("sum(up)").ok
    with pytest.raises(ReplyNotRecorded):
        c.query("never")          # errors.jsonl is not a source of answers
    with pytest.raises(FileNotFoundError):
        SnapshotClient.from_snapshot(tmp_path / "nope")


def test_snapshot_ask_with_a_question():
    stored = ok(q())
    assert snap(stored).ask(q(label="anything", tool="peer_group")) is stored
    with pytest.raises(ValueError):
        snap(stored).ask(Question(tool="t", label="l", query="x", kind="weird", time=MOMENT))


# --- FixtureClient ----------------------------------------------------------------

def test_fixture_client_dir_format(tmp_path):
    (tmp_path / "queries.json").write_text(json.dumps({"sum(up)": vector([({}, 1)])}))
    (tmp_path / "one.json").write_text(json.dumps({"query": "count(up)\n", "response": vector([])}))
    c = replies.FixtureClient.from_dir(tmp_path)
    assert c.query("sum( up )".replace("( ", "(").replace(" )", ")")).ok
    assert c.query("count(up)", at=MOMENT).ok
    assert c.query("count( up )").ok                         # looser key
    with pytest.raises(ReplyNotRecorded, match="no fixture"):
        c.query("max(up)")
    assert c.buildinfo().body["data"]["version"] == "fixture"


def test_fixture_client_error_body_is_failed_reply():
    c = replies.FixtureClient({"up": {"status": "error", "error": "bad"}})
    r = c.query("up")
    assert not r.ok and r.failure.kind == "prom_error"
