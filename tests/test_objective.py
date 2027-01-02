"""objective.yaml: the interview, the draft (Phase 2) and the owner's yes that
confirms it (bootstrap plan, design 4). Made-up clusters and workspaces."""
from __future__ import annotations

import re

import pytest
import yaml

import detect_fakes as fk
from ascender import cli, ledger, objective, owner_words, report, unattended
from detectors.core import scope


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    fk.write_cluster(w / "cluster.yaml", fk.MULTI)
    return w


def goals(pid):
    return {"priorities": ["latency", "reliability", "cost", "throughput"],
            "goals": [{"id": f"{pid}-e2e-under-10s", "what": "requests end to end under 10 s",
                       "metric": "e2e_latency_under_10s_fraction", "target": ">= 0.95",
                       "priority": 1}],
            "constraints": ["the model stays"], "changes_allowed": ["config"]}


def test_the_questions_cover_every_declared_pool(ws):
    text = objective.questions_text(ws)
    for pid in ("alpha", "beta", "gamma"):
        assert f"Pool {pid} " in text
    assert text.count("1. For this pool, which of these matter most") == 3


def test_a_full_answer_is_written_as_a_draft(ws):
    path = objective.draft(ws, {"pools": {p: goals(p) for p in ("alpha", "beta", "gamma")}},
                           now="2026-11-21T10:00:00Z")
    doc = yaml.safe_load(path.read_text())
    assert doc["status"] == "draft" and doc["source"] == "interview"
    assert set(doc["pools"]) == {"alpha", "beta", "gamma"}
    assert objective.validate(doc, scope.load_cluster(ws / "cluster.yaml")) == []


def test_a_missing_pool_or_an_unknown_one_is_refused(ws):
    with pytest.raises(objective.ObjectiveError, match="'gamma' has no goals"):
        objective.draft(ws, {"pools": {p: goals(p) for p in ("alpha", "beta")}})
    with pytest.raises(objective.ObjectiveError, match="'delta' is not declared"):
        objective.draft(ws, {"pools": {p: goals(p) for p in ("alpha", "beta", "gamma", "delta")}})
    assert not (ws / objective.FILE).exists()


@pytest.mark.parametrize("field,value,msg", [
    ("priorities", ["latency", "speed"], "priorities"),
    ("priorities", ["latency", "latency"], "priorities"),
    ("changes_allowed", ["anything"], "changes_allowed"),
    ("goals", [{"id": "X Y", "what": "", "target": "fast", "priority": 0}], "target"),
    # YAML reads `priority: yes` as True, and True is an int in Python.
    ("goals", [{"id": "e2e", "what": "end to end under 10 s", "target": "< 10 s",
                "metric": "e2e_latency_under_10s_fraction", "priority": True}],
     "priority must be a whole number"),
])
def test_bad_answers_say_what_is_wrong(ws, field, value, msg):
    a = {p: goals(p) for p in ("alpha", "beta", "gamma")}
    a["alpha"][field] = value
    with pytest.raises(objective.ObjectiveError, match=msg):
        objective.draft(ws, {"pools": a})


LATENCY = "vllm:e2e_request_latency_seconds (role decode) p95"
RATIO = "llm_d_epp_request_error_total / llm_d_epp_request_total"
TOKENS = "vllm:request_prompt_tokens (role decode) p95"


@pytest.mark.parametrize("metric,target,ok", [
    # The daily check drops a unit that can't be the metric's, so these
    # were judged as `< 500 s`, `< 200` and `< 500`: met, whatever the value.
    (LATENCY, "< 500 %", False),
    (RATIO, "< 200 ms", False),
    (RATIO, "< 2 s", False),
    (TOKENS, "< 500 ms", False),
    (TOKENS, "< 5 %", False),
    (LATENCY, "< 2 s", True),
    (LATENCY, "< 500 ms", True),
    (LATENCY, "< 2", True),
    (RATIO, "< 0.5 %", True),
    (RATIO, "< 0.005", True),
    (TOKENS, "< 500", True),
])
def test_a_target_unit_the_metric_cant_be_in_is_refused(ws, metric, target, ok):
    a = {p: goals(p) for p in ("alpha", "beta", "gamma")}
    a["alpha"]["goals"][0].update(metric=metric, target=target)
    if ok:
        objective.draft(ws, {"pools": a})
        return
    with pytest.raises(objective.ObjectiveError,
                       match=re.escape(f"target {target!r}: the unit")):
        objective.draft(ws, {"pools": a})


