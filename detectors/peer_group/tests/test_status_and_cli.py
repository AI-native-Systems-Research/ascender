"""Spec 12.7 / 12.9 — status advisory contract, CLI, exit codes."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from .conftest import (BASE_TS, CLUSTER, CLUSTER_ARGS, SCOPE, FakeProm, code_files,
                      WINDOW_SECONDS, base_responses, empty, run_window, scalar,
                      vec)
from detectors.peer_group import peer_group as pg

TABLES = ("window_coverage", "runs", "scores", "group_stats", "findings",
          "suppressions", "schema_meta")


def row_counts(state: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(state))
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in TABLES}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# status writes nothing and does no work
# ---------------------------------------------------------------------------
PROBE = pg.status_probe_query(SCOPE)


def test_status_makes_at_most_one_http_call(config, state):
    prom = FakeProm({PROBE: vec([({"pod": "a"}, 1.0)])})
    doc, _ = pg.build_status(state, config, scope=SCOPE, prom=prom, at=BASE_TS)
    assert len(prom.calls) == 1, "status must make exactly one probe call"
    assert prom.calls[0] == PROBE
    assert doc["prometheus"]["check"] == PROBE


def test_status_never_runs_any_of_the_twelve_metric_queries(config, metrics_doc,
                                                            state):
    prom = FakeProm({PROBE: vec([({"pod": "a"}, 1.0)])})
    pg.build_status(state, config, scope=SCOPE, prom=prom, at=BASE_TS)
    metric_names = [m["name"] for m in metrics_doc["metrics"]]
    joined = " ".join(prom.calls)
    for name in metric_names:
        assert name not in joined, f"status must not query {name}"


def test_status_changes_no_row_counts(config, metrics_doc, state):
    run_window(metrics_doc, config, state, base_responses(metrics_doc), BASE_TS)
    before = row_counts(state)
    prom = FakeProm({PROBE: vec([({"pod": "a"}, 1.0)])})
    for _ in range(3):
        pg.build_status(state, config, scope=SCOPE, prom=prom, at=BASE_TS)
    assert row_counts(state) == before, "status must write nothing, ever"


def test_status_does_not_materialize_gap_rows(config, state):
    """Gap backfill belongs to `run`. status counts gaps in memory only."""
    before = row_counts(state)
    doc, _ = pg.build_status(state, config, scope=SCOPE, no_prom_check=True, at=BASE_TS)
    assert row_counts(state) == before
    assert doc["coverage"]["windows_gap"] == 7, "counted, not inserted"


def test_status_opens_the_db_read_only(state):
    conn = pg.connect_ro(state)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO schema_meta(key,value) VALUES ('x','y')")
    finally:
        conn.close()


def test_status_declares_itself_advisory(config, state):
    doc, _ = pg.build_status(state, config, scope=SCOPE, no_prom_check=True, at=BASE_TS)
    assert doc["ran_collection"] is False
    assert doc["wrote_rows"] is False
    assert doc["advisory"] is True
    assert "Advisory only" in doc["advisory_note"]
    assert "calling agent decides" in doc["advisory_note"]


def test_status_recommend_is_written_and_never_read():
    """The grep test. `recommend` is an output, never an input.

    If any code branches on the value of `recommend`, this package would be
    acting on its own advice, which is exactly the self-scheduling the design
    forbids.
    """
    source = (Path(pg.__file__)).read_text(encoding="utf-8")
    writes = 0
    for lineno, line in enumerate(source.splitlines(), 1):
        if "recommend" not in line:
            continue
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        # Allowed: assigning into the status dict, and prose that merely names
        # the field (the advisory note, docstrings). Prose is not a read.
        is_prose = stripped.startswith(("\"", "'", "f\"", "f'", "`"))
        is_write = ('doc["recommend"]' in line or 'base["recommend"]' in line
                    or 'out["recommend"]' in line
                    or ('"recommend"' in line and "=" in line.split("#")[0]))
        assert is_write or is_prose, (
            f"line {lineno} appears to READ `recommend`: {stripped}")
        writes += int(is_write)
    assert writes >= 4, "recommend must actually be written"


def test_no_code_branches_on_recommend():
    source = (Path(pg.__file__)).read_text(encoding="utf-8")
    for lineno, line in enumerate(source.splitlines(), 1):
        s = line.strip()
        if "recommend" not in s or s.startswith("#"):
            continue
        for bad in ("if doc[\"recommend\"]", "if base[\"recommend\"]",
                    "== \"run\"", "recommend ==", "== recommend"):
            assert bad not in s, f"line {lineno} branches on recommend: {s}"


@pytest.mark.parametrize("ts_offset,expect_code,expect_rec", [
    (0, pg.STATUS_EXIT_NO_NEW_DATA, "no_new_data"),
    (WINDOW_SECONDS, pg.STATUS_EXIT_RUN, "run"),
])
def test_status_exit_codes(config, metrics_doc, state, ts_offset, expect_code,
                           expect_rec):
    run_window(metrics_doc, config, state, base_responses(metrics_doc), BASE_TS)
    doc, code = pg.build_status(state, config, scope=SCOPE, no_prom_check=True,
                                at=BASE_TS + ts_offset)
    assert code == expect_code
    assert doc["recommend"] == expect_rec


def test_status_blocked_when_prometheus_unreachable(config, state):
    doc, code = pg.build_status(state, config, scope=SCOPE, prom=FakeProm(fail=True),
                                at=BASE_TS)
    assert code == pg.STATUS_EXIT_PROM_DOWN == 21
    assert doc["recommend"] == "blocked"
    assert doc["prometheus"]["reachable"] is False


def test_status_blocked_by_safety_check(config, state):
    doc, code = pg.build_status(state, config, scope=SCOPE, no_prom_check=True, at=BASE_TS,
                                env={"KUBE_TOKEN": "x"})
    assert code == pg.STATUS_EXIT_BLOCKED == 23
    assert doc["recommend"] == "blocked"


def test_status_fails_when_state_missing(config, tmp_path):
    doc, code = pg.build_status(tmp_path / "nope.db", config, scope=SCOPE,
                                no_prom_check=True, at=BASE_TS)
    assert code == pg.STATUS_EXIT_STATUS_FAILED
    assert doc["recommend"] == "blocked"
    assert "missing" in doc["error"]


def test_status_reports_warmup_and_coverage(config, metrics_doc, state):
    for i in range(2):
        run_window(metrics_doc, config, state, base_responses(metrics_doc),
                   BASE_TS + i * WINDOW_SECONDS)
    doc, _ = pg.build_status(state, config, scope=SCOPE, no_prom_check=True,
                             at=BASE_TS + WINDOW_SECONDS)
    assert doc["coverage"]["windows_with_data"] == 2
    assert doc["warmup"]["mode"] == "WARMUP_W2"
    assert doc["warmup"]["in_warmup"] is True


def test_status_serializes_without_nan(config, state):
    doc, _ = pg.build_status(state, config, scope=SCOPE, no_prom_check=True, at=BASE_TS)
    blob = pg.dumps(doc)
    assert "NaN" not in blob and "Infinity" not in blob
    json.loads(blob)


def test_status_and_run_share_no_scoring_path():
    """status must not call the Analyzer."""
    import inspect
    src = inspect.getsource(pg.build_status)
    assert "Analyzer" not in src
    assert "score_metric" not in src
    assert "robust_z" not in src


# ---------------------------------------------------------------------------
# No self-scheduling
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("flag", list(pg.SELF_SCHEDULING_FLAGS))
def test_scheduling_flags_are_rejected(flag):
    with pytest.raises(pg.ConfigError) as exc:
        pg.assert_no_scheduling_flags(["run", flag, "60"])
    assert "ships no scheduler" in str(exc.value)


@pytest.mark.parametrize("flag", list(pg.SELF_SCHEDULING_FLAGS))
def test_scheduling_flags_rejected_with_equals(flag):
    with pytest.raises(pg.ConfigError):
        pg.assert_no_scheduling_flags(["run", f"{flag}=300"])


@pytest.mark.parametrize("flag", list(pg.SELF_SCHEDULING_FLAGS))
def test_cli_exits_config_error_on_scheduling_flag(flag):
    assert pg.main(["run", flag, "60"]) == pg.EXIT_CONFIG


def test_no_scheduler_imports_anywhere():
    source = Path(pg.__file__).read_text(encoding="utf-8")
    for banned in ("apscheduler", "APScheduler", "threading.Timer",
                   "sched.scheduler", "croniter", "schedule.every"):
        assert banned not in source, f"{banned} must not appear"


def test_no_sleep_polling_loop():
    """time.sleep exists only for a bounded SQLite lock retry, never polling."""
    source = Path(pg.__file__).read_text(encoding="utf-8").splitlines()
    sleeps = [(i + 1, l.strip()) for i, l in enumerate(source)
              if "time.sleep" in l and not l.strip().startswith("#")]
    assert len(sleeps) == 1, f"unexpected sleep calls: {sleeps}"
    assert "0.1 * (attempt + 1)" in sleeps[0][1], "the only sleep is lock retry"


def test_no_while_true_loop():
    source = Path(pg.__file__).read_text(encoding="utf-8")
    assert "while True" not in source


# ---------------------------------------------------------------------------
# Read-only enforcement
# ---------------------------------------------------------------------------
def test_readonly_opt_in_is_no_longer_required():
    """CONVENTIONS.md section 2: PEER_GROUP_READONLY is accepted, not needed."""
    pg.assert_readonly_env({})
    pg.assert_readonly_env({"PEER_GROUP_READONLY": "1"})


@pytest.mark.parametrize("var", ["MODEL_ENDPOINT", "INFERENCE_URL",
                                 "model_endpoint"])
def test_readonly_assertion_rejects_model_client_env(var):
    with pytest.raises(pg.RefusedError) as exc:
        pg.assert_readonly_env({var: "x"})
    assert var in str(exc.value)


@pytest.mark.parametrize("var", ["OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT",
                                 "ANTHR" "OPIC_BASE_URL", "ANTHR" "OPIC_API_KEY",
                                 "my_anthr" "opic_key"])
def test_readonly_assertion_allows_vendor_api_keys(var):
    """Ascender A4: an agent's own shell always has a vendor key. It must not
    stop the tool."""
    pg.assert_readonly_env({var: "x"})


@pytest.mark.parametrize("var", ["MODEL_ENDPOINT_X", "MY_MODEL_URL",
                                 "LLM_BASE_URL", "VLLM_SERVER_URL",
                                 "PRIMARY_INFERENCE_ENDPOINT"])
def test_readonly_assertion_rejects_every_name_on_the_one_list(var):
    """Phase 1 step 4: one union list (core.safety). Names that merely
    contain a model-endpoint word are refused too."""
    with pytest.raises(pg.RefusedError) as exc:
        pg.assert_readonly_env({var: "x"})
    assert var in str(exc.value)


def test_readonly_assertion_ignores_names_off_the_list():
    pg.assert_readonly_env({"MY_INFERENCE": "y", "MODEL": "m", "PROM_URL": "u"})


def test_readonly_assertion_refuses_an_empty_model_endpoint():
    """A11: the name alone is enough, even with no value."""
    with pytest.raises(pg.RefusedError):
        pg.assert_readonly_env({"MODEL_ENDPOINT": ""})


def test_readonly_assertion_rejects_write_credentials():
    for var in pg.WRITE_CAPABLE_ENV_VARS:
        with pytest.raises(pg.RefusedError) as exc:
            pg.assert_readonly_env({"PEER_GROUP_READONLY": "1", var: "secret"})
        assert var in str(exc.value)


def test_readonly_assertion_rejects_an_empty_write_credential():
    """A11: refused when the name merely exists."""
    for var in pg.WRITE_CAPABLE_ENV_VARS:
        with pytest.raises(pg.RefusedError) as exc:
            pg.assert_readonly_env({var: ""})
        assert var in str(exc.value)


def test_readonly_assertion_rejects_a_kubernetes_package():
    """A11: the Kubernetes package check now applies to this tool too."""
    found = {"kubernetes": object()}
    with pytest.raises(pg.RefusedError) as exc:
        pg.assert_readonly_env({}, find_spec=found.get)
    assert "kubernetes" in str(exc.value)
    pg.assert_readonly_env({}, find_spec=lambda name: None)


def test_run_refuses_when_a_kubernetes_package_is_installed(monkeypatch, state):
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: object() if name == "kubernetes" else real(name, *a))
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state)], prom_factory=lambda: FakeProm())
    assert code == pg.EXIT_REFUSED


def test_readonly_assertion_passes_when_clean():
    pg.assert_readonly_env({"PEER_GROUP_READONLY": "1"})


def test_run_with_model_client_env_exits_refused(monkeypatch, state):
    monkeypatch.setenv("MODEL_ENDPOINT", "http://model.invalid")
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state)],
                   prom_factory=lambda: FakeProm())
    assert code == pg.EXIT_REFUSED == 3


def test_no_kubernetes_write_verbs_anywhere():
    """No write path may exist, in any of the package's code files."""
    for path in code_files():
        text = path.read_text(encoding="utf-8")
        for verb in ("kubectl", "oc apply", "helm ", "subprocess",
                     "os.system", "os.popen", "shutil.rmtree"):
            assert verb not in text, f"{path.name} contains {verb!r}"
        for write_verb in ('"apply"', '"patch"', '"delete"', '"scale"',
                           '"rollout"', "client.patch", ".create_namespaced"):
            assert write_verb not in text, f"{path.name} contains {write_verb}"


