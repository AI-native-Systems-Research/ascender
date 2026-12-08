"""prometheus.ca_bundle reaches requests' verify= with ~ expanded. A fake
session records verify=; nothing is sent anywhere."""
from __future__ import annotations

import pytest

from ascender.recorder import prom
from ascender.recorder.model import Question


class FakeResponse:
    status_code = 200
    text = '{"status": "success", "data": {"resultType": "vector", "result": []}}'

    def json(self):
        return {"status": "success", "data": {"resultType": "vector", "result": []}}


class FakeSession:
    def __init__(self):
        self.verify = []

    def get(self, url, params=None, headers=None, timeout=None, verify=None, allow_redirects=None):
        self.verify.append(verify)
        return FakeResponse()

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in prom.WRITE_CREDENTIAL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _ask(tmp_path, ca_bundle):
    token = tmp_path / "token"
    token.write_text("fake-token\n")
    s = FakeSession()
    c = prom.PromClient(prom.PromSettings(url="https://prom.example.test", token_file=token,
                                          ca_bundle=ca_bundle), session=s)
    c.ask(Question(tool="extra", label="up", query="up", kind="instant"))
    return s.verify


def test_ca_bundle_home_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert _ask(tmp_path, "~/ca.pem") == [str(tmp_path / "ca.pem")]


def test_ca_bundle_full_path_is_kept(tmp_path):
    assert _ask(tmp_path, "/etc/fake/ca.pem") == ["/etc/fake/ca.pem"]


def test_no_ca_bundle_verifies_with_the_system_store(tmp_path):
    assert _ask(tmp_path, None) == [True]
