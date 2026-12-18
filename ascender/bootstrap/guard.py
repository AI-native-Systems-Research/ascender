"""The guard rules an agent host keeps for the workspace (setup step C,
references/host-setup.md), and `ascender bootstrap guard`, which writes
them on the owner's yes.

    ascender bootstrap guard --host claude-code|codex|other [--workspace W]
    ascender bootstrap guard --host claude-code|codex --write --digest CODE --who NAME
          --quote "..."
    ascender bootstrap guard --host codex|other --owner-set-up --digest CODE --who NAME
          --quote "..."

`RULES` is the one list. It is the "Example" block of
references/host-setup.md, for the standing rule off (the default); a test
keeps the two the same. Only deny rules: they block what no agent session
may do in the workspace (write the owner's answers or the page's requests,
file, reconcile, capture, start the page, run the bare `ascender
standing-rule on` or `off`, save the Prometheus token with the owner's
script). The bare `on` and `off` stay the owner's own terminal form. An
attended agent may turn the rule on or off for the owner only with
`ascender standing-rule set`, on the owner's reply with its short code, so
RULES does not block `set`.

`SCHEDULED_ONLY` is what the scheduled sessions' folder adds to RULES
(`SCHEDULED`; docs/getting-started.md, section 3, and host-setup.md). It
blocks `ascender standing-rule set` there, as a second lock beside the
command's own refusal when the unattended flag is set (owner, 2026-12-17).
Ascender does not write that folder's settings: the owner does, from the
docs, and a test keeps the docs in step with this list.

**Without --write**, the command shows the rules in the host's own form,
the file they go in, and a short code (the first 12 characters of a
sha256 over the host, the file as it is now and the file as it would be).
It writes nothing.

**--write** is the owner's yes: their name and their words, holding the
code. It only adds rules. It never removes a rule or any other setting the
file holds, and it writes nothing when every rule is there. Refused
unattended and for anyone but a person. Writes a `bootstrap-guard-written`
event.

- **Claude Code** keeps the rules in `<workspace>/.claude/settings.json`,
  under `permissions.deny`. The missing rules are added at the end of that
  list; every other key stays. The file is written out again as JSON
  (two-space indent), so its spacing may change, but nothing in it does.
- **Codex** keeps rules in `.rules` files in `<workspace>/.codex/rules/`
  (Starlark, `prefix_rule(pattern = [...], decision = "forbidden")`).
  Ascender writes its own file there, `ascender.rules`, and only adds to
  it. A Codex rule matches a command by its first words, exactly. So it
  cannot hold a rule that matches words anywhere in a command (such as
  `Bash(*inbox/answers*)`), and it does not cover the agent's own file
  edits (`Edit(...)`). Ascender writes what Codex can hold, says which
  rules it cannot hold, and those are the owner's to cover (Codex's
  sandbox, or their own setup). Codex reads a project's `.codex/` folder
  only when the owner trusts the project, and reads rules when it starts.
- **Another host**: Ascender shows the list; the owner sets it up there.

**--owner-set-up** records the owner's word that they set up the rules
Ascender cannot write (for Codex, the ones it cannot hold; for another
host, all of them). Its code covers the host and that list. Ascender
cannot check those rules: `bootstrap status` says so, and counts the step
done only on the owner's word. Refused unattended. Writes a
`bootstrap-guard-set-up` event.

Nothing here reads the cluster or Prometheus, and nothing is started.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import math
import os
import shlex
import tokenize
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

#: The deny rules, in the order references/host-setup.md lists them.
RULES: tuple[str, ...] = (
    "Edit(/inbox/answers/**)",
    "Bash(*inbox/answers*)",
    "Bash(gh *)",
    "Bash(*ascender case file*)",
    "Bash(*capture_prom*)",
    "Bash(*reconcile*)",
    "Bash(*ascender ui*)",
    "Edit(/guide/requests/**)",
    "Bash(*guide/requests*)",
    "Bash(*ascender standing-rule on*)",
    "Bash(*ascender standing-rule off*)",
    "Bash(*refresh-prom-token*)",
)

#: The scheduled sessions' folder only: RULES plus these. An attended agent
#: may run `ascender standing-rule set` on the owner's yes with its code; a
#: scheduled session never may (the command refuses unattended too).
SCHEDULED_ONLY: tuple[str, ...] = ("Bash(*ascender standing-rule set*)",)
SCHEDULED: tuple[str, ...] = RULES + SCHEDULED_ONLY

#: Each rule in plain words, for a host that does not use this form.
WORDS: dict[str, str] = {
    "Edit(/inbox/answers/**)": "no file edit in the workspace's inbox/answers/ folder (only "
                               "the owner writes answers)",
    "Bash(*inbox/answers*)": "no shell command that names inbox/answers",
    "Bash(gh *)": "no GitHub CLI (gh)",
    "Bash(*ascender case file*)": "no `ascender case file` (it files an issue)",
    "Bash(*capture_prom*)": "no investigation capture tool (capture_prom)",
    "Bash(*reconcile*)": "no shell command with the word reconcile (the runtime's reconcile)",
    "Bash(*ascender ui*)": "no `ascender ui` (the local page)",
    "Edit(/guide/requests/**)": "no file edit in the workspace's guide/requests/ folder (only "
                                "the page writes requests)",
    "Bash(*guide/requests*)": "no shell command that names guide/requests",
    "Bash(*ascender standing-rule on*)": "no `ascender standing-rule on`",
    "Bash(*ascender standing-rule off*)": "no `ascender standing-rule off`",
    "Bash(*ascender standing-rule set*)": "no `ascender standing-rule set` (scheduled "
                                          "sessions only)",
    "Bash(*refresh-prom-token*)": "no run of scripts/refresh-prom-token.sh (only the owner "
                                  "saves the Prometheus token, from their own terminal)",
}

#: The rule the owner may drop once the standing rule is on and covers
#: capture (references/host-setup.md, "With the standing rule on"). Keeping
#: it is also fine: it is then a second guard.
DROPPED_WITH_RULE_ON: tuple[str, ...] = ("Bash(*capture_prom*)",)

#: The agent hosts. "other": a host Ascender does not know; the owner sets
#: the rules up there by hand.
HOSTS: tuple[str, ...] = ("claude-code", "codex", "other")

#: Where each known host keeps the rules Ascender writes, under the workspace.
CODEX_RULES = Path(".codex") / "rules"
FILES: dict[str, Path] = {
    "claude-code": Path(".claude") / "settings.json",
    "codex": CODEX_RULES / "ascender.rules",
}

#: The helper bot's command for each known host (`guide.helper_command`):
#: the host's agent, run once per question, read-only. Setup drafts it into
#: cluster.yaml with the workspace as its folder, so the owner's yes on
#: cluster.yaml covers it. Another host has none: the owner names theirs.
HELPER_COMMANDS: dict[str, tuple[str, ...]] = {
    "claude-code": ("claude", "-p", "--permission-mode", "dontAsk"),
    "codex": ("codex", "exec", "--sandbox", "read-only"),
}


def helper_for(host: Optional[str], folder: Path) -> Optional[dict[str, Any]]:
    """The helper bot setup drafts for this host: {"host", "command",
    "folder"} with the folder's full path, or None for a host with no
    known command."""
    argv = HELPER_COMMANDS.get(str(host or ""))
    if argv is None:
        return None
    return {"host": str(host), "command": list(argv),
            "folder": str(Path(folder).expanduser().resolve())}

def _lead(rule: str) -> tuple[str, ...]:
    """The words before the `*` of a rule such as `Bash(NAME *)`. (The
    program's name is not written out on its own: the safety scans keep any
    program name but kubectl's out of Ascender's code.)"""
    return tuple(rule[len("Bash("):-len(" *)")].split())


#: The Codex form of each rule Codex can hold, whole or in part: the first
#: words of the commands it blocks. A list in a place is "any of these".
#: Each one blocks only commands the rule blocks too, never more.
CODEX: dict[str, tuple[tuple[Any, ...], ...]] = {
    "Bash(gh *)": (_lead("Bash(gh *)"),),
    "Bash(*ascender case file*)": (("ascender", "case", "file"),),
    "Bash(*capture_prom*)": ((("python", "python3"), "-m",
                              "ascender.investigation.capture_prom"),),
    "Bash(*ascender ui*)": (("ascender", "ui"),),
    "Bash(*ascender standing-rule on*)": (("ascender", "standing-rule", "on"),),
    "Bash(*ascender standing-rule off*)": (("ascender", "standing-rule", "off"),),
}
#: The Codex form of SCHEDULED_ONLY, for the scheduled sessions' folder
#: (held in part, like the others). Not in CODEX: Ascender writes CODEX into
#: the workspace, where an attended agent may run `set`.
SCHEDULED_CODEX: dict[str, tuple[tuple[Any, ...], ...]] = {
    "Bash(*ascender standing-rule set*)": (("ascender", "standing-rule", "set"),),
}
#: The rules Codex holds whole. The others in CODEX it holds in part: only
#: when the command starts with those words (not `.venv/bin/ascender ...`,
#: not after `cd x;` in a script Codex does not split).
CODEX_WHOLE: tuple[str, ...] = ("Bash(gh *)",)

WRITTEN = "bootstrap-guard-written"
SET_UP = "bootstrap-guard-set-up"
CODE_LEN = 12


class GuardError(ValueError):
    pass


def guard_file(ws: Path, host: str) -> Optional[Path]:
    rel = FILES.get(host)
    return Path(ws) / rel if rel else None


def _codex_files(ws: Path) -> list[Path]:
    d = Path(ws) / CODEX_RULES
    return sorted(p for p in d.glob("*.rules") if p.is_file()) if d.is_dir() else []


def detect_host(ws: Path) -> Optional[str]:
    """The host whose guard file is already in the workspace, or the host
    of the owner's latest word that they set the rules up, or None."""
    p = guard_file(ws, "claude-code")
    if p is not None and p.is_file():
        return "claude-code"
    if _codex_files(ws):
        return "codex"
    try:
        ev = _latest_set_up(ws, None)
    except GuardError:
        return None
    return str(ev["detail"]["host"]) if ev else None


