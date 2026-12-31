"""`ascender bootstrap files draft | approve`: setup step D's three small
files (bootstrap plan, design 2). The draft goes 14 finished days back by
default, never before the oldest day a made-up probe.json says Prometheus
fully holds; repos.yaml comes from git folders the owner names; collect.yaml
withholds every value unless names are given, and refuses secret names. The
owner's yes with the short code writes only the files not there yet.

Made-up workspaces in temp folders. Nothing is sent; the one program
started is git, on clones made here. "Today" is a fixed made-up day.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

import phase8_fakes as f8
from ascender import cli, ledger, report, unattended
from ascender.bootstrap import files, status
from test_bootstrap_status import fake_repo

WHO = "Robin"
BY = "the agent"
TODAY = date(2026, 3, 15)


def _probe(ws: Path, oldest: str, taken: str = "2026-03-15", held: bool = True) -> None:
    p = ws / "snapshots" / "_probe" / taken / "probe.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"captured_at": f"{taken}T08:00:00Z",
                             "held_from": f"{oldest}T00:00:00Z" if held else None,
                             "oldest_day_fully_held": oldest if held else None}))


def _clone(tmp_path: Path, name: str) -> Path:
    c = tmp_path / "clones" / name
    c.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(c)], check=True)
    return c


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(yaml.safe_dump(f8.CLUSTER, sort_keys=False))
    _probe(w, "2026-02-01")
    return w


@pytest.fixture
def clones(tmp_path):
    return {"vllm": _clone(tmp_path, "vllm"), "llm-d-router": _clone(tmp_path, "router")}


def _args(clones):
    out = []
    for name, path in clones.items():
        out.append(f"{name}={path}")
    return out


def _draft(ws, given, **kw):
    kw.setdefault("clones", _args(given))
    kw.setdefault("today", TODAY)
    return files.draft(ws, by=BY, **kw)


def _yes(ws, res, **kw):
    kw.setdefault("digest", res["code"])
    kw.setdefault("who", WHO)
    kw.setdefault("quote", f"yes, {res['code']}")
    kw.setdefault("today", TODAY)
    kw.setdefault("environ", {})
    return files.approve(ws, **kw)


def _events(ws):
    return [e for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] == files.WRITTEN]


# --------------------------------------------------------------------------- #
# recording.yaml: the start day
# --------------------------------------------------------------------------- #


def test_the_start_is_14_finished_days_back_by_default(ws, clones):
    from ascender.recorder import daily, record, summed
    res = _draft(ws, clones)
    assert res["files"] == list(files.FILES)
    text = res["texts"]["recording.yaml"]
    for key in files.RECORDING_KEYS:
        assert f"{key}: 2026-03-01\n" in text
    assert any("reads 14 day(s), 2026-03-01 to 2026-03-14" in x for x in res["lines"])
    _yes(ws, res)
    # The daily run's own readers, on the written file.
    assert daily.recording_start(ws) == date(2026, 3, 1)
    assert record.epp_info_from(ws) == date(2026, 3, 1)
    assert record.endpoint_lists_from(ws) == date(2026, 3, 1)
    assert summed.summed_from(ws) == summed.flow_control_from(ws) == date(2026, 3, 1)
    due = daily.days_due(ws, today=TODAY)
    assert len(due) == 14 and due[0] == date(2026, 3, 1) and due[-1] == date(2026, 3, 14)


def test_a_bad_endpoint_lists_from_does_not_load():
    """Issue 177 step 1: the endpoint-list key is read like the others."""
    files.check_loads({"recording.yaml": "start: 2026-03-01\nendpoint_lists_from: 2026-03-01\n"})
    with pytest.raises(files.FilesError, match="does not load"):
        files.check_loads({"recording.yaml": "start: 2026-03-01\nendpoint_lists_from: soon\n"})


def test_days_changes_how_far_back(ws, clones):
    res = _draft(ws, clones, days=3)
    assert "start: 2026-03-12\n" in res["texts"]["recording.yaml"]
    assert any("reads 3 day(s), 2026-03-12 to 2026-03-14" in x for x in res["lines"])
    with pytest.raises(files.FilesError, match="1 or more"):
        _draft(ws, clones, days=0)


def test_the_start_is_capped_at_the_oldest_day_the_probe_holds(ws, clones):
    _probe(ws, "2026-03-10")
    res = _draft(ws, clones)
    assert "start: 2026-03-10\n" in res["texts"]["recording.yaml"]
    assert any("reads 5 day(s), 2026-03-10 to 2026-03-14" in x for x in res["lines"])
    assert any("fully holds only from 2026-03-10, so the start is 2026-03-10" in n
               for n in res["notes"])
    meta = json.loads((files.folder(ws) / files.META).read_text())
    assert meta["recording"]["capped"] is True and meta["recording"]["days"] == 5
    # Each of the 5 days looks back 7 days, past what is held.
    assert meta["recording"]["partial_7d"] == [f"2026-03-{d}" for d in range(10, 15)]
    assert any("5 day(s), 2026-03-10 to 2026-03-14" in n and "partial" in n
               for n in res["notes"])


def test_only_the_days_whose_look_back_passes_the_oldest_day_are_partial(ws, clones):
    _probe(ws, "2026-03-03")
    res = _draft(ws, clones)                     # starts 2026-03-03, 12 days
    meta = json.loads((files.folder(ws) / files.META).read_text())
    # 2026-03-09's look back starts 2026-03-02 23:59:59, before the oldest
    # day; 2026-03-10's starts 2026-03-03 23:59:59, inside it.
    assert meta["recording"]["partial_7d"] == [f"2026-03-0{d}" for d in range(3, 10)]
    _probe(ws, "2026-02-01")
    res = _draft(ws, clones)
    assert not any("partial" in n for n in res["notes"])


def test_a_probe_that_cannot_be_read_stops_the_draft(ws, clones):
    (ws / "snapshots" / "_probe" / "2026-03-15" / "probe.json").write_text("{not json")
    with pytest.raises(files.FilesError, match="can't be read"):
        _draft(ws, clones)


def test_an_older_probe_moves_the_oldest_day_on(ws, clones):
    (ws / "snapshots" / "_probe" / "2026-03-15" / "probe.json").unlink()
    _probe(ws, "2026-03-05", taken="2026-03-12")
    res = _draft(ws, clones)
    # Taken 3 days ago: the oldest day held now is 2026-03-08.
    assert "start: 2026-03-08\n" in res["texts"]["recording.yaml"]
    assert any("3 day(s) ago" in n and "ascender record probe" in n for n in res["notes"])


def test_start_gives_the_day_and_is_never_before_the_oldest_held(ws, clones):
    res = _draft(ws, clones, start="2026-03-05")
    assert "start: 2026-03-05\n" in res["texts"]["recording.yaml"]
    assert any("reads 10 day(s)" in x for x in res["lines"])
    _probe(ws, "2026-03-07")
    res = _draft(ws, clones, start="2026-03-01")
    assert "start: 2026-03-07\n" in res["texts"]["recording.yaml"]
    assert any("the day asked, 2026-03-01" in n for n in res["notes"])
    with pytest.raises(files.FilesError, match="not a finished day"):
        _draft(ws, clones, start="2026-03-15")
    with pytest.raises(files.FilesError, match="not both"):
        _draft(ws, clones, start="2026-03-05", days=3)
    with pytest.raises(files.FilesError, match="not a day"):
        _draft(ws, clones, start="soon")


def test_no_probe_with_data_drafts_nothing(ws, clones):
    _probe(ws, "2026-02-01", held=False)
    (ws / "snapshots" / "_probe" / "2026-03-15" / "probe.json").unlink()
    _probe(ws, "", taken="2026-03-14", held=False)
    with pytest.raises(files.FilesError, match="no probe has found data"):
        _draft(ws, clones)
    assert not files.folder(ws).exists()


# --------------------------------------------------------------------------- #
# repos.yaml and collect.yaml
# --------------------------------------------------------------------------- #


def test_repos_come_from_git_folders_with_the_components_ascender_looks_up(ws, clones,
                                                                          tmp_path):
    from ascender.cases import versions
    res = _draft(ws, clones)
    _yes(ws, res)
    repos = {r["name"]: r for r in versions.load_repos(ws)}
    assert repos["vllm"]["clone"] == str(clones["vllm"].resolve())
    assert repos["vllm"]["components"] == list(files.VLLM_COMPONENTS)
    assert repos["llm-d-router"]["components"] == ["epp"]
    for comp in ("vllm", "prefill", "decode", "decode+prefill"):
        assert versions.repo_for(ws, comp)["name"] == "vllm"
    assert versions.repo_for(ws, "epp")["name"] == "llm-d-router"


def test_a_repo_path_that_is_not_a_git_folder_is_refused(ws, clones, tmp_path):
    plain = tmp_path / "not-a-clone"
    plain.mkdir()
    with pytest.raises(files.FilesError, match="is not a git folder"):
        _draft(ws, clones, clones=[f"vllm={plain}"])
    with pytest.raises(files.FilesError, match="at least one clone"):
        _draft(ws, clones, clones=[])
    with pytest.raises(files.FilesError, match="NAME=PATH"):
        _draft(ws, clones, clones=["vllm"])


def test_an_unknown_repo_name_needs_its_components(ws, clones, tmp_path):
    other = _clone(tmp_path, "other")
    with pytest.raises(files.FilesError, match="--components engine=A,B"):
        _draft(ws, clones, clones=[f"engine={other}"])
    res = _draft(ws, clones, clones=[f"engine={other}"], components=["engine=epp,gpu"])
    assert "components: [epp, gpu]" in res["texts"]["repos.yaml"]
    with pytest.raises(files.FilesError, match="one repo holds each component"):
        _draft(ws, clones, clones=[f"engine={other}", f"llm-d-router={clones['llm-d-router']}"],
               components=["engine=epp"])
    with pytest.raises(files.FilesError, match="names no --clone"):
        _draft(ws, clones, components=["nobody=epp"])


def test_collect_withholds_every_value_by_default(ws, clones):
    from ascender.collect import redact
    res = _draft(ws, clones)
    assert "env_values: []\n" in res["texts"]["collect.yaml"]
    _yes(ws, res)
    assert redact.load_reviewed(ws) == frozenset()


def test_env_names_are_kept_and_secret_names_refused(ws, clones):
    from ascender.collect import redact
    res = _draft(ws, clones, envs=["VLLM_LOGGING_LEVEL", "MADE_UP_TUNING"])
    _yes(ws, res)
    assert redact.load_reviewed(ws) == {"VLLM_LOGGING_LEVEL", "MADE_UP_TUNING"}
    for bad in ("HF_TOKEN", "MADE_UP_API_KEY", "DB_PASSWORD"):
        with pytest.raises(files.FilesError, match="look like secrets"):
            files.env_names(["VLLM_LOGGING_LEVEL", bad])
    with pytest.raises(files.FilesError, match="not an env name"):
        files.env_names(["not a name"])


# --------------------------------------------------------------------------- #
# The owner's yes
# --------------------------------------------------------------------------- #


def test_approve_writes_the_files_and_an_event_with_who_and_their_words(ws, clones):
    res = _draft(ws, clones)
    out = _yes(ws, res, quote=f"Yes, write them ({res['code']})")
    assert out["state"] == "written"
    assert out["written"] == list(files.FILES)
    for n in files.FILES:
        assert (ws / n).read_text() == res["texts"][n]
    [ev] = _events(ws)
    assert ev["who"] == WHO and ev["source"] == "chat" and ev["cluster_id"] == "madeup"
    assert ev["detail"]["quote"] == f"Yes, write them ({res['code']})"
    assert ev["detail"]["short_code"] == res["code"]
    assert files.WRITTEN in report.EVENT_KINDS
    # Twice: nothing more.
    assert _yes(ws, res)["state"] == "already"
    assert len(_events(ws)) == 1


def test_a_file_that_is_there_is_never_drafted_or_overwritten(ws, clones):
    (ws / "collect.yaml").write_text("env_values: [MADE_UP_KEPT]\n")
    with pytest.raises(files.FilesError, match="--env is not used"):
        _draft(ws, clones, envs=["OTHER"])
    res = _draft(ws, clones)
    assert res["files"] == ["recording.yaml", "repos.yaml", files.SHAPE, files.WATCH_ONLY]
    assert any("collect.yaml is there already" in n and "by hand" in n for n in res["notes"])
    # A file made after the draft is left alone too.
    (ws / "repos.yaml").write_text("repos: []\n")
    out = _yes(ws, res)
    assert out["written"] == ["recording.yaml", files.SHAPE, files.WATCH_ONLY]
    assert out["left"] == ["repos.yaml"]
    assert (ws / "repos.yaml").read_text() == "repos: []\n"
    assert (ws / "collect.yaml").read_text() == "env_values: [MADE_UP_KEPT]\n"
    assert _events(ws)[0]["detail"]["left_alone"] == ["repos.yaml"]
    # Once the owner takes theirs away, the same yes writes the drafted one,
    # and that is a second event.
    (ws / "repos.yaml").unlink()
    out = _yes(ws, res)
    assert out["written"] == ["repos.yaml"]
    assert [e["detail"]["written"] for e in _events(ws)] == [
        ["recording.yaml", files.SHAPE, files.WATCH_ONLY], ["repos.yaml"]]


def test_every_file_there_already_drafts_nothing(ws, clones):
    # The step's own three are enough: a workspace set up before is asked
    # about the checks in the inbox, not here.
    for n in files.NEEDED:
        (ws / n).write_text("# by hand\n")
    with pytest.raises(files.FilesError, match="nothing to draft"):
        _draft(ws, clones, clones=[])


def test_a_wrong_code_or_no_words_are_refused(ws, clones):
    res = _draft(ws, clones)
    with pytest.raises(files.FilesError, match="short code is"):
        _yes(ws, res, digest="0" * 12)
    with pytest.raises(files.FilesError, match="short code is"):
        _yes(ws, res, digest=res["code"][:6])
    with pytest.raises(files.FilesError, match="the owner's own words"):
        _yes(ws, res, quote="  ")
    with pytest.raises(files.FilesError, match="not a person"):
        _yes(ws, res, who="agent")
    assert not any((ws / n).exists() for n in files.FILES)
    assert _events(ws) == []


def test_a_plain_yes_without_the_code_writes_and_says_so(ws, clones, capsys):
    """Issue #418: --digest names the version; the owner's words need not
    hold the code. The event says which kind of yes it was."""
    res = _draft(ws, clones)
    assert _yes(ws, res, quote="yes, write them")["state"] == "written"
    [ev] = _events(ws)
    assert ev["detail"]["reply_has_code"] is False
    assert ev["detail"]["quote"] == "yes, write them"


def test_a_reply_with_the_code_still_writes(ws, clones):
    res = _draft(ws, clones)
    _yes(ws, res)
    [ev] = _events(ws)
    assert ev["detail"]["reply_has_code"] is True


def test_unattended_is_refused(ws, clones):
    res = _draft(ws, clones)
    with pytest.raises(unattended.Refused):
        _yes(ws, res, environ={unattended.ENV: "1"})
    assert not any((ws / n).exists() for n in files.FILES)


def test_a_changed_draft_is_refused(ws, clones):
    res = _draft(ws, clones)
    p = files.folder(ws) / "collect.yaml"
    p.write_text(p.read_text() + "  - HF_TOKEN\n")
    with pytest.raises(files.FilesError, match="not the file that was drafted"):
        _yes(ws, res)
    assert not any((ws / n).exists() for n in files.FILES)


def test_a_start_prometheus_no_longer_holds_is_refused(ws, clones):
    res = _draft(ws, clones)                     # starts 2026-03-01
    _probe(ws, "2026-03-04", taken="2026-03-16")
    with pytest.raises(files.FilesError, match="now fully holds only from 2026-03-04"):
        _yes(ws, res, today=date(2026, 3, 16))


# --------------------------------------------------------------------------- #
# The command, and bootstrap status
# --------------------------------------------------------------------------- #


def test_the_command_drafts_then_writes_on_the_code(ws, clones, capsys, monkeypatch):
    monkeypatch.setattr(files, "_today", lambda today=None: today or TODAY)
    argv = ["bootstrap", "files", "draft", "--workspace", str(ws), "--by", BY,
            "--days", "7", "--env", "VLLM_LOGGING_LEVEL"]
    for a in _args(clones):
        argv += ["--clone", a]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    code = re.search(r"short code ([0-9a-f]{12})", out).group(1)
    assert "reads 7 day(s), 2026-03-08 to 2026-03-14" in out
    assert "--- repos.yaml" in out and f"--digest {code}" in out
    assert not (ws / "recording.yaml").exists()
    rc = cli.main(["bootstrap", "files", "approve", "--workspace", str(ws), "--digest", code,
                   "--who", WHO, "--quote", f"yes {code}"])
    assert rc == 0
    assert "written: recording.yaml, repos.yaml, collect.yaml" in capsys.readouterr().out
    monkeypatch.setenv(unattended.ENV, "1")
    assert cli.main(["bootstrap", "files", "approve", "--workspace", str(ws), "--digest", code,
                     "--who", WHO, "--quote", f"yes {code}"]) == 2
    assert "REFUSED" in capsys.readouterr().out
    assert cli.main(argv) == 1
    assert "nothing to draft" in capsys.readouterr().out


def test_status_names_the_draft_code_then_sees_the_files(ws, clones):
    repo = fake_repo(ws.parent)                 # never this checkout's .venv

    def files_row():
        doc = status.status(ws, environ={"PATH": "", "HOME": str(ws.parent)},
                            repo=repo, python=(3, 12, 1))
        return next(r for r in doc["steps"] if r["step"] == "files")
    row = files_row()
    assert "bootstrap files draft" in row["how"]
    res = _draft(ws, clones)
    row = files_row()
    assert f"short code {res['code']}" in row["why"]
    assert "bootstrap files approve" in row["how"]
    _yes(ws, res)
    assert files_row()["state"] == status.DONE


# --------------------------------------------------------------------------- #
# Bad input stops on one line; checks that follow what is written
# --------------------------------------------------------------------------- #


def test_a_very_large_days_is_capped_at_the_oldest_day(ws, clones):
    res = _draft(ws, clones, days=10 ** 9)
    assert "start: 2026-02-01\n" in res["texts"]["recording.yaml"]
    assert any("1000000000 finished day(s) back" in n
               and "fully holds only from 2026-02-01" in n for n in res["notes"])


@pytest.mark.parametrize("text", ["{bad", "[1, 2]", '{"schema": "bootstrap-files-draft/1", '
                                  '"files": {"recording.yaml": 1}}'])
def test_a_draft_json_that_cannot_be_read_stops_on_one_line(ws, clones, capsys, text):
    res = _draft(ws, clones)
    (files.folder(ws) / files.META).write_text(text)
    with pytest.raises(files.FilesError, match="draft again"):
        _yes(ws, res)
    assert files.waiting_code(ws) is None
    doc = status.status(ws, environ={"PATH": "", "HOME": str(ws.parent)},
                        repo=fake_repo(ws.parent), python=(3, 12, 1))
    row = next(r for r in doc["steps"] if r["step"] == "files")
    assert "could not check" not in row["why"]
    rc = cli.main(["bootstrap", "files", "approve", "--workspace", str(ws), "--digest",
                   res["code"], "--who", WHO, "--quote", f"yes {res['code']}"])
    assert rc == 1
    out = capsys.readouterr().out
    assert out.startswith("STOPPED:") and "Traceback" not in out
    assert not any((ws / n).exists() for n in files.FILES)


def test_a_cluster_yaml_that_is_not_utf8_stops_on_one_line(ws, clones):
    res = _draft(ws, clones)
    (ws / "cluster.yaml").write_bytes(b"\xff\xfe")
    with pytest.raises(files.FilesError, match="not UTF-8"):
        _yes(ws, res)
    assert not any((ws / n).exists() for n in files.FILES)


def test_a_repeat_yes_after_the_write_is_already_even_on_a_later_day(ws, clones):
    _probe(ws, "2026-03-01")
    res = _draft(ws, clones)                     # capped: starts 2026-03-01
    assert _yes(ws, res)["state"] == "written"
    # A day later Prometheus holds from 2026-03-02, but nothing is to be written.
    _probe(ws, "2026-03-02", taken="2026-03-16")
    assert _yes(ws, res, today=date(2026, 3, 16))["state"] == "already"


def test_a_hand_made_recording_yaml_does_not_block_the_other_files(ws, clones):
    res = _draft(ws, clones)                     # starts 2026-03-01
    (ws / "recording.yaml").write_text("start: 2026-03-10\n")
    _probe(ws, "2026-03-05", taken="2026-03-16")
    out = _yes(ws, res, today=date(2026, 3, 16))
    assert out["written"] == ["repos.yaml", "collect.yaml", files.SHAPE, files.WATCH_ONLY]
    assert out["left"] == ["recording.yaml"]
    assert (ws / "recording.yaml").read_text() == "start: 2026-03-10\n"


def test_the_held_check_reads_the_drafted_file_not_draft_json(ws, clones):
    res = _draft(ws, clones)                     # starts 2026-03-01
    mp = files.folder(ws) / files.META
    meta = json.loads(mp.read_text())
    meta.pop("recording")                        # not covered by the code
    mp.write_text(json.dumps(meta))
    _probe(ws, "2026-03-05", taken="2026-03-16")
    with pytest.raises(files.FilesError, match="starts on 2026-03-01"):
        _yes(ws, res, today=date(2026, 3, 16))
    assert not any((ws / n).exists() for n in files.FILES)


def test_the_same_yes_writing_again_is_a_new_event(ws, clones):
    res = _draft(ws, clones)
    _yes(ws, res, at="2026-03-15T10:00:00Z")
    (ws / "collect.yaml").unlink()
    _yes(ws, res, at="2026-03-15T10:05:00Z")
    (ws / "collect.yaml").unlink()
    _yes(ws, res, at="2026-03-15T10:09:00Z")
    assert [e["detail"]["written"] for e in _events(ws)] == [
        list(files.FILES), ["collect.yaml"], ["collect.yaml"]]


def test_a_clone_path_must_be_the_top_folder(ws, clones):
    sub = clones["vllm"] / "pkg"
    sub.mkdir()
    with pytest.raises(files.FilesError, match="inside the git folder"):
        _draft(ws, clones, clones=[f"vllm={sub}",
                                   f"llm-d-router={clones['llm-d-router']}"])


def test_a_clone_whose_origin_has_another_name_is_noted(ws, clones):
    subprocess.run(["git", "-C", str(clones["vllm"]), "remote", "add", "origin",
                    "https://example.invalid/made-up/other-engine.git"], check=True)
    res = _draft(ws, clones)
    assert any("ends in other-engine, not vllm" in n for n in res["notes"])
    assert not any("llm-d-router" in n and "origin" in n for n in res["notes"])


def test_no_finished_day_yet_says_when_in_utc_and_why_no_part_day(ws, clones):
    """A new cluster: the oldest day held is today. The refusal gives the
    clock time the day ends (days are UTC) and why a part-day is not taken."""
    _probe(ws, "2026-03-15")
    with pytest.raises(files.FilesError) as exc:
        _draft(ws, clones)
    text = str(exc.value)
    assert "no finished day yet" in text and "days are UTC" in text
    assert "Run the probe again after 00:00 UTC on 2026-03-16" in text
    assert "plus a few minutes for the last data to land" in text
    assert "a part-day would skew them" in text and "tomorrow" not in text


def test_a_probe_from_an_earlier_day_with_no_finished_day_says_run_it_again_now(ws, clones):
    """Its oldest day may have ended since: a probe now may find it, so the
    advice is now, not a clock time a day later."""
    _probe(ws, "2026-03-14", taken="2026-03-14")
    (ws / "snapshots" / "_probe" / "2026-03-15" / "probe.json").unlink()
    with pytest.raises(files.FilesError) as exc:
        _draft(ws, clones)
    text = str(exc.value)
    assert "run the probe again now" in text and "00:00 UTC" not in text


# --------------------------------------------------------------------------- #
# shape.yaml and rules/watch-only.yaml: the new checks on (issue #192)
# --------------------------------------------------------------------------- #


def test_four_checks_are_on_and_shape_has_default_bands_only_after_the_yes(ws, clones):
    from ascender import shape, signals
    res = _draft(ws, clones)
    assert not (ws / files.SHAPE).exists() and not (ws / files.WATCH_ONLY).exists()
    assert signals.load_turned_on(ws) == set()
    _yes(ws, res)
    # Tiers and busy only watch on a new workspace (owner, 2026-12-31).
    assert signals.load_turned_on(ws) == {"slo", "shape", "stalls", "routers"}
    assert any("tiers and busy only watch for now" in line for line in res["lines"])
    config, _ = shape.load_config(ws)
    assert config[shape.DEFAULTS_KEY]["bands"] == shape.DEFAULT_BANDS
    # Any pool, named in shape.yaml or not, gets the default bands.
    assert shape._settings(config, "pool-a")["bands"] == shape.DEFAULT_BANDS
    assert any("Take one out of turned_on" in line for line in res["lines"])


def test_tiers_and_busy_turn_on_when_added_to_the_drafted_file(ws, clones):
    from ascender import signals
    _yes(ws, _draft(ws, clones))
    p = ws / files.WATCH_ONLY
    text = p.read_text()
    assert "tiers and busy start only watching; add one to turned_on" in text
    p.write_text(text.replace("turned_on: [", "turned_on: [tiers, busy, "))
    assert signals.load_turned_on(ws) == set(signals.NEW_SOURCES)


def test_checks_off_drafts_no_watch_only_file(ws, clones):
    from ascender import signals
    res = _draft(ws, clones, checks_off=True)
    assert files.WATCH_ONLY not in res["files"] and files.SHAPE in res["files"]
    assert any("--checks-off" in n for n in res["notes"])
    _yes(ws, res)
    assert signals.load_turned_on(ws) == set()


def test_a_watch_only_file_that_is_there_keeps_its_pool_entries(ws, clones):
    from ascender import signals
    text = ("pools:\n  pool-a:\n    - {source: rule_pack, id: made-up-rule, why: noisy here}\n")
    (ws / "rules").mkdir()
    (ws / files.WATCH_ONLY).write_text(text)
    res = _draft(ws, clones)
    assert files.WATCH_ONLY not in res["files"]
    assert any(n.startswith(f"{files.WATCH_ONLY} is there already") and "inbox" in n
               for n in res["notes"])
    _yes(ws, res)
    assert (ws / files.WATCH_ONLY).read_text() == text
    assert signals.load_watch_only(ws)["pool-a"][0]["id"] == "made-up-rule"


def test_the_cli_takes_checks_off(ws, clones, capsys):
    rc = cli.main(["bootstrap", "files", "draft", "--workspace", str(ws), "--by", BY,
                   "--no-clones", "--checks-off"])
    assert rc == 0
    out = capsys.readouterr().out
    assert f"--- {files.SHAPE}" in out and f"--- {files.WATCH_ONLY}" not in out
