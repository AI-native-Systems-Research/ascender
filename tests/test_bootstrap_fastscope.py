"""The fast path's read gate, bundle check and status line
(ascender/bootstrap/fastscope.py), called directly on made-up workspaces.

test_bootstrap_fast.py drives the whole fast path; these pin the small
answers it leaves out: when the gate stands aside, each refusal's words,
a bundle that cannot be trusted, and what `bootstrap status` says. Every
name, host and code here is made up.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ascender import ledger
from ascender.bootstrap import fastscope as fs

SERVER = "https://api.fast.example.test:6443"
PROM = "prom.fast.example.test:9090"
AT = "2026-12-01T08:00:00Z"
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


def _event(kind: str, detail: dict, at: str = AT) -> dict:
    return ledger.make(kind, who="Avery", source="chat", cluster_id="made-up",
                       pool_id=ledger.CLUSTER, detail=detail, at=at)


def _record(ws: Path, *events: dict) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    ledger.append(ledger.workspace_events(ws), events)


def _yes(**detail) -> dict:
    return _event(fs.READS, {"server": SERVER, "short_code": "abc123", **detail})


def _draft_folder(ws: Path) -> Path:
    d = fs.stage(ws) / "cluster-discover" / "draft"
    d.mkdir(parents=True, exist_ok=True)
    return d


# --------------------------------------------------------------------------- #
# Where the gate stands aside
# --------------------------------------------------------------------------- #


def test_the_stage_belongs_to_the_workspace_around_it(tmp_path):
    st = fs.stage(tmp_path)
    st.mkdir(parents=True)
    assert fs.real_workspace(st) == tmp_path.resolve()
    assert fs.real_workspace(tmp_path) == tmp_path.resolve()


def test_no_read_yes_means_no_gate(tmp_path):
    fs.gate_read(tmp_path, "the read", server="https://anywhere.example.test")
    assert fs.reads_event(tmp_path) is None


def test_an_events_file_that_does_not_load_counts_as_no_yes(tmp_path):
    tmp_path.joinpath(ledger.WORKSPACE_EVENTS).write_text("not json\n{}\n")
    assert fs.reads_event(tmp_path) is None
    assert fs.approved_event(tmp_path) is None
    fs.gate_read(tmp_path, "the read", server="https://anywhere.example.test")


def test_the_gate_stands_aside_once_approved_or_once_cluster_yaml_is_there(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _record(a, _yes(), _event(fs.APPROVED, {"code": "0" * 12}))
    fs.gate_read(a, "the read", server="https://other.example.test", now=T0)
    _record(b, _yes())
    b.joinpath("cluster.yaml").write_text("pools: []\n")
    fs.gate_read(b, "the read", server="https://other.example.test", now=T0)


def test_the_stage_reads_the_yes_of_the_workspace_around_it(tmp_path):
    _record(tmp_path, _yes())
    st = fs.stage(tmp_path)
    st.mkdir(parents=True)
    with pytest.raises(fs.FastError, match="covers " + SERVER):
        fs.gate_read(st, "the read", server="https://other.example.test", now=T0)


# --------------------------------------------------------------------------- #
# The refusals
# --------------------------------------------------------------------------- #


def test_the_read_yes_runs_out_after_a_day(tmp_path):
    _record(tmp_path, _yes())
    fs.gate_read(tmp_path, "the read", now=T0 + timedelta(hours=fs.HOURS) - timedelta(seconds=1))
    with pytest.raises(fs.FastError) as got:
        fs.gate_read(tmp_path, "the read", now=T0 + timedelta(hours=fs.HOURS))
    assert str(got.value).startswith("the read is not covered: the fast path's read yes ran "
                                     "out at 2026-12-01T08:00 UTC")
    assert "`ascender bootstrap fast start`" in str(got.value)


def test_a_kubectl_read_must_go_to_the_server_the_yes_named(tmp_path):
    _record(tmp_path, _yes())
    fs.gate_read(tmp_path, "the read", server=SERVER + "/", now=T0)
    with pytest.raises(fs.FastError, match="would read Kubernetes at https://other"):
        fs.gate_read(tmp_path, "the read", server="https://other.example.test", now=T0)


def test_a_yes_with_no_server_covers_any_server(tmp_path):
    _record(tmp_path, _event(fs.READS, {}))
    fs.gate_read(tmp_path, "the read", server="https://other.example.test", now=T0)


def test_a_prometheus_read_must_go_to_the_host_the_draft_names(tmp_path):
    _record(tmp_path, _yes())
    # No draft yet: nothing to check the host against.
    fs.gate_read(tmp_path, "the read", host="elsewhere.example.test", now=T0)
    _draft_folder(tmp_path).joinpath("cluster.yaml").write_text(
        f"prometheus:\n  url: https://{PROM}/api\n")
    fs.gate_read(tmp_path, "the read", host=PROM, now=T0)
    with pytest.raises(fs.FastError, match=f"would read elsewhere.example.test, .* covers "
                                           f"{PROM} only"):
        fs.gate_read(tmp_path, "the read", host="elsewhere.example.test", now=T0)


def test_a_draft_that_does_not_parse_names_no_host(tmp_path):
    _record(tmp_path, _yes())
    _draft_folder(tmp_path).joinpath("cluster.yaml").write_text("prometheus: [unclosed\n")
    fs.gate_read(tmp_path, "the read", host="elsewhere.example.test", now=T0)


def test_namespaces_must_be_ones_the_find_saw(tmp_path):
    _record(tmp_path, _yes())
    found = fs.stage(tmp_path) / "cluster-discover" / "found.json"
    found.parent.mkdir(parents=True)
    found.write_text(json.dumps({"pools": [{"namespace": "team-a"}, {"name": "no-ns"}]}))
    fs.gate_read(tmp_path, "the read", namespaces=["team-a"], now=T0)
    with pytest.raises(fs.FastError) as got:
        fs.gate_read(tmp_path, "the read", namespaces=["team-a", "team-z", "team-b"], now=T0)
    assert str(got.value).startswith("the read would read namespace(s) team-b, team-z, which")


def test_a_found_file_that_is_not_json_allows_no_namespace(tmp_path):
    _record(tmp_path, _yes())
    found = fs.stage(tmp_path) / "cluster-discover" / "found.json"
    found.parent.mkdir(parents=True)
    found.write_text("{not json")
    # A draft cluster.yaml that does not load adds none either.
    _draft_folder(tmp_path).joinpath("cluster.yaml").write_text("pools: [unclosed\n")
    with pytest.raises(fs.FastError, match="namespace\\(s\\) team-a,"):
        fs.gate_read(tmp_path, "the read", namespaces=["team-a"], now=T0)


def test_a_find_must_be_the_one_the_yes_named(tmp_path):
    ev = _yes(pools_from="deployments")
    fs.gate_read(tmp_path, "the find", covered_by=ev, find="deployments", now=T0)
    with pytest.raises(fs.FastError, match="covers the find from the EPP deployments only"):
        fs.gate_read(tmp_path, "the find", covered_by=ev, find="inferencepools", now=T0)
    # A yes with no pools_from names the InferencePool find.
    with pytest.raises(fs.FastError, match="covers the InferencePool find only"):
        fs.gate_read(tmp_path, "the find", covered_by=_yes(), find="deployments", now=T0)


def test_a_find_under_a_namespaced_yes_must_name_its_namespaces(tmp_path):
    ev = _yes(namespaces=["team-b", "team-a"])
    fs.gate_read(tmp_path, "the find", covered_by=ev, find="inferencepools",
                 find_namespaces=["team-a"], now=T0)
    with pytest.raises(fs.FastError) as got:
        fs.gate_read(tmp_path, "the find", covered_by=ev, find="inferencepools", now=T0)
    assert str(got.value).startswith("the find would read every namespace, but the fast "
                                     "path's yes covers team-a, team-b only")
    # A yes that named no namespace covers every one.
    fs.gate_read(tmp_path, "the find", covered_by=_yes(), find="inferencepools", now=T0)


# --------------------------------------------------------------------------- #
# The bundle check
# --------------------------------------------------------------------------- #


def test_check_part_passes_only_the_approved_sha():
    bundle = {"parts": [{"name": "cluster", "sha256": "aa"}, {"name": "pools"}]}
    assert fs.part_names(bundle) == ["cluster", "pools"]
    fs.check_part(bundle, "cluster", "aa")
    with pytest.raises(fs.FastError, match="the cluster part changed since the owner's yes"):
        fs.check_part(bundle, "cluster", "bb")
    with pytest.raises(fs.FastError, match="the bundle has no part 'pools'; nothing was written"):
        fs.check_part(bundle, "pools", "aa")
    with pytest.raises(fs.FastError, match="the bundle has no part 'skills'"):
        fs.part_of(bundle, "skills")
    assert fs.part_names({}) == []


def _bundle(ws: Path, doc: dict, *, code: str | None = None) -> None:
    doc = {"schema": fs.SCHEMA_BUNDLE, "parts": [{"name": "cluster", "sha256": "aa"}],
           "left": [], "cluster_id": "made-up", "workspace": str(ws), **doc}
    if code is None:
        code_doc = {"parts": [{"name": p.get("name"), "sha256": p.get("sha256")}
                              for p in doc["parts"]],
                    "left": doc.get("left") or [], "cluster_id": doc.get("cluster_id"),
                    "workspace": doc.get("workspace")}
        code = fs._sha_text(json.dumps(code_doc, sort_keys=True))[:fs.CODE_LEN]
    doc["code"] = code
    fs.bundle_path(ws).parent.mkdir(parents=True, exist_ok=True)
    fs.bundle_path(ws).write_text(json.dumps(doc))


def test_load_bundle_refuses_what_it_cannot_trust(tmp_path):
    with pytest.raises(fs.FastError, match="no fast-path draft in bootstrap/fast/bundle.json"):
        fs._load_bundle(tmp_path)
    fs.bundle_path(tmp_path).parent.mkdir(parents=True)
    fs.bundle_path(tmp_path).write_text("{not json")
    with pytest.raises(fs.FastError, match="bundle.json is not JSON"):
        fs._load_bundle(tmp_path)
    for doc in ([], {"schema": "other/1", "parts": [], "code": "x"},
                {"schema": fs.SCHEMA_BUNDLE, "parts": "x", "code": "x"},
                {"schema": fs.SCHEMA_BUNDLE, "parts": []}):
        fs.bundle_path(tmp_path).write_text(json.dumps(doc))
        with pytest.raises(fs.FastError, match="is not a bootstrap-fast-bundle/1 file"):
            fs._load_bundle(tmp_path)
    _bundle(tmp_path, {}, code="0" * fs.CODE_LEN)
    with pytest.raises(fs.FastError, match="does not match its own code"):
        fs._load_bundle(tmp_path)
    _bundle(tmp_path, {})
    assert fs._load_bundle(tmp_path)["parts"] == [{"name": "cluster", "sha256": "aa"}]


# --------------------------------------------------------------------------- #
# What `bootstrap status` shows
# --------------------------------------------------------------------------- #


def test_state_follows_the_fast_path_and_status_says_it(tmp_path):
    assert fs.state(None) is None
    assert fs.state(tmp_path) is None
    assert fs.status_words(None) == []

    _record(tmp_path, _yes())
    got = fs.state(tmp_path)
    assert got == {"state": "started", "code": "abc123", "at": AT, "ran_out": True}
    assert fs.status_words(got)[0].startswith("The fast path has its read yes")

    _bundle(tmp_path, {"at": "2026-12-01T09:00:00Z"})
    got = fs.state(tmp_path)
    assert got["state"] == "drafting" and got["at"] == "2026-12-01T09:00:00Z"
    assert f"(short code {got['code']})" in fs.status_words(got)[0]

    fs.bundle_path(tmp_path).write_text("{not json")
    got = fs.state(tmp_path)
    assert got == {"state": "broken", "code": None}
    assert fs.status_words(got) == ["A fast-path draft is here but cannot be read; draft "
                                    "again (`ascender bootstrap fast draft`)."]

    _record(tmp_path, _event(fs.APPROVED, {"code": "c" * 12, "left": ["solo"]},
                             at="2026-12-01T10:00:00Z"))
    got = fs.state(tmp_path)
    assert got == {"state": "approved", "code": "c" * 12, "left": ["solo"],
                   "at": "2026-12-01T10:00:00Z"}
    assert fs.status_words(got) == []
