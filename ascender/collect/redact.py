"""Secret handling for what kubectl returns (plan Phase 2).

- Every env name is kept. A value is kept only when its name is on the
  reviewed list (`collect.yaml` in the workspace: `env_values:`). Every
  other value becomes "set, value withheld". A value that points at a
  Secret keeps only the Secret's name and key; it was never in the reply.
- Container args and commands: a value after a flag whose name says token,
  password, secret, key or credential is withheld, as are inline shell
  variable assignments (`NAME=value`, `NAME+=value`) whose name says the
  same. A quoted `'NAME=a b'` is one value, withheld whole, except after
  `-c` (`bash -c 'NAME=a vllm'`), where it is a script. That holds
  inside a shell wrapper's script too (`sh -c "vllm serve ... --api-key X"`): in a
  string with spaces in it, the word after such a flag is withheld. The
  string is split into shell words as a shell does (quoted parts joined
  into one word, as in `'"'"'`), and any word with a space in it is read
  the same way, so a script inside a script (`sh -c 'exec vllm serve ...
  --api-key X'`) is covered too. A script that can't be split is withheld
  whole when a flag in it says secret.
- The exec commands of a container's probes and lifecycle hooks are read
  the same way as its args and commands. A probe's or hook's HTTP header
  whose name says secret is withheld (`Authorization`,
  `Proxy-Authorization` and `Cookie` too).
- The `kubectl.kubernetes.io/last-applied-configuration` annotation repeats
  the whole spec, env values too: it is withheld. `managedFields` is dropped.
- ConfigMaps: a key whose name says token, password, secret, key or
  credential is withheld, and so is `binaryData`.
- Then every string left, in objects and in log lines, has known token
  patterns removed. That last step is best effort; the plan does not claim
  more.
"""
from __future__ import annotations

import copy
import re
import shlex
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

WITHHELD = "set, value withheld"
REMOVED = "[removed: looks like a token]"

#: Known token shapes. These are what the "no token in any snapshot file"
#: check looks for: each matches only a real-looking token.
TOKEN_PATTERNS = (
    re.compile(r"sha256~[A-Za-z0-9_\-]{20,}"),                       # OpenShift tokens
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}(?:\.[A-Za-z0-9_\-]*)?"),  # JWTs
    re.compile(r"(?i)(bearer\s+)(?!\[removed|\*\*\*)[A-Za-z0-9._~+/\-]{20,}=*"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),                       # GitHub
    re.compile(r"hf_[A-Za-z0-9]{20,}"),                              # Hugging Face
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),                           # API keys of that shape
    re.compile(r"AKIA[0-9A-Z]{16}"),                                 # AWS key IDs
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)"),
)
#: Also removed when cleaning text, but too loose to check for: it matches
#: ordinary code (`token = ...`) too. The name and the value may be quoted,
#: and the value may be a list, as in the line vLLM logs at start
#: (`non-default args: {'api_key': ['X']}`, `Namespace(api_key='X')`): a
#: list is removed whole. A value may hold a `]` (`password=X]Y`), so
#: neither form stops at one. Brackets that close the line around a list
#: (`Namespace(api_key=['X'])`) are kept. The name may end a longer one (`VLLM_API_KEY=X`,
#: `HF_TOKEN=X`), as an env file or an env dump has it.
LOOSE_PATTERN = re.compile(r"(?i)(?<![A-Za-z0-9])(password|passwd|secret|token|api[_-]?key)"
                           r"(['\"]?\s*[=:]\s*['\"]?)"
                           r"(?!\[removed)(?:\[[^\]\n]*\][^\s,;\"']*?(?=[)}\]]*(?:[\s,;\"']|$))"
                           r"|[^\s,;\"']{4,})")
#: One pattern over bytes for the fast check of big files.
_FAST = re.compile(rb"sha256~|eyJ|[Bb][Ee][Aa][Rr][Ee][Rr]\s|gh[pousr]_|hf_|sk-|AKIA|-----BEGIN ")