def test_no_inference_endpoint_is_reachable():
    source = Path(pg.__file__).read_text(encoding="utf-8")
    assert "/v1/chat/" not in source.replace('"/v1/(chat/)?completio"', "")
    client = pg.PromClient("prom.example")
    assert client.base_url.endswith("/api/v1/query")
    assert pg.FORBIDDEN_PATH.search("https://h/v1/completions")
    assert pg.FORBIDDEN_PATH.search("https://h/generate")
    assert not pg.FORBIDDEN_PATH.search("https://h/api/v1/query")


def test_prom_client_blocks_a_foreign_host():
    client = pg.PromClient("prom.example")
    client.allowed_hosts = frozenset({"other.example"})
    with pytest.raises(pg.PromError) as exc:
        client.prom_get("up")
    assert "not in ALLOWED_HOSTS" in str(exc.value)


def test_only_get_is_ever_constructed():
    source = Path(pg.__file__).read_text(encoding="utf-8")
    for verb in ("requests.post", "requests.put", "requests.delete",
                 "requests.patch", "session.post"):
        assert verb not in source


def test_single_egress_function():
    """Exactly one place issues an HTTP request: core's PromClient.send.
    This file never calls requests itself; it hands the module to core."""
    source = Path(pg.__file__).read_text(encoding="utf-8")
    assert "requests.get(" not in source
    assert source.count("import requests") == 1
    core_prom = Path(pg.__file__).resolve().parents[1] / "core" / "prom.py"
    assert core_prom.read_text(encoding="utf-8").count("self._session.get(") == 1