def test_the_starter_goals_units_fit_their_metrics():
    from ascender import goals as goalmod
    for g in objective.STARTER_GOALS + (objective.VLLM_TTFT_GOAL,):
        assert goalmod.unit_problem(g) is None, g["id"]


def test_a_confirmed_file_is_never_overwritten(ws):
    (ws / objective.FILE).write_text("status: confirmed\npools: {}\n")
    with pytest.raises(objective.ObjectiveError, match="confirmed"):
        objective.draft(ws, {"pools": {p: goals(p) for p in ("alpha", "beta", "gamma")}})
    assert (ws / objective.FILE).read_text() == "status: confirmed\npools: {}\n"


# --------------------------------------------------------------------------- #
# `ascender objective confirm`: the owner's yes (bootstrap plan, design 4)
# --------------------------------------------------------------------------- #

WHO = "Robin"
ALL = ("alpha", "beta", "gamma")


@pytest.fixture
def drafted(ws, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    objective.draft(ws, {"pools": {p: goals(p) for p in ALL}}, now="2026-11-21T10:00:00Z")
    return ws


def _events(ws):
    return [e for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] == objective.CONFIRMED]


def test_objective_draft_logs_the_files_hashes_and_the_library_call_logs_nothing(
        ws, tmp_path, capsys):
    """Issue #426: `ascender objective draft` writes one objective-drafted
    event with objective.yaml's sha256 before and after. The fast path
    calls draft() on its own folder, so the call alone logs nothing."""
    answers = tmp_path / "answers.yaml"
    answers.write_text(yaml.safe_dump({"pools": {p: goals(p) for p in ALL}}))
    rc = cli.main(["objective", "draft", "--workspace", str(ws), "--answers", str(answers)])
    assert rc == 0, capsys.readouterr().out
    [ev] = ledger.read(ledger.workspace_events(ws))
    assert ev["kind"] == objective.DRAFTED and objective.DRAFTED in report.EVENT_KINDS
    assert ev["who"] == "agent" and ev["source"] == "agent"
    assert ev["detail"]["pools"] == sorted(ALL)
    assert ev["detail"]["owner_files"] == [{
        "file": objective.FILE, "sha256_before": None,
        "sha256_after": objective._sha((ws / objective.FILE).read_bytes())}]
    other = tmp_path / "other"
    fk.write_cluster(other / "cluster.yaml", fk.MULTI)
    objective.draft(other, {"pools": {p: goals(p) for p in ALL}})
    assert not ledger.workspace_events(other).exists()


def _cli(capsys, ws, *more):
    rc = cli.main(["objective", "confirm", "--workspace", str(ws), *more])
    return rc, capsys.readouterr().out


def _code(out):
    m = re.search(r"short code: ([0-9a-f]{12})", out)
    assert m, out
    return m.group(1)


def _yes(capsys, ws, code, quote=None, who=WHO):
    return _cli(capsys, ws, "--digest", code, "--who", who,
                "--quote", quote if quote is not None else f"yes, {code}, these are my goals")


