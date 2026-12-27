#!/usr/bin/env python3
"""Local check: no file about to leave this machine holds a real value.

The owner's rule (2026-12-04): nothing that reveals the real cluster goes into
the repo, not even as a digest. So the real values live only in the
workspace, and this script reads them from there each time it runs:

    name-map.yaml       every real name (the `real` side)
    cluster.yaml        the cluster ID, pools, namespaces, server labels,
                        InferencePools, EPP names and the versions in them,
                        the model, the GPU, the Prometheus and Kubernetes
                        hosts (and the domains they sit in), IP addresses,
                        and the shape: pod count per role, server count
    fact files          (rules/fitted.yaml, rules/approved/*.yaml,
                        baselines/<pool>/*.yaml, cost-models/<pool>.yaml)
                        their measurements (numbers with 4 or more
                        significant digits), dates, IPs and hosts

It then searches files and prints, for each hit, only the file, the line and
the kind of value (name, host, ip, model, gpu, epp, epp-version, shape,
measurement, date). It never prints a value. A file name that holds a value
is printed with the value replaced by <kind>.

    check_no_real_values.py [--workspace DIR] [PATH ...]
        Search the files given (a folder: every file under it), or, with
        none, every file git tracks in this checkout. .gz files are read
        unzipped.

    check_no_real_values.py [--workspace DIR] --pre-push REMOTE [URL]
        What git's pre-push hook runs. Reads the hook's lines on stdin and,
        for each ref pushed, searches every commit not yet on REMOTE: its
        message, the files it adds or changes, and the whole tree of the
        newest one.

    check_no_real_values.py --install-hook
        Write the pre-push hook (see below).

Exit 0: nothing found. Exit 1: a hit (the push stops). Exit 2: the check
could not run (no workspace, a bad file); the push stops too, since a check
that cannot run proves nothing.

How a value matches:
- Text values in any case. A value of 5 or more characters matches anywhere;
  a shorter one only as a whole word (not next to a letter or digit). The
  model is searched whole and by its parts (org, name, each word of the
  name), since a part alone can tell what runs. So is the GPU, but a common
  data center GPU (COMMON_GPUS, such as an H100, however it is written) is
  not searched: many clusters use one, and examples name them.
- Shape: a role (prefill, decode, ...) or "server" with its real count within
  a few words on the same line, either order ("prefill: N", "N decode
  pods"). Counts below 3 are skipped: they tell nothing.
- Dates: the date of a real check (a fact file names it on a line that says
  "recon", "observed", "verified", "measured", ...), also written without
  dashes, on a line that says it is a check too. The fact files also hold
  the dates of the owner's decisions, and tests use the same days; those
  say nothing about the cluster. --all-dates counts every real date, on
  any line.
- Measurements: a number token equal in value to a real one (1234.50 equals
  1234.5). Only numbers with 4 or more significant digits count, and not
  years, powers of two or common constants.

Install (once per clone; worktrees of a clone share it). The hook lives in
the clone's own hooks folder, which git does not track:

    .venv/bin/python scripts/check_no_real_values.py --install-hook

That writes `$(git rev-parse --git-common-dir)/hooks/pre-push` (the main
.git/hooks, also from a worktree). It refuses to replace a different hook
that is already there. The hook runs this script from the checkout being
pushed, with that checkout's .venv/bin/python (python3 when there is none).

When git's core.hooksPath points somewhere else (a managed hooks folder set
in the global git config), git runs the hooks there, not this one; `git
rev-parse --git-path hooks` then names that folder. This script never writes
there. The hook here runs only if the hook there chains the repo's own hooks
(a managed dispatcher usually does); --install-hook says when this applies.

The workspace is $ASCENDER_WORKSPACE, else the one folder under
~/ascender-workspaces that holds a cluster.yaml (--workspace overrides).

Only reads; the one write is the hook file, with --install-hook.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import re
import subprocess
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from detectors.core import facts  # noqa: E402
from detectors.core.scope import ROLES  # noqa: E402

import swap_names  # noqa: E402

KINDS = ("name", "host", "ip", "model", "gpu", "epp", "epp-version", "shape",
         "measurement", "date")

#: Words too common to tell anything, even when the workspace uses them.
GENERIC = frozenset({
    *ROLES, "prefill", "decode", "epp", "proxy", "router", "default", "app", "admin",
    "kube", "kubernetes", "vllm", "llm-d", "serving", "inference", "model", "models",
    "api", "http", "https", "localhost", "cluster", "pool", "prod", "production",
    "main", "test", "user", "token", "nvidia", "gpu",
    # model-name parts that are a format or a kind, not a name
    "fp8", "fp16", "bf16", "int8", "int4", "awq", "gptq", "instruct", "chat", "base",
    "hf", "it", "moe", "dense",
})

#: GPU name parts that are a size or a form, not the model.
_GPU_GENERIC_PART = re.compile(r"^(\d+gb|hbm\d*e?|sxm\d*|pcie|nvl\d*)$", re.I)

#: Common data center GPU products, by model (the owner's decision of
#: 2026-12-23, issue #504). Many clusters use the same few products, and the
#: code, docs and tests name them as examples, so a workspace whose gpu_type
#: is one of them says nothing about whose cluster it is. They are not
#: searched for. The list is the same for everyone: it is never built from a
#: workspace. A GPU that is not on it is still searched, whole and by parts.
COMMON_GPUS = frozenset({
    "t4", "v100", "a10", "a10g", "a30", "a40", "a100", "a800", "l4", "l20", "l40",
    "l40s", "h20", "h100", "h200", "h800", "gh200", "b100", "b200", "b300", "gb200",
    "gb300", "mi210", "mi250", "mi250x", "mi300a", "mi300x", "mi325x", "mi355x",
    "gaudi2", "gaudi3",
})

#: GPU name parts that name the vendor or the product line, not the model.
_GPU_VENDOR_PART = frozenset({"nvidia", "amd", "intel", "habana", "tesla", "instinct", "gpu"})

#: A memory size written without the B (`80G`, `80Gi`).
_GPU_SIZE = re.compile(r"^\d+(g|gi|gib)$", re.I)

#: Numbers that are common constants, not measurements.
_COMMON_NUMBERS = frozenset(Decimal(x).normalize() for x in (
    "1440", "10080", "604800", "2592000", "31536000", "65535", "3.1416", "3.14159",
    "99.95", "99.99", "99.999", "0.9995", "0.9999", "0.99999", "1.6449", "1.9600",
    "2.5758", "1.4826",
))

#: A real date counts only when it is the date of a check: the fact file says
#: so on its line, and so does the line searched. The fact files also hold
#: the dates of the owner's decisions, and tests use the same days; those
#: tell nothing about the cluster. --all-dates counts every real date.
CHECK_WORDS = re.compile(r"observ|recon|verif|measur|checked|replay|dossier|as recorded|"
                         r"on the cluster|seen on|captured", re.I)

#: ... unless the line is about a decision of ours, or the day someone last
#: read an upstream's code. Those days say nothing about any cluster, even
#: when they fall on a day the cluster was also checked, and even when a
#: check word sits beside them ("the owner approved the levels", "built",
#: "verified_on" of a pinned upstream setting). Owner's answer, 2026-12-04.
#: A date is still counted when the line has a check word and none of these.
NOT_A_CHECK = re.compile(r"\bowner\b|\bowner's\b|decision|decided|approv|"
                         r"\bbuilt\b|\bplan\b|\bupstream\b|\bpin(?:ned|s)?\b|"
                         r"locked (?:commit|version|setting)|the lock changes|"
                         r"verified_(?:on|against)|"
                         r"\bamendment\b|\bagreed\b|\baccepted\b", re.I)

_SHAPE_ROLE_GAP = 25   # characters (no digit, no newline) between role and count
_MIN_COUNT = 3
_MIN_SIG_DIGITS = 4
_SHORT = 5             # text values shorter than this match as whole words only

_NUMBER = re.compile(r"(?<![\w.])-?(\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)(?!\w|\.\d)")
_DATE = re.compile(r"(?<!\d)(20\d\d-[01]\d-[0-3]\d)(?!\d)")
_IPV4 = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d]|\.\d)")
_HOSTLIKE = re.compile(r"(?<![\w.-])((?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*[a-z])(?![\w-])", re.I)
_FILE_SUFFIX = re.compile(r"\.(ya?ml|json|jsonl|py|md|txt|gz|csv|html|sql|sh|log)$", re.I)


class CheckError(Exception):
    """The check cannot run."""


# --------------------------------------------------------------------------- #
# The real values, read from the workspace
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Needle:
    kind: str
    pattern: re.Pattern


@dataclass
class RealValues:
    needles: list[Needle]
    numbers: set[Decimal]
    all_dates: bool = False

    def __post_init__(self) -> None:
        # One pattern per kind (all values of the kind as alternatives, the
        # longest first), so a text is searched once per kind.
        by_kind: dict[str, list[str]] = {}
        for n in sorted(self.needles, key=lambda n: -len(n.pattern.pattern)):
            by_kind.setdefault(n.kind, []).append(n.pattern.pattern)
        self.patterns = {k: re.compile("|".join(f"(?:{p})" for p in ps), re.I)
                         for k, ps in by_kind.items()}

    def count(self) -> dict[str, int]:
        out = {k: 0 for k in KINDS}
        for n in self.needles:
            out[n.kind] += 1
        out["measurement"] = len(self.numbers)
        return {k: v for k, v in out.items() if v}


def _text_needle(kind: str, value: str) -> Optional[Needle]:
    value = value.strip()
    if len(value) < 3 or value.lower() in GENERIC:
        return None
    body = re.escape(value)
    if len(value) < _SHORT:
        body = rf"(?<![a-z0-9]){body}(?![a-z0-9])"
    return Needle(kind, re.compile(body, re.I))


def _ip_needle(ip: str) -> Needle:
    return Needle("ip", re.compile(rf"(?<![\d.]){re.escape(ip)}(?!\d|\.\d)"))


def _host_of(value: str) -> Optional[str]:
    """The host in a URL, a host:port or a bare host; None when there is none."""
    value = value.strip()
    if not value:
        return None
    host = urlsplit(value if "//" in value else "//" + value).hostname
    return host.lower() if host else None


def _domains(host: str) -> list[str]:
    """A host and every domain it sits in, down to two labels."""
    labels = host.split(".")
    return [".".join(labels[i:]) for i in range(max(len(labels) - 1, 1))]


def _is_ip(text: str) -> bool:
    return bool(re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", text))


def _sig_digits(d: Decimal) -> int:
    return len(d.as_tuple().digits) if d != 0 else 0


def _canon(token: str) -> Optional[Decimal]:
    try:
        d = abs(Decimal(token))
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d.normalize()


def _compact_date(d: Decimal) -> Optional[str]:
    """YYYY-MM-DD when a number is a date written without dashes."""
    if d != d.to_integral_value() or not 20000101 <= d <= 20991231:
        return None
    n = int(d)
    y, m, day = n // 10000, n // 100 % 100, n % 100
    return f"{y:04d}-{m:02d}-{day:02d}" if 1 <= m <= 12 and 1 <= day <= 31 else None


def _telling_number(d: Decimal) -> bool:
    if _sig_digits(d) < _MIN_SIG_DIGITS or d in _COMMON_NUMBERS:
        return False
    if d == d.to_integral_value():
        n = int(d)
        if 1900 <= n <= 2100 or (n & (n - 1) == 0):
            return False
    return True


def _strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def _shape_needles(role: str, count: int) -> list[Needle]:
    if count < _MIN_COUNT:
        return []
    word = rf"(?<![a-z0-9]){re.escape(role)}[a-z_]*"
    num = rf"(?<![\d.]){count}(?!\d|\.\d)"
    gap = rf"[^\d\n]{{0,{_SHAPE_ROLE_GAP}}}?"
    return [Needle("shape", re.compile(word + gap + num, re.I)),
            Needle("shape", re.compile(num + gap + word, re.I))]


def _epp_versions(name: str) -> list[str]:
    """The parts of an EPP name that look like a version (a digit in them)."""
    out = []
    for part in re.split(r"[-_]", name):
        if re.search(r"\d", part) and (len(part) >= 4 or re.search(r"[a-z]", part, re.I)
                                       and len(part) >= 3):
            out.append(part)
    return out


def _model_parts(model: str) -> list[str]:
    """The org, the name, and each part of the name that holds a letter
    (`org/Name-Big-fp8` -> org, Name-Big-fp8, Name, Big, fp8). A part with
    no letter (a version number) is too common to search alone."""
    out = [p for p in model.split("/") if p]
    last = out[-1] if out else ""
    out += [p for p in re.split(r"[-_]", last) if re.search(r"[a-z]", p, re.I)]
    return out


def _gpu_parts(gpu: str) -> list[str]:
    return [p for p in re.split(r"[-_\s/]+", gpu)
            if re.search(r"\d", p) and re.search(r"[a-z]", p, re.I) and len(p) >= 3
            and not _GPU_GENERIC_PART.match(p)]


def _common_gpu(text: str) -> bool:
    """Is `text` (a gpu_type, or a part of one) a common GPU product
    (COMMON_GPUS), however it is written: with or without the vendor, the
    memory size or the form (`NVIDIA-H100-80GB-HBM3`, `h100 sxm5`)?"""
    model = [p for p in re.split(r"[-_\s/]+", text.lower())
             if p and p not in _GPU_VENDOR_PART and not _GPU_GENERIC_PART.match(p)
             and not _GPU_SIZE.match(p)]
    return len(model) == 1 and model[0] in COMMON_GPUS


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise CheckError(f"{path.name}: cannot read it: {exc}") from exc


def real_values(workspace: Path, *, all_dates: bool = False) -> RealValues:
    """Every real value the workspace holds, as search patterns."""
    workspace = Path(workspace)
    cluster_file = workspace / "cluster.yaml"
    if not cluster_file.is_file():
        raise CheckError(f"no cluster.yaml in the workspace {workspace}")
    found: list[tuple[str, str]] = []          # (kind, text value)
    ips: set[str] = set()
    hosts: set[str] = set()
    dates: set[str] = set()
    numbers: set[Decimal] = set()
    needles: list[Needle] = []

    try:
        nm = swap_names.for_workspace(workspace)
    except swap_names.NameMapError as exc:
        raise CheckError(str(exc)) from exc
    for real in (nm.real_names if nm else []):
        found.append(("name", real))

    doc = _read_yaml(cluster_file)
    if not isinstance(doc, dict):
        raise CheckError("cluster.yaml is not a mapping")
    if isinstance(doc.get("cluster_id"), str):
        found.append(("name", doc["cluster_id"]))
    for section, key in (("prometheus", "url"), ("kubernetes", "server")):
        value = (doc.get(section) or {}).get(key) if isinstance(doc.get(section), dict) else None
        host = _host_of(value) if isinstance(value, str) else None
        if host:
            hosts.add(host)
    kube = doc.get("kubernetes") if isinstance(doc.get("kubernetes"), dict) else {}
    if isinstance(kube.get("context"), str):
        for part in re.split(r"[/:@]", kube["context"]):
            if "." in part and not _is_ip(part):
                hosts.add(part.lower())
            elif not part.isdigit():
                found.append(("name", part))
    for pool in doc.get("pools") or []:
        if not isinstance(pool, dict):
            continue
        for key in ("id", "namespace"):
            if isinstance(pool.get(key), str):
                found.append(("name", pool[key]))
        label = pool.get("server_label")
        if isinstance(label, dict) and isinstance(label.get("value"), str):
            found.append(("name", label["value"]))
        ips_ = pool.get("inference_pool")
        for ip_name in ([ips_] if isinstance(ips_, str) else ips_ or []):
            if isinstance(ip_name, str):
                found.append(("name", ip_name))
        model = pool.get("model")
        if isinstance(model, str):
            found.append(("model", model))
            found += [("model", p) for p in _model_parts(model)]
        gpu = pool.get("gpu_type")
        if isinstance(gpu, str) and not _common_gpu(gpu):
            found.append(("gpu", gpu))
            found += [("gpu", p) for p in _gpu_parts(gpu) if not _common_gpu(p)]
        servers = pool.get("expected_servers")
        if isinstance(servers, int) and not isinstance(servers, bool):
            needles += _shape_needles("server", servers)
        pods = pool.get("expected_pods")
        if isinstance(pods, dict):
            for role, n in pods.items():
                if isinstance(n, int) and not isinstance(n, bool):
                    needles += _shape_needles(str(role), n)
    for epp in doc.get("epps") or []:
        if not isinstance(epp, dict):
            continue
        if isinstance(epp.get("name"), str):
            found.append(("epp", epp["name"]))
            found += [("epp-version", v) for v in _epp_versions(epp["name"])]
        match = epp.get("match")
        if isinstance(match, dict) and isinstance(match.get("value"), str):
            found.append(("name", match["value"]))
        if isinstance(epp.get("since"), str):
            dates.update(_DATE.findall(epp["since"]))
    for s in _strings(doc):
        ips.update(m for m in _IPV4.findall(s))

    for path in facts.fact_files(workspace):
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CheckError(f"{path.relative_to(workspace)}: cannot read it: {exc}") from exc
        ips.update(_IPV4.findall(raw))
        for line in raw.splitlines():
            on_line = set(_DATE.findall(line))
            for tok in _NUMBER.findall(line):
                d = _canon(tok)
                if d is None:
                    continue
                if _compact_date(d):
                    on_line.add(_compact_date(d))
                elif _telling_number(d):
                    numbers.add(d)
            if all_dates or (CHECK_WORDS.search(line) and not NOT_A_CHECK.search(line)):
                dates.update(on_line)
        real_domains = {d for h in hosts for d in _domains(h)}
        for word in _HOSTLIKE.findall(raw):
            w = word.lower()
            if not _FILE_SUFFIX.search(w) and any(w == d or w.endswith("." + d)
                                                  for d in real_domains):
                hosts.add(w)

    for host in hosts:
        if _is_ip(host):
            ips.add(host)
            continue
        for d in _domains(host):
            found.append(("host", d))
    seen: set[tuple[str, str]] = set()
    for kind, value in found:
        key = (kind, value.strip().lower())
        if key in seen:
            continue
        seen.add(key)
        n = _text_needle(kind, value)
        if n is not None:
            needles.append(n)
    needles += [_ip_needle(ip) for ip in sorted(ips)]
    for d in sorted(dates):
        needles.append(Needle("date", re.compile(rf"(?<!\d){re.escape(d)}(?!\d)")))
        needles.append(Needle("date", re.compile(rf"(?<!\d){d.replace('-', '')}(?!\d)")))
    return RealValues(needles, numbers, all_dates=all_dates)


# --------------------------------------------------------------------------- #
# Searching
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Hit:
    where: str          # the file (masked), or "commit <sha>"
    line: int           # 0: in the file's name
    kind: str


def _spans(values: RealValues, text: str) -> list[tuple[int, int, str]]:
    out = []
    for kind, pattern in values.patterns.items():
        out += [(m.start(), m.end(), kind) for m in pattern.finditer(text)]
    if values.numbers:
        for m in _NUMBER.finditer(text):
            if _canon(m.group(1)) in values.numbers:
                out.append((m.start(1), m.end(1), "measurement"))
    return out


def mask(values: RealValues, text: str) -> str:
    """A text with every real value in it replaced by <kind>."""
    spans = sorted(_spans(values, text))
    out, at = [], 0
    for start, end, kind in spans:
        if start < at:
            continue
        out.append(text[at:start] + f"<{kind}>")
        at = end
    return "".join(out) + text[at:]


#: How many lines each way count as "beside" a date, for NOT_A_CHECK. A
#: sentence that names the decision often wraps, and a pinned upstream's
#: `verified_on` sits a line or two under what it pinned.
_NEAR_LINES = 3


def search_text(values: RealValues, where: str, text: str) -> list[Hit]:
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    hits = set()

    def _lines(first: int, last: int) -> str:
        first = max(first, 1)
        last = min(last, len(starts))
        end = starts[last] if last < len(starts) else len(text)
        return text[starts[first - 1]:end]

    for s, _e, kind in _spans(values, text):
        line = bisect.bisect_right(starts, s)
        if kind == "date" and not values.all_dates:
            if not CHECK_WORDS.search(_lines(line, line)):
                continue
            if NOT_A_CHECK.search(_lines(line - _NEAR_LINES, line + _NEAR_LINES)):
                continue
        hits.add(Hit(where, line, kind))
    return sorted(hits, key=lambda h: (h.line, h.kind))


def _decode(name: str, data: bytes) -> Optional[str]:
    if name.endswith(".gz"):
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError):
            return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def search_blob(values: RealValues, rel: str, data: bytes, prefix: str = "") -> list[Hit]:
    """Hits in a file's name and contents. The name printed is masked."""
    where = prefix + mask(values, rel)
    hits = [Hit(where, 0, k) for k in sorted({k for _s, _e, k in _spans(values, rel)})]
    text = _decode(rel, data)
    if text is not None:
        hits += search_text(values, where, text)
    return hits


