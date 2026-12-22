"""Read a vLLM server's container args, as a saved pod spec holds them.

A pod spec splits the server's command line between `command` and `args`;
both are read, in that order, as one command line. A shell wrapper
(`sh -c "vllm serve ..."`) is read through its one script string, the way
the shell reads it: a backslash at a line's end joins the next line, and
the script's commands (split at a new line, `;`, `&&`, `||`, `|` or `&`)
are read one by one; only the one that runs vLLM is the server's. A
redirection (`2>&1`, `> log`) and a comment are not args.

The server part starts at `vllm serve` (or a `vllm.entrypoints...` module
or script). Everything after it is read the way vLLM's own parser reads it:

- `--flag value` and `--flag=value`;
- a flag with no value (`--enforce-eager`) is true;
- `--no-flag` is the flag set to false (vLLM's BooleanOptionalAction);
- a flag given twice keeps every value; vLLM's parser uses the last one;
- a flag followed by several values (`--served-model-name a b`) keeps them
  as a list;
- a value that starts with `{` or `[` is read as JSON (`--kv-transfer-config
  '{"kv_connector": "..."}'`); one that is not JSON stays text, and says so;
- a dotted flag (`--compilation-config.cudagraph_mode X`) names a key
  inside a JSON-valued setting;
- the model is the word right after `serve` (`vllm serve MODEL`), or
  `--model`;
- vLLM's short names (`-tp 4`) are read as their long names (vLLM's
  vllm/engine/arg_utils.py).

Flag names become vLLM's field names: `--max-num-seqs` is `max_num_seqs`.

A value that looks secret is never kept: a flag whose name ends in a word
that says it holds a key, token, password or secret (`--api-key`,
`--hf-token`, not `--long-prefill-token-threshold`), or a value that is
already redacted. Words are split at `_`, `-`, `.` and a camelCase
boundary, so a JSON key `apiKey`, `x-api-key` or `HFToken` is one too. Such an arg is listed with `redacted: true` and no value.
Inside a JSON value, each key named that way, and each value already
redacted, is taken out; the arg keeps the rest and lists the dotted names
taken out in `redacted_keys`.

A value that is a Kubernetes variable (`$(NAME)`) is not known from the
saved spec. Nor, in a shell wrapper, is one the shell fills in (`$NAME`,
`${NAME}`, `$(cmd)`, backquotes), unless it is in single quotes. Such an
arg has `unknown_value: true`.

Reads nothing and runs nothing: it only reads the words it is given.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping, Optional, Sequence

#: vLLM's short flag names (vllm/engine/arg_utils.py).
SHORT = {"-q": "quantization", "-tp": "tensor_parallel_size", "-pp": "pipeline_parallel_size",
         "-dp": "data_parallel_size", "-dpl": "data_parallel_size_local",
         "-dpa": "data_parallel_address", "-ep": "enable_expert_parallel",
         "-dcp": "decode_context_parallel_size", "-pcp": "prefill_context_parallel_size",
         "-n": "nnodes", "-r": "node_rank", "-cc": "compilation_config",
         "-ac": "attention_config"}
#: The last word of a flag's (or a JSON key's) name that says its value is
#: a secret: `api_key`, `hf_token`, `kv_connector_extra_config.secret`,
#: `x-api-key`, `apikey`. A word in the middle (`long_prefill_token_threshold`)
#: does not.
_SECRET_NAME = re.compile(r"(?:^|[-_.])(?:key|apikey|token|secret|password|passwd|"
                          r"credentials?|authorization)$")
#: A camelCase boundary (`apiKey`, `HFToken`), read as `_` before matching.
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
#: Values that are already redacted.
_REDACTED_VALUE = re.compile(r"redacted|\*{3,}|<hidden>", re.I)
_K8S_VAR = re.compile(r"\$\([A-Za-z_][A-Za-z0-9_]*\)")
_INT = re.compile(r"^[+-]?\d+$")
_FLOAT = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+(?:\.\d*)?[eE][+-]?\d+)$")
_SHELLS = ("sh", "bash", "/bin/sh", "/bin/bash", "/usr/bin/bash", "/usr/bin/sh")


class ShellWord(str):
    """A word of a shell script that the shell fills in when it runs (it
    holds `$NAME`, `${NAME}`, `$(cmd)` or a backquote outside single
    quotes): its value is not in the saved spec."""


_EXPANDS = re.compile(r"[A-Za-z_0-9{(@*#?$!-]")
#: Where a shell script's commands end.
_CMD_END = "\n;&|"


def shell_commands(script: str) -> list[list[str]]:
    """The commands of a shell script, each as its words, read as `sh`
    reads them: quotes, backslashes, a backslash-newline that joins two
    lines, comments, redirections (dropped, with their target) and the
    command separators (a new line, `;`, `&`, `|`, `&&`, `||`). A word the
    shell fills in is a ShellWord. Raises ValueError on an open quote."""
    cmds: list[list[str]] = []
    words: list[str] = []
    cur: list[str] = []
    st = {"have": False, "expands": False, "redirect": False}
    n = len(script)

    def end_word() -> None:
        if st["have"]:
            w = "".join(cur)
            if st["redirect"]:
                st["redirect"] = False
            else:
                words.append(ShellWord(w) if st["expands"] else w)
        cur.clear()
        st.update(have=False, expands=False)

    def end_cmd() -> None:
        end_word()
        st["redirect"] = False
        if words:
            cmds.append(list(words))
            words.clear()

    def dollar(i: int) -> None:
        if i + 1 < n and _EXPANDS.match(script[i + 1]):
            st["expands"] = True

    i = 0
    while i < n:
        c = script[i]
        if c == "\\":
            if i + 1 < n and script[i + 1] == "\n":
                i += 2                      # a line continuation: the lines join
                continue
            if i + 1 < n:
                cur.append(script[i + 1])
            st["have"] = True
            i += 2
            continue
        if c == "'":
            j = script.find("'", i + 1)
            if j < 0:
                raise ValueError("no closing quotation")
            cur.append(script[i + 1:j])
            st["have"] = True
            i = j + 1
            continue
        if c == '"':
            i += 1
            while i < n and script[i] != '"':
                ch = script[i]
                if ch == "\\" and i + 1 < n and script[i + 1] in '"\\$`\n':
                    if script[i + 1] != "\n":
                        cur.append(script[i + 1])
                    i += 2
                    continue
                if ch == "$":
                    dollar(i)
                elif ch == "`":
                    st["expands"] = True
                cur.append(ch)
                i += 1
            if i >= n:
                raise ValueError("no closing quotation")
            st["have"] = True
            i += 1
            continue
        if c in " \t\r":
            end_word()
            i += 1
            continue
        if c == "#" and not st["have"]:
            j = script.find("\n", i)       # a comment, to the line's end
            i = n if j < 0 else j
            continue
        if c in "<>":
            if st["have"] and "".join(cur).isdigit():
                cur.clear()                 # the file descriptor (`2` in `2>&1`)
                st.update(have=False, expands=False)
            else:
                end_word()
            while i < n and script[i] in "<>&|":
                i += 1
            st["redirect"] = True           # the next word is the target
            continue
        if c in _CMD_END:
            end_cmd()
            i += 1
            continue
        if c == "$":
            dollar(i)
        elif c == "`":
            st["expands"] = True
        cur.append(c)
        st["have"] = True
        i += 1
    end_cmd()
    return cmds


def _shell_script(words: Sequence[str]) -> Optional[str]:
    """The script of a shell wrapper (`sh -c SCRIPT`), or None. The words
    after the script are the shell's $0, $1, ..., not part of it."""
    if len(words) >= 3 and words[0] in _SHELLS and words[1] in ("-c", "-ec", "-lc"):
        return words[2]
    return None