# --------------------------------------------------------------------------- #
# Reading what is there
# --------------------------------------------------------------------------- #


def _no_twice(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise GuardError(f"the key {k!r} is there twice")
        out[k] = v
    return out


def _no_odd_number(text: str) -> float:
    x = float(text)
    if not math.isfinite(x):
        raise GuardError(f"the number {text} is too large to write back")
    return x


def _no_constant(text: str) -> Any:
    raise GuardError(f"{text} is not JSON")


def _settings(path: Path) -> dict[str, Any]:
    """The settings file, read so that writing it back changes nothing in
    it: a key there twice, a number too large or NaN/Infinity is a
    GuardError (the owner edits such a file by hand)."""
    try:
        doc: Any = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_twice,
                              parse_float=_no_odd_number, parse_constant=_no_constant)
    except GuardError as exc:
        raise GuardError(f"{path}: {exc}; Ascender would change it by writing it back. Add "
                         "the rules by hand, or fix that first") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise GuardError(f"{path} is not valid JSON ({' '.join(str(exc).split())})") from None
    if not isinstance(doc, dict):
        raise GuardError(f"{path} must be a JSON object (it holds the host's settings)")
    perms = doc.get("permissions")
    if perms is not None and not isinstance(perms, dict):
        raise GuardError(f"{path}: permissions must be a JSON object")
    deny = (perms or {}).get("deny")
    if deny is not None and (not isinstance(deny, list)
                             or not all(isinstance(d, str) for d in deny)):
        raise GuardError(f"{path}: permissions.deny must be a list of rules")
    return doc


