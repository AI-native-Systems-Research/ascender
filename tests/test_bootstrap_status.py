"""`ascender bootstrap status`: where first-time setup stands.

Made-up workspaces in temp folders, built one setup stage at a time. No
real workspace is read, nothing is sent, and nothing but git is started:
the .venv check reads files only (a made-up .venv's, and in one test this
checkout's own .venv files), and the kubeconfig is a made-up file.

The repo is a made-up Ascender clone with a few made-up skills, and HOME
is a temp folder (checked not to be the real home), where `Setup` links
those skills as `ascender skills link` does on the owner's yes. So the
skills step is done unless a test says otherwise, and no test reads the
real ~/.agents or ~/.claude.
"""
from __future__ import annotations

import builtins
import io
import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import pwd

import pytest
import yaml

import phase8_fakes as f8
from ascender import cli, skill_links
from ascender.bootstrap import guard, status, steps

ROOT = Path(__file__).resolve().parents[1]
CTX = "made-up/api-demo:6443/me"
SERVER = "https://api.demo.example.test:6443"
#: Headroom's own settings, as a cost model gives them (the standard values).
SETTINGS_YAML = ("windows:\n  window_hours: 24\n  lookback_hours: 24\n  guard_window_days: 7\n"
                 "  absent_window_hours: 24\npinned_config:\n  stale_after_days: 90\n")
FAKE_KUBE_TOKEN = "sha256~BootstrapStatusMadeUpTokenAbCdEf0123"
FAKE_WRITE_CRED = "made-up-write-credential-value-7f3a9"
DAYS = f8.days(3)
GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
#: The made-up clone's skills.
SKILL_NAMES = ("alpha-skill", "beta-skill", "gamma-skill")


# --------------------------------------------------------------------------- #
# A made-up workspace, one stage at a time
# --------------------------------------------------------------------------- #


def fake_repo(tmp_path: Path, *, version: str = "3.12.1", system: str = "false",
              kube: bool = False, installed_from: Path | None = None) -> Path:
    """A repo folder with a made-up .venv: only its files, nothing that runs."""
    repo = tmp_path / "repo"
    venv = repo / ".venv"
    for name in ("python", "ascender"):
        p = venv / "bin" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\nexit 1\n")
        p.chmod(0o755)
    (venv / "pyvenv.cfg").write_text(f"home = /made/up/bin\ninclude-system-site-packages = "
                                     f"{system}\nversion = {version}\n")
    site = venv / "lib" / "python3.12" / "site-packages"
    info = site / "ascender-0.0.1.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "direct_url.json").write_text(json.dumps(
        {"dir_info": {"editable": True}, "url": (installed_from or repo).as_uri()}))
    if kube:
        (site / "kubernetes").mkdir(exist_ok=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "ascender"\nversion = "0"\n')
    for n in SKILL_NAMES:
        (repo / "skills" / n).mkdir(parents=True, exist_ok=True)
        (repo / "skills" / n / "SKILL.md").write_text(f"---\nname: {n}\n---\nMade up.\n")
    return repo


def not_the_real_home(home: Path) -> Path:
    assert home.resolve() != REAL_HOME.resolve()
    assert REAL_HOME.resolve() not in home.resolve().parents
    return home


def link_skills(repo: Path, home: Path) -> None:
    """Link the made-up clone's skills into the made-up home, as `ascender
    skills link` does on the owner's yes."""
    not_the_real_home(home)
    p = skill_links.preview(repo, home, environ={})
    if p["code"]:
        skill_links.write(repo, home, digest=p["code"], who="Avery",
                          quote=f"yes {p['code']}", environ={})
    assert skill_links.check(repo, home, environ={})["done"]


class Setup:
    """Builds the made-up workspace up to a stage; `status()` reads it."""

    def __init__(self, tmp_path: Path, monkeypatch, *, linked: bool = True):
        self.tmp = tmp_path
        self.home = not_the_real_home(tmp_path)
        self.ws = tmp_path / "ws"
        self.repo = fake_repo(tmp_path)
        if linked:
            link_skills(self.repo, self.home)
        self.token = tmp_path / "secret" / "prom-token"
        self.kubeconfig = tmp_path / "kubeconfig"
        self.env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
                    "KUBECONFIG": str(self.kubeconfig)}
        self.complete: set[str] = set()
        from ascender.recorder import daily
        real = daily.day_complete
        monkeypatch.setattr(daily, "day_complete",
                            lambda ws, day, pools=None: day.isoformat() in self.complete
                            or real(ws, day, pools))

    def status(self, **kw) -> dict[str, Any]:
        kw.setdefault("environ", self.env)
        return status.status(self.ws, repo=self.repo, python=(3, 12, 1), **kw)

    # The stages, in setup order.
    def workspace(self):
        self.ws.mkdir(parents=True, exist_ok=True)

    def guard(self, rules=guard.RULES):
        p = self.ws / ".claude" / "settings.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"permissions": {"deny": list(rules),
                                                 "allow": ["Bash(ls *)"]}}))

    def cluster_yaml(self):
        doc = json.loads(json.dumps(f8.CLUSTER))
        doc["prometheus"]["token_file"] = str(self.token)
        doc["kubernetes"] = {"context": CTX, "server": SERVER}
        (self.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))

    def logins(self, mode: int = 0o600):
        self.token.parent.mkdir(parents=True, exist_ok=True)
        self.token.write_text("made-up-prometheus-token\n")
        self.token.chmod(mode)
        self.kubeconfig.write_text(json.dumps({
            "current-context": CTX,
            "contexts": [{"name": CTX, "context": {"cluster": "c1", "user": "u1"}}],
            "clusters": [{"name": "c1", "cluster": {"server": SERVER}}],
            "users": [{"name": "u1", "user": {"token": FAKE_KUBE_TOKEN}}]}))

    def probe(self, held: bool = True):
        p = self.ws / "snapshots" / "_probe" / DAYS[-1] / "probe.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"held_from": "2026-09-16T00:00:00Z" if held else None,
                                 "oldest_day_fully_held": "2026-09-16" if held else None}))

    def files(self):
        clone = self.tmp / "clones" / "made-up-engine"
        clone.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(clone)], check=True)
        (self.ws / "recording.yaml").write_text(f"start: {DAYS[0]}\nepp_info_from: {DAYS[0]}\n")
        (self.ws / "repos.yaml").write_text(yaml.safe_dump(
            {"repos": [{"name": "engine", "clone": str(clone), "components": ["engine"]}]}))
        (self.ws / "collect.yaml").write_text("env_values: []\n")

    def snapshot(self):
        for day in DAYS:                       # recorded from the start, oldest first
            (self.ws / "snapshots" / day).mkdir(parents=True, exist_ok=True)
            self.complete.add(day)

    def pools(self, rows=None):
        snap = self.ws / "snapshots" / DAYS[-1]
        snap.mkdir(parents=True, exist_ok=True)
        (snap / "snapshot.json").write_text(json.dumps({"moment": f8._moment(DAYS[-1])}))
        f8.write_cluster_replies(snap, DAYS[-1], rows)

    def fit_drafts(self):
        for pid in ("maple", "oak", "elm"):
            d = self.ws / "rules" / "drafts" / f"onboard-{pid}-{DAYS[-1]}"
            d.mkdir(parents=True, exist_ok=True)
            (d / "fitted.yaml").write_text(yaml.safe_dump(
                {"schema": "fitted/1", "pools": {pid: {"rules": {}}}}))

    def fit(self, pools=("maple", "oak", "elm")):
        (self.ws / "rules").mkdir(exist_ok=True)
        (self.ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(
            {"schema": "fitted/1", "pools": {p: {"rules": {}} for p in pools}}))

    def baselines(self, pools=("maple", "oak", "elm")):
        for p in pools:
            f = self.ws / "baselines" / p / "rule-pack.yaml"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"schema: baselines/1\npool: {p}\nrules: {{}}\n")

    def cost(self, pools=("maple", "oak", "elm")):
        (self.ws / "cost-models").mkdir(exist_ok=True)
        for p in pools:
            (self.ws / "cost-models" / f"{p}.yaml").write_text(
                "fleet:\n  gpu_count: 2\noutput:\n  default_mode: tokens_only\n"
                + SETTINGS_YAML)

    def goals(self, status_word: str = "draft"):
        def g(pid):
            return {"priorities": ["latency", "reliability", "cost", "throughput"],
                    "goals": [{"id": f"{pid}-e2e", "what": "requests end to end under 10 s",
                               "metric": "e2e_latency_under_10s_fraction",
                               "target": ">= 0.95", "priority": 1}],
                    "constraints": [], "changes_allowed": ["config"]}
        (self.ws / "objective.yaml").write_text(yaml.safe_dump(
            {"status": status_word, "pools": {p: g(p) for p in ("maple", "oak", "elm")}}))

    ORDER = ("workspace", "guard", "cluster_yaml", "logins", "probe", "files", "snapshot",
             "pools", "fit", "baselines", "goals", "cost")

    def upto(self, last: str):
        for name in self.ORDER:
            getattr(self, name)()
            if name == last:
                return


@pytest.fixture
def setup(tmp_path, monkeypatch):
    return Setup(tmp_path, monkeypatch)


def _next(doc):
    n = doc["next"]
    return (n["step"], n["state"]) if n else None


def _row(doc, name):
    return next(r for r in doc["steps"] if r["step"] == name)


def _no_broken_check(doc):
    assert not [r for r in doc["steps"] if r["why"].startswith("could not check")], doc


# --------------------------------------------------------------------------- #
# The step list
# --------------------------------------------------------------------------- #


def test_the_step_list_is_in_setup_order_with_the_guard_first():
    assert steps.NAMES == ("tools", "install", "skills", "workspace", "guard", "cluster-yaml",
                           "logins", "probe", "files", "snapshot", "pools", "fit", "baselines",
                           "goals", "cost")
    assert [s.phase for s in steps.STEPS] == list("AAABCBBDDDDEEEE")
    assert set(status.CHECKS) == set(steps.NAMES)
    assert len(set(steps.NAMES)) == len(steps.NAMES)


def test_the_guard_rules_are_the_host_setup_example():
    text = (ROOT / "references" / "host-setup.md").read_text(encoding="utf-8")
    block = re.search(r"## Example.*?```json\n(.*?)```", text, re.S)
    assert tuple(json.loads(block.group(1))["permissions"]["deny"]) == guard.RULES
    # With the standing rule on: the same list, less the capture rule.
    block = re.search(r"## With the standing rule on.*?```json\n(.*?)```", text, re.S)
    assert tuple(json.loads(block.group(1))["permissions"]["deny"]) == tuple(
        r for r in guard.RULES if r not in guard.DROPPED_WITH_RULE_ON)


def test_the_guard_rules_are_the_setup_page_list():
    text = (ROOT / "docs" / "starter" / "setup.html").read_text(encoding="utf-8")
    # The settings file's block, after the guard command's own block.
    block = re.search(r'<section id="guards">.*?settings\.json</span></div><pre>(.*?)</pre>',
                      text, re.S).group(1)
    assert tuple(re.findall(r'<span class="s">"([^"]+)"</span>', block)) == guard.RULES


# --------------------------------------------------------------------------- #
# Each stage gives the right next step
# --------------------------------------------------------------------------- #