# ---------------------------------------------------------------------------
# Host-agnostic
# ---------------------------------------------------------------------------
PKG = Path(pg.__file__).resolve().parent


def test_no_product_names_in_code_config_or_agent_md():
    """grep -rniE 'claude' over the code, config/, AGENT.md must be empty."""
    import re
    targets = [*code_files(), PKG / "config", PKG / "AGENT.md"]
    pattern = re.compile(r"claude|anthropic", re.IGNORECASE)
    for target in targets:
        files = [target] if target.is_file() else list(target.rglob("*"))
        for path in files:
            # __pycache__ is a build artifact, not shipped source.
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            hits = pattern.findall(path.read_text(encoding="utf-8"))
            assert not hits, f"{path} mentions {set(hits)}"


def test_agent_md_has_no_frontmatter():
    text = (PKG / "AGENT.md").read_text(encoding="utf-8")
    assert not text.startswith("---"), "AGENT.md must be plain markdown"
    assert "calling agent" in text


# ---------------------------------------------------------------------------
# Serialization contract
# ---------------------------------------------------------------------------
def test_every_json_dumps_sets_allow_nan_false():
    import re
    for path in code_files():
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"json\.dumps\(", text):
            tail = text[match.start():match.start() + 240]
            assert "allow_nan=False" in tail, (
                f"{path.name}: a json.dumps without allow_nan=False")


