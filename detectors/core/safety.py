"""One refusal list for all three detectors, and the startup check.

Three checks, each the stricter of what the three tools did before (A11):

1. Inference-client settings. A setting whose NAME matches one of
   `INFERENCE_ENV_PATTERNS` is refused, whatever its value (even empty). The
   list is the union of the three tools' lists. It keeps every name that could
   point at the watched model. Vendor API-key names are deliberately NOT on it
   (A4): an agent's own shell always has one, and refusing on it would stop
   every scheduled run. Other tests prove the detectors cannot reach a model.
2. Write-capable cluster credentials. Refused when the NAME merely EXISTS in
   the environment, even with an empty value (A11, the headroom tool's rule).
3. A Kubernetes client library for Python. Refused when it is importable at
   all (A11, the headroom tool's rule). `importlib.util.find_spec` is used, so
   nothing is imported to find out.

Every function takes the environment and the spec finder as parameters, so
tests and the tool ports can pass their own. The defaults are the strict ones.

This module also holds the secret scrubbing used everywhere (`scrub`,
`scrub_obj`, `ScrubFilter`), and the investigation runtime's environment
policy (below; before the merge it was a module of its own in the runtime):
secret-named variables, finding and redacting their values, and the
environment record of a preparation. One module, so there is one place to
read every environment rule; each side applies the rules that are its own
(the detectors never launch anything, and the runtime never applies the
detectors' startup refusals to an engine it launches).
"""
from __future__ import annotations

import fnmatch
import hashlib
import importlib.util
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Union

#: Matched with fnmatch against the UPPER-CASED setting name.
#: Union of: rule pack (the five `*...*` patterns), peer group and headroom
#: (exact `MODEL_ENDPOINT`, `INFERENCE_URL`, widened to `*INFERENCE_URL*`).
INFERENCE_ENV_PATTERNS: tuple[str, ...] = (
    "*INFERENCE_ENDPOINT*",
    "*INFERENCE_URL*",
    "*MODEL_URL*",
    "*MODEL_ENDPOINT*",
    "*LLM_BASE_URL*",
    "*VLLM_*_URL*",
)

#: Exact names, matched case-sensitively, as all three tools did.
WRITE_CREDENTIAL_ENV_NAMES: tuple[str, ...] = ("KUBE_TOKEN", "KUBECONFIG_WRITE", "OC_TOKEN_ADMIN")

#: Top-level module names. Same list as the headroom tool.
KUBE_MODULES: tuple[str, ...] = ("kubernetes", "openshift", "kubernetes_asyncio")


class SafetyError(RuntimeError):
    """A safety check refused. Nothing was sent."""


class ConfigError(SafetyError):
    """Missing or malformed configuration (no URL, missing token file).

    A SafetyError subclass, so every path that refuses on a safety failure
    also refuses on this; a tool may map the two to different exit codes.
    """


@dataclass(frozen=True)
class Refusal:
    check: str          # "inference_env" | "write_credential" | "kube_module"
    name: str           # the setting or module name
    message: str        # plain words


def find_inference_env(environ: Optional[Mapping[str, str]] = None, *,
                       patterns: Sequence[str] = INFERENCE_ENV_PATTERNS,
                       require_value: bool = False) -> list[str]:
    """Setting names that look like a model-client configuration, sorted.

    `require_value=False` (the default, stricter) refuses on the name alone.
    """
    env = os.environ if environ is None else environ
    hits = []
    for name in env:
        if require_value and not env.get(name):
            continue
        upper = name.upper()
        if any(fnmatch.fnmatchcase(upper, p) for p in patterns):
            hits.append(name)
    return sorted(hits)


def find_write_credentials(environ: Optional[Mapping[str, str]] = None, *,
                           names: Sequence[str] = WRITE_CREDENTIAL_ENV_NAMES,
                           require_value: bool = False) -> list[str]:
    """Write-capable credential names present in the environment, sorted.

    `require_value=False` (the default, stricter) refuses when the name exists.
    """
    env = os.environ if environ is None else environ
    if require_value:
        return sorted(n for n in names if env.get(n))
    return sorted(n for n in names if n in env)