def claude_code_deny(path: Path) -> list[str]:
    """permissions.deny of a Claude Code settings file. GuardError when the
    file is not that shape."""
    return list((_settings(path).get("permissions") or {}).get("deny") or [])


def _alts(x: Any) -> frozenset:
    return frozenset(x) if isinstance(x, (list, tuple)) else frozenset([x])


def _covers(have: Sequence[Any], want: Sequence[Any]) -> bool:
    """A command `want` matches always matches `have` too: `have` is no
    longer, and in each place allows each word `want` allows."""
    return len(have) <= len(want) and all(_alts(h) >= _alts(w) for h, w in zip(have, want))


#: The `prefix_rule` arguments Codex takes, in the order it takes them
#: (only the first two are read by place). Any other name, and Codex can't
#: read the file.
CODEX_ARGS: tuple[str, ...] = ("pattern", "decision", "justification", "match", "not_match")
CODEX_DECISIONS: tuple[str, ...] = ("allow", "prompt", "forbidden")


class _Unsure(Exception):
    """Something in a rules file Ascender can't be sure Codex reads."""

    def __init__(self, what: str, node: Optional[ast.AST] = None) -> None:
        super().__init__(what)
        self.line = getattr(node, "lineno", None)


def _matches(pattern: Sequence[Any], words: Sequence[str]) -> bool:
    return len(words) >= len(pattern) and all(w in _alts(p) for p, w in zip(pattern, words))


def _word_of(text: str, node: ast.AST) -> str:
    """A plain string, written as Codex reads it: one string, no prefix
    but r, no backslash (Python and Starlark read some differently)."""
    if not (isinstance(node, ast.Constant) and type(node.value) is str):
        raise _Unsure("a value that is not plain words", node)
    seg = ast.get_source_segment(text, node) or ""
    try:
        toks = [t for t in tokenize.generate_tokens(io.StringIO(seg).readline)
                if t.type == tokenize.STRING]
    except (tokenize.TokenError, SyntaxError):
        toks = []
    if len(toks) != 1 or toks[0].string.lstrip("rR")[:1] not in ("'", '"') \
            or "\\" in seg:
        raise _Unsure("a string written in a way Ascender can't be sure Codex reads", node)
    return node.value


def _words_list(text: str, node: ast.AST, alts: bool) -> list[Any]:
    """A list of words, or (with `alts`) of words and non-empty lists of words."""
    if not isinstance(node, ast.List):
        raise _Unsure("a value that is not a list", node)
    out: list[Any] = []
    for el in node.elts:
        if alts and isinstance(el, ast.List):
            if not el.elts:
                raise _Unsure("an empty list", el)
            out.append(tuple(_word_of(text, x) for x in el.elts))
        else:
            out.append(_word_of(text, el))
    return out


