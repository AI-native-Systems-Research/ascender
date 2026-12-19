"""How Ascender's cases use the investigation tools (ascender/investigation/).

The skill's tools and runtime do the study: the plan, the launches and the
answer. Until merge step 4 Ascender ran each one as a separate program
from a fixed list (ascender/groundwork.py, now gone). Now every one is a
plain function call in this process, with the checks the program had:

    study files    new_study, study_status (state), hand_score
    read only      sim_check, doctor's methods, checkouts.safe_to_remove,
                   the rung 3 evidence check (sim2real_handoff check),
                   sim2real_handoff show
    answers        finalize_answer (the draft's recorded go, then the copy)
    rung 3 files   sim2real_handoff prepare, import_sim2real (files only:
                   neither runs sim2real or reaches a cluster or registry)
    the runtime    go cards, a launch's inbox item, the owner's launch go,
                   a launch approved under the owner's standing rule
                   (findings guide design, owner 2026-11-25), the approvals
                   list, show: through ascender/investigation/runtime/calls.py
                   only

Two things stay a separate program, started by ascender/launcher.py:
launching (the supervisor owns process groups and must outlive Ascender)
and a launch's status. Ascender never runs reconcile, cancel, recover,
submit, prepare or the capture tool, and nothing outside the runtime
imports them (tests/test_runtime_boundary.py).

Every call is given the session's environment (`environ`): the unattended
flag is read from it, and the old flag name stops the call before anything
is read or written, as it stopped each program. Run output goes to this
workspace's `runs/`, and an old study (no study.json) finds its runtime DB
there, as the programs did with ASCENDER_WORKSPACE. An error a tool did
not expect is a refusal (`Refused`), as the program's exit 1 was.
"""
from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import launcher, unattended
from ascender.launcher import Refused, ToolError

__all__ = ["StudyTools", "ToolError", "Refused"]


def _tool_call(fn):
    """Each call: the old flag name stops it first; the workspace's runs/ is
    the one the tools use; an error the tool did not expect is a refusal."""
    @functools.wraps(fn)
    def call(self, *args, **kw):
        unattended.refuse_old_name(self.environ)
        from ascender.investigation import _config
        try:
            with _config.workspace(self.workspace):
                return fn(self, *args, **kw)
        except ToolError:
            raise
        except Exception as exc:          # noqa: BLE001 (as the program's exit 1)
            raise Refused(fn.__name__, f"{type(exc).__name__}: {exc}") from exc
    return call


