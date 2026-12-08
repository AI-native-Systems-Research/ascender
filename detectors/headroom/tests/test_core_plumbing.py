"""The tool's HTTP layer runs on the shared core client (Phase 1 step 3).

These pin what the port must keep: the retry rule, the pacer's argument,
the error texts, and the core client's URL rule. No network: `requests.get`
is replaced by a scripted stand-in.
"""

from __future__ import annotations

import json

import pytest

HOST = "prometheus.test:9090"


class _Resp:
    def __init__(self, status, body=None, text=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else ("" if body is None else json.dumps(body))

    def json(self):
        if self._body is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._body


OK = {"status": "success", "data": {"resultType": "vector", "result": []}}


@pytest.fixture
def scripted(monkeypatch):
    from detectors.headroom import promql
    import requests

    replies: list = []
    calls: list = []

    def get(url, params=None, headers=None, timeout=None, **kwargs):
        calls.append({"url": url, "params": params, "timeout": timeout, **kwargs})
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setenv("PROM_URL", f"https://{HOST}")
    promql.set_allowlist({HOST})
    yield replies, calls
    promql.set_retry_pacer(None)


def test_status_500_and_up_is_retried_and_the_pacer_gets_attempt_numbers(scripted):
    from detectors.headroom import promql
    from detectors.headroom.errors import QueryError

    replies, calls = scripted
    seen: list = []
    promql.set_retry_pacer(seen.append)
    replies.extend([_Resp(599, {"status": "error"}), _Resp(501, {"status": "error"}),
                    _Resp(503, {"status": "error"})])
    with pytest.raises(QueryError) as exc:
        promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert len(calls) == 3
    assert seen == [1, 2]
    assert str(exc.value) == (
        "query 'q' failed with HTTP 503 after 3 attempts. Recorded as "
        "outcome='error' — NOT as dark and NOT as zero.")


def test_a_success_after_a_retry_is_a_value(scripted):
    from detectors.headroom import promql

    replies, calls = scripted
    replies.extend([_Resp(502, {"status": "error"}), _Resp(200, OK)])
    result = promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert result.is_empty and len(calls) == 2
    assert calls[0]["params"] == {"query": "up", "time": "2026-11-12T16:20:00Z"}
    assert calls[0]["timeout"] == 30 and isinstance(calls[0]["timeout"], int)


def test_a_bad_query_is_not_retried_and_keeps_its_text(scripted):
    from detectors.headroom import promql
    from detectors.headroom.errors import QueryError

    replies, calls = scripted
    replies.append(_Resp(400, {"status": "error", "error": "parse error"},
                         text="x" * 300))
    with pytest.raises(QueryError) as exc:
        promql.instant_query("q", "up(", "5m", "2026-11-12T16:20:00Z")
    assert len(calls) == 1
    assert str(exc.value) == "query 'q' failed with HTTP 400: " + "x" * 200


def test_a_reply_that_is_not_json_keeps_its_text(scripted):
    from detectors.headroom import promql
    from detectors.headroom.errors import QueryError

    replies, _ = scripted
    replies.append(_Resp(200, None, text="<html>"))
    with pytest.raises(QueryError) as exc:
        promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert str(exc.value) == (
        "query 'q' returned non-JSON: Expecting value: line 1 column 1 (char 0)")


def test_transport_errors_are_retried_then_unreachable(scripted):
    from detectors.headroom import promql
    import requests
    from detectors.headroom.errors import PrometheusUnreachable

    replies, calls = scripted
    replies.extend([requests.ConnectionError("down")] * 3)
    with pytest.raises(PrometheusUnreachable) as exc:
        promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert len(calls) == 3
    assert str(exc.value) == "metrics backend unreachable after 3 attempts: down"


def test_raw_get_goes_only_to_the_three_api_paths(scripted):
    from detectors.headroom import promql
    from detectors.headroom.errors import ForbiddenHostError

    replies, calls = scripted
    replies.append(_Resp(200, OK))
    assert promql.raw_get(f"https://{HOST}/api/v1/query",
                          params={"query": "vector(1)"}, timeout=5).status_code == 200
    assert calls[0]["timeout"] == 5
    with pytest.raises(ForbiddenHostError):
        promql.raw_get(f"https://{HOST}/api/v1/admin/tsdb/snapshot")
    assert len(calls) == 1


def test_plain_http_to_a_remote_host_is_refused(scripted, monkeypatch):
    """The core client's rule: https unless the host is localhost."""
    from detectors.headroom import promql
    from detectors.headroom.errors import PreflightError

    replies, calls = scripted
    monkeypatch.setenv("PROM_URL", f"http://{HOST}")
    with pytest.raises(PreflightError):
        promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert calls == []


# ─────────────────────────────────────────────────────────────────────────────
# One refusal list for all three detectors (Phase 1 step 4, A4 and A11).
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("var", ["KUBE_TOKEN", "KUBECONFIG_WRITE", "OC_TOKEN_ADMIN"])
def test_a_write_credential_is_refused_even_when_empty(monkeypatch, var):
    from detectors.headroom import headroom
    from detectors.headroom.errors import PreflightError

    monkeypatch.setenv("PROM_URL", f"https://{HOST}")
    monkeypatch.setenv(var, "")
    with pytest.raises(PreflightError) as exc:
        headroom.preflight()
    assert var in str(exc.value)


@pytest.mark.parametrize("var", ["LLM_BASE_URL", "VLLM_SERVER_URL",
                                 "MY_INFERENCE_ENDPOINT", "MODEL_URL"])
def test_every_name_on_the_shared_list_is_refused(monkeypatch, var):
    from detectors.headroom import headroom
    from detectors.headroom.errors import PreflightError

    monkeypatch.setenv("PROM_URL", f"https://{HOST}")
    monkeypatch.setenv(var, "")
    with pytest.raises(PreflightError) as exc:
        headroom.preflight()
    assert var in str(exc.value) and "Unset it" in str(exc.value)


def test_vendor_key_names_are_still_allowed(monkeypatch):
    from detectors.headroom import headroom

    monkeypatch.setenv("PROM_URL", f"https://{HOST}")
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.setenv(name, "sk-not-a-real-key")
    assert headroom.preflight()["no_inference_config"] is True


def test_an_installed_kubernetes_package_is_refused(monkeypatch):
    import importlib.util

    from detectors.headroom import headroom
    from detectors.headroom.errors import PreflightError

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: object() if name == "openshift" else real(name, *a))
    monkeypatch.setenv("PROM_URL", f"https://{HOST}")
    with pytest.raises(PreflightError) as exc:
        headroom.preflight()
    assert "openshift is installed" in str(exc.value)