def test_confirm_reads_the_goals_back_then_confirms_on_the_yes(drafted, capsys):
    before = (drafted / objective.FILE).read_text()
    rc, out = _cli(capsys, drafted)
    assert rc == 0 and "passes the check" in out
    assert "pool alpha: most important first: latency, reliability, cost, throughput" in out
    assert "goal alpha-e2e-under-10s (1): requests end to end under 10 s" in out
    assert "must not change: the model stays" in out
    code = _code(out)
    # The preview wrote nothing.
    assert (drafted / objective.FILE).read_text() == before and _events(drafted) == []
    rc, out = _yes(capsys, drafted, code)
    assert rc == 0 and "is confirmed (event " in out, out
    after = (drafted / objective.FILE).read_text()
    # Only the status line changed: the comments and everything else stay.
    assert after == before.replace("\nstatus: draft\n", "\nstatus: confirmed\n")
    assert after.startswith("# Each pool's goals.")
    doc = yaml.safe_load(after)
    assert doc["status"] == "confirmed"
    assert objective.validate(doc, scope.load_cluster(drafted / "cluster.yaml")) == []
    [ev] = _events(drafted)
    assert ev["who"] == WHO and ev["source"] == "chat" and ev["pool_id"] == ledger.CLUSTER
    assert ev["detail"]["short_code"] == code and code in ev["detail"]["quote"]
    assert ev["detail"]["sha256"].startswith(code)
    assert ev["detail"]["pools"] == sorted(ALL)
    assert ev["detail"]["owner_files"] == [{                             # issue #426
        "file": objective.FILE, "sha256_before": objective._sha(before.encode()),
        "sha256_after": objective._sha(after.encode())}]
    assert objective.CONFIRMED in report.EVENT_KINDS
    assert cli.main(["objective", "check", "--workspace", str(drafted)]) == 0
    assert "is fine (confirmed)" in capsys.readouterr().out


def test_confirming_twice_does_nothing_the_second_time(drafted, capsys):
    code = _code(_cli(capsys, drafted)[1])
    assert _yes(capsys, drafted, code)[0] == 0
    text = (drafted / objective.FILE).read_bytes()
    rc, out = _yes(capsys, drafted, code)
    assert rc == 0 and "already confirmed; nothing to do" in out
    rc, out = _cli(capsys, drafted)
    assert rc == 0 and "already confirmed; nothing to do" in out
    assert (drafted / objective.FILE).read_bytes() == text and len(_events(drafted)) == 1


def test_confirm_is_refused_when_the_check_fails(drafted, capsys):
    p = drafted / objective.FILE
    doc = yaml.safe_load(p.read_text())
    del doc["pools"]["gamma"]
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    before = p.read_bytes()
    rc, out = _cli(capsys, drafted)
    assert rc == 1 and "STOPPED" in out and "does not pass" in out
    assert "'gamma' has no goals yet" in out and "short code" not in out
    code = objective._sha(before)[:objective.CODE_LEN]
    rc, out = _yes(capsys, drafted, code)
    assert rc == 1 and "does not pass" in out
    assert p.read_bytes() == before and _events(drafted) == []