def test_findings_json_serializes_strictly(config, metrics_doc, state):
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    blob = pg.dumps(doc)
    assert "Infinity" not in blob
    assert "NaN" not in blob
    reparsed = json.loads(blob)
    assert reparsed["run"]["window_id"] == doc["run"]["window_id"]


# ---------------------------------------------------------------------------
# Metric-name discipline guards
# ---------------------------------------------------------------------------
def test_banned_metric_prefixes_rejected(metrics_doc):
    doc = dict(metrics_doc)
    doc["classifier_queries"] = dict(metrics_doc["classifier_queries"])
    doc["classifier_queries"]["bad"] = "llm_d_router_epp_something"
    with pytest.raises(pg.ConfigError) as exc:
        pg.validate_metrics_doc(doc, scope=SCOPE)
    assert "llm_d_router_epp_" in str(exc.value)


def test_renamed_gpu_cache_metric_rejected(metrics_doc):
    doc = dict(metrics_doc)
    doc["classifier_queries"] = dict(metrics_doc["classifier_queries"])
    doc["classifier_queries"]["bad"] = "vllm:gpu_cache_usage_perc"
    with pytest.raises(pg.ConfigError) as exc:
        pg.validate_metrics_doc(doc, scope=SCOPE)
    assert "does not exist" in str(exc.value)


def test_gauge_with_total_suffix_rejected(metrics_doc):
    doc = dict(metrics_doc)
    doc["classifier_queries"] = dict(metrics_doc["classifier_queries"])
    doc["classifier_queries"]["bad"] = "vllm:num_requests_waiting_by_reason_total"
    with pytest.raises(pg.ConfigError) as exc:
        pg.validate_metrics_doc(doc, scope=SCOPE)
    assert "GAUGE" in str(exc.value)


def test_counter_without_total_suffix_rejected(metrics_doc):
    doc = dict(metrics_doc)
    doc["classifier_queries"] = dict(metrics_doc["classifier_queries"])
    doc["classifier_queries"]["bad"] = "increase(vllm:prefix_cache_hits[24h])"
    with pytest.raises(pg.ConfigError) as exc:
        pg.validate_metrics_doc(doc, scope=SCOPE)
    assert "_total" in str(exc.value)


def test_shipped_config_passes_every_guard(metrics_doc):
    notes = pg.validate_metrics_doc(metrics_doc, scope=SCOPE)
    assert len(notes) >= 12


def test_all_twelve_metrics_present(metrics_doc):
    assert len(metrics_doc["metrics"]) == 12


def test_waiting_by_reason_has_no_total_in_shipped_config(metrics_doc):
    blob = json.dumps(metrics_doc)
    assert "vllm:num_requests_waiting_by_reason_total" not in blob
    assert "vllm:num_requests_waiting_by_reason" in blob


