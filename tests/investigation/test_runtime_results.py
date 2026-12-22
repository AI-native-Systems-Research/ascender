"""R7: results and evidence integration (plan §4.6, §5 R7; spec §11).

Drives real preparations through the test-only fake adapter (native
output written by each test) and the shipped Spotlights static adapter (its
engine hooks injected, as in R5's tests), reserves the invocation directly
and records its exit, so no supervisor or engine is ever spawned. Every test that builds
a result also asserts nothing was (re)launched.
"""
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from ._runtime_util import tool_argv, RUNTIME  # noqa: E402
from ascender.investigation.runtime import adapters as A  # noqa: E402
from ascender.investigation.runtime import approval as AP  # noqa: E402
from ascender.investigation.runtime import results as RS  # noqa: E402
from ascender.investigation.runtime import store as S  # noqa: E402
from ascender.investigation.runtime import supervisor as SV  # noqa: E402
from ascender.investigation.runtime.adapters.base import NativeState  # noqa: E402
from ascender.investigation.runtime.adapters.blis import BlisAdapter  # noqa: E402
from ascender.investigation.runtime.contracts import CLAIM_KEYS, validate_message  # noqa: E402
from ascender.investigation.runtime.export import export_study  # noqa: E402
from .test_runtime_prepare import Base as FakeBase  # noqa: E402
from .test_runtime_prepare import go  # noqa: E402
from .test_runtime_spotlights_static import Base as SpotBase  # noqa: E402

from ascender.investigation import collect_spotlights as CS  # noqa: E402


def snapshot(root: Path) -> dict:
    if not root.exists():
        return {}
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size,
                     p.read_bytes() if p.is_file() else None)
            for p in sorted(root.rglob("*"))}


class NoLaunch:
    """Fails the test if anything starts a supervisor or an engine. Other
    subprocesses (git, validate_answer.py) are allowed and recorded."""

    ENGINES = ("engine", "fake-engine", "blis", "spotlights-engine", "signal-pipeline")

    def __init__(self, case):
        self.case = case
        self.spawned: list = []

    def __enter__(self):
        boom = mock.Mock(side_effect=AssertionError("results must never launch"))
        real = subprocess.Popen
        me = self

        class Guard(real):
            def __init__(self, args, *a, **kw):
                argv = [str(x) for x in (args if isinstance(args, (list, tuple))
                                         else [args])]
                me.spawned.append(argv)
                if "_supervise" in argv or Path(argv[0]).name in me.ENGINES:
                    raise AssertionError(f"results must never launch: {argv}")
                super().__init__(args, *a, **kw)
        self.patches = [mock.patch.object(SV, "spawn_supervisor", boom),
                        mock.patch.object(SV, "launch", boom),
                        mock.patch.object(SV, "supervise", boom),
                        mock.patch.object(subprocess, "Popen", Guard)]
        for p in self.patches:
            p.start()
        self.before = [i["inv_id"] for i in self.case.store.list_invocations()]
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()
        self.case.assertEqual(self.before,
                              [i["inv_id"] for i in self.case.store.list_invocations()],
                              "a result created an invocation")


NEXT_STEP = {"interpretation_of_prior": "the prior run settled one arm",
             "remaining_uncertainty": "the other arm",
             "expected_information_gain": "settles the other arm",
             "rationale": "test: a follow-on request in the same study"}


class Mixin:
    """Prepared + approved + reserved + exited, without spawning anything."""

    def invoke(self, prep, *, rc=0, cancel=False, state=SV.EXITED):
        AP.approve(self.store, prep.prep_id, code=prep.short_code, source="chat", who="owner",
                   quote=go(prep.short_code, prep.prep_id), env=self.env)
        inv_id = f"inv-{prep.prep_id[-8:]}"
        self.store.reserve_invocation(inv_id, prep.prep_id, launch={
            "argv": ["engine"], "logs": SV.log_paths(self.store, inv_id)})
        if cancel:
            self.store.request_cancel(inv_id, {"reason": "test"})
        if state != SV.RESERVED:
            self.store.transition(inv_id, (SV.RESERVED,), state, exit_code=rc,
                                  ended_at=S.now())
        return inv_id

    def build(self, inv_id, **kw):
        with NoLaunch(self):
            res = RS.build(self.store, inv_id, env=self.env, **kw)
        msg = res["message"]
        self.assertEqual(validate_message(msg, {}), [])
        for c in (msg["body"].get("findings") or {}).get("claims", []):
            self.assertEqual(tuple(c), CLAIM_KEYS)
        return msg["body"], res


