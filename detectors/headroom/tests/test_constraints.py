"""§14.7. The hard constraints, enforced in code rather than promised in prose.

Every assertion in this module is about a capability the package must not
have. That is a deliberately different kind of test from the rest of the
suite: the others check that the right number comes out, these check that a
wrong ACTION is impossible.

The distinction matters because the usual mitigations do not survive. A
comment saying "read-only" is not read by the interpreter. A code review
catches the obvious version and not the one three call-frames down. An
operator running this against production has no way to audit either. So the
properties are made structural: no Kubernetes client is importable, there is
exactly one allowed host, no POST/PUT/PATCH/DELETE call exists anywhere, and
no model may hold a cost constant of its own.

A note on scope. These scans deliberately skip `tests/`. Tests need
`subprocess` to prove things about a clean interpreter.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest


from .conftest import COST_MODEL, PKG, package_files, package_py_files


def _trees():
    for path in package_py_files():
        yield path, ast.parse(path.read_text())


# ─────────────────────────────────────────────────────────────────────────────
# Read-only. No Kubernetes write verb exists anywhere.
# ─────────────────────────────────────────────────────────────────────────────

# The mutating verbs, as they appear in the client libraries and in kubectl.
# `get`, `list`, and `watch` are absent from this list on purpose: they are
# read verbs. `watch` is banned separately, as a scheduler, not as a write.
WRITE_VERBS = (
    "create_namespaced", "patch_namespaced", "replace_namespaced",
    "delete_namespaced", "create_cluster_custom_object",
    "patch_cluster_custom_object", "delete_collection_namespaced",
    "kubectl apply", "kubectl patch", "kubectl edit", "kubectl delete",
    "kubectl scale", "kubectl rollout", "kubectl annotate", "kubectl label",
    "oc apply", "oc patch", "oc rollout", "oc scale", "oc delete",
)


def test_no_kubernetes_write_verb_appears_anywhere():
    """Not in code, not in docs, not in a commented-out example.

    Documentation is the real risk here, not code. Nobody is going to
    accidentally call `patch_namespaced_deployment` from a metrics reader. But
    an AGENT.md that says "then run `kubectl scale deploy/... --replicas=18`"
    gets pasted into a terminal by the first person who reads it, and the
    package's read-only guarantee was never the thing stopping them.

    The recommended actions in this package are therefore always expressed as
    a change for a HUMAN to apply, never as a command to run.
    """
    offences: list[str] = []
    for path in package_files():
        text = path.read_text()
        for n, line in enumerate(text.splitlines(), 1):
            low = line.lower()
            for verb in WRITE_VERBS:
                if verb in low:
                    offences.append(f"{path.name}:{n}: {line.strip()[:100]}")
    assert not offences, f"Kubernetes write verbs found: {offences}"


def test_no_kubernetes_client_is_imported_or_importable():
    """Two separate claims, and the second is the one that matters.

    Not importing it is a property of this code. Not having it installed is a
    property of the environment, and preflight asserts it at run time — so a
    future contributor who adds the dependency gets a refusal on the next run
    rather than a quiet new capability.
    """
    from detectors.headroom import headroom

    assert headroom.KUBE_MODULES == (
        "kubernetes", "openshift", "kubernetes_asyncio")

    for path, tree in _trees():
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                root = name.split(".")[0]
                assert root not in headroom.KUBE_MODULES, (
                    f"{path.name} imports {name}"
                )

    # And preflight refuses to run if one is merely installed.
    import importlib.util

    for mod in headroom.KUBE_MODULES:
        assert importlib.util.find_spec(mod) is None, (
            f"{mod} is installed in this environment. Preflight assertion 1 "
            f"would refuse the run, which is correct — but it means this test "
            f"environment is not the one the package is designed for."
        )


def test_the_package_sends_no_mutating_http_requests():
    """GET only. No POST, PUT, PATCH, or DELETE anywhere in the package.

    An earlier version sent an admin delete-series POST as a "probe" that it
    expected to be refused. With an over-scoped token that probe would have
    deleted data, so it was removed. This test keeps it from coming back.
    """
    from detectors.headroom import promql

    calls: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            attr = getattr(node.func, "attr", None)
            if attr in ("post", "put", "patch", "delete", "request"):
                owner = getattr(getattr(node.func, "value", None), "id", "")
                calls.append(f"{path.name}:{node.lineno}: {owner}.{attr}")

    assert calls == [], f"mutating HTTP call found: {calls}"
    assert not hasattr(promql, "raw_post")


# ─────────────────────────────────────────────────────────────────────────────
# Never send an inference request.
# ─────────────────────────────────────────────────────────────────────────────

INFERENCE_PATHS = (
    "/v1/completions", "/v1/chat/completions", "/v1/embeddings",
    "/generate", "/v1/models", "/tokenize", "/detokenize",
)
INFERENCE_LIBS = ("openai", "anthropic", "transformers", "vllm",
                  "litellm", "tiktoken", "huggingface_hub")


def test_no_code_path_can_reach_a_model_endpoint():
    """The paths, the libraries, and the environment variables, separately.

    An inference request from a metrics reader would cost money, consume
    capacity on a cluster already at 17 req/s, and — worst — pollute the very
    counters the ledger is reading. The reading would then include the
    reader's own traffic.
    """
    from detectors.headroom import headroom

    offences: list[str] = []
    for path in package_files():
        text = path.read_text()
        for needle in INFERENCE_PATHS:
            if needle in text:
                offences.append(f"{path.name}: {needle}")
    assert not offences, f"inference endpoint paths found: {offences}"

    for path, tree in _trees():
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] not in INFERENCE_LIBS, (
                    f"{path.name} imports {name}; this package reads metrics "
                    f"and never talks to a model"
                )

    # And preflight refuses to start if the environment is even CONFIGURED
    # for inference, because that configuration is evidence that whoever set
    # this up believes the job talks to a model.
    # One pattern list shared by all three detectors (detectors.core.safety,
    # Ascender A4/A11). It keeps every name that could point at the model.
    from detectors.core import safety as core_safety

    assert headroom.INFERENCE_VAR_PATTERNS == core_safety.INFERENCE_ENV_PATTERNS
    for name in ("MODEL_ENDPOINT", "INFERENCE_URL", "model_endpoint",
                 "MY_MODEL_ENDPOINT_X", "INFERENCE_ENDPOINT", "MODEL_URL",
                 "LLM_BASE_URL", "VLLM_SERVER_URL"):
        assert headroom._is_inference_var(name), name
    # Vendor API keys are not refused (Ascender A4): the calling agent's own
    # shell always has one.
    for name in ("PROM_URL", "PROM_TOKEN", "HOME", "MODEL_NAME",
                 "OPENAI_API_KEY", "OPENAI_BASE_URL", "AZURE_OPENAI_KEY",
                 "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"):
        assert not headroom._is_inference_var(name), name


@pytest.mark.parametrize("var", ["KUBE_TOKEN", "KUBECONFIG_WRITE",
                                 "OC_TOKEN_ADMIN"])
def test_preflight_refuses_write_capable_cluster_credentials(monkeypatch, var):
    """CONVENTIONS §2: a write-capable credential in reach is a refusal."""
    from detectors.headroom import headroom
    from detectors.headroom import promql

    from detectors.headroom.errors import PreflightError

    monkeypatch.setenv("PROM_URL", "https://prometheus.test:9090")
    monkeypatch.setenv(var, "x")
    promql.set_allowlist({"prometheus.test:9090"})
    with pytest.raises(PreflightError) as exc:
        headroom.preflight()
    assert var in str(exc.value)


def test_preflight_refuses_an_inference_shaped_environment(monkeypatch):
    """Named, with a reason, rather than ignored.

    The variable being set does not by itself make a request happen. Refusing
    anyway is the right call: it is a cheap, specific signal that the
    deployment's intent and this package's design disagree, and that is worth
    stopping for.
    """
    from detectors.headroom import headroom
    from detectors.headroom import promql

    from detectors.headroom.errors import PreflightError

    monkeypatch.setenv("PROM_URL", "https://prometheus.test:9090")
    monkeypatch.setenv("MODEL_ENDPOINT", "http://model.invalid")
    promql.set_allowlist({"prometheus.test:9090"})

    with pytest.raises(PreflightError) as exc:
        headroom.preflight()
    text = str(exc.value)
    assert "MODEL_ENDPOINT" in text
    assert "never reach an inference endpoint" in text
    assert "Unset it" in text, "the refusal must say what to do about it"


def test_preflight_allows_vendor_api_keys(monkeypatch):
    """Ascender A4: an agent's own shell always has a vendor API key. It must
    not stop preflight."""
    from detectors.headroom import headroom
    from detectors.headroom import promql

    monkeypatch.setenv("PROM_URL", "https://prometheus.test:9090")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-a-real-key")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    promql.set_allowlist({"prometheus.test:9090"})

    checks = headroom.preflight()
    assert checks["no_inference_config"] is True


# ─────────────────────────────────────────────────────────────────────────────
# No subprocess, no shelling out, no code execution.
# ─────────────────────────────────────────────────────────────────────────────

def test_no_subprocess_or_exec_in_the_shipped_package():
    """Shelling out would route around every other constraint here.

    `subprocess.run(["kubectl", "scale", ...])` satisfies "no kube client
    imported" and "no write verb called" while doing the thing both rules
    exist to prevent. So the capability is removed rather than the specific
    misuse forbidden.

    Scoped to the shipped package: `tests/` uses subprocess deliberately, to
    prove facts about a clean interpreter that cannot be proven from inside
    this one.
    """
    banned_modules = {"subprocess", "os.system", "pty", "popen2",
                      "commands", "multiprocessing", "ctypes"}
    banned_calls = {"eval", "exec", "compile", "__import__"}
    banned_attrs = {"system", "popen", "spawnl", "spawnv", "execv", "execvp",
                    "fork", "forkpty"}

    offences: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in banned_modules:
                        offences.append(f"{path.name}:{node.lineno}: "
                                        f"import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in banned_modules:
                    offences.append(f"{path.name}:{node.lineno}: "
                                    f"from {node.module}")
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in banned_calls:
                    offences.append(f"{path.name}:{node.lineno}: "
                                    f"{node.func.id}()")
                if isinstance(node.func, ast.Attribute):
                    owner = getattr(node.func.value, "id", "")
                    if owner == "os" and node.func.attr in banned_attrs:
                        offences.append(f"{path.name}:{node.lineno}: "
                                        f"os.{node.func.attr}()")

    assert not offences, f"code-execution paths found: {offences}"


def test_the_arithmetic_replay_parses_rather_than_executes():
    """Restated here because it is a constraint, not just a feature.

    The strings being replayed are built from fetched metric values. Any
    code-execution path over them is a remote-code-execution path, with the
    metrics backend as the attacker. The replay walks an AST instead, and
    refuses anything that is not arithmetic.
    """
    from detectors.headroom import headroom

    assert headroom._eval_substituted("2 + 3 * 4") == 14
    for hostile in ("__import__('os').system('id')",
                    "open('/etc/passwd').read()",
                    "(1).__class__.__mro__",
                    "lambda: 1",
                    "[x for x in range(3)]",
                    "f'{1}'"):
        assert headroom._eval_substituted(hostile) is None, (
            f"{hostile!r} was evaluated"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Exactly one allowed host.
# ─────────────────────────────────────────────────────────────────────────────

def test_the_allowlist_holds_exactly_one_host_and_is_enforced(monkeypatch):
    """Derived from PROM_URL, not configured separately.

    Two sources of truth would let them drift, and the drift would be
    invisible: the package would be talking to a host nobody listed. One
    source means the allowlist cannot be wrong without PROM_URL being wrong.
    """
    from detectors.headroom import headroom
    from detectors.headroom import promql

    from detectors.headroom.errors import ForbiddenHostError

    monkeypatch.setenv("PROM_URL", "https://prometheus.maple-serving.svc:9090")
    checks = headroom.preflight()
    assert checks["allowlist"] == ["prometheus.maple-serving.svc:9090"]
    assert len(promql.get_allowlist()) == 1

    for forbidden in ("https://example.com/api/v1/query",
                      "https://prometheus.maple-serving.svc:9091/x",
                      "https://evil.prometheus.maple-serving.svc:9090/x",
                      "http://169.254.169.254/latest/meta-data/"):
        with pytest.raises(ForbiddenHostError) as exc:
            promql.raw_get(forbidden)
        assert "allowlist" in str(exc.value)


def test_no_request_is_possible_before_the_allowlist_is_set():
    """An empty allowlist is a refusal, not a permissive default.

    This is the fail-closed direction. If it defaulted to "allow anything
    when unset", then any code path that skipped preflight — a new
    subcommand, a test helper, a future `--no-preflight` — would silently
    have unrestricted network access.
    """
    from detectors.headroom import promql

    from detectors.headroom.errors import ForbiddenHostError

    saved = promql.get_allowlist()
    promql.set_allowlist(set())
    try:
        with pytest.raises(ForbiddenHostError) as exc:
            promql.raw_get("https://prometheus.maple-serving.svc:9090/x")
        assert "preflight must run" in str(exc.value)
    finally:
        promql.set_allowlist(saved)


def test_no_url_is_ever_requested_from_a_literal():
    """The backend address comes from the environment, always.

    Tested as "no literal reaches a request", not as "no literal appears in
    the file", because two string literals legitimately do appear and neither
    is a target: an example inside a ConfigError message telling an operator
    what PROM_URL should look like, and the `$schema` identifier in the JSON
    Schema, which is an identifier and not a thing anyone fetches.

    What matters is the call site. Every request must take its host from
    PROM_URL, so that the allowlist derived from PROM_URL actually governs
    it. A literal passed to `requests.get` would be the one address the
    allowlist cannot protect you from, because it would be in the allowlist
    by construction.
    """
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            attr = getattr(node.func, "attr", None)
            if attr not in ("get", "post"):
                continue
            owner = getattr(getattr(node.func, "value", None), "id", "")
            if owner != "requests":
                continue
            for arg in node.args:
                assert not (isinstance(arg, ast.Constant)
                            and isinstance(arg.value, str)
                            and arg.value.startswith("http")), (
                    f"{path.name}:{node.lineno} requests a literal URL "
                    f"{arg.value!r}. The host must come from PROM_URL so the "
                    f"allowlist governs it."
                )

    # And positively: the base URL is read from the environment, in one place.
    from detectors.headroom import promql

    src = Path(promql.__file__).read_text()
    assert src.count('os.environ.get("PROM_URL")') == 1, (
        "PROM_URL must be read in exactly one place, or two code paths can "
        "disagree about which backend they are talking to"
    )


# ─────────────────────────────────────────────────────────────────────────────
# Empty is not failure, and failure is not empty.
# ─────────────────────────────────────────────────────────────────────────────

def test_an_empty_result_and_a_failed_query_are_different_objects(fixture):
    """The distinction the whole package rests on. §3.1.

    An empty result means "the query ran and the cluster has nothing to say".
    A failure means "we do not know". Both arrive as a response with no rows
    if nobody looks carefully, and collapsing them is how a missing metric
    becomes a confident zero.
    """
    from .conftest import make_ctx
    from detectors.headroom.errors import PrometheusUnreachable, QueryError, ValidationError

    q = "sum(absolutely_nothing{namespace=\"maple-serving\"})"
    fixture.set_empty_result(q)
    ctx = make_ctx(fixture)

    empty = ctx.query("empty_case", q)
    assert empty.value is None, (
        "an empty result must not be coerced on the way in. This is the one "
        "place a 0 would be unrecoverable, because every later layer would "
        "see a number."
    )

    # Asking for the value is how a model declares it needs one, and that is
    # where the refusal happens — loudly, naming the query.
    with pytest.raises((ValidationError, QueryError, ValueError)) as exc:
        empty.require_value()
    text = str(exc.value)
    assert "empty_case" in text or "absolutely_nothing" in text, text

    # And `or 0` is the bug this prevents, shown rather than described.
    assert (empty.value or 0) == 0, (
        "the hazard is real: Python's `or` turns the honest None into a "
        "confident zero, and nothing downstream can tell the difference"
    )

    # A failure is an exception, which cannot be mistaken for a value at all.
    broken = "sum(broken_metric{namespace=\"maple-serving\"})"
    fixture.set_http_error(broken, 503)
    with pytest.raises((QueryError, PrometheusUnreachable)):
        ctx.query("broken_case", broken)


def test_division_by_zero_is_an_error_never_zero_and_never_inf():
    """§3.1, in the one helper every model divides through.

    `0` claims the ratio is zero. `inf` claims it is infinite. Both are
    assertions about a quantity that is simply undefined, and both would flow
    into a headline figure looking like a measurement.
    """
    from detectors.headroom.errors import ValidationError
    from detectors.headroom.units import safe_divide

    assert safe_divide(10.0, 4.0, what="test") == 2.5

    for denominator in (0, 0.0, -0.0):
        with pytest.raises(ValidationError) as exc:
            safe_divide(1.0, denominator, what="mean over max")
        assert "mean over max" in str(exc.value), (
            "the error must name WHAT was being divided, or a traceback is "
            "the only way to find out"
        )

    with pytest.raises(ValidationError):
        safe_divide(0.0, 0.0, what="zero over zero")

    # A missing operand is the same class of error. An absent numerator is
    # not zero, and an absent denominator is not one.
    with pytest.raises(ValidationError) as exc:
        safe_divide(None, 100.0, what="empty numerator")
    assert "not zero" in str(exc.value)
    with pytest.raises(ValidationError):
        safe_divide(100.0, None, what="empty denominator")


# ─────────────────────────────────────────────────────────────────────────────
# No model carries its own copy of a constant.
# ─────────────────────────────────────────────────────────────────────────────

def test_no_cost_constant_is_inlined_in_a_model():
    """Every constant lives in cost_model.yaml, with provenance.

    Two copies of $2.40 means one of them gets updated. And the inlined one
    has no `tier` and no `verified_on` attached, so an entry built on it
    would silently claim a confidence the number does not support.
    """
    from .conftest import opportunity_modules

    # The actual values from cost_model.yaml, which must appear nowhere in a
    # model's source. 86400 and 3600 are excluded: they are definitions of
    # time, not estimates about this cluster, and they carry no provenance to
    # lose.
    banned_literals = {2.40, 2.4, 1900.0, 1900, 8.0, 1180.0, 0.50}

    offences: list[str] = []
    for name, module in opportunity_modules().items():
        tree = ast.parse(Path(module.__file__).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(
                    node.value, (int, float)) and not isinstance(
                    node.value, bool):
                if node.value in banned_literals:
                    offences.append(
                        f"{name}:{node.lineno}: literal {node.value}")
    assert not offences, (
        f"cost constants inlined into models: {offences}. They belong in "
        f"cost_model.yaml where they have a tier and a provenance note."
    )

    # Positively: each model fetches them through the context, which is what
    # attaches the tier.
    for name, module in opportunity_modules().items():
        src = Path(module.__file__).read_text()
        if "usd" in src or "gpu_second" in src:
            assert "ctx.const" in src, (
                f"{name} talks about money or GPU-seconds without reading a "
                f"declared constant"
            )


def test_every_constant_a_model_reads_is_declared_with_provenance():
    """A constant with no source is a number somebody typed.

    The tier system is only meaningful if each input can be traced. So every
    key reachable through `ctx.const` must exist in the cost model and carry
    both a tier and a provenance string.
    """
    import re

    from detectors.headroom.config import CostModel
    from .conftest import opportunity_modules

    cost = CostModel.load(COST_MODEL)
    pattern = re.compile(r"""ctx\.const(?:_tier)?\(\s*["']([^"']+)["']""")

    keys: set[str] = set()
    for module in opportunity_modules().values():
        keys |= set(pattern.findall(Path(module.__file__).read_text()))
    assert keys, "no model reads any declared constant; the scan is broken"

    for key in sorted(keys):
        value = cost.const(key)
        assert value is not None, f"{key} is read but not declared"
        tier = cost.tier_of(key)
        assert tier in ("measured", "modeled", "speculative"), (
            f"{key} has tier {tier!r}"
        )

    # Provenance lives beside the value in the YAML. An unsourced constant is
    # indistinguishable from a number somebody typed, and the tier attached
    # to it would be a claim nobody can check.
    # `pinned_config` is the one container section: it holds a nested map of
    # values, each with its OWN provenance and verified_on, because each one
    # describes a different cluster setting a human read on a different day.
    # A single section-level provenance would be a lie about all but one of
    # them. They are checked individually in the pinned-constant tests below.
    nested = {"pinned_config"}
    section_names = {k.split(".")[0] for k in keys} - nested
    for section in sorted(section_names):
        body = cost.data[section]
        assert isinstance(body, dict), f"{section} is not a section"

        # A section with ONE constant uses a plain `provenance:`. A section
        # with several uses `<name>_provenance:` per constant — because
        # `throughput` holds a prefill rate and a decode rate derived from
        # different observations, and one shared note would be wrong about at
        # least one of them. Both spellings are accepted; the rule being
        # tested is that no constant is unsourced, not that the YAML uses a
        # single layout.
        #
        # Checked as KEYS, not as a keyword scan over the prose: a scan would
        # pass on a section that merely happened to use the word "measured"
        # somewhere, and fail on an honest one whose wording differed.
        provenances = [k for k in body
                       if k == "provenance" or k.endswith("_provenance")]
        assert provenances, (
            f"section {section!r} declares a constant with no provenance. An "
            f"unsourced constant is indistinguishable from a number somebody "
            f"typed, and the tier attached to it is then unverifiable."
        )
        for pkey in provenances:
            assert str(body[pkey]).strip(), f"{section}.{pkey} is empty"

        assert body.get("verified_on"), (
            f"section {section!r} has no verified_on date"
        )
        tiers = [v for k, v in body.items()
                 if k == "tier" or k.endswith("_tier")]
        assert tiers, f"section {section!r} declares no tier"
        for tier in tiers:
            assert tier in ("measured", "modeled", "speculative"), (
                f"{section} declares tier {tier!r}"
            )

    # The two weakest links name themselves, with a route to improvement.
    weakest = {w["key"] for w in cost.weakest_links()}
    assert weakest >= {"cost.usd_per_gpu_hour",
                       "throughput.prefill_tokens_per_gpu_second"}


def test_the_mode_vocabulary_is_enforced_by_the_schema():
    """`tokens_only` is a stored fact, not a runtime flag that can drift.

    If the mode were only a CLI argument, a window recorded without dollars
    would be indistinguishable from one where the dollars were zero. Storing
    it under a CHECK means every row says which question it was answering.
    """
    import sqlite3
    import tempfile

    from detectors.headroom.state import Ledger

    ledger = Ledger.initialize(
        Path(tempfile.mkdtemp()) / "headroom_state.db")
    try:
        ddl = ledger.conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'run'"
        ).fetchone()[0]
        assert "mode IN ('tokens_only','tokens_and_dollars')" in (
            ddl.replace(", ", ",")), ddl

        with pytest.raises(sqlite3.IntegrityError):
            ledger.conn.execute(
                "INSERT INTO run (window_index, window_hours, window_id, "
                "query_end, started_at, mode, lookback_hours, "
                "guard_window_days, code_version, cost_model_hash, epp_scope, "
                "prom_url, status) VALUES "
                "(1, 24, 'W24-19700102', '1970-01-02T00:00:00+00:00', "
                "'1970-01-02T00:00:00+00:00', 'tokens_and_maybe_dollars', "
                "24, 7, 't', 'h', 's', 'u', 'ok')")
    finally:
        ledger.close()


# ─────────────────────────────────────────────────────────────────────────────
# Pinned constants: the config this tool is forbidden to read.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_stale_pinned_constant_is_flagged():
    """These describe cluster config the tool CANNOT read. §12.

    This tool does not read the connector's config, so `engine_ttl: -1` is a
    human observation with a date on it, not a reading. HL-004's whole premise
    is that expiry happens every day DESPITE an infinite TTL — if
    someone changed that setting, the premise evaporates and nothing in this
    package would notice. The age flag is the only thing standing between
    that and a confidently wrong entry.
    """
    from datetime import datetime, timedelta, timezone

    from detectors.headroom.config import CostModel

    cost = CostModel.load(COST_MODEL)
    pinned = {p["key"]: p for p in cost.pinned_constants()}
    assert "engine_ttl" in pinned, (
        "the constant HL-004 depends on must be pinned and dated"
    )

    for key, body in pinned.items():
        assert body["verified_on"], f"{key} has no verified_on date"
        assert body["provenance"], f"{key} has no provenance"
        assert body["used_by"] is not None
        assert body["stale_after_days"] == 90

    # The day they were written down (the test cost model's verified_on):
    # nothing is stale.
    fresh = cost.pinned_constants(datetime(2026, 10, 1, tzinfo=timezone.utc))
    assert not [p for p in fresh if p["is_stale"]]

    # Ninety-one days on, every one of them is flagged — without anyone
    # editing the file. Staleness is computed from the date, so it arrives on
    # its own.
    later = datetime(2026, 10, 1, tzinfo=timezone.utc) + timedelta(days=91)
    aged = cost.pinned_constants(later)
    assert aged, "the pinned set must be non-empty"
    for p in aged:
        assert p["is_stale"] is True, f"{p['key']} aged {p['age_days']}d"
        assert p["age_days"] == 91

    # Exactly at the boundary it is not yet stale: the threshold is "more
    # than 90 days", and an off-by-one here would cry wolf on day 90.
    boundary = cost.pinned_constants(
        datetime(2026, 10, 1, tzinfo=timezone.utc) + timedelta(days=90))
    assert not [p for p in boundary if p["is_stale"]]


def test_pinned_constants_are_measured_in_days_not_windows():
    """The one place in the package where calendar time is the right unit.

    Everything else is window-keyed because it describes observations of the
    cluster. This describes how long ago a PERSON last looked at a config
    file. That is staleness of human knowledge, and it ages whether or not
    anybody runs the tool.
    """
    from detectors.headroom.config import CostModel

    for p in CostModel.load(COST_MODEL).pinned_constants():
        assert "age_days" in p
        assert "age_windows" not in p
        assert "stale_after_days" in p
        assert "stale_after_windows" not in p


def test_the_pinned_constants_are_recorded_with_every_run(state_dir):
    """Stored per run, so a later reader knows what was believed at the time.

    Without that, re-reading an old window would silently reinterpret it
    against today's constants, and a figure would change without any new
    observation — the exact failure the window design exists to prevent.
    """
    from detectors.headroom.config import CostModel
    from .conftest import _rec
    from detectors.headroom.state import Ledger

    ledger = Ledger(state_dir / "headroom_state.db")
    try:
        rec = _rec("W24-20261112")
        run_id = ledger.start_run(rec)
        stale = ledger.record_pinned_constants(
            run_id, CostModel.load(COST_MODEL).pinned_constants())
        assert stale == [] or all(isinstance(s, (str, dict)) for s in stale)

        rows = ledger.conn.execute(
            "SELECT * FROM pinned_constant_check WHERE run_id = ?",
            (run_id,)).fetchall()
        assert rows, "no pinned constants were recorded for the run"
        keys = {row["key"] for row in rows}
        assert "engine_ttl" in keys
        for row in rows:
            assert row["verified_on"], f"{row['key']} stored with no date"
            assert row["value_json"] is not None
            assert row["is_stale"] in (0, 1)
            assert row["used_by_json"] is not None

        # UNIQUE (run_id, key): one record per constant per run, so a second
        # write in the same run corrects rather than duplicates.
        again = ledger.record_pinned_constants(
            run_id, CostModel.load(COST_MODEL).pinned_constants())
        assert len(ledger.conn.execute(
            "SELECT * FROM pinned_constant_check WHERE run_id = ?",
            (run_id,)).fetchall()) == len(rows)
        assert again is not None
    finally:
        ledger.close()


# ─────────────────────────────────────────────────────────────────────────────
# Host-agnostic. The package must stand alone.
# ─────────────────────────────────────────────────────────────────────────────

def test_no_host_product_is_named_in_the_package():
    """§11. `AGENT.md` addresses "the calling agent" and names no product.

    A package that names its host is a package that only works with that
    host, and the instruction document would read as marketing to anyone
    using a different one.
    """
    import re

    banned = re.compile(r"claude|anthropic", re.I)
    offences: list[str] = []
    for path in package_files(skip={"tests", "__pycache__"}):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if banned.search(line):
                offences.append(f"{path.relative_to(PKG)}:{n}: {line.strip()[:80]}")
    assert not offences, f"host product named in the package: {offences}"


def test_only_stdlib_requests_and_yaml_are_imported():
    """The dependency list is two entries, and it stays that way.

    Every added dependency is a new thing an operator has to vendor into a
    locked-down cluster environment, and a new thing that could make a
    network call this package's allowlist does not know about.
    """
    import sys

    allowed_third_party = {"requests", "yaml"}
    # `detectors` is the shared detector core in this same repo
    # (detectors/core), not a third-party dependency.
    local = ({p.stem for p in PKG.glob("*.py")}
             | {"opportunities", "conftest", "detectors"})
    stdlib = set(sys.stdlib_module_names)

    found: set[str] = set()
    for path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and (
                    node.level == 0):
                found.add(node.module.split(".")[0])

    external = found - stdlib - local - allowed_third_party
    assert not external, (
        f"undeclared third-party dependencies: {sorted(external)}"
    )

    # httpx specifically: §13.2 of the spec names it, but the build
    # instruction says `requests`. The instruction wins, and the two must not
    # both be present — a package with two HTTP clients has two allowlists to
    # keep in step, and only one of them is enforced.
    assert "httpx" not in found
    assert "requests" in found

    requirements = (PKG / "requirements.txt")
    if requirements.exists():
        declared = {
            line.split("==")[0].split(">=")[0].strip().lower()
            for line in requirements.read_text().splitlines()
            if line.strip() and not line.startswith("#")
        }
        assert declared == {"requests", "pyyaml"}, declared


def test_the_read_token_is_sent_as_a_bearer_header(monkeypatch):
    """A token that is read but never sent gives HTTP 401 on every query."""
    from detectors.headroom import promql
    import requests

    seen: dict = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"status": "success",
                    "data": {"resultType": "vector", "result": []}}

    def fake_get(url, params=None, headers=None, timeout=None,
                 allow_redirects=True):
        seen["headers"] = headers or {}
        seen["allow_redirects"] = allow_redirects
        return Resp()

    monkeypatch.setenv("PROM_URL", "https://prometheus.test:9090")
    monkeypatch.setattr(requests, "get", fake_get)
    promql.set_allowlist({"prometheus.test:9090"})
    promql.set_token("abc123")
    try:
        promql.instant_query("t", "up", "24h", at=0)
    finally:
        promql.set_token(None)
    assert seen["headers"].get("Authorization") == "Bearer abc123"
    # A redirect is never followed: it could send the token elsewhere.
    assert seen["allow_redirects"] is False


def test_token_order_matches_the_other_llm_d_tools(monkeypatch, tmp_path):
    """PROM_TOKEN_FILE first, then PROM_TOKEN. Same as rule-pack and peer-group."""
    from detectors.headroom import headroom
    from detectors.headroom import promql

    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)
    monkeypatch.setenv("PROM_TOKEN", "from-env")
    assert headroom._read_token() == "from-env"
    f = tmp_path / "tok"
    f.write_text("from-file\n")
    monkeypatch.setenv("PROM_TOKEN_FILE", str(f))
    assert headroom._read_token() == "from-file"
    assert promql.normalize_prom_url("https://h.example/api/v1/query/") == "https://h.example"