def test_no_workspace_named_says_the_workspace_is_next(setup):
    doc = status.status(None, environ=setup.env, repo=setup.repo, python=(3, 12, 1))
    assert _next(doc) == ("workspace", "next")
    assert "--workspace" in doc["next"]["why"] and doc["workspace"] is None
    assert [r["state"] for r in doc["steps"]][4:] == ["not yet"] * 11


def test_a_workspace_path_with_no_folder_yet_says_make_it(setup):
    doc = setup.status()
    assert _next(doc) == ("workspace", "next")
    assert all(_row(doc, n)["state"] == "done" for n in ("tools", "install", "skills"))
    assert "mkdir -p" in doc["next"]["how"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
@pytest.mark.parametrize("last,want", [
    ("workspace", ("guard", "next")),
    ("guard", ("cluster-yaml", "next")),
    ("cluster_yaml", ("logins", "waiting on you")),
    ("logins", ("probe", "next")),
    ("probe", ("files", "next")),
    ("files", ("snapshot", "next")),
    ("snapshot", ("pools", "next")),
    ("pools", ("fit", "next")),
    ("fit", ("baselines", "next")),
    ("baselines", ("goals", "next")),
    ("goals", ("goals", "waiting on you")),
])
def test_each_stage_gives_the_right_next_step(setup, last, want):
    setup.upto(last)
    doc = setup.status()
    _no_broken_check(doc)
    assert _next(doc) == want, doc["next"]
    i = steps.NAMES.index(want[0])
    assert all(r["state"] == "done" for r in doc["steps"][:i])
    assert doc["done"] is False


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_every_step_done_ends_setup_and_names_the_tick(setup, capsys, monkeypatch):
    setup.upto("cost")
    setup.goals("confirmed")
    doc = setup.status()
    _no_broken_check(doc)
    assert doc["done"] is True and doc["next"] is None
    assert all(r["state"] == "done" for r in doc["steps"])
    assert "ascender-tick" in doc["after"]
    text = "\n".join(status.words(doc))
    assert "Setup is done" in text and "<repo>/skills/ascender-tick/SKILL.md" in text
    # The note: a pool the EPPs report that cluster.yaml does not watch.
    assert any("new-serving/new-pool" in n for n in _row(doc, "pools")["notes"])


def test_a_discover_draft_waits_for_the_owners_yes(setup):
    import hashlib
    setup.upto("guard")
    d = setup.ws / "cluster-discover" / "draft"
    d.mkdir(parents=True)
    data = b"schema: made-up\n"
    sha = hashlib.sha256(data).hexdigest()
    (d / "cluster.yaml").write_bytes(data)
    (d / "draft.json").write_text(json.dumps({"sha256": sha}))
    doc = setup.status()
    assert _next(doc) == ("cluster-yaml", "waiting on you")
    assert f"short code {sha[:12]})" in doc["next"]["why"]
    # Edited after drafting: approve would refuse, so no code is shown.
    (d / "cluster.yaml").write_bytes(data + b"# edited\n")
    doc = setup.status()
    assert _next(doc) == ("cluster-yaml", "next")
    assert "draft it again" in doc["next"]["why"] and sha[:12] not in doc["next"]["why"]
    (d / "cluster.yaml").unlink()
    assert _next(setup.status()) == ("cluster-yaml", "next")


def test_the_guard_says_which_rules_are_missing(setup):
    setup.upto("workspace")
    setup.guard(rules=guard.RULES[:-2])
    doc = setup.status()
    assert _next(doc) == ("guard", "next")
    assert "lacks 2 of the 12 rules" in doc["next"]["why"]
    assert "ascender bootstrap guard --host claude-code" in doc["next"]["how"]


def test_the_guard_file_must_be_a_json_object(setup):
    setup.upto("workspace")
    p = setup.ws / ".claude" / "settings.json"
    p.parent.mkdir(parents=True)
    for text in ("[1]", '{"permissions": [1]}'):
        p.write_text(text)
        why = setup.status()["next"]["why"]
        assert "must be a JSON object" in why and "lacks" not in why


def test_with_the_standing_rule_on_the_capture_rule_is_the_owners_choice(setup, monkeypatch):
    from ascender import standing_rule
    setup.upto("workspace")
    setup.guard(rules=[r for r in guard.RULES if r not in guard.DROPPED_WITH_RULE_ON])
    doc = setup.status()
    assert _next(doc) == ("guard", "next") and "lacks 1 of the 12 rules" in doc["next"]["why"]
    real = standing_rule.covers
    monkeypatch.setattr(standing_rule, "covers", lambda ws, step: standing_rule.Grant(
        True, step, "made up") if step == standing_rule.CAPTURE else real(ws, step))
    row = _row(setup.status(), "guard")
    assert row["state"] == "done" and "capture rule is your choice" in row["why"]
    setup.guard()                              # keeping it is fine too
    assert _row(setup.status(), "guard")["state"] == "done"
    setup.guard(rules=guard.RULES[:-1])
    assert "lacks 1 of the 11 rules" in _row(setup.status(), "guard")["why"]


def test_a_host_ascender_cannot_check_waits_on_the_owner(setup):
    setup.upto("workspace")
    doc = setup.status(host="other")
    assert _next(doc) == ("guard", "waiting on you")
    assert "Bash(gh *)" in doc["next"]["how"]
    assert doc["next"]["who"] == "you"


def test_codex_first_gets_its_rules_file(setup):
    """Ascender writes what Codex can hold first; the rest then waits on
    the owner (tests/test_bootstrap_guard.py)."""
    setup.upto("workspace")
    doc = setup.status(host="codex")
    assert _next(doc) == ("guard", "next")
    assert "ascender bootstrap guard --host codex" in doc["next"]["how"]


def test_later_steps_done_are_shown_done_after_the_next_one(setup):
    setup.upto("workspace")
    setup.cluster_yaml()                       # cluster.yaml before the guard
    doc = setup.status()
    assert _next(doc) == ("guard", "next")
    assert _row(doc, "cluster-yaml")["state"] == "done"
    assert _row(doc, "logins")["state"] == "not yet"


@pytest.mark.parametrize("change,word", [
    ("no_token", "is not there yet"),
    ("group_read", "chmod 600"),
    ("write_only", "you cannot read the token file"),
    ("empty", "is empty"),
    ("no_context", "is not in the kubeconfig"),
])
def test_each_login_problem_is_said(setup, change, word):
    setup.upto("logins")
    if change == "no_token":
        setup.token.unlink()
    elif change == "group_read":
        setup.token.chmod(0o640)
    elif change == "write_only":
        setup.token.chmod(0o200)
    elif change == "empty":
        setup.token.write_text("")
    else:
        setup.kubeconfig.write_text(json.dumps({"contexts": [], "clusters": []}))
    doc = setup.status()
    assert _next(doc) == ("logins", "waiting on you")
    assert word in doc["next"]["why"]


def test_a_broken_kubeconfig_never_shows_its_token(setup, capsys, monkeypatch):
    """YAML's own error text quotes the broken line; here that line is a
    token. Only the file and the line number are said."""
    setup.upto("logins")
    setup.kubeconfig.write_text(
        f"current-context: {CTX}\ncontexts: []\nclusters: []\nusers:\n- name: u1\n"
        f"  user:\n    token: \"{FAKE_KUBE_TOKEN}\n")
    doc = setup.status()
    assert _next(doc) == ("logins", "waiting on you")
    assert f"the kubeconfig {setup.kubeconfig} is not valid YAML (line " in doc["next"]["why"]
    assert FAKE_KUBE_TOKEN not in json.dumps(doc) + "\n".join(status.words(doc))
    _cli_env(monkeypatch, setup)
    for argv in (["bootstrap", "status"], ["bootstrap", "status", "--json"]):
        assert cli.main(argv) == 1
        assert FAKE_KUBE_TOKEN not in capsys.readouterr().out


def test_a_yaml_error_in_any_check_shows_no_file_text(setup, monkeypatch):
    setup.upto("workspace")

    def broken(ctx):
        yaml.safe_load(f"a: \"{FAKE_KUBE_TOKEN}\n")
    monkeypatch.setitem(status.CHECKS, "guard", broken)
    doc = setup.status()
    assert _row(doc, "guard")["why"].startswith(
        "could not check: a file the C guard step reads is not valid YAML")
    assert FAKE_KUBE_TOKEN not in json.dumps(doc)


@pytest.mark.parametrize("text", ['a: "x', "pools: ["])
def test_a_cluster_yaml_that_is_not_yaml_is_one_line_and_the_owners(setup, text):
    setup.upto("guard")
    (setup.ws / "cluster.yaml").write_text(text)
    doc = setup.status()
    assert _next(doc) == ("cluster-yaml", "waiting on you"), doc["next"]
    why = doc["next"]["why"]
    assert why.startswith("cluster.yaml does not load: cluster.yaml is not valid YAML (line ")
    assert "\n" not in why and "scanning" not in why and "parsing" not in why
    assert doc["next"]["who"] == "you" and "by hand" in doc["next"]["how"]


def test_a_cluster_yaml_of_the_wrong_shape_waits_on_the_owner(setup):
    setup.upto("guard")
    (setup.ws / "cluster.yaml").write_text("pools: []\n")
    doc = setup.status()
    assert _next(doc) == ("cluster-yaml", "waiting on you")
    assert "cluster.yaml does not load" in doc["next"]["why"] and "\n" not in doc["next"]["why"]


def test_a_bad_objective_yaml_is_named(setup):
    setup.upto("logins")
    (setup.ws / "objective.yaml").write_text(f'a: "{FAKE_KUBE_TOKEN}\n')
    row = _row(setup.status(), "goals")
    assert row["why"].startswith("objective.yaml is not valid YAML (line ")
    assert FAKE_KUBE_TOKEN not in json.dumps(row)


def test_the_logins_line_says_only_what_was_checked(setup):
    setup.upto("logins")
    doc = yaml.safe_load((setup.ws / "cluster.yaml").read_text())
    del doc["kubernetes"]
    (setup.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    row = _row(setup.status(), "logins")
    assert row["state"] == "done" and "kubectl" not in row["why"]
    assert any("kubectl is never run" in n for n in row["notes"])
    setup.cluster_yaml()
    assert "kubectl knows the context" in _row(setup.status(), "logins")["why"]


def test_paths_in_commands_are_quoted(tmp_path):
    ws = tmp_path / "my ws"
    c = status.check_workspace(status.Context(ws, {}))
    assert c.how == f"`mkdir -p '{ws}'`"


def test_a_probe_that_found_no_data_is_not_done(setup):
    setup.upto("logins")
    setup.probe(held=False)
    doc = setup.status()
    assert _next(doc) == ("probe", "next") and "found no data" in doc["next"]["why"]
    assert "whole windows" in doc["next"]["how"]      # an old probe: ask again


def _probe_doc(setup, doc, day=None):
    day = day or DAYS[-1]
    p = setup.ws / "snapshots" / "_probe" / day / "probe.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"captured_at": f"{day}T01:00:00Z", "held_from": None,
                             "oldest_day_fully_held": None, **doc}))