def _example(x: Any, node: ast.AST) -> list[str]:
    if isinstance(x, tuple):
        return list(x)
    try:
        return shlex.split(x)
    except ValueError:
        raise _Unsure("an example Ascender can't split into words", node) from None


def _codex_rule(text: str, node: ast.Call) -> tuple[tuple[Any, ...], str]:
    """(pattern, decision) of one `prefix_rule(...)` call, checked the way
    Codex checks it when it loads the file."""
    if any(isinstance(a, ast.Starred) for a in node.args) or len(node.args) > 2:
        raise _Unsure("prefix_rule with more than two values given by place", node)
    given: dict[str, ast.AST] = dict(zip(CODEX_ARGS, node.args))
    for k in node.keywords:
        if k.arg is None or k.arg not in CODEX_ARGS:
            raise _Unsure(f"prefix_rule with the argument {k.arg or '**'}", node)
        if k.arg in given:
            raise _Unsure(f"prefix_rule with {k.arg} given twice", node)
        given[k.arg] = k.value
    if "pattern" not in given:
        raise _Unsure("prefix_rule without a pattern", node)
    pattern = tuple(_words_list(text, given["pattern"], alts=True))
    if not pattern:
        raise _Unsure("prefix_rule with an empty pattern", node)
    decision = _word_of(text, given["decision"]) if "decision" in given else "allow"
    if decision not in CODEX_DECISIONS:
        raise _Unsure(f"prefix_rule with the decision {decision!r}", node)
    if "justification" in given and not _word_of(text, given["justification"]).strip():
        raise _Unsure("prefix_rule with an empty justification", node)
    for key, want in (("match", True), ("not_match", False)):
        if key in given:
            for ex in _words_list(text, given[key], alts=True):
                if _matches(pattern, _example(ex, given[key])) is not want:
                    raise _Unsure(f"prefix_rule whose {key} example {ex!r} does not fit it "
                                  "(Codex then can't read the file)", node)
    return pattern, decision


def codex_forbidden(path: Path) -> list[tuple[Any, ...]]:
    """The patterns of the `forbidden` prefix rules in one Codex rules file.

    Codex's own check (`codex execpolicy check`) fails for every rule, in
    every file, when it can't read one file, and its docs do not say what
    Codex does then. So this reads strictly: only `prefix_rule(...)` lines at the top,
    each with arguments Codex takes and plain words as values. Anything else
    (an assignment, a `def`, another call, a value it would have to work
    out) is a GuardError naming the file and line: Ascender can't tell what
    Codex holds then."""
    rel = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
    except UnicodeDecodeError:
        raise GuardError(f"{rel} is not UTF-8 text") from None
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        n = getattr(exc, "lineno", None)
        line = f" (line {n})" if n else ""
        raise GuardError(f"{rel} can't be read as a Codex rules file{line}") from None
    out = []
    try:
        for stmt in tree.body:
            if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Name)
                    and stmt.value.func.id == "prefix_rule"):
                raise _Unsure("something other than a prefix_rule(...) line", stmt)
            pattern, decision = _codex_rule(text, stmt.value)
            if decision == "forbidden":
                out.append(pattern)
    except (_Unsure, RecursionError, MemoryError) as exc:
        n = getattr(exc, "line", None)
        line = f" line {n}:" if n else ""
        raise GuardError(
            f"{rel}{line} holds {exc if isinstance(exc, _Unsure) else 'too much to read'}. "
            "Ascender can't be sure Codex reads it, and one rules file Codex can't read may "
            "stop all of its rules. Keep only plain prefix_rule(...) lines in .codex/rules/ "
            "(check a file with `codex execpolicy check --rules FILE -- ascender ui`)") from None
    return out


def needed(ws: Path) -> tuple[str, ...]:
    """The rules `bootstrap status` asks for now: all of `RULES`, less
    `DROPPED_WITH_RULE_ON` while the standing rule is on and covers capture.
    (Dropping that rule is the owner's choice, so --write still adds all of
    `RULES`; status just does not ask for it then.)"""
    from ascender import standing_rule
    if standing_rule.covers(ws, standing_rule.CAPTURE).ok:
        return tuple(r for r in RULES if r not in DROPPED_WITH_RULE_ON)
    return RULES


def owner_part(ws: Path, host: str, rules: Sequence[str] = RULES) -> list[str]:
    """The rules of `rules` Ascender cannot write for this host: the owner
    sets them up."""
    want = tuple(rules)
    if host == "claude-code":
        return []
    if host == "codex":
        return [r for r in want if r not in CODEX_WHOLE]
    return list(want)


def _events(ws: Path) -> list[dict[str, Any]]:
    from ascender import ledger
    try:
        return ledger.read(ledger.workspace_events(ws))
    except (OSError, ValueError):
        raise GuardError("the workspace's events.jsonl can't be read") from None


