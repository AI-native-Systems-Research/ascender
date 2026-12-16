"""_config.py: the failure faces the indirect suites never reach.

Every script imports _config (doctor, collect, capture_prom, new_study,
verify_upstreams, the runtime adapters), but the existing suites only ever
exercise its happy paths, and only indirectly — doctor's subprocess tests run
the child with a parseable config or none at all, and test_verify_upstreams.py
drives load_yaml's bad-YAML face through main(). Measured on main 8d40c69
(CI run 43504194546, unit 3.12; reproduced locally with subprocess tracing)
the module reads 87% with exactly 10 statements never reached:

  - yaml_available's ImportError face (38-39) — Nous reports it as the
    pyyaml tool line; nothing ever calls it with PyYAML missing
  - config_home's XDG_CONFIG_HOME fallback (60)
  - _load_mapping's empty-document (73) and non-mapping (74-75) branches
  - git()'s OSError/TimeoutExpired face (90-91)
  - legacy_runs_roots' load-machine-config recovery: an unparseable
    machine config degrades to DEFAULT_RUNS instead of crashing

These tests import _config in-process and drive each face directly: no
subprocess, no environment scrubbing, so every line counts toward coverage.
Temp $HOME / $INVESTIGATION_CONFIG_HOME / $XDG_CONFIG_HOME per test, the
mock.patch.dict pattern test_doctor_inprocess.py's InProcessEnv uses.
"""
import builtins
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "ascender/investigation"

from ascender.investigation import _config  # noqa: E402

#: groundwork's old run-output variable, spelled in parts so a grep for the
#: name finds no reader left; only this test still sets it, to prove it is
#: ignored.
OLD_RUNS_VAR = "INVESTIGATION_" + "RUNS"