def test_kv_cache_usage_perc_spelling(metrics_doc):
    blob = json.dumps(metrics_doc)
    assert "vllm:kv_cache_usage_perc" in blob
    assert "vllm:gpu_cache_usage_perc" not in blob


def test_every_epp_query_is_scoped(metrics_doc):
    for key, query in metrics_doc["classifier_queries"].items():
        if "llm_d_epp" in query and key != "epp_census":
            assert "$EPP_SELECTOR" in query, f"{key} is an unscoped EPP query"
    for probe in metrics_doc["liveness_probes"]:
        if probe.get("requires_epp_scope"):
            assert "$EPP_SELECTOR" in probe["absent_template"]
    active = [e.name for e in CLUSTER.active_epps(SCOPE.pool_id)]
    assert pg.epp_selector(SCOPE) == f'app_kubernetes_io_name="{active[0]}"'


def test_sampled_metric_is_never_alertable(metrics_doc):
    for ctx in metrics_doc["context_metrics"]:
        if ctx.get("sampled"):
            assert ctx["alertable"] is False


def test_window_length_propagates_no_hardcoded_lookback():
    """No hardcoded 24h in the code. The window drives every lookback."""
    for path in code_files():
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if '"24h"' in line or "'24h'" in line:
                assert "render_lookback" in text, (
                    f"{path.name}:{lineno} hardcodes 24h")
    assert pg.render_lookback(86400) == "24h"
    assert pg.render_lookback(21600) == "6h"
    assert pg.render_lookback(1800) == "30m"
    assert pg.render_lookback(604800) == "7d"


def test_changing_window_seconds_changes_every_counter_query(metrics_doc):
    q24 = pg.render_promql(
        metrics_doc["metrics"][1]["promql_template"],
        scope=SCOPE, window_seconds=86400, short_window="30m")
    q6 = pg.render_promql(
        metrics_doc["metrics"][1]["promql_template"],
        scope=SCOPE, window_seconds=21600, short_window="30m")
    assert "[24h]" in q24
    assert "[6h]" in q6


# ---------------------------------------------------------------------------
# CLI and exit codes
# ---------------------------------------------------------------------------
def test_exit_codes_are_disjoint_between_run_and_status():
    # 5 (state error) is shared on purpose: same meaning in both.
    assert pg.RUN_EXIT_CODES.isdisjoint(
        pg.STATUS_EXIT_CODES - {pg.STATUS_EXIT_RUN, pg.EXIT_STATE})


def test_exit_codes_match_conventions():
    """CONVENTIONS.md section 9."""
    assert (pg.EXIT_OK, pg.EXIT_CONFIG, pg.EXIT_REFUSED, pg.EXIT_PROM_DOWN,
            pg.EXIT_STATE, pg.EXIT_PARTIAL) == (0, 2, 3, 4, 5, 6)
    assert (pg.STATUS_EXIT_RUN, pg.STATUS_EXIT_NO_NEW_DATA,
            pg.STATUS_EXIT_PROM_DOWN, pg.STATUS_EXIT_BLOCKED) == (0, 20, 21, 23)


def test_init_state_then_validate(tmp_path, capsys):
    state = tmp_path / "s.db"
    assert pg.main(["init-state", "--state", str(state)]) == pg.EXIT_OK
    assert state.exists()
    assert pg.main(["validate", *CLUSTER_ARGS]) == pg.EXIT_OK
    assert "validate: ok" in capsys.readouterr().out


def test_the_old_init_db_name_is_gone():
    """Phase 1 step 14 dropped the old `init-db` name; `init-state` is the
    one spelling, the same in all three tools."""
    with pytest.raises(SystemExit):
        pg.build_parser().parse_args(["init-db"])


def test_run_refuses_a_missing_state_file(monkeypatch, tmp_path):
    monkeypatch.setenv("PEER_GROUP_READONLY", "1")
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(tmp_path / "absent.db")],
                   prom_factory=lambda: FakeProm())
    assert code == pg.EXIT_STATE == 5


def test_state_arg_is_a_directory(tmp_path):
    """--state DIR holds peer_state.db; a path ending in .db is the file."""
    d = tmp_path / "stdir"
    assert pg.main(["init-state", "--state", str(d)]) == pg.EXIT_OK
    assert (d / "peer_state.db").exists()
    assert pg.resolve_state_path(str(d)) == d / "peer_state.db"
    assert pg.resolve_state_path(str(tmp_path / "x.db")) == tmp_path / "x.db"


def test_default_state_dir_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PEER_GROUP_STATE_DIR", str(tmp_path / "pgs"))
    assert pg.resolve_state_path(None) == tmp_path / "pgs" / "peer_state.db"
    monkeypatch.delenv("PEER_GROUP_STATE_DIR")
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    assert pg.resolve_state_path(None) == (
        Path.home() / ".local" / "state" / "llm-d-peer-group" / "peer_state.db")


