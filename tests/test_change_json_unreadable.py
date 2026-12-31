"""A change draft whose change.json can't be read (`ascender cluster change`,
`ascender objective change`): not JSON, not UTF-8, or JSON that is not an
object. Each command that opens the draft stops with one line naming the
file, never a traceback, and writes nothing. Made-up workspaces only,
under tmp_path."""
from __future__ import annotations

import pytest

from ascender import cli, cluster_change as cc, ledger, objective_change as oc, unattended

WHO = "Avery"

CLUSTER = """\
cluster_id: c1
prometheus:
  url: https://prom.example
pools:
  - id: main
    namespace: main-serving
    inference_pool: main-prod
    expected_servers: 4
epps:
  - {name: main-epp, pool: main, role: active, since: null}
"""

BAD = (b"{not json", b"[1, 2]", b"\xff\xfe not utf-8")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _broken(ws, root, body):
    d = ws / root / "broken"
    d.mkdir(parents=True, exist_ok=True)
    (d / "change.json").write_bytes(body)


def _files(ws):
    return {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}


@pytest.mark.parametrize("body", BAD)
def test_load_names_the_file_it_cannot_read(ws, body):
    _broken(ws, cc.ROOT, body)
    _broken(ws, oc.ROOT, body)
    with pytest.raises(cc.ClusterChangeError, match="change.json can't be read"):
        cc.load(ws, "broken")
    with pytest.raises(oc.ObjectiveChangeError, match="change.json can't be read"):
        oc.load(ws, "broken")


@pytest.mark.parametrize("body", BAD)
@pytest.mark.parametrize("cmd,root", [("cluster", cc.ROOT), ("objective", oc.ROOT)])
@pytest.mark.parametrize("args", [("show", "broken"),
                                  ("reject", "broken", "--digest", "a" * 12, "--who", WHO)])
def test_the_commands_stop_with_one_line_and_write_nothing(ws, capsys, body, cmd, root, args):
    _broken(ws, root, body)
    before = _files(ws)
    rc = cli.main([cmd, "change", *args, "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.startswith("STOPPED: ") and "change.json can't be read" in out
    assert out.count("\n") == 1 and "Traceback" not in out
    assert _files(ws) == before
    assert not ledger.read(ledger.workspace_events(ws))