#: Name parts that say a value is a secret. A name is split at "-", "_"
#: and "." and each part is compared whole, so `--hf-token` and `HF_TOKEN`
#: are secrets but `--tokenizer` and `--max-num-batched-tokens` are not.
SECRET_PARTS = frozenset({"token", "password", "passwd", "pass", "pwd", "secret", "secrets",
                          "key", "apikey", "credential", "credentials", "auth", "bearer",
                          "authorization", "cookie"})


def is_secret_name(name: str) -> bool:
    parts = [p for p in re.split(r"[-_.]+", name.lower().lstrip("-")) if p]
    return any(p in SECRET_PARTS for p in parts)
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


class ReviewedListError(ValueError):
    pass


def load_reviewed(workspace: Path) -> frozenset[str]:
    """The env names whose values may be stored (`collect.yaml`,
    `env_values:`). Missing file: none. A name that says it holds a secret
    is refused even when listed."""
    import yaml
    p = Path(workspace) / "collect.yaml"
    if not p.is_file():
        return frozenset()
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    names = doc.get("env_values") or []
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ReviewedListError(f"{p}: env_values must be a list of names")
    bad = [n for n in names if is_secret_name(n)]
    if bad:
        raise ReviewedListError(f"{p}: these names look like secrets and are never stored: "
                                f"{', '.join(bad)}")
    return frozenset(names)


def scrub_text(text: str) -> str:
    out = text
    for pat in TOKEN_PATTERNS:
        if pat.pattern.startswith("(?i)(bearer"):
            out = pat.sub(lambda m: m.group(1) + REMOVED, out)
        else:
            out = pat.sub(REMOVED, out)
    return LOOSE_PATTERN.sub(lambda m: m.group(1) + m.group(2) + REMOVED, out)


def scrub_all(obj: Any) -> Any:
    if isinstance(obj, str):
        return scrub_text(obj)
    if isinstance(obj, list):
        return [scrub_all(x) for x in obj]
    if isinstance(obj, dict):
        return {k: scrub_all(v) for k, v in obj.items()}
    return obj


def _env(env: Iterable[Any], reviewed: frozenset[str]) -> list[Any]:
    out = []
    for e in env or []:
        if not isinstance(e, Mapping):
            continue
        name = str(e.get("name", ""))
        item: dict[str, Any] = {"name": name}
        if "value" in e:
            item["value"] = e["value"] if name in reviewed else WITHHELD
        vf = e.get("valueFrom")
        if isinstance(vf, Mapping):
            ref: dict[str, Any] = {}
            for kind in ("secretKeyRef", "configMapKeyRef"):
                if isinstance(vf.get(kind), Mapping):
                    ref[kind] = {k: vf[kind][k] for k in ("name", "key") if k in vf[kind]}
            for kind in ("fieldRef", "resourceFieldRef"):
                if kind in vf:
                    ref[kind] = vf[kind]
            item["valueFrom"] = ref
        out.append(item)
    return out


#: A flag in a script, for a script that can't be split into words.
_SCRIPT_FLAG = re.compile(r"""(?<![^\s'"])(-{1,2}[A-Za-z0-9][A-Za-z0-9_.\-]*)""")
#: A bare word that is the next flag, not a value.
_FLAG_WORD = re.compile(r"-{1,2}[A-Za-z0-9][A-Za-z0-9_.\-]*(?:=.*)?", re.DOTALL)
#: A shell variable name in an inline assignment (`NAME=value`, or
#: `NAME+=value`, which adds to it).
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: The option before a shell's script (`sh -c`, `bash -lc`, `su --command`).
#: A quoted `'NAME=a b'` after one is a script; anywhere else it is one
#: value (`env 'NAME=a b'`), withheld whole.
_SCRIPT_OPT = re.compile(r"-[A-Za-z]*c[A-Za-z]*|--command")


def _secret_var(name: str) -> bool:
    """Whether `name`, the part before `=`, is a shell variable whose name
    says secret. A `+` at its end (`NAME+=value`) is not part of the name."""
    name = name[:-1] if name.endswith("+") else name
    return bool(_ENV_NAME.fullmatch(name)) and is_secret_name(name)


def _after_script_opt(prev: Optional[str]) -> bool:
    return prev is not None and bool(_SCRIPT_OPT.fullmatch(prev))
