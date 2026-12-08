"""Cluster names come from cluster.yaml, never from this package (Phase 1
step 5).

- No namespace, EPP name, server label value or cluster ID is written in
  the package's source or config. (cost_model.yaml is the one exception
  until step 8 moves it to the pool's workspace; its text hash is part of
  every output, so editing it would move outputs.)
- Every query is a template filled by `promql.render`. An unknown variable
  is an error.
- Every vLLM selector uses $VLLM_SELECTOR, GPU selectors use
  $DCGM_SELECTOR and EPP selectors use $EPP_SELECTOR. Checked on the
  queries the tool actually builds, with a pool whose variables are all
  different made-up values.
- `--cluster` and `--pool` pick the pool. Two calls in one process do not
  share names.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from .conftest import (COST_MODEL, CLUSTER_FILE, PKG, make_ctx, package_files, run_all,
                      write_cluster)

from detectors.core import scope as core_scope

MADE_UP = """\
cluster_id: made-up-cluster
pools:
  - id: pool-x
    namespace: made-up-ns
epps:
  - {name: made-up-epp-a, pool: pool-x, role: active}
  - {name: made-up-epp-b, pool: pool-x, role: spare}
"""

TWO_POOLS = """\
cluster_id: made-up-cluster
pools:
  - id: pool-x
    namespace: ns-x
  - id: pool-y
    namespace: ns-y
epps:
  - {name: epp-x, pool: pool-x, role: active}
  - {name: epp-y, pool: pool-y, role: active}
