"""The three detectors keep one set of rules where the Phase 1 branches had
drifted apart (one rule each, applied to all three, run through the real
tools):

1. detectors.core is the copy in the tool's own checkout, even under
   `python -I` (where an installed copy would otherwise win).
2. The traffic check asks exactly core.traffic.TOOL_QUESTIONS, the same three
   texts in all three tools; the runner asks them too (plus the servers
   question). The old 30m EPP census is gone.
3. A what-if runs only from a snapshot: without --from-snapshot every tool
   (and the runner) refuses, writing nothing.
4. The output header is the top-level "header" key (detector-header/1) of
   each output; outputs go to <out>/<data day>/, a what-if to
   <out>/<data day>/whatif/; and a what-if never writes to the real state.
   tests/test_detect_made_up.py shows it on a made-up cluster.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ascender import detect
from ascender.recorder import lists
from detectors.core import traffic

ROOT = Path(__file__).resolve().parents[1]
DETECTORS = ROOT / "detectors"
TEST_CLUSTER = DETECTORS / "core" / "testdata" / "cluster-test.yaml"
MOMENT = "2026-11-17T23:59:59Z"
CENSUS_30M = re.compile(r"llm_d_epp_request_total\{[^}]*\}\[30m\]")


def _env(tmp: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PROM_TOKEN", "PROM_TOKEN_FILE", "PYTHONPATH")}
    env.update({"PROM_URL": "http://127.0.0.1:9", "PROM_TOKEN_FILE": "/nonexistent",
                "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(tmp / "home")})
    return env


#: Starts one entry point through the real boot file, as the runner does
#: (`run --help` imports the whole tool and needs no network), then says
#: which detectors.core it loaded.
PROBE = """
import runpy, sys
boot, entry = sys.argv[1], sys.argv[2]
sys.argv = [boot, entry, "run", "--help"]
try:
    runpy.run_path(boot, run_name="__main__")
except SystemExit as exc:
    assert exc.code in (0, None), exc.code
print(sys.modules["detectors.core"].__file__)
"""


@pytest.mark.parametrize("tool", detect.TOOLS)
def test_each_tool_uses_its_own_checkouts_core_under_isolated_mode(tool, tmp_path):
    entry = detect.default_programs()[tool]
    done = subprocess.run([sys.executable, "-I", "-B", "-c", PROBE, str(detect.BOOT),
                           str(entry)],
                          cwd=str(tmp_path), env=_env(tmp_path), capture_output=True,
                          text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    assert Path(done.stdout.strip().splitlines()[-1]) == DETECTORS / "core" / "__init__.py"


@pytest.fixture(scope="module")
def dry():
    return lists.run_dry_runs(DETECTORS, MOMENT, cluster_path=TEST_CLUSTER)


@pytest.mark.parametrize("tool", lists.TOOLS)
def test_each_tool_asks_the_three_shared_traffic_questions(tool, dry):
    out = dry[tool]["stdout"]
    for _key, text in traffic.TOOL_QUESTIONS:
        assert text in out, (tool, text)
    assert not CENSUS_30M.search(out), tool


def test_the_runner_asks_the_same_three_and_the_servers_question():
    asked = [q.query for q in traffic.traffic_questions(MOMENT)]
    assert asked[:3] == [t for _k, t in traffic.TOOL_QUESTIONS]
    assert asked[3] == traffic.SERVERS_BY_LABEL_QUERY


@pytest.mark.parametrize("tool", detect.TOOLS)
def test_a_whatif_without_a_snapshot_is_refused_by_every_tool(tool, tmp_path):
    state, out = tmp_path / "state", tmp_path / "out"
    args = detect.tool_args(cluster_path=TEST_CLUSTER, pool_id="maple", state=state, out=out,
                            moment=MOMENT, run_kind="whatif")
    done = subprocess.run(detect.tool_argv(tool, args), cwd=str(tmp_path), env=_env(tmp_path),
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode != 0
    assert "needs --from-snapshot" in done.stderr, done.stderr[-2000:]
    assert not out.exists()
    assert not state.exists() or not any(p.is_file() for p in state.rglob("*"))


def test_the_runner_refuses_a_whatif_without_a_snapshot(tmp_path):
    with pytest.raises(detect.DetectError, match="needs --from-snapshot"):
        detect.run_detect(workspace=tmp_path, cluster_path=TEST_CLUSTER, run_kind="whatif",
                          state_root=tmp_path / "scratch", at=MOMENT,
                          client_factory=lambda c, rm: pytest.fail("Prometheus was asked"))
    assert not (tmp_path / "scratch").exists() and not (tmp_path / "runs").exists()