#: Characters that end a word outside quotes (besides white space).
_OPERATORS = set(";&|()<>")


class _Unsplit(ValueError):
    """A script that can't be split into shell words safely."""


def _closing(text: str, i: int, open_: str, close: str) -> int:
    """The index just past the `close` that matches the `open_` at i."""
    depth = 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                raise _Unsplit("an open single quote")
            i = j + 1
            continue
        if c == open_:
            depth += 1
        elif c == close:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise _Unsplit(f"an open {open_}")


def _backtick_end(text: str, i: int) -> int:
    """The index just past the backtick that closes the one at i."""
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
        elif text[j] == "`":
            return j + 1
        else:
            j += 1
    raise _Unsplit("an open backtick")


def _words(text: str) -> list[tuple[bool, str, str]]:
    """The script as (is a word, its text, its value) parts, in order: the
    words, and what lies between them (spaces, line ends, `&&`, `;` ...).
    One word may be several quoted and bare parts joined
    (`'a'"'"'b'` is a'b), as the shell reads it. `$(...)`, `${...}` and
    `` `...` `` stay as they are, inside their word. _Unsplit when a quote,
    a backtick or a bracket is not closed."""
    out: list[tuple[bool, str, str]] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace() or c in _OPERATORS or text.startswith("\\\n", i):
            j = i + (2 if c == "\\" else 1)
            out.append((False, text[i:j], text[i:j]))
            i = j
            continue
        raw_start, val = i, []
        while i < n:
            c = text[i]
            if c.isspace() or c in _OPERATORS:
                break
            if c == "\\":
                if i + 1 >= n:
                    raise _Unsplit("a backslash at the end")
                if text[i + 1] != "\n":
                    val.append(text[i + 1])
                i += 2
            elif c == "'":
                j = text.find("'", i + 1)
                if j < 0:
                    raise _Unsplit("an open single quote")
                val.append(text[i + 1:j])
                i = j + 1
            elif c == '"':
                i += 1
                while True:
                    if i >= n:
                        raise _Unsplit("an open double quote")
                    d = text[i]
                    if d == '"':
                        i += 1
                        break
                    if d == "\\" and i + 1 < n and text[i + 1] in '"\\$`\n':
                        if text[i + 1] != "\n":
                            val.append(text[i + 1])
                        i += 2
                        continue
                    if d == "$" and i + 1 < n and text[i + 1] in "({":
                        # It may hold double quotes of its own.
                        j = _closing(text, i + 1, text[i + 1],
                                     ")" if text[i + 1] == "(" else "}")
                        val.append(text[i:j])
                        i = j
                        continue
                    if d == "`":
                        j = _backtick_end(text, i)
                        val.append(text[i:j])
                        i = j
                        continue
                    val.append(d)
                    i += 1
            elif c == "$" and i + 1 < n and text[i + 1] in "({":
                j = _closing(text, i + 1, text[i + 1], ")" if text[i + 1] == "(" else "}")
                val.append(text[i:j])
                i = j
            elif c == "`":
                j = _backtick_end(text, i)
                val.append(text[i:j])
                i = j
            else:
                val.append(c)
                i += 1
        out.append((True, text[raw_start:i], "".join(val)))
    return out


def _quote(value: str) -> str:
    """One shell word that reads as `value`."""
    return shlex.quote(value)


def _next_flag(raw: str, value: str) -> bool:
    """Whether the word after a secret flag is the next flag, not that
    flag's value. A quoted word is a value even when it starts with a dash,
    except one this module wrote (`'--api-key=set, value withheld'`)."""
    return bool(_FLAG_WORD.fullmatch(raw)) or (
        value.endswith(f"={WITHHELD}") and bool(_FLAG_WORD.fullmatch(value)))