def _replies(code, n=11, error=None):
    ok = code == "200"
    return {"replies": {"total": n, "ok": n if ok else 0, "failed": 0 if ok else n,
                        "http_status": {code: n}, "first_error": error}}


def _day_after(day: str) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def test_a_probe_whose_every_reply_was_empty_says_so_without_the_token(setup):
    from datetime import date, timedelta
    setup.upto("logins")
    _probe_doc(setup, _replies("200"))
    taken = date.fromisoformat(DAYS[-1])
    n = setup.status(today=taken, tz=EST)["next"]
    assert (n["step"], n["state"]) == ("probe", "waiting on you")
    assert "answered every window question, but holds no vLLM data" in n["why"]
    assert "token" not in n["why"] and "token" not in n["how"]
    # A second probe today asks about the same finished days: wait for the
    # UTC day to end, said as a clock time.
    end = (taken + timedelta(days=1)).isoformat()
    assert "up to the end of yesterday" in n["how"] and f"after 00:00 UTC on {end}" in n["how"]
    # A day later, that day has ended: run it again now, not a day later.
    n = setup.status(today=taken + timedelta(days=1), tz=EST)["next"]
    assert "that day has ended since" in n["how"] and "again now" in n["how"]
    assert "00:00 UTC" not in n["how"]


@pytest.mark.parametrize("code", ["401", "403"])
def test_a_refused_probe_names_the_token(setup, code):
    setup.upto("logins")
    _probe_doc(setup, _replies(code, error=f"HTTP {code}: Unauthorized"))
    n = setup.status()["next"]
    assert (n["step"], n["state"]) == ("probe", "waiting on you")
    assert "refused the token" in n["why"] and "renew the token file" in n["how"]


def test_a_tls_error_points_at_the_ca_bundle(setup):
    setup.upto("logins")
    _probe_doc(setup, _replies("no reply", error="SSLError: HTTPSConnectionPool(host='x'): "
                                                 "[SSL: CERTIFICATE_VERIFY_FAILED] certificate "
                                                 "verify failed"))
    n = setup.status()["next"]
    assert (n["step"], n["state"]) == ("probe", "next")
    assert "CERTIFICATE_VERIFY_FAILED" in n["why"] and "token" not in n["why"]
    assert "prometheus.ca_bundle" in n["how"] and "`ascender cluster discover ca`" in n["how"]
    # The guarded route: preview, the owner's yes, a cluster change on their go.
    assert "`--confirm` on your yes" in n["how"] and "--set-ca-bundle" in n["how"]
    assert "on your go (its short code)" in n["how"] and "never edit cluster.yaml" in n["how"]


def test_other_failures_give_the_first_error(setup):
    setup.upto("logins")
    _probe_doc(setup, _replies("502", error="HTTP 502: Bad Gateway"))
    n = setup.status()["next"]
    assert "requests failed (11 of 11): HTTP 502: Bad Gateway" in n["why"]
    assert "token" not in n["why"]


def test_a_newer_failed_probe_keeps_the_older_data_and_says_why(setup):
    setup.upto("probe")
    _probe_doc(setup, _replies("401", error="HTTP 401: Unauthorized"), _day_after(DAYS[-1]))
    row = _row(setup.status(), "probe")
    assert row["state"] == "done" and "2026-09-16" in row["why"]
    assert any("refused the token" in x and "older probe" in x for x in row["notes"])


def _label_checks(rows):
    from ascender.recorder import record
    q = record.Question(tool="extra", label="server_label.shared-serving", query="x",
                        kind="instant", time=f"{DAYS[-1]}T23:59:59Z")
    r = record.Reply(question=q, captured_at=f"{DAYS[-1]}T01:00:00Z", ok=True, body={
        "status": "success", "data": {"result": [{"metric": m, "value": [0, "1"]} for m in rows]}})
    pools = [p for p in json.loads(json.dumps(f8.CLUSTER))["pools"]]
    return record.read_server_labels([r], pools)


def test_a_server_label_the_metrics_do_not_carry_is_a_note_with_its_fix(setup):
    """A label that matches nothing is a note, not a step left undone
    (owner, 2026-12-08)."""
    setup.upto("probe")
    row = _row(setup.status(), "probe")          # an old probe: no label check yet
    assert row["state"] == "done"
    assert any("oak's server label llm_d_ai_guide=oak-guide is not checked yet" in x
               for x in row["notes"])
    checks = _label_checks([{"namespace": "shared-serving", "model_name": "oak-model"},
                            {"namespace": "shared-serving", "model_name": "elm-model"}])
    _probe_doc(setup, {"held_from": "2026-09-16T00:00:00Z",
                       "oldest_day_fully_held": "2026-09-16", "server_labels": checks},
               _day_after(DAYS[-1]))
    row = _row(setup.status(), "probe")
    assert row["state"] == "done"
    (note,) = [x for x in row["notes"] if x.startswith("pool oak:")]
    assert "no vLLM series in shared-serving carries llm_d_ai_guide=oak-guide" in note
    assert "model_name" in note and "its questions match nothing" in note
    assert "--set-server-label oak=model_name=oak-model" in note


def test_a_server_label_not_seen_beside_a_running_pool_is_a_note(setup):
    """oak scaled to 0 all week, elm up in the same namespace: oak may just
    be off, so its label is not called wrong."""
    setup.upto("probe")
    checks = _label_checks([{"namespace": "shared-serving", "llm_d_ai_guide": "elm-guide",
                             "model_name": "elm-model"}])
    assert (checks["oak"]["state"], checks["elm"]["state"]) == ("not_seen", "matches")
    _probe_doc(setup, {"held_from": "2026-09-16T00:00:00Z",
                       "oldest_day_fully_held": "2026-09-16", "server_labels": checks},
               _day_after(DAYS[-1]))
    row = _row(setup.status(), "probe")
    assert row["state"] == "done"
    assert any("oak's server label llm_d_ai_guide=oak-guide was not seen" in x and
               "elm-guide" in x for x in row["notes"])