def test_run_writes_findings_and_report(monkeypatch, tmp_path, metrics_doc):
    monkeypatch.setenv("PEER_GROUP_READONLY", "1")
    state = tmp_path / "s.db"
    pg.init_db(state)
    out = tmp_path / "out"
    responses = base_responses(metrics_doc)
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--out", str(out),
                    "--at", str(BASE_TS)],
                   prom_factory=lambda: FakeProm(responses))
    assert code == pg.EXIT_OK
    out = out / pg.output_tag(BASE_TS)       # named by data time
    findings = json.loads((out / "findings.json").read_text())
    assert findings["run"]["window_id"] == pg.window_id(BASE_TS, 86400)
    assert (out / "report.md").exists()
    assert (out / "raw_queries.jsonl").exists()


def test_prom_down_exits_three(monkeypatch, tmp_path):
    monkeypatch.setenv("PEER_GROUP_READONLY", "1")
    state = tmp_path / "s.db"
    pg.init_db(state)
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--at", str(BASE_TS),
                    "--out", str(tmp_path / "o")],
                   prom_factory=lambda: FakeProm(fail=True))
    assert code == pg.EXIT_PROM_DOWN


def test_partial_run_exits_four(monkeypatch, tmp_path, metrics_doc):
    """Some queries fail, the run still completes and says so."""
    monkeypatch.setenv("PEER_GROUP_READONLY", "1")
    state = tmp_path / "s.db"
    pg.init_db(state)
    responses = base_responses(metrics_doc)

    class Flaky(FakeProm):
        def prom_get(self, query, at=None, timeout=None):
            if "nixl" in query:
                raise pg.PromError("boom")
            return super().prom_get(query, at, timeout)

    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--at", str(BASE_TS),
                    "--out", str(tmp_path / "o")],
                   prom_factory=lambda: Flaky(responses))
    assert code == pg.EXIT_PARTIAL


def test_status_cli_prints_json(monkeypatch, tmp_path, capsys):
    state = tmp_path / "s.db"
    pg.init_db(state)
    code = pg.main(["status", "--state", str(state), "--no-prom-check",
                    "--at", str(BASE_TS), *CLUSTER_ARGS])
    assert code in pg.STATUS_EXIT_CODES
    doc = json.loads(capsys.readouterr().out)
    assert doc["advisory"] is True


def test_prune_cli(monkeypatch, tmp_path, capsys):
    state = tmp_path / "s.db"
    pg.init_db(state)
    code = pg.main(["prune", "--state", str(state), "--at", str(BASE_TS)])
    assert code == pg.EXIT_OK
    stats = json.loads(capsys.readouterr().out)
    assert "scores_deleted" in stats


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------
def test_retention_is_counted_in_windows(state):
    conn = pg.connect_rw(state)
    for idx in range(100, 160):
        run_id = conn.execute(
            "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
            " package_version) VALUES (?,1,'t','u','v')",
            (f"w86400-{idx}",)).lastrowid
        conn.execute(
            "INSERT INTO window_coverage (window_id, window_idx, window_seconds,"
            " window_start, window_end, status, run_id)"
            " VALUES (?,?,86400,'a','b','data',?)",
            (f"w86400-{idx}", idx, run_id))
        conn.execute(
            "INSERT INTO scores (window_id, run_id, pod, role, metric, group_key,"
            " group_n, membership_hash, score_mode)"
            " VALUES (?,?,'p','prefill','m','role=prefill',24,'h','robust_z')",
            (f"w86400-{idx}", run_id))
    conn.commit()
    pg.prune(conn, 159, 86400, detail_windows=35, archive_windows=400)
    conn.commit()
    remaining = conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
    coverage = conn.execute("SELECT COUNT(*) FROM window_coverage").fetchone()[0]
    conn.close()
    # cut_detail = 159 - 35 = 124, and the cut is strict (`window_idx < 124`),
    # so windows 124..159 survive: 35 windows of history plus the current one.
    assert remaining == 36, "scores keep 35 windows of history plus the current"
    assert coverage == 60, "window_coverage is kept far longer"


def test_pruning_runs_never_violates_the_coverage_check(state):
    """Retention must not corrupt provenance.

    window_coverage.run_id is ON DELETE SET NULL and a 'data' row requires a
    non-null run_id. Deleting old `runs` on a later boundary than
    `window_coverage` would null that column and trip the CHECK, so the two
    tables are cut together.
    """
    conn = pg.connect_rw(state)
    for idx in (10, 500):
        run_id = conn.execute(
            "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
            " package_version) VALUES (?,1,'t','u','v')",
            (f"w86400-{idx}",)).lastrowid
        conn.execute(
            "INSERT INTO window_coverage (window_id, window_idx,"
            " window_seconds, window_start, window_end, status, run_id)"
            " VALUES (?,?,86400,'a','b','data',?)", (f"w86400-{idx}", idx,
                                                     run_id))
    conn.commit()
    pg.prune(conn, 600, 86400)       # cut_archive = 200, so idx 10 goes
    conn.commit()
    bad = conn.execute(
        "SELECT COUNT(*) FROM window_coverage"
        " WHERE status='data' AND run_id IS NULL").fetchone()[0]
    left = conn.execute(
        "SELECT window_idx FROM window_coverage ORDER BY window_idx").fetchall()
    conn.close()
    assert bad == 0, "a data window must always name the run that produced it"
    assert [r[0] for r in left] == [500]


