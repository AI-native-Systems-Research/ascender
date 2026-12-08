"""PROM_URL / PROM_TOKEN_FILE / PROM_TOKEN: the same contract in all three llm-d tools."""
import importlib.util
import sys
from pathlib import Path

import pytest

_P = Path(__file__).resolve().parents[1] / "peer_group.py"
_spec = importlib.util.spec_from_file_location("peer_group_envtest", _P)
pg = importlib.util.module_from_spec(_spec)
sys.modules["peer_group_envtest"] = pg
_spec.loader.exec_module(pg)


@pytest.mark.parametrize("url", [
    "https://thanos.example.com",
    "https://thanos.example.com/",
    "https://thanos.example.com/api/v1/query",
])
def test_prom_url_forms(monkeypatch, url):
    monkeypatch.setenv("PROM_URL", url)
    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)
    monkeypatch.setenv("PROM_TOKEN", "t1")
    c = pg.make_prom_client()
    assert c.base_url == "https://thanos.example.com/api/v1/query"
    assert c.token == "t1"


def test_token_file_wins_over_token(monkeypatch, tmp_path):
    f = tmp_path / "tok"
    f.write_text("from-file\n")
    monkeypatch.setenv("PROM_URL", "https://thanos.example.com")
    monkeypatch.setenv("PROM_TOKEN_FILE", str(f))
    monkeypatch.setenv("PROM_TOKEN", "from-env")
    assert pg.make_prom_client().token == "from-file"


def test_old_prom_host_gets_a_rename_hint(monkeypatch):
    monkeypatch.delenv("PROM_URL", raising=False)
    monkeypatch.setenv("PROM_HOST", "thanos.example.com")
    with pytest.raises(pg.ConfigError, match="renamed to PROM_URL"):
        pg.make_prom_client()


def test_http_to_a_remote_host_is_refused(monkeypatch):
    """Core's URL rule (step 3): https unless the host is localhost."""
    monkeypatch.setenv("PROM_URL", "http://thanos.example.com")
    with pytest.raises(pg.ConfigError, match="https"):
        pg.make_prom_client()


def test_http_to_localhost_is_allowed(monkeypatch):
    monkeypatch.setenv("PROM_URL", "http://localhost:9090/api/v1/query")
    assert pg.make_prom_client().base_url == "http://localhost:9090/api/v1/query"


class _Resp:
    def __init__(self, status, body=None, text=None):
        self.status_code, self._body = status, body
        self.text = text if text is not None else ""

    def json(self):
        if self._body is None:
            import json
            return json.loads(self.text)
        return self._body


def _client_with(monkeypatch, get):
    import types
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=get))
    return pg.PromClient("prom.example", token="tok")


def test_transport_error_keeps_its_type_and_text(monkeypatch):
    """The error text reaches query_failures and reply lines, so the port
    keeps the original exception's name and message."""
    class ConnectionError(Exception):
        pass

    def get(*a, **k):
        raise ConnectionError("connection refused by peer")

    client = _client_with(monkeypatch, get)
    with pytest.raises(Exception) as exc:
        client.prom_get("up", at=1)
    assert type(exc.value).__name__ == "ConnectionError"
    assert str(exc.value) == "connection refused by peer"
    assert client.calls == []


def test_http_error_text_and_body(monkeypatch):
    client = _client_with(monkeypatch, lambda *a, **k: _Resp(500, {"status": "error"}))
    with pytest.raises(pg.PromError, match=r"^prometheus returned HTTP 500$"):
        client.prom_get("up", at=1)
    assert client.last_status == 500 and client.last_body == {"status": "error"}


def test_not_json_on_200_raises_the_decoder_error(monkeypatch):
    client = _client_with(monkeypatch, lambda *a, **k: _Resp(200, text="<html>"))
    with pytest.raises(Exception) as exc:
        client.prom_get("up", at=1)
    assert type(exc.value).__name__ == "JSONDecodeError"
    assert client.last_status == 200 and client.last_body is None


def test_request_kwargs_and_no_redirects(monkeypatch):
    """Same request as before the port, except that redirects are no longer
    followed (core's default, Phase 1 step 4)."""
    seen = []

    def get(url, **kw):
        seen.append((url, kw))
        return _Resp(200, {"status": "success", "data": {"result": []}})

    client = _client_with(monkeypatch, get)
    assert client.prom_get("up", at=123) == {"status": "success", "data": {"result": []}}
    url, kw = seen[0]
    assert url == "https://prom.example/api/v1/query"
    assert kw == {"params": {"query": "up", "time": 123},
                  "headers": {"Authorization": "Bearer tok"}, "timeout": 30,
                  "allow_redirects": False}


def test_a_redirect_is_a_failed_query(monkeypatch):
    client = _client_with(monkeypatch, lambda *a, **k: _Resp(302, text="moved"))
    with pytest.raises(pg.PromError, match=r"^prometheus returned HTTP 302$"):
        client.prom_get("up", at=1)
    assert client.last_status == 302 and client.last_body is None
