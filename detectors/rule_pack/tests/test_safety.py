"""The hard constraints, enforced by test rather than by documentation.

Four properties, each one structural:

  * read-only: no Kubernetes write verb, no shell-out, no write endpoint
  * no inference: no code path can reach a model endpoint
  * no self-scheduling: the process runs once and exits
  * host-agnostic: it names no host product

A comment promising any of these is worth nothing. Each test below either
greps the source or drives the real entry point.
"""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from .conftest import (CLUSTER_PATH, CONFIG_PATH, MODULE_CMD, PACKAGE_ROOT, RULES_DIR,
                       SCRIPT_PATH, code_files, module_env, run_rules)

SCRIPT_SOURCE = SCRIPT_PATH.read_text(encoding="utf-8")
SCRIPT_TREE = ast.parse(SCRIPT_SOURCE)

# The "never does X" checks read every code file of the tool, not only
# run_rules.py: __main__.py is the real entry point, and __init__.py runs on
# every import. SCRIPT_SOURCE and SCRIPT_TREE stay for the checks about
# run_rules.py's own shape (the one sleep, the HTTP client, the parser).
CODE_SOURCES = {p: p.read_text(encoding="utf-8") for p in code_files()}
CODE_TREES = {p: ast.parse(src, filename=str(p)) for p, src in CODE_SOURCES.items()}


def _all_nodes():
    """Every AST node of every code file, with the file it came from."""
    for path, tree in CODE_TREES.items():
        for node in ast.walk(tree):
            yield path, node


def _sources_with(text: str) -> list[str]:
    return [p.name for p, src in CODE_SOURCES.items() if text in src]


def test_the_code_checks_read_the_entry_point_too():
    """A check that reads only run_rules.py misses `python -m
    detectors.rule_pack`'s own file. Every code file must be read."""
    names = {p.name for p in CODE_SOURCES}
    assert {"run_rules.py", "__main__.py", "__init__.py"} <= names, names
    assert set(CODE_SOURCES) == set(package_py_files())


def _is_local_env(path: Path) -> bool:
    """A virtualenv or other hidden folder inside the package is local
    tooling, not package code. It is never shipped (see .gitignore)."""
    return any(part.startswith(".") for part in path.relative_to(PACKAGE_ROOT).parts)


def package_py_files() -> list[Path]:
    """Every Python file in the package except tests/ and hidden local
    folders such as .venv/."""
    return [
        p
        for p in sorted(PACKAGE_ROOT.rglob("*.py"))
        if "tests" not in p.parts and not _is_local_env(p)
    ]


# --------------------------------------------------------------------------- #
# Read-only: no shelling out
# --------------------------------------------------------------------------- #


def test_no_subprocess_module_used():
    """The script never shells out.

    The thing holding the Prometheus token must not be able to run
    arbitrary commands.

    Checked by AST rather than by text, because the script legitimately
    mentions the WORD `subprocess` in the config check that refuses
    `allow_subprocess: true`. Refusing to shell out and never importing the
    module are the same property; a plain grep cannot tell them apart.
    """
    imported: set[str] = set()
    for _, node in _all_nodes():
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    for banned in ("subprocess", "pty", "commands", "popen2", "shlex"):
        assert banned not in imported, f"the tool must not import {banned}"

    # And no call to a shell-out helper, however it was reached.
    for path, node in _all_nodes():
        if isinstance(node, ast.Attribute) and node.attr in {
            "system",
            "popen",
            "execv",
            "execve",
            "execvp",
            "spawnv",
            "run",
            "call",
            "check_output",
            "Popen",
        }:
            base = node.value
            name = base.id if isinstance(base, ast.Name) else None
            assert name not in {"os", "subprocess"}, (
                f"shell-out call os/subprocess.{node.attr} at {path.name}:{node.lineno}"
            )

    for banned in ("os.system", "os.popen", "pty.spawn", "shell=True"):
        assert not _sources_with(banned), f"{banned} must not appear: {_sources_with(banned)}"


def test_the_word_subprocess_appears_only_in_the_refusal():
    """Pin the one legitimate mention, so a future shell-out cannot hide
    behind "the test already allows that word"."""
    lines = [
        line.strip()
        for source in CODE_SOURCES.values()
        for line in source.splitlines()
        if "subprocess" in line and not line.strip().startswith("#")
    ]
    assert lines, "the config refusal should still be here"
    for line in lines:
        assert "allow_subprocess" in line or "never shells out" in line, line


