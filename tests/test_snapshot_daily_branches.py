"""`ascender snapshot`: the branches where a run stops, refuses or says
why it did nothing. Fakes only, as in test_snapshot_daily.py, whose
fixtures and helpers these tests reuse.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

import pytest

from ascender.snapshot import daily, manifest, verdict as vd, wrap
from detectors.core import scope

from test_collect import CTX, FakeKubectl, answers
from test_snapshot_daily import (DAYS, NOW, _add_kube_block, _run, fake_run_detect,  # noqa: F401
                                 run_env, ws)


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


def test_a_verdict_that_stops_ends_the_chain_and_fails_the_run(ws, run_env, monkeypatch):
    real = vd.run_verdict
    tried = []

    def run_verdict(w, day, **kw):
        tried.append(day)
        if day == DAYS[1]:
            raise vd.VerdictError("the state is out of order")
        return real(w, day, **kw)

    monkeypatch.setattr(vd, "run_verdict", run_verdict)
    rc, lines = _run(ws, run_env)
    assert rc == 1
    assert tried == DAYS[:2]                              # the day after is not tried
    assert f"Verdict {DAYS[1]}: STOPPED: the state is out of order" in lines
    assert [l["day"] for l in vd.ledger(ws)] == DAYS[:1]


def test_a_token_in_a_snapshot_is_reported_and_fails_the_run(ws, run_env):
    leak = "hf_" + "A" * 24
    (ws / "snapshots" / DAYS[2] / "leak.txt").write_text(f"token: {leak}\n")
    rc, lines = _run(ws, run_env)
    assert rc == 1
    found = [l for l in lines if l.startswith(f"TOKEN FOUND in snapshot {DAYS[2]}")]
    assert len(found) == 1 and "leak.txt" in found[0] and "Do not share" in found[0]
    assert not any(l.startswith(f"TOKEN FOUND in snapshot {DAYS[0]}") for l in lines)


def test_a_kubeconfig_context_at_another_server_is_not_run_and_fails(ws, run_env):
    _add_kube_block(ws)
    doc = json.loads((ws / "cluster.yaml").read_text())
    doc["kubernetes"]["server"] = "https://elsewhere.example.test:6443"
    (ws / "cluster.yaml").write_text(json.dumps(doc))
    fake, calls = FakeKubectl(answers()), []
    rc, lines = _run(ws, run_env, fake=fake, calls=calls)
    assert rc == 1 and fake.calls == []
    assert calls == DAYS                                   # the verdicts still run
    not_run = [l for l in lines if l.startswith("  Not run: ")]
    assert len(not_run) == 1 and "points at" in not_run[0] and CTX in not_run[0]


# --------------------------------------------------------------------------- #
# The preview
# --------------------------------------------------------------------------- #


def test_the_preview_with_nothing_due_and_kubectl_turned_off(ws, run_env):
    run_env["complete"].update(DAYS)
    _add_kube_block(ws)
    lines = []
    rc = daily.run(ws, confirm=False, no_kube=True, now=NOW,
                   record_fn=run_env["record_fn"], kube_runner=FakeKubectl(answers()),
                   environ=run_env["env"], run_detect=fake_run_detect(), out=lines.append)
    assert rc == 2
    assert "1. Record: nothing due; every day up to yesterday is recorded." in lines
    assert f"2. Cluster config for {DAYS[2]}: none ({daily.TURNED_OFF})." in lines


def test_the_preview_says_a_collected_day_is_already_collected(ws, run_env):
    _add_kube_block(ws)
    assert _run(ws, run_env)[0] == 0
    rc, lines = _run(ws, run_env, confirm=False)
    assert rc == 2
    assert f"2. Cluster config for {DAYS[2]}: already collected." in lines


# --------------------------------------------------------------------------- #
# The parts on their own
# --------------------------------------------------------------------------- #


def test_kube_plan_says_why_it_will_not_collect(ws):
    cluster = scope.load_cluster(ws / "cluster.yaml")
    assert daily.kube_plan(ws, cluster, DAYS[2], NOW, no_kube=True) == (None, daily.TURNED_OFF)
    late = datetime(2026, 11, 18, 3, 0, tzinfo=timezone.utc)
    assert daily.kube_plan(ws, cluster, DAYS[2], late)[1] == daily.nc.CAPTURED_LATE
    assert daily.kube_plan(ws, cluster, DAYS[2], NOW) == (None, daily.NO_BLOCK)


def test_verdict_plan_with_no_day_recorded_says_so(tmp_path):
    (tmp_path / "snapshots").mkdir()
    assert daily.verdict_plan(tmp_path, lambda s: True, NOW) == ([], "no day is recorded yet")


def test_a_wrapped_day_is_rewrapped_not_rebuilt(ws):
    cluster = scope.load_cluster(ws / "cluster.yaml")
    folder = ws / "snapshots" / DAYS[0]
    wrap.wrap_day(folder, cluster)
    assert manifest.read(folder)["kind"] == "wrapped"
    path = daily.build_record(ws, cluster, DAYS[0], NOW, None)
    assert path == folder / manifest.FILE
    assert manifest.read(folder)["kind"] == "wrapped"


def test_unreadable_traffic_leaves_the_epp_sample_to_cluster_yaml(ws, monkeypatch):
    cluster = scope.load_cluster(ws / "cluster.yaml")

    def broken(*a, **kw):
        raise ValueError("variables.json is not JSON")

    monkeypatch.setattr(manifest, "pool_variables", broken)
    assert daily._active_epps(ws, cluster, DAYS[0]) == {}


# --------------------------------------------------------------------------- #
# The CLI
# --------------------------------------------------------------------------- #


def _args(**kw):
    base = dict(workspace=None, confirm=False, no_kube=False, pause=0.0, day=DAYS[0],
                prefix="llm_d_epp", share=None, epp=None)
    base.update(kw)
    return argparse.Namespace(**base)


@pytest.mark.parametrize("cmd", [daily._cmd_run, daily._cmd_wrap, daily._cmd_check,
                                 daily._cmd_labels])
def test_every_command_stops_when_no_workspace_can_be_told(cmd, monkeypatch, capsys):
    from detectors.core import facts

    def none(*a, **kw):
        raise facts.FactsError("no workspace found")

    monkeypatch.setattr(facts, "find_workspace", none)
    assert cmd(_args()) == 2
    assert "no workspace found" in capsys.readouterr().err


def test_snapshot_wrap_that_is_refused_prints_stopped(ws, monkeypatch, capsys):
    def refuse(w):
        raise wrap.WrapError("not a recorder snapshot")

    monkeypatch.setattr(wrap, "wrap_all", refuse)
    assert daily._cmd_wrap(_args(workspace=str(ws))) == 1
    assert "STOPPED: not a recorder snapshot" in capsys.readouterr().out


def test_snapshot_wrap_with_nothing_to_wrap_succeeds(ws, monkeypatch):
    seen = []
    monkeypatch.setattr(wrap, "wrap_all", lambda w: seen.append(w) or [])
    assert daily._cmd_wrap(_args(workspace=str(ws))) == 0
    assert seen == [ws]


def test_snapshot_run_passes_the_flags_on(ws, monkeypatch):
    got = {}
    monkeypatch.setattr(daily, "run", lambda w, **kw: got.update(kw, ws=w) or 0)
    assert daily._cmd_run(_args(workspace=str(ws), confirm=True, no_kube=True,
                                pause=1.5)) == 0
    assert got == {"ws": ws, "confirm": True, "no_kube": True, "pause_s": 1.5}


def test_snapshot_check_of_a_matching_day_says_so(ws, monkeypatch, capsys):
    vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    cluster = scope.load_cluster(ws / "cluster.yaml")
    daily.build_record(ws, cluster, DAYS[0], NOW, None)
    real = vd.reproduce
    monkeypatch.setattr(vd, "reproduce",
                        lambda w, d, s, **kw: real(w, d, s, run_detect=fake_run_detect()))
    rc = daily._cmd_check(_args(workspace=str(ws)))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert f"{DAYS[0]}: every file matches its fingerprint" in out


def test_snapshot_check_prints_each_problem_and_fails(ws, monkeypatch, capsys):
    from ascender.recorder import leftout
    monkeypatch.setattr(manifest, "verify", lambda f: ["a.json changed"])
    monkeypatch.setattr(leftout, "check", lambda f: (["left-out note"], ["b.json changed"]))
    monkeypatch.setattr(vd, "reproduce", lambda w, d, s, **kw: ["rule_pack differs"])
    assert daily._cmd_check(_args(workspace=str(ws))) == 1
    out = capsys.readouterr().out.splitlines()
    assert out == ["fingerprint: a.json changed", "left-out note",
                   "fingerprint: b.json changed", "verdict: rule_pack differs"]


def test_snapshot_labels_prints_the_names_and_a_share(ws, monkeypatch, capsys):
    from ascender.snapshot import labels
    monkeypatch.setattr(labels, "label_names", lambda snap, prefix: {"m_total": ["pool"]})
    monkeypatch.setattr(labels, "objective_like", lambda names: [])
    monkeypatch.setattr(labels, "share_by",
                        lambda snap, metric, label, epp=None: {"metric": metric, "label": label,
                                                               "epp": epp})
    assert daily._cmd_labels(_args(workspace=str(ws), share=["m_total", "pool"],
                                   epp="main-epp")) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc == {"day": DAYS[0], "metrics": 1, "objective_like": [],
                   "labels": {"m_total": ["pool"]},
                   "share": {"metric": "m_total", "label": "pool", "epp": "main-epp"}}