def commands_of(container: Mapping[str, Any]) -> list[list[str]]:
    """The container's command lines: `command`, then `args`, as one; a
    shell wrapper's script gives one per command in it."""
    words = [str(x) for x in (container.get("command") or [])] + \
            [str(x) for x in (container.get("args") or [])]
    script = _shell_script(words)
    if script is None:
        return [words]
    try:
        return shell_commands(script) or [words]
    except ValueError:
        return [words]


def vllm_commands(container: Mapping[str, Any]) -> list[list[str]]:
    """The container's command lines that start a vLLM server."""
    return [c for c in commands_of(container) if server_start(c) is not None]


def argv_of(container: Mapping[str, Any]) -> list[str]:
    """The container's command line: `command`, then `args`. For a shell
    wrapper (`sh -c SCRIPT`), the script's first command that starts vLLM,
    else its first command."""
    cmds = commands_of(container)
    return next((c for c in cmds if server_start(c) is not None), cmds[0])


def server_start(argv: Sequence[str]) -> Optional[int]:
    """Where the server's own words start (after `vllm serve`, or after a
    vLLM entrypoint module or script), or None when this is not vLLM."""
    for i, w in enumerate(argv):
        base = w.rsplit("/", 1)[-1]
        if base == "vllm" and i + 1 < len(argv) and argv[i + 1] == "serve":
            return i + 2
        if base.startswith("vllm.entrypoints") or ("vllm/entrypoints" in w and w.endswith(".py")):
            return i + 1
    return None