def find_kube_modules(*, modules: Sequence[str] = KUBE_MODULES,
                      find_spec: Optional[Callable[[str], object]] = None) -> list[str]:
    """Kubernetes client modules that are importable, in list order."""
    finder = importlib.util.find_spec if find_spec is None else find_spec
    found = []
    for mod in modules:
        try:
            spec = finder(mod)
        except (ImportError, ValueError):
            spec = None
        if spec is not None:
            found.append(mod)
    return found


def check_environment(environ: Optional[Mapping[str, str]] = None, *,
                      inference_patterns: Sequence[str] = INFERENCE_ENV_PATTERNS,
                      write_names: Sequence[str] = WRITE_CREDENTIAL_ENV_NAMES,
                      kube_modules: Sequence[str] = KUBE_MODULES,
                      require_value: bool = False,
                      check_kube: bool = True,
                      find_spec: Optional[Callable[[str], object]] = None) -> list[Refusal]:
    """Every refusal, in a fixed order: inference, write credentials, kube.

    Returns an empty list when the environment is clean. Never raises.
    """
    out: list[Refusal] = []
    for name in find_inference_env(environ, patterns=inference_patterns,
                                   require_value=require_value):
        out.append(Refusal("inference_env", name,
                           f"{name} is set. This process must have no way to reach a "
                           "model endpoint. Unset it and re-run."))
    for name in find_write_credentials(environ, names=write_names, require_value=require_value):
        out.append(Refusal("write_credential", name,
                           f"{name} is set. That is a write-capable cluster credential; "
                           "this process only reads Prometheus. Unset it and re-run."))
    if check_kube:
        for mod in find_kube_modules(modules=kube_modules, find_spec=find_spec):
            out.append(Refusal("kube_module", mod,
                               f"the {mod} Python package is installed. The detectors must "
                               "not be able to reach the Kubernetes API. Remove it."))
    return out


def startup_check(environ: Optional[Mapping[str, str]] = None, **kwargs) -> dict[str, bool]:
    """Raise SafetyError listing every refusal; else return what was checked.

    Keyword arguments are passed to `check_environment`. The returned dict is
    `{"no_inference_config": True, "no_write_credentials": True,
    "no_kube_client": True}` (the last is False when `check_kube=False`).
    """
    refusals = check_environment(environ, **kwargs)
    if refusals:
        raise SafetyError("refusing to run: " + " ".join(r.message for r in refusals))
    return {
        "no_inference_config": True,
        "no_write_credentials": True,
        "no_kube_client": bool(kwargs.get("check_kube", True)),
    }


def names_in(refusals: Iterable[Refusal], check: str) -> list[str]:
    """The names of one kind of refusal, e.g. names_in(r, "inference_env")."""
    return [r.name for r in refusals if r.check == check]


# --------------------------------------------------------------------------- #
# Scrubbing secrets out of text, JSON values and log records
# --------------------------------------------------------------------------- #

#: The rule pack and the recorder write "***"; the peer group and headroom
#: tools write "[REDACTED]". Both are offered; "***" is the default.
PLACEHOLDER = "***"
PLACEHOLDER_REDACTED = "[REDACTED]"

Secrets = Union[str, None, Iterable[Optional[str]]]


def secret_list(secrets: Secrets) -> tuple[str, ...]:
    """Normalise one secret or many to a tuple of non-empty strings, longest
    first (so a secret that contains another is replaced whole)."""
    if secrets is None:
        return ()
    if isinstance(secrets, str):
        items: Iterable[Optional[str]] = (secrets,)
    else:
        items = secrets
    found = {s for s in items if isinstance(s, str) and s}
    return tuple(sorted(found, key=lambda s: (-len(s), s)))


def scrub(text: str, secrets: Secrets, placeholder: str = PLACEHOLDER) -> str:
    """Replace every secret in `text` with the placeholder."""
    for s in secret_list(secrets):
        if s in text:
            text = text.replace(s, placeholder)
    return text