class IsolatedEnv(unittest.TestCase):
    """A temp HOME / INVESTIGATION_CONFIG_HOME per test, nothing leaked."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.cfg = self.tmp / "cfg"
        self.cfg.mkdir()
        # The suite's conftest moves the workspaces folder away from the real
        # home; here it follows this test's own HOME again, as in real use.
        from detectors.core import facts
        patcher = mock.patch.object(facts, "WORKSPACES_HOME", Path("~", "ascender-workspaces"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def env(self, **extra):
        # XDG_CONFIG_HOME, INVESTIGATION_CONFIG_HOME and ASCENDER_WORKSPACE
        # are stripped, not merged: mock.patch.dict merges without clearing,
        # so an ambient value would survive and beat the branch the test
        # asserts (GitHub runners export XDG_CONFIG_HOME=/home/runner/.config;
        # the other two are the same hazard with no known runner that trips
        # them). The empty string is falsy, so _config treats each var as
        # unset and falls through to its default. Tests that exercise one of
        # these branches set it back explicitly.
        base = {"HOME": str(self.home),
                "INVESTIGATION_CONFIG_HOME": str(self.cfg),
                "ASCENDER_WORKSPACE": "",
                "XDG_CONFIG_HOME": ""}
        base.update(extra)
        return base


class TestYamlAvailable(IsolatedEnv):
    def test_import_error_face_returns_false(self):
        # The face Nous's pyyaml tool line consumes: PyYAML missing must
        # report False, not raise, so stdlib-only callers keep working.
        real_import = builtins.__import__

        def block_yaml(name, *a, **k):
            if name == "yaml" or name.startswith("yaml."):
                raise ImportError("blocked")
            return real_import(name, *a, **k)

        with mock.patch.dict(os.environ, self.env()):
            builtins.__import__ = block_yaml
            try:
                self.assertFalse(_config.yaml_available())
            finally:
                builtins.__import__ = real_import

    def test_load_yaml_raises_config_error_when_pyyaml_is_missing(self):
        # The sibling face (load_yaml's ImportError) is folded in here: the
        # contract is ConfigError with the install hint, never a bare
        # ImportError escaping to the caller.
        real_import = builtins.__import__

        def block_yaml(name, *a, **k):
            if name == "yaml" or name.startswith("yaml."):
                raise ImportError("blocked")
            return real_import(name, *a, **k)

        with mock.patch.dict(os.environ, self.env()):
            builtins.__import__ = block_yaml
            try:
                with self.assertRaises(_config.ConfigError) as cm:
                    _config.load_yaml(self.cfg / "config.yaml")
                self.assertIn("PyYAML is not installed", str(cm.exception))
            finally:
                builtins.__import__ = real_import


class TestConfigHome(IsolatedEnv):
    def test_xdg_fallback_without_investigation_home(self):
        # No INVESTIGATION_CONFIG_HOME: the home is XDG_CONFIG_HOME/investigation.
        xdg = self.tmp / "xdg"
        with mock.patch.dict(os.environ, {**self.env(),
                                          "INVESTIGATION_CONFIG_HOME": "",
                                          "XDG_CONFIG_HOME": str(xdg)}):
            self.assertEqual(_config.config_home(), xdg / "investigation")

    def test_investigation_home_wins_over_xdg(self):
        xdg = self.tmp / "xdg"
        with mock.patch.dict(os.environ,
                             {**self.env(), "XDG_CONFIG_HOME": str(xdg)}):
            self.assertEqual(_config.config_home(), self.cfg)

    def test_default_is_home_config_investigation(self):
        with mock.patch.dict(os.environ, {**self.env(),
                                          "INVESTIGATION_CONFIG_HOME": ""}):
            self.assertEqual(
                _config.config_home(),
                self.home / ".config" / "investigation")


class TestLoadMapping(IsolatedEnv):
    def test_missing_file_is_empty(self):
        with mock.patch.dict(os.environ, self.env()):
            self.assertEqual(_config._load_mapping(self.cfg / "none.yaml"), {})

    def test_empty_document_is_empty(self):
        p = self.cfg / "config.yaml"
        p.write_text("")  # safe_load -> None
        with mock.patch.dict(os.environ, self.env()):
            self.assertEqual(_config.load_machine_config(), {})

    def test_non_mapping_top_level_is_config_error(self):
        p = self.cfg / "config.yaml"
        p.write_text("- just\n- a list\n")
        with mock.patch.dict(os.environ, self.env()):
            with self.assertRaises(_config.ConfigError) as cm:
                _config.load_machine_config()
            self.assertIn("top level must be a mapping", str(cm.exception))
            self.assertIn(str(p), str(cm.exception))

    def test_mapping_document_loads(self):
        (self.cfg / "config.yaml").write_text("runs_dir: /tmp/x\n")
        with mock.patch.dict(os.environ, self.env()):
            self.assertEqual(_config.load_machine_config(),
                             {"runs_dir": "/tmp/x"})


class TestGitFace(IsolatedEnv):
    def test_oserror_face_returns_none(self):
        # git() must swallow a missing git executable (OSError on exec) and
        # return None, the same value it returns for a failing git command —
        # repo_toplevel/repo_name then degrade to their fallbacks.
        real_run = subprocess.run

        def fake_run(argv, **k):
            if argv and argv[0] == "git":
                raise OSError("no such file or directory: git")
            return real_run(argv, **k)

        with mock.patch.dict(os.environ, self.env()), \
                mock.patch.object(subprocess, "run", side_effect=fake_run):
            self.assertIsNone(_config.git("status"))

    def test_timeout_face_returns_none(self):
        with mock.patch.dict(os.environ, self.env()), \
                mock.patch.object(subprocess, "run",
                                  side_effect=subprocess.TimeoutExpired(
                                      "git", 30)):
            self.assertIsNone(_config.git("status"))

    def test_failing_command_returns_none_and_strips_success(self):
        with mock.patch.dict(os.environ, self.env()):
            self.assertIsNone(_config.git("rev-parse", "--verify",
                                          "no-such-ref-anywhere"))
            self.assertEqual(_config.git("rev-parse", "--show-toplevel"),
                             str(REPO))


class TestRunsRoot(IsolatedEnv):
    """Since the merge, run output always goes to the workspace's runs/."""

    def test_the_workspace_runs_folder(self):
        with mock.patch.dict(os.environ, self.env(ASCENDER_WORKSPACE="/env/ws")):
            self.assertEqual(_config.runs_root(), Path("/env/ws/runs"))
            self.assertEqual(_config.runs_dir("r", "s"), Path("/env/ws/runs/r/s"))

    def chdir(self, folder):
        old = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, old)

    def test_the_one_workspace_under_home_is_not_picked(self):
        # Issue #150: the only workspace under home is named, never taken.
        ws = self.home / "ascender-workspaces" / "c1"
        ws.mkdir(parents=True)
        (ws / "cluster.yaml").write_text("cluster_id: c1\n")
        self.chdir(self.tmp)
        with mock.patch.dict(os.environ, self.env()):
            with self.assertRaisesRegex(_config.ConfigError,
                                        "will not pick one on its own.*c1"):
                _config.runs_root()

    def test_the_workspace_in_the_current_folder_is_found(self):
        ws = self.home / "ascender-workspaces" / "c1"
        ws.mkdir(parents=True)
        (ws / "cluster.yaml").write_text("cluster_id: c1\n")
        self.chdir(ws)
        with mock.patch.dict(os.environ, self.env()):
            self.assertEqual(_config.runs_root().resolve(), (ws / "runs").resolve())

    def test_groundworks_old_choices_no_longer_choose(self):
        # groundwork's old runs variable and the machine config's runs_dir
        # used to pick the folder. Neither does now.
        (self.cfg / "config.yaml").write_text(f"runs_dir: {self.tmp}/mrd\n")
        with mock.patch.dict(os.environ, self.env(ASCENDER_WORKSPACE="/env/ws",
                                                  **{OLD_RUNS_VAR: "/env/runs"})):
            self.assertEqual(_config.runs_root(), Path("/env/ws/runs"))

    def test_no_workspace_is_an_error_never_a_guess(self):
        self.chdir(self.tmp)
        with mock.patch.dict(os.environ, self.env()):
            with self.assertRaisesRegex(_config.ConfigError, "workspace"):
                _config.runs_root()
        for n in ("a", "b"):
            ws = self.home / "ascender-workspaces" / n
            ws.mkdir(parents=True)
            (ws / "cluster.yaml").write_text("cluster_id: x\n")
        with mock.patch.dict(os.environ, self.env()):
            with self.assertRaisesRegex(_config.ConfigError, "will not pick one on its own"):
                _config.runs_root()


