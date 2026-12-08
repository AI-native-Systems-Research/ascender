"""Phase 1 step 10: one fixed moment, run kinds, the output header, and
running from a recorded snapshot with no network and no token.

The snapshot here is made up: the fixture cluster's canned replies, written
in the shared reply format (detectors/core replies.py) for one moment.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest
from .conftest import CLUSTER_PATH, CONFIG_PATH, RULES_DIR, TEST_SCOPE, run_rules

core_replies = run_rules.core_replies
core_timing = run_rules.core_timing

MOMENT = "2026-11-12T23:59:59Z"
DAY = "2026-11-12"


def write_snapshot(folder: Path, fixtures_dir: Path, *, moment: str = MOMENT,
                   drop: tuple[str, ...] = (), respace: bool = False) -> Path:
    """A snapshot folder: replies/replies.jsonl (one reply per fixture
    question, at `moment`), an empty errors.jsonl, and manifest.json."""
    canned = json.loads((fixtures_dir / "queries.json").read_text(encoding="utf-8"))
    replies = [core_replies.Reply(
        question=core_replies.Question(tool="extra", label="_buildinfo", query=""),
        captured_at="2026-11-20T10:00:00Z", ok=True, http_status=200,
        body={"status": "success", "data": {"version": "snap-2.0"}})]
    for query, body in canned.items():
        if any(d in query for d in drop):
            continue
        # Different spacing and line breaks, same question.
        text = "\n  " + query.replace(" ", "   ").replace(",", ",\n ") if respace else query
        replies.append(core_replies.Reply(
            question=core_replies.Question(tool="rule_pack", label="x", query=text,
                                           time=moment, pool=TEST_SCOPE.pool_id),
            captured_at="2026-11-20T10:00:00Z", ok=True, http_status=200, body=body))
    (folder / "replies").mkdir(parents=True)
    core_replies.write_replies(folder / "replies" / "replies.jsonl", replies)
    (folder / "replies" / "errors.jsonl").write_text("", encoding="utf-8")
    (folder / "manifest.json").write_text(
        json.dumps({"moment": moment, "snap_id": folder.name, "cluster_id": TEST_SCOPE.cluster_id}),
        encoding="utf-8")
    return folder


@pytest.fixture
def no_network(monkeypatch):
    """Any attempt to open a connection fails the test."""
    import requests

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"a network call was attempted: {args!r} {kwargs!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(requests.Session, "send", refuse)
    for name in ("PROM_URL", "PROM_TOKEN", "PROM_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)


def _run(*args: str) -> int:
    return run_rules.main(["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
                           "--cluster", str(CLUSTER_PATH), *args])


def _verdicts(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return doc["verdicts"]


def test_a_snapshot_run_needs_no_network_and_no_token(tmp_path, fixtures_dir, no_network, capsys):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    out = tmp_path / "out"
    code = _run("--from-snapshot", str(snap), "--out", str(out), "--no-state")
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_DEGRADED, err  # the fixture cluster has absent rules
    doc = json.loads((out / DAY / "verdicts.json").read_text(encoding="utf-8"))
    head = doc["header"]
    assert head["schema"] == "detector-header/1"
    assert head["cluster_id"] == TEST_SCOPE.cluster_id and head["pool_id"] == TEST_SCOPE.pool_id
    assert head["moment"] == MOMENT and head["data_day"] == DAY
    assert head["run_kind"] == "snapshot" and head["counts_for_history"] is True
    assert head["snapshot_id"] == DAY and head["tool"] == "rule_pack"
    assert head["versions"] == {"core": "1.0.0", "tool": run_rules.SCRIPT_VERSION}
    assert head["traffic"]["status"] == "ok"
    assert doc["run"]["prom_url"] == f"snapshot://{snap}"
    assert doc["run"]["prom_build"] == "snap-2.0"
    assert doc["run"]["evaluated_at"] == MOMENT


def test_a_snapshot_run_gives_the_fixture_runs_verdicts(tmp_path, fixtures_dir, no_network,
                                                        clean_env):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    _run("--from-snapshot", str(snap), "--out", str(tmp_path / "a.json"), "--no-state")
    _run("--fixtures", str(fixtures_dir), "--at", MOMENT, "--out", str(tmp_path / "b.json"),
         "--no-state")
    a = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))
    b = json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))
    assert _verdicts(a) == _verdicts(b)
    assert a["counts"] == b["counts"]


def test_saved_replies_are_found_whatever_the_spacing(tmp_path, fixtures_dir, no_network):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir, respace=True)
    out = tmp_path / "v.json"
    _run("--from-snapshot", str(snap), "--out", str(out), "--no-state")
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert all(v["verdict"] != "error" for v in doc["verdicts"]), [
        v["id"] for v in doc["verdicts"] if v["verdict"] == "error"]


def test_the_moment_must_match_the_saved_one(tmp_path, fixtures_dir, no_network):
    """Saved replies answer only for the moment they were recorded for."""
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    out = tmp_path / "v.json"
    _run("--from-snapshot", str(snap), "--at", "2026-11-11T23:59:59Z", "--out", str(out),
         "--no-state")
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["header"]["moment"] == "2026-11-11T23:59:59Z"
    assert doc["header"]["traffic"]["status"] == "unknown"  # not recorded, never zero
    assert all(v["value"] is None for v in doc["verdicts"])


@pytest.mark.parametrize(
    "args, message",
    [
        (["--run-kind", "snapshot"], "needs --from-snapshot"),
        (["--from-snapshot", "{snap}", "--run-kind", "live"], "a live run reads Prometheus"),
        (["--from-snapshot", "{snap}", "--fixtures", "{fx}"], "cannot be used together"),
        (["--from-snapshot", "{empty}"], "no replies/ folder"),
        (["--from-snapshot", "{snap}", "--at", "not a time"], "--at"),
    ],
)
def test_run_kind_and_snapshot_mistakes_are_config_errors(tmp_path, fixtures_dir, no_network,
                                                          capsys, args, message):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    (tmp_path / "empty").mkdir()
    fill = {"snap": str(snap), "fx": str(fixtures_dir), "empty": str(tmp_path / "empty")}
    code = _run(*[a.format(**fill) for a in args], "--no-state")
    assert code == run_rules.EXIT_CONFIG
    assert message in capsys.readouterr().err


def test_a_whatif_run_is_marked_and_not_for_history(tmp_path, fixtures_dir, no_network):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    out = tmp_path / "v.json"
    _run("--from-snapshot", str(snap), "--run-kind", "whatif", "--out", str(out), "--no-state")
    head = json.loads(out.read_text(encoding="utf-8"))["header"]
    assert head["run_kind"] == "whatif" and head["counts_for_history"] is False


def test_every_run_asks_about_one_fixed_moment(tmp_path, clean_env, fixtures_dir):
    """Without --at the moment is 23:59:59Z of the last complete UTC day,
    and every question and reply record names it."""
    rec = tmp_path / "replies.jsonl"
    out = tmp_path / "out"
    _run("--fixtures", str(fixtures_dir), "--out", str(out), "--no-state",
         "--record-replies", str(rec))
    want = core_timing.fixed_moment()
    doc = json.loads((out / want.day / "verdicts.json").read_text(encoding="utf-8"))
    assert doc["run"]["evaluated_at"] == want.iso == doc["header"]["moment"]
    assert doc["header"]["run_kind"] == "live"
    times = {json.loads(l)["question"]["time"] for l in rec.read_text().splitlines() if l}
    assert times == {want.iso}


def test_live_questions_carry_the_moment(tmp_path, clean_env, prom_url_env, monkeypatch):
    """A live run sends time=<moment> with every question, --at or not."""
    from . import cluster_fixture
    from .conftest import FakeProm

    sent: list[dict[str, Any]] = []

    class Session:
        headers: dict[str, str] = {}

        def get(self, url, params=None, **kwargs):
            sent.append(dict(params or {}))
            prom = FakeProm(cluster_fixture.responses())

            class R:
                status_code = 200
                text = "{}"

                @staticmethod
                def json():
                    if url.endswith("buildinfo"):
                        return {"status": "success", "data": {"version": "x"}}
                    for fragment, body in prom._responses:
                        from .conftest import _norm
                        if fragment in _norm(params["query"]):
                            return body
                    return {"status": "success", "data": {"resultType": "vector", "result": []}}

                @staticmethod
                def raise_for_status():
                    return None

            return R()

        def close(self):
            return None

    import requests

    monkeypatch.setattr(requests, "Session", Session)
    _run("--out", str(tmp_path / "v.json"), "--no-state", "--at", "1794959999")
    queries = [p for p in sent if "query" in p]
    assert queries and {p["time"] for p in queries} == {"2026-11-17T23:59:59Z"}


def test_out_is_a_folder_named_by_the_data_day(tmp_path, fixtures_dir, no_network):
    """The --out layout all three detectors keep (core.timing.output_dir):
    DIR/<data day>/, whatever the moment of that day."""
    snap = write_snapshot(tmp_path / "snap", fixtures_dir, moment="2026-11-12T08:00:00Z")
    _run("--from-snapshot", str(snap), "--out", str(tmp_path / "out"), "--no-state")
    assert (tmp_path / "out" / "2026-11-12" / "verdicts.json").is_file()


def test_a_whatif_needs_a_snapshot(tmp_path, fixtures_dir, no_network, capsys):
    code = run_rules.main(["run", "--cluster", str(CLUSTER_PATH), "--run-kind", "whatif",
                           "--out", str(tmp_path / "out"), "--no-state",
                           "--at", "2026-11-12T23:59:59Z"])
    assert code == run_rules.EXIT_CONFIG
    assert "needs --from-snapshot" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_the_history_record_names_cluster_pool_and_run_kind(tmp_path, fixtures_dir, no_network):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    state = tmp_path / "state"
    _run("--from-snapshot", str(snap), "--out", str(tmp_path / "v.json"), "--state", str(state))
    line = json.loads((state / "history" / "runs.jsonl").read_text().splitlines()[-1])
    assert line["cluster_id"] == TEST_SCOPE.cluster_id and line["pool_id"] == TEST_SCOPE.pool_id
    assert line["run_kind"] == "snapshot" and line["source"] == "snapshot"
    assert line["window_id"] == "W24-20261112"