def _latest_set_up(ws: Path, host: Optional[str]) -> Optional[dict[str, Any]]:
    for e in reversed(_events(ws)):
        d = e.get("detail") if isinstance(e, dict) else None
        if e.get("kind") == SET_UP and isinstance(d, dict) and d.get("host") in HOSTS \
                and (host is None or d.get("host") == host):
            return e
    return None


def _set_up_covers(ws: Path, host: str, part: Sequence[str]) -> Optional[dict[str, Any]]:
    """The owner's latest word for this host, when it names every rule in
    `part`, or None."""
    ev = _latest_set_up(ws, host)
    if ev is None:
        return None
    said = ev["detail"].get("rules")
    if not isinstance(said, list) or not set(part) <= set(said):
        return None
    return ev


# --------------------------------------------------------------------------- #
# What the write would change
# --------------------------------------------------------------------------- #


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _word(x: Any) -> str:
    return json.dumps(x)


def codex_rule_text(rule: str, pattern: Sequence[Any]) -> str:
    parts = ", ".join("[" + ", ".join(_word(a) for a in p) + "]"
                      if isinstance(p, (list, tuple)) else _word(p) for p in pattern)
    why = f"Ascender guard rule {rule}: only the owner does this."
    return ("prefix_rule(\n"
            f"    pattern = [{parts}],\n"
            "    decision = \"forbidden\",\n"
            f"    justification = {_word(why)},\n"
            ")\n")


CODEX_HEAD = (
    "# Ascender's guard rules for this workspace, for Codex.\n"
    "# Written by `ascender bootstrap guard --host codex` on the owner's yes. It only adds\n"
    "# rules here and never removes one. Codex reads this folder only when you trust the\n"
    "# workspace, and only when it starts.\n")


def _refuse_link(ws: Path, rel: Path) -> None:
    """GuardError when the file, or any folder between the workspace and
    it, is a link: the write would land outside the workspace."""
    p = Path(ws)
    for part in rel.parts:
        p = p / part
        if p.is_symlink():
            raise GuardError(f"{(p.relative_to(ws)).as_posix()} is a link; Ascender does not "
                             f"write through one. Add the rules to {rel.as_posix()} by hand")


def plan(ws: Path, host: str, rules: Sequence[str] = RULES) -> dict[str, Any]:
    """What `--write` would do, and its short code. Writes nothing. `rules`
    is all of `RULES` for the write; `check` passes `needed(ws)`.

    {host, file, exists, add, have, owner, before, after, text, sha256, code}:
    `add` the rules it would add (for Codex, the rules whose Codex form is
    missing), `after` the file's new bytes (None when nothing is missing),
    `text` the rules in the host's own form, `owner` the rules left to the
    owner."""
    if host not in HOSTS:
        raise GuardError(f"host must be one of {', '.join(HOSTS)}")
    ws = Path(ws)
    want = tuple(rules)
    out: dict[str, Any] = {"host": host, "owner": owner_part(ws, host, want), "add": [],
                           "have": [], "before": None, "after": None, "exists": False}
    if host == "other":
        out.update(file=None, text="\n".join(f"{r}    ({WORDS[r]})" for r in want) + "\n",
                   sha256=None, code=None)
        return out
    path = guard_file(ws, host)
    assert path is not None
    rel = FILES[host].as_posix()
    out["file"] = rel
    _refuse_link(ws, FILES[host])
    if path.exists() and not path.is_file():
        raise GuardError(f"{rel} is there but is not a file")
    before = path.read_bytes() if path.is_file() else None
    out["exists"] = before is not None
    out["before"] = before
    if host == "claude-code":
        doc = _settings(path) if before is not None else {}
        deny = list((doc.get("permissions") or {}).get("deny") or [])
        add = [r for r in want if r not in deny]
        out["have"] = [r for r in want if r in deny]
        out["text"] = json.dumps({"permissions": {"deny": list(want)}}, indent=2) + "\n"
        if add:
            new = dict(doc)
            perms = dict(new.get("permissions") or {})
            perms["deny"] = deny + add
            new["permissions"] = perms
            out["after"] = (json.dumps(new, indent=2, ensure_ascii=False, allow_nan=False)
                            + "\n").encode("utf-8")
    else:
        have: list[tuple[Any, ...]] = []
        for p in _codex_files(ws):
            have += codex_forbidden(p)
        add = []
        blocks = []
        for r in want:
            pats = CODEX.get(r, ())
            if not pats:
                continue
            todo = [p for p in pats if not any(_covers(h, p) for h in have)]
            if todo:
                add.append(r)
                blocks += [codex_rule_text(r, p) for p in todo]
            else:
                out["have"].append(r)
        out["text"] = "".join(codex_rule_text(r, p) + "\n"
                              for r in want for p in CODEX.get(r, ()))
        if add:
            old = before.decode("utf-8") if before is not None else CODEX_HEAD
            sep = "" if not old or old.endswith("\n\n") else ("\n" if old.endswith("\n")
                                                              else "\n\n")
            out["after"] = (old + sep + "\n".join(blocks)).encode("utf-8")
    out["add"] = add
    key = json.dumps(["write", host, rel, _sha(before) if before is not None else None,
                      _sha(out["after"]) if out["after"] is not None else None])
    out["sha256"] = _sha(key.encode("utf-8"))
    out["code"] = out["sha256"][:CODE_LEN] if out["after"] is not None else None
    return out


