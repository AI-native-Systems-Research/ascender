"""G6: rung 3 hand-off (A14, A15) and importing sim2real results.

Made-up names only: the "watched" cluster and namespace here are test
strings, passed in as arguments, as the real ones will be.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from ._cov_child_env import covsite_env  # noqa: E402
from ._runtime_util import tool_argv, SCRIPTS  # noqa: E402
from ascender.investigation import _review as R  # noqa: E402
from ascender.investigation.runtime import goes  # noqa: E402
from ascender.investigation.runtime import gocheck as G  # noqa: E402
from ascender import inbox as IB  # noqa: E402
from ascender.investigation import import_sim2real as IM  # noqa: E402
from ascender.investigation import sim2real_handoff as H  # noqa: E402
from . import test_study_outside as G1  # noqa: E402

HANDOFF = SCRIPTS / "sim2real_handoff.py"
IMPORT = SCRIPTS / "import_sim2real.py"
WATCHED_CLUSTER, WATCHED_NS = "prod-east-7", "serving-ns"
OBJECTIVE = """status: draft
pools:
  pool-a:
    goals:
      - {id: ttft-p95, what: TTFT p95 under 5 s, metric: ttft, target: "< 5 s", priority: 1}
    changes_allowed: [config]
  pool-b:
    goals:
      - {id: errors, what: few errors, metric: e, target: "< 1 %", priority: 1}
    changes_allowed: [code]