def _git(repo: Path, *args: str, stdin: Optional[bytes] = None) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True,
                          check=False, timeout=600)
    if done.returncode != 0:
        raise CheckError(f"git {' '.join(args[:2])} failed: "
                         f"{done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout


def _toplevel(start: Path) -> Path:
    return Path(_git(start, "rev-parse", "--show-toplevel").decode().strip())


def search_paths(values: RealValues, paths: list[str], repo: Path) -> list[Hit]:
    hits: list[Hit] = []
    if not paths:
        top = _toplevel(repo)
        files = [top / p for p in _git(top, "ls-files", "-z").decode("utf-8").split("\0") if p]
        base = top
    else:
        files = []
        for p in map(Path, paths):
            if p.is_dir():
                files += sorted(f for f in p.rglob("*") if f.is_file() and ".git" not in f.parts)
            elif p.is_file():
                files.append(p)
            else:
                raise CheckError(f"not found: {mask(values, str(p))}")
        base = Path.cwd()
    for f in files:
        if not f.is_file():
            continue            # tracked, but deleted in the checkout
        try:
            rel = f.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            rel = str(f)
        hits += search_blob(values, rel, f.read_bytes())
    return hits


class _Blobs:
    """Reads git objects through one `git cat-file --batch`."""

    def __init__(self, repo: Path) -> None:
        self.proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def read(self, sha: str) -> bytes:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(sha.encode() + b"\n")
        self.proc.stdin.flush()
        header = self.proc.stdout.readline().split()
        if len(header) < 3:
            raise CheckError(f"git cannot read object {sha}")
        size = int(header[2])
        data = self.proc.stdout.read(size)
        self.proc.stdout.read(1)
        return data

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=60)
        if self.proc.stdout:
            self.proc.stdout.close()


