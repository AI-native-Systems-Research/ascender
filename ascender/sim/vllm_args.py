"""Read a vLLM server's container args, as a saved pod spec holds them.

A pod spec splits the server's command line between `command` and `args`;
both are read, in that order, as one command line. A shell wrapper
(`sh -c "vllm serve ..."`) is read through its one script string.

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

A value that looks secret is never kept: a flag whose name says it holds
a key, token, password or secret, or a value that is already redacted.
Such an arg is listed with `redacted: true` and no value. A value that is a
Kubernetes variable (`$(NAME)`) is not known from the saved spec.

Reads nothing and runs nothing: it only reads the words it is given.
"""
from __future__ import annotations

import json
import re
import shlex
from typing import Any, Mapping, Optional, Sequence

#: vLLM's short flag names (vllm/engine/arg_utils.py).
SHORT = {"-q": "quantization", "-tp": "tensor_parallel_size", "-pp": "pipeline_parallel_size",
         "-dp": "data_parallel_size", "-dpl": "data_parallel_size_local",
         "-dpa": "data_parallel_address", "-ep": "enable_expert_parallel",
         "-dcp": "decode_context_parallel_size", "-pcp": "prefill_context_parallel_size",
         "-n": "nnodes", "-r": "node_rank", "-cc": "compilation_config",
         "-ac": "attention_config"}
#: Words in a flag's name that say its value is a secret.
_SECRET_NAME = re.compile(r"(?:^|_)(?:api_key|key|token|secret|password|passwd|credentials?)"
                          r"(?:_|$)")
#: Values that are already redacted.
_REDACTED_VALUE = re.compile(r"redacted|\*{3,}|<hidden>", re.I)
_K8S_VAR = re.compile(r"\$\([A-Za-z_][A-Za-z0-9_]*\)")
_INT = re.compile(r"^[+-]?\d+$")
_FLOAT = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+(?:\.\d*)?[eE][+-]?\d+)$")
_SHELLS = ("sh", "bash", "/bin/sh", "/bin/bash", "/usr/bin/bash", "/usr/bin/sh")


def argv_of(container: Mapping[str, Any]) -> list[str]:
    """The container's command line: `command`, then `args`. A shell
    wrapper (`sh -c SCRIPT`) is split into the script's words."""
    words = [str(x) for x in (container.get("command") or [])] + \
            [str(x) for x in (container.get("args") or [])]
    if len(words) >= 3 and words[0] in _SHELLS and words[1] in ("-c", "-ec", "-lc"):
        try:
            return shlex.split(" ".join(words[2:]))
        except ValueError:
            return words
    return words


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
    return bool(_SECRET_NAME.search(name.lower()))


def _is_flag(word: str) -> bool:
    if not word.startswith("-") or word in ("-", "--"):
        return False
    return not (_INT.match(word) or _FLOAT.match(word))


def parse(argv: Sequence[str]) -> dict[str, Any]:
    """The server's settings from its command line.

    Returns {"vllm": bool, "model": str|None, "model_from": "positional"|
    "--model"|None, "args": [arg], "positional": [word]}. Each arg is
    {"flag", "name", "value", "values" (when given more than once),
    "redacted", "unknown_value", "note"}: `value` is the last value given
    (vLLM's parser keeps the last), and is left out when redacted."""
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
    secret = secret_name(name)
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
    redacted = secret or bool(vals and _REDACTED_VALUE.search(raw))
    unknown = bool(vals and _K8S_VAR.search(raw))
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