def scrub_obj(obj: Any, secrets: Secrets, placeholder: str = PLACEHOLDER) -> Any:
    """`scrub` over every string inside a JSON value, keys too. A value with
    no secret in it comes back equal (lists and dicts are rebuilt; tuples
    become lists, as JSON would)."""
    found = secret_list(secrets)
    if not found:
        return obj
    if isinstance(obj, str):
        return scrub(obj, found, placeholder)
    if isinstance(obj, Mapping):
        return {scrub(str(k), found, placeholder): scrub_obj(v, found, placeholder)
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_obj(v, found, placeholder) for v in obj]
    return obj


class ScrubFilter(logging.Filter):
    """A logging filter that replaces secrets anywhere in a formatted record.

    `secrets` may be a string, a list, or a zero-argument callable returning
    either (read at log time, so a token loaded later is still covered).
    """

    def __init__(self, secrets: Union[Secrets, Callable[[], Secrets]],
                 placeholder: str = PLACEHOLDER) -> None:
        super().__init__()
        self._secrets = secrets
        self._placeholder = placeholder

    def _current(self) -> tuple[str, ...]:
        value = self._secrets() if callable(self._secrets) else self._secrets
        return secret_list(value)

    def filter(self, record: logging.LogRecord) -> bool:
        found = self._current()
        if not found:
            return True
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return True
        clean = scrub(message, found, self._placeholder)
        if clean != message:
            record.msg = clean
            record.args = ()
        return True


# --------------------------------------------------------------------------- #
# The investigation runtime's environment policy (its own module before the merge)
# --------------------------------------------------------------------------- #
#
# Environment policy: secret detection and redaction.
#
# Two halves:
#
# 1. Secrets (R1). A name pattern for variables that may hold credentials, and
#    a scan that finds any such variable's VALUE inside a message or record,
#    so contracts.py can refuse it and store/export never persist it (spec §6:
#    never put credentials in messages, prepared records, or logs).
#
# 2. The environment record of a preparation (R2; plan §1 Q5, decision D9):
#
#    material   the variables an adapter lists in its material-field policy
#               (e.g. NOUS_CAMPAIGN_PARENT, SPOTLIGHTS_*), by value, plus the
#               sha256 of every file such a variable or the adapter names
#               (model-config files). Part of the material digest.
#    observed   every variable with one of the prefixes the caller gives
#               (the runtime gives its agent hosts' own). Recorded for the
#               record only, NOT material: launch warns, and does not refuse,
#               when these differ from what was prepared (env_drift()).
#    secrets    variables named by the request (campaign `secrets:`), by
#               presence only.
#
#    Any secret-named variable (SECRET_NAME_RE) is recorded as "present" or
#    "absent" only -- never by value and never by hash (a hash of a short
#    token is guessable). A non-secret value that happens to contain a secret
#    value is recorded as "redacted".
#
# A secret value is never echoed: findings name the JSON path and the variable
# NAME only. Values shorter than MIN_SECRET_LEN are ignored, because short
# values ("1", "true") would match almost any payload.

SECRET_NAME_RE = re.compile(r"(?:^|_)\d*(KEY|TOKEN|SECRET|PASSWORD|AUTH)\d*(?:_|$)", re.IGNORECASE)
MIN_SECRET_LEN = 8


def is_secret_name(name: str) -> bool:
    return bool(SECRET_NAME_RE.search(name))