def is_vllm(container: Mapping[str, Any]) -> bool:
    return server_start(argv_of(container)) is not None


def field_name(flag: str) -> str:
    """`--max-num-seqs` -> `max_num_seqs`; a short name -> its long name."""
    if flag in SHORT:
        return SHORT[flag]
    return flag.lstrip("-").replace("-", "_").lower()


def typed(text: str) -> tuple[Any, Optional[str]]:
    """A value as vLLM would read it: a number, true/false, JSON for `{` or
    `[`, else the text. (value, a note when JSON could not be read)."""
    t = text.strip()
    if t[:1] in ("{", "["):
        try:
            return json.loads(t), None
        except ValueError as e:
            return text, f"not JSON ({e}); kept as text"
    if _INT.match(t):
        return int(t), None
    if _FLOAT.match(t):
        return float(t), None
    if t.lower() in ("true", "false"):
        return t.lower() == "true", None
    return text, None


def secret_name(name: str) -> bool:
    return bool(_SECRET_NAME.search(_CAMEL.sub("_", name).lower()))


def scrub(value: Any, path: str = "") -> tuple[Any, list[str]]:
    """A JSON value with each secret-looking part taken out: a key whose
    name says it holds a secret, or a text already redacted. (the value
    left, the dotted names taken out)."""
    gone: list[str] = []
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            p = f"{path}.{k}" if path else str(k)
            if secret_name(str(k)) or (isinstance(v, str) and _REDACTED_VALUE.search(v)):
                gone.append(p)
                continue
            out[k], more = scrub(v, p)
            gone += more
        return out, gone
    if isinstance(value, list):
        items = []
        for n, v in enumerate(value):
            p = f"{path}[{n}]"
            if isinstance(v, str) and _REDACTED_VALUE.search(v):
                gone.append(p)
                continue
            v, more = scrub(v, p)
            gone += more
            items.append(v)
        return items, gone
    return value, gone


def _is_flag(word: str) -> bool:
    if not word.startswith("-") or word in ("-", "--"):
        return False
    return not (_INT.match(word) or _FLOAT.match(word))


