"""The vLLM version, from the servers' own logs (owner's go, Nov 30).

vLLM writes its version when it starts. The collector finds that line in
the tail, or remembers it per image digest, or reads the start of the log
once (the third kubectl shape). Open and the code review then know the
commit, "measured", and do not ask the owner.

A fake kubectl answers; the real one is never started. git runs only on
local repos made here.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import detect_fakes as fk
from ascender import codereview
from ascender.cases import versions
from ascender.collect import collect, kube, vllm_info
from detectors.core import scope
from test_collect import CTX, NS, SETTINGS, FakeKubectl, _kubeconfig, answers, pod

DIGEST = "sha256:" + "ab" * 32
OTHER = "sha256:" + "cd" * 32
LINE = ("2026-11-17T08:00:03.123456789Z (APIServer pid=1) INFO 11-17 08:00:03 [api_server.py:"
        "1839] vLLM server version 0.9.9.dev100+g1a2b3c4d5, serving model zmodel")


def head(*rest: str) -> list[str]:
    return ["kubectl", "--context", CTX, "--namespace", NS, "logs", "p-0", "--container",
            "vllm", *rest]


GOOD_HEAD = head("--limit-bytes", "500000", "--timestamps", "--request-timeout", "30s")


# --------------------------------------------------------------------------- #
# The log-start shape
# --------------------------------------------------------------------------- #


def test_the_log_start_shape_is_allowed():
    kube.check_argv(GOOD_HEAD, SETTINGS)
    assert kube.head_argv(SETTINGS, NS, "p-0", "vllm") == GOOD_HEAD


@pytest.mark.parametrize("argv", [
    head("--limit-bytes", "900000", "--timestamps", "--request-timeout", "30s"),
    head("--limit-bytes", "0", "--timestamps", "--request-timeout", "30s"),
    head("--limit-bytes", "lots", "--timestamps", "--request-timeout", "30s"),
    head("--limit-bytes", "500000", "--follow", "--request-timeout", "30s"),
    head("--limit-bytes", "500000", "--previous", "--request-timeout", "30s"),
    head("--limit-bytes", "500000", "--timestamps", "--request-timeout", "9h"),
    head("--since", "500000", "--timestamps", "--request-timeout", "30s"),
    ["kubectl", "--context", CTX, "--namespace", NS, "logs", "../x", "--container", "vllm",
     "--limit-bytes", "500000", "--timestamps", "--request-timeout", "30s"],
    ["kubectl", "--context", CTX, "--namespace", "kube-system", "logs", "p-0", "--container",
     "vllm", "--limit-bytes", "500000", "--timestamps", "--request-timeout", "30s"],
], ids=["too many bytes", "zero bytes", "not a number", "follow", "previous", "timeout",
        "since", "bad pod", "undeclared namespace"])
def test_other_log_start_shapes_are_refused_and_never_started(argv):
    fake = FakeKubectl({("logs", "*"): "x"})
    with pytest.raises(kube.NotAllowed):
        kube.run_kubectl(argv, SETTINGS, runner=fake, environ={})
    assert fake.calls == []


# --------------------------------------------------------------------------- #
# Reading the line, and what the version names
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("line,version", [
    (LINE, "0.9.9.dev100+g1a2b3c4d5"),
    ("INFO 08-01 10:00:00 api_server.py:712] vLLM API server version 0.10.1", "0.10.1"),
    ("INFO Initializing a V1 LLM engine (v0.11.0rc2) with config: model='m'", "0.11.0rc2"),
    ("INFO Launching vLLM (v0.12.0) headless multiproc executor, with head", "0.12.0"),
])
def test_the_version_line_is_found(line, version):
    got = vllm_info.find("noise\n" + line + "\nmore\n")
    assert got["version"] == version and got["line"] == line.strip()


def test_the_timestamp_is_kept_and_no_line_is_none():
    assert vllm_info.find(LINE)["line_at"] == "2026-11-17T08:00:03.123456789Z"
    assert vllm_info.find("INFO started\nversion=1.10.2\n") is None


@pytest.mark.parametrize("version,want", [
    ("0.9.9.dev100+g1a2b3c4d5", {"commit": "1a2b3c4d5", "tag": None}),
    ("0.9.9.dev100+g1a2b3c4d5.d20260101", {"commit": "1a2b3c4d5", "tag": None}),
    ("0.11.0", {"commit": None, "tag": "v0.11.0"}),
    ("0.11.0rc2", {"commit": None, "tag": "v0.11.0rc2"}),
    ("0.11.0+cu128", {"commit": None, "tag": "v0.11.0"}),
    ("0.9.9.dev100", {"commit": None, "tag": None}),
    ("", {"commit": None, "tag": None}),
])
def test_what_a_version_names(version, want):
    assert vllm_info.ref(version) == want


# --------------------------------------------------------------------------- #
# The collector
# --------------------------------------------------------------------------- #


@pytest.fixture
def ws_cluster(tmp_path):
    return scope.load_cluster(fk.write_cluster(tmp_path / "c" / "cluster.yaml", fk.SINGLE))


def _answers(start: str, uid: str = "u1"):
    a = answers()
    pods = json.loads(json.dumps(a[("get", "pods")]))
    for p in pods["items"]:
        p["metadata"]["uid"] = f"{uid}-{p['metadata']['name']}"
        for st in p["status"]["containerStatuses"]:
            if st["name"] == "sidecar":
                st["imageID"] = "reg.example.test/sidecar@" + OTHER
    a[("get", "pods")] = pods

    tail = a[("logs", "*")]

    def logs(argv):
        return start if "--tail" not in argv else tail
    for key in [k for k in a if k[0] == "logs"]:
        a[key] = logs
    return a


def _collect(tmp_path, ws_cluster, fake, day="2026-11-18"):
    env = _kubeconfig(tmp_path)
    snap = tmp_path / "ws" / "snapshots" / day
    (snap / "replies").mkdir(parents=True, exist_ok=True)
    (snap / "replies" / "replies.jsonl").write_text("")
    collect.collect(snap, ws_cluster, SETTINGS, active_epps={"main": ["main-epp-v4"]},
                    workspace=tmp_path / "ws", runner=fake, environ=env,
                    now=lambda: f"{day}T00:10:00Z")
    return json.loads((snap / "versions.json").read_text())


def _starts(fake):
    return sorted((c[6], c[8]) for c in fake.calls if c[5] == "logs" and "--tail" not in c)


def test_the_log_start_is_read_once_per_image_then_remembered(tmp_path, ws_cluster):
    fake = FakeKubectl(_answers("INFO boot\n" + LINE + "\n"))
    v = _collect(tmp_path, ws_cluster, fake)
    # Once per image: decode's vllm, then prefill's vllm is the same digest
    # (remembered), and prefill's sidecar is another one. Never the EPP.
    assert _starts(fake) == [("main-decode-1", "vllm"), ("main-prefill-0", "sidecar")]
    assert {(r["pod"], r["container"]): r["how"] for r in v["vllm_info"]}[
        ("main-prefill-0", "vllm")] == vllm_info.HOW_REMEMBERED
    rows = {(r["component"], r["container"]): r for r in v["vllm_info"]}
    dec = rows[("decode", "vllm")]
    assert dec["version"] == "0.9.9.dev100+g1a2b3c4d5" and dec["commit"] == "1a2b3c4d5"
    assert dec["how"] == vllm_info.HOW_START and dec["line"] == LINE
    cache = json.loads((tmp_path / "ws" / vllm_info.CACHE_FILE).read_text())
    assert cache["images"][DIGEST]["version"] == "0.9.9.dev100+g1a2b3c4d5"

    again = FakeKubectl(_answers("INFO boot\n" + LINE + "\n"))
    v2 = _collect(tmp_path, ws_cluster, again, day="2026-11-19")
    assert _starts(again) == []
    assert {r["how"] for r in v2["vllm_info"]} == {vllm_info.HOW_REMEMBERED}


def test_a_log_start_with_no_line_is_read_again_only_for_a_new_run(tmp_path, ws_cluster):
    fake = FakeKubectl(_answers("INFO boot\nINFO nothing here\n"))
    v = _collect(tmp_path, ws_cluster, fake)
    assert len(_starts(fake)) == 3
    assert all(r["version"] is None and "no vLLM version line" in r["why"]
               for r in v["vllm_info"])
    same = FakeKubectl(_answers("INFO boot\n"))
    v2 = _collect(tmp_path, ws_cluster, same, day="2026-11-19")
    assert _starts(same) == []
    assert all("read again when a new pod" in r["why"] for r in v2["vllm_info"])
    new_pods = FakeKubectl(_answers("INFO boot\n" + LINE + "\n", uid="u2"))
    v3 = _collect(tmp_path, ws_cluster, new_pods, day="2026-11-20")
    # New pods: read again; once the decode pod's start names the version,
    # the prefill pod's same image is remembered.
    assert _starts(new_pods) == [("main-decode-1", "vllm"), ("main-prefill-0", "sidecar")]
    assert {r["version"] for r in v3["vllm_info"]} == {"0.9.9.dev100+g1a2b3c4d5"}


def test_a_tail_with_the_line_needs_no_log_start(tmp_path, ws_cluster):
    a = _answers("never read")
    for key in [k for k in a if k[0] == "logs"]:
        a[key] = "INFO boot\n" + LINE + "\n"
    fake = FakeKubectl(a)
    v = _collect(tmp_path, ws_cluster, fake)
    assert _starts(fake) == []
    assert {r["how"] for r in v["vllm_info"]} == {vllm_info.HOW_TAIL}


def test_no_workspace_reads_no_log_start(tmp_path, ws_cluster):
    fake = FakeKubectl(_answers(LINE))
    snap = tmp_path / "snap"
    snap.mkdir()
    collect.collect(snap, ws_cluster, SETTINGS, active_epps={"main": ["main-epp-v4"]},
                    runner=fake, environ=_kubeconfig(tmp_path))
    assert _starts(fake) == []
    v = json.loads((snap / "versions.json").read_text())
    assert all("no workspace" in r["why"] for r in v["vllm_info"])


def test_a_failed_log_start_says_why_and_is_tried_again(tmp_path, ws_cluster):
    a = _answers("x")
    for key in [k for k in a if k[0] == "logs"]:
        a[key] = (lambda argv: kube.Result(tuple(argv), 1, "", "Error from server (Forbidden)",
                                           None) if "--tail" not in argv else "INFO ok\n")
    v = _collect(tmp_path, ws_cluster, FakeKubectl(a))
    assert all(r["why"] == "could not read the log start: Forbidden" for r in v["vllm_info"])
    fake = FakeKubectl(_answers(LINE))
    _collect(tmp_path, ws_cluster, fake, day="2026-11-19")
    assert _starts(fake) == [("main-decode-1", "vllm"), ("main-prefill-0", "sidecar")]


def test_the_plan_counts_log_starts(ws_cluster):
    plan = collect.plan_calls(ws_cluster)
    assert plan["log_starts_at_most"] > 0 and plan["logs_at_most"] >= plan["log_starts_at_most"]


# --------------------------------------------------------------------------- #
# Open: the commit is measured
# --------------------------------------------------------------------------- #


def _git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def _ws(tmp_path, *, info=None, images=(DIGEST,), cache=None, clone=None):
    ws = tmp_path / "ws"
    day = ws / "snapshots" / "2026-11-21"
    day.mkdir(parents=True)
    (day / "snapshot.json").write_text("{}")
    doc = {"pools": {"main": {"decode": [{"container": "vllm", "image": "reg/x@" + d,
                                          "image_id": "reg/x@" + d} for d in images],
                              "epp": [{"container": "epp", "image": "e", "image_id": "e"}]}}}
    if info is not None:
        doc["vllm_info"] = info
    (day / "versions.json").write_text(json.dumps(doc))
    if cache is not None:
        (ws / vllm_info.CACHE_FILE).write_text(json.dumps(cache))
    (ws / "repos.yaml").write_text(json.dumps({"repos": [
        {"name": "vllm", "clone": str(clone or tmp_path / "no-clone"),
         "components": ["vllm"]}]}))
    return ws


CASE = {"case_id": "c1", "pool_id": "main", "baseline": {"snapshot_id": "2026-11-21"}}


def _cache(version="0.9.9.dev100+g1a2b3c4d5", digest=DIGEST):
    return {"schema": vllm_info.SCHEMA, "not_found": {}, "images": {digest: {
        "version": version, **vllm_info.ref(version), "line": "vLLM server version " + version,
        "read_on": "2026-11-30T00:10:00Z", "pod": "p-0", "container": "vllm"}}}


def _commit(ws):
    return versions.commit_for(ws, CASE, versions.repo_for(ws, "vllm"), "vllm")


def test_the_baseline_days_own_record_is_measured(tmp_path):
    ws = _ws(tmp_path, info=[{"pool": "main", "version": "0.9.9.dev100+g1a2b3c4d5",
                              "how": "log start", "pod": "p-0", "container": "vllm"}])
    got = _commit(ws)
    assert got["how"] == "measured" and got["commit"] == "1a2b3c4d5"
    assert "snapshots/2026-11-21/versions.json vllm_info" in got["source"]


def test_an_older_day_with_the_same_image_digest_is_measured(tmp_path):
    ws = _ws(tmp_path, cache=_cache())
    got = _commit(ws)
    assert got["how"] == "measured" and got["commit"] == "1a2b3c4d5"
    assert "the same image" in got["source"] and vllm_info.CACHE_FILE in got["source"]


def test_an_image_never_read_is_not_guessed(tmp_path):
    ws = _ws(tmp_path, images=(DIGEST, OTHER), cache=_cache())
    got = _commit(ws)
    assert got["how"] == "missing" and got["commit"] is None
    assert "never read" in got["note"]


def test_two_versions_on_one_day_are_not_guessed(tmp_path):
    cache = _cache()
    cache["images"].update(_cache("0.10.1", OTHER)["images"])
    ws = _ws(tmp_path, images=(DIGEST, OTHER), cache=cache)
    assert _commit(ws)["how"] == "missing"


def test_a_release_version_is_its_tag_in_the_clone(tmp_path):
    clone = tmp_path / "vllm"
    clone.mkdir()
    _git("init", "-q", cwd=clone)
    _git("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-q",
         "--allow-empty", "-m", "r", cwd=clone)
    _git("tag", "v0.11.0", cwd=clone)
    sha = _git("rev-parse", "HEAD", cwd=clone)
    ws = _ws(tmp_path, cache=_cache("0.11.0"), clone=clone)
    got = _commit(ws)
    assert got["how"] == "measured" and got["commit"] == sha and "tag v0.11.0" in got["source"]


def test_a_release_tag_the_clone_lacks_is_missing_and_says_why(tmp_path):
    ws = _ws(tmp_path, cache=_cache("0.11.0"))
    got = _commit(ws)
    assert got["how"] == "missing" and "0.11.0" in got["note"]


def test_another_day_is_inferred_not_measured(tmp_path):
    ws = _ws(tmp_path)
    other = ws / "snapshots" / "2026-11-24"
    other.mkdir()
    (other / "snapshot.json").write_text("{}")
    (other / "versions.json").write_text(json.dumps({"pools": {}, "vllm_info": [
        {"pool": "main", "version": "0.9.9.dev100+g1a2b3c4d5", "how": "log start"}]}))
    got = _commit(ws)
    assert got["how"] == "inferred" and got["commit"] == "1a2b3c4d5"
    assert "may have run something else" in got["note"]


# --------------------------------------------------------------------------- #
# The code review's vllm side
# --------------------------------------------------------------------------- #


def test_the_code_review_uses_the_recorded_version(tmp_path):
    ws = _ws(tmp_path, cache=_cache())
    got = codereview.resolve_side(
        ws, unit={"pool_id": "main", "component": "vllm", "roles": ["decode"]}, side="new",
        day="2026-11-21", old_day="2026-11-20", new_day="2026-11-21", repo=None,
        clone_ok=False, cluster=None, owner=None, supplied=[])
    assert got["how"] == "measured" and got["commit"] == "1a2b3c4d5"
    assert got["source"].startswith("vLLM 0.9.9.dev100+g1a2b3c4d5")


# --------------------------------------------------------------------------- #
# A commit asked before the version was recorded: Ascender closes the question
# --------------------------------------------------------------------------- #

from ascender import inbox, moving_on  # noqa: E402
from ascender.cases import stages, store  # noqa: E402
from phase4_fakes import world  # noqa: E402,F401


def test_a_commit_question_closes_once_a_snapshot_names_the_version(world):
    w = world
    (w.ws / "supplied-versions.yaml").unlink()
    (w.ws / "repos.yaml").write_text(
        f"repos:\n  - name: vllm\n    clone: {w.clone}\n    components: [vllm]\n")
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["signals"][0]["key"]["component"] = "vllm"
    q.save(c)
    day = w.ws / "snapshots" / "2026-11-21"
    day.mkdir(parents=True)
    (day / "snapshot.json").write_text("{}")
    (day / "versions.json").write_text(json.dumps({"pools": {"p1": {"decode": [
        {"container": "vllm", "image": "reg/v@" + DIGEST, "image_id": "reg/v@" + DIGEST}]}}}))

    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "waiting"
    (bs,) = res["case"]["blind_spots"]
    assert bs["key"] == "commit:vllm"
    # Nothing recorded yet: still asked, and move-on lists the re-check first.
    assert stages.recheck_commits(w.ws, w.case_id, by="t")["state"] == "still-asked"
    first = [f["command"] for f in moving_on.next_steps(w.ws)["first"]]
    assert f"ascender case recheck-commits {w.case_id}" in first

    # A later snapshot read the same image's log start.
    (w.ws / vllm_info.CACHE_FILE).write_text(json.dumps(_cache(f"0.11.2.dev3+g{w.commit[:9]}")))
    res = stages.recheck_commits(w.ws, w.case_id, by="t")
    assert res["state"] == "found" and w.commit[:9] in res["found"][0]
    c = q.get(w.case_id)
    assert c["waiting"] is None and c["blind_spots"][0]["answered"]["choice"] == "not-needed"
    assert inbox.status(w.ws, {"item_id": bs["item_id"]}) == "handled"
    assert stages.recheck_commits(w.ws, w.case_id, by="t")["state"] == "nothing"
    first = [f["command"] for f in moving_on.next_steps(w.ws)["first"]]
    assert not any("recheck-commits" in x for x in first)

    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened"
    (co,) = res["case"]["checkouts"]
    assert co["commit"] == w.commit and co["commit_how"] == "measured"


# --------------------------------------------------------------------------- #
# A vLLM server by another name (`modelserver`) is code too
# --------------------------------------------------------------------------- #

from ascender.changes import diff  # noqa: E402


def _day(ws, day, digest, *, info=True):
    d = ws / "snapshots" / day
    d.mkdir(parents=True, exist_ok=True)
    doc = {"pools": {"flash": {
        "decode": [{"container": "modelserver", "image": "reg/c@" + digest,
                    "image_id": "reg/c@" + digest}],
        "other": [{"container": "tokenizer", "image": "reg/c@" + digest,
                   "image_id": "reg/c@" + digest}]}}}
    if info:
        doc["vllm_info"] = [{"pool": "flash", "component": "decode", "container": "modelserver",
                             "version": "0.11.0", "how": "log start"}]
    (d / "versions.json").write_text(json.dumps(doc))
    return d


def test_a_modelserver_whose_log_names_vllm_is_reviewed_as_vllm(tmp_path):
    ws = tmp_path / "ws"
    was = diff.version_facts(_day(ws, "2026-11-22", DIGEST))
    now = diff.version_facts(_day(ws, "2026-11-23", OTHER))
    assert was["items"]["flash/decode/modelserver"]["vllm_server"] is True
    assert "vllm_server" not in now["items"]["flash/other/tokenizer"]   # not a server role
    ch = {c["object"]: c for c in diff.diff_versions(was, now)["changes"]}
    assert ch["flash/decode/modelserver"]["code"] is True
    assert ch["flash/other/tokenizer"]["code"] is False
    units = codereview.code_changes({"versions": {"changes": list(ch.values())}}, cluster=None)
    (u,) = units
    assert (u["pool_id"], u["component"], u["containers"]) == ("flash", "vllm", ["modelserver"])
    assert codereview._images(ws, "2026-11-23", "flash", u) == ["reg/c@" + OTHER]


def test_an_older_day_is_known_by_its_digest(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / vllm_info.CACHE_FILE).write_text(json.dumps(_cache("0.11.0")))
    facts = diff.version_facts(_day(ws, "2026-11-21", DIGEST, info=False))
    assert facts["items"]["flash/decode/modelserver"]["vllm_server"] is True
    assert "vllm_server" not in facts["items"]["flash/other/tokenizer"]


# --------------------------------------------------------------------------- #
# The image's own tag (owner, 2026-12-03): a pod started weeks ago has lost
# its log start, but an upstream vLLM image's release tag still names it
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("image,version", [
    ("vllm/vllm-openai:v0.27.1", "0.27.1"),
    ("docker.io/vllm/vllm-openai:0.11.0", "0.11.0"),
    ("vllm/vllm-openai:v0.9.2rc1@sha256:" + "ab" * 32, "0.9.2rc1"),
    ("localhost:5000/vllm/vllm-openai-rocm:v0.10.1.post1", "0.10.1.post1"),
    # Not a vLLM release: no version.
    ("vllm/vllm-openai:latest", None),
    ("vllm/vllm-openai:nightly", None),
    ("vllm/vllm-openai@sha256:" + "ab" * 32, None),
    ("vllm/vllm-openai", None),
    # Another project's image: its tag is its own version, not vLLM's.
    ("us.icr.io/llmd/llm-d-cuda:v0.3.0", None),
    ("ghcr.io/llm-d/llm-d-router-endpoint-picker:v0.10.0", None),
    (None, None),
])
def test_the_tag_of_an_upstream_vllm_image_names_its_release(image, version):
    got = vllm_info.from_tag(image)
    assert (got or {}).get("version") == version
    if got:
        assert got["line"].startswith("image ") and "@" not in got["line"]


def _tagged(a, image="vllm/vllm-openai:v0.27.1"):
    for p in a[("get", "pods")]["items"]:
        for c in p["spec"]["containers"]:
            if c["name"] == "vllm":
                c["image"] = image
    return a


def test_a_log_start_with_no_line_falls_back_to_the_images_release_tag(tmp_path, ws_cluster):
    fake = FakeKubectl(_tagged(_answers("INFO boot\nINFO the start rotated away\n")))
    v = _collect(tmp_path, ws_cluster, fake)
    rows = {(r["pod"], r["container"]): r for r in v["vllm_info"]}
    dec = rows[("main-decode-1", "vllm")]
    assert dec["version"] == "0.27.1" and dec["tag"] == "v0.27.1"
    assert dec["how"] == vllm_info.HOW_TAG and dec["line"] == "image vllm/vllm-openai:v0.27.1"
    # The prefill pod runs the same digest: remembered, and its start not read.
    assert rows[("main-prefill-0", "vllm")]["how"] == vllm_info.HOW_REMEMBERED
    assert _starts(fake) == [("main-decode-1", "vllm"), ("main-prefill-0", "sidecar")]
    # The sidecar's tag is no vLLM release.
    assert rows[("main-prefill-0", "sidecar")]["version"] is None
    cache = json.loads((tmp_path / "ws" / vllm_info.CACHE_FILE).read_text())
    assert cache["images"][DIGEST]["from"] == vllm_info.HOW_TAG
    assert DIGEST not in cache["not_found"]


def test_the_log_start_comes_before_the_tag(tmp_path, ws_cluster):
    v = _collect(tmp_path, ws_cluster, FakeKubectl(_tagged(_answers("INFO boot\n" + LINE))))
    dec = {(r["pod"], r["container"]): r for r in v["vllm_info"]}[("main-decode-1", "vllm")]
    assert dec["how"] == vllm_info.HOW_START and dec["version"] == "0.9.9.dev100+g1a2b3c4d5"


def test_a_start_read_before_with_no_line_still_gets_the_tag(tmp_path, ws_cluster):
    _collect(tmp_path, ws_cluster, FakeKubectl(_answers("INFO boot\n")))
    fake = FakeKubectl(_tagged(_answers("INFO boot\n")))
    v = _collect(tmp_path, ws_cluster, fake, day="2026-11-19")
    assert _starts(fake) == []                      # the same runs: not read again
    assert {r["how"] for r in v["vllm_info"] if r["container"] == "vllm"} == {
        vllm_info.HOW_TAG, vllm_info.HOW_REMEMBERED}


def test_a_day_recorded_before_reads_the_tag_in_its_versions_json(tmp_path):
    ws = _ws(tmp_path)
    p = ws / "snapshots" / "2026-11-21" / "versions.json"
    doc = json.loads(p.read_text())
    doc["pools"]["main"]["decode"][0]["image"] = "vllm/vllm-openai:v0.27.1"
    p.write_text(json.dumps(doc))
    seen = versions.vllm_seen(ws, "2026-11-21", "main")
    assert seen["version"] == "0.27.1" and "whose tag names vLLM 0.27.1" in seen["source"]
    got = _commit(ws)          # the release tag v0.27.1; this clone does not exist
    assert got["how"] == "missing" and "0.27.1" in got["note"]


# --------------------------------------------------------------------------- #
# One commit question per pool and baseline day (owner, 2026-12-03)
# --------------------------------------------------------------------------- #


def _vllm_world(w, *more):
    (w.ws / "supplied-versions.yaml").unlink()
    (w.ws / "repos.yaml").write_text(
        f"repos:\n  - name: vllm\n    clone: {w.clone}\n    components: [vllm]\n")
    q = store.LocalWorkQueue(w.ws)
    ids = [w.case_id] + [w.add_case(cid) for cid in more]
    for cid in ids:
        c = q.get(cid)
        c["signals"][0]["key"]["component"] = "vllm"
        q.save(c)
    day = w.ws / "snapshots" / "2026-11-21"
    day.mkdir(parents=True)
    (day / "snapshot.json").write_text("{}")
    (day / "versions.json").write_text(json.dumps({"pools": {"p1": {"decode": [
        {"container": "vllm", "image": "reg/v@" + DIGEST, "image_id": "reg/v@" + DIGEST}]}}}))
    return q, ids


def _blind_items(ws):
    return [it for it in inbox.items(ws) if it.get("kind") == "blind-spot"
            and inbox.status(ws, it) != "handled"]


def test_findings_of_one_pool_and_day_share_one_commit_question(world):
    w = world
    q, (a, b) = _vllm_world(w, "p1-20261121-y")
    assert stages.open_case(w.ws, a, by="t", tools=w.tools())["state"] == "waiting"
    res = stages.open_case(w.ws, b, by="t", tools=w.tools())
    assert res["state"] == "waiting"
    (asked,) = _blind_items(w.ws)
    (ba,) = q.get(a)["blind_spots"]
    (bb,) = q.get(b)["blind_spots"]
    assert ba["item_id"] == bb["item_id"] == asked["item_id"]
    assert bb["shared_with"] == a and "shared_with" not in ba
    assert "One answer covers every finding of this pool" in inbox.item_text(asked)
    # Open again: still the one item.
    stages.open_case(w.ws, b, by="t", tools=w.tools())
    assert len(_blind_items(w.ws)) == 1 and len(q.get(b)["blind_spots"]) == 1

    # The owner answers it once, for the first finding: both wait no more.
    stages.supply_value(w.ws, a, key="commit:vllm", choice="supply", who="owner",
                        source="inbox", value=w.commit, item_id=asked["item_id"],
                        environ={})
    cb = q.get(b)
    assert cb["waiting"] is None and cb["blind_spots"][0]["answered"]["via"] == a
    got = versions.commit_for(w.ws, cb, versions.repo_for(w.ws, "vllm"), "vllm")
    assert got["how"] == "supplied" and got["commit"] == w.commit and a in got["source"]
    assert stages.open_case(w.ws, b, by="t", tools=w.tools())["state"] == "opened"


def test_an_answer_in_chat_for_the_sharing_finding_answers_the_first_too(world):
    w = world
    q, (a, b) = _vllm_world(w, "p1-20261121-y")
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    stages.open_case(w.ws, b, by="t", tools=w.tools())
    stages.supply_value(w.ws, b, key="commit:vllm", choice="supply", who="owner",
                        source="chat", value=w.commit, environ={})
    assert _blind_items(w.ws) == []
    ca = q.get(a)
    assert ca["waiting"] is None and ca["blind_spots"][0]["answered"]["via"] == b


def test_another_pool_or_baseline_day_asks_its_own_question(world):
    w = world
    q, (a, b) = _vllm_world(w, "p1-20261121-y")
    c = q.get(b)
    c["baseline"] = {"snapshot_id": "2026-11-20"}
    q.save(c)
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    stages.open_case(w.ws, b, by="t", tools=w.tools())
    assert len(_blind_items(w.ws)) == 2
    assert not q.get(b)["blind_spots"][0].get("shared_with")


def test_questions_asked_before_are_folded_into_the_first(world):
    w = world
    q, ids = _vllm_world(w, "p1-20261121-y", "p1-20261121-z")
    for cid in ids:            # each asked its own, as before this change
        c = q.get(cid)
        stages.ask_value(w.ws, c, key="commit:vllm", question=f"which commit? ({cid})",
                         why="missing", by="t")
        q.save(c)
    assert len(_blind_items(w.ws)) == 3
    for cid in ids:
        stages.recheck_commits(w.ws, cid, by="t")
    (left,) = _blind_items(w.ws)
    first = next(cid for cid in ids if q.get(cid)["blind_spots"][0]["item_id"]
                 == left["item_id"])
    for cid in ids:
        c = q.get(cid)
        assert c["waiting"] is None or c["waiting"] == "blind-spot"
        assert [x["item_id"] for x in stages.open_blind_spots(w.ws, c)] == [left["item_id"]]
        if cid != first:
            assert c["blind_spots"][0]["answered"]["choice"] == "same-question"
            assert c["blind_spots"][1]["shared_with"] == first
    # Safe to run twice: nothing more is folded or written.
    for cid in ids:
        stages.recheck_commits(w.ws, cid, by="t")
    assert [it["item_id"] for it in _blind_items(w.ws)] == [left["item_id"]]
    # One answer fills all three.
    stages.supply_value(w.ws, first, key="commit:vllm", choice="supply", who="owner",
                        source="inbox", value=w.commit, item_id=left["item_id"],
                        environ={})
    assert all(not stages.open_blind_spots(w.ws, q.get(cid)) for cid in ids)


def test_a_shared_question_closes_for_all_once_a_snapshot_names_the_version(world):
    w = world
    q, (a, b) = _vllm_world(w, "p1-20261121-y")
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    stages.open_case(w.ws, b, by="t", tools=w.tools())
    (w.ws / vllm_info.CACHE_FILE).write_text(json.dumps(_cache(f"0.11.2.dev3+g{w.commit[:9]}")))
    assert stages.recheck_commits(w.ws, a, by="t")["state"] == "found"
    assert stages.recheck_commits(w.ws, b, by="t")["state"] == "found"
    assert all(q.get(cid)["waiting"] is None for cid in (a, b))
    assert _blind_items(w.ws) == []


# --------------------------------------------------------------------------- #
# "Nobody can tell", held until the evidence changes (owner, 2026-12-04)
# --------------------------------------------------------------------------- #

from ascender import guide  # noqa: E402


def _add_day(ws, day, digest):
    d = ws / "snapshots" / day
    d.mkdir(parents=True, exist_ok=True)
    (d / "snapshot.json").write_text("{}")
    (d / "versions.json").write_text(json.dumps({"pools": {"p1": {"decode": [
        {"container": "vllm", "image": "reg/v@" + digest, "image_id": "reg/v@" + digest}]}}}))


def _on_day(q, cid, day):
    c = q.get(cid)
    c["baseline"] = {"snapshot_id": day}
    q.save(c)


def _say_unknown(w, cid):
    stages.supply_value(w.ws, cid, key="commit:vllm", choice="unknown", who="owner",
                        source="chat", environ={}, note="log start rotated away")


def _entry(ws, cid):
    (e,) = moving_on.next_steps(ws, case_id=cid)["findings"]
    return e


def test_an_unknown_parks_every_finding_on_the_same_image_and_asks_nobody(world):
    w = world
    q, (a, b) = _vllm_world(w, "p1-20261121-y")
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    stages.open_case(w.ws, b, by="t", tools=w.tools())
    (asked,) = _blind_items(w.ws)
    assert "parked" in inbox.item_text(asked)
    _say_unknown(w, a)
    assert _blind_items(w.ws) == []

    # Open again (new flags attached, say): parked, and no new question.
    for cid in (a, b):
        res = stages.open_case(w.ws, cid, by="t", tools=w.tools())
        assert res["state"] == "parked", res
        c = q.get(cid)
        assert c["waiting"] == store.PARKED and c["stage"] == "open"
        assert c["parked"]["held"][0]["case_id"] == a
    assert _blind_items(w.ws) == []
    e = _entry(w.ws, a)
    assert e["stop"] == "parked" and not e["may_go_on"] and "nobody can tell" in e["why"]
    f = next(f for f in guide.build_map(w.ws)["findings"] if f["case_id"] == a)
    assert f["state"] == "parked" and f["group"] == "rest"
    assert "Parked: owner said nobody can tell commit:vllm" in f["state_text"]

    # Another baseline day with the same image: the same code, still held.
    _add_day(w.ws, "2026-11-22", DIGEST)
    c3 = w.add_case("p1-20261122-z")
    c = q.get(c3)
    c["signals"][0]["key"]["component"] = "vllm"
    c["baseline"] = {"snapshot_id": "2026-11-22"}
    q.save(c)
    assert stages.open_case(w.ws, c3, by="t", tools=w.tools())["state"] == "parked"
    assert _blind_items(w.ws) == []

    # A new image on another day: a new question.
    _add_day(w.ws, "2026-11-23", OTHER)
    _on_day(q, c3, "2026-11-23")
    assert stages.open_case(w.ws, c3, by="t", tools=w.tools())["state"] == "waiting"
    assert len(_blind_items(w.ws)) == 1
    assert q.get(c3)["parked"] is None


def test_a_version_read_later_for_the_same_image_unparks_and_opens(world):
    w = world
    q, (a,) = _vllm_world(w)
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    _say_unknown(w, a)
    assert stages.open_case(w.ws, a, by="t", tools=w.tools())["state"] == "parked"
    # A pod restarted on the same image, and its log start was read.
    (w.ws / vllm_info.CACHE_FILE).write_text(json.dumps(_cache(f"0.11.2.dev3+g{w.commit[:9]}")))
    assert versions.park_check(w.ws, q.get(a))["held"] is False
    e = _entry(w.ws, a)
    assert e["step"] == "open" and "evidence changed" in e["why"]
    res = stages.open_case(w.ws, a, by="t", tools=w.tools())
    assert res["state"] == "opened"
    c = q.get(a)
    assert c["parked"] is None and c["waiting"] is None
    assert any(ev.get("detail", {}).get("unparked") for ev in q.events(a))


def test_a_value_given_later_ends_the_park(world):
    w = world
    q, (a,) = _vllm_world(w)
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    _say_unknown(w, a)
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    stages.supply_value(w.ws, a, key="commit:vllm", choice="supply", who="owner",
                        source="chat", value=w.commit, environ={})
    c = q.get(a)
    assert c["waiting"] is None and c["parked"] is None
    assert stages.open_case(w.ws, a, by="t", tools=w.tools())["state"] == "opened"


def test_an_unknown_given_before_evidence_was_kept_still_holds(world):
    """The answer of 2026-12-03 kept no evidence: it gets it from its
    finding's baseline day."""
    w = world
    q, (a, b) = _vllm_world(w, "p1-20261121-y")
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    _say_unknown(w, a)
    c = q.get(a)
    for f in c["supplied_facts"]:
        f.pop("evidence", None)
    for x in c["blind_spots"]:
        x.pop("evidence", None)
    q.save(c)
    assert stages.open_case(w.ws, b, by="t", tools=w.tools())["state"] == "parked"
    assert _blind_items(w.ws) == []


def test_a_question_asked_again_is_closed_by_the_recheck(world):
    """Before this change, Open asked again the next day; the re-check now
    closes that question, and the next Open parks the finding."""
    w = world
    q, (a, b) = _vllm_world(w, "p1-20261121-y")
    stages.open_case(w.ws, a, by="t", tools=w.tools())
    _say_unknown(w, a)
    c = q.get(b)
    stages.ask_value(w.ws, c, key="commit:vllm", question="which commit?", why="missing",
                     by="t")
    c["waiting"] = "blind-spot"
    q.save(c)
    (again,) = _blind_items(w.ws)
    res = stages.recheck_commits(w.ws, b, by="t")
    assert res["state"] == "held" and "nobody can tell" in res["held"][0]
    assert inbox.status(w.ws, again) == "handled"
    c = q.get(b)
    assert c["waiting"] is None
    assert c["blind_spots"][-1]["answered"]["choice"] == "unknown-held"
    assert stages.open_case(w.ws, b, by="t", tools=w.tools())["state"] == "parked"
