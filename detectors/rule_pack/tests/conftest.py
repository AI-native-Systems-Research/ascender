"""Shared test plumbing.

Everything here is offline by construction. There is no HTTP client in this
file, no socket, and no fallback that would reach a real Prometheus if a
fixture were missing: a missing fixture raises, loudly, in the test.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = PACKAGE_ROOT / "run_rules.py"
RULES_DIR = PACKAGE_ROOT / "rules"
CONFIG_PATH = PACKAGE_ROOT / "config" / "prometheus.yaml"
#: The checkout's root: the folder that holds detectors/.
REPO_ROOT = PACKAGE_ROOT.parents[1]

from detectors.rule_pack import run_rules  # noqa: E402

#: The rule pack's command line, as a separate process from any folder:
#: `python -m detectors.rule_pack` with the checkout on the import path
#: (`module_env`).
MODULE_CMD = (sys.executable, "-m", "detectors.rule_pack")


def module_env(env: Mapping[str, str]) -> dict[str, str]:
    """`env` with the checkout's root as PYTHONPATH, so MODULE_CMD finds this
    copy of detectors/ from any working folder."""
    return {**env, "PYTHONPATH": str(REPO_ROOT)}


def code_files() -> list[Path]:
    """The package's own Python files (run_rules.py and the package files),
    never tests/. Scans over the tool's code read these."""
    files = sorted(PACKAGE_ROOT.glob("*.py"))
    assert SCRIPT_PATH in files, files
    return files


def _core_testdata() -> Path:
    """detectors/core/testdata, found through the package."""
    import detectors.core

    return Path(detectors.core.__file__).resolve().parent / "testdata"


#: Today's real cluster (core's test copy: pools and EPPs, no URL, no token).
#: Since Phase 1 step 5 every name comes from cluster.yaml; with this file the
#: rules render exactly as before, so the tests' expectations do not move.
#: Phase 1 step 9 switches the tests to a made-up cluster.
CLUSTER_PATH = _core_testdata() / "cluster-test.yaml"
TEST_CLUSTER = run_rules.core_scope.load_cluster(CLUSTER_PATH)
TEST_SCOPE = run_rules.core_scope.pool_scope(TEST_CLUSTER, TEST_CLUSTER.pool_ids()[0])
#: How many prefill pods the test pool expects ($PREFILL_PODS). A guard that
#: wants "every pod reporting" uses this, so no test repeats a pod count.
PREFILL_PODS = int(TEST_SCOPE.values["PREFILL_PODS"])
#: The pool's other declared EPPs (spares), for the router rule's baselines.
TEST_OTHER_EPPS = run_rules.other_epps(TEST_CLUSTER, TEST_SCOPE)
#: The pool's fitting and baselines (Phase 1 step 8): testdata holds the same
#: values as the workspace, beside cluster-test.yaml.
TEST_FITTING, TEST_BASELINES = run_rules.load_pool_facts(TEST_CLUSTER, TEST_SCOPE.pool_id)


# --------------------------------------------------------------------------- #
# Canned Prometheus response bodies
# --------------------------------------------------------------------------- #

EMPTY: dict[str, Any] = {"status": "success", "data": {"resultType": "vector", "result": []}}


def vec(value: float | str, labels: Mapping[str, str] | None = None) -> dict[str, Any]:
    """A single-sample instant vector."""
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": dict(labels or {}), "value": [1763000000, str(value)]}],
        },
    }


def vecs(pairs: Sequence[tuple[str, float]], label: str) -> dict[str, Any]:
    """A multi-sample instant vector keyed by one label. For by_label rules."""
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {label: key}, "value": [1763000000, str(value)]}
                for key, value in pairs
            ],
        },
    }


def matrix(value: float = 1.0) -> dict[str, Any]:
    """A range vector. Every rule here expects an instant vector, so this is
    the shape that must become an error rather than a silent first-sample."""
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [{"metric": {}, "values": [[1763000000, str(value)]]}],
        },
    }


PROM_ERROR: dict[str, Any] = {
    "status": "error",
    "errorType": "bad_data",
    "error": "parse error: unexpected character",
}


# --------------------------------------------------------------------------- #
# FakeProm
# --------------------------------------------------------------------------- #