def test_no_kubectl_or_oc_anywhere_in_the_script():
    for banned in ("kubectl", " oc ", "oc apply", "openshift-client"):
        assert not _sources_with(banned), f"{banned} must not appear: {_sources_with(banned)}"


def test_no_kubernetes_write_verb_in_the_script():
    """Not an exhaustive proof, but every verb that changes cluster state."""
    for verb in (
        "apply",
        "patch",
        "scale",
        "rollout",
        "delete",
        "drain",
        "cordon",
        "evict",
        "annotate",
        "label",
    ):
        for shape in (f"kubectl {verb}", f"oc {verb}", f'"{verb}"', f"'{verb}'"):
            if shape in (f'"{verb}"', f"'{verb}'"):
                continue  # too noisy as a bare string; the CLI shapes are the risk
            assert not _sources_with(shape), f"{shape} must not appear: {_sources_with(shape)}"


def test_the_only_imports_are_stdlib_plus_requests_and_yaml():
    """A dependency that can make an HTTP call is a dependency that can reach
    a model endpoint. Keep the surface tiny and auditable.

    The one other name is the shared plumbing in detectors/core, and only its
    modules (Phase 1 step 3). Core has its own scans: requests in prom.py
    only, no other HTTP client, no Kubernetes client."""
    imported: set[str] = set()
    detectors_modules: set[str] = set()
    for _, node in _all_nodes():
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
            detectors_modules.update(a.name for a in node.names if a.name.startswith("detectors"))
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
            if node.module.split(".")[0] == "detectors":
                detectors_modules.update(f"{node.module}.{a.name}" for a in node.names)
    allowed = {
        "requests",
        "yaml",
        "detectors",
        "annotations",  # from __future__
    } | set(sys.stdlib_module_names)
    assert imported <= allowed, f"unexpected imports: {sorted(imported - allowed)}"
    # And these three specifically are the only non-stdlib names.
    non_stdlib = imported - set(sys.stdlib_module_names) - {"annotations"}
    assert non_stdlib <= {"requests", "yaml", "detectors"}, non_stdlib
    # From detectors, only the shared core and this tool's own package
    # (__main__.py imports run_rules from it, and imports `detectors` itself
    # to check which checkout it came from). Never another tool.
    for name in detectors_modules:
        assert name == "detectors" or name.split(".")[:2] in (
            ["detectors", "core"], ["detectors", "rule_pack"]), name


def test_the_config_refuses_to_enable_shelling_out(tmp_path):
    """`allow_subprocess: true` is not a supported configuration. The script
    has no shell-out path, so honouring the flag would be a lie; refusing it
    at startup is the honest answer."""
    path = tmp_path / "prometheus.yaml"
    path.write_text(
        "url: https://prom.example/api/v1/query\nread_only: true\nallow_subprocess: true\n",
        encoding="utf-8",
    )
    with pytest.raises(run_rules.SafetyError) as info:
        run_rules.load_config(path)
    assert "never shells out" in str(info.value)


def test_the_config_refuses_read_only_false(tmp_path):
    """`read_only` is a one-way declaration. There is nothing to turn off."""
    path = tmp_path / "prometheus.yaml"
    path.write_text(
        "url: https://prom.example/api/v1/query\nread_only: false\n", encoding="utf-8"
    )
    with pytest.raises(run_rules.SafetyError) as info:
        run_rules.load_config(path)
    assert "read_only" in str(info.value)


def test_read_only_false_exits_three_through_the_cli(tmp_path, clean_env, capsys):
    path = tmp_path / "prometheus.yaml"
    path.write_text(
        "url: https://prom.example/api/v1/query\nread_only: false\n", encoding="utf-8"
    )
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(path), "--dry-run"]
    )
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_SAFETY == 3
    assert "startup safety check failed" in err


