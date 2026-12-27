"""`ascender report`: the nine metrics from the event logs, on a made-up
workspace. A metric with no recorded data says "not recorded yet", never 0.
The report writes nothing."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

import phase3_fakes as fk
from ascender import ledger, report, unattended
from ascender.cases import edit, store
from ascender.cli import main as cli_main

OWNER = dict(who="the owner", source="chat")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _tree(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()}


def _case(ws, label, *, pool="oak", fps=("a",)):
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=q.new_id(pool, "2026-11-21", label), cluster_id="madeup",
                       pool_id=pool, namespace=fk.NS[pool], title=f"made-up {label}",
                       cause_label=label, baseline={"snapshot_id": "2026-11-21"},
                       goal={"goal_id": None}, opened_by="the agent", opened_from="signals",
                       at="2026-11-21T00:00:00Z")
    for fp in fps:
        store.add_signal(c, {"fingerprint": f"sig-{label}-{fp}", "snapshot_id": "2026-11-21",
                             "key": {"source": "rule_pack", "rule": fp, "pool": pool,
                                     "cluster": "madeup"}, "level": "warn"})
    q.save(c)
    q.add_events(c["case_id"], [ledger.make(
        "opened", who="the agent", source="grouping", cluster_id="madeup", pool_id=pool,
        case_id=c["case_id"], key=[label], at="2026-11-21T00:00:00Z", detail={})])
    return c["case_id"]


def _metric_lines(doc):
    text = report.lines(doc)
    return text[2:]          # past the sources line


def test_an_empty_workspace_says_not_recorded_yet_for_every_metric_never_0(ws):
    doc = report.build(ws)
    assert [m["status"] for m in doc["metrics"].values()] == [report.NOT_YET] * 9
    for line in _metric_lines(doc):
        assert not re.search(r"(?<![\d.])0(?![\d.])", line), line
    assert len(doc["metrics"]) == 9


def test_counts_from_the_owners_choices(ws):
    a = _case(ws, "cause-a")
    b = _case(ws, "cause-b")
    c = _case(ws, "cause-c", fps=("x", "y"))
    d = _case(ws, "cause-d")
    edit.close(ws, a, as_="nothing-to-do", reason="fine as it is", at="2026-11-22T00:00:00Z",
               **OWNER)
    edit.reopen(ws, a, reason="looked again", at="2026-11-23T00:00:00Z", **OWNER)
    edit.close(ws, d, as_="cant-tell", reason="blind spot", at="2026-11-22T00:00:00Z", **OWNER)
    edit.merge(ws, a, b, reason="one cause", at="2026-11-23T01:00:00Z", **OWNER)
    edit.split(ws, c, ["sig-cause-c-y"], cause_label="cause-e", title="the other part",
               reason="two causes", at="2026-11-23T02:00:00Z", **OWNER)
    doc = report.build(ws)
    g = doc["metrics"]["grouping"]
    assert g["status"] == "recorded" and g["opened"] == 4
    assert g["counts"] == {"merged": 1, "duplicate": 0, "split": 1}
    r = doc["metrics"]["reopened"]
    assert r["closes"]["nothing-to-do"] == {"closed": 1, "reopened": 1, "cases": [
        {"case_id": a, "reopened_by": "the owner", "source": "chat"}]}
    assert r["closes"]["cant-tell"]["reopened"] == 0
    # the rest are still not recorded
    for mid in ("plans", "proposals", "sim2real", "production", "learning", "cost",
                "hand-score"):
        assert doc["metrics"][mid]["status"] == report.NOT_YET, mid


def test_a_verdict_that_closes_the_finding_counts_as_one_close(ws):
    # stages.verdict at "nothing-to-do" writes a `verdict` event, then closes
    # the finding with a `closed` event at the same moment.
    a = _case(ws, "cause-a")
    q = store.LocalWorkQueue(ws)
    at = "2026-11-22T00:00:00Z"
    c = q.get(a)
    store.mark_closed(c, {"as": "nothing-to-do", "reason": "fine", "who": "t",
                          "source": "agent", "at": at})
    q.save(c)
    q.add_events(a, [ledger.make(kind, who="t", source="agent", cluster_id="madeup",
                                 pool_id="oak", case_id=a, key=[kind, at], at=at,
                                 detail={field: "nothing-to-do"})
                     for kind, field in (("verdict", "level"), ("closed", "as"))])
    edit.reopen(ws, a, reason="looked again", at="2026-11-23T00:00:00Z", **OWNER)
    r = report.build(ws)["metrics"]["reopened"]
    assert r["closes"]["nothing-to-do"] == {"closed": 1, "reopened": 1, "cases": [
        {"case_id": a, "reopened_by": "the owner", "source": "chat"}]}
    # Closed that way again in a later round: a second close.
    edit.close(ws, a, as_="nothing-to-do", reason="still fine", at="2026-11-24T00:00:00Z",
               **OWNER)
    assert report.build(ws)["metrics"]["reopened"]["closes"]["nothing-to-do"]["closed"] == 2


def test_no_close_yet_is_not_a_rate_of_0(ws):
    _case(ws, "cause-a")
    r = report.build(ws)["metrics"]["reopened"]
    assert r["status"] == "none yet" and "not a rate of 0" in r["lines"][0]


def test_later_fields_are_read_from_the_case_record(ws):
    cid = _case(ws, "cause-a")
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    c["predicted_gain"] = {"metric": "ttft-p95", "change": "-10%"}
    c["measured_gain"]["sim2real"] = {"metric": "ttft-p95", "change": "-7%"}
    c["launches"] = [{"rung": 2, "seconds": 600, "cost": None}]
    c["hand_score"] = 31
    q.save(c)
    q.add_events(cid, [ledger.make("plan-approved", who="the owner", source="chat",
                                   cluster_id="madeup", pool_id="oak", case_id=cid,
                                   at="2026-11-23T00:00:00Z", detail={})])
    m = report.build(ws)["metrics"]
    assert m["sim2real"]["pairs"][0]["case_id"] == cid
    assert m["production"]["status"] == report.NOT_YET
    assert "1 finding(s) have a predicted gain only" in m["production"]["why"]
    assert m["cost"]["lines"] == ["rung 2: 1 launch(es) in 1 finding(s); time 1 recorded; cost "
                                  "not recorded"]
    assert m["hand-score"]["scores"] == {cid: 31}
    assert m["plans"]["counts"] == {"plan-approved": 1, "plan-edited": 0, "plan-reworked": 0,
                                    "plan-denied": 0}


def test_rule_and_fact_approvals_come_from_the_workspace_log(ws):
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "fact-approved", who="the owner", source="chat", cluster_id="madeup",
        pool_id="_cluster", at="2026-11-23T00:00:00Z", detail={"fact": "x"})])
    m = report.build(ws)["metrics"]["learning"]
    assert m["counts"]["fact-approved"] == 1 and m["counts"]["rule-approved"] == 0


def test_the_report_writes_nothing(ws, capsys):
    a = _case(ws, "cause-a")
    edit.close(ws, a, as_="nothing-to-do", reason="fine", **OWNER)
    before = _tree(ws)
    assert cli_main(["report", "--workspace", str(ws)]) == 0
    assert cli_main(["report", "--workspace", str(ws), "--json"]) == 0
    out = capsys.readouterr().out
    assert "1. Plans approved" in out and '"metrics"' in out
    assert _tree(ws) == before


def test_the_report_module_writes_no_file():
    src = (Path(__file__).resolve().parents[1] / "ascender" / "report.py").read_text()
    for word in ("write_text", "write_bytes", "atomic_write", ".append(ledger", "open(",
                 "unlink", "rename", "mkdir"):
        assert word not in src, word


# --------------------------------------------------------------------------- #
# The official event names (decision Q32)
# --------------------------------------------------------------------------- #

import ast as _ast

_ROOT = Path(__file__).resolve().parents[1]
#: Functions whose first argument is an event kind: ledger.make and the
#: small helpers that pass their own `kind` on to it.
_MAKERS = {"make", "_ev", "_event"}


def _kinds_in(fn: _ast.AST, name: str) -> set[str] | None:
    """The string constants assigned to `name` in this function, or None."""
    found: set[str] = set()
    for n in _ast.walk(fn):
        if isinstance(n, _ast.Assign) and any(isinstance(t, _ast.Name) and t.id == name
                                              for t in n.targets):
            found |= {c.value for c in _ast.walk(n.value)
                      if isinstance(c, _ast.Constant) and isinstance(c.value, str)}
    return found or None


def written_event_kinds() -> tuple[set[str], list[str]]:
    """(every event kind the code writes, calls whose kind can't be told)."""
    kinds: set[str] = set()
    unknown: list[str] = []
    files = sorted((_ROOT / "ascender").rglob("*.py"))
    files += sorted(p for p in (_ROOT / "detectors").rglob("*.py")
                    if "tests" not in p.relative_to(_ROOT).parts)
    for path in files:
        tree = _ast.parse(path.read_text(encoding="utf-8"))
        uses_ledger = any(isinstance(n, (_ast.Import, _ast.ImportFrom)) and "ledger" in
                          _ast.dump(n) for n in tree.body)
        if not uses_ledger and path.name != "ledger.py":
            continue
        # A kind named by a module constant (STEP_STOPPED = "step-stopped").
        consts = {t.id: n.value.value for n in tree.body if isinstance(n, _ast.Assign)
                  and isinstance(n.value, _ast.Constant) and isinstance(n.value.value, str)
                  for t in n.targets if isinstance(t, _ast.Name)}
        funcs = [n for n in _ast.walk(tree) if isinstance(n, (_ast.FunctionDef,
                                                               _ast.AsyncFunctionDef))]
        for fn in funcs:
            params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
            for call in _ast.walk(fn):
                if not isinstance(call, _ast.Call) or not call.args:
                    continue
                f = call.func
                name = f.attr if isinstance(f, _ast.Attribute) else getattr(f, "id", None)
                if name not in _MAKERS:
                    continue
                if name == "make" and not (isinstance(f, _ast.Attribute)
                                           and getattr(f.value, "id", None) == "ledger"):
                    continue
                first = call.args[0]
                where = f"{path.relative_to(_ROOT)}:{call.lineno}"
                if isinstance(first, _ast.Constant) and isinstance(first.value, str):
                    kinds.add(first.value)
                elif isinstance(first, _ast.Name) and first.id in params \
                        and fn.name in _MAKERS:
                    continue                      # a helper passing its own kind on
                elif isinstance(first, _ast.Name) and _kinds_in(fn, first.id):
                    kinds |= _kinds_in(fn, first.id)
                elif isinstance(first, _ast.Name) and first.id in consts:
                    kinds.add(consts[first.id])
                else:
                    unknown.append(where)
    return kinds, unknown


def test_every_event_kind_the_code_writes_is_an_official_one():
    kinds, unknown = written_event_kinds()
    assert unknown == [], f"event kinds that can't be told from the code: {unknown}"
    # the scan sees what Phase 3 and Phase 5 write today
    assert {"opened", "attached", "repeat", "merged", "duplicate", "split", "closed",
            "reopened", "question", "due-noted", "epp-confirmed"} <= kinds
    assert sorted(kinds - set(report.EVENT_KINDS)) == [], (
        "code writes an event kind the report doesn't know; add it to report.METRICS "
        "or report.OTHER_EVENTS (decision Q32)")


def test_the_official_names_are_unique_and_include_epp_confirmed():
    every = [k for _m, _q, kinds, _w in report.METRICS for k in kinds]
    every += [k for k, _what, _who in report.OTHER_EVENTS]
    assert len(every) == len(set(every)) == len(report.EVENT_KINDS)
    assert "epp-confirmed" in report.EVENT_KINDS
    # R19: a note on an open case is official, and no metric counts it.
    assert "note" in report.EVENT_KINDS
    assert not [m for m, _q, kinds, _w in report.METRICS if "note" in kinds]