def set_up_code(host: str, part: Sequence[str]) -> str:
    """The sha256 the owner's word that they set up `part` is bound to."""
    return _sha(json.dumps(["set-up", host, sorted(part)]).encode("utf-8"))


# --------------------------------------------------------------------------- #
# The check `bootstrap status` runs
# --------------------------------------------------------------------------- #


def check(ws: Path, host: str) -> dict[str, Any]:
    """{"state": "done" | "missing" | "owner", "file", "missing", "owner", "why"}.

    "missing": the agent writes the rules (`--write`, on the owner's yes).
    "owner": what is left is the owner's: rules Ascender cannot write, not
    yet set up by their word. With the standing rule on and covering
    capture, the capture rule may be gone (`needed`)."""
    if host not in HOSTS:
        raise GuardError(f"host must be one of {', '.join(HOSTS)}")
    ws = Path(ws)
    want = needed(ws)
    part = owner_part(ws, host, want)
    extra = "" if want == RULES else \
        " (the standing rule is on and covers capture, so the capture rule is your choice)"
    p = guard_file(ws, host)
    held = ""
    if host == "claude-code":
        assert p is not None
        rel = FILES[host].as_posix()
        if not p.is_file():
            return {"state": "missing", "file": str(p), "missing": list(want), "owner": [],
                    "why": f"{rel} is not there yet"}
        have = set(claude_code_deny(p))
        missing = [r for r in want if r not in have]
        if missing:
            return {"state": "missing", "file": str(p), "missing": missing, "owner": [],
                    "why": f"{rel} lacks {len(missing)} of the {len(want)} rules"}
        return {"state": "done", "file": str(p), "missing": [], "owner": [],
                "why": f"{rel} holds all {len(want)} rules{extra}"}
    if host == "codex":
        res = plan(ws, host, want)
        if res["add"]:
            rel = CODEX_RULES.as_posix()
            return {"state": "missing", "file": str(p), "missing": res["add"], "owner": part,
                    "why": f"{rel}/ lacks the Codex form of {len(res['add'])} rule(s)"}
        held = (f"{CODEX_RULES.as_posix()}/ holds the Codex form of "
                f"{len(res['have'])} rule(s); ")
    ev = _set_up_covers(ws, host, part)
    if ev is None:
        what = ("Codex can't hold" if host == "codex" else
                "Ascender does not know this agent host, so it can't write or check")
        return {"state": "owner", "file": str(p) if p else None, "missing": part,
                "owner": part,
                "why": f"{held}{what} {len(part)} rule(s); set them up yourself, then say so"}
    return {"state": "done", "file": str(p) if p else None, "missing": [], "owner": part,
            "why": f"{held}you said on {str(ev.get('at') or '')[:10]} that you set up the "
                   f"other {len(part)} yourself (Ascender can't check those){extra}"}


# --------------------------------------------------------------------------- #
# The owner's yes
# --------------------------------------------------------------------------- #


def _yes(what: str, who: str, environ: Optional[Mapping[str, str]]) -> str:
    from ascender import cluster_change, unattended
    unattended.refuse_if_set(what, environ)
    try:
        return cluster_change._person(who, what)
    except cluster_change.ClusterChangeError as exc:
        raise GuardError(str(exc)) from None


def _code_ok(sha: str, digest: str, quote: str, again: str) -> str:
    code = sha[:CODE_LEN]
    want = str(digest or "").strip().lower()
    if len(want) < CODE_LEN or not sha.startswith(want):
        raise GuardError(f"the short code is now {code}, the answer names {want or 'none'}; "
                         f"nothing was written. {again}")
    if code not in str(quote or ""):
        raise GuardError(f"the owner's words do not hold the short code ({code}); a yes "
                         "names it. Nothing was written")
    return code


def _cluster_id(ws: Path) -> str:
    from detectors.core import scope
    try:
        return scope.load_cluster(Path(ws) / "cluster.yaml").cluster_id
    except (scope.ScopeError, OSError, ValueError):
        return ""                              # the guard comes before cluster.yaml