def test_a_redirect_is_not_followed(scripted):
    from detectors.headroom import promql
    from detectors.headroom.errors import QueryError

    replies, calls = scripted
    replies.append(_Resp(302, None, text="moved"))
    with pytest.raises(QueryError) as exc:
        promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert calls[0]["allow_redirects"] is False
    assert len(calls) == 1
    assert str(exc.value) == "query 'q' failed with HTTP 302: moved"


# ─────────────────────────────────────────────────────────────────────────────
# A PROM_URL with a path prefix (a proxy) is refused, never sent to the
# host's root (review of steps 3-5).
# ─────────────────────────────────────────────────────────────────────────────

PREFIXED = f"https://{HOST}/prometheus"


def test_a_path_prefix_is_refused_by_a_query(scripted, monkeypatch):
    from detectors.headroom import promql
    from detectors.headroom.errors import PreflightError

    replies, calls = scripted
    monkeypatch.setenv("PROM_URL", PREFIXED)
    with pytest.raises(PreflightError):
        promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert calls == []


def test_a_path_prefix_is_refused_by_preflight(monkeypatch):
    from detectors.headroom import headroom
    from detectors.headroom.errors import PreflightError

    monkeypatch.setenv("PROM_URL", PREFIXED + "/api/v1/query")
    with pytest.raises(PreflightError) as exc:
        headroom.preflight()
    assert "is refused" in str(exc.value)


def test_a_path_prefix_is_refused_by_the_status_probe(scripted, monkeypatch):
    """run and status agree: the status probe refuses the same URL."""
    from detectors.headroom import headroom

    replies, calls = scripted
    monkeypatch.setenv("PROM_URL", PREFIXED)
    out = headroom._status_prom_probe()
    assert out["reachable"] is False and calls == []


def test_the_api_suffix_alone_is_still_accepted(scripted, monkeypatch):
    from detectors.headroom import promql

    replies, calls = scripted
    monkeypatch.setenv("PROM_URL", f"https://{HOST}/api/v1")
    replies.append(_Resp(200, OK))
    promql.instant_query("q", "up", "5m", "2026-11-12T16:20:00Z")
    assert calls[0]["url"] == f"https://{HOST}/api/v1/query"