"""


def run(script, *args):
    return subprocess.run([*tool_argv(script), *args], capture_output=True,
                          text=True, env={**os.environ, **covsite_env()})


def good_case():
    return {"schema": H.CASE_SCHEMA, "kind": "config",
            "problem": {"measured": True, "summary": "TTFT p95 4.7 s on busy days",
                        "evidence": ["evidence/ttft.json"]},
            "setting": {"name": "prefix-cache-scorer weight",
                        "link": "the scorer sends most prefills to two pods",
                        "evidence": ["evidence/epp-config.txt"]},
            "goal": {"pool": "pool-a", "id": "ttft-p95",
                     "predicted_gain": "TTFT p95 down about 15%"},
            "side_effects": ["TPOT p95 on decode pods", "error rate"],
            "cost": {"estimate": "one 8-GPU node for 3 hours", "amount": 24,
                     "unit": "GPU-hours"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.study = self.tmp / "case-1" / "s1"
        (self.study / "evidence").mkdir(parents=True)
        (self.study / "question.md").write_text("# s1\n")
        (self.study / "evidence" / "ttft.json").write_text('{"ttft_p95": 4.7}')
        (self.study / "evidence" / "epp-config.txt").write_text("weight: 3\n")
        self.objective = self.tmp / "objective.yaml"
        self.objective.write_text(OBJECTIVE)
        self.write_case(good_case())

    def write_case(self, case):
        p = self.study / H.CASE
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(case))

    def bundle(self, name="scorer-w1"):
        s = self.study / "sim2real"
        (s / "overlays").mkdir(parents=True, exist_ok=True)
        (s / "baseline.yaml").write_text("image: shipped\n")
        (s / "overlays" / f"{name}.yaml").write_text("scorer: {weight: 1}\n")

    def check(self):
        return H.check_case(self.study, self.objective)


class EnoughEvidence(Base):
    def test_a_good_case_passes_all_five(self):
        res = self.check()
        self.assertEqual({k: v for k, v in res.items() if v}, {})
        self.assertEqual(set(H.CHECKS), set(res) - {"case"})
        r = run(HANDOFF, "check", "--study", str(self.study), "--objective",
                str(self.objective))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["enough"])

    def test_each_check_fails_on_its_own(self):
        cases = {
            "problem_measured": lambda c: c["problem"].update(measured=False),
            "setting_linked": lambda c: c["setting"].update(link=""),
            "goal_matters": lambda c: c["goal"].update(id="not-a-goal"),
            "side_effects_named": lambda c: c.update(side_effects=[]),
            "cost_stated": lambda c: c["cost"].update(amount=0),
        }
        for check, mutate in cases.items():
            c = good_case()
            mutate(c)
            self.write_case(c)
            res = self.check()
            failed = {k for k, v in res.items() if v}
            self.assertEqual(failed, {check}, (check, res))
            r = run(HANDOFF, "check", "--study", str(self.study), "--objective",
                    str(self.objective))
            self.assertEqual(r.returncode, 1, check)

    def test_more_failures(self):
        c = good_case()
        c["problem"]["evidence"] = ["evidence/missing.json", "../outside.json"]
        c["setting"]["evidence"] = []
        c["goal"].update(pool="pool-b", id="errors")   # a code-only pool
        c["cost"] = {"estimate": "", "amount": True}
        c["kind"] = "code"
        self.write_case(c)
        res = self.check()
        self.assertIn("rung 1 (A16)", " ".join(res["case"]))
        self.assertIn("missing or empty", " ".join(res["problem_measured"]))
        self.assertIn("outside the study", " ".join(res["problem_measured"]))
        self.assertIn("at least one file", " ".join(res["setting_linked"]))
        self.assertIn("does not allow config", " ".join(res["goal_matters"]))
        self.assertEqual(len(res["cost_stated"]), 3)
        c = good_case()
        c["goal"]["pool"] = "pool-z"
        self.write_case(c)
        self.assertIn("not a pool", " ".join(self.check()["goal_matters"]))
        c["goal"] = {"id": "ttft-p95"}
        self.write_case(c)
        self.assertIn("predicted_gain", " ".join(self.check()["goal_matters"]))

    def test_flat_objective_and_missing_files(self):
        self.objective.write_text("goals:\n  - {id: ttft-p95}\n")
        c = good_case()
        c["goal"]["pool"] = None
        self.write_case(c)
        self.assertEqual({k: v for k, v in self.check().items() if v}, {})
        os.remove(self.study / H.CASE)
        with self.assertRaisesRegex(H.Refused, "no rung 3 case"):
            self.check()
        self.write_case(good_case())
        with self.assertRaisesRegex(H.Refused, "no objective"):
            H.check_case(self.study, self.tmp / "nope.yaml")


class Prepare(Base):
    def prep(self, *extra, name="scorer-w1"):
        return run(HANDOFF, "prepare", "--study", str(self.study), "--objective",
                   str(self.objective), "--name", name, "--image",
                   "ghcr.io/example/epp@sha256:" + "a" * 64, "--sim2real",
                   str(self.tmp / "sim2real"), *extra)

    def test_writes_the_handoff_and_runs_nothing(self):
        self.bundle()
        r = self.prep()
        self.assertEqual(r.returncode, 0, r.stderr)
        h = json.loads((self.study / H.HANDOFF_JSON).read_text())
        self.assertEqual([b["path"] for b in h["bundle"]],
                         ["sim2real/baseline.yaml", "sim2real/overlays/scorer-w1.yaml",
                          "sim2real/rung3-case.json"])
        steps = {s["step"]: s for s in h["steps"]}
        self.assertIn("files only", steps["bootstrap"]["needs"])
        self.assertIn("image registry", steps["register"]["needs"])
        self.assertIn("never the watched cluster", steps["test cluster"]["needs"])
        self.assertEqual(steps["test cluster"]["run_by"], "the person only")
        self.assertIn("byo.py", steps["bootstrap"]["commands"][1])
        self.assertIn("--experiment-root", steps["register"]["commands"][0])
        self.assertIn("somewhere else entirely", h["cluster_rule"])
        self.assertTrue(any("24 GPU-hours" in x for x in h["person_supplies"]))
        md = (self.study / H.HANDOFF_MD).read_text()
        for words in ("own go", "Cost:", "somewhere else entirely", "The person supplies",
                      "Side effects to watch"):
            self.assertIn(words, md)
        out = json.loads(r.stdout)
        self.assertEqual(out["review_kind"], "rung3")
        self.assertEqual(out["sha256"], R.sha256_file(self.study / H.HANDOFF_JSON))
        # The digest and code are the ones G3's rung3 card carries.
        s = G.subject("rung3", self.study / H.HANDOFF_JSON)
        self.assertEqual((out["subject_digest"], out["short_code"]), (s.digest, s.code))
        self.assertEqual(out["subject_digest"], "sha256:" + out["sha256"])
        self.assertEqual(out["cost"]["unit"], "GPU-hours")
        self.assertIn("go-card --kind rung3", out["go_card"])
        # Nothing outside the study was created (no experiment root, no sim2real dir).
        self.assertFalse((self.tmp / "sim2real").exists())
        self.assertFalse((self.study / "sim2real" / "experiment").exists())
        # Twice: unchanged.
        before = (self.study / H.HANDOFF_JSON).read_bytes()
        r = self.prep()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(json.loads(r.stdout)["changed"])
        self.assertEqual((self.study / H.HANDOFF_JSON).read_bytes(), before)

    def test_the_rung3_card_shows_the_cost_and_the_evidence(self):
        self.bundle()
        self.assertEqual(self.prep().returncode, 0)
        s = G.subject("rung3", self.study / H.HANDOFF_JSON)
        card = G.render_card(s)
        for words in ("one 8-GPU node for 3 hours (24 GPU-hours)",
                      "problem, measured: TTFT p95 4.7 s on busy days",
                      "evidence/ttft.json", "prefix-cache-scorer weight",
                      "goal: ttft-p95 (pool pool-a): TTFT p95 down about 15%",
                      "TPOT p95 on decode pods; error rate", "step register: needs its own go",
                      "step test cluster", "somewhere else entirely",
                      "you will set up the separate test cluster yourself"):
            self.assertIn(words, card)
        self.assertIn("Run this on a test cluster?", G.title(s))
        # The item carries the same card, and the check rebuilds it the same.
        inbox = self.tmp / "inbox"
        item, _ = G.write_item(s, inbox)
        self.assertIn("24 GPU-hours", item.read_text())
        a = IB.answer_path_in(inbox, item.stem)
        a.parent.mkdir(parents=True)
        a.write_text(f"item: {item.stem}\nchoice: go\ncode: {s.code}\nwho: owner\n")
        self.assertTrue(G.check_item(s, item)["ok"])
        # A rung 3 subject with no stated cost has no card.
        bare = self.tmp / "bare.json"
        bare.write_text('{"schema": "investigation.rung3-handoff/v1"}')
        with self.assertRaisesRegex(G.GoCheckError, "cost"):
            G.subject("rung3", bare)
        bare.write_text("not json")
        with self.assertRaisesRegex(G.GoCheckError, "handoff.json"):
            G.subject("rung3", bare)

    def test_a_tag_ref_says_register_resolves_the_digest(self):
        self.bundle()
        r = run(HANDOFF, "prepare", "--study", str(self.study), "--objective",
                str(self.objective), "--name", "scorer-w1", "--image",
                "ghcr.io/example/epp:v1")
        self.assertEqual(r.returncode, 0, r.stderr)
        h = json.loads((self.study / H.HANDOFF_JSON).read_text())
        self.assertIn("resolves the tag", h["steps"][1]["needs"])

    def test_refusals(self):
        r = self.prep()
        self.assertEqual(r.returncode, 1)
        self.assertIn("bundle file missing", r.stderr)
        self.bundle()
        for bad in ("default", "a b", "x@y", "a" * 129):
            r = self.prep(name=bad)
            self.assertEqual(r.returncode, 1, bad)
        c = good_case()
        c["problem"]["measured"] = False
        self.write_case(c)
        r = self.prep()
        self.assertEqual(r.returncode, 1)
        self.assertIn("not enough evidence for rung 3 (A15)", r.stderr)
        self.assertFalse((self.study / H.HANDOFF_JSON).exists())
        r = run(HANDOFF, "show", "--study", str(self.study))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(run(HANDOFF, "show", "--study", str(self.tmp / "x")).returncode, 2)

    def test_never_runs_sim2real_or_a_cluster_tool(self):
        for script in ("sim2real_handoff.py", "import_sim2real.py"):
            src = (SCRIPTS / script).read_text()
            for bad in ("subprocess", "os.system", "Popen", "urlopen", "socket"):
                self.assertNotIn(bad, src, (script, bad))


@unittest.skipUnless(G1.HAVE_YAML, "PyYAML not installed")
class Import(G1.Base):
    def setUp(self):
        super().setUp()
        # Parent: a study outside the checkout with an approved hand-off.
        self.assertEqual(self.outside().returncode, 0)
        self.parent = self.cases / "case-1" / "s1"
        hp = self.parent / H.HANDOFF_JSON
        hp.parent.mkdir(parents=True)
        hp.write_text(json.dumps({"schema": "investigation.rung3-handoff/v1", "evidence": {
            "cost": {"estimate": "one test run", "amount": 4, "unit": "GPU-hours"}}}) + "\n")
        self.approve()
        r = self.ns("--slug", "s1-rung3", "--location", str(self.cases / "case-1"),
                    "--target", str(self.wt), "--parent", str(self.parent))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.child = self.cases / "case-1" / "s1-rung3"
        self.results = self.tmp / "exp" / "workspace" / "runs" / "run-1"
        raw = self.results / "results" / "treatment" / "wl" / "i1" / "metrics" / "raw"
        raw.mkdir(parents=True)
        (self.results / "run_metadata.json").write_text(json.dumps(
            {"version": 1, "run_name": "run-1", "cluster_id": "test-gpu-1"}))
        (raw / "pod_1_metrics.log").write_text(
            'vllm:num_requests_running{model_name="m",namespace="s2r-test"} 3\n')

    def go_item(self, case="case-1", header=None):
        """The owner's inbox go for the hand-off, through G3's rung3 card; the
        item names its case."""
        s = G.subject(H.REVIEW_KIND, self.parent / H.HANDOFF_JSON)
        inbox = self.tmp / "inbox"
        item, _ = G.write_item(s, inbox, header={"case_id": case} if header is None
                               else header)
        a = IB.answer_path_in(inbox, item.stem)
        a.parent.mkdir(parents=True, exist_ok=True)
        a.write_text(f"item: {item.stem}\nchoice: go\ncode: {s.code}\nwho: owner\n")
        return s, item

    def approve(self):
        """The owner's inbox go, recorded as used by `sim2real_handoff.py
        record-go --case` (a row in the parent's runtime DB)."""
        _, item = self.go_item()
        r = run(HANDOFF, "record-go", "--study", str(self.parent), "--item", str(item),
                "--case", "case-1")
        self.assertEqual(r.returncode, 0, r.stderr)
        return item

    def new_handoff(self, amount=5):
        """Change the hand-off's bytes: it has no go yet."""
        hp = self.parent / H.HANDOFF_JSON
        hp.write_text(json.dumps({"schema": "investigation.rung3-handoff/v1", "evidence": {
            "cost": {"estimate": "one test run", "amount": amount,
                     "unit": "GPU-hours"}}}) + "\n")
        return G.subject(H.REVIEW_KIND, hp)

    def rows(self):
        return goes.list_used(self.parent)

    def imp(self, *extra, results=None, study=None):
        return run(IMPORT, "--study", str(study or self.child), "--results",
                   str(results or self.results), "--watched-cluster", WATCHED_CLUSTER,
                   "--watched-namespace", WATCHED_NS, *extra)

    def test_imports_into_the_linked_study(self):
        r = self.imp()
        self.assertEqual(r.returncode, 0, r.stderr)
        dest = self.child / "telemetry" / "sim2real-run-1"
        self.assertEqual((dest / "run_metadata.json").read_bytes(),
                         (self.results / "run_metadata.json").read_bytes())
        cap = json.loads((dest / "capture.json").read_text())
        self.assertEqual(cap["source"]["kind"], "import")
        self.assertEqual(set(cap["files"]), {"run_metadata.json",
                         "results/treatment/wl/i1/metrics/raw/pod_1_metrics.log"})
        rec = json.loads((self.child / IM.RECORD).read_text())
        self.assertEqual(rec["parent"]["path"], str(self.parent))
        self.assertEqual(rec["ran_on"], {"clusters": ["test-gpu-1"],
                                         "namespaces": ["s2r-test"]})
        self.assertEqual(rec["handoff"]["approved_by"], "owner")
        again = self.imp()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertFalse(json.loads(again.stdout)["imported"])

    def test_refuses_results_naming_the_watched_cluster(self):
        (self.results / "run_metadata.json").write_text(json.dumps(
            {"cluster_id": WATCHED_CLUSTER}))
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("watched cluster", r.stderr)
        self.assertFalse((self.child / "telemetry").exists())

    def test_refuses_a_watched_namespace_label_or_a_bare_mention(self):
        log = next(self.results.rglob("*_metrics.log"))
        log.write_text(f'vllm:x{{namespace="{WATCHED_NS}"}} 1\n')
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("watched namespace", r.stderr)
        log.write_text('vllm:x{namespace="s2r-test"} 1\n')
        (self.results / "notes.txt").write_text(f"copied from {WATCHED_CLUSTER} dashboards\n")
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("mentions the watched cluster", r.stderr)
        (self.results / "notes.txt").unlink()
        (self.results / "extra.yaml").write_text(f"namespaces: [{WATCHED_NS}]\n")
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("extra.yaml", r.stderr)

    def test_refuses_results_naming_a_watched_pool(self):
        pool = "serving-pool-x"
        log = next(self.results.rglob("*_metrics.log"))
        good = log.read_text()
        for text, where in ((f'vllm:x{{namespace="s2r-test",inference_pool="{pool}"}} 1\n',
                             "watched pool"),
                            (f"route via {pool} today\n", "mentions the watched pool")):
            log.write_text(text)
            r = self.imp("--watched-pool", pool)
            self.assertEqual(r.returncode, 1, text)
            self.assertIn(where, r.stderr)
        log.write_text(good)
        res = self.results / "resources"
        res.mkdir()
        (res / "pool.yaml").write_text(
            f"kind: InferencePool\nmetadata: {{name: {pool}, namespace: s2r-test}}\n")
        r = self.imp("--watched-pool", pool)
        self.assertEqual(r.returncode, 1)
        self.assertIn("InferencePool", r.stderr)
        (res / "pool.yaml").write_text(
            "kind: InferencePool\nmetadata: {name: test-pool, namespace: s2r-test}\n")
        r = self.imp("--watched-pool", pool)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads((self.child / IM.RECORD).read_text())
        self.assertEqual(rec["checked_against"]["pools"], [pool])

    def test_refuses_results_that_name_nowhere(self):
        (self.results / "run_metadata.json").write_text('{"run_name": "run-1"}')
        next(self.results.rglob("*_metrics.log")).write_text("vllm:x 1\n")
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("name no cluster or namespace", r.stderr)

    def test_refuses_without_an_approved_handoff_or_a_parent(self):
        hp = self.parent / H.HANDOFF_JSON
        hp.write_text(hp.read_text().replace("one test run", "changed"))
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("no recorded go", r.stderr)
        item = self.approve()
        self.assertEqual(self.imp().returncode, 0)
        # The record is accepted only while G3's check still passes for it.
        text = item.read_text()
        item.write_text(text + "edited\n")
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("G3's go check refuses it now", r.stderr)
        item.write_text(text)
        lone = self.cases / "lone"
        lone.mkdir()
        r = self.imp(study=lone)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no study.json", r.stderr)
        self.assertEqual(self.outside(slug="s3").returncode, 0)
        r = self.imp(study=self.cases / "case-1" / "s3")
        self.assertIn("names no parent", r.stderr)

    def test_record_go_needs_a_good_go(self):
        r = run(HANDOFF, "record-go", "--study", str(self.parent), "--case", "case-1")
        self.assertEqual(r.returncode, 2)
        s = G.subject("rung3", self.parent / H.HANDOFF_JSON)
        r = run(HANDOFF, "record-go", "--study", str(self.parent), "--quote",
                f"go {s.code}", "--who", "owner")
        self.assertEqual(r.returncode, 2)      # a go is used for one case: --case
        self.assertIn("--case", r.stderr)
        plan_code = G.kind_code("plan", s.digest)
        r = run(HANDOFF, "record-go", "--study", str(self.parent), "--quote",
                f"go {plan_code}", "--who", "owner", "--case", "case-1")
        self.assertEqual(r.returncode, 1)      # a plan's code never approves rung 3
        self.assertIn("short code", r.stderr)
        attended = {"ASCENDER_UNATTENDED": ""}
        chat = ("record-go", "--study", str(self.parent), "--quote", f"go {s.code}",
                "--who", "owner", "--case", "case-1")
        with mock.patch.dict(os.environ, attended):
            r = run(HANDOFF, *chat)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["source"], "chat")
        # Used once: the same chat go again, and setUp's inbox go again, are
        # refused, and nothing more is written.
        with mock.patch.dict(os.environ, attended):
            r = run(HANDOFF, *chat)
        self.assertEqual(r.returncode, 1)
        self.assertIn("already used", r.stderr)
        _, item = self.go_item()
        r = run(HANDOFF, "record-go", "--study", str(self.parent), "--item", str(item),
                "--case", "case-1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already used", r.stderr)
        self.assertEqual([(g["source"], g["case_id"]) for g in self.rows()],
                         [("inbox", "case-1"), ("chat", "case-1")])
        self.assertFalse((self.parent / "reviews").exists())   # no review records now

    def test_an_inbox_go_names_the_one_case_it_is_for(self):
        s = self.new_handoff()
        for header, words in (({}, "is for finding None"),
                              ({"case_id": "case-2"}, "is for finding 'case-2'")):
            with self.subTest(header=header):
                _, item = self.go_item(header=header)
                r = run(HANDOFF, "record-go", "--study", str(self.parent), "--item",
                        str(item), "--case", "case-1")
                self.assertEqual(r.returncode, 1)
                self.assertIn(words, r.stderr)
                item.unlink()
        self.assertEqual([g for g in self.rows() if g["subject_digest"] == s.digest], [])

    def test_one_go_never_counts_for_two_cases(self):
        """Two studies whose hand-offs have the same bytes share a short code.
        A chat go used for one case is refused for the other: every study DB
        in the workspace's runs/ is read before the go is recorded."""
        self.assertEqual(self.outside(slug="s9", location=self.cases / "case-9").returncode, 0)
        other = self.cases / "case-9" / "s9"
        (other / "sim2real").mkdir(parents=True)
        (other / H.HANDOFF_JSON).write_bytes((self.parent / H.HANDOFF_JSON).read_bytes())
        s = G.subject(H.REVIEW_KIND, other / H.HANDOFF_JSON)
        quote = ("--quote", f"go {s.code}", "--who", "owner")
        with mock.patch.dict(os.environ, {"ASCENDER_UNATTENDED": ""}):
            r = run(HANDOFF, "record-go", "--study", str(self.parent), *quote,
                    "--case", "case-1")
            self.assertEqual(r.returncode, 0, r.stderr)
            r = run(HANDOFF, "record-go", "--study", str(other), *quote, "--case", "case-9")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already used", r.stderr)
        self.assertIn("case-1", r.stderr)
        self.assertEqual(goes.list_used(other), [])

    def test_record_go_source_ui(self):
        s = self.new_handoff()                   # no go for these bytes yet
        mine = lambda: [g for g in self.rows() if g["subject_digest"] == s.digest]  # noqa: E731
        ui = ("record-go", "--study", str(self.parent), "--quote", s.code,
              "--who", "owner", "--source", "ui", "--case", "case-1")
        for name in ("ASCENDER_UNATTENDED",):
            off = {"ASCENDER_UNATTENDED": ""}
            with mock.patch.dict(os.environ, {**off, name: "1"}):
                r = run(HANDOFF, *ui)
            with self.subTest(flag=name):
                self.assertEqual(r.returncode, 1)
                self.assertIn("Rung 3 needs someone present", r.stderr)
                self.assertEqual(mine(), [])
        r = run(HANDOFF, "record-go", "--study", str(self.parent), "--item",
                str(self.tmp / "inbox" / "x.md"), "--source", "ui", "--case", "case-1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--quote only", r.stderr)
        attended = {"ASCENDER_UNATTENDED": ""}
        with mock.patch.dict(os.environ, attended):
            r = run(HANDOFF, *ui)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["source"], "ui")
        (row,) = mine()
        self.assertEqual((row["source"], row["case_id"]), ("ui", "case-1"))
        # The import re-checks the recorded go; a ui go recorded attended
        # counts, attended; unattended, a typed go is refused (inbox only).
        with mock.patch.dict(os.environ, attended):
            self.assertTrue(goes.require(self.parent, kind="rung3",
                                         file=H.HANDOFF_JSON)["note"])
            r = self.imp()
        self.assertEqual(r.returncode, 0, r.stderr)
        with self.assertRaisesRegex(goes.GoError, "unattended"):
            goes.require(self.parent, kind="rung3", file=H.HANDOFF_JSON,
                         env={"ASCENDER_UNATTENDED": "1"})

    def test_record_go_refused_unattended_even_from_the_inbox(self):
        # Owner decision 2026-11-24: rung 3 needs someone present. An
        # unattended run leaves the inbox go as it is, unused, and records
        # nothing; an attended run records it afterwards.
        s = self.new_handoff()                   # no go for these bytes yet
        mine = lambda: [g for g in self.rows() if g["subject_digest"] == s.digest]  # noqa: E731
        _, item = self.go_item()
        inbox = self.tmp / "inbox"
        answer = IB.answer_path_in(inbox, item.stem)
        files = {f: f.read_bytes() for f in inbox.rglob("*") if f.is_file()}
        for name in ("ASCENDER_UNATTENDED",):
            off = {"ASCENDER_UNATTENDED": ""}
            with mock.patch.dict(os.environ, {**off, name: "1"}):
                r = run(HANDOFF, "record-go", "--study", str(self.parent), "--item",
                        str(item), "--case", "case-1")
            with self.subTest(flag=name):
                self.assertEqual(r.returncode, 1)
                self.assertIn("Rung 3 needs someone present", r.stderr)
                self.assertEqual(mine(), [])
                self.assertEqual({f: f.read_bytes() for f in inbox.rglob("*")
                                  if f.is_file()}, files)
        self.assertTrue(answer.is_file())
        attended = {"ASCENDER_UNATTENDED": ""}
        with mock.patch.dict(os.environ, attended):
            r = run(HANDOFF, "record-go", "--study", str(self.parent), "--item", str(item),
                    "--case", "case-1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([g["source"] for g in mine()], ["inbox"])

    def test_an_old_studys_review_record_still_counts_for_a_go_given_before(self):
        """Decision 5: a study whose rung 3 go was recorded before the go
        record began keeps its review record (reviews/rung3-<sha16>.json),
        and the import accepts it, checked as before. A review record
        written after its DB got the go record is not proof."""
        s = self.new_handoff(amount=6)
        _, item = self.go_item()
        check = G.check_item(s, item)
        rec = R.from_check(self.parent, name="s1", file=H.HANDOFF_JSON, check=check,
                           item=item, at="2026-11-01T10:00:00Z")
        rp = R.write(self.parent, rec)
        r = self.imp()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads((self.child / IM.RECORD).read_text())["handoff"]
        self.assertEqual((got["review"], got["approved_by"]), (str(rp), "owner"))
        self.assertIn("G3 go check passed again", got["approval_check"])
        # The same record dated after the go record began is refused.
        shutil.rmtree(self.child / "telemetry")
        rp.write_text(json.dumps(dict(rec, at="2099-01-01T00:00:00Z")))
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("proof only for a go given before", r.stderr)
        # The go that old record used is never used again, by record-go too.
        rp.write_text(json.dumps(rec))
        r = run(HANDOFF, "record-go", "--study", str(self.parent), "--item", str(item),
                "--case", "case-1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already used", r.stderr)
        self.assertEqual([g for g in self.rows() if g["subject_digest"] == s.digest], [])
        # And an old record is still checked as before: a changed answer fails.
        rp.write_text(json.dumps(rec))
        answer = IB.answer_path_in(item.parent, item.stem)
        answer.write_text(answer.read_text().replace("choice: go", "choice: no"))
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("refuses it now", r.stderr)

    def test_import_unattended_uses_the_go_recorded_attended(self):
        # Importing acts on a go already accepted in an attended session, so
        # it may run unattended (like launching a go already given, Q4).
        with mock.patch.dict(os.environ, {"ASCENDER_UNATTENDED": "1"}):
            r = self.imp()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["imported"])

    def test_usage_and_symlinks(self):
        r = run(IMPORT, "--study", str(self.child), "--results", str(self.results),
                "--watched-namespace", WATCHED_NS)
        self.assertEqual(r.returncode, 2)       # watched cluster is required
        r = self.imp(results=self.tmp / "nope")
        self.assertEqual(r.returncode, 1)
        os.symlink(self.tmp, self.results / "link")
        r = self.imp()
        self.assertEqual(r.returncode, 1)
        self.assertIn("symlinks", r.stderr)
        os.unlink(self.results / "link")
        r = self.imp("--id", "bad id")
        self.assertEqual(r.returncode, 1)
        with self.assertRaisesRegex(IM.Refused, "must not be empty"):
            IM.import_results(self.child, self.results, [" "], [WATCHED_NS])


if __name__ == "__main__":
    unittest.main()