class FakeProm:
    """A Prometheus stand-in that maps normalized PromQL to canned bodies.

    Matching is by substring on whitespace-normalized PromQL, because the rule
    files write queries across several lines. Register the longest unambiguous
    fragment.
    """

    def __init__(
        self,
        responses: Mapping[str, Any] | None = None,
        *,
        default: Any | None = None,
        raise_on_unknown: type[BaseException] | None = None,
    ) -> None:
        self._responses: list[tuple[str, Any]] = [
            (_norm(k), v) for k, v in (responses or {}).items()
        ]
        # Longest fragment first, so a specific pattern beats a general one.
        self._responses.sort(key=lambda item: -len(item[0]))
        self._default = default
        self._raise_on_unknown = raise_on_unknown
        self.queries: list[str] = []
        self.request_count = 0

    # -- registration ------------------------------------------------------- #

    def register(self, fragment: str, body: Any) -> "FakeProm":
        self._responses.append((_norm(fragment), body))
        self._responses.sort(key=lambda item: -len(item[0]))
        return self

    # -- client protocol ---------------------------------------------------- #

    def query(self, promql: str, timeout: float | None = None) -> Any:
        del timeout
        self.request_count += 1
        self.queries.append(promql)
        normalized = _norm(promql)
        for fragment, body in self._responses:
            if fragment in normalized:
                if isinstance(body, BaseException):
                    raise body
                if callable(body):
                    body = body(promql)
                return run_rules.parse_prom_response(promql, body)
        if self._default is not None:
            return run_rules.parse_prom_response(promql, self._default)
        if self._raise_on_unknown is not None:
            raise self._raise_on_unknown(
                f"FakeProm received an unregistered query, which means the code under "
                f"test sent something it should not have sent: {promql}"
            )
        raise run_rules.QueryError(f"no FakeProm response registered for: {promql}")

    def buildinfo(self, timeout: float | None = None) -> Mapping[str, Any]:
        del timeout
        self.request_count += 1
        return {"status": "success", "data": {"version": "2.55.1"}}

    def close(self) -> None:
        return None

    # -- assertions --------------------------------------------------------- #

    def was_queried_containing(self, fragment: str) -> bool:
        needle = _norm(fragment)
        return any(needle in _norm(q) for q in self.queries)


def _norm(text: str) -> str:
    """Collapse whitespace AND drop it around punctuation.

    The rule files use YAML block scalars, so the same logical query appears
    with different internal spacing depending on how it was wrapped. Fixture
    keys should match on the query's meaning, not on its line breaks.
    """
    collapsed = " ".join(text.split())
    for char in "(){},":
        collapsed = collapsed.replace(f" {char}", char).replace(f"{char} ", char)
    return collapsed.replace(" ", "")


def cache_for(prom: FakeProm, timeout: float = 5.0) -> Any:
    return run_rules.QueryCache(prom, timeout)


def rule_by_id(rule_id: str, scope: Any = None) -> Any:
    """Load the real rule from rules/, bound to `scope` (default TEST_SCOPE).
    Tests assert against shipped rules, not against hand-written copies that
    could drift from them."""
    for rule in run_rules.load_rules(RULES_DIR, scope or TEST_SCOPE, other_epps=TEST_OTHER_EPPS,
                                     fitting=TEST_FITTING, baselines=TEST_BASELINES):
        if rule.id == rule_id:
            return rule
    raise AssertionError(f"no rule with id {rule_id!r} in {RULES_DIR}")


def make_rule(**overrides: Any) -> Any:
    """Build a minimal synthetic rule for unit-level tests."""
    raw: dict[str, Any] = {
        "id": "synthetic",
        "title": "Synthetic rule",
        "family": "sanity",
        "unit": "count",
        "confidence": "high",
        "explain": "value {value}",
        "query": 'vector(1)',
    }
    raw.update(overrides)
    return run_rules.build_rule(raw, "synthetic.yaml", scope=TEST_SCOPE)


def write_fixture_dir(target: Path, responses: Mapping[str, Any]) -> Path:
    """Write a `queries.json` the real FixtureClient can read.

    FixtureClient matches on the EXACT normalized query string, not on a
    substring, so this expands each rule's queries for real and pairs them
    with whichever FakeProm-style fragment matches. That keeps one set of
    fixture data usable from both the unit tests and the CLI tests.
    """
    import json

    prom = FakeProm(responses)
    expanded: dict[str, Any] = {}

    def record(promql: str, lookback: str) -> None:
        resolved = run_rules.substitute_lookback(promql, lookback)
        normalized = _norm(resolved)
        for fragment, body in prom._responses:  # longest-first
            if fragment in normalized:
                if isinstance(body, BaseException) or callable(body):
                    return
                expanded[run_rules._normalize_query(resolved)] = body
                return

    # The shared traffic questions (Phase 1 step 7), asked once per run, in
    # both forms (a fixture run asks the pods form, like a live one).
    for promql in run_rules.core_traffic.all_traffic_texts():
        record(promql, "1d")
    for rule in run_rules.load_rules(RULES_DIR, TEST_SCOPE, other_epps=TEST_OTHER_EPPS,
                                     fitting=TEST_FITTING, baselines=TEST_BASELINES):
        lookback = rule.lookback
        for guard in rule.guards:
            record(guard.query, lookback)
        for promql in rule.value_queries().values():
            record(promql, lookback)
        for promql in rule.corroborate.values():
            record(promql, lookback)

    target.mkdir(parents=True, exist_ok=True)
    (target / "queries.json").write_text(json.dumps(expanded, indent=1), encoding="utf-8")
    return target


