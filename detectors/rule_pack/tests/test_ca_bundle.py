"""The rule pack's config takes `ca_bundle: ~/x.pem` (~ expanded)."""
from __future__ import annotations

from detectors.rule_pack import run_rules


def test_ca_bundle_home_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "ca.pem").write_text("fake\n")
    path = tmp_path / "prometheus.yaml"
    path.write_text("url: https://prom.example\nread_only: true\nca_bundle: ~/ca.pem\n")
    assert run_rules.load_config(path).verify_tls == str(tmp_path / "ca.pem")


def test_missing_ca_bundle_keeps_the_system_store(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "prometheus.yaml"
    path.write_text("url: https://prom.example\nread_only: true\nca_bundle: ~/none.pem\n")
    assert run_rules.load_config(path).verify_tls is True