ZERO = re.compile(r"^0+$")


def _tree_entries(repo: Path, args: list[str]) -> list[tuple[str, str]]:
    """(blob sha, path) from `git ls-tree -r -z` or `git diff-tree -r -z` output."""
    out = []
    raw = _git(repo, *args).decode("utf-8", errors="replace")
    if args[0] == "ls-tree":
        for entry in filter(None, raw.split("\0")):
            meta, path = entry.split("\t", 1)
            mode, typ, sha = meta.split()
            if typ == "blob":
                out.append((sha, path))
    else:
        parts = raw.split("\0")
        i = 0
        while i < len(parts) - 1:
            meta = parts[i]
            if not meta.startswith(":"):
                i += 1
                continue
            fields = meta[1:].split()
            new_sha, status = fields[3], fields[4]
            path = parts[i + 1]
            if status[0] in "AMTC" and not ZERO.match(new_sha):
                out.append((new_sha, path))
            i += 2
    return out


def search_push(values: RealValues, remote: str, lines: Iterable[str], repo: Path) -> list[Hit]:
    """What a pre-push hook sees: every commit not yet on the remote."""
    top = _toplevel(repo)
    hits: list[Hit] = []
    done_blobs: set[str] = set()
    blobs = _Blobs(top)
    try:
        for line in lines:
            fields = line.split()
            if len(fields) != 4:
                continue
            _lref, lsha, _rref, _rsha = fields
            if ZERO.match(lsha):
                continue        # a ref being deleted sends nothing
            not_on = [f"--remotes={remote}"] if remote else ["--remotes"]
            commits = _git(top, "rev-list", lsha, "--not", *not_on).decode().split()
            for i, sha in enumerate(commits):
                short = sha[:10]
                body = _git(top, "cat-file", "commit", sha).decode("utf-8", "replace")
                message = body.split("\n\n", 1)[1] if "\n\n" in body else ""
                hits += search_text(values, f"commit {short} message", message)
                if i == 0:
                    entries = _tree_entries(top, ["ls-tree", "-r", "-z", sha])
                else:
                    entries = _tree_entries(top, ["diff-tree", "-r", "-z", "--root",
                                                  "--no-renames", "--no-commit-id", sha])
                for blob, path in entries:
                    if blob in done_blobs:
                        continue
                    done_blobs.add(blob)
                    hits += search_blob(values, path, blobs.read(blob), prefix=f"{short}:")
    finally:
        blobs.close()
    return hits