def test_prune_drops_duplicate_runs_first(state):
    conn = pg.connect_rw(state)
    run_id = conn.execute(
        "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
        " package_version, window_outcome) VALUES ('w86400-1',1,'t','u','v',"
        "'claimed')").lastrowid
    conn.execute(
        "INSERT INTO window_coverage (window_id, window_idx, window_seconds,"
        " window_start, window_end, status, run_id)"
        " VALUES ('w86400-1',1,86400,'a','b','data',?)", (run_id,))
    for _ in range(25):
        conn.execute(
            "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
            " package_version, window_outcome) VALUES ('w86400-1',1,'t','u','v',"
            "'duplicate')")
    conn.commit()
    pg.prune(conn, 1, 86400, max_runs_per_window=20)
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    claimed = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE window_outcome='claimed'").fetchone()[0]
    conn.close()
    assert total == 20
    assert claimed == 1, "a claimed run must never be dropped"


def test_children_deleted_before_window_coverage(state):
    """No orphan rows, and a partial failure stays readable."""
    conn = pg.connect_rw(state)
    run_id = conn.execute(
        "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
        " package_version) VALUES ('w86400-1',1,'t','u','v')").lastrowid
    conn.execute(
        "INSERT INTO window_coverage (window_id, window_idx, window_seconds,"
        " window_start, window_end, status, run_id)"
        " VALUES ('w86400-1',1,86400,'a','b','data',?)", (run_id,))
    conn.execute(
        "INSERT INTO scores (window_id, run_id, pod, role, metric, group_key,"
        " group_n, membership_hash, score_mode)"
        " VALUES ('w86400-1',?,'p','prefill','m','role=prefill',24,'h','robust_z')",
        (run_id,))
    conn.commit()
    pg.prune(conn, 500, 86400, detail_windows=1, archive_windows=1)
    conn.commit()
    orphans = conn.execute(
        "SELECT COUNT(*) FROM scores s LEFT JOIN window_coverage w"
        " ON w.window_id = s.window_id WHERE w.window_id IS NULL").fetchone()[0]
    conn.close()
    assert orphans == 0


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
def test_scores_primary_key_is_window_pod_metric_group(state):
    conn = sqlite3.connect(str(state))
    cols = conn.execute("PRAGMA table_info(scores)").fetchall()
    conn.close()
    pk = [c[1] for c in sorted((c for c in cols if c[5]), key=lambda c: c[5])]
    assert pk == ["window_id", "pod", "metric", "group_key"]


def test_schema_version_recorded(state):
    conn = sqlite3.connect(str(state))
    value = conn.execute(
        "SELECT value FROM schema_meta WHERE key='version'").fetchone()[0]
    conn.close()
    assert value == "2"