def parse(argv: Sequence[str]) -> dict[str, Any]:
    """The server's settings from its command line.

    Returns {"vllm": bool, "model": str|None, "model_from": "positional"|
    "--model"|None, "args": [arg], "positional": [word]}. Each arg is
    {"flag", "name", "value", "values" (when given more than once),
    "redacted", "redacted_keys", "unknown_value", "note"}: `value` is the
    last value given (vLLM's parser keeps the last), and is left out when
    redacted; `redacted_keys` names the parts taken out of a JSON value."""
    start = server_start(argv)
    out: dict[str, Any] = {"vllm": start is not None, "model": None, "model_from": None,
                           "args": [], "positional": []}
    if start is None:
        return out
    words = list(argv[start:])
    i = 0
    if words and not _is_flag(words[0]) and argv[start - 1] == "serve":
        out["model"], out["model_from"] = words[0], "positional"
        i = 1
    by_name: dict[str, dict[str, Any]] = {}
    while i < len(words):
        w = words[i]
        i += 1
        if not _is_flag(w):
            out["positional"].append(w)
            continue
        flag, eq, given = w.partition("=")
        vals: list[str] = []
        if eq:
            vals = [given]
        else:
            while i < len(words) and not _is_flag(words[i]):
                vals.append(words[i])
                i += 1
        name = field_name(flag)
        negated = False
        if not vals and flag.startswith("--no-"):
            name, negated = field_name("--" + flag[5:]), True
        if name == "model" and vals:
            out["model"], out["model_from"] = vals[-1], "--model"
            continue
        _add(by_name, out["args"], flag, name, vals, negated)
    return out


def _add(by_name: dict, args: list, flag: str, name: str, vals: list[str],
         negated: bool) -> None:
    secret = bool(vals) and secret_name(name)   # a flag with no value holds no secret
    if negated:
        value, note = False, None
    elif not vals:
        value, note = True, None
    elif len(vals) == 1:
        value, note = typed(vals[0])
    else:
        got = [typed(v) for v in vals]
        value = [g[0] for g in got]
        note = "; ".join(g[1] for g in got if g[1]) or None
    raw = " ".join(vals)
    # A JSON value has its secret-looking parts taken out; any other value
    # that looks redacted is never kept.
    json_value = len(vals) == 1 and isinstance(value, (Mapping, list))
    value, gone = scrub(value) if json_value else (value, [])
    redacted = secret or bool(vals and not json_value and _REDACTED_VALUE.search(raw))
    unknown = bool(vals and (_K8S_VAR.search(raw)
                             or any(isinstance(v, ShellWord) for v in vals)))
    a = by_name.get(name)
    if a is None:
        a = {"flag": flag, "name": name, "value": value, "redacted": redacted,
             "unknown_value": unknown, "note": note, "times": 1}
        by_name[name] = a
        args.append(a)
    else:
        a.setdefault("values", [a["value"]]).append(value)
        a.update(flag=flag, value=value, times=a["times"] + 1,
                 redacted=a["redacted"] or redacted, unknown_value=unknown,
                 note=note or a.get("note"))
    if gone:
        a["redacted_keys"] = sorted(set(a.get("redacted_keys") or []) | set(gone))
    if a["redacted"]:
        a.pop("value", None)
        a.pop("values", None)


def flatten(name: str, value: Any) -> list[tuple[str, Any]]:
    """A JSON-valued setting as dotted names: kv_transfer_config {"kv_role":
    "x"} -> [("kv_transfer_config.kv_role", "x")]. A value that is not a
    mapping stays whole."""
    if not isinstance(value, Mapping) or not value:
        return [(name, value)]
    out: list[tuple[str, Any]] = []
    for k, v in value.items():
        out += flatten(f"{name}.{k}", v)
    return out


def split_dotted(name: str) -> tuple[str, Optional[str]]:
    """`compilation_config.cudagraph_mode` -> ("compilation_config",
    "cudagraph_mode"); a plain name -> (name, None)."""
    head, dot, rest = name.partition(".")
    return (head, rest) if dot else (name, None)
