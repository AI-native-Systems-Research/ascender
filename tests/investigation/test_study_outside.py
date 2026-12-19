"""G1: studies outside the code checkout (study.json), and the checkout safety check (ascender.checkouts;
groundwork had its own tool for it).

Every test builds throwaway git repos, runs dirs and config homes in a
tempdir. Old-layout studies (investigations/<slug>/, no study.json) must
behave exactly as before; the OldLayout class checks that next to the new
behaviour, and the existing test_new_study / test_runtime_* suites run
unchanged.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from . import _runtime_fake_adapter as fake  # noqa: E402
from ._cov_child_env import covsite_env  # noqa: E402
from ._runtime_util import tool_argv, REPO, SCRIPTS, request  # noqa: E402
from ascender.investigation.runtime import approval as AP  # noqa: E402
from ascender.investigation.runtime import cli as CLI  # noqa: E402
from ascender.investigation.runtime import preparation as P  # noqa: E402
from ascender.investigation.runtime import results as RES  # noqa: E402
from ascender.investigation.runtime import store as S  # noqa: E402
from ascender.investigation.runtime import supervisor as SV  # noqa: E402
from ascender.investigation import _study  # noqa: E402
from ascender.investigation import collect_spotlights as CS  # noqa: E402
from . import test_runtime_exec as EX  # noqa: E402

NEW_STUDY = SCRIPTS / "new_study.py"
SAFE_ARGV = [sys.executable, "-m", "ascender.checkouts"]
VALIDATOR = SCRIPTS / "validate_answer.py"
FAKE_CLI = Path(__file__).resolve().parent / "_runtime_fake_cli.py"

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def make_main(path: Path, origin="git@github.com:org/router.git") -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "README").write_text("hello\n")
    git(path, "add", "README")
    git(path, "commit", "-qm", "init")
    git(path, "remote", "add", "origin", origin)
    return path


def add_worktree(main: Path, path: Path) -> Path:
    git(main, "worktree", "add", "-q", "--detach", str(path), "HEAD")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.runs = self.tmp / "runs"
        self.cfg = self.tmp / "cfg"
        self.env = {k: v for k, v in os.environ.items()
                    if not (k.startswith("INVESTIGATION_") or k == "XDG_CONFIG_HOME")}
        self.env.update(ASCENDER_WORKSPACE=str(self.runs.parent),
                        INVESTIGATION_CONFIG_HOME=str(self.cfg),
                        GIT_CONFIG_NOSYSTEM="1", **covsite_env())
        self._old_env = {k: os.environ.get(k) for k in
                         ("ASCENDER_WORKSPACE", "INVESTIGATION_CONFIG_HOME")}
        os.environ["ASCENDER_WORKSPACE"] = str(self.runs.parent)
        os.environ["INVESTIGATION_CONFIG_HOME"] = str(self.cfg)
        self.addCleanup(self._restore_env)
        self.main = make_main(self.tmp / "router")
        self.wt = add_worktree(self.main, self.tmp / "checkouts" / "case-1-router")
        self.cases = self.tmp / "cases"

    def _restore_env(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def ns(self, *args, cwd=None):
        return subprocess.run([*tool_argv(NEW_STUDY), *args], cwd=cwd or self.tmp,
                              env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True)

    def outside(self, slug="s1", target=None, location=None):
        return self.ns("--slug", slug, "--location", str(location or self.cases / "case-1"),
                       "--target", str(target or self.wt))


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Scaffold(Base):
    def test_study_outside_writes_study_json_and_owner(self):
        r = self.outside()
        self.assertEqual(r.returncode, 0, r.stderr)
        study = self.cases / "case-1" / "s1"
        for f in ("question.md", "plan.md", "hand-score.md", "study.json"):
            self.assertTrue((study / f).is_file(), f)
        data = json.loads((study / "study.json").read_text())
        self.assertEqual(_study.check(data), [])
        self.assertEqual(data["name"], "s1")
        self.assertEqual(data["target"]["repo_name"], "router")
        self.assertEqual(data["target"]["path"], str(self.wt))
        self.assertEqual(data["target"]["commit"], git(self.wt, "rev-parse", "HEAD"))
        self.assertEqual(data["runs_dir"], str(self.runs / "router" / "s1"))
        owner = json.loads((self.runs / "router" / "s1" / _study.OWNER_FILE).read_text())
        self.assertEqual(owner["study"], str(study))
        # Nothing written into the checkout, no tracking config anywhere.
        self.assertFalse((self.wt / "investigations").exists())
        self.assertEqual(git(self.wt, "status", "--porcelain"), "")
        self.assertFalse((self.cfg / "repos").exists())
        q = (study / "question.md").read_text()
        self.assertIn(str(self.runs / "router" / "s1"), q)
        self.assertNotIn("{{", q)

    def test_running_twice_does_nothing_the_second_time(self):
        self.assertEqual(self.outside().returncode, 0)
        study = self.cases / "case-1" / "s1"
        (study / "question.md").write_text("edited by the owner\n")
        before = (study / "study.json").read_bytes()
        r = self.outside()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exists", r.stdout)
        self.assertEqual((study / "study.json").read_bytes(), before)
        self.assertEqual((study / "question.md").read_text(), "edited by the owner\n")

    def test_a_run_that_stopped_part_way_is_finished_by_running_again(self):
        # The owner file is written first and study.json last; simulate a stop
        # after the templates by removing study.json and one template.
        self.assertEqual(self.outside().returncode, 0)
        study = self.cases / "case-1" / "s1"
        (study / "study.json").unlink()
        (study / "plan.md").unlink()
        (study / "question.md").write_text("kept\n")
        r = self.outside()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("part way", r.stdout)
        self.assertTrue((study / "study.json").is_file())
        self.assertTrue((study / "plan.md").is_file())
        self.assertEqual((study / "question.md").read_text(), "kept\n")
        # Someone else's folder without a study.json is still refused.
        other = self.cases / "case-9" / "s1"
        other.mkdir(parents=True)
        r = self.outside(location=self.cases / "case-9")
        self.assertEqual(r.returncode, 2)

    def test_name_cannot_be_reused_across_checkouts(self):
        self.assertEqual(self.outside().returncode, 0)
        wt2 = add_worktree(self.main, self.tmp / "checkouts" / "case-2-router")
        r = self.outside(target=wt2, location=self.cases / "case-2")
        self.assertEqual(r.returncode, 2)
        self.assertIn("already used", r.stderr)
        self.assertFalse((self.cases / "case-2" / "s1").exists())
        # The same checkout, another location: refused too.
        r = self.outside(location=self.cases / "case-3")
        self.assertEqual(r.returncode, 2)
        self.assertIn("already used", r.stderr)
        # An old-layout study with that name in any checkout: refused.
        r = self.ns("--slug", "s1", "--tracking", "untracked", cwd=wt2)
        self.assertEqual(r.returncode, 2)
        self.assertIn("already used", r.stderr)
        self.assertFalse((wt2 / "investigations" / "s1").exists())

    def test_a_name_an_old_study_used_is_refused(self):
        # An old-layout study's runs dir has no owner file; any content in it
        # means the name is taken.
        (self.runs / "router" / "s1" / ".runtime").mkdir(parents=True)
        r = self.outside()
        self.assertEqual(r.returncode, 2)
        self.assertIn("already used", r.stderr)

    def test_option_errors(self):
        r = self.ns("--slug", "s1", "--location", str(self.cases))
        self.assertEqual(r.returncode, 2)
        self.assertIn("go together", r.stderr)
        r = self.ns("--slug", "s1", "--target", str(self.wt))
        self.assertEqual(r.returncode, 2)
        r = self.ns("--slug", "s1", "--location", str(self.cases), "--target", str(self.wt),
                    "--tracking", "fork")
        self.assertEqual(r.returncode, 2)
        r = self.outside(location=self.wt / "inside")
        self.assertEqual(r.returncode, 2)
        self.assertIn("inside the checkout", r.stderr)
        r = self.outside(target=self.tmp / "no-such-checkout")
        self.assertEqual(r.returncode, 2)
        self.assertIn("never creates a checkout", r.stderr)
        self.assertFalse((self.tmp / "no-such-checkout").exists())
        lone = self.tmp / "lone"
        lone.mkdir()
        env = {**self.env, "GIT_CEILING_DIRECTORIES": str(self.tmp)}
        r = subprocess.run([*tool_argv(NEW_STUDY), "--slug", "s1", "--location",
                            str(self.cases), "--target", str(lone)], env=env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not inside a git repo", r.stderr)
        r = self.outside(slug="Bad Slug")
        self.assertEqual(r.returncode, 2)

    def test_existing_folder_without_matching_study_json_is_refused(self):
        (self.cases / "case-1" / "s1").mkdir(parents=True)
        r = self.outside()
        self.assertEqual(r.returncode, 2)
        self.assertIn("already exists", r.stderr)
        (self.cases / "case-1" / "s1" / "study.json").write_text("{not json")
        r = self.outside()
        self.assertEqual(r.returncode, 2)
        self.assertIn("broken study.json", r.stderr)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class OldLayout(Base):
    """Studies without the new options behave as before."""

    def test_old_scaffold_writes_no_study_json_and_resolves_from_git(self):
        r = self.ns("--slug", "old", "--tracking", "untracked", cwd=self.main)
        self.assertEqual(r.returncode, 0, r.stderr)
        study = self.main / "investigations" / "old"
        self.assertFalse((study / "study.json").exists())
        self.assertFalse((self.runs / "router" / "old").exists())   # nothing in runs yet
        info = _study.resolve(study)
        self.assertFalse(info.from_file)
        self.assertEqual(info.repo_name, "router")
        self.assertEqual(info.target, self.main)
        self.assertEqual(info.runs_dir, self.runs / "router" / "old")
        ctx = CLI.Context(study=study, db=None)
        self.assertEqual(ctx.db_path(), self.runs / "router" / "old" / ".runtime" / S.DB_NAME)
        self.assertEqual(ctx.repo_name(), "router")
        self.assertEqual(ctx.default_target(), study)

    def test_outside_git_without_study_json_still_needs_db(self):
        lone = self.tmp / "lone"
        lone.mkdir()
        env = {**self.env, "GIT_CEILING_DIRECTORIES": str(self.tmp)}
        r = subprocess.run([*tool_argv(SCRIPTS / "runtime" / "__main__.py"), "--study", str(lone),
                            "show", "w-1"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--db", r.stderr)

    def test_an_old_study_made_before_the_merge_keeps_its_old_db(self):
        r = self.ns("--slug", "old", "--tracking", "untracked", cwd=self.main)
        self.assertEqual(r.returncode, 0, r.stderr)
        study = self.main / "investigations" / "old"
        old = self.tmp / "old-runs"
        self.cfg.mkdir(exist_ok=True)
        (self.cfg / "config.yaml").write_text(f"runs_dir: {old}\n")
        (old / "router" / "old" / ".runtime").mkdir(parents=True)
        info = _study.resolve(study)
        self.assertEqual(info.runs_dir, old / "router" / "old")
        ctx = CLI.Context(study=study, db=None)
        self.assertEqual(ctx.db_path(), old / "router" / "old" / ".runtime" / S.DB_NAME)

    def test_db_name_matches_the_store(self):
        self.assertEqual(_study.DB_NAME, S.DB_NAME)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class RuntimeCli(Base):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.outside().returncode, 0)
        self.study = self.cases / "case-1" / "s1"
        self.db = self.runs / "router" / "s1" / ".runtime" / S.DB_NAME

    def cli(self, *args, study=None):
        return subprocess.run([sys.executable, str(FAKE_CLI), "--study",
                               str(study or self.study), *args], capture_output=True,
                              text=True, env=self.env, cwd=self.tmp, timeout=60)

    def req(self, **kw):
        m = request(semantics={"models": {"session": "m"}, "run_id": "fakerunx1"}, **kw)
        m["target"]["repo_name"] = "router"
        m["target"]["commit"] = git(self.wt, "rev-parse", "HEAD")
        p = self.tmp / "req.json"
        p.write_text(json.dumps(m))
        return p

    def test_submit_uses_the_study_json_db_and_repo(self):
        r = self.cli("submit", str(self.req()))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.db.is_file())
        bad = json.loads(self.req().read_text())
        bad["target"]["repo_name"] = "other"
        bad["message_id"] = "req-2"
        p = self.tmp / "bad.json"
        p.write_text(json.dumps(bad))
        r = self.cli("submit", str(p))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not this study's repo 'router'", r.stdout)

    def test_prepare_defaults_to_the_study_json_checkout(self):
        self.assertEqual(self.cli("submit", str(self.req())).returncode, 0)
        r = self.cli("prepare", "w-1", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        prep = json.loads(r.stdout)["prep_id"]
        with S.open_store(self.db, create=False) as st:
            rec = st.get_preparation(prep)["record"]
        self.assertEqual(Path(rec["target_path"]).resolve(), self.wt)
        self.addCleanup(P.make_writable, self.db.parent)

    def test_prepare_refuses_another_checkout(self):
        self.assertEqual(self.cli("submit", str(self.req())).returncode, 0)
        r = self.cli("prepare", "w-1", "--target", str(self.main))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not this study's checkout", r.stderr)

    def test_broken_study_json_is_a_usage_error_never_a_guess(self):
        (self.study / "study.json").write_text('{"schema": "investigation.study/v1"}')
        r = self.cli("show", "w-1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("missing name", r.stderr)

    def test_copied_study_points_at_the_same_db(self):
        # A18: the copy finds the same DB. Approvals stay single-use, so the
        # copy can't launch an approval twice (covered by the store's grant
        # tests); here: the copy sees the same work, not a fresh DB.
        self.assertEqual(self.cli("submit", str(self.req())).returncode, 0)
        copy = self.tmp / "elsewhere" / "s1-copy"
        shutil.copytree(self.study, copy)
        r = self.cli("show", "w-1", "--json", study=copy)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["messages"], ["req-1"])
        self.assertEqual(CLI.Context(study=copy, db=None).db_path(), self.db)


class OutsideExec(EX.Base):
    """Real (fake) launches for a study outside the checkout."""

    def setUp(self):
        super().setUp()
        self.study = self.tmp / "cases" / "c1" / "s1"
        self.study.mkdir(parents=True)
        runs_dir = self.db.parent.parent
        _study.write_json_atomic(self.study / "study.json", {
            "schema": _study.SCHEMA, "name": "s1",
            "target": {"repo_name": "demo-repo", "path": str(self.repo.resolve()),
                       "remote_url": "none", "commit": self.commit},
            "runs_dir": str(runs_dir.resolve()), "created": "2026-11-23"})
        self.assertEqual(CLI.Context(study=self.study, db=None).db_path().resolve(),
                         self.db.resolve())

    def test_moving_the_checkout_between_prepare_and_launch_is_refused(self):
        prep = self.approved("succeed")
        moved = self.tmp / "moved-checkout"
        shutil.move(str(self.repo), str(moved))
        with self.assertRaises(SV.LaunchError) as cm:
            self.launch(prep)
        self.assertIn(str(self.repo), " ".join(cm.exception.reasons))
        self.assertEqual(self.store.list_invocations(), [])
        self.assertIsNone(self.store.get_approval(prep)["consumed_at"])
        # Moving it back makes the same approval launchable: the path is material.
        shutil.move(str(moved), str(self.repo))
        res = self.launch(prep)
        self.assertEqual(self.terminal(res.inv_id)["state"], "completed")

    def test_results_can_be_collected_after_the_checkout_is_gone(self):
        prep = self.approved("succeed")
        res = self.launch(prep)
        self.assertEqual(self.terminal(res.inv_id)["state"], "completed")
        (self.study / "final").mkdir()
        (self.study / "ev.json").write_text('{"p99": 12.5}')
        (self.study / "final" / "answer.json").write_text(json.dumps({
            "answer": "p99 is 12.5 ms.", "deliverable": None, "repro": "true",
            "claims": [{"id": "c1", "metric": "p99", "value": 12.5,
                        "condition": "fake", "evidence": "ev.json"}]}))
        shutil.rmtree(self.repo)
        out = RES.collect(self.store, res.inv_id, env=self.env, study=self.study)
        self.assertEqual(out["inv_id"], res.inv_id)
        built = RES.build(self.store, res.inv_id, env=self.env, study=self.study)
        v = built["message"]["body"]["validation"]
        self.assertEqual(v["state"], "passed", v)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Citations(Base):
    SRC = "line one\nline two\n"

    def setUp(self):
        super().setUp()
        (self.wt / "src.txt").write_text(self.SRC)
        git(self.wt, "add", "src.txt")
        git(self.wt, "commit", "-qm", "src")
        self.sha = git(self.wt, "rev-parse", "HEAD")
        self.assertEqual(self.outside().returncode, 0)
        self.study = self.cases / "case-1" / "s1"
        (self.study / "final").mkdir()
        (self.study / "citations").mkdir()
        (self.study / "citations" / "c1.txt").write_text(
            f"router@{self.sha}:src.txt:L2-L2\nline two\n")
        self.answer = self.study / "final" / "answer.json"
        self.answer.write_text(json.dumps({
            "answer": "It says line two.", "deliverable": None, "repro": "true",
            "claims": [{"id": "c1", "metric": "text", "value": "line two",
                        "condition": "router", "evidence": "citations/c1.txt"}]}))

    def validate(self):
        return subprocess.run([*tool_argv(VALIDATOR), str(self.answer),
                               "--check-citations"], capture_output=True, text=True,
                              env=self.env)

    def test_validator_finds_the_repo_through_study_json(self):
        r = self.validate()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("c1 citation OK", r.stdout)

    def test_gone_checkout_falls_back_to_machine_config_or_says_so(self):
        git(self.main, "worktree", "remove", "--force", str(self.wt))
        r = self.validate()
        self.assertEqual(r.returncode, 1)
        self.assertIn("gone", r.stderr)
        self.cfg.mkdir(exist_ok=True)
        (self.cfg / "config.yaml").write_text(f"repos:\n  router: {self.main}\n")
        r = self.validate()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_collect_spotlights_default_repo(self):
        self.assertEqual(CS.default_repo(self.study), self.wt)
        git(self.main, "worktree", "remove", "--force", str(self.wt))
        with self.assertRaisesRegex(CS.CouldNotRun, "is gone"):
            CS.default_repo(self.study)
        self.cfg.mkdir(exist_ok=True)
        (self.cfg / "config.yaml").write_text(f"repos:\n  router: {self.main}\n")
        self.assertEqual(CS.default_repo(self.study), self.main)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Capture(Base):
    def test_capture_uses_study_json_runs_dir_and_repo_config(self):
        from . import test_capture_prom as TC
        self.assertEqual(self.outside().returncode, 0)
        study = self.cases / "case-1" / "s1"
        (self.cfg / "repos").mkdir(parents=True)
        (self.cfg / "repos" / "router.yaml").write_text(
            "tracking: untracked\npromql_extra:\n  extra_q: up\n")
        # A non-empty runs-dir destination is refused, naming study.json's runs dir.
        dest = self.runs / "router" / "s1" / "telemetry-c0"
        dest.mkdir(parents=True)
        (dest / "x").write_text("x")
        argv = [*tool_argv(TC.SCRIPT), "--study", str(study), "--start", TC.START,
                "--end", TC.END, "--queries", str(TC.QUERIES), "--step", "30s"]
        r = subprocess.run([*argv, "--capture-id", "c0", "--url", "http://127.0.0.1:9"],
                           capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn(str(dest), r.stderr)
        with TC.FakeProm() as p:
            r = subprocess.run([*argv, "--capture-id", "c1", "--url", p.url],
                               capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        cap = json.loads((study / "telemetry" / "c1" / "capture.json").read_text())
        self.assertIn("extra_q", cap["queries"])


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class CheckoutSafe(Base):
    def safe(self, path, *extra):
        r = subprocess.run([*SAFE_ARGV, "--checkout", str(path), "--json",
                            *extra], capture_output=True, text=True, env=self.env)
        return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None), r.stderr

    def test_clean_linked_worktree_is_safe(self):
        rc, out, err = self.safe(self.wt)
        self.assertEqual(rc, 0, (out, err))
        self.assertTrue(out["safe"] and out["linked_worktree"])

    def test_main_checkout_is_not_safe(self):
        rc, out, _ = self.safe(self.main)
        self.assertEqual(rc, 1)
        self.assertIn("main checkout", out["reasons"][0])

    def test_changes_and_studies_inside_are_not_safe(self):
        (self.wt / "new.txt").write_text("x")
        rc, out, _ = self.safe(self.wt)
        self.assertEqual(rc, 1)
        self.assertIn("uncommitted", " ".join(out["reasons"]))
        (self.wt / "new.txt").unlink()
        (self.wt / "investigations" / "s9").mkdir(parents=True)
        rc, out, _ = self.safe(self.wt)
        self.assertEqual(rc, 1)
        self.assertIn("holds studies", " ".join(out["reasons"]))

    def test_old_nous_worktrees_are_notes_not_blockers(self):
        # Old Nous runs (Nous is gone, issue #209) left worktrees here.
        add_worktree(self.main, self.wt / ".nous-experiments" / "run-1")
        rc, out, _ = self.safe(self.wt)
        self.assertEqual(rc, 0, out)
        self.assertIn("run-1", " ".join(out["notes"]))

    def test_gone_and_not_git(self):
        rc, out, _ = self.safe(self.tmp / "never-there")
        self.assertEqual(rc, 0)
        self.assertEqual(out["state"], "gone")
        lone = self.tmp / "lone"
        lone.mkdir()
        env = {**self.env, "GIT_CEILING_DIRECTORIES": str(self.tmp)}
        r = subprocess.run([*SAFE_ARGV, "--checkout", str(lone)], env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("can't tell", r.stderr)

    def _db_with(self, state, capability="blis", collected=False, slug="s1", runs=None):
        db = (runs or self.runs) / "router" / slug / ".runtime" / S.DB_NAME
        st = S.open_store(db)
        m = request(semantics={"models": {"session": "m"}, "run_id": "r1"})
        st.submit(m, env={})
        rec = {"capability": capability, "material": {"x": 1}, "target_path": str(self.wt)}
        d = st.insert_preparation("prep-1", "w-1", rec, env={})
        now = S.now()
        st.conn.execute("INSERT INTO invocations(inv_id, prep_id, work_id, capability, "
                        "material_digest, state, created_at, updated_at) "
                        "VALUES ('inv-1', 'prep-1', 'w-1', ?, ?, ?, ?, ?)",
                        (capability, d, state, now, now))
        if collected:
            st.conn.execute("INSERT INTO events(at, entity, entity_id, event, work_id, "
                            "detail_json) VALUES (?, 'invocation', 'inv-1', ?, 'w-1', '{}')",
                            (now, RES.EV_COLLECT))
        st.close()
        return db

    def test_in_flight_invocation_is_not_safe_and_db_is_untouched(self):
        db = self._db_with("running")
        before = {p.name: p.read_bytes() for p in db.parent.iterdir() if p.is_file()}
        rc, out, err = self.safe(self.wt)
        self.assertEqual(rc, 1, (out, err))
        self.assertIn("inv-1 (blis) is running", " ".join(out["reasons"]))
        after = {p.name: p.read_bytes() for p in db.parent.iterdir() if p.is_file()}
        # The DB and its WAL are unchanged and nothing is added. SQLite's
        # shared-memory index (-shm) is rewritten by any reader; it holds no data.
        # A read-only reader of a WAL database may also leave the -shm and an
        # empty -wal behind (it cannot remove them on close; SQLite 3.46 on
        # Linux does), so those two are not "added data".
        added = sorted(k for k in set(after) - set(before)
                       if not (k.endswith("-shm") or (k.endswith("-wal") and not after[k])))
        self.assertEqual(added, [], added)
        self.assertLessEqual(set(before), set(after))
        diff = sorted(k for k in before if before[k] != after[k] and not k.endswith("-shm"))
        self.assertEqual(diff, [], diff)

    def test_completed_blis_is_safe_but_uncollected_spotlights_is_not(self):
        self._db_with("completed", "blis")
        rc, out, _ = self.safe(self.wt)
        self.assertEqual(rc, 0, out)
        shutil.rmtree(self.runs / "router" / "s1")
        self._db_with("completed", "spotlights-static")
        rc, out, _ = self.safe(self.wt)
        self.assertEqual(rc, 1)
        self.assertIn("not collected", " ".join(out["reasons"]))
        shutil.rmtree(self.runs / "router" / "s1")
        self._db_with("completed", "spotlights-static", collected=True)
        rc, out, _ = self.safe(self.wt)
        self.assertEqual(rc, 0, out)

    def test_study_flag_adds_a_db_outside_the_runs_root(self):
        db = self._db_with("running", slug="elsewhere")
        study = self.tmp / "st"
        study.mkdir()
        far = self.tmp / "far-runs"
        shutil.move(str(db.parent.parent), str(far))
        _study.write_json_atomic(study / "study.json", {
            "schema": _study.SCHEMA, "name": "elsewhere",
            "target": {"repo_name": "router", "path": str(self.wt)},
            "runs_dir": str(far)})
        rc, out, _ = self.safe(self.wt)
        self.assertEqual(rc, 0)
        rc, out, _ = self.safe(self.wt, "--study", str(study))
        self.assertEqual(rc, 1)

    def test_an_old_study_db_in_a_pre_merge_runs_root_still_counts(self):
        # Before the merge, run output went to the machine config's runs_dir
        # (or ~/.cache/investigation). A DB there still blocks (decision 5).
        old = self.tmp / "old-runs"
        self.cfg.mkdir(exist_ok=True)
        (self.cfg / "config.yaml").write_text(f"runs_dir: {old}\n")
        self._db_with("running", runs=old)
        rc, out, err = self.safe(self.wt)
        self.assertEqual(rc, 1, (out, err))
        self.assertIn("inv-1 (blis) is running", " ".join(out["reasons"]))

    def test_the_study_tools_check_their_own_workspaces_runs(self):
        # Ascender calls the check in process, with the runs/ of the
        # workspace the case is in, whatever the environment names.
        from ascender import study_tools
        self._db_with("running")
        os.environ["ASCENDER_WORKSPACE"] = str(self.tmp / "another-ws")
        res = study_tools.StudyTools(workspace=self.runs.parent).safe_to_remove(self.wt, [])
        self.assertFalse(res["safe"])
        self.assertIn("inv-1 (blis) is running", " ".join(res["reasons"]))
        res = study_tools.StudyTools(workspace=self.tmp / "another-ws").safe_to_remove(self.wt, [])
        self.assertTrue(res["safe"], res)

    def test_no_workspace_is_cant_tell(self):
        env = {**self.env, "ASCENDER_WORKSPACE": "", "HOME": str(self.tmp / "nohome")}
        r = subprocess.run([*SAFE_ARGV, "--checkout", str(self.wt)], env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("can't tell", r.stderr)

    def test_never_writes_or_removes(self):
        # The safety check is the tail of ascender/checkouts.py (the module
        # also makes and removes checkouts, after this check says so).
        src = (REPO / "ascender" / "checkouts.py").read_text()
        src = src[src.index("# Is a checkout safe to remove?"):]
        # (" remove(" and ".remove(": the section's own safe_to_remove( is fine.)
        for bad in ("rmtree", "unlink(", "worktree remove", '"worktree", "remove"', ".remove(",
                    " remove(", "(remove(", ".write_", "open_store(", "mode=rw", "subprocess",
                    "import shutil", "from os import"):
            self.assertNotIn(bad, src, bad)
        self.assertIn("?mode=ro", src)


if __name__ == "__main__":
    unittest.main()