# --------------------------------------------------------------------------- #
# Read-only: the URL allowlist
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/admin/tsdb/delete_series",
        "/api/v1/admin/tsdb/clean_tombstones",
        "/-/reload",
        "/-/quit",
        "/api/v1/write",
        "/api/v2/remote_write",
    ],
)
def test_a_write_endpoint_is_refused_at_startup(path):
    with pytest.raises(run_rules.SafetyError) as info:
        run_rules.check_url_safety(f"https://prom.example{path}", run_rules.ALLOWED_PATHS)
    assert "allowlist" in str(info.value)


@pytest.mark.parametrize("path", sorted(run_rules.ALLOWED_PATHS))
def test_the_three_read_endpoints_are_allowed(path):
    run_rules.check_url_safety(f"https://prom.example{path}", run_rules.ALLOWED_PATHS)


def test_the_allowlist_is_read_endpoints_only():
    assert run_rules.ALLOWED_PATHS == {
        "/api/v1/query",
        "/api/v1/query_range",
        "/api/v1/status/buildinfo",
    }


def test_config_can_narrow_the_allowlist(tmp_path):
    """Subtracting is fine: a site that only wants /api/v1/query may say so."""
    path = tmp_path / "prometheus.yaml"
    path.write_text(
        "url: https://prom.example/api/v1/query\n"
        "read_only: true\n"
        "allowed_paths:\n"
        "  - /api/v1/query\n",
        encoding="utf-8",
    )
    config = run_rules.load_config(path)
    assert set(config.allowed_paths) == {"/api/v1/query"}


def test_config_cannot_widen_the_allowlist(tmp_path):
    """Adding a path would be a config that turns a read-only tool into a
    write tool. The built-in allowlist is a ceiling, and exceeding it is a
    loud refusal rather than a silent trim -- a silently-dropped entry would
    leave the operator believing the write path was enabled."""
    path = tmp_path / "prometheus.yaml"
    path.write_text(
        "url: https://prom.example/api/v1/query\n"
        "read_only: true\n"
        "allowed_paths:\n"
        "  - /api/v1/query\n"
        "  - /api/v1/admin/tsdb/delete_series\n",
        encoding="utf-8",
    )
    with pytest.raises(run_rules.SafetyError) as info:
        run_rules.load_config(path)
    assert "/api/v1/admin/tsdb/delete_series" in str(info.value)
    assert "outside the built-in allowlist" in str(info.value)


def test_a_non_allowlisted_path_exits_three_through_the_cli(tmp_path, clean_env, capsys):
    path = tmp_path / "prometheus.yaml"
    path.write_text(
        "url: https://prom.example/api/v1/admin/tsdb/delete_series\nread_only: true\n",
        encoding="utf-8",
    )
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(path), "--token-file", str(path)]
    )
    assert code == run_rules.EXIT_SAFETY == 3
    assert "allowlist" in capsys.readouterr().err


def test_plain_http_to_a_remote_host_is_refused():
    with pytest.raises(run_rules.SafetyError) as info:
        run_rules.check_url_safety("http://prom.example/api/v1/query", run_rules.ALLOWED_PATHS)
    assert "https" in str(info.value)


def test_plain_http_to_localhost_is_allowed():
    """A port-forward is the normal way to reach this read-only, and it is
    http by definition."""
    run_rules.check_url_safety("http://localhost:9090/api/v1/query", run_rules.ALLOWED_PATHS)
    run_rules.check_url_safety("http://127.0.0.1:9090/api/v1/query", run_rules.ALLOWED_PATHS)


@pytest.mark.parametrize("scheme", ["file", "ftp", "gopher", "unix"])
def test_a_non_http_scheme_is_refused(scheme):
    with pytest.raises(run_rules.SafetyError):
        run_rules.check_url_safety(f"{scheme}://somewhere/api/v1/query", run_rules.ALLOWED_PATHS)


def test_the_client_only_ever_gets_query_and_buildinfo():
    """Grep the client for HTTP verbs. Anything beyond GET, or any URL built
    outside the allowlist, would be a new outbound path. POST is refused too:
    CONVENTIONS.md section 2 is GET only, not even as a probe."""
    start = SCRIPT_SOURCE.index("class PromClient")
    end = SCRIPT_SOURCE.index("def _backoff_wait")
    body = SCRIPT_SOURCE[start:end]
    for verb in ("post(", "put(", "delete(", "patch(", '"POST"', '"PUT"', '"DELETE"', '"PATCH"'):
        assert verb not in body, f"PromClient must not use {verb}"