@pytest.fixture
def fixtures_dir(tmp_path: Path) -> Path:
    """The whole invented test day, on disk, ready for `--fixtures`."""
    from . import cluster_fixture

    return write_fixture_dir(tmp_path / "fixtures", cluster_fixture.responses())


@pytest.fixture
def rules() -> list[Any]:
    """The shipped rules with the test cluster's names filled in: what a run
    sends."""
    return run_rules.load_rules(RULES_DIR, TEST_SCOPE, other_epps=TEST_OTHER_EPPS,
                                fitting=TEST_FITTING, baselines=TEST_BASELINES)


@pytest.fixture
def fitted_rules() -> list[Any]:
    """The shipped rules with the test pool's fitting and baselines, names
    not filled in: what the linter reads for a pool."""
    return [run_rules.fit_rule(r, TEST_FITTING, TEST_BASELINES)
            for r in run_rules.load_rules(RULES_DIR)]


@pytest.fixture
def rule_templates() -> list[Any]:
    """The shipped rules as written: what the linter reads."""
    return run_rules.load_rules(RULES_DIR)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove any inference-client env vars so startup checks are testable.

    A developer with, say, MODEL_ENDPOINT exported should not see unrelated
    tests fail; the tests that care about that check set the variable
    themselves. Vendor API keys are no longer refused, so they stay.
    """
    import os

    for name in list(os.environ):
        if run_rules.find_inference_env_vars({name: "x"}):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN", "test-token-not-a-real-credential")
    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)
    return None


@pytest.fixture
def prom_url_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """config/prometheus.yaml ships with an empty url; PROM_URL supplies it.

    Not autouse: PROM_URL overrides the config file, so tests that feed a URL
    through --config must NOT have it set.
    """
    monkeypatch.setenv("PROM_URL", "https://prometheus.example.internal:9091")


@pytest.fixture(autouse=True)
def _no_ambient_prom_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """A real PROM_URL in the developer's shell must never leak into a test.

    Write-capable cluster credentials are dropped too: the tool refuses to
    start when one is set, and a developer's own shell should not fail
    unrelated tests. Tests of that refusal set the variable themselves."""
    monkeypatch.delenv("PROM_URL", raising=False)
    for name in run_rules.WRITE_CREDENTIAL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------------- #
# A made-up cluster's workspace (Phase 1 step 8)
# --------------------------------------------------------------------------- #


def write_cluster(path: Path, text: str, rules_dirs: Iterable[Path] = (RULES_DIR,)) -> Path:
    """Write a made-up cluster.yaml at `path`, and its per-pool facts beside
    it, as a workspace holds them: every pool is fitted like the test pool
    (decision C7: the same levels for every pool for now) with the test
    pool's baselines. Only the rules in `rules_dirs` are fitted; one the test
    pool does not fit is on, with `levels: {}` (it only reports). Returns
    `path`."""
    import copy

    import yaml

    from detectors.core import facts as core_facts

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    doc = yaml.safe_load(text) or {}
    pool_ids = [str(p["id"]) for p in doc.get("pools") or [] if isinstance(p, dict) and "id" in p]
    rules: dict[str, Any] = {}
    for folder in rules_dirs:
        for rule_file in sorted(Path(folder).glob("*.yaml")):
            for raw in yaml.safe_load(rule_file.read_text(encoding="utf-8")) or []:
                if not (isinstance(raw, dict) and isinstance(raw.get("id"), str)):
                    continue
                f = TEST_FITTING.rule(raw["id"])
                rules[raw["id"]] = {"state": "on", "why": "a made-up test rule",
                                    "levels": {}} if f is None else {
                    "state": f.state, "why": f.why,
                    **({"levels": dict(f.levels)} if f.levels_given else {}),
                    **({"threshold_source": f.threshold_source} if f.threshold_source else {}),
                    **({"threshold_note": f.threshold_note} if f.threshold_note else {})}
    ws = path.parent
    fitted = {"schema": core_facts.FITTED_SCHEMA,
              "pools": {pid: {**({"prefix_producers": {
                  "from": "the test pool's fit", "index_role": dict(TEST_FITTING.prefix_producers)}}
                  if TEST_FITTING.prefix_producers else {}),
                  "rules": copy.deepcopy(rules)} for pid in pool_ids}}
    core_facts.fitted_path(ws).parent.mkdir(parents=True, exist_ok=True)
    core_facts.fitted_path(ws).write_text(yaml.safe_dump(fitted, sort_keys=False), encoding="utf-8")
    for pid in pool_ids:
        base = {"schema": core_facts.BASELINES_SCHEMA, "pool": pid,
                "rules": TEST_BASELINES.as_dict()["rules"]}
        target = core_facts.baselines_path(ws, pid)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(yaml.safe_dump(base, sort_keys=False), encoding="utf-8")
    return path