# --------------------------------------------------------------------------- #
# The hook
# --------------------------------------------------------------------------- #


HOOK = """#!/bin/sh
# Ascender: no real value leaves this machine (scripts/check_no_real_values.py).
# Written by `check_no_real_values.py --install-hook`; not tracked by git.
top=$(git rev-parse --show-toplevel) || exit 1
script="$top/scripts/check_no_real_values.py"
py="$top/.venv/bin/python"
[ -x "$py" ] || py=python3
if [ ! -f "$script" ]; then
    echo "pre-push: $script is missing, so the real-value check cannot run; push stopped" >&2
    exit 1
fi
exec "$py" "$script" --pre-push "$@"
"""


def _abs(repo: Path, out: bytes) -> Path:
    path = Path(out.decode().strip())
    return path if path.is_absolute() else (repo / path)


def install_hook(repo: Path) -> int:
    hooks = _abs(repo, _git(repo, "rev-parse", "--git-common-dir")) / "hooks"
    used = _abs(repo, _git(repo, "rev-parse", "--git-path", "hooks"))
    if used.resolve() != hooks.resolve():
        print(f"note: git's core.hooksPath is {used}, so git runs the hooks there. The hook "
              f"written here runs only if the pre-push hook there chains the repo's own hooks")
    target = hooks / "pre-push"
    if target.exists():
        if target.read_text(encoding="utf-8", errors="replace") == HOOK:
            print(f"the hook is already installed: {target}")
            return 0
        print(f"{target} already holds a different hook; not replaced. Move it away, or "
              "call this script from it", file=sys.stderr)
        return 2
    hooks.mkdir(parents=True, exist_ok=True)
    target.write_text(HOOK, encoding="utf-8")
    target.chmod(0o755)
    print(f"installed {target}")
    return 0