# --- the results rules, through the fake adapter ---------------------------------

CLAIM = {"id": "C1", "metric": "p99_ttft_ms", "value": 412.5, "condition": "weight 2",
         "evidence": "results.json", "verified": True}
COMPLETED = {"final.json": {"status": "completed"}}


def completed_files() -> dict:
    """A completed fake run's native files, with a collected claim."""
    return dict(COMPLETED, **{"collect.json": {"state": "collected", "claims": [CLAIM]}})


class FakeRuns(Mixin, FakeBase):
    """Runs through the test-only fake adapter: a run's native output is the
    files a test writes into its work dir (final.json decides the execution;
    collect.json is what collect() returns)."""

    def setUp(self):
        super().setUp()
        self.study = self.repo / "investigations" / "s1"
        self.study.mkdir(parents=True)
        self.n = 0

    def run_native(self, files, *, rc=0, cancel=False, state=SV.EXITED, **body_over):
        """Submit, prepare, approve and reserve a run, put `files` in its work
        dir, and record its exit. Returns (inv_id, work_dir)."""
        self.n += 1
        wid = f"w-{self.n}"
        body_over.setdefault("question", f"Does weight 2 beat weight 1 (run {self.n})?")
        body_over.setdefault("semantics", {"models": {"session": "model-x"},
                                           "run_id": f"fakerun-{self.n:04d}"})
        if self.store.list_invocations():     # a later request needs next_step
            body_over.setdefault("next_step", NEXT_STEP)
        self.submit(self.req(f"req-{self.n}", work_id=wid, **body_over))
        prep = self.prepare(wid)
        rec = self.store.get_preparation(prep.prep_id)["record"]
        wd = self.adapter.work_dir(rec)
        wd.mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            (wd / name).write_text(body if isinstance(body, str) else json.dumps(body))
        return self.invoke(prep, rc=rc, cancel=cancel, state=state), wd

    def collected(self, **over):
        return dict({"state": "collected", "claims": [CLAIM]}, **over)