"""

# Every variable a different made-up value, so a query that used the wrong
# one shows it.
SENTINELS = {
    "VLLM_SELECTOR": 'vllm_sel="1"',
    "NAMESPACE_SELECTOR": 'ns_sel="1"',
    "EPP_SELECTOR": 'epp_sel="1"',
    "DCGM_SELECTOR": 'dcgm_sel="1"',
    "ROLE_LABEL": "role_lbl",
    "NAMESPACE": "ns-text",
    "EPP_ACTIVE": "epp-text",
    "LOOKBACK": "24h",
}


def _real_names() -> set[str]:
    c = core_scope.load_cluster(CLUSTER_FILE)
    names = {c.cluster_id}
    for p in c.pools:
        names.add(p.namespace)
        if p.server_label:
            names.add(p.server_label.value)
    names |= {e.name for e in c.epps}
    return names


#: Literals promql.py held for outside readers until the daily recorder and
#: core's tests took the values from cluster.yaml (Phase 1 integration).
OLD_READER_CONSTANTS = ("EPP_SCOPE", "NAMESPACE_SCOPE", "DCGM_SCOPE")


def test_no_cluster_name_in_source_or_config():
    names = _real_names()
    offences = []
    for path in package_files(suffixes=(".py", ".yaml", ".yml", ".sql")):
        text = path.read_text(encoding="utf-8")
        for name in names:
            if name in text:
                offences.append(f"{path.relative_to(PKG)}: {name}")
    assert not offences, offences


def test_the_old_reader_constants_are_gone():
    """No module defines or reads the old literal scopes; every query is
    filled from cluster.yaml."""
    offences = []
    for path in package_files(suffixes=(".py",)):
        text = path.read_text(encoding="utf-8")
        for name in OLD_READER_CONSTANTS:
            for m in re.finditer(r"\b%s\b" % name, text):
                if path.name == "dark_instrumentation.py" and name == "DCGM_SCOPE":
                    continue  # that module's own name for "$DCGM_SELECTOR"
                line = text[text.rfind("\n", 0, m.start()) + 1:text.find("\n", m.end())]
                offences.append(f"{path.relative_to(PKG)}: {line.strip()}")
    assert not offences, offences


def test_an_unknown_variable_is_an_error():
    from detectors.headroom import promql
    from detectors.headroom.errors import ScopingError

    with pytest.raises(ScopingError) as exc:
        promql.render("up{$NAMESPACE_SELECTR}")
    assert "$NAMESPACE_SELECTR" in str(exc.value)
    # Prometheus' own `$1` (label_replace) is not a variable.
    assert promql.render('label_replace(up, "a", "$1", "b", "(.*)")') == (
        'label_replace(up, "a", "$1", "b", "(.*)")')


def test_no_query_can_be_built_without_a_pool():
    from detectors.headroom import promql
    from detectors.headroom.errors import ConfigError

    promql.set_scope(None)
    with pytest.raises(ConfigError):
        promql.render("up{$NAMESPACE_SELECTOR}")


def _sentinel_queries(fixture, state_dir) -> list[str]:
    """Every query the tool builds, dry run and full model run, with the
    sentinel variables."""
    import argparse

    from detectors.headroom import headroom
    from detectors.headroom import promql
    from detectors.headroom.config import CostModel, Manifest

    real = promql.get_scope()
    sentinel = dataclasses.replace(real, values=dict(SENTINELS))
    queries: list[str] = []
    with promql.using_scope(sentinel):
        promql.DRY_RUN_CAPTURE = []
        try:
            args = argparse.Namespace(at="2026-11-12T16:20:00Z", window_hours=None)
            headroom._dry_run_collect(args, CostModel.load(COST_MODEL), Manifest.load(),
                                        "tokens_and_dollars")
            queries += [c["promql"] for c in promql.DRY_RUN_CAPTURE]
        finally:
            promql.DRY_RUN_CAPTURE = None
        try:
            run_all(make_ctx(fixture))
        except Exception:
            pass  # only the queries matter here
        queries += [r.query for r in fixture.requests]
    assert promql.get_scope() is real
    return queries


def test_every_selector_uses_its_variable(fixture, state_dir):
    queries = _sentinel_queries(fixture, state_dir)
    assert len(set(queries)) > 60
    names = _real_names()
    from detectors.headroom import traffic_check

    # The traffic check's two questions cover every namespace on purpose
    # (detectors.core.traffic); they are the same text in all three tools.
    cluster_wide = {q for _, q in traffic_check.QUESTIONS}
    assert cluster_wide <= set(queries)
    for q in queries:
        assert "$" not in q, q
        assert not any(n in q for n in names), q
        if q in cluster_wide:
            continue
        for sel in core_scope.iter_selectors(q):
            m = sel.matchers
            name = sel.name or ""
            if name.startswith("vllm:"):
                assert 'vllm_sel="1"' in m and "ns_sel" not in m, q
            elif name.startswith("DCGM_"):
                assert 'dcgm_sel="1"' in m, q
            elif name.startswith("llm_d_epp_"):
                assert 'epp_sel="1"' in m, q
            else:
                assert any(s in m for s in ('ns_sel="1"', 'vllm_sel="1"',
                                            'epp_sel="1"', 'dcgm_sel="1"')), q
    # The role label is the variable, not a literal label name.
    role_queries = [q for q in queries if '="prefill"' in q]
    assert role_queries and all('role_lbl="prefill"' in q for q in role_queries)


# ─────────────────────────────────────────────────────────────────────────────
# --cluster and --pool
# ─────────────────────────────────────────────────────────────────────────────

def _dry_run(state_dir, capsys, *extra) -> tuple[int, str, str]:
    from detectors.headroom import headroom

    capsys.readouterr()
    code = headroom.main(["--state", str(state_dir), "run", "--dry-run",
                            "--at", "2026-11-12T16:20:00Z", *extra])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_the_cluster_file_names_the_queries(state_dir, tmp_path, capsys):
    from detectors.headroom import promql

    made_up = write_cluster(tmp_path / "cluster.yaml", MADE_UP)
    before = promql.get_scope()

    code, out, err = _dry_run(state_dir, capsys, "--cluster", str(made_up),
                              "--pool", "pool-x")
    assert code == 0, err
    assert 'app_kubernetes_io_name="made-up-epp-a"' in out
    assert 'namespace="made-up-ns"' in out
    assert 'exported_namespace="made-up-ns"' in out
    assert "made-up-epp-b" not in out          # a spare is never queried
    assert not any(n in out for n in _real_names())
    assert "[warn]" not in err

    # The pool is put back after the call: a second call in the same
    # process, with the real file, gets the real names and none of these.
    assert promql.get_scope() is before
    code, out2, err = _dry_run(state_dir, capsys, "--cluster", str(CLUSTER_FILE))
    assert code == 0, err
    assert "made-up" not in out2
    assert out2.replace("maple-production-epp-v7", "X") != out2
    # The same questions under other names, but two: the made-up pool has
    # no rule levels, so HL-002's saturation gate can never pass there, and
    # the two questions after it (Q4_cv, Q7_tokens_per_pod) are never asked.
    assert out.count("\n") == out2.count("\n") - 2
    cv = " / llm_d_epp_average_kv_cache_utilization{"
    assert cv in out2 and cv not in out


def test_pool_is_needed_when_the_file_declares_several(state_dir, tmp_path, capsys):
    from detectors.headroom import headroom

    two = write_cluster(tmp_path / "cluster.yaml", TWO_POOLS)
    code, _, err = _dry_run(state_dir, capsys, "--cluster", str(two))
    assert code == headroom.EXIT_CONFIG
    assert "--pool is required" in err and "pool-x, pool-y" in err

    code, out, err = _dry_run(state_dir, capsys, "--cluster", str(two), "--pool", "pool-y")
    assert code == 0, err
    assert 'app_kubernetes_io_name="epp-y"' in out and "epp-x" not in out

    code, _, err = _dry_run(state_dir, capsys, "--cluster", str(two), "--pool", "pool-z")
    assert code == headroom.EXIT_CONFIG and "pool-z" in err


def test_a_missing_cluster_file_is_a_config_error(state_dir, tmp_path, capsys):
    from detectors.headroom import headroom

    code, _, err = _dry_run(state_dir, capsys, "--cluster", str(tmp_path / "nope.yaml"))
    assert code == headroom.EXIT_CONFIG
    assert "no cluster file" in err


def test_without_cluster_a_dry_run_and_status_are_refused(state_dir, capsys):
    """Phase 1 step 14 dropped the old command line without --cluster. It
    fell back to core's test copy of the cluster. Now it is a config error
    that names the flag, and nothing is asked."""
    from detectors.headroom import headroom

    code, out, err = _dry_run(state_dir, capsys)
    assert code == headroom.EXIT_CONFIG
    assert "--cluster is required" in err and "[  1]" not in out
    code = headroom.main(["--state", str(state_dir), "status", "--json", "--offline"])
    assert code != 0 and "--cluster is required" in capsys.readouterr().err

    code, out, err = _dry_run(state_dir, capsys, "--cluster", str(CLUSTER_FILE))
    assert code == 0
    assert re.search(r"^\[  1\] max\(llm_d_epp_flow_control_stale_endpoints", out, re.M)
    assert re.search(r"^\[  2\] sum by \(namespace, app_kubernetes_io_name\) "
                     r"\(increase\(llm_d_epp_request_total\[1d\]\)\)$", out, re.M)


def test_status_takes_the_same_flags(state_dir, tmp_path, monkeypatch, capsys):
    import json

    from detectors.headroom import headroom
    from detectors.headroom import promql

    made_up = write_cluster(tmp_path / "cluster.yaml", MADE_UP)
    sent = []

    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"data": {"result": []}}

    def fake_get(url, params=None, timeout=None):
        sent.append((params or {}).get("query"))
        return Resp()

    monkeypatch.setattr(promql, "raw_get", fake_get)
    headroom.main(["--state", str(state_dir), "status", "--json",
                     "--cluster", str(made_up)])
    json.loads(capsys.readouterr().out)
    assert 'max(timestamp(up{namespace="made-up-ns"}))' in sent