# --------------------------------------------------------------------------- #
# No inference requests
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "name",
    [
        "MY_INFERENCE_ENDPOINT",
        "SOME_MODEL_URL",
        "TEAM_MODEL_ENDPOINT",
        "LLM_BASE_URL",
        "VLLM_SERVER_URL",
        # From the shared list (A11): the other two tools refused it.
        "MY_INFERENCE_URL",
    ],
)
def test_an_inference_env_var_is_detected(name):
    assert run_rules.find_inference_env_vars({name: "x"}) == [name]


@pytest.mark.parametrize(
    "name",
    [
        "PROM_TOKEN",
        "KUBECONFIG",
        "PATH",
        "HOME",
        "PROMETHEUS_URL",
        # Vendor API-key names are not refused (Ascender A4): the calling
        # agent's own shell always carries one.
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
    ],
)
def test_an_unrelated_env_var_is_not_flagged(name):
    assert run_rules.find_inference_env_vars({name: "x"}) == []


def test_the_env_var_list_is_provider_neutral():
    """The property being protected is "cannot reach a model endpoint", which
    is vendor-independent. No vendor name is in the list at all: the calling
    agent's shell always has a vendor API key, and refusing on it would stop
    every scheduled run (Ascender A4)."""
    patterns = set(run_rules.INFERENCE_ENV_PATTERNS)
    assert not any(v in p for p in patterns for v in ("OPENAI", "ANTHROPIC"))
    assert any("MODEL" in p for p in patterns)
    assert any("INFERENCE" in p for p in patterns)
    assert len(patterns) >= 4, patterns


def test_startup_refuses_to_run_with_a_model_endpoint_configured(clean_env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MODEL_ENDPOINT", "https://maple.internal/v1/chat/completions")
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH), "--dry-run"]
    )
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_SAFETY == 3
    assert "MODEL_ENDPOINT" in err
    assert "never sends inference requests" in err


def test_the_dry_run_path_also_refuses(clean_env, monkeypatch, capsys):
    """--dry-run sends no queries, but it must still refuse. "It would not
    have called anything this time" is not a safety property."""
    monkeypatch.setenv("LLM_BASE_URL", "http://model.invalid")
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH), "--dry-run"]
    )
    capsys.readouterr()
    assert code == run_rules.EXIT_SAFETY