class FakeResults(FakeRuns):
    """The results rules (spec §11), through the fake adapter. Before issue
    #209's phase 10 these ran through the Nous adapter and its fixtures."""

    def test_inconclusive_and_negative_findings_are_completed_executions(self):
        for cls in ("not_supported", "inconclusive"):
            with self.subTest(cls):
                inv, _ = self.run_native(dict(COMPLETED, **{"collect.json": self.collected(
                    outcome={"classification": cls, "reason": f"the engine says {cls}"},
                    hypotheses=[{"id": "H1", "classification": "not_supported",
                                 "partial": False},
                                {"id": "H2", "classification": "inconclusive",
                                 "partial": False}],
                    spend={"reported_usd": 1.5, "completeness": "partial",
                           "source": "engine meter"},
                    limitations=[{"source": "engine", "text": "one arm only"}])}))
                b, _ = self.build(inv)
                self.assertEqual(b["execution"]["state"], "completed")
                self.assertEqual(b["execution"]["native_stop_reason"], "completed")
                self.assertEqual(b["collection"], {"state": "collected", "reason": None})
                cls_of = {h["id"]: h["classification"] for h in b["findings"]["hypotheses"]}
                self.assertEqual(cls_of, {"H1": "not_supported", "H2": "inconclusive"})
                self.assertFalse(b["findings"]["partial"])
                self.assertEqual(b["findings"]["claims"][0]["id"], "C1")
                self.assertEqual(b["outcome"]["classification"], cls)
                self.assertEqual(b["outcome"]["classified_by"], "runtime")
                self.assertTrue(b["outcome"]["hypothesis_ref"].endswith(":body.hypothesis"))
                self.assertEqual(b["spend"]["completeness"], "partial")
                self.assertIn("engine", {x["source"] for x in b["limitations"]})
                self.assertTrue(any(x["name"] == "max_iterations" for x in b["limits"]))
                self.assertTrue(b["versions"]["adapter"].startswith(
                    f"{self.adapter.capability}/"))

    def test_an_adapter_with_no_outcome_is_unavailable_with_a_reason(self):
        inv, _ = self.run_native(dict(COMPLETED, **{"collect.json": self.collected()}))
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertEqual(b["outcome"]["classification"], "unavailable")
        self.assertTrue(b["outcome"]["explanation"].strip())
        self.assertEqual(b["findings"]["claims"][0]["id"], "C1")

    def test_coordinator_negative_and_inconclusive_outcomes_stay_completed(self):
        for cls in ("not_supported", "inconclusive"):
            with self.subTest(cls):
                inv, _ = self.run_native(dict(COMPLETED, **{"collect.json": self.collected()}))
                b, _ = self.build(inv, outcome=(cls, "effect within 2x noise in W1-W3"))
                self.assertEqual(b["execution"]["state"], "completed")
                self.assertEqual(b["outcome"]["classification"], cls)
                self.assertEqual(b["outcome"]["classified_by"], "coordinator")
                self.assertTrue(b["outcome"]["hypothesis_ref"].endswith(":body.hypothesis"))

    def test_coordinator_outcome_refused_without_hypothesis_or_completion(self):
        inv, _ = self.run_native(dict(COMPLETED, **{"collect.json": self.collected()}),
                                 hypothesis=None)
        with self.assertRaises(RS.ResultError) as cm:
            RS.build(self.store, inv, env=self.env, outcome=("supported", "x"))
        self.assertIn("hypothesis", str(cm.exception))
        b, _ = self.build(inv, outcome=("other", "a sweep, not a hypothesis test"))
        self.assertEqual(b["outcome"]["classification"], "other")
        inv2, _ = self.run_native({"partial.txt": "x",
                                   "collect.json": self.collected(partial=True)}, rc=1)
        with self.assertRaises(RS.ResultError) as cm:
            RS.build(self.store, inv2, env=self.env, outcome=("not_supported", "x"))
        self.assertIn("only for a completed execution", str(cm.exception))

    def test_halt_is_failed_with_partial_findings(self):
        # An engine that stops part way (no final record) and leaves partial
        # evidence: a failed execution whose findings are labelled partial.
        inv, _ = self.run_native({"partial.txt": "x", "collect.json": self.collected(
            partial=True, hypotheses=[{"id": "H1", "classification": "inconclusive",
                                       "partial": True}])}, rc=1)
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "failed")
        self.assertTrue(b["findings"]["partial"])
        self.assertTrue(all(h["partial"] for h in b["findings"]["hypotheses"]))
        self.assertTrue(b["outcome"]["partial"])
        self.assertEqual(b["outcome"]["classification"], "unavailable")
        self.assertIn("execution failed", b["outcome"]["explanation"])
        self.assertIn("runtime", {x["source"] for x in b["limitations"]})

    def test_failure_without_partial_evidence_carries_no_findings(self):
        inv, _ = self.run_native({"final.json": {"status": "failed"},
                                  "collect.json": {"state": "unavailable",
                                                   "reason": "the engine wrote no results"}})
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "failed")
        self.assertEqual(b["execution"]["native_stop_reason"], "failed")
        self.assertNotIn("findings", b)
        self.assertEqual(b["outcome"]["classification"], "unavailable")
        self.assertIn("failed", b["outcome"]["explanation"])
        self.assertIsNone(b["spend"]["reported_usd"])

    def test_collection_failure_preserves_evidence_and_never_reruns(self):
        inv, wd = self.run_native(dict(COMPLETED, **{"collect.json": self.collected()}))
        RS.collect(self.store, inv, env=self.env)       # classify (exited -> completed)
        row = self.store.get_invocation(inv)
        native = snapshot(wd)
        with mock.patch.object(self.adapter, "collect",
                               side_effect=OSError("disk went away")):
            b, _ = self.build(inv)
        self.assertEqual(b["collection"]["state"], "failed")
        self.assertIn("disk went away", b["collection"]["reason"])
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertNotIn("findings", b)
        self.assertEqual(b["outcome"]["classification"], "unavailable")
        self.assertIn("collection failed", b["outcome"]["explanation"])
        after = self.store.get_invocation(inv)
        for k in ("state", "exit_code", "ended_at", "native", "engine_pid", "prep_id"):
            self.assertEqual(row[k], after[k], k)
        self.assertEqual(native, snapshot(wd))
        # Retry: collection is read-only and repeatable.
        b2, _ = self.build(inv)
        self.assertEqual(b2["collection"]["state"], "collected")
        self.assertEqual(native, snapshot(wd))
        evs = [e["event"] for e in self.store.list_events(entity_id=inv)]
        self.assertEqual(evs.count("result:built"), 2)

    def test_validation_failure_preserves_evidence_and_never_reruns(self):
        inv, wd = self.run_native(dict(COMPLETED, **{"collect.json": self.collected()}))
        native = snapshot(wd)
        (self.study / "final").mkdir()
        bad = {"answer": "x", "deliverable": None, "repro": "true",
               "claims": [{"id": "C1", "metric": "capacity", "value": 9.99,
                           "condition": "bs=32", "evidence": "nope.json"}]}
        (self.study / "final" / "answer.json").write_text(json.dumps(bad))
        b, _ = self.build(inv)
        v = b["validation"]
        self.assertEqual((v["state"], v["exit_code"]), ("failed", 1))
        self.assertIn("does not exist", v["reason"])
        report = Path(v["report_ref"]["location"])
        self.assertIn("nope.json", report.read_text())
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertEqual(b["collection"]["state"], "collected")
        self.assertEqual(native, snapshot(wd))
        # A passing answer: evidence in the study.
        (self.study / "r.json").write_text('{"capacity": 1.2}')
        good = dict(bad, claims=[dict(bad["claims"][0], value=1.2, evidence="r.json")])
        (self.study / "final" / "answer.json").write_text(json.dumps(good))
        b, _ = self.build(inv)
        self.assertEqual((b["validation"]["state"], b["validation"]["exit_code"]),
                         ("passed", 0))

    def test_engine_answer_validated_when_study_has_none(self):
        inv, wd = self.run_native(COMPLETED)     # the work dir is known only now
        answer = {"answer": "Weight 2 did not help.", "deliverable": None, "repro": "true",
                  "claims": [{k: CLAIM[k] for k in CLAIM_KEYS}]}
        (wd / "answer.json").write_text(json.dumps(answer))
        (wd / "results.json").write_text(json.dumps({"p99_ttft_ms": 412.5}))
        (wd / "collect.json").write_text(json.dumps(self.collected(
            answer_path=str(wd / "answer.json"), answer_root=str(wd))))
        b, _ = self.build(inv)
        v = b["validation"]
        self.assertEqual(v["answer_ref"]["location"], str(wd / "answer.json"))
        self.assertEqual((v["state"], v["exit_code"]), ("passed", 0))
        self.assertEqual(b["findings"]["answer_ref"]["location"], str(wd / "answer.json"))
        self.assertEqual(b["execution"]["state"], "completed")

    def test_not_terminal_is_refused_and_recovery_required_is_reported(self):
        self.submit()
        prep = self.prepare()
        AP.approve(self.store, prep.prep_id, code=prep.short_code, source="chat", who="owner",
                   quote=go(prep.short_code, prep.prep_id), env=self.env)
        from ascender.investigation.runtime import procid
        me = os.getpid()
        self.store.reserve_invocation("inv-live", prep.prep_id,
                                      launcher=(me, procid.start_time(me)),
                                      launch={"argv": ["engine"]})
        with NoLaunch(self), self.assertRaises(RS.ResultError):
            RS.build(self.store, "inv-live", env=self.env)
        c = RS.collect(self.store, "inv-live", env=self.env)
        self.assertEqual(c["collection"]["state"], "not_run")
        self.store.transition("inv-live", (SV.RESERVED,), SV.RECOVERY_REQUIRED)
        b, _ = self.build("inv-live")
        self.assertEqual(b["execution"]["state"], "recovery_required")
        self.assertEqual(b["collection"]["state"], "not_run")
        self.assertEqual(b["outcome"]["classification"], "unavailable")
        self.assertNotIn("findings", b)

    def test_export_writes_results(self):
        inv, _ = self.run_native(dict(COMPLETED, **{"collect.json": self.collected()}))
        self.build(inv)
        export_study(self.store, self.study, env=self.env)
        out = json.loads((self.study / "runtime" / "results" / f"{inv}.json").read_text())
        self.assertEqual(out["grants"], "nothing")
        self.assertEqual(out["record"]["message"]["body"]["invocation_id"], inv)

    def test_secret_in_raw_output_only_fails_the_collection(self):
        # A secret in a part of the adapter's raw output that never reaches
        # Normalized.summary(): the secret check covers the whole raw output,
        # so the collection fails and nothing of it is recorded.
        secret = "sk-planted-results-4f5a6b7c8d9e0f"
        self.env["FAKE_API_TOKEN"] = secret
        inv, wd = self.run_native(dict(COMPLETED, **{"collect.json": self.collected(
            engine_notes={"answer": f"Partly. leaked {secret}"})}))
        with NoLaunch(self):
            out = RS.collect(self.store, inv, env=self.env, study=self.study)
        self.assertEqual(out["collection"]["state"], "failed")
        self.assertEqual(out["collection"]["reason"],
                         "collection output contained a secret value; not recorded")
        self.assertIsNone(out["adapter_output"])
        self.assertFalse((self.study / "collection.json").exists())
        for e in self.store.list_events(entity_id=inv):
            self.assertNotIn(secret, json.dumps(e))
        self.assertNotIn(secret, json.dumps(out))
        # The native output itself is kept as is (a failed collection changes
        # nothing else).
        self.assertIn(secret, (wd / "collect.json").read_text())

    def test_adapter_returning_a_non_dict_fails_the_collection_cleanly(self):
        # A truthy non-dict from adapter.collect() raises TypeError inside
        # the try, which the guard exists to turn into a failed collection.
        # Before the fix `raw` kept the non-dict value through the except
        # branch, so the failure path itself died with AttributeError at
        # `raw.items()` instead of reporting the collection as failed.
        inv, _ = self.run_native(dict(COMPLETED, **{"collect.json": self.collected()}))
        RS.collect(self.store, inv, env=self.env)  # classify: exited -> completed
        with NoLaunch(self):
            with mock.patch.object(self.adapter, "collect",
                                   return_value=["not", "a", "dict"]):
                out = RS.collect(self.store, inv, env=self.env, study=self.study)
        self.assertEqual(out["collection"]["state"], "failed")
        self.assertIn("adapter.collect returned no dict",
                      out["collection"]["reason"])
        self.assertIsNone(out["adapter_output"])
        # The failed collection is recorded, and a retry (with the adapter
        # behaving) still works: collection is read-only and repeatable.
        b2, _ = self.build(inv)
        self.assertEqual(b2["collection"]["state"], "collected")


