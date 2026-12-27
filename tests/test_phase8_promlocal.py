"""Phase 8: a new rule through a local Prometheus loaded with stored raw data.

The install is pinned (version and SHA-256), downloads only from the
Prometheus GitHub releases, and lands outside the repo. The module starts
only the two pinned programs. The end-to-end test runs only where the pinned
tools are installed (`ascender rules tools install`); nothing here downloads.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from ascender.rules import promlocal

import phase8_fakes as f8

ROOT = Path(__file__).resolve().parents[1]
PLAT = promlocal.platform_key()


def _fake_archive(path: Path) -> str:
    top = f"prometheus-{promlocal.VERSION}.{PLAT}"
    with tarfile.open(path, "w:gz") as tar:
        for name in ("prometheus", "promtool", "LICENSE"):
            data = f"#!/bin/sh\necho fake {name}\n".encode()
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_pin_is_one_version_with_a_checksum_per_platform():
    assert promlocal.VERSION.count(".") == 2
    assert set(promlocal.SHA256) >= {"darwin-arm64", "linux-amd64"}
    assert all(len(h) == 64 for h in promlocal.SHA256.values())
    url = promlocal.RELEASE_URL.format(version=promlocal.VERSION, plat=PLAT)
    assert url.startswith("https://github.com/prometheus/prometheus/releases/download/")


def test_an_archive_with_the_wrong_checksum_is_refused(tmp_path):
    def download(url, dest):
        _fake_archive(dest)
    with pytest.raises(promlocal.ToolError, match="is not the pinned"):
        promlocal.install(tmp_path / "tools", download=download)
    assert promlocal.installed(tmp_path / "tools") is None
    assert list((tmp_path / "tools" / "downloads").iterdir()) == []


def test_a_good_archive_installs_both_programs_once(tmp_path, monkeypatch):
    calls = []
    sample = tmp_path / "sample.tar.gz"
    good = _fake_archive(sample)

    def download(url, dest):
        calls.append(url)
        dest.write_bytes(sample.read_bytes())
    monkeypatch.setitem(promlocal.SHA256, PLAT, good)
    tools = tmp_path / "tools"
    have = promlocal.install(tools, download=download)
    assert sorted(have) == ["prometheus", "promtool"]
    assert not (promlocal.install_dir(tools, PLAT) / "LICENSE").exists()
    promlocal.install(tools, download=download)
    assert len(calls) == 1                                  # safe to run twice
    have["promtool"].write_text("changed")                  # a changed binary is not trusted
    assert promlocal.installed(tools) is None
    promlocal.install(tools, download=download)
    assert len(calls) == 2 and promlocal.installed(tools)


@pytest.mark.parametrize("url", ["http://github.com/x", "https://example.com/x",
                                 "https://github.com.evil.example/x"])
def test_downloads_come_only_from_the_release_hosts(url):
    with pytest.raises(promlocal.ToolError, match="refusing to download"):
        promlocal._check_host(url)


def test_the_tools_folder_is_never_inside_the_repo():
    with pytest.raises(promlocal.ToolError, match="inside the repo"):
        promlocal.tools_dir({promlocal.TOOLS_ENV: str(ROOT / "tools")})
    assert promlocal.tools_dir({promlocal.TOOLS_ENV: "/tmp/elsewhere"}) == \
        Path("/tmp/elsewhere").resolve()


def test_only_the_pinned_programs_can_be_started(tmp_path):
    folder = promlocal.install_dir(tmp_path, PLAT)
    folder.mkdir(parents=True)
    (folder / "promtool").write_text("x")
    (tmp_path / "kubectl").write_text("x")
    ok = {"promtool": folder / "promtool", "prometheus": folder / "prometheus"}
    assert promlocal._program(ok, "promtool") == str((folder / "promtool").resolve())
    for tools, name in (({"kubectl": tmp_path / "kubectl"}, "kubectl"),
                        ({"promtool": tmp_path / "kubectl"}, "promtool")):
        with pytest.raises(promlocal.ToolError):
            promlocal._program(tools, name)


def test_in_the_rules_package_only_promlocal_starts_programs_and_only_through_the_pin():
    pkg = ROOT / "ascender" / "rules"
    for f in sorted(pkg.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        imports = {a.name.split(".")[0] for n in ast.walk(tree)
                   if isinstance(n, ast.Import) for a in n.names}
        imports |= {(n.module or "").split(".")[0] for n in ast.walk(tree)
                    if isinstance(n, ast.ImportFrom)}
        if f.name != "promlocal.py":
            assert "subprocess" not in imports, f.name
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "subprocess" \
                    and n.func.attr in ("run", "Popen", "call", "check_call", "check_output"):
                first = n.args[0]
                if isinstance(first, ast.Name):           # serve(): argv built just above
                    assert first.id == "argv"
                    continue
                assert isinstance(first, ast.List) and isinstance(first.elts[0], ast.Call) \
                    and getattr(first.elts[0].func, "id", "") == "_program", ast.dump(n)[:200]
    src = (pkg / "promlocal.py").read_text(encoding="utf-8")
    assert 'argv = [_program(tools, "prometheus")' in src
    assert "shell=True" not in src and "os.system" not in src


def test_question_classes_and_windows():
    assert promlocal.question_class('sum(increase(x_total{a="b"}[1d]))') == "exact"
    assert promlocal.question_class('max(avg_over_time(g{a="b"}[1d]))') == "approximate"
    assert promlocal.question_class('count(g{a="b"})') == "approximate"
    assert promlocal.window_s('rate(x{a="b"}[7d]) / rate(y{}[24h])') == 7 * 86400
    assert promlocal.days_back(['rate(x{a="b"}[$LOOKBACK])'], "1d") == 1
    assert promlocal.days_back(['rate(x{a="b"}[7d])'], "1d") == 7


def test_a_subquery_or_a_compound_range_reaches_back_its_whole_length():
    # The rule pack's own form, `(...)[$LOOKBACK:1m]`: the range before the
    # colon is how far back the question reads.
    sub = 'max(avg_over_time((sum(x{a="b"}) > bool 0)[$LOOKBACK:1m]))'
    assert promlocal.days_back([sub], "7d") == 7
    assert promlocal.window_s(sub.replace("$LOOKBACK", "3d")) == 3 * 86400
    assert promlocal.window_s('avg_over_time(g{a="b"}[2d:])') == 2 * 86400
    assert promlocal.window_s('rate(x{a="b"}[1h30m])') == 5400
    assert promlocal.days_back(['rate(x{a="b"}[1d12h])'], "1d") == 2


def test_compare_says_same_within_the_tolerance_and_lists_missing_series():
    def vec(rows):
        return {"data": {"resultType": "vector", "result": [
            {"metric": m, "value": [0, str(v)]} for m, v in rows]}}
    assert promlocal.compare(vec([({"a": "1"}, 100.0)]), vec([({"a": "1"}, 100.5)]))["same"]
    bad = promlocal.compare(vec([({"a": "1"}, 100.0)]), vec([({"a": "1"}, 110.0)]))
    assert bad["same"] is False and bad["worst_rel_diff"] == pytest.approx(0.0909, abs=1e-3)
    gone = promlocal.compare(vec([({"a": "1"}, 1.0), ({"a": "2"}, 1.0)]),
                             vec([({"a": "1"}, 1.0)]))
    assert gone["same"] is False and gone["only_saved"] == [{"a": "2"}]


def test_stored_raw_data_becomes_openmetrics_text(tmp_path):
    ws = tmp_path / "ws"
    f8.write_workspace(ws)
    day = f8.days(1)[0]
    f8.write_day(ws, day, {"vllm:num_requests_running": {"maple": "gauge"}})
    out = tmp_path / "day.om"
    counts = promlocal.write_day(ws / "snapshots" / day, ["vllm:num_requests_running"], out,
                                 lambda lab: True)
    text = out.read_text(encoding="utf-8")
    assert counts == {"vllm:num_requests_running": 8}
    assert text.endswith("# EOF\n")
    first = text.splitlines()[0]
    assert first.startswith('vllm:num_requests_running{llm_d_ai_guide="maple-guide",')
    assert "__name__" not in text


INSTALLED = promlocal.installed() if True else None


@pytest.mark.skipif(not INSTALLED, reason="the pinned prometheus/promtool are not installed")
def test_a_new_rule_replays_through_a_local_prometheus(tmp_path, monkeypatch):
    from detectors.core.tests import helpers
    for name in ("PROM_URL", "PROM_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    ws = tmp_path / "ws"
    f8.write_workspace(ws)
    helpers.write_test_facts(ws)
    std = f8.labels_for("llm_d_epp_std_dev_kv_cache_utilization", "maple", 0)
    for d in f8.days(2):
        f8.write_day(ws, d, {
            "llm_d_epp_request_total": {"maple": "live"},
            "llm_d_epp_std_dev_kv_cache_utilization": {"maple": [("gauge", {"name": "maple-pool",
                                                                            "pod": std["pod"]})]},
            "vllm:kv_cache_usage_perc": {"maple": "gauge"},
            "vllm:num_requests_running": {"maple": "gauge"}})
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "new.yaml").write_text(
        "- id: made-up-running\n  title: Busiest server's running requests\n"
        "  family: imbalance\n  query: 'max(avg_over_time(vllm:num_requests_running"
        "{$VLLM_SELECTOR}[$LOOKBACK]))'\n  unit: count\n  confidence: high\n"
        "  explain: 'Value {value}.'\n  tags: [headroom]\n", encoding="utf-8")
    fit = tmp_path / "fit.yaml"
    fit.write_text("schema: fitted/1\npools:\n  maple:\n    rules:\n      made-up-running:\n"
                   "        state: 'on'\n        why: test\n        levels: {}\n", encoding="utf-8")
    before = f8.tree(ws)
    res = promlocal.replay_local(ws, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit,
                                 days=[f8.days(2)[1]], tools=INSTALLED)
    [day] = res["by_day"]
    row = day["rules"]["made-up-running"]["replay"]
    assert day["ran"] and row["verdict"] == "info" and row["value"] == pytest.approx(10.5)
    # The saved traffic reply is made up, so the local answer differs, and says so.
    assert res["check_summary"]["exact"]["asked"] >= 1
    assert res["check_summary"]["exact"]["same"] < res["check_summary"]["exact"]["asked"]
    assert res["loaded_days"] == f8.days(2)
    assert f8.tree(ws) == before
    assert json.loads((tmp_path / "s" / "replay-local.json").read_text())["prometheus"] == \
        promlocal.VERSION