def test_confirm_is_refused_with_no_file_or_a_broken_one(ws, capsys, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    rc, out = _cli(capsys, ws)
    assert rc == 1 and "is not there yet" in out
    (ws / objective.FILE).write_text('status: "draft\n')
    rc, out = _yes(capsys, ws, "0" * 12)
    assert rc == 1 and "is not valid YAML (line " in out and len(out.splitlines()) == 1


def test_confirm_is_refused_unattended(drafted, capsys, monkeypatch):
    code = _code(_cli(capsys, drafted)[1])
    before = (drafted / objective.FILE).read_bytes()
    with pytest.raises(unattended.Refused):
        objective.confirm(drafted, digest=code, who=WHO, quote=f"yes {code}",
                          environ={unattended.ENV: "1"})
    monkeypatch.setenv(unattended.ENV, "1")
    rc, out = _yes(capsys, drafted, code)
    assert rc == 2 and out.startswith("REFUSED")
    assert (drafted / objective.FILE).read_bytes() == before and _events(drafted) == []


def test_a_plain_yes_confirms_and_the_event_says_so(drafted, capsys):
    """Issue #418: --digest names the goals; the owner's words need not hold it."""
    code = _code(_cli(capsys, drafted)[1])
    rc, out = _yes(capsys, drafted, code, quote="yes, these are my goals")
    assert rc == 0 and "is confirmed" in out and owner_words.WARNING in out
    [ev] = _events(drafted)
    assert ev["detail"]["reply_has_code"] is False


@pytest.mark.parametrize("change", ["wrong-code", "short-code", "no-words", "agent",
                                    "no-who"])
def test_a_yes_without_the_right_code_or_a_person_is_refused(drafted, capsys, change):
    code = _code(_cli(capsys, drafted)[1])
    before = (drafted / objective.FILE).read_bytes()
    if change == "wrong-code":
        rc, out = _yes(capsys, drafted, "0" * 12 if code != "0" * 12 else "1" * 12)
        assert rc == 1 and f"short code is {code}" in out
    elif change == "short-code":
        rc, out = _yes(capsys, drafted, code[:6], quote=f"yes {code[:6]}")
        assert rc == 1 and f"short code is {code}" in out
    elif change == "no-words":
        rc, out = _yes(capsys, drafted, code, quote=" ")
        assert rc == 1 and "the owner's own words" in out
    elif change == "agent":
        rc, out = _yes(capsys, drafted, code, who="agent")
        assert rc == 1 and "not a person" in out
    else:
        rc, out = _cli(capsys, drafted, "--digest", code, "--quote", f"yes {code}")
        assert rc == 2 and "--who" in out
    assert (drafted / objective.FILE).read_bytes() == before and _events(drafted) == []


def test_a_code_from_before_an_edit_is_refused(drafted, capsys):
    code = _code(_cli(capsys, drafted)[1])
    p = drafted / objective.FILE
    p.write_text(p.read_text().replace("the model stays", "the model and GPUs stay"))
    rc, out = _yes(capsys, drafted, code)
    assert rc == 1 and "the answer names" in out
    assert yaml.safe_load(p.read_text())["status"] == "draft" and _events(drafted) == []


def test_a_hand_written_file_keeps_its_comments(drafted, capsys):
    p = drafted / objective.FILE
    doc = yaml.safe_load(p.read_text())
    body = yaml.safe_dump({k: v for k, v in doc.items() if k != "status"}, sort_keys=False)
    text = "# the owner's own note\nstatus: 'draft'   # until I say yes\n" + body
    p.write_text(text)
    code = _code(_cli(capsys, drafted)[1])
    assert _yes(capsys, drafted, code)[0] == 0
    assert p.read_text() == text.replace("status: 'draft'", "status: confirmed")


def test_a_file_with_comments_and_no_status_line_of_its_own_stops(drafted, capsys):
    p = drafted / objective.FILE
    doc = yaml.safe_load(p.read_text())
    text = "# the owner's note\n" + yaml.safe_dump(doc, default_flow_style=True, width=10**6)
    p.write_text(text)
    rc, out = _cli(capsys, drafted)
    assert rc == 1 and "status line could not be found" in out
    assert p.read_text() == text and _events(drafted) == []
    # With no comment at all, the file is written out again instead.
    p.write_text(yaml.safe_dump(doc, default_flow_style=True, width=10**6))
    code = _code(_cli(capsys, drafted)[1])
    assert _yes(capsys, drafted, code)[0] == 0
    assert yaml.safe_load(p.read_text()) == dict(doc, status="confirmed")


def test_draft_still_refuses_a_file_confirm_confirmed(drafted, capsys):
    code = _code(_cli(capsys, drafted)[1])
    assert _yes(capsys, drafted, code)[0] == 0
    with pytest.raises(objective.ObjectiveError, match="confirmed"):
        objective.draft(drafted, {"pools": {p: goals(p) for p in ALL}})


def test_the_read_back_shows_everything_the_code_covers(drafted, capsys):
    """The short code covers the whole file, so the read-back holds every
    value: the pool's SLO defaults and notes, each goal's own settings,
    tiers and side, and any key the read-back does not know by name."""
    p = drafted / objective.FILE
    doc = yaml.safe_load(p.read_text())
    a = doc["pools"]["alpha"]
    a["notes"] = "batch at night"
    a["slo"] = {"window": "1h", "budget_days": 7}
    a["goals"][0].update(window="5m", budget_days=30, min_requests=50)
    a["goals"].append({"id": "alpha-prefill", "what": "prefill p95 under 5 s",
                       "metric": "llm_d_epp_request_duration_seconds p95", "side": "prefill",
                       "target": "< 5 s", "tiers": {"40": "< 4 s", "0": "< 9 s"},
                       "priority": 2})
    a["extra_key"] = "kept"
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    rc, out = _cli(capsys, drafted)
    assert rc == 0 and "passes the check" in out, out
    assert "for every goal unless it says its own: window 1h; error budget over 7 days" in out
    assert ("goal alpha-e2e-under-10s (1): requests end to end under 10 s "
            "(e2e_latency_under_10s_fraction >= 0.95); window 5m; error budget over 30 days; "
            "at least 50 requests a window") in out
    assert "read on the prefill side; per tier: 0 < 9 s, 40 < 4 s" in out
    assert "notes: batch at night" in out and "also: extra_key: kept" in out
    code = _code(out)
    assert _yes(capsys, drafted, code)[0] == 0
    [ev] = _events(drafted)
    assert any("per tier: 0 < 9 s, 40 < 4 s" in line for line in ev["detail"]["lines"])


def test_a_value_of_the_wrong_kind_stops_on_one_line(drafted, capsys):
    p = drafted / objective.FILE
    p.write_text(p.read_text().replace("  alpha:\n    priorities:\n",
                                       "  alpha:\n    priorities: 5\n    was:\n"))
    assert yaml.safe_load(p.read_text())["pools"]["alpha"]["priorities"] == 5
    before = p.read_bytes()
    rc, out = _cli(capsys, drafted)
    assert rc == 1 and "STOPPED" in out and "alpha.priorities must order" in out
    assert cli.main(["objective", "check", "--workspace", str(drafted)]) == 1
    assert "alpha.priorities must order" in capsys.readouterr().out
    p.write_text(p.read_text().replace("priorities: 5", "priorities: [latency, 1]"))
    rc, out = _cli(capsys, drafted)
    assert rc == 1 and "alpha.priorities must order" in out
    doc = yaml.safe_load(before)
    doc["pools"]["beta"]["goals"] = 7
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    rc, out = _cli(capsys, drafted)
    assert rc == 1 and "beta.goals must be a list" in out
    assert _events(drafted) == []


def test_a_confirmed_file_that_fails_the_check_is_the_owners_to_fix(drafted, capsys):
    code = _code(_cli(capsys, drafted)[1])
    assert _yes(capsys, drafted, code)[0] == 0
    p = drafted / objective.FILE
    doc = yaml.safe_load(p.read_text())
    del doc["pools"]["gamma"]
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    before = p.read_bytes()
    rc, out = _cli(capsys, drafted)
    assert rc == 1 and "is confirmed, but `ascender objective check` finds problems" in out
    assert "The owner fixes them by hand" in out and "cannot be confirmed yet" not in out
    assert "'gamma' has no goals yet" in out
    assert p.read_bytes() == before and len(_events(drafted)) == 1


# --------------------------------------------------------------------------- #
# A friendlier interview (2026-12-08 brief): a partial ranking, no question
# on changes, and a starter goal set for an owner who asks for one
# --------------------------------------------------------------------------- #


def test_the_interview_does_not_ask_which_changes_and_says_the_default(ws):
    text = objective.questions_text(ws)
    assert [k for k, _q in objective.QUESTIONS].count("changes_allowed") == 0
    assert len(objective.QUESTIONS) == 6 and "  7. " not in text
    assert "changes_allowed: [config, code]" in text and "Which changes may" not in text
    # Question 1 states the order the rest go in.
    assert "The rest go after them in this order: latency, throughput, cost, reliability." \
        in text


def test_the_interview_offers_waste_only_when_cost_matters_and_no_unmeasurable_example(ws):
    """Issue #491: the cost question names no goal Ascender can't measure,
    and the interview says when to suggest waste and how to write the key."""
    text = objective.questions_text(ws)
    assert "GPU use above 60%" not in text and "cost per million" not in text
    assert len(objective.QUESTIONS) == 6
    assert text.count("Waste: suggest it for a pool when the owner ranks cost first or "
                      "second, or names GPU spend.") == 1
    for words in ('waste: {state: "on"}', "servers: may-change", "keep_spare: 0",
                  'waste: {state: "off", by: <their name>, at: <the day>}'):
        assert words in text


def test_a_waste_answer_from_the_interview_is_drafted_with_its_defaults(ws):
    """The key the interview tells the agent to write drafts as on, in
    quotes, with both defaults written and said."""
    answers = {"pools": {p: goals(p) for p in ("alpha", "beta", "gamma")}}
    answers["pools"]["alpha"]["waste"] = {"state": "on"}
    said: list = []
    objective.draft(ws, answers, said=said)
    text = (ws / objective.FILE).read_text()
    doc = yaml.safe_load(text)
    assert doc["pools"]["alpha"]["waste"] == {"state": "on", "servers": "may-change",
                                              "keep_spare": 0}
    assert "state: 'on'" in text or 'state: "on"' in text
    assert "beta" in doc["pools"] and "waste" not in doc["pools"]["beta"]
    assert any("pool alpha" in x and "servers may-change" in x for x in said)


@pytest.mark.parametrize("named,full", [
    (["cost"], ["cost", "latency", "throughput", "reliability"]),
    (["reliability", "latency"], ["reliability", "latency", "throughput", "cost"]),
    ([], ["latency", "throughput", "cost", "reliability"]),
    (None, ["latency", "throughput", "cost", "reliability"]),
    (["cost", "reliability", "throughput", "latency"],
     ["cost", "reliability", "throughput", "latency"]),
])
def test_a_partial_ranking_is_filled_in_the_stated_order(ws, named, full):
    a = {p: goals(p) for p in ALL}
    for p in ALL:
        if named is None:
            del a[p]["priorities"]
        else:
            a[p]["priorities"] = named
    said: list[str] = []
    objective.draft(ws, {"pools": a}, said=said)
    doc = objective.load(ws)
    assert all(doc["pools"][p]["priorities"] == full for p in ALL)
    assert objective.checked(doc, scope.load_cluster(ws / "cluster.yaml")) == []
    if named is not None and len(named) == 4:
        assert said == []                               # nothing to fill
    else:
        assert len(said) == 3 and all("Full order: " + ", ".join(full) in x for x in said)
    # The read-back gives the full order, for the owner's yes.
    lines = objective.confirm_preview(ws)["lines"]
    assert f"pool alpha: most important first: {', '.join(full)};" in lines[0]


def test_changes_allowed_left_out_is_config_and_code_and_a_given_one_is_kept(ws, capsys):
    a = {p: goals(p) for p in ALL}
    del a["alpha"]["changes_allowed"]
    a["beta"]["changes_allowed"] = []
    path = ws / "answers.yaml"
    path.write_text(yaml.safe_dump({"pools": a}))
    assert cli.main(["objective", "draft", "--workspace", str(ws), "--answers", str(path)]) == 0
    out = capsys.readouterr().out
    doc = objective.load(ws)
    assert doc["pools"]["alpha"]["changes_allowed"] == ["config", "code"]
    assert doc["pools"]["beta"]["changes_allowed"] == []
    assert doc["pools"]["gamma"]["changes_allowed"] == ["config"]
    assert "pool alpha: filled in changes_allowed: config, code (not asked)" in out
    assert "pool beta" not in out


def test_the_starter_goals_are_printed_for_every_pool_and_pass_the_check(ws):
    from ascender import goals as goal_check
    text = objective.questions_text(ws)
    for g in objective.STARTER_GOALS:
        assert text.count(f'"metric": "{g["metric"]}"') == 3, g["metric"]
        m, why = goal_check.parse_measure(g)
        assert m is not None, why
    assert "only if the owner asks for them or has no view" in text
    assert "starting point" in text
    cluster = scope.load_cluster(ws / "cluster.yaml")
    a = {p: {"goals": [dict(g) for g in objective.STARTER_GOALS]} for p in ALL}
    objective.draft(ws, {"pools": a})
    assert objective.checked(objective.load(ws), cluster) == []
    # The targets are the questions' own examples.
    assert [g["target"] for g in objective.STARTER_GOALS] == ["< 2 s", "< 50 ms", "< 0.5 %"]


def _stored_epp_series(ws, day, metric, namespace):
    import gzip
    import json
    d = ws / "snapshots" / day / "series" / metric
    d.mkdir(parents=True, exist_ok=True)
    body = {"data": {"result": [{"metric": {"namespace": namespace, "le": "1"},
                                 "values": [[1.0, "1"]]}]}}
    (d / "0000.json.gz").write_bytes(gzip.compress(json.dumps(body).encode()))


def test_with_no_stored_day_the_starter_names_vllms_ttft_as_the_fallback(ws):
    text = objective.questions_text(ws)
    assert "not known whether the router sends llm_d_epp_request_ttft_seconds" in text
    assert objective.VLLM_TTFT_GOAL["metric"] in text and "can't be split" in text


def test_a_router_that_does_not_send_ttft_gets_vllms_ttft_goal(ws, monkeypatch):
    from ascender.recorder import daily
    complete = {"2026-12-07"}
    monkeypatch.setattr(daily, "day_complete",
                        lambda w, day, pools=None: day.isoformat() in complete)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    alpha = cluster.pool("alpha")
    others = sorted({p.namespace for p in cluster.pools} - {alpha.namespace})
    # A stored day: some other namespace has the EPP's TTFT, alpha's has none.
    _stored_epp_series(ws, "2026-12-07", "llm_d_epp_request_total", alpha.namespace)
    if others:
        _stored_epp_series(ws, "2026-12-07", "llm_d_epp_request_ttft_seconds_bucket",
                           others[0])
    got, said = objective.starter_goals(ws, alpha)
    assert got[0] == objective.VLLM_TTFT_GOAL and got[1:] == list(objective.STARTER_GOALS[1:])
    assert said and "can't be split by priority band" in said[0]
    # Once the router sends it, the EPP's TTFT, which is judged per band.
    _stored_epp_series(ws, "2026-12-07", "llm_d_epp_request_ttft_seconds_bucket",
                       alpha.namespace)
    got, said = objective.starter_goals(ws, alpha)
    assert got == list(objective.STARTER_GOALS) and said == []


@pytest.mark.parametrize("value", [5, [1, 2], [None], [["latency"]]])
def test_priorities_of_the_wrong_kind_stop_on_the_check_not_a_traceback(ws, value):
    a = {p: goals(p) for p in ALL}
    for p in ALL:
        del a[p]["changes_allowed"]                 # so fill has something to fill
    a["alpha"]["priorities"] = value
    with pytest.raises(objective.ObjectiveError, match="alpha.priorities must order") as exc:
        objective.draft(ws, {"pools": a})
    assert "name only the ones that matter" in str(exc.value)


def test_one_priority_as_a_word_in_any_case_is_taken(ws):
    a = {p: goals(p) for p in ALL}
    a["alpha"]["priorities"] = "Cost"
    objective.draft(ws, {"pools": a})
    assert objective.load(ws)["pools"]["alpha"]["priorities"] == ["cost", "latency",
                                                                  "throughput", "reliability"]


def test_the_router_check_reads_complete_days_only_and_needs_traffic(ws, monkeypatch):
    from ascender.recorder import daily
    complete = {"2026-12-06"}
    monkeypatch.setattr(daily, "day_complete",
                        lambda w, day, pools=None: day.isoformat() in complete)
    alpha = scope.load_cluster(ws / "cluster.yaml").pool("alpha")
    # The newest day is not complete: an older complete day with the TTFT counts.
    _stored_epp_series(ws, "2026-12-06", "llm_d_epp_request_ttft_seconds_bucket",
                       alpha.namespace)
    _stored_epp_series(ws, "2026-12-07", "llm_d_epp_request_total", alpha.namespace)
    assert objective.epp_ttft_seen(ws, alpha) is True
    # A complete day with no request through the EPP says nothing either way.
    complete.clear()
    complete.add("2026-12-05")
    _stored_epp_series(ws, "2026-12-05", "vllm_num_requests_running", alpha.namespace)
    assert objective.epp_ttft_seen(ws, alpha) is None