# --- Spotlights static --------------------------------------------------------------

class SpotlightsResults(Mixin, SpotBase):
    def setUp(self):
        super().setUp()
        self.study = self.repo / "investigations" / "s1"
        self.study.mkdir(parents=True)

    def run_fixture(self, fixture, *, rc=0):
        prep = self.prepare()
        rec = self.record(prep)
        if fixture:
            self.place(rec, fixture)
        return self.invoke(prep, rc=rc), rec

    def estimates(self, rec):
        out = Path(rec["non_material"]["output_folder"])
        res = json.loads((out / "result.json").read_text())
        return CS.estimate_values(res["report"], None,
                                  json.loads((out / "run_manifest.json").read_text()))

    def test_candidates_found_is_other_and_estimates_never_become_claims(self):
        inv, rec = self.run_fixture("candidates-found")
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertEqual(b["execution"]["native_stop_reason"], "candidates_found")
        self.assertEqual(b["outcome"]["classification"], "other")
        self.assertIn("not measurements", b["outcome"]["explanation"])
        f = b["findings"]
        self.assertEqual(len(f["claims"]), 3)
        forbidden = self.estimates(rec)
        self.assertIn("high", forbidden)
        for c in f["claims"]:
            self.assertNotIn(str(c["value"]), forbidden)
        self.assertEqual([c["id"] for c in f["candidates"]][:3],
                         ["cand-toy_cache-0001", "cand-toy_cache-0002",
                          "cand-toy_cache-0003"])
        self.assertNotIn("estimated_impact", json.dumps(b))
        self.assertEqual(b["spend"]["completeness"], "partial")
        self.assertTrue(b["versions"]["adapter"].startswith("spotlights-static/"))

    def test_partial_is_labelled(self):
        inv, _ = self.run_fixture("partial-degraded")
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertTrue(b["outcome"]["partial"])
        self.assertTrue(b["findings"]["partial"])
        texts = " ".join(x["text"] for x in b["limitations"])
        self.assertIn("DEGRADED", texts)

    def test_no_opportunity_is_a_completed_execution(self):
        inv, _ = self.run_fixture("no-opportunity")
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertEqual(b["outcome"]["classification"], "other")
        self.assertIn("no_opportunity", b["outcome"]["explanation"])
        self.assertEqual(b["findings"]["claims"], [])

    def test_failed_run_has_no_findings(self):
        inv, _ = self.run_fixture("failed-unrecoverable", rc=1)
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "failed")
        self.assertNotIn("findings", b)
        self.assertEqual(b["collection"]["state"], "not_run")
        self.assertTrue(b["collection"]["reason"])
        self.assertEqual(b["outcome"]["classification"], "unavailable")

    def test_adapter_guard_failure_is_a_collection_failure(self):
        inv, rec = self.run_fixture("candidates-found")
        out = Path(rec["non_material"]["output_folder"])
        native = snapshot(out)

        def leaky(study, run_dir, **kw):
            return ({"claims_draft": [{"id": "cite-x", "value": "high"}], "notes": []},
                    Path(study) / "collection.json")
        with mock.patch.object(CS, "collect_run", leaky):
            b, _ = self.build(inv)
        self.assertEqual(b["collection"]["state"], "failed")
        self.assertIn("estimate", b["collection"]["reason"])
        self.assertNotIn("findings", b)
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertEqual(native, snapshot(out))

    def test_results_guard_catches_an_estimate_the_adapter_missed(self):
        inv, rec = self.run_fixture("candidates-found")
        real = self.adapter.collect

        def sneaky(*a, **kw):
            r = real(*a, **kw)
            r["claims_draft"] = r["claims_draft"] + [
                {"id": "cite-y", "metric": "m", "value": "medium", "condition": "c",
                 "evidence": "citations/x.txt"}]
            r["estimate_guard"] = {"checked": 4, "violations": []}
            return r
        with mock.patch.object(self.adapter, "collect", sneaky):
            b, _ = self.build(inv)
        self.assertEqual(b["collection"]["state"], "failed")
        self.assertIn("cite-y", b["collection"]["reason"])
        self.assertNotIn("findings", b)

    def test_estimate_guard_blocks_alternate_numeric_spellings(self):
        """The 'estimate never becomes a claim value' invariant holds for
        every spelling of the number: a claims_draft value '0.50' against a
        result.json carrying estimated_impact 0.5 fails collection through
        the normalizer (at main only the exact strings '0.5' were blocked,
        so the estimate flowed into an evidence-backed, verified claim)."""
        inv, rec = self.run_fixture("candidates-found")
        out = Path(rec["non_material"]["output_folder"])
        result = json.loads((out / "result.json").read_text())
        result["report"]["candidates"][0]["estimated_impact"] = 0.5
        (out / "result.json").write_text(json.dumps(result))
        real = self.adapter.collect

        def sneaky(*a, **kw):
            r = real(*a, **kw)
            r["claims_draft"] = r["claims_draft"] + [
                {"id": "cite-spelling", "metric": "m", "value": "0.50",
                 "condition": "c", "evidence": "citations/x.txt"}]
            r["estimate_guard"] = {"checked": 4, "violations": []}
            return r
        with mock.patch.object(self.adapter, "collect", sneaky):
            b, _ = self.build(inv)
        self.assertEqual(b["collection"]["state"], "failed")
        self.assertIn("estimate", b["collection"]["reason"])
        self.assertIn("cite-spelling", b["collection"]["reason"])
        self.assertNotIn("findings", b)
        # the same-value control: a claim value NOT equal to any spelling of
        # the estimate stays collected
        with mock.patch.object(self.adapter, "collect", real):
            b, _ = self.build(inv)
        self.assertEqual(b["collection"]["state"], "collected")

    def test_cli_collect_and_result_export(self):
        inv, _ = self.run_fixture("no-opportunity")
        env = {**os.environ, **self.env}
        base = [*tool_argv(RUNTIME), "--db", str(self.db)]
        r = subprocess.run(base + ["collect", inv], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["collection"]["state"], "collected")
        r = subprocess.run(base + ["result", inv, "--out", str(self.study)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        p = Path(out["exported_to"])
        self.assertEqual(p, self.study / "runtime" / "results" / f"{inv}.json")
        self.assertEqual(json.loads(p.read_text())["record"]["message"]["body"]
                         ["outcome"]["classification"], "other")
        r = subprocess.run(base + ["result", inv, "--explanation", "x"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(len(self.store.list_invocations()), 1)


# --- normalizer plug-in point (a later adapter, e.g. telemetry, D10) ------------------

class Normalizers(unittest.TestCase):
    def test_generic_fallback_and_adapter_hook(self):
        class Fake:
            capability = "spotlights-telemetry"
        n = RS.normalize(Fake(), {"state": "collected", "partial": True,
                                  "outcome": {"classification": "other",
                                              "reason": "snapshot"},
                                  "claims": [{"id": "C", "metric": "m", "value": 1,
                                              "condition": "c", "evidence": "e",
                                              "verified": True}]}, {})
        self.assertEqual((n.state, n.outcome, n.partial), ("collected", "other", True))
        self.assertEqual(tuple(n.claims[0]), CLAIM_KEYS)

        class Hooked(Fake):
            def normalize_collection(self, collected, record):
                return RS.Normalized("unavailable", "custom")
        self.assertEqual(RS.normalize(Hooked(), {}, {}).reason, "custom")
        n = RS.normalize(Fake(), {"state": "weird"}, {})
        self.assertEqual(n.state, "failed")
        self.assertTrue(n.reason)

    def test_shipped_normalizers_registered(self):
        self.assertEqual(set(RS.NORMALIZERS) & set(A.names()),
                         {"spotlights-static", "blis"})
        # Nous is gone (issue #209): no adapter and no normalizer.
        self.assertNotIn("nous", RS.NORMALIZERS)
        self.assertNotIn("nous", A.names())
        self.assertIsInstance(NativeState("completed"), NativeState)


class Registry(unittest.TestCase):
    """The adapter registry's refusals (these ran on the Nous adapter
    before issue #209's phase 10)."""

    def test_register_refuses_non_adapter(self):
        with self.assertRaises(TypeError) as cm:
            A.register("not an adapter")
        self.assertEqual(str(cm.exception), "not an Adapter")
        self.assertIsInstance(A.get("blis"), BlisAdapter)   # untouched

    def test_register_refuses_adapter_without_capability_or_version(self):
        class NoMeta(BlisAdapter):
            capability = ""
            version = ""
        with self.assertRaises(ValueError) as cm:
            A.register(NoMeta())
        self.assertEqual(str(cm.exception), "adapter needs capability and version")

    def test_register_refuses_duplicate_without_replace(self):
        class Stub(BlisAdapter):
            version = "stub-0"
        with self.assertRaises(A.AdapterError) as cm:
            A.register(Stub())
        self.assertIn("already registered", str(cm.exception))
        self.assertIs(type(A.get("blis")), BlisAdapter)   # the shipped one stays

    def test_unknown_capability_is_refused(self):
        with self.assertRaises(A.AdapterError) as cm:
            A.get("no-such-capability")
        self.assertIn("no adapter for capability", str(cm.exception))

    def test_nous_says_it_is_gone(self):
        # Old studies hold records of Nous runs: asking for its adapter says
        # the simulator is gone, not that the runtime is too old.
        with self.assertRaises(A.AdapterError) as cm:
            A.get("nous")
        self.assertIn("the Nous simulator is gone", str(cm.exception))
        self.assertIn("can still be read", str(cm.exception))


class GoneAdapterRuns(FakeRuns):
    """A stored run whose adapter is gone (as an old study's Nous runs are)
    still reads: status, collect and the result say why, and nothing raises.
    A run left in flight is never stuck: it ends once its engine has
    stopped, and cancel stops a live engine by its recorded process."""

    def gone(self):
        # Base.tearDown's restore (fake.use()) puts the registry back as it
        # was before the test, so there is nothing to re-register here: an
        # addCleanup(A.register, ...) would run AFTER that restore and leave
        # the fake registered for the rest of the session.
        cap = self.adapter.capability
        A.unregister(cap)
        p = mock.patch.dict(A.GONE, {cap: "the made-up simulator is gone"})
        p.start()
        self.addCleanup(p.stop)

    def test_a_collected_run_still_reads(self):
        inv, _ = self.run_native(completed_files())
        self.build(inv)
        self.gone()
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "completed")
        self.assertEqual(b["collection"]["state"], "failed")
        self.assertIn("the made-up simulator is gone", b["collection"]["reason"])

    def test_an_exited_run_ends_failed_and_says_why(self):
        from ascender.investigation.runtime import recovery as RC
        inv, _ = self.run_native(completed_files())
        self.gone()
        with NoLaunch(self):
            st = RC.status(self.store, inv, env=self.env)
        self.assertEqual(st["inv_id"], inv)
        self.assertEqual(st["state"], "failed")
        self.assertTrue(st["terminal"])
        self.assertIn("the made-up simulator is gone", st["native"]["reason"])
        self.assertEqual(self.store.get_invocation(inv)["state"], "failed")
        # The result reads too, and says why.
        b, _ = self.build(inv)
        self.assertEqual(b["execution"]["state"], "failed")

    def test_a_cancelled_run_ends_cancelled(self):
        from ascender.investigation.runtime import recovery as RC
        inv, _ = self.run_native(completed_files(), cancel=True)
        self.gone()
        with NoLaunch(self):
            st = RC.status(self.store, inv, env=self.env)
        self.assertEqual(st["state"], "cancelled")
        self.assertIn("the made-up simulator is gone", st["native"]["reason"])

    def test_cancel_stops_a_live_engine_by_its_recorded_process(self):
        from ascender.investigation.runtime import recovery as RC
        inv, _ = self.run_native(completed_files(), state=SV.RUNNING)
        self.gone()
        stop = mock.Mock(return_value={"mechanism": "process-groups",
                                       "requested": True, "groups": [],
                                       "signalled": [], "survivors": [],
                                       "error": None})
        with NoLaunch(self), \
                mock.patch.object(RC, "_engine_alive", return_value=True), \
                mock.patch.object(A.Adapter, "stop_process_tree", stop):
            out = RC.cancel(self.store, inv, reason="test", env=self.env)
        stop.assert_called_once()
        self.assertEqual(stop.call_args.args[0]["inv_id"], inv)
        self.assertEqual(out["cancel"]["mechanism"], "process-groups")
        self.assertTrue(out["cancel"]["requested"])
        self.assertIn("the made-up simulator is gone", out["cancel"]["note"])
        self.assertNotIn("error", {k for k, v in out["cancel"].items() if v})
        # Still running until the engine is seen gone; then it ends cancelled.
        self.assertEqual(out["lifecycle"], "cancel_requested")
        with NoLaunch(self):
            st = RC.status(self.store, inv, env=self.env)
        self.assertEqual(st["state"], "cancelled")


class GoneAdapterLeavesNoTrace(unittest.TestCase):
    """GoneAdapterRuns puts the adapter registry back as it found it, so a
    later test in the same process (an xdist worker, --lf, another order)
    sees the shipped adapters only."""

    def test_registry_is_as_before(self):
        before = A.names()
        for name in ("test_a_collected_run_still_reads",
                     "test_an_exited_run_ends_failed_and_says_why"):
            r = unittest.TestResult()
            GoneAdapterRuns(name).run(r)
            self.assertTrue(r.wasSuccessful(), r.errors + r.failures)
            self.assertEqual(A.names(), before)


if __name__ == "__main__":
    unittest.main()