def test_a_vendor_api_key_does_not_block_startup(clean_env, monkeypatch, capsys):
    """An agent's own shell always has a vendor API key. It must not stop the
    tool (Ascender A4); MODEL_ENDPOINT and friends still do."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-real")
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH), "--dry-run"]
    )
    capsys.readouterr()
    assert code != run_rules.EXIT_SAFETY
    assert code == run_rules.EXIT_OK


def test_the_fixture_path_also_refuses(clean_env, monkeypatch, fixtures_dir, capsys):
    monkeypatch.setenv("TEAM_MODEL_ENDPOINT", "http://model.invalid")
    code = run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
        ]
    )
    capsys.readouterr()
    assert code == run_rules.EXIT_SAFETY


def test_no_schema_field_can_produce_an_http_call_to_a_model_endpoint():
    """Structural. Every field in the rule schema is either a PromQL string
    that goes to the Prometheus client, or inert metadata. There is no field
    holding a URL, a method, a body, or a header."""
    fields = run_rules.Rule.__dataclass_fields__.keys()
    for name in fields:
        lowered = name.lower()
        for forbidden in ("url", "endpoint", "method", "header", "body", "payload", "host", "post"):
            assert forbidden not in lowered, f"rule field {name!r} looks like an HTTP knob"


def test_the_only_url_in_the_whole_pack_comes_from_config():
    """A rule file must not be able to name a host. If it could, a rule edit
    would be enough to make this package talk to a model."""
    for path in sorted(RULES_DIR.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        for scheme in ("http://", "https://"):
            assert scheme not in text, f"{path.name} contains a URL"


def test_no_rule_query_mentions_an_inference_path():
    for rule in run_rules.load_rules(RULES_DIR):
        blob = " ".join(rule.all_queries_including_guards_and_corroborate()).lower()
        for forbidden in ("/v1/chat", "/v1/completions", "/generate", "/v1/embeddings"):
            assert forbidden not in blob


# --------------------------------------------------------------------------- #
# Token handling
# --------------------------------------------------------------------------- #


def test_the_token_never_appears_in_the_verdicts_file(tmp_path, clean_env, fixtures_dir, capsys):
    secret = "prom-token-abcdef0123456789"
    (tmp_path / "token").write_text(secret, encoding="utf-8")
    out = tmp_path / "verdicts.json"
    run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
            "--token-file",
            str(tmp_path / "token"),
            "--out",
            str(out),
            "--no-state",
        ]
    )
    captured = capsys.readouterr()
    assert secret not in out.read_text(encoding="utf-8")
    assert secret not in captured.out
    assert secret not in captured.err


def test_the_token_is_scrubbed_from_log_records(caplog):
    secret = "prom-token-abcdef0123456789"
    run_rules.LOG.addFilter(run_rules.ScrubFilter(secret))
    try:
        with caplog.at_level("INFO", logger="llm-d-rule-pack"):
            run_rules.LOG.info("request failed with token %s in the url", secret)
        assert secret not in caplog.text
        assert "***" in caplog.text
    finally:
        run_rules.LOG.filters.clear()


def test_scrub_is_a_no_op_on_an_empty_secret():
    assert run_rules.scrub("nothing to hide", "") == "nothing to hide"


def test_no_secret_is_committed_in_the_config():
    """Looks for a VALUE, not a word.

    The config's comments legitimately discuss bearer tokens in order to say
    that none is stored there, so the check has to be on assignments: any
    key whose name smells of a credential must have no value.
    """
    import yaml

    text = CONFIG_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    for key, value in data.items():
        if any(word in key.lower() for word in ("token", "password", "secret", "key", "auth")):
            assert not value, f"config assigns a value to {key!r}"
    # And no JWT or OpenAI-style key literal anywhere, comments included.
    for shape in ("eyJ", "sk-", "Bearer ey", "-----BEGIN"):
        assert shape not in text, f"config contains something shaped like a secret: {shape!r}"


def test_the_config_documents_where_the_token_comes_from():
    """A config with no token needs to say how one is supplied, or the first
    operator to read it will add one inline."""
    text = CONFIG_PATH.read_text(encoding="utf-8").lower()
    assert "--token-file" in text
    assert "prom_token" in text
    assert "never written here" in text


def test_a_missing_token_file_is_a_safety_error(tmp_path):
    with pytest.raises(run_rules.SafetyError) as info:
        run_rules.resolve_token(tmp_path / "nope")
    assert "not found" in str(info.value)


def test_a_missing_token_blocks_a_real_run(tmp_path, clean_env, prom_url_env, monkeypatch, capsys):
    """No token means no run. Falling back to unauthenticated would silently
    change which Prometheus this talks to."""
    monkeypatch.delenv("PROM_TOKEN", raising=False)
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH)]
    )
    assert code == run_rules.EXIT_SAFETY
    assert "READ token" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# No self-scheduling
# --------------------------------------------------------------------------- #

SCHED_WORDS = (
    "APScheduler",
    "apscheduler",
    "BackgroundScheduler",
    "crontab",
    "croniter",
    "systemd",
    "OnCalendar",
    "schedule.every",
    "threading.Timer",
    "sched.scheduler",
    "asyncio.sleep",
    "signal.alarm",
    "setInterval",
    "launchd",
    "LaunchAgents",
    "watchdog.observers",
    "inotify",
)


@pytest.mark.parametrize("word", SCHED_WORDS)
def test_no_scheduler_machinery_anywhere_in_the_package(word):
    for path in package_py_files():
        text = path.read_text(encoding="utf-8")
        assert word not in text, f"{path} mentions {word}"


def test_no_scheduler_machinery_in_the_rule_files():
    for path in sorted(RULES_DIR.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        for word in SCHED_WORDS:
            assert word not in text, f"{path.name} mentions {word}"


def test_there_is_exactly_one_sleep_and_it_is_retry_backoff():
    """Not "no sleep at all" -- a retry needs one. The property that matters
    is that no sleep sits in a loop that re-does the work.

    So: exactly one sleep call site, inside _backoff_wait, which is called
    only from the retry path of a single in-flight HTTP request.
    """
    sleeps = [
        (path, node)
        for path, node in _all_nodes()
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "sleep"
    ]
    assert len(sleeps) == 1, f"expected one sleep, found {len(sleeps)}"
    assert sleeps[0][0] == SCRIPT_PATH, "the only sleep must be in run_rules.py"
    sleeps = [node for _, node in sleeps]

    backoff = next(
        node
        for node in ast.walk(SCRIPT_TREE)
        if isinstance(node, ast.FunctionDef) and node.name == "_backoff_wait"
    )
    assert sleeps[0].lineno in range(backoff.lineno, backoff.end_lineno + 1), (
        "the only sleep must live in _backoff_wait"
    )

    callers = {
        node.lineno
        for node in ast.walk(SCRIPT_TREE)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_backoff_wait"
    }
    assert len(callers) == 1, "_backoff_wait must have exactly one call site"
    start = SCRIPT_SOURCE.index("class PromClient")
    end = SCRIPT_SOURCE.index("def _backoff_wait")
    client_lines = range(
        SCRIPT_SOURCE[:start].count("\n") + 1, SCRIPT_SOURCE[:end].count("\n") + 1
    )
    assert callers.pop() in client_lines, "the only caller must be the HTTP client's retry"


def test_no_unbounded_loop_in_the_script():
    """`while True` is how a one-shot tool becomes a daemon."""
    for path, node in _all_nodes():
        if isinstance(node, ast.While):
            assert not (
                isinstance(node.test, ast.Constant) and node.test.value is True
            ), f"unbounded while loop at {path.name}:{node.lineno}"


def test_no_daemon_thread_or_fork():
    for banned in ("daemon=True", "os.fork", "setDaemon", "multiprocessing", "Process("):
        assert not _sources_with(banned), f"{banned} must not appear: {_sources_with(banned)}"


def test_the_process_exits_after_one_run(tmp_path, clean_env, fixtures_dir):
    """Behavioural, not structural: invoke the script as a real subprocess
    with a timeout. A tool that scheduled itself would still be alive.

    This test shells out; the SCRIPT is what must not, and does not.
    """
    import os

    env = {k: v for k, v in os.environ.items() if not run_rules.find_inference_env_vars({k: v})}
    env["PROM_TOKEN"] = "test-token-not-a-real-credential"
    completed = subprocess.run(
        [
            *MODULE_CMD,
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
            "--out",
            str(tmp_path / "verdicts.json"),
            "--no-state",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env=module_env(env),
    )
    assert completed.returncode in {0, 6, 7}, completed.stderr
    assert (tmp_path / "verdicts.json").is_file()


@pytest.mark.parametrize(
    "flag",
    ["--every", "--interval", "--schedule", "--daemon", "--watch", "--repeat", "--cron"],
)
def test_the_cli_rejects_every_scheduling_flag(flag):
    """When to run is the calling agent's decision, always. Accepting any of
    these -- even as a no-op -- would move that decision into the package."""
    for subcommand in ("run", "status", "lint"):
        with pytest.raises(SystemExit) as info:
            run_rules.build_parser().parse_args([subcommand, flag, "5m"])
        assert info.value.code == 2


def test_no_scheduling_flag_is_even_defined():
    parser_source = SCRIPT_SOURCE[SCRIPT_SOURCE.index("def build_parser") :]
    for flag in ("--every", "--interval", "--schedule", "--daemon", "--watch"):
        # The epilog names them to say they are absent; the add_argument calls
        # must not.
        assert f'p.add_argument("{flag}"' not in parser_source
        assert f'add_argument("{flag}"' not in parser_source


def test_the_help_text_says_when_to_run_is_the_callers_decision():
    help_text = run_rules.build_parser().format_help()
    assert "calling agent's decision" in help_text
    assert "never schedules itself" in help_text


# --------------------------------------------------------------------------- #
# Host independence
# --------------------------------------------------------------------------- #


def test_the_script_runs_from_any_working_directory(tmp_path, clean_env, fixtures_dir):
    """Defaults are resolved against the package root, not the cwd."""
    import os

    env = {k: v for k, v in os.environ.items() if not run_rules.find_inference_env_vars({k: v})}
    env["PROM_TOKEN"] = "test-token-not-a-real-credential"
    completed = subprocess.run(
        [
            *MODULE_CMD,
            "lint",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        env=module_env(env),
    )
    assert completed.returncode == 0, completed.stderr
    assert "lint ok: 39 rules" in completed.stdout


def test_the_script_names_no_host_product():
    """No host-specific identifier in the script, the config, or the rules."""
    targets = [SCRIPT_PATH, CONFIG_PATH, *sorted(RULES_DIR.glob("*.yaml"))]
    for path in targets:
        lowered = path.read_text(encoding="utf-8").lower()
        for word in ("claude", "anthropic", "openai", "gpt", "gemini", "langchain", "copilot"):
            assert word not in lowered, f"{path.name} mentions {word!r}"


def test_no_host_directory_is_referenced_from_the_script():
    for pattern in (".claude", "skills/", ".cursor", ".vscode", "SKILL.md", "CLAUDE.md"):
        assert not _sources_with(pattern), f"{_sources_with(pattern)} references {pattern}"


def test_no_package_python_file_references_a_host_directory():
    for path in package_py_files():
        text = path.read_text(encoding="utf-8")
        for pattern in (".claude", "skills/", "SKILL.md"):
            assert pattern not in text, f"{path} references {pattern}"


def test_the_grep_for_claude_over_the_code_config_and_agent_md_is_empty():
    """The literal check from the brief: `grep -rniE 'claude'` over the code,
    config/ and AGENT.md must return nothing."""
    files = [*code_files(), *(p for p in sorted((PACKAGE_ROOT / "config").rglob("*"))
                              if p.is_file())]
    agent_md = PACKAGE_ROOT / "AGENT.md"
    if agent_md.is_file():
        files.append(agent_md)
    hits = []
    for path in files:
        if path.suffix == ".pyc" or "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if re.search("claude", line, re.IGNORECASE):
                hits.append(f"{path}:{number}: {line.strip()}")
    assert hits == [], "\n".join(hits)


def test_host_product_names_appear_nowhere_in_the_package():
    """The mirror of the AGENT.md portability test. That one checks the
    portable files have no host name; this one checks the host names did not
    spread anywhere new.

    INFERENCE_ENV_PATTERNS used to name vendors; it no longer does (Ascender
    A4), so there is no exemption.
    """
    offenders = []
    for path in sorted(PACKAGE_ROOT.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".md", ".yaml", ".yml"}:
            continue
        parts = path.parts
        if "tests" in parts or ".venv" in parts:
            continue
        for line_no, line in enumerate(
            path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1
        ):
            lowered = line.lower()
            for word in ("claude", "anthropic", "openai", "langchain"):
                if word not in lowered:
                    continue
                offenders.append((str(path), line_no, word))
    assert offenders == [], offenders


def test_the_script_names_no_vendor_at_all():
    """INFERENCE_ENV_PATTERNS no longer names vendors (Ascender A4), so the
    script has no vendor mention anywhere."""
    lines = SCRIPT_PATH.read_text(encoding="utf-8").splitlines()
    hits = [
        (i, line)
        for i, line in enumerate(lines)
        if any(w in line.lower() for w in ("claude", "anthropic", "openai"))
    ]
    assert hits == [], hits


def test_the_literal_grep_for_claude_over_the_portable_files_is_empty():
    """`grep -rniE 'claude'` over the code, config/, rules/ and AGENT.md
    returns nothing. The brief's literal check, kept as its own test."""
    targets = [PACKAGE_ROOT / "AGENT.md", PACKAGE_ROOT / "README.md", *code_files()]
    for folder in ("config", "rules"):
        targets.extend(
            p for p in (PACKAGE_ROOT / folder).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts  # .pyc files embed the checkout path
        )
    for path in targets:
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        assert "claude" not in text, path


def test_prom_url_env_overrides_the_config_file(monkeypatch):
    """PROM_URL works here the same way it does in peer-group and headroom-ledger."""
    from detectors.rule_pack import run_rules

    monkeypatch.setenv("PROM_URL", "https://thanos.example.com/api/v1/query")
    from pathlib import Path

    cfg = Path(run_rules.__file__).resolve().parent / "config" / "prometheus.yaml"
    assert run_rules.load_config(cfg).url == "https://thanos.example.com"