def test_a_server_label_on_a_pool_alone_in_its_namespace_does_not_block(setup):
    """maple is alone in maple-serving: its questions use the namespace
    only, so a label that matches nothing is a note."""
    setup.upto("probe")
    doc = yaml.safe_load((setup.ws / "cluster.yaml").read_text())
    doc["pools"][0]["server_label"] = {"name": "llm_d_ai_guide", "value": "maple-guide"}
    (setup.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    from ascender.recorder import record
    q = record.Question(tool="extra", label="server_label.maple-serving", query="x",
                        kind="instant", time=f"{DAYS[-1]}T23:59:59Z")
    r = record.Reply(question=q, captured_at=f"{DAYS[-1]}T01:00:00Z", ok=True, body={
        "status": "success", "data": {"result": [
            {"metric": {"namespace": "maple-serving", "model_name": "maple-model"},
             "value": [0, "1"]}]}})
    checks = record.read_server_labels([r], doc["pools"])
    assert checks["maple"]["state"] == "no_match" and checks["maple"]["shared"] is False
    _probe_doc(setup, {"held_from": "2026-09-16T00:00:00Z",
                       "oldest_day_fully_held": "2026-09-16", "server_labels": checks},
               _day_after(DAYS[-1]))
    row = _row(setup.status(), "probe")
    assert row["state"] == "done"
    assert any("maple's server label llm_d_ai_guide=maple-guide matches no vLLM series" in x
               and "alone in its namespace" in x for x in row["notes"])


def test_a_server_label_that_cannot_be_checked_yet_is_a_note(setup):
    """Every server in the namespace scaled to 0: not called wrong."""
    setup.upto("probe")
    _probe_doc(setup, {"held_from": "2026-09-16T00:00:00Z",
                       "oldest_day_fully_held": "2026-09-16", "server_labels": _label_checks([])},
               _day_after(DAYS[-1]))
    row = _row(setup.status(), "probe")
    assert row["state"] == "done"
    assert any("oak's server label llm_d_ai_guide=oak-guide cannot be checked yet" in x
               for x in row["notes"])


def test_a_server_label_changed_since_the_probe_is_checked_again(setup):
    setup.upto("probe")
    checks = _label_checks([{"namespace": "shared-serving", "llm_d_ai_guide": "elm-guide"}])
    checks["oak"]["value"] = "old-guide"
    _probe_doc(setup, {"held_from": "2026-09-16T00:00:00Z",
                       "oldest_day_fully_held": "2026-09-16", "server_labels": checks},
               _day_after(DAYS[-1]))
    row = _row(setup.status(), "probe")
    assert row["state"] == "done"
    assert any("not the llm_d_ai_guide=old-guide the probe checked" in x for x in row["notes"])


def test_a_role_label_the_series_do_not_carry_is_a_note_with_its_fix(setup):
    """Issue #239: the servers carry their role in another label, so every
    role-filtered rule reads nothing. A note with the label to set."""
    setup.upto("probe")
    from ascender.recorder import record
    q = record.Question(tool="extra", label="server_label.shared-serving", query="x",
                        kind="instant", time=f"{DAYS[-1]}T23:59:59Z")
    r = record.Reply(question=q, captured_at=f"{DAYS[-1]}T01:00:00Z", ok=True, body={
        "status": "success", "data": {"result": [
            {"metric": {"namespace": "shared-serving", "llm_d_ai_guide": "oak-guide",
                        "pd_role": role}, "value": [0, "1"]} for role in ("prefill", "decode")]}})
    pools = json.loads(json.dumps(f8.CLUSTER))["pools"]
    roles = record.read_role_labels([r], pools)
    assert roles["oak"]["state"] == "no_match"
    _probe_doc(setup, {"held_from": "2026-09-16T00:00:00Z",
                       "oldest_day_fully_held": "2026-09-16", "role_labels": roles},
               _day_after(DAYS[-1]))
    row = _row(setup.status(), "probe")
    assert row["state"] == "done"
    (note,) = [x for x in row["notes"] if x.startswith("pool oak:")]
    assert "role label llm_d_ai_role" in note and "`role_label: pd_role` on pool oak" in note
    # Once cluster.yaml names another role label, the old check says nothing.
    doc = yaml.safe_load((setup.ws / "cluster.yaml").read_text())
    for p in doc["pools"]:
        if p["id"] == "oak":
            p["role_label"] = "pd_role"
    (setup.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    row = _row(setup.status(), "probe")
    assert not any(x.startswith("pool oak:") and "role label" in x for x in row["notes"])


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_d_files_say_what_is_missing_or_wrong(setup):
    """A missing file is the agent's to draft. One that is there but wrong
    is the owner's to edit: `bootstrap files draft` never changes it."""
    setup.upto("probe")
    (setup.ws / "recording.yaml").write_text(f"start: {DAYS[0]}\n")
    doc = setup.status()
    assert _next(doc) == ("files", "next")
    assert "repos.yaml, collect.yaml" in doc["next"]["why"]

    def owners(word, *files):
        doc = setup.status()
        assert _next(doc) == ("files", "waiting on you"), doc["next"]
        assert word in doc["next"]["why"] and doc["next"]["who"] == "you"
        for f in files:
            assert f in doc["next"]["how"]
        assert "by hand" in doc["next"]["how"]
    (setup.ws / "recording.yaml").write_text("epp_info_from: 2026-01-01\n")
    (setup.ws / "repos.yaml").write_text("repos: []\n")
    (setup.ws / "collect.yaml").write_text("env_values: []\n")
    owners("recording.yaml has no start day", "recording.yaml", "repos.yaml")
    (setup.ws / "recording.yaml").write_text("start: soon\n")
    owners("is not a date like YYYY-MM-DD", "recording.yaml")
    (setup.ws / "recording.yaml").write_text(f"start: {DAYS[0]}\nendpoint_lists_from: soon\n")
    owners("endpoint_lists_from is not a date", "recording.yaml")
    setup.files()
    (setup.ws / "collect.yaml").write_text("env_values: [HF_TOKEN]\n")
    owners("look like secrets", "collect.yaml")
    setup.files()
    (setup.ws / "repos.yaml").write_text(yaml.safe_dump(
        {"repos": [{"name": "engine", "clone": str(setup.tmp / "no-such-clone")}]}))
    owners("not a git folder", "git clone")


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_started_day_that_is_not_complete_is_said(setup):
    setup.upto("files")
    (setup.ws / "snapshots" / DAYS[0]).mkdir(parents=True)
    doc = setup.status()
    assert _next(doc) == ("snapshot", "next") and "none complete yet" in doc["next"]["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_snapshot_that_stopped_part_way_is_not_done(setup):
    """Oldest first: the older days are complete, the last one is started
    but not complete. Status says so, and counts only the complete days."""
    setup.upto("files")
    for day in DAYS:
        (setup.ws / "snapshots" / day).mkdir(parents=True)
    setup.complete.update(DAYS[:-1])
    doc = setup.status()
    assert _next(doc) == ("snapshot", "next"), doc["next"]
    why = doc["next"]["why"]
    assert why.startswith("2 day(s) complete, but 1 day(s)") and DAYS[-1] in why
    assert "run the snapshot preview again" in why.lower()
    # A day missing in the middle is said too.
    setup.complete.add(DAYS[-1])
    setup.complete.discard(DAYS[1])
    (setup.ws / "snapshots" / DAYS[1]).rmdir()
    doc = setup.status()
    assert _next(doc) == ("snapshot", "next") and DAYS[1] in doc["next"]["why"]
    (setup.ws / "snapshots" / DAYS[1]).mkdir()
    setup.complete.add(DAYS[1])
    row = _row(setup.status(), "snapshot")
    assert row["state"] == "done" and f"({len(DAYS)} complete day(s) stored)" in row["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_day_folders_before_the_recording_start_are_not_counted(setup):
    """A day folder from before recording.yaml's start (an import from
    before setup) is not one the snapshot records: it never holds the step
    back, and a note says it is not counted."""
    from datetime import date, timedelta
    setup.upto("snapshot")
    first = date.fromisoformat(DAYS[0])
    old = [(first - timedelta(days=n)).isoformat() for n in (3, 2)]
    for day in old:                            # started, never complete
        (setup.ws / "snapshots" / day).mkdir(parents=True)
    row = _row(setup.status(), "snapshot")
    assert row["state"] == "done", row
    assert f"({len(DAYS)} complete day(s) stored)" in row["why"]
    assert any(n.startswith(f"2 day folder(s) before the recording start {DAYS[0]} "
                            f"({old[0]} to {old[1]})") for n in row["notes"]), row["notes"]
    # A missing day from the start on is still said.
    setup.complete.discard(DAYS[1])
    row = _row(setup.status(), "snapshot")
    assert row["state"] != "done" and DAYS[1] in row["why"] and old[0] not in row["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_newer_finished_days_not_recorded_yet_are_a_note(setup, monkeypatch):
    from datetime import date, timedelta
    setup.upto("snapshot")
    later = date.fromisoformat(DAYS[-1]) + timedelta(days=3)
    row = _row(setup.status(today=later), "snapshot")
    assert row["state"] == "done"
    assert any(n.startswith("2 newer finished day(s) are not recorded yet") for n in
               row["notes"]), row["notes"]
    # The day just finished is not counted until it is over.
    today = date.fromisoformat(DAYS[-1]) + timedelta(days=1)
    assert _row(setup.status(today=today), "snapshot")["notes"] == []


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_newer_half_recorded_day_does_not_make_a_pools_mismatch(setup):
    """The census reads the newest complete day, not a newer one cut short."""
    setup.upto("cost")
    setup.goals("confirmed")
    newer = setup.ws / "snapshots" / "2099-01-01" / "replies"
    newer.mkdir(parents=True)
    (newer / "replies.jsonl").write_text("")
    doc = setup.status()
    _no_broken_check(doc)
    assert doc["done"] is True, doc["next"]
    assert DAYS[-1] in _row(doc, "pools")["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_complete_day_whose_epp_replies_cannot_be_read_is_no_mismatch(setup):
    setup.upto("snapshot")                     # complete, but no replies saved
    doc = setup.status()
    assert _next(doc) == ("pools", "next")
    assert "cannot be read yet" in doc["next"]["why"]
    assert "report no such pool" not in doc["next"]["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_the_pools_command_names_the_day_status_read(setup):
    setup.upto("snapshot")
    rows = f8.default_cluster_rows()
    rows["epp_pools"] = [r for r in rows["epp_pools"] if r[0].get("name") != "elm-pool"]
    setup.pools(rows)
    newer = setup.ws / "snapshots" / "2099-01-01" / "replies"
    newer.mkdir(parents=True)
    (newer / "replies.jsonl").write_text("")
    doc = setup.status()
    assert _next(doc) == ("pools", "next")
    assert f"`ascender rules pools --day {DAYS[-1]}`" in doc["next"]["how"]
    assert "cluster change draft" in doc["next"]["how"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_an_active_epp_that_does_not_match_is_a_mismatch(setup):
    setup.upto("snapshot")
    rows = f8.default_cluster_rows()
    # The traffic now goes through maple's spare EPP.
    rows["traffic"] = [(lab, 0.0 if v == 900.0 else (900.0 if lab.get(
        "app_kubernetes_io_name") == "maple-epp-v1" else v)) for lab, v in rows["traffic"]]
    setup.pools(rows)
    doc = setup.status()
    assert _next(doc) == ("pools", "next")
    assert "maple-epp-v1" in doc["next"]["why"] and "maple-epp-v2" in doc["next"]["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_declared_pool_the_epps_do_not_report_is_a_mismatch(setup):
    setup.upto("snapshot")
    rows = f8.default_cluster_rows()
    rows["epp_pools"] = [r for r in rows["epp_pools"] if r[0].get("name") != "elm-pool"]
    rows["traffic"] = [r for r in rows["traffic"]
                       if r[0].get("app_kubernetes_io_name") != "elm-epp-v1"]
    setup.pools(rows)
    doc = setup.status()
    assert _next(doc) == ("pools", "next")
    assert "pool elm (shared-serving): the EPPs report no such pool" in doc["next"]["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_draft_fit_waits_on_the_owner_and_a_missing_one_is_next(setup):
    setup.upto("pools")
    setup.fit_drafts()
    doc = setup.status()
    assert _next(doc) == ("fit", "waiting on you")
    assert f"onboard-maple-{DAYS[-1]}" in doc["next"]["why"]
    # The why names the command that writes it (`ascender rules adopt`).
    assert (f"`ascender rules adopt --pool maple --draft rules/drafts/onboard-maple-"
            f"{DAYS[-1]}`") in doc["next"]["why"]
    assert doc["next"]["how"].startswith("`ascender rules adopt --pool maple")
    setup.fit(pools=("maple",))
    (setup.ws / "rules" / "drafts" / f"onboard-oak-{DAYS[-1]}" / "fitted.yaml").unlink()
    doc = setup.status()
    assert _next(doc) == ("fit", "next")
    assert "no fit yet for: oak" in doc["next"]["why"]
    assert "--pool oak" in doc["next"]["how"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
@pytest.mark.parametrize("text,word", [
    ("schema: fitted/2\npools: {}\n", "its schema must be"),
    ("schema: fitted/1\npools: [maple]\n", "its pools must be a mapping"),
    ("- maple\n", "it must be a mapping"),
    ('schema: fitted/1\npools: {maple: {rules: "x"}}\n', "maple:"),
    ('schema: "fitted/1\n', "rules/fitted.yaml is not valid YAML (line "),
])
def test_a_fitted_yaml_of_the_wrong_shape_waits_on_the_owner(setup, text, word):
    """`rules adopt` stops on such a file, so only the owner's edit fixes it."""
    setup.upto("pools")
    setup.fit_drafts()
    (setup.ws / "rules" / "fitted.yaml").write_text(text)
    doc = setup.status()
    assert _next(doc) == ("fit", "waiting on you"), doc["next"]
    assert word in doc["next"]["why"] and "\n" not in doc["next"]["why"]
    assert doc["next"]["who"] == "you" and "by hand" in doc["next"]["how"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
@pytest.mark.parametrize("text", ["", "schema: fitted/1\npools:\n"])
def test_an_empty_fitted_yaml_is_no_pool_fitted_yet(setup, text):
    setup.upto("pools")
    (setup.ws / "rules").mkdir()
    (setup.ws / "rules" / "fitted.yaml").write_text(text)
    doc = setup.status()
    assert _next(doc) == ("fit", "next")
    assert "no fit yet for: maple, oak, elm" in doc["next"]["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_goals_that_fail_the_check_are_next(setup):
    setup.upto("goals")
    doc = yaml.safe_load((setup.ws / "objective.yaml").read_text())
    del doc["pools"]["elm"]
    (setup.ws / "objective.yaml").write_text(yaml.safe_dump(doc))
    out = setup.status()
    assert _next(out) == ("goals", "next") and "'elm' has no goals" in out["next"]["why"]
    # Confirmed: `objective draft` refuses it, so only the owner's edit fixes it.
    doc["status"] = "confirmed"
    (setup.ws / "objective.yaml").write_text(yaml.safe_dump(doc))
    out = setup.status()
    assert _next(out) == ("goals", "waiting on you")
    assert "is confirmed, but" in out["next"]["why"] and "by hand" in out["next"]["how"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_draft_goals_wait_for_objective_confirm_and_are_done_after_it(setup, monkeypatch):
    from ascender import objective, unattended
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    setup.upto("goals")
    out = setup.status()
    assert _next(out) == ("goals", "waiting on you")
    assert "not confirmed" in out["next"]["why"]
    how = out["next"]["how"]
    assert "`ascender objective confirm`" in how
    assert "`ascender objective confirm approve --digest CODE --who NAME" in how
    code = objective.confirm_preview(setup.ws)["code"]
    objective.confirm(setup.ws, digest=code, who="Robin", quote=f"yes {code}", environ={})
    out = setup.status()
    assert _row(out, "goals")["state"] == "done"
    assert "confirmed for every pool" in _row(out, "goals")["why"]


# --------------------------------------------------------------------------- #
# E baselines and E cost model: until both are there, no detector runs
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_missing_baselines_are_next_and_a_broken_file_waits_on_the_owner(setup):
    setup.upto("fit")
    setup.baselines(pools=("maple",))
    doc = setup.status()
    assert _next(doc) == ("baselines", "next")
    assert "no baselines file yet for: oak, elm" in doc["next"]["why"]
    assert doc["next"]["how"].startswith("`ascender bootstrap baselines`")
    (setup.ws / "baselines" / "oak").mkdir(parents=True)
    (setup.ws / "baselines" / "oak" / "rule-pack.yaml").write_text("rules: [unclosed\n")
    doc = setup.status()
    assert _next(doc) == ("baselines", "waiting on you")
    assert "oak" in doc["next"]["why"] and "by hand" in doc["next"]["how"]
    assert "unclosed" not in doc["next"]["why"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_cost_model_is_drafted_then_written_with_the_owners_values(setup):
    from ascender.bootstrap import cost
    setup.upto("goals")
    setup.goals("confirmed")
    doc = setup.status()
    assert _next(doc) == ("cost", "next") and doc["done"] is False
    assert doc["next"]["how"] == "`ascender rules cost-draft --pool maple`"
    for pid in ("maple", "oak", "elm"):
        d = setup.ws / "rules" / "drafts" / f"onboard-{pid}-{DAYS[-1]}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "cost-model.yaml").write_text(
            "fleet:\n  gpus_per_pod: 2\n  gpu_price:\n    value: null\n"
            "    OWNER: the price per GPU hour\n"
            "cost:\n  usd_per_gpu_hour: null\n  OWNER: the price\n" + SETTINGS_YAML)
    doc = setup.status()
    assert _next(doc) == ("cost", "next")
    assert "waits for your values and your yes" in doc["next"]["why"]
    assert "`ascender bootstrap cost --pool maple --set KEY=VALUE ...`" in doc["next"]["how"]
    # The owner gives one value and leaves the other empty: done, with a
    # note on what is left.
    for pid in ("maple", "oak", "elm"):
        sets = ["cost.usd_per_gpu_hour=2.5"]
        p = cost.plan(setup.ws, pid, sets)
        cost.write(setup.ws, pid, sets, digest=p["code"], who="Robin",
                   quote=f"yes {p['code']}", environ={})
    doc = setup.status()
    row = _row(doc, "cost")
    assert doc["done"] is True and row["state"] == "done" and "is watched" in row["why"]
    assert any("still leaves 1 value(s) empty" in n for n in row["notes"]), row["notes"]
    (setup.ws / "cost-models" / "oak.yaml").write_text("- a list\n")
    doc = setup.status()
    assert _next(doc) == ("cost", "waiting on you") and "oak" in doc["next"]["why"]
    # Issue #10: a cost model that leaves one of headroom's own settings
    # empty is a problem, not a note: headroom cannot run on it.
    # The price left empty too: that one stays a note, and the setting is
    # counted once, as a problem, never also as an empty value.
    (setup.ws / "cost-models" / "oak.yaml").write_text(
        SETTINGS_YAML.replace("lookback_hours: 24", "lookback_hours: null")
        + "cost:\n  usd_per_gpu_hour: null\n")
    doc = setup.status()
    row = _row(doc, "cost")
    assert _next(doc) == ("cost", "waiting on you") and row["state"] != "done"
    assert "windows.lookback_hours is empty" in doc["next"]["why"]
    assert any("oak.yaml still leaves 1 value(s) empty" in n for n in row["notes"]), row["notes"]
    # Issue #19: an empty value never stops headroom; the note says which
    # empty values headroom reads, and never that a run stops.
    note = next(n for n in row["notes"] if "oak.yaml still leaves" in n)
    assert "headroom runs and leaves out only what needs them" in note
    assert "The ones headroom reads: cost.usd_per_gpu_hour" in note
    assert "stops" not in note and "#19" not in note
    # Not only an empty one: what headroom refuses, status calls a problem
    # too, a missing one included (headroom raises MissingConstant on it).
    for text, word in ((SETTINGS_YAML.replace("lookback_hours: 24", "lookback_hours: 24h"),
                        "windows.lookback_hours is '24h', not a whole number above 0"),
                       (SETTINGS_YAML.replace("  guard_window_days: 7\n", ""),
                        "windows.guard_window_days is missing")):
        (setup.ws / "cost-models" / "oak.yaml").write_text(text)
        doc = setup.status()
        assert _next(doc) == ("cost", "waiting on you")
        assert word in doc["next"]["why"], doc["next"]["why"]
    # A value given by hand that headroom cannot use: an entry setting out
    # of range or a price below 0 is a note (headroom runs, and skips the
    # entry or reads the price as not given); a mode that is not one is a
    # problem (every run stops on it).
    (setup.ws / "cost-models" / "oak.yaml").write_text(
        SETTINGS_YAML + "nixl_expiry:\n  reprefills_per_expiry: -1\n"
        "cost:\n  usd_per_gpu_hour: -3\n")
    row = _row(setup.status(), "cost")
    note = next(n for n in row["notes"] if "cannot use" in n)
    assert "nixl_expiry.reprefills_per_expiry is -1, not a number above 0" in note
    assert "cost.usd_per_gpu_hour is -3, not a number of 0 or more" in note
    (setup.ws / "cost-models" / "oak.yaml").write_text(
        SETTINGS_YAML + "output:\n  default_mode: dollars\n")
    doc = setup.status()
    assert _next(doc) == ("cost", "waiting on you")
    assert "output.default_mode as 'dollars'" in doc["next"]["why"], doc["next"]["why"]
    # An unquoted date that is not a real day loads (as no date), never a
    # stop: headroom reads it as undated too.
    (setup.ws / "cost-models" / "oak.yaml").write_text(SETTINGS_YAML.replace(
        "pinned_config:", "pinned_config:\n  values:\n    engine_ttl:\n      value: -1\n"
        "      verified_on: 2026-02-30\n      OWNER: give it", 1))
    row = _row(setup.status(), "cost")
    assert any("engine_ttl.verified_on" in n for n in row["notes"]), row["notes"]


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_setup_is_done_only_when_every_pool_is_watched(setup):
    from ascender import pool_state
    setup.upto("cost")
    setup.goals("confirmed")
    doc = setup.status()
    assert doc["done"] is True
    assert all(pool_state.pool_state(setup.ws, p).watched for p in ("maple", "oak", "elm"))
    (setup.ws / "cost-models" / "elm.yaml").unlink()
    doc = setup.status()
    assert doc["done"] is False and _next(doc) == ("cost", "next")
    assert not pool_state.pool_state(setup.ws, "elm").watched


# --------------------------------------------------------------------------- #
# A tools and A install
# --------------------------------------------------------------------------- #


def test_old_python_or_no_git_waits_on_the_owner(setup):
    doc = status.status(setup.ws, environ={"PATH": str(setup.tmp / "empty"),
                                           "HOME": str(setup.home)},
                        repo=setup.repo, python=(3, 10, 4))
    assert _next(doc) == ("tools", "waiting on you")
    assert "Python 3.11 or newer (this is 3.10.4)" in doc["next"]["why"]
    assert "git" in doc["next"]["why"]


@pytest.mark.parametrize("kw,word", [
    ({"kube": True}, "pip uninstall kubernetes"),
    ({"version": "3.10.2"}, "Python 3.10.2"),
    ({"system": "true"}, "--system-site-packages"),
    ({"installed_from": Path("/made/up/other-checkout")}, "not from this repo"),
])
def test_the_install_check_finds_what_is_wrong(tmp_path, kw, word):
    repo = fake_repo(tmp_path, **kw)
    c = status.check_install(status.Context(None, {}, repo=repo))
    assert not c.done and word in (c.why + (c.how or "")), c.why


def test_the_install_check_finds_no_venv_or_no_command(tmp_path):
    c = status.check_install(status.Context(None, {}, repo=tmp_path / "none"))
    assert not c.done and c.why.startswith("no ")
    repo = fake_repo(tmp_path)
    (repo / ".venv" / "bin" / "ascender").unlink()
    c = status.check_install(status.Context(None, {}, repo=repo))
    assert not c.done and "is not there" in c.why and "pip install -e" in c.how
    repo = fake_repo(tmp_path)
    c = status.check_install(status.Context(None, {}, repo=repo))
    assert c.done and "Python 3.12.1" in c.why


def test_the_install_check_reads_this_repos_own_venv():
    """The real check, on this checkout's own .venv (its files only)."""
    if not (ROOT / ".venv" / "bin" / "python").is_file():
        pytest.skip("this checkout has no .venv")
    c = status.check_install(status.Context(None, dict(os.environ), repo=ROOT))
    assert c.done, c.why


# --------------------------------------------------------------------------- #
# A skills: the same plan as `ascender skills link`, in a made-up home
# --------------------------------------------------------------------------- #


def _skills(doc):
    return _row(doc, "skills")


def tree(root: Path) -> dict[str, str]:
    """Every path under root, with what it is (no link followed)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            q = Path(dirpath) / n
            out[str(q.relative_to(root))] = ("link:" + os.readlink(q) if q.is_symlink()
                                             else "folder" if q.is_dir() else "file")
    return out


@pytest.fixture
def unlinked(tmp_path, monkeypatch):
    """The made-up setup with no skill linked yet."""
    return Setup(tmp_path, monkeypatch, linked=False)


def test_the_skills_step_is_done_when_every_skill_is_linked(setup):
    row = _skills(setup.status())
    assert row["state"] == "done" and row["notes"] == []
    assert "all 3 skills are linked from this clone into ~/.agents/skills" in row["why"]
    assert "`ascender skills link`" in row["why"] and "`ascender skills link`" in row["how"]
    for n in SKILL_NAMES:
        assert os.readlink(setup.home / ".agents" / "skills" / n) == str(setup.repo / "skills" / n)


def test_missing_links_make_the_skills_step_next_and_hold_up_nothing(unlinked):
    doc = unlinked.status()
    assert _next(doc) == ("skills", "next")
    assert doc["next"]["why"] == ("not every skill is linked into ~/.agents/skills yet: "
                                  "3 links are missing")
    assert doc["next"]["how"] == steps.step("skills").how
    assert "`ascender skills link`" in doc["next"]["how"] and "--quote" in doc["next"]["how"]
    # The workspace needs install, not skills: it can be done now too.
    assert _row(doc, "workspace")["state"] == "ready"
    assert doc["ready"][:2] == ["skills", "workspace"]
    # Status only reads: nothing was made.
    assert not (unlinked.home / ".agents").exists()


def test_a_skill_a_pull_adds_makes_the_step_next_again(setup):
    assert _skills(setup.status())["state"] == "done"
    delta = setup.repo / "skills" / "delta-skill"
    delta.mkdir()
    (delta / "SKILL.md").write_text("---\nname: delta-skill\n---\n")
    row = _skills(setup.status())
    assert row["state"] == "next" and row["why"].endswith(": 1 link is missing")
    # And one it removes: its link points nowhere, and is to be removed.
    link_skills(setup.repo, setup.home)
    shutil.rmtree(delta)
    row = _skills(setup.status())
    assert row["state"] == "next"
    assert "1 link is for a skill this clone no longer has" in row["why"]


def test_broken_links_and_links_into_another_clone_are_counted(unlinked):
    link_skills(unlinked.repo, unlinked.home)
    agents = unlinked.home / ".agents" / "skills"
    (agents / "alpha-skill").unlink()
    os.symlink(str(unlinked.tmp / "gone" / "alpha-skill"), str(agents / "alpha-skill"))
    other = fake_repo(unlinked.tmp / "other")
    (agents / "beta-skill").unlink()
    os.symlink(str(other / "skills" / "beta-skill"), str(agents / "beta-skill"))
    doc = unlinked.status()
    assert _next(doc) == ("skills", "next")
    assert doc["next"]["why"] == ("not every skill is linked into ~/.agents/skills yet: "
                                  "1 link points nowhere; 1 link points into another "
                                  "Ascender clone")


def test_a_stale_copy_is_next_and_says_so(setup):
    agents = setup.home / ".agents" / "skills"
    (agents / "alpha-skill").unlink()
    (agents / "alpha-skill").mkdir()
    (agents / "alpha-skill" / "SKILL.md").write_text("an old copy\n")
    row = _skills(setup.status())
    assert row["state"] == "next" and row["how"] == steps.step("skills").how
    assert "1 stale copy (a real folder, not a link) is in the way" in row["why"]
    assert (agents / "alpha-skill" / "SKILL.md").read_text() == "an old copy\n"


def test_a_stale_copy_npx_keeps_waits_on_the_owner_to_remove_it_first(setup):
    agents = setup.home / ".agents" / "skills"
    (agents / "alpha-skill").unlink()
    (agents / "alpha-skill").mkdir()
    (setup.home / ".agents" / ".skill-lock.json").write_text(
        json.dumps({"skills": {"alpha-skill": {"source": "made-up/source"}}}))
    doc = setup.status()
    row = _skills(doc)
    assert _next(doc) == ("skills", "waiting on you") and row["who"] == "you"
    assert "1 stale copy is kept by the npx installer" in row["why"]
    assert row["how"].startswith("run `npx skills remove <name> -g` for each of alpha-skill "
                                 "first")
    assert row["how"].endswith("then run `ascender skills link` again")
    assert any("npx skills remove <name> -g" in n and "alpha-skill" in n
               for n in row["notes"])


def test_a_link_left_alone_is_only_a_note(setup):
    agents = setup.home / ".agents" / "skills"
    elsewhere = setup.tmp / "my-own" / "alpha-skill"
    elsewhere.mkdir(parents=True)
    (agents / "alpha-skill").unlink()
    os.symlink(str(elsewhere), str(agents / "alpha-skill"))
    row = _skills(setup.status())
    assert row["state"] == "done"
    assert not row["why"].startswith("all "), row["why"]
    assert row["why"].startswith("every skill Ascender may link is linked from this clone "
                                 "into ~/.agents/skills"), row["why"]
    assert "1 place is left alone (see the note)" in row["why"], row["why"]
    assert any("not an Ascender clone" in n and "leaves them alone" in n
               and n.endswith("~/.agents/skills/alpha-skill") for n in row["notes"]), row["notes"]
    assert "(note: " in "\n".join(status.words(setup.status()))


def test_claude_skills_is_needed_only_when_claude_is_there(unlinked):
    """Answer 6 (2026-12-08): ~/.claude/skills is linked, and made, only
    when ~/.claude is there."""
    link_skills(unlinked.repo, unlinked.home)
    assert not (unlinked.home / ".claude").exists()
    row = _skills(unlinked.status())
    assert row["state"] == "done" and "~/.claude" not in row["why"]
    (unlinked.home / ".claude").mkdir()
    row = _skills(unlinked.status())
    assert row["state"] == "next"
    assert row["why"] == ("not every skill is linked into ~/.agents/skills and "
                          "~/.claude/skills yet: 3 links are missing")
    link_skills(unlinked.repo, unlinked.home)
    row = _skills(unlinked.status())
    assert row["state"] == "done" and "~/.agents/skills and ~/.claude/skills" in row["why"]


def test_a_repo_that_is_not_an_ascender_clone_is_said_plainly(setup):
    (setup.repo / "pyproject.toml").unlink()
    row = _skills(setup.status())
    assert row["state"] == "next"
    assert row["why"] == (f"{setup.repo} is not an Ascender clone (it has no pyproject.toml "
                          "with name \"ascender\"), so there are no skills to link from it")


def test_the_skills_check_reads_home_from_the_environ_and_writes_nothing(unlinked,
                                                                        monkeypatch):
    def no_real_home(*a, **kw):
        raise AssertionError("the real home was read")
    monkeypatch.setattr(Path, "home", classmethod(no_real_home))
    monkeypatch.setattr(os.path, "expanduser", lambda p: no_real_home())
    (unlinked.home / ".claude").mkdir()
    before = tree(unlinked.home)
    doc = status.status(None, environ=unlinked.env, repo=unlinked.repo, python=(3, 12, 1))
    _no_broken_check(doc)
    assert _skills(doc)["state"] == "next"
    assert tree(unlinked.home) == before


def test_without_home_in_the_environ_the_real_home_is_the_one_asked(tmp_path, monkeypatch):
    """Only when HOME is missing; here Path.home is a stand-in, so the real
    home is still never read."""
    fake = not_the_real_home(tmp_path / "stand-in-home")
    fake.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake))
    repo = fake_repo(tmp_path)
    c = status.check_skills(status.Context(None, {}, repo=repo))
    assert not c.done and "~/.agents/skills" in c.why
    link_skills(repo, fake)
    assert status.check_skills(status.Context(None, {}, repo=repo)).done


# --------------------------------------------------------------------------- #
# Safety: nothing sent, the token never opened, no credential value shown
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_status_never_opens_the_token_and_sends_nothing(setup, monkeypatch):
    setup.upto("cost")
    setup.goals("confirmed")
    token = str(setup.token.resolve())        # mode 600; the guards below catch an open

    def guarded(real):
        def f(file, *a, **kw):
            if isinstance(file, (str, os.PathLike)) and \
                    os.path.realpath(os.fspath(file)) == token:
                raise AssertionError("the token file was opened")
            return real(file, *a, **kw)
        return f
    monkeypatch.setattr(builtins, "open", guarded(builtins.open))
    monkeypatch.setattr(io, "open", guarded(io.open))
    monkeypatch.setattr(os, "open", guarded(os.open))

    def no_network(*a, **kw):
        raise AssertionError("status tried to connect")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    started = []
    real_popen = subprocess.Popen.__init__

    def popen(self, args, *a, **kw):
        started.append(Path(args[0] if isinstance(args, (list, tuple)) else args).name)
        return real_popen(self, args, *a, **kw)
    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    doc = setup.status()
    _no_broken_check(doc)
    assert doc["done"] is True
    assert started and set(started) <= {"git"}   # never kubectl, oc or anything else


def test_write_credential_values_are_never_shown(setup, capsys, monkeypatch):
    setup.upto("logins")
    env = dict(setup.env, KUBE_TOKEN=FAKE_WRITE_CRED, OC_TOKEN_ADMIN="")
    doc = setup.status(environ=env)
    assert _next(doc) == ("logins", "waiting on you")
    assert "KUBE_TOKEN" in doc["next"]["why"] and "OC_TOKEN_ADMIN" in doc["next"]["why"]
    text = json.dumps(doc) + "\n".join(status.words(doc))
    assert FAKE_WRITE_CRED not in text and FAKE_KUBE_TOKEN not in text
    # The same through the command.
    _cli_env(monkeypatch, setup, KUBE_TOKEN=FAKE_WRITE_CRED)
    for argv in (["bootstrap", "status"], ["bootstrap", "status", "--json"]):
        assert cli.main(argv) == 1
        out = capsys.readouterr().out
        assert "KUBE_TOKEN" in out and FAKE_WRITE_CRED not in out
        assert FAKE_KUBE_TOKEN not in out and "made-up-prometheus-token" not in out


# --------------------------------------------------------------------------- #
# The command: --json and the exit codes
# --------------------------------------------------------------------------- #


def _cli_env(monkeypatch, setup, **extra):
    # The config folder too: status reads the machine config (BLIS's root)
    # from the made-up home only.
    for k in ("KUBE_TOKEN", "KUBECONFIG_WRITE", "OC_TOKEN_ADMIN", "INVESTIGATION_CONFIG_HOME",
              "XDG_CONFIG_HOME"):
        monkeypatch.delenv(k, raising=False)
    for k, v in dict(setup.env, ASCENDER_WORKSPACE=str(setup.ws), **extra).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(status, "REPO", setup.repo)


def test_the_json_shape(setup, capsys, monkeypatch):
    setup.upto("cluster_yaml")
    _cli_env(monkeypatch, setup)
    assert cli.main(["bootstrap", "status", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["schema"] == "bootstrap-status/1" and doc["workspace"] == str(setup.ws)
    assert [r["step"] for r in doc["steps"]] == list(steps.NAMES)
    for r in doc["steps"]:
        assert set(r) == {"step", "phase", "label", "who", "state", "why", "how", "notes",
                          "needs", "blocked_by", "until", "until_words", "wait"}
        assert r["state"] in status.STATES and r["why"] and r["how"]
    firsts = [r for r in doc["steps"] if r["state"] in ("next", "waiting on you")]
    assert len(firsts) == 1 and firsts[0] == doc["next"]
    assert doc["next"]["step"] == "logins" and doc["done"] is False and doc["after"] is None
    assert doc["blis"]["state"] in (status.BLIS_READY, status.BLIS_FACTS, status.BLIS_INSTALL)


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_exit_0_only_when_every_step_is_done(setup, capsys, monkeypatch):
    setup.upto("goals")
    _cli_env(monkeypatch, setup)
    assert cli.main(["bootstrap", "status"]) == 1
    out = capsys.readouterr().out
    assert "Next: E goals (waiting on you):" in out and "objective confirm" in out
    setup.goals("confirmed")
    setup.cost()
    assert cli.main(["bootstrap", "status", "--workspace", str(setup.ws)]) == 0
    out = capsys.readouterr().out
    assert "Setup is done, phases A to E" in out
    for s in steps.STEPS:
        assert re.search(rf"^  {re.escape(s.label)}\s+done\s", out, re.M), s.label


def test_the_text_lists_every_step_and_ends_with_the_next_one(setup, capsys, monkeypatch):
    _cli_env(monkeypatch, setup)
    assert cli.main(["bootstrap", "status"]) == 1
    out = capsys.readouterr().out.rstrip().splitlines()
    for s in steps.STEPS:
        assert any(line.startswith(f"  {s.label} ") for line in out), s.label
    assert out[-3].startswith("Next: B workspace:")
    assert out[-1].startswith("  How: ")


# --------------------------------------------------------------------------- #
# Each step's needs: every step that can be done now is ready, and a step
# that waits on time says until when (setup on day one, 2026-12-08 brief)
# --------------------------------------------------------------------------- #

from datetime import date as _date, timedelta as _td, timezone as _tz  # noqa: E402

EST = _tz(_td(hours=-5), "EST")
DAY_ONE = _date(2026, 12, 8)
UNTIL = ("00:00 UTC on 2026-12-09 (19:00 EST on 2026-12-08), plus a few minutes for the "
         "last data to land")


def _day_one_probe(setup, today=DAY_ONE, oldest=None):
    """A probe taken on `today` on a new cluster: data only from the end of
    the day before, so the oldest day fully held is `oldest` (today)."""
    oldest = oldest or today
    p = setup.ws / "snapshots" / "_probe" / today.isoformat() / "probe.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"captured_at": f"{today.isoformat()}T15:00:00Z",
                             "held_from": f"{(oldest - _td(days=1)).isoformat()}T23:00:00Z",
                             "oldest_day_fully_held": oldest.isoformat()}))


def test_each_step_lists_the_needs_the_brief_gives():
    need = {s.name: s.needs for s in steps.STEPS}
    assert need["goals"] == need["baselines"] == ("cluster-yaml",)
    assert need["files"] == ("probe", steps.FINISHED_DAY)
    assert need["snapshot"] == ("files",)
    assert need["pools"] == need["fit"] == need["cost"] == ("snapshot",)
    # The skills step needs install, and holds up no step: the workspace
    # needs install too (a skill still works when followed by its path).
    assert need["skills"] == need["workspace"] == ("install",)
    assert not [s.name for s in steps.STEPS if "skills" in s.needs]
    # Else a step before the probe needs the one before it: nothing is skipped.
    names = [n for n in steps.NAMES if n != "skills"]
    for name in names[1:names.index("probe") + 1]:
        assert need[name] == (names[names.index(name) - 1],), name


def test_a_need_on_a_later_step_or_an_unknown_one_cannot_ship(monkeypatch):
    bad = steps.STEPS[:2] + (steps.Step("x", "B", "x", "you", "w", "h", needs=("cost",)),)
    monkeypatch.setattr(steps, "STEPS", bad)
    with pytest.raises(ValueError, match="needs 'cost'"):
        steps.check_needs()


def test_on_day_one_goals_and_baselines_are_ready_while_files_waits_on_time(setup):
    setup.upto("logins")
    _day_one_probe(setup)
    doc = setup.status(today=DAY_ONE, tz=EST)
    _no_broken_check(doc)
    assert _row(doc, "probe")["state"] == "done"
    files = _row(doc, "files")
    assert files["state"] == "not yet" and files["blocked_by"] == [steps.FINISHED_DAY]
    assert files["until"] == "2026-12-09T00:00:00Z" and files["until_words"] == UNTIL
    # Days are UTC, the clock time is in both zones, and part-days say why.
    assert "days are UTC" in files["wait"] and "19:00 EST on 2026-12-08" in files["wait"]
    assert "run the probe again" in files["wait"]
    assert "a part-day would skew them" in files["wait"]
    assert doc["ready"] == ["baselines", "goals"]
    assert _next(doc) == ("baselines", "next") and _row(doc, "goals")["state"] == "ready"
    for name in ("snapshot", "pools", "fit", "cost"):
        row = _row(doc, name)
        assert (row["state"], row["blocked_by"], row["until"]) == ("not yet", ["files"], None)
    assert [(w["step"], w["until"]) for w in doc["waits"]] == [("files",
                                                                "2026-12-09T00:00:00Z")]
    text = "\n".join(status.words(doc))
    assert "These steps can be done now: E baselines, E goals." in text
    assert (f"These wait until {UNTIL}: D files, and after it D snapshot, D pools, E fit, "
            "E cost model.") in text
    assert "Next: E baselines:" in text


def test_a_ready_step_that_waits_on_the_owner_is_said(setup):
    setup.upto("logins")
    _day_one_probe(setup)
    setup.goals()                                  # passes the check, waits for the yes
    doc = setup.status(today=DAY_ONE, tz=EST)
    assert doc["ready"] == ["baselines", "goals"]
    assert _row(doc, "goals")["state"] == "waiting on you"
    assert _next(doc) == ("baselines", "next")


def test_when_no_step_can_be_done_now_status_says_what_waits_and_until_when(setup, capsys,
                                                                            monkeypatch):
    setup.upto("logins")
    _day_one_probe(setup)
    setup.baselines()
    setup.goals("confirmed")
    doc = setup.status(today=DAY_ONE, tz=EST)
    _no_broken_check(doc)
    assert doc["next"] is None and doc["ready"] == [] and doc["done"] is False
    assert doc["after"] is None
    text = "\n".join(status.words(doc))
    assert "No step can be done now." in text and f"These wait until {UNTIL}: D files" in text
    assert "Next:" not in text and "Setup is done" not in text


def test_the_next_day_the_probe_is_run_again_before_the_files(setup):
    setup.upto("logins")
    _day_one_probe(setup)
    later = DAY_ONE + _td(days=1)
    doc = setup.status(today=later, tz=EST)
    _no_broken_check(doc)
    assert _next(doc) == ("probe", "next")
    assert "from 2026-12-08, found no finished day yet (2026-12-08 has ended since)" in \
        doc["next"]["why"]
    files = _row(doc, "files")
    assert (files["state"], files["blocked_by"], files["until"]) == ("not yet", ["probe"],
                                                                     None)
    assert doc["ready"] == ["probe", "baselines", "goals"] and doc["waits"] == []
    # The new probe finds the first finished day: the files step is next.
    _day_one_probe(setup, today=later, oldest=DAY_ONE)
    doc = setup.status(today=later, tz=EST)
    assert _row(doc, "probe")["state"] == "done"
    assert _next(doc) == ("files", "next") and doc["waits"] == []


def test_the_finished_day_need_holds_back_only_the_start_of_the_files(setup):
    """Files already there are done, whatever the probe says."""
    if not GIT:
        pytest.skip("git is needed to make a made-up clone")
    setup.upto("logins")
    _day_one_probe(setup)
    setup.files()
    doc = setup.status(today=DAY_ONE, tz=EST)
    assert _row(doc, "files")["state"] == "done" and doc["waits"] == []
    assert _next(doc) == ("snapshot", "next")


def test_the_guard_stays_first_for_every_step_after_it(setup):
    setup.upto("cluster_yaml")
    (setup.ws / ".claude" / "settings.json").unlink()
    doc = setup.status()
    assert _next(doc) == ("guard", "next") and doc["ready"] == ["guard"]
    assert _row(doc, "cluster-yaml")["state"] == "done"
    for name in ("logins", "baselines", "goals"):
        assert _row(doc, name)["blocked_by"] == ["guard"], name


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_a_cost_model_done_before_the_fit_is_done_and_the_fit_is_next(setup):
    setup.upto("pools")
    setup.cost()
    doc = setup.status()
    _no_broken_check(doc)
    row = _row(doc, "cost")
    assert row["state"] == "done"
    assert any("watched once the fit and baselines steps are done too" in n
               for n in row["notes"]), row["notes"]
    assert _next(doc) == ("fit", "next") and doc["ready"] == ["fit", "baselines", "goals"]


@pytest.mark.parametrize("text", ["{not json", "[1]"])
def test_a_broken_probe_file_is_said_and_never_stops_status(setup, text):
    setup.upto("logins")
    p = setup.ws / "snapshots" / "_probe" / DAY_ONE.isoformat() / "probe.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    doc = setup.status(today=DAY_ONE, tz=EST)
    assert _row(doc, "probe")["why"].startswith("could not check")
    assert [r["step"] for r in doc["steps"]] == list(steps.NAMES)
    assert "goals" in doc["ready"]


def test_a_newer_refused_probe_says_renew_the_token_not_just_run_it_again(setup):
    setup.upto("logins")
    _day_one_probe(setup)
    later = DAY_ONE + _td(days=1)
    _probe_doc(setup, _replies("401", error="HTTP 401: Unauthorized"), day=later.isoformat())
    n = setup.status(today=later, tz=EST)["next"]
    assert (n["step"], n["state"]) == ("probe", "waiting on you")
    assert "refused the token" in n["why"] and "renew the token file" in n["how"]
    assert "the newest probe that found data, from 2026-12-08" in n["why"]


def test_the_json_holds_the_summary_lines(setup):
    setup.upto("logins")
    _day_one_probe(setup)
    doc = setup.status(today=DAY_ONE, tz=EST)
    assert doc["summary"] == status.summary(doc)
    assert doc["summary"][0] == "These steps can be done now: E baselines, E goals."
    assert doc["summary"][1].startswith(f"These wait until {UNTIL}: D files")


def test_a_goal_on_the_epps_ttft_the_router_does_not_send_is_a_note(setup, monkeypatch):
    import gzip
    setup.upto("logins")
    setup.goals()
    doc = yaml.safe_load((setup.ws / "objective.yaml").read_text())
    for g in doc["pools"].values():
        g["goals"] = [{"id": "ttft-p95", "what": "time to first token p95 under 2 s",
                       "metric": "llm_d_epp_request_ttft_seconds p95", "target": "< 2 s",
                       "priority": 1}]
    (setup.ws / "objective.yaml").write_text(yaml.safe_dump(doc))
    assert _row(setup.status(), "goals")["notes"] == []        # no stored day: not known
    # A complete stored day: maple's EPP served requests, and sent no TTFT.
    ns = [p["namespace"] for p in f8.CLUSTER["pools"] if p["id"] == "maple"][0]
    d = setup.ws / "snapshots" / DAYS[-1] / "series" / "llm_d_epp_request_total"
    d.mkdir(parents=True)
    body = {"data": {"result": [{"metric": {"namespace": ns}, "values": [[1.0, "5"]]}]}}
    (d / "0000.json.gz").write_bytes(gzip.compress(json.dumps(body).encode()))
    setup.complete.add(DAYS[-1])
    notes = _row(setup.status(), "goals")["notes"]
    assert any(n.startswith("pool maple: goal ttft-p95 reads llm_d_epp_request_ttft_seconds")
               and "vllm:time_to_first_token_seconds (role decode) p95" in n for n in notes)


def _so_far_capture(ws):
    snap = ws / "so-far" / "ws" / "snapshots" / DAYS[-1]
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "so-far.json").write_text(json.dumps({"schema": "so-far/1", "day": DAYS[-1],
                                                  "moment": f"{DAYS[-1]}T06:00:00Z"}))


def test_a_so_far_capture_lets_fit_and_cost_start_before_a_finished_day(setup):
    """Owner, 2026-12-09: start from today's data so far, if they choose."""
    setup.upto("logins")
    doc = setup.status()
    assert _row(doc, "fit")["state"] == "not yet"
    _so_far_capture(setup.ws)
    doc = setup.status()
    fit, cost = _row(doc, "fit"), _row(doc, "cost")
    assert fit["state"] != "not yet" and "--so-far" in fit["how"]
    assert cost["state"] != "not yet" and "--so-far" in cost["how"]
    assert _row(doc, "snapshot")["state"] == "not yet"        # days of record still wait


def test_a_so_far_capture_does_not_let_fit_and_cost_skip_the_guard(setup):
    """The capture stands in for the stored day, not for the steps before it."""
    setup.upto("logins")
    _so_far_capture(setup.ws)
    (setup.ws / ".claude" / "settings.json").unlink()
    doc = setup.status()
    assert _next(doc) == ("guard", "next") and doc["ready"] == ["guard"]
    for name in ("fit", "cost"):
        row = _row(doc, name)
        assert row["state"] == "not yet" and row["blocked_by"] == ["guard"], name


def test_a_so_far_draft_counts_as_a_draft_and_a_full_day_one_wins(tmp_path):
    from ascender.bootstrap import status as st
    ws = tmp_path
    for name in (f"onboard-maple-{DAYS[-1]}-so-far", f"onboard-maple-{DAYS[-1]}",
                 f"onboard-maple-{DAYS[0]}"):
        d = ws / "rules" / "drafts" / name
        d.mkdir(parents=True)
        (d / "fitted.yaml").write_text("schema: fitted/1\n")
    assert st._onboard_drafts(ws, "maple") == [f"onboard-maple-{DAYS[0]}",
                                               f"onboard-maple-{DAYS[-1]}-so-far",
                                               f"onboard-maple-{DAYS[-1]}"]


# --------------------------------------------------------------------------- #
# BLIS readiness (issue #246): shown by status, never holds setup up
# --------------------------------------------------------------------------- #


def _machine_root(setup: "Setup", root: Path) -> None:
    """The made-up home's machine config names the BLIS root."""
    cfg = setup.home / ".config" / "investigation" / "config.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f"blis_apparatus_root: {root}\n")


@pytest.fixture
def blis_lock(tmp_path, monkeypatch):
    """A fake BLIS binary and a lock entry for it; facts go to a temp folder."""
    from test_sim_facts import entry_for, make_fake
    from ascender.investigation import upstreams as U
    from ascender.sim import facts as F
    binary = make_fake(tmp_path / "apparatus")
    ent = entry_for(binary)
    real = U.entry
    monkeypatch.setattr(U, "entry", lambda name: ent if name == "blis" else real(name))
    up = tmp_path / "upstreams"
    up.mkdir()
    monkeypatch.setattr(F, "facts_path", lambda entry=None: up / "blis-facts.json")
    monkeypatch.delenv("FAKE_BLIS_MODE", raising=False)
    return {"binary": binary, "root": tmp_path / "apparatus"}


@pytest.mark.skipif(not GIT, reason="git is needed to make a made-up clone")
def test_blis_not_set_up_is_shown_but_setup_still_ends(setup):
    setup.upto("cost")
    setup.goals("confirmed")
    doc = setup.status()
    assert doc["done"] is True
    b = doc["blis"]
    assert b["ready"] is False and b["state"] == status.BLIS_INSTALL
    assert "no blis_apparatus_root" in b["why"] and "sim install --root" in b["how"]
    assert "after your yes" in b["who"]
    text = "\n".join(status.words(doc))
    assert "BLIS (simulator runs): not ready" in text and "Setup is done" in text


def test_blis_readiness_follows_the_binary_and_its_facts(setup, blis_lock):
    from ascender.sim import facts as F
    _machine_root(setup, setup.tmp / "nowhere")
    b = setup.status()["blis"]
    assert b["state"] == status.BLIS_INSTALL and "is not there" in b["why"]
    assert b["how"].startswith("`ascender sim install` ")

    _machine_root(setup, blis_lock["root"])
    b = setup.status()["blis"]
    assert b["state"] == status.BLIS_FACTS and b["who"] == "agent"
    assert "ascender sim facts" in b["how"] and "no network" in b["how"]
    assert "BLIS facts" in b["why"]

    F.write(F.build(blis_lock["binary"]), F.facts_path())
    doc = setup.status()
    assert doc["blis"]["ready"] is True and doc["blis"]["state"] == status.BLIS_READY
    assert any(line.startswith("BLIS (simulator runs): ready") for line in status.words(doc))

    blis_lock["binary"].write_text(blis_lock["binary"].read_text() + "# changed\n")
    b = setup.status()["blis"]
    assert b["state"] == status.BLIS_INSTALL and "sim install --redo" in b["how"]


def test_blis_readiness_reads_the_machine_config_of_the_environment_given(setup,
                                                                           monkeypatch):
    """Status reads the config folder from the environment it is given, never
    the process's own, so no test (and no other home) reads the real one."""
    monkeypatch.setenv("INVESTIGATION_CONFIG_HOME", str(setup.tmp / "process-own"))
    _machine_root(setup, setup.tmp / "from-the-given-home")
    b = setup.status()["blis"]
    assert b["binary"] and str(setup.tmp / "from-the-given-home") in b["binary"]


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root reads a mode-000 file")
def test_blis_binary_that_cannot_be_read_is_shown_not_raised(setup, blis_lock):
    """Issue #272: one chmod on the binary must not break all of status."""
    _machine_root(setup, blis_lock["root"])
    binary = blis_lock["binary"]
    mode = binary.stat().st_mode
    binary.chmod(0)
    try:
        b = setup.status()["blis"]
    finally:
        binary.chmod(mode)
    assert b["state"] == status.BLIS_INSTALL and b["ready"] is False
    assert "can't be read" in b["why"] and str(binary) in b["why"]
    assert "readable" in b["how"] and "sim install --redo" in b["how"]
    assert setup.status()["blis"]["state"] == status.BLIS_FACTS


def test_machine_config_that_is_not_utf8_is_shown_not_raised(setup):
    cfg = setup.home / ".config" / "investigation" / "config.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_bytes(b"blis_apparatus_root: \xff\xfe\n")
    b = setup.status()["blis"]
    assert b["state"] == status.BLIS_INSTALL and b["who"] == "you"
    assert "machine config can't be read" in b["why"] and str(cfg) in b["how"]


# --------------------------------------------------------------------------- #
# A pool that joins after setup (issue #423)
# --------------------------------------------------------------------------- #


def _edit(setup, op: str, pool: str, *, n: int = 1, change=None) -> None:
    """cluster.yaml as an applied edit left it, and its event."""
    from ascender import cluster_change, ledger
    doc = yaml.safe_load((setup.ws / "cluster.yaml").read_text())
    if change:
        change(doc)
    (setup.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    ev = ledger.make(cluster_change.CHANGED, who="Avery", source="chat", cluster_id="madeup",
                     pool_id=pool, key=["approve", f"change-{n}"],
                     detail={"name": f"change-{n}", "ops": [{"op": op, "pool": pool}]})
    ledger.append(ledger.workspace_events(setup.ws), [ev])


def _add_birch(doc) -> None:
    doc["pools"].append({"id": "birch", "namespace": "birch-serving", "model": "birch-model",
                         "inference_pool": "birch-pool", "expected_servers": 2,
                         "gpu_type": "MADE-UP GPU"})


def _done_setup(setup):
    setup.upto("cost")
    setup.goals("confirmed")
    assert setup.status()["done"] is True


def test_a_pool_added_after_setup_is_onboarding_and_setup_stays_done(setup, capsys,
                                                                       monkeypatch):
    _done_setup(setup)
    _edit(setup, "add_pool", "birch", change=_add_birch)
    doc = setup.status()
    _no_broken_check(doc)
    assert doc["done"] is True and doc["next"] is None
    rows = {r["pool"]: r for r in doc["pools"]}
    assert rows["birch"] == {"pool": "birch", "state": "onboarding",
                             "missing": ["rule fitting", "baselines", "cost model", "goals"],
                             "joined_later": True, "held_out": True}
    assert all(rows[p]["state"] == "watched" and not rows[p]["held_out"]
               for p in ("maple", "oak", "elm"))
    text = "\n".join(status.words(doc))
    assert "the workspace is set up" in text
    assert ("Pool birch joined after setup and is onboarding: it still needs rule fitting, "
            "baselines, cost model and goals") in text
    _cli_env(monkeypatch, setup)
    assert cli.main(["bootstrap", "status", "--workspace", str(setup.ws), "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert [r["pool"] for r in got["pools"] if r["held_out"]] == ["birch"]


def test_the_same_pool_in_the_first_cluster_yaml_still_holds_setup_up(setup):
    """No add_pool edit: a pool of the first cluster.yaml is setup's own."""
    _done_setup(setup)
    doc = yaml.safe_load((setup.ws / "cluster.yaml").read_text())
    _add_birch(doc)
    (setup.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    doc = setup.status()
    assert doc["done"] is False
    assert "birch" in _row(doc, "fit")["why"]
    assert not any(r["held_out"] for r in doc["pools"])


def test_a_setup_pool_that_loses_its_fit_still_undoes_done(setup):
    _done_setup(setup)
    _edit(setup, "add_pool", "birch", change=_add_birch)
    setup.fit(pools=("oak", "elm"))
    doc = setup.status()
    assert doc["done"] is False
    assert "maple" in _row(doc, "fit")["why"] and "birch" not in _row(doc, "fit")["why"]


def test_a_later_pool_with_everything_is_checked_as_the_others(setup):
    _done_setup(setup)
    _edit(setup, "add_pool", "birch", change=_add_birch)
    pools = ("maple", "oak", "elm", "birch")
    setup.baselines(pools)
    setup.cost(pools)
    setup.fit(pools)
    goals = yaml.safe_load((setup.ws / "objective.yaml").read_text())
    goals["pools"]["birch"] = json.loads(json.dumps(goals["pools"]["maple"]))
    goals["pools"]["birch"]["goals"][0]["id"] = "birch-e2e"
    (setup.ws / "objective.yaml").write_text(yaml.safe_dump(goals))
    doc = setup.status()
    rows = {r["pool"]: r for r in doc["pools"]}
    assert rows["birch"]["state"] == "watched" and not rows["birch"]["held_out"]
    assert rows["birch"]["joined_later"] is True
    assert "birch" in _row(doc, "fit")["why"]
    # Now it counts: its fit gone undoes done.
    setup.fit(pools=("maple", "oak", "elm"))
    # It is onboarding again, so it is left out once more.
    assert setup.status()["done"] is True


def test_bad_goals_for_a_later_pool_are_still_a_problem(setup):
    _done_setup(setup)
    _edit(setup, "add_pool", "birch", change=_add_birch)
    goals = yaml.safe_load((setup.ws / "objective.yaml").read_text())
    goals["pools"]["birch"] = {"priorities": ["latency"], "goals": []}
    (setup.ws / "objective.yaml").write_text(yaml.safe_dump(goals))
    doc = setup.status()
    assert doc["done"] is False and "pools.birch" in _row(doc, "goals")["why"]


def test_goals_left_for_a_retired_pool_are_a_note(setup):
    _done_setup(setup)
    _edit(setup, "retire_pool", "elm",
          change=lambda d: (d.__setitem__("pools", [p for p in d["pools"] if p["id"] != "elm"]),
                            d.__setitem__("epps", [e for e in d["epps"] if e["pool"] != "elm"])))
    doc = setup.status()
    assert doc["done"] is True, _row(doc, "goals")
    assert any("still gives goals for elm" in n for n in _row(doc, "goals")["notes"])


def test_goals_for_a_pool_never_declared_stay_a_problem(setup):
    _done_setup(setup)
    goals = yaml.safe_load((setup.ws / "objective.yaml").read_text())
    goals["pools"]["fir"] = goals["pools"]["maple"]
    (setup.ws / "objective.yaml").write_text(yaml.safe_dump(goals))
    doc = setup.status()
    assert doc["done"] is False and "'fir' is not declared" in _row(doc, "goals")["why"]


def test_an_unreadable_event_log_leaves_no_pool_out(setup):
    from ascender import ledger
    _done_setup(setup)
    _edit(setup, "add_pool", "birch", change=_add_birch)
    with ledger.workspace_events(setup.ws).open("a") as fh:
        fh.write("not json\nnot json either\n")
    doc = setup.status()
    assert doc["done"] is False and "birch" in _row(doc, "fit")["why"]