# --------------------------------------------------------------------------- #


def report(hits: list[Hit], out=None) -> int:
    out = out or sys.stdout
    for h in hits:
        where = f"{h.where} (file name)" if h.line == 0 else f"{h.where}:{h.line}"
        print(f"{where}: {h.kind}", file=out)
    by_kind: dict[str, int] = {}
    files: set[str] = set()
    for h in hits:
        by_kind[h.kind] = by_kind.get(h.kind, 0) + 1
        files.add(h.where)
    if hits:
        kinds = ", ".join(f"{k} {by_kind[k]}" for k in KINDS if k in by_kind)
        print(f"{len(hits)} hit(s) in {len(files)} file(s): {kinds}", file=out)
        return 1
    print("no real value found", file=out)
    return 0


def main(argv: Optional[list[str]] = None, stdin=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--workspace", help="the workspace folder (default: found as Ascender "
                                        "finds it)")
    ap.add_argument("--pre-push", nargs="+", metavar=("REMOTE", "URL"),
                    help="run as git's pre-push hook: refs on stdin")
    ap.add_argument("--install-hook", action="store_true",
                    help="write the pre-push hook into git's hooks folder")
    ap.add_argument("--all-dates", action="store_true",
                    help="count every real date, not only on lines that say it is a check")
    ap.add_argument("paths", nargs="*")
    args = ap.parse_args(argv)
    repo = Path.cwd()
    if args.install_hook:
        try:
            return install_hook(repo)
        except CheckError as exc:
            print(f"cannot install the hook: {exc}", file=sys.stderr)
            return 2
    try:
        workspace = Path(args.workspace).expanduser() if args.workspace \
            else facts.only_workspace_to_read()
        values = real_values(workspace, all_dates=args.all_dates)
        if args.pre_push:
            hits = search_push(values, args.pre_push[0], stdin or sys.stdin, repo)
        else:
            hits = search_paths(values, args.paths, repo)
    except (CheckError, facts.FactsError) as exc:
        print(f"the real-value check cannot run: {exc}", file=sys.stderr)
        return 2
    return report(hits)


if __name__ == "__main__":
    sys.exit(main())