def _script(text: str) -> str:
    """A string with spaces in it (a shell wrapper's script): the value
    after each flag whose name says secret is withheld, as one quoted
    word, so the script still splits into the same words. Any other word
    with a space in it (`sh -c '...'`, `su avery -c "..."`) may be a
    script itself, so it is read the same way and quoted again when it
    changed. A word may be several quoted parts joined, as a single quote
    inside single quotes is written (`'"'"'` or `'\''`). A script that
    can't be split into words, or that is one word however often it is
    read (`$(cat /etc/ip)`), is withheld whole when a flag in it says
    secret: more is withheld rather than less."""
    try:
        parts = _words(text)
        if len(parts) == 1 and parts[0][0] and parts[0][2] == text \
                and any(ch.isspace() for ch in text):
            raise _Unsplit("one word that reads as itself")
    except _Unsplit:
        if any(is_secret_name(m.group(1)) for m in _SCRIPT_FLAG.finditer(text)):
            return WITHHELD
        return text
    out: list[str] = []
    hide_next = False
    prev: Optional[str] = None              # the word before, in this command
    for is_word, raw, value in parts:
        if not is_word:
            out.append(raw)
            if raw in _OPERATORS:
                hide_next = False           # the flag's command ended
                prev = None
            continue
        script_opt, prev = _after_script_opt(prev), value
        if hide_next and not _next_flag(raw, value):
            out.append(_quote(WITHHELD))
            hide_next = False
            continue
        hide_next = False
        if value.startswith("-"):
            flag, eq, _val = value.partition("=")
            # With a space in it, it is not one flag but a script.
            if is_secret_name(flag) and not any(ch.isspace() for ch in flag):
                if eq:
                    out.append(_quote(f"{flag}={WITHHELD}"))
                else:
                    out.append(raw)
                    hide_next = True
                continue
        else:
            # Unquoted `NAME=value` or quoted `'NAME=value'`
            # (`exec env 'HF_TOKEN=x' vllm`, `env 'HF_TOKEN=a b' vllm`); a
            # quoted string after `-c` (`bash -c 'HF_TOKEN=x vllm'`) is a
            # script, read below.
            name, eq, _val = raw.partition("=")
            if eq and _secret_var(name):
                out.append(f"{name}={_quote(WITHHELD)}")
                continue
            vname, veq, vval = value.partition("=")
            if veq and vval == WITHHELD and _secret_var(vname):
                out.append(raw)
                continue
            if veq and _secret_var(vname) and (
                    not script_opt or not any(ch.isspace() for ch in value)):
                out.append(_quote(f"{vname}={WITHHELD}"))
                continue
        if any(ch.isspace() for ch in value):
            inner = _script(value)
            out.append(raw if inner == value else _quote(inner))
            continue
        out.append(raw)
    return "".join(out)


def _args(args: Iterable[Any]) -> list[Any]:
    """Withhold the value of a flag whose name says secret: `--hf-token=x`
    or `--hf-token x`, as its own words or inside a script (_script)."""
    out: list[Any] = []
    hide_next = False
    prev: Optional[str] = None
    for a in args or []:
        if not isinstance(a, str):
            out.append(a)
            prev = None
            continue
        script_opt, prev = _after_script_opt(prev), a
        if hide_next:
            out.append(WITHHELD)
            hide_next = False
            continue
        name, eq, val = a.partition("=")
        if eq and _secret_var(name):
            if val == WITHHELD:
                out.append(a)
                continue
            if not script_opt:             # one value (`env`, `NAME=a b`), not a script
                out.append(f"{name}={WITHHELD}")
                continue
        if any(ch.isspace() for ch in a):
            out.append(_script(a))
            continue
        if a.startswith("-"):
            flag, eq, _val = a.partition("=")
            if is_secret_name(flag):
                if eq:
                    out.append(f"{flag}={WITHHELD}")
                else:
                    out.append(a)
                    hide_next = True
                continue
        elif eq and _secret_var(name):        # `bash -c HF_TOKEN=x`
            out.append(f"{name}={WITHHELD}")
            continue
        out.append(a)
    return out


#: Where else a container holds a command or request headers: its probes
#: and its lifecycle hooks.
_PROBES = ("livenessProbe", "readinessProbe", "startupProbe")
_HOOKS = ("postStart", "preStop")