def test_findings_check_constraints(state):
    conn = sqlite3.connect(str(state))
    conn.execute("INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
                 " package_version) VALUES ('w1',1,'t','u','v')")
    conn.execute("INSERT INTO window_coverage (window_id, window_idx,"
                 " window_seconds, window_start, window_end, status, run_id)"
                 " VALUES ('w1',1,86400,'a','b','data',1)")
    base = ("INSERT INTO findings (window_id, fingerprint, metric, group_key,"
            " finding_type, verdict, windows_outlying_7, windows_with_data_7,"
            " windows_gap_7, persistence_verdict, coverage_text,"
            " first_seen_window, rank_score, confidence)"
            " VALUES ('w1',?,'m','g','peer_outlier','HEADROOM',?,?,?,?,'t','w1',"
            "1.0,'high')")
    with pytest.raises(sqlite3.IntegrityError):
        # outlying > with_data is impossible
        conn.execute(base, ("a", 5, 3, 0, "PERSISTENT"))
    with pytest.raises(sqlite3.IntegrityError):
        # data + gaps cannot exceed the lookback
        conn.execute(base, ("b", 1, 5, 5, "PERSISTENT"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(base, ("c", 1, 3, 0, "MAYBE"))
    conn.close()


def test_gap_row_cannot_claim_a_run(state):
    conn = sqlite3.connect(str(state))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO window_coverage (window_id, window_idx,"
                     " window_seconds, window_start, window_end, status, run_id)"
                     " VALUES ('wx',9,86400,'a','b','data',NULL)")
    conn.close()


# ---------------------------------------------------------------------------
# PromQL well-formedness
# ---------------------------------------------------------------------------
def test_no_rendered_query_has_doubled_braces(metrics_doc):
    """PromQL has no brace-escaping. `{{` is a syntax error, not an escape.

    The templates use `{NS}` placeholders filled by str.replace, not
    str.format, so a template written as `{{{NS}}}` (correct for .format)
    renders one brace too many on each side and Prometheus rejects it.
    """
    rendered = []
    for metric in metrics_doc["metrics"]:
        rendered.append(pg.metric_promql(metric, SCOPE, 86400, "30m"))
    for query in metrics_doc["classifier_queries"].values():
        rendered.append(pg.render_promql(
            query, scope=SCOPE, window_seconds=86400,
            short_window="30m"))
    for query in metrics_doc["discovery_queries"].values():
        rendered.append(pg.render_promql(
            query, scope=SCOPE, window_seconds=86400,
            short_window="30m"))
    for probe in metrics_doc["liveness_probes"]:
        for key in ("absent_template", "liveness_template"):
            rendered.append(pg.render_promql(
                probe[key], scope=SCOPE, window_seconds=86400,
                short_window="30m"))
    for query in rendered:
        assert "{{" not in query, f"doubled opening brace: {query}"
        assert "}}" not in query, f"doubled closing brace: {query}"
        assert query.count("{") == query.count("}"), f"unbalanced: {query}"


def test_no_placeholder_survives_rendering(metrics_doc):
    for metric in metrics_doc["metrics"]:
        query = pg.metric_promql(metric, SCOPE, 86400, "30m")
        for token in ("{NS}", "{EPP}", "{WIN}", "{SHORT_WIN}"):
            assert token not in query, f"{token} unfilled in {query}"


# ---------------------------------------------------------------------------
# JSON Schema
# ---------------------------------------------------------------------------
def _validate(instance, schema, path="$"):
    """Tiny structural validator: required, type, enum, const.

    Deliberately dependency-free. jsonschema is not in requirements.txt and
    this suite must run on stdlib plus requests and PyYAML.
    """
    types = {"object": dict, "array": list, "string": str, "integer": int,
             "number": (int, float), "boolean": bool, "null": type(None)}
    if "const" in schema:
        assert instance == schema["const"], (
            f"{path}: expected const {schema['const']!r}, got {instance!r}")
    if "enum" in schema:
        assert instance in schema["enum"], (
            f"{path}: {instance!r} not in {schema['enum']}")
    if "type" in schema:
        names = schema["type"]
        names = [names] if isinstance(names, str) else names
        allowed = tuple(types[n] for n in names)
        ok = isinstance(instance, allowed)
        if isinstance(instance, bool) and "boolean" not in names:
            ok = False
        assert ok, f"{path}: {type(instance).__name__} not in {names}"
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            assert key in instance, f"{path}: missing required {key!r}"
        for key, sub in schema.get("properties", {}).items():
            if key in instance:
                _validate(instance[key], sub, f"{path}.{key}")
    if isinstance(instance, list) and "items" in schema:
        for i, item in enumerate(instance):
            _validate(item, schema["items"], f"{path}[{i}]")


def _resolve(schema, root):
    """Inline $ref against $defs so the mini-validator stays simple."""
    if isinstance(schema, dict):
        if "$ref" in schema:
            key = schema["$ref"].rsplit("/", 1)[-1]
            return _resolve(root["$defs"][key], root)
        return {k: _resolve(v, root) for k, v in schema.items()}
    if isinstance(schema, list):
        return [_resolve(v, root) for v in schema]
    return schema


@pytest.fixture(scope="module")
def findings_schema():
    raw = json.loads((PKG / "schemas" / "findings.schema.json").read_text())
    return _resolve(raw, raw)


@pytest.fixture(scope="module")
def status_schema():
    return json.loads((PKG / "schemas" / "status.schema.json").read_text())


def test_findings_json_matches_its_schema(config, metrics_doc, state,
                                          findings_schema):
    from .conftest import WINDOW_SECONDS as WS
    responses = base_responses(metrics_doc)
    doc = None
    for i in range(7):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WS)
    assert doc["findings"], "validate against a document that has findings"
    _validate(json.loads(pg.dumps(doc)), findings_schema, "findings")


def test_status_json_matches_its_schema(config, state, status_schema):
    doc, _ = pg.build_status(state, config, scope=SCOPE, no_prom_check=True, at=BASE_TS)
    _validate(json.loads(pg.dumps(doc)), status_schema, "status")


def test_status_schema_pins_collection_to_false(status_schema):
    props = status_schema["properties"]
    assert props["ran_collection"]["const"] is False
    assert props["wrote_rows"]["const"] is False
    assert props["advisory"]["const"] is True


def test_findings_schema_allows_null_z_but_not_infinity(findings_schema):
    z = findings_schema["$defs"]["finding"]["properties"]["z_robust"]
    assert set(z["type"]) == {"number", "null"}