def write(ws: Path, host: str, *, digest: Optional[str] = None, who: str = "", quote: str = "",
          environ: Optional[Mapping[str, str]] = None,
          at: Optional[str] = None, bundle: Optional[Mapping[str, Any]] = None
          ) -> dict[str, Any]:
    """The owner's yes: add the missing rules to the host's file. Only adds.
    Refused unattended and for anyone but a person. The fast path passes
    `bundle` (its own yes covers the write, and this part's sha256 is
    checked against it)."""
    from ascender import ledger
    from detectors.core import files as fileio
    who = _yes("writing the guard rules", who, environ)
    if host not in ("claude-code", "codex"):
        raise GuardError("Ascender writes the guard only for claude-code and codex; for "
                         "another host, the owner sets the rules up there")
    ws = Path(ws)
    res = plan(ws, host)
    if res["after"] is None:
        return {"state": "already", **res}
    if bundle is not None:
        from ascender.bootstrap import fastscope
        fastscope.check_part(bundle, "guard", str(res["sha256"]))
        code = str(res["sha256"])[:CODE_LEN]
    else:
        code = _code_ok(res["sha256"], digest, quote,
                        f"Show the owner the rules as they are now (`ascender bootstrap guard "
                        f"--host {host}`)")
    path = guard_file(ws, host)
    assert path is not None
    fileio.atomic_write_bytes(path, res["after"])
    after = plan(ws, host)
    if after["add"]:                           # never claim a rule that is not there
        raise GuardError(f"{res['file']} was written, but these rules are still not seen in "
                         f"it: {', '.join(after['add'])}")
    at = at or ledger.now_text()
    detail = {"host": host, "file": res["file"], "short_code": code,
              "quote": str(quote), "added": res["add"],
              "sha256_before": _sha(res["before"])
              if res["before"] is not None else None,
              "sha256_after": _sha(res["after"]),
              "left_to_owner": res["owner"]}
    if bundle is not None:
        detail["source"] = f"fast path {str(bundle.get('code'))[:CODE_LEN]}"
    ev = ledger.make(WRITTEN, who=who, source="chat", cluster_id=_cluster_id(ws),
                     pool_id=ledger.CLUSTER, at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "written", "event": ev["event_id"], **res}


def owner_set_up(ws: Path, host: str, *, digest: str, who: str, quote: str,
                 environ: Optional[Mapping[str, str]] = None,
                 at: Optional[str] = None) -> dict[str, Any]:
    """The owner's word that they set up the rules Ascender cannot write.
    Refused unattended and for anyone but a person."""
    from ascender import ledger
    who = _yes("saying the guard rules are set up", who, environ)
    ws = Path(ws)
    part = owner_part(ws, host)
    if not part:
        raise GuardError(f"for {host}, Ascender writes every rule itself "
                         f"(`ascender bootstrap guard --host {host}`); nothing is left to you")
    if host == "codex" and plan(ws, host, needed(ws))["add"]:
        raise GuardError("write Codex's rules file first (`ascender bootstrap guard --host "
                         "codex`, then --write on the owner's yes)")
    sha = set_up_code(host, part)
    code = _code_ok(sha, digest, quote,
                    f"Show the owner the list as it is now (`ascender bootstrap guard "
                    f"--host {host}`)")
    at = at or ledger.now_text()
    ev = ledger.make(SET_UP, who=who, source="chat", cluster_id=_cluster_id(ws),
                     pool_id=ledger.CLUSTER, at=at,
                     detail={"host": host, "rules": list(part), "sha256": sha,
                             "short_code": code, "quote": str(quote)})
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "recorded", "event": ev["event_id"], "rules": list(part)}


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _workspace(args: Any) -> Optional[Path]:
    from detectors.core import facts
    w = args.workspace or os.environ.get("ASCENDER_WORKSPACE") or facts.workspace_here()
    if not w:
        print("STOPPED: give --workspace (or set ASCENDER_WORKSPACE), or run it from "
              "inside the workspace folder")
        return None
    p = Path(os.path.expanduser(w))
    if not p.is_dir():
        print(f"STOPPED: workspace {p} is not a folder; make it first")
        return None
    return p


def _rule_lines(rules: Sequence[str]) -> list[str]:
    return [f"  {r}: {WORDS[r]}" for r in rules]