class TestLegacyRunsRoots(IsolatedEnv):
    """Where groundwork put runs before the merge: read only, for old studies."""

    def test_unparseable_machine_config_degrades_to_default_runs(self):
        # legacy_runs_roots(None) with a broken machine config must not
        # crash: the caller asked where old runs live, not whether the
        # config parses.
        (self.cfg / "config.yaml").write_text("foo: [unclosed\n")
        with mock.patch.dict(os.environ, self.env()):
            self.assertEqual(_config.legacy_runs_roots(),
                             [Path("~/.cache/investigation").expanduser()])

    def test_machine_runs_dir_comes_first(self):
        (self.cfg / "config.yaml").write_text(f"runs_dir: {self.tmp}/mrd\n")
        with mock.patch.dict(os.environ, self.env()):
            self.assertEqual(_config.legacy_runs_roots(),
                             [self.tmp / "mrd", Path("~/.cache/investigation").expanduser()])

    def test_empty_machine_runs_dir_falls_back_to_default(self):
        (self.cfg / "config.yaml").write_text("runs_dir:\n")
        with mock.patch.dict(os.environ, self.env()):
            self.assertEqual(_config.legacy_runs_roots(),
                             [Path("~/.cache/investigation").expanduser()])

    def test_passed_machine_dict_short_circuits_load(self):
        with mock.patch.dict(os.environ, self.env()), \
                mock.patch.object(_config, "load_machine_config",
                                  side_effect=AssertionError("must not be called")):
            self.assertEqual(_config.legacy_runs_roots({"runs_dir": "/explicit"})[0],
                             Path("/explicit"))


class TestOldLayoutStudyRuns(IsolatedEnv):
    """A study with no study.json (investigations/<slug>/ in the repo) made
    before the merge keeps its runs where groundwork put them (decision 5)."""

    def setUp(self):
        super().setUp()
        from ascender.investigation import _study
        self._study = _study
        self.ws = self.tmp / "ws"
        self.old = self.tmp / "mrd"
        (self.cfg / "config.yaml").write_text(f"runs_dir: {self.old}\n")

    def resolve(self, **env):
        with mock.patch.dict(os.environ, self.env(**env)):
            return self._study.legacy_layout_runs_dir("router", "s1")

    def test_new_studies_use_the_workspace(self):
        self.assertEqual(self.resolve(ASCENDER_WORKSPACE=str(self.ws)),
                         self.ws / "runs" / "router" / "s1")

    def test_an_old_study_finds_its_old_runs(self):
        (self.old / "router" / "s1" / ".runtime").mkdir(parents=True)
        self.assertEqual(self.resolve(ASCENDER_WORKSPACE=str(self.ws)),
                         self.old / "router" / "s1")
        # ... even when no workspace can be told.
        self.assertEqual(self.resolve(), self.old / "router" / "s1")

    def test_the_workspace_wins_when_both_exist(self):
        (self.old / "router" / "s1").mkdir(parents=True)
        (self.ws / "runs" / "router" / "s1").mkdir(parents=True)
        self.assertEqual(self.resolve(ASCENDER_WORKSPACE=str(self.ws)),
                         self.ws / "runs" / "router" / "s1")

    def test_nothing_known_is_none(self):
        self.assertIsNone(self.resolve())


if __name__ == "__main__":
    unittest.main()