class StudyTools:
    def __init__(self, *, workspace: Optional[Path] = None,
                 runtime_cli: Optional[Path] = None, python: Optional[str] = None,
                 environ: Optional[Mapping[str, str]] = None) -> None:
        self.environ = dict(os.environ if environ is None else environ)
        self.runtime_cli = Path(runtime_cli) if runtime_cli else None
        self.python = python
        self.workspace = Path(workspace) if workspace else None

    def runs_root(self) -> Optional[Path]:
        return self.workspace / "runs" if self.workspace is not None else None

    # -- study files -------------------------------------------------------- #

    @_tool_call
    def new_study(self, *, slug: str, location: Path, target: Path, question: str,
                  parent: Optional[Path] = None) -> Path:
        from ascender.investigation import _config, new_study as NS
        try:
            NS.scaffold_outside(slug, question, location, target, parent,
                                runs_root=self.runs_root())
        except (NS.StudyError, _config.ConfigError, OSError) as exc:
            raise ToolError(f"new_study: {exc}") from None
        return Path(location) / slug

    @_tool_call
    def study_state(self, study: Path) -> dict[str, Any]:
        from ascender.investigation import study_status as SS
        if not Path(study).is_dir():
            raise ToolError(f"study_status: {study} is not a directory")
        try:
            return SS.read(Path(study))
        except SS.StatusError as exc:
            raise _status_error(exc) from None

    @_tool_call
    def set_study_state(self, study: Path, state: str, *, reason: Optional[str] = None,
                        by: Optional[str] = None) -> None:
        from ascender.investigation import study_status as SS
        if state not in SS.STATES:
            raise ToolError(f"study_status: {state!r} is not a study state")
        if not Path(study).is_dir():
            raise ToolError(f"study_status: {study} is not a directory")
        try:
            SS.move(Path(study), state, reason=reason or None, by=by or None)
        except SS.StatusError as exc:
            raise _status_error(exc) from None

    @_tool_call
    def hand_score(self, study: Path, *, by: str) -> dict[str, Any]:
        """The owner's hand-score table in <study>/hand-score.md, checked and
        written to hand-score.json."""
        from ascender.investigation import _study, hand_score as HS
        sp = Path(study)
        try:
            md = sp / "hand-score.md"
            if not md.is_file():
                raise HS.Refused(f"no {md}")
            rec = HS.build(HS.parse_md(md.read_text(encoding="utf-8")),
                           study=_study.resolve(sp).name, by=by, source="hand-score.md")
            HS.write(sp, rec)
        except (HS.Refused, _study.StudyFileError, OSError) as exc:
            raise Refused("hand_score", str(exc)) from None
        return rec

    # -- read only ---------------------------------------------------------- #

    @_tool_call
    def sim_check(self, setting: str, *, value: Any = None,
                  twin: Optional[Path] = None) -> dict[str, Any]:
        """BLIS's own answer for one setting (ascender.investigation.
        sim_check): yes, no, no effect or not established. BLIS's field
        list is the one `ascender sim facts` saved, or the file
        $ASCENDER_BLIS_FACTS in the environ the tools were given; a missing
        or stale one is a ToolError, with why: a setup gap is no answer, so
        an exit that reads it is refused, never taken as "can't model it".
        A router setting needs the pool's twin (`twin`), the pinned binary
        and the value (`value`). After the owner moved the BLIS pin, a router
        setting is a ToolError until they said yes to the recheck
        (ascender/sim/recheck.py)."""
        from ascender.investigation import sim_check as SC
        if not str(setting).strip():
            raise ToolError("sim_check: the setting is empty")
        facts, problem = SC.load_facts(SC.facts_file(self.environ))
        binary = _blis_binary() if twin is not None else None
        try:
            held = SC.held_by_move(Path(twin), self.workspace) if twin is not None else None
            return SC.check(setting, facts, facts_problem=problem, value=value,
                            twin=Path(twin) if twin is not None else None, binary=binary,
                            held=held)
        except (SC.NoFacts, SC.Held) as exc:
            raise ToolError(f"sim_check: {exc}") from None

    @_tool_call
    def methods(self, checkout: Path) -> dict[str, Any]:
        """Which methods doctor says are available for this checkout (its
        `methods` block; offline, so it reaches no code host). Reads only."""
        from ascender.investigation import doctor
        r = doctor.collect(cwd=Path(checkout), offline=True)
        if r is None:
            raise ToolError(f"doctor: {checkout} is not inside a git repo")
        return dict(r.get("methods") or {})

    @_tool_call
    def safe_to_remove(self, checkout: Path, studies: Sequence[Path]) -> dict[str, Any]:
        """Whether a checkout is safe to remove: ascender.checkouts (it reads
        only). The runtime DBs looked at are this workspace's."""
        from ascender import checkouts
        try:
            return checkouts.safe_to_remove(Path(checkout), list(studies),
                                            runs_root=self.runs_root())
        except checkouts.CantTell as exc:
            raise ToolError(f"whether the checkout is safe to remove can't be told: "
                            f"{exc}") from None

    @_tool_call
    def go_check(self, study: Path, kind: str, subject: Path, *, item: Optional[Path] = None,
                 quote: Optional[str] = None, who: Optional[str] = None,
                 source: Optional[str] = None) -> dict[str, Any]:
        """G3's check of a go (writes nothing, uses nothing)."""
        from ascender.investigation.runtime import goes
        try:
            return goes.check(kind, Path(subject), item=item, quote=quote, who=who,
                              source=source or "chat", env=self.environ)
        except goes.GoError as exc:
            raise Refused("go check", str(exc)) from None

    # -- answers ------------------------------------------------------------ #

    @_tool_call
    def finalize(self, study: Path, *, go_id: Optional[str] = None) -> dict[str, Any]:
        """Copy the draft to final/, resting on its recorded go (go_id, when
        given, must be the one)."""
        from ascender.investigation import finalize_answer as FA, study_status as SS
        try:
            return FA.finalize(Path(study), env=self.environ, go_id=go_id)
        except FA.Refused as exc:
            raise Refused("finalize_answer", str(exc)) from None
        except SS.StatusError as exc:
            raise _status_error(exc) from None

    # -- rung 3 (Phase 7): files only ------------------------------------- #

    @_tool_call
    def rung3_check(self, study: Path, objective: Path) -> dict[str, Any]:
        """G6's five checks. {enough: bool, checks: {check: [problems]}}."""
        from ascender.investigation import _study, sim2real_handoff as H
        try:
            res = H.check_case(Path(study), Path(objective))
        except (H.Refused, _study.StudyFileError) as exc:
            raise Refused("sim2real_handoff check", str(exc)) from None
        return {"enough": not any(res.values()), "checks": res}

    @_tool_call
    def rung3_prepare(self, study: Path, objective: Path, *, name: str, image: str
                      ) -> dict[str, Any]:
        from ascender.investigation import _study, sim2real_handoff as H
        try:
            return H.prepare(Path(study), Path(objective), name, image)
        except (H.Refused, _study.StudyFileError) as exc:
            raise Refused("sim2real_handoff prepare", str(exc)) from None

    @_tool_call
    def rung3_show(self, study: Path) -> dict[str, Any]:
        from ascender.investigation import _study, sim2real_handoff as H
        try:
            return H.show(Path(study))
        except (H.Refused, _study.StudyFileError) as exc:
            raise Refused("sim2real_handoff show", str(exc)) from None

    @_tool_call
    def import_sim2real(self, study: Path, results: Path, *, clusters: Sequence[str],
                        namespaces: Sequence[str], pools: Sequence[str] = (),
                        cap_id: Optional[str] = None) -> dict[str, Any]:
        from ascender.investigation import _study, import_sim2real as IM
        try:
            return IM.import_results(Path(study), Path(results), list(clusters),
                                     list(namespaces), cap_id, list(pools), env=self.environ)
        except (IM.Refused, _study.StudyFileError) as exc:
            raise Refused("import_sim2real", str(exc)) from None

    # -- the runtime -------------------------------------------------------- #

    def _call(self, what: str, fn, *args, **kw):
        from ascender.investigation.runtime import calls
        from ascender.investigation.runtime.store import StoreError
        try:
            return fn(calls)(*args, **kw)
        except calls.CallError as exc:
            raise Refused(f"runtime {what}", str(exc)) from None
        except StoreError as exc:
            raise ToolError(f"runtime {what}: {exc}") from None

    @_tool_call
    def go_card(self, study: Path, kind: str, subject: Path, *, inbox: Path,
                header: Mapping[str, str]) -> dict[str, Any]:
        return self._call("go-card", lambda c: c.go_card, kind, Path(subject),
                          inbox=Path(inbox), header=dict(header))

    @_tool_call
    def inbox_item(self, study: Path, prep_id: str, *, inbox: Path,
                   header: Mapping[str, str], note: Optional[str] = None) -> dict[str, Any]:
        return self._call("inbox-item", lambda c: c.inbox_item, Path(study), prep_id,
                          inbox=Path(inbox), header=dict(header), env=self.environ,
                          note=note)

    @_tool_call
    def approve_launch(self, study: Path, prep_id: str, *, source: str,
                       code: Optional[str] = None, quote: Optional[str] = None,
                       who: Optional[str] = None) -> dict[str, Any]:
        return self._call("approve", lambda c: c.approve_launch, Path(study), prep_id,
                          source=source, code=code, quote=quote, who=who, env=self.environ)

    @_tool_call
    def approve_launch_under_rule(self, study: Path, prep_id: str, *,
                                  estimate_text: Any) -> dict[str, Any]:
        """A launch approved under the owner's standing rule, for this
        workspace (ascender/standing_rule.py decides whether it qualifies)."""
        if self.workspace is None:
            raise ToolError("runtime approve under the standing rule: the workspace is "
                            "not known")
        return self._call("approve under the standing rule",
                          lambda c: c.approve_launch_under_rule, Path(study), prep_id,
                          workspace=self.workspace, estimate_text=estimate_text,
                          env=self.environ)

    @_tool_call
    def approvals(self, study: Path) -> list[dict[str, Any]]:
        return self._call("approvals", lambda c: c.approvals, Path(study))

    @_tool_call
    def show(self, study: Path, ident: str) -> dict[str, Any]:
        return self._call("show", lambda c: c.show, Path(study), ident)

    @_tool_call
    def launch(self, study: Path, prep_id: str) -> dict[str, Any]:
        return self._program(study, "launch", prep_id)

    @_tool_call
    def status(self, study: Path, inv_id: str) -> dict[str, Any]:
        return self._program(study, "status", inv_id)

    def _program(self, study: Path, command: str, ident: str) -> dict[str, Any]:
        return launcher.run(Path(study), command, ident, environ=self.environ,
                            workspace=self.workspace, runtime_cli=self.runtime_cli,
                            python=self.python)


def _status_error(exc) -> ToolError:
    if getattr(exc, "code", 1) == 1:
        return Refused("study_status", str(exc))
    return ToolError(f"study_status: {exc}")


def _blis_binary() -> Optional[Path]:
    """The pinned BLIS binary on this machine (the lock's file under
    blis_apparatus_root in the machine config), or None when it can't be
    told."""
    from ascender.investigation import _config, upstreams as U
    try:
        machine = _config.load_machine_config()
    except _config.ConfigError:
        return None
    return U.blis_binary_path(machine.get("blis_apparatus_root"))