def _owner_lines(ws: Path, host: str, part: Sequence[str]) -> list[str]:
    from ascender.bootstrap import files as bfiles
    if not part:
        return []
    code = set_up_code(host, part)[:CODE_LEN]
    if host == "codex":
        some = [r for r in part if r in CODEX]
        none = [r for r in part if r not in CODEX]
        out = [f"Codex can't hold {len(part)} rule(s) whole. A Codex rule matches only a "
               "command's first words, exactly, and it does not cover the agent's own file "
               "edits. These are yours to set up (Codex's sandbox, or your own setup)."]
        if some:
            out.append("Codex holds these only for a command that starts with the words in "
                       "the file (not `.venv/bin/ascender ...`, not a path to the program):")
            out += _rule_lines(some)
        if none:
            out.append("Codex can't hold these at all:")
            out += _rule_lines(none)
        out.append("Codex reads .codex/ in the workspace only when you trust the workspace "
                   "in Codex, and reads rules only when it starts.")
    else:
        out = [f"Ascender does not know this agent host. Set up these {len(part)} deny "
               "rule(s) in it yourself:"]
        out += _rule_lines(part)
    out += ["Ascender can't check these. When they are set up, the owner says so with the "
            f"code {code}; then:",
            f"  ascender bootstrap guard {bfiles.ws_arg(ws)} --host {host} --owner-set-up "
            f"--digest {code} --who "
            "<name> --quote \"<their words>\""]
    return out


def _rule_on_note(ws: Path) -> list[str]:
    if needed(ws) == RULES:
        return []
    drop = ", ".join(DROPPED_WITH_RULE_ON)
    return [f"The standing rule is on and covers capture, so {drop} is your choice: you may "
            "leave it out, or keep it as a second guard. Ascender adds it; take it out by "
            "hand if you want it gone.", ""]


def _preview(ws: Path, host: str) -> int:
    from ascender.bootstrap import files as bfiles
    res = plan(ws, host)
    for line in _rule_on_note(ws):
        print(line)
    if host != "other":
        where = f"{ws / res['file']}"
        print(f"The guard rules for {host}, in its own form. They go in {where}:")
        print()
        print(res["text"], end="")
        print()
        if res["after"] is None:
            print(f"{res['file']} holds every rule Ascender writes for {host}; nothing to "
                  "write.")
        else:
            how = "adds to the file that is there; it removes nothing" if res["exists"] \
                else "makes the file"
            print(f"--write {how}. Rules to add: {', '.join(res['add'])}.")
            print(f"short code: {res['code']}")
            print(f"nothing is written until the owner says yes with the code {res['code']}; "
                  "then:")
            print(f"  ascender bootstrap guard {bfiles.ws_arg(ws)} --host {host} --write "
                  f"--digest {res['code']} "
                  "--who <name> --quote \"<their words>\"")
        print()
    for line in _owner_lines(ws, host, res["owner"]):
        print(line)
    return 0


def run(args: Any) -> int:
    from ascender import ledger, unattended
    ws = _workspace(args)
    if ws is None:
        return 2
    yes = (args.digest, args.who, args.quote)
    if args.write and args.owner_set_up:
        print("STOPPED: give --write or --owner-set-up, not both")
        return 2
    if not (args.write or args.owner_set_up):
        if any(x is not None for x in yes):
            print("STOPPED: --digest, --who and --quote go with --write or --owner-set-up "
                  "(the owner's yes)")
            return 2
    elif any(x is None for x in yes):
        print("STOPPED: the owner's yes needs --digest (the short code), --who (their name) "
              "and --quote (their words, with the code)")
        return 2
    try:
        if args.write:
            res = write(ws, args.host, digest=args.digest, who=args.who, quote=args.quote)
            if res["state"] == "already":
                print(f"{res['file']} holds every rule Ascender writes for {args.host}; "
                      "nothing was written")
            else:
                print(f"written: {ws / res['file']}, added {len(res['add'])} rule(s): "
                      f"{', '.join(res['add'])} (event {res['event']})")
                if args.host == "codex":
                    print("Restart Codex so it reads them.")
            lines = _owner_lines(ws, args.host, res["owner"])
            if lines and not _set_up_covers(ws, args.host, res["owner"]):
                print()
                for line in lines:
                    print(line)
            return 0
        if args.owner_set_up:
            res = owner_set_up(ws, args.host, digest=args.digest, who=args.who,
                               quote=args.quote)
            print(f"recorded: the owner set up {len(res['rules'])} rule(s) themselves (event "
                  f"{res['event']}). Ascender can't check them.")
            return 0
        return _preview(ws, args.host)
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (GuardError, ledger.EventError, OSError, ValueError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(sub: Any) -> None:
    c = sub.add_parser("guard", help="setup step C: the guard rules in the agent host's own "
                                     "form, written on the owner's yes (only adds rules)")
    c.add_argument("--host", choices=HOSTS, required=True,
                   help="the agent host: claude-code, codex, or other (you set it up)")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    c.add_argument("--write", action="store_true",
                   help="the owner's yes: add the missing rules to the host's file")
    c.add_argument("--owner-set-up", action="store_true",
                   help="the owner's word that they set up the rules Ascender can't write")
    c.add_argument("--digest", default=None, help="the short code (12+ characters)")
    c.add_argument("--who", default=None, help="the owner's name")
    c.add_argument("--quote", default=None, help="the owner's reply, word for word, with the "
                                                 "short code")
    c.set_defaults(func=run)