def _handler(h: Any) -> None:
    """A probe or hook: its `exec.command` is read as `args` are, and an
    `httpGet` header whose name says secret is withheld."""
    if not isinstance(h, dict):
        return
    ex = h.get("exec")
    if isinstance(ex, dict) and "command" in ex:
        ex["command"] = _args(ex["command"])
    get = h.get("httpGet")
    if isinstance(get, dict) and isinstance(get.get("httpHeaders"), list):
        for hd in get["httpHeaders"]:
            if isinstance(hd, dict) and "value" in hd:
                if is_secret_name(str(hd.get("name", ""))):
                    hd["value"] = WITHHELD


def _containers(spec: Mapping[str, Any], reviewed: frozenset[str]) -> None:
    for key in ("containers", "initContainers", "ephemeralContainers"):
        for c in spec.get(key) or []:
            if not isinstance(c, dict):
                continue
            if "env" in c:
                c["env"] = _env(c["env"], reviewed)
            for k in ("args", "command"):
                if k in c:
                    c[k] = _args(c[k])
            for k in _PROBES:
                _handler(c.get(k))
            hooks = c.get("lifecycle")
            if isinstance(hooks, dict):
                for k in _HOOKS:
                    _handler(hooks.get(k))


def _pod_specs(obj: Any) -> Iterable[dict[str, Any]]:
    """Every PodSpec-like mapping inside a workload object (one that has
    `containers`)."""
    if isinstance(obj, dict):
        if isinstance(obj.get("containers"), list):
            yield obj
        for v in obj.values():
            yield from _pod_specs(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _pod_specs(v)


def _metadata(meta: Any) -> None:
    if not isinstance(meta, dict):
        return
    meta.pop("managedFields", None)
    ann = meta.get("annotations")
    if isinstance(ann, dict) and LAST_APPLIED in ann:
        ann[LAST_APPLIED] = WITHHELD


def redact_object(obj: Mapping[str, Any], reviewed: frozenset[str] = frozenset()) -> dict[str, Any]:
    """One Kubernetes object (or a List of them), ready to store."""
    doc = copy.deepcopy(dict(obj))
    items = doc.get("items") if isinstance(doc.get("items"), list) else [doc]
    for it in items:
        if not isinstance(it, dict):
            continue
        _metadata(it.get("metadata"))
        for spec in _pod_specs(it):
            _containers(spec, reviewed)
        if it.get("kind") == "ConfigMap":
            data = it.get("data")
            if isinstance(data, dict):
                it["data"] = {k: (WITHHELD if is_secret_name(k) else v)
                              for k, v in data.items()}
            if "binaryData" in it:
                it["binaryData"] = {k: WITHHELD for k in (it["binaryData"] or {})}
        if it.get("kind") == "Secret":         # never asked for; never kept if it comes
            for k in ("data", "stringData"):
                if k in it:
                    it[k] = {x: WITHHELD for x in (it[k] or {})}
    return scrub_all(doc)


def env_values_kept(obj: Any) -> list[tuple[str, str]]:
    """(name, value) for every env value an object still holds; for tests."""
    out = []
    for spec in _pod_specs(obj):
        for key in ("containers", "initContainers", "ephemeralContainers"):
            for c in spec.get(key) or []:
                for e in (c.get("env") or []) if isinstance(c, dict) else []:
                    if isinstance(e, Mapping) and "value" in e and e["value"] != WITHHELD:
                        out.append((str(e.get("name")), str(e["value"])))
    return out


def find_tokens(text: str) -> list[str]:
    """Token shapes still in a text (for tests and the snapshot check)."""
    hits = []
    for pat in TOKEN_PATTERNS:
        for m in pat.finditer(text):
            if REMOVED not in m.group(0):
                hits.append(pat.pattern)
    return hits


def find_tokens_in_file(path: Path) -> list[str]:
    """find_tokens over one file (.gz unzipped). Big files are first checked
    with one quick pattern over the bytes; only a file that has a token's
    first letters is read as text."""
    import gzip
    data = path.read_bytes()
    if path.suffix == ".gz":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError):
            pass                     # not really gzip: scan the bytes as they are
    if not _FAST.search(data):
        return []
    return find_tokens(data.decode("utf-8", errors="replace"))