def secret_values(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """{name: value} for every secret-named variable with a long enough value."""
    env = os.environ if env is None else env
    return {k: v for k, v in env.items()
            if is_secret_name(k) and isinstance(v, str) and len(v) >= MIN_SECRET_LEN}


def _strings(obj: Any, path: str) -> Iterable[tuple[str, str]]:
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield f"{path}.<key>", str(k)
            yield from _strings(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            yield from _strings(v, f"{path}[{i}]")


def find_secret_values(obj: Any, env: Mapping[str, str] | None = None) -> list[str]:
    """Paths in obj whose string (or key) contains a secret value.

    Each finding is "<json path>: contains the value of $<NAME>"; the value
    itself is never included.
    """
    secrets = secret_values(env)
    if not secrets:
        return []
    out = []
    for path, s in _strings(obj, "$"):
        for name, value in secrets.items():
            if value in s:
                out.append(f"{path}: contains the value of ${name}")
    return out


def text_contains_secret(text: str, env: Mapping[str, str] | None = None) -> list[str]:
    """Names of secret variables whose value appears in text."""
    return sorted(n for n, v in secret_values(env).items() if v in text)


def redact(text: str, env: Mapping[str, str] | None = None) -> str:
    """Replace every secret value in text with [REDACTED:$NAME] (for logs)."""
    # Longest first, so a value that contains another is redacted whole.
    for name, value in sorted(secret_values(env).items(), key=lambda kv: -len(kv[1])):
        text = text.replace(value, f"[REDACTED:${name}]")
    return text


# --- preparation environment record (R2, D9) -------------------------------

PRESENT, ABSENT, REDACTED = "present", "absent", "redacted"


def _record_value(name: str, env: Mapping[str, str]) -> str | None:
    """How one variable is recorded: None (unset), present, redacted or the value."""
    if name not in env:
        return None
    if is_secret_name(name):
        return PRESENT
    v = env[name]
    if any(sv in v for sv in secret_values(env).values()):
        return REDACTED
    return v


def file_digest(path: str | os.PathLike | None) -> str:
    """'sha256:<hex>' of a file's bytes, or 'absent'. Contents are never stored."""
    if not path:
        return ABSENT
    p = os.path.expanduser(os.fspath(path))
    try:
        with open(p, "rb") as f:
            h = hashlib.sha256()
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError:
        return ABSENT
    return "sha256:" + h.hexdigest()


def env_record(env: Mapping[str, str] | None = None, *,
               material_vars: Iterable[str] = (),
               file_vars: Iterable[str] = (),
               files: Mapping[str, str] | None = None,
               secret_vars: Iterable[str] = (),
               observed_prefixes: Iterable[str] = ()) -> dict:
    """The preparation's environment record (see module docstring).

    material_vars   names whose value is material (unset -> null)
    file_vars       subset of names that point at a file; the file's digest
                    is material too (material.files["$NAME"])
    files           {label: path} of other material files (e.g. a
                    model-config file); digest only
    secret_vars     names recorded by presence only (campaign secrets:)

    Returns {"material": {"vars", "files"}, "observed": {...},
             "secrets": {...}}. Only "material" belongs in the digest.
    """
    env = os.environ if env is None else env
    material_vars = sorted(set(material_vars) | set(file_vars))
    mvars = {n: _record_value(n, env) for n in material_vars}
    mfiles = {f"${n}": file_digest(env.get(n)) for n in sorted(set(file_vars))}
    for label, path in sorted((files or {}).items()):
        mfiles[label] = file_digest(path)
    prefixes = tuple(observed_prefixes)
    observed = {n: _record_value(n, env) for n in sorted(env)
                if n.startswith(prefixes) and n not in mvars}
    secrets = {n: (PRESENT if n in env else ABSENT) for n in sorted(set(secret_vars))}
    return {"material": {"vars": mvars, "files": mfiles},
            "observed": observed, "secrets": secrets}


def env_drift(prepared: Mapping, env: Mapping[str, str] | None = None, *,
              exclude: Iterable[str] = (),
              observed_prefixes: Iterable[str] = ()) -> list[str]:
    """Warnings for observed (non-material) variables that changed since prepare.

    `prepared` is env_record(...)["observed"]; `exclude` is the material
    variable names (checked as material, not here). Never refuses (D9).
    Messages name the variable only, never a value.
    """
    env = os.environ if env is None else env
    prefixes = tuple(observed_prefixes)
    skip = set(exclude)
    now = {n: _record_value(n, env) for n in env
           if n.startswith(prefixes) and n not in skip}
    out = []
    for n in sorted(set(prepared) | set(now)):
        if n not in now and n in prepared and prepared[n] is not None:
            out.append(f"${n} was set at prepare and is now unset")
        elif n not in prepared:
            out.append(f"${n} is set now but was not at prepare")
        elif prepared[n] != now[n]:
            out.append(f"${n} changed since prepare")
    return out
