"""How the real-value check (scripts/check_no_real_values.py) reads a
workspace's cluster.yaml and fact files, and what it refuses. Made-up
workspaces in temp folders only; every value here is invented for this test.
"""
from __future__ import annotations

import gzip
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_no_real_values.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_no_real_values", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("check_no_real_values", mod)    # the dataclasses look it up
    spec.loader.exec_module(mod)
    return mod


chk = _load()

CLUSTER = """\
cluster_id: zq-cluster-7
kubernetes:
  context: zq-serving/api.zq-ctx.invalid:6443/10.66.55.44
pools:
- not a pool
- id: zqpool
  namespace: zq-serving
  inference_pool: zq-ip-single
epps:
- not an epp
- name: zq-router-v7x1
  pool: zqpool
  match: {name: app, value: zq-epp-matcher}
  since: "2031-07-08"
"""


def _ws(tmp_path: Path, cluster: str = CLUSTER) -> Path:
    w = tmp_path / "workspace"
    w.mkdir()
    (w / "cluster.yaml").write_text(cluster)
    return w


def _kinds(values, text: str) -> list[str]:
    return sorted({h.kind for h in chk.search_text(values, "f", text)})


@pytest.fixture
def values(tmp_path):
    return chk.real_values(_ws(tmp_path))


@pytest.mark.parametrize("text, kinds", [
    ("api server api.zq-ctx.invalid", ["host"]),     # a host part of the kube context
    ("a sibling web.zq-ctx.invalid", ["host"]),      # ... and the domain it sits in
    ("ip pool zq-ip-single", ["name"]),               # one InferencePool, not a list
    ("matched by zq-epp-matcher", ["name"]),          # the epp's match value
])
def test_values_from_the_less_common_cluster_yaml_fields_are_found(values, text, kinds):
    assert _kinds(values, text) == kinds


def test_a_kube_context_port_is_not_a_value(values):
    assert _kinds(values, "listening on 6443") == []


def test_the_date_an_epp_came_in_is_a_real_date(values):
    assert _kinds(values, "verified on 2031-07-08") == ["date"]
    assert _kinds(values, "verified on 2031-07-09") == []


def test_entries_that_are_not_mappings_are_skipped_not_a_crash(tmp_path):
    w = _ws(tmp_path, "cluster_id: 7\nkubernetes: [x]\npools: [zz, 3]\nepps: [yy]\n")
    assert chk.real_values(w).count() == {}


@pytest.mark.parametrize("text, why", [
    ("- just\n- a list\n", "cluster.yaml is not a mapping"),
    ("pools: [unclosed\n", "cluster.yaml: cannot read it"),
])
def test_a_cluster_yaml_that_is_not_a_mapping_stops_the_check(tmp_path, text, why):
    with pytest.raises(chk.CheckError, match=why):
        chk.real_values(_ws(tmp_path, text))


def test_a_broken_name_map_stops_the_check(tmp_path):
    w = _ws(tmp_path)
    (w / "name-map.yaml").write_text("schema: something-else/9\nnames: []\n")
    with pytest.raises(chk.CheckError):
        chk.real_values(w)


def test_a_fact_file_that_is_not_text_stops_the_check_and_is_named(tmp_path):
    w = _ws(tmp_path)
    (w / "rules").mkdir()
    (w / "rules" / "fitted.yaml").write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(chk.CheckError, match=r"rules/fitted\.yaml: cannot read it"):
        chk.real_values(w)


def test_a_host_in_a_real_domain_named_in_a_fact_file_is_a_real_host(tmp_path):
    w = _ws(tmp_path, CLUSTER.replace("api.zq-ctx.invalid", "zq-ctx.invalid"))
    (w / "rules").mkdir()
    (w / "rules" / "fitted.yaml").write_text(
        "schema: fitted/1\n# scraped from grafana.zq-ctx.invalid, not from docs.other.invalid\n")
    v = chk.real_values(w)
    hosts = v.patterns["host"].pattern
    assert r"grafana\.zq\-ctx\.invalid" in hosts          # its own host, found
    assert "other" not in hosts                             # a host in another domain is not


# --------------------------------------------------------------------------- #
# Files the check cannot read as text, and paths that are not there
# --------------------------------------------------------------------------- #


def test_a_broken_gz_file_and_a_binary_file_are_searched_by_name_only(values):
    assert chk.search_blob(values, "zq-serving.json.gz", b"not gzip at all") == \
        [chk.Hit("<name>.json.gz", 0, "name")]
    assert chk.search_blob(values, "blob.bin", b"\0zq-serving\0") == []
    good = gzip.compress(b"ns zq-serving\n")
    assert chk.search_blob(values, "ok.gz", good) == [chk.Hit("ok.gz", 1, "name")]


def test_a_path_that_is_not_there_is_refused_with_its_name_masked(values, tmp_path):
    missing = tmp_path / "zq-serving-notes.md"
    with pytest.raises(chk.CheckError) as err:
        chk.search_paths(values, [str(missing)], tmp_path)
    assert "not found" in str(err.value)
    assert "zq-serving" not in str(err.value) and "<name>" in str(err.value)


def test_a_folder_is_searched_without_its_git_folder(values, tmp_path, monkeypatch):
    tree = tmp_path / "tree"
    (tree / ".git").mkdir(parents=True)
    (tree / ".git" / "config").write_text("zq-serving\n")
    (tree / "a.txt").write_text("ok\nzq-serving\n")
    monkeypatch.chdir(tmp_path)
    assert chk.search_paths(values, [str(tree)], tmp_path) == [chk.Hit("tree/a.txt", 2, "name")]


def test_install_outside_a_git_clone_says_it_cannot(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert chk.main(["--install-hook"]) == 2
    assert "cannot install the hook" in capsys.readouterr().err
