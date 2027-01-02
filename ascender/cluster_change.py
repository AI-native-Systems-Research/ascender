"""Changing cluster.yaml with the owner's go.

The owner, 2026-12-02: "the agent should be able to change cluster.yaml with
my permission." Until then only the owner edited cluster.yaml, by hand, and
an answer such as `declare` on a pool-change item said "cluster.yaml is
yours to edit, nothing was changed": nothing showed the edit to make, and
nothing reminded the owner. Editing by hand stays allowed; the next run
reads the file as it is, as before.

    ascender cluster change draft --why TEXT --by WHO [--name N]
          [--add-inference-pool POOL=IP ...] [--set-inference-pool POOL=IP[,IP...] ...]
          [--add-pool ID=NAMESPACE[:IP] ...] [--set-server-label POOL=NAME=VALUE ...]
          [--set-epp-mode POOL=one|failover|active-active ...]
          [--set-epp NAME=POOL:ROLE[:SINCE] ...] [--retire-pool ID ...]
          [--set-ca-bundle PATH]
          [--set-cost-limit hours=H,dollars=D | --clear-cost-limit]
          [--set-loop-limits steps=N,captures=N]
          [--set-prometheus-url URL] [--set-kube-context NAME] [--set-kube-server URL]
          [--set-min-pause S]
          [--set-notify-command '["prog", "arg"]' | --clear-notify-command]
          [--set-helper-command '["prog", "arg"]' [--set-helper-folder PATH]
           | --clear-helper-command]
          | --file PROPOSED.yaml
    ascender cluster change approve NAME --digest D --who W --quote "the owner's words"
    ascender cluster change reject  NAME --digest D --who W [--note N]
    ascender cluster change list
    ascender cluster change show NAME

The same steps as `ascender rules change` (ascender/rules/change.py):

**1. Draft.** A proposed new cluster.yaml is written beside the workspace's
own, never over it: `cluster-changes/<name>/` holds `cluster.yaml` (the
whole proposed file), `cluster.diff` (a plain diff against the file now)
and `change.json` (`cluster-change/1`: the file's sha256 now and the
proposed one's, the edits asked, why, who drafted it, the explanation).
The edits are text patches of the owner's file, so its comments and order
stay; each is checked by reading the result back: it must load as exactly
the old file with those edits made, and it must load with the loader every
command uses (`scope.cluster_from_dict`). A draft that does not load is
refused, and nothing is written. With `--file` the whole proposed text is
given instead (for any other edit); it is checked the same way. The
draft's sha256 is over the two file digests, so any change to either file
makes another draft.

**2. Explain.** The draft says in plain words what changes, and what it
widens. A new namespace widens the daily reads (the snapshot records its
metrics from Prometheus, and, with the `kubernetes:` block, kubectl reads
its config and log tails): that is the owner's call under A6 (and A7), and
the explanation names each new read. Another Prometheus or Kubernetes
server, a new cost limit and a new notify command are named too. It also
says how each pool's questions change (a namespace that no longer counts
as holding several pools: its vLLM questions are scoped by the namespace
alone, and its GPU (DCGM) questions are asked again).

**3. The owner's go.** An inbox go card (`cluster-change`) with a short
code (the draft sha256's first 12 characters). In chat the owner says yes
in their own words, and the agent passes the code itself with `--digest`:
`ascender inbox answer ITEM --choice go --digest D --who W --quote "<the
owner's reply>"`, or `ascender cluster change approve NAME --digest D --who
W --quote "..."`. The owner's words need not hold the code (issue #418). A
go in chat without `--digest` still needs it in the words. Or one click on
the page, or an answer file with `choice: go` and `code:`. What the owner wrote is recorded word for word in the event. A go on a card is never given by
the agent, the tick or Ascender, and is always refused in an unattended
session (ASCENDER_UNATTENDED), even from an answer file: the item stays
answered for an attended session. (A change the daily check detected is
another path: step 6.)

**4. Apply.** On a valid go, every check runs before the first write:
cluster.yaml is still the file the draft was made from (else: draft
again); the proposed file is still what was drafted; it still loads. Then
a dated copy of the old file (`cluster.yaml.bak-<day>-<name>`), the new
file (atomic), and a `cluster-yaml-changed` event: who, when, the source,
the owner's words, both files' sha256 and the draft's. Reject writes
`cluster-change-rejected` and changes no file.

**5. Pool-change answers make the edit.** `declare`, `retire` or `fix` on a
pool-change item (ascender.cases.change_answers) is the owner's go on the
edit it names (owner, 2026-12-03: cluster.yaml "should be able to update
from inbox items in the UI"): `apply_pool_change` drafts it with no card
and writes it at once (`apply_owner`), with the same checks and backup. An
answer file read unattended makes it under the standing rule when the rule
covers cluster changes; otherwise it is drafted with its go card, as
before. A case the item does not say enough for (a fix with no pool named)
says what to give.

**6. Detected changes are picked up.** Under the standing rule's
`cluster-change` step (owner, 2026-12-03: "I want all detected cluster
changes picked up automatically"), `ascender cluster pick-up`
(ascender/cluster_pickup.py) drafts each detected change it can tell with
no card and writes it with `apply_under_rule`: the event's source is
`standing-rule`, its who `ascender`, and it names the rule's on-event. It
may run unattended. A pool in a namespace no pool is in is never put in
this way: that widens the daily reads, so the owner is asked first
(issue #423). `apply_under_rule` refuses any draft whose proposed file adds
such a namespace, also one made with `--file`.

**7. The standing rule's limits.** `--set-cost-limit` writes
`guide.free_run_limit` (either part, or both; the parts given replace the
whole limit), `--clear-cost-limit` takes it out (every simulator run then
asks), and `--set-loop-limits` writes `guide.loop_limits` (a part left out
takes its default; standing_rule.LOOP_DEFAULTS). The numbers are checked
the way standing_rule reads them, so a draft never writes a limit that
would read as "no limit" or "no loop". The local page's Standing rule tab
drafts these, and the owner's go is the same `cluster-change` card.

**8. What Ascender reads from, and the notify command** (issue #34).
`--set-prometheus-url URL` writes `prometheus.url`, `--set-kube-context
NAME` and `--set-kube-server URL` write `kubernetes.context` and
`kubernetes.server` (the block needs both, so the first time give both),
`--set-min-pause S` writes `prometheus.min_pause_s`, the shortest pause
between Prometheus requests the owner allows a `--pause` to ask for (0 up
to the default, ascender.recorder.pace), `--set-max-parallel N` writes
`prometheus.max_parallel_requests`, the most Prometheus requests open at
once (1 up to the hard limit in ascender.recorder.pace; missing means 1),
`--set-notify-command '["prog", "arg"]'` writes `guide.notify_command`
(an argv list, checked the way ascender.notify reads it, so a draft never
writes a command that is then refused), and `--clear-notify-command`
takes it out. `--set-helper-command '["prog", "arg"]'` writes
`guide.helper_command`, the agent the local page's helper bot runs (checked
the same way), `--set-helper-folder PATH` writes `guide.helper_folder`,
the folder it runs in, and `--clear-helper-command` takes both out. Each
widens what Ascender reads or runs, so the card says so. These are the owner's alone (OWNER_ONLY_OPS): the standing rule
never applies them (apply_under_rule refuses, by the draft's ops and by
what the files say, OWNER_ONLY_KEYS, so a `--file` draft is held too),
and the go is always the `cluster-change` card. The local page's Config tab drafts every edit here.

Every step is safe to run twice.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import textwrap
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import inbox, ledger, unattended
from ascender.namespace_reads import KUBE_READS, PROM_READS  # what a new namespace adds (A6, A7)
from ascender.recorder import pace
from detectors.core import files, scope

SCHEMA = "cluster-change/1"
ROOT = "cluster-changes"
ITEM_KIND = "cluster-change"
DRAFTED = "cluster-change-drafted"
CHANGED = "cluster-yaml-changed"
REJECTED = "cluster-change-rejected"
CREATED_BY = "ascender cluster change"
CODE_LEN = 12
#: The source of a change made under the owner's standing rule
#: (standing_rule.SOURCE; a test holds them equal).
RULE_SOURCE = "standing-rule"
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FLOW = re.compile(r"^(\s*)-\s*(\{.*\})\s*(#.*)?$")
_TOP_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:")
OPS = ("add_inference_pool", "set_inference_pool", "add_pool", "set_server_label",
       "set_epp_mode", "set_epp", "retire_pool", "set_ca_bundle", "set_cost_limit",
       "clear_cost_limit", "set_loop_limits", "set_prometheus_url", "set_kube_context",
       "set_kube_server", "set_notify_command", "clear_notify_command",
       "set_helper_command", "set_helper_folder", "clear_helper_command", "set_min_pause",
       "set_max_parallel")
#: Edits only the owner's go applies (step 8): another server to read, or a
#: program to run on the owner's machine. The standing rule never does.
OWNER_ONLY_OPS = ("set_prometheus_url", "set_kube_context", "set_kube_server",
                  "set_notify_command", "clear_notify_command",
                  "set_helper_command", "set_helper_folder", "clear_helper_command",
                  "set_min_pause", "set_max_parallel")
KUBE = "kubernetes"
NOTIFY_KEY = "notify_command"
#: The local page's helper bot (ascender.ui.helper.COMMAND_KEY, FOLDER_KEY;
#: a test holds them equal).
HELPER_KEY = "helper_command"
HELPER_FOLDER_KEY = "helper_folder"
_URL = re.compile(r"^https?://[^\s/?#]+[^\s]*$")
#: Where the standing rule reads its limits (standing_rule.LIMIT_SECTION,
#: LIMIT_KEY, LOOP_KEY; a test holds them equal).
GUIDE = "guide"
COST_KEY = "free_run_limit"
LOOP_KEY = "loop_limits"
COST_PARTS = ("hours", "dollars")
LOOP_PARTS = ("steps", "captures")
#: Where the owner-only edits land in cluster.yaml. The standing rule
#: compares these between the file and the draft too, so a draft made from
#: a whole file (`--file`, no ops) cannot carry one past it.
OWNER_ONLY_KEYS = (("prometheus", "url"), (KUBE,), (GUIDE, NOTIFY_KEY), (GUIDE, HELPER_KEY),
                   (GUIDE, HELPER_FOLDER_KEY), ("prometheus", pace.MIN_PAUSE_KEY),
                   ("prometheus", pace.MAX_PARALLEL_KEY))
FILE_WORDS = "The proposed cluster.yaml is the whole file given with --file."


class ClusterChangeError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_of(base_sha256: str, new_sha256: str) -> str:
    """The draft's sha256: over the file it is drafted from and the file it
    proposes, so a change to either is another draft."""
    text = json.dumps({"schema": SCHEMA, "base_sha256": base_sha256,
                       "new_sha256": new_sha256}, sort_keys=True, separators=(",", ":"))
    return _sha(text.encode("utf-8"))


def _plain(x: Any) -> Any:
    """JSON-ready, the way a file reads back (dates as text)."""
    return json.loads(json.dumps(x, default=str))


def folder(ws: Path, name: str) -> Path:
    if not _NAME.match(str(name or "")):
        raise ClusterChangeError(f"{name!r} is not a draft name (lowercase letters, digits, "
                                 "dashes, at most 63)")
    return Path(ws) / ROOT / name


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).resolve().relative_to(Path(ws).resolve()).as_posix()
    except ValueError:
        return str(p)


def _events(ws: Path) -> list[dict[str, Any]]:
    return ledger.read(ledger.workspace_events(ws))


def _flow(value: Any) -> str:
    """A value as one line of YAML flow text (strings that would read as a
    date or a number are quoted)."""
    text = yaml.safe_dump(value, default_flow_style=True, allow_unicode=True,
                          sort_keys=False).strip()
    if text.endswith("\n..."):
        text = text[:-4].strip()
    if "\n" in text:
        raise ClusterChangeError(f"{value!r} does not fit on one line")
    return text


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _content(line: str) -> bool:
    s = line.strip()
    return bool(s) and not s.startswith("#")


def _split_comment(text: str) -> tuple[str, str]:
    """(value, comment) of the rest of a `key: value  # comment` line; a `#`
    inside quotes or right after a non-space is not a comment."""
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip(), text[i:]
    return text.rstrip(), ""


def _section(lines: list[str], key: str) -> tuple[int, int]:
    """(start, end) of a top-level `key:` section: its own line, and the
    first top-level line after it (or the end)."""
    start = next((i for i, l in enumerate(lines) if re.match(rf"^{re.escape(key)}\s*:", l)),
                 None)
    if start is None:
        raise ClusterChangeError(f"cluster.yaml has no top-level `{key}:`")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if _content(lines[i]) and _indent(lines[i]) == 0 and not lines[i].startswith("-"):
            end = i
            break
    return start, end


def _last_content(lines: list[str], start: int, end: int) -> int:
    return max((i for i in range(start, end) if _content(lines[i])), default=start)


# --------------------------------------------------------------------------- #
# The edits, on the parsed file and on its text
# --------------------------------------------------------------------------- #


def _pool_ids(doc: Mapping[str, Any]) -> list[str]:
    return [str(p.get("id")) for p in doc.get("pools") or [] if isinstance(p, Mapping)]


def _pool_of(doc: Mapping[str, Any], pid: str) -> dict[str, Any]:
    for p in doc.get("pools") or []:
        if isinstance(p, Mapping) and str(p.get("id")) == pid:
            return p  # type: ignore[return-value]
    raise ClusterChangeError(f"pool {pid!r} is not in cluster.yaml (declared: "
                             f"{_pool_ids(doc)})")


def _ips(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _ip_value(ips: Sequence[str]) -> Any:
    return ips[0] if len(ips) == 1 else list(ips)


def parse_ops(*, add_inference_pool: Sequence[str] = (), set_inference_pool: Sequence[str] = (),
              add_pool: Sequence[str] = (), set_server_label: Sequence[str] = (),
              set_epp: Sequence[str] = (), retire_pool: Sequence[str] = (),
              set_ca_bundle: Optional[str] = None,
              set_epp_mode: Sequence[str] = (), set_cost_limit: Optional[str] = None,
              clear_cost_limit: bool = False,
              set_loop_limits: Optional[str] = None,
              set_prometheus_url: Optional[str] = None,
              set_kube_context: Optional[str] = None,
              set_kube_server: Optional[str] = None,
              set_min_pause: Any = None,
              set_max_parallel: Any = None,
              set_notify_command: Any = None,
              clear_notify_command: bool = False,
              set_helper_command: Any = None,
              set_helper_folder: Optional[str] = None,
              clear_helper_command: bool = False) -> list[dict[str, Any]]:
    """The command line's edits as op dicts, in a fixed order (pools first,
    then their InferencePools and labels, then EPPs, then retirements, then
    the Prometheus server and CA file, then Kubernetes, then the standing
    rule's limits, then the notify command, then the helper bot).
    `set_notify_command` and `set_helper_command`: a list, or its JSON text
    (the command line's form)."""
    ops: list[dict[str, Any]] = []

    def two(text: str, flag: str, what: str) -> tuple[str, str]:
        a, sep, b = str(text).partition("=")
        if not sep or not a.strip() or not b.strip():
            raise ClusterChangeError(f"{flag} {text!r}: write {what}")
        return a.strip(), b.strip()

    for t in add_pool:
        pid, rest = two(t, "--add-pool", "ID=NAMESPACE or ID=NAMESPACE:INFERENCEPOOL")
        ns, _, ip = rest.partition(":")
        ops.append({"op": "add_pool", "pool": pid, "namespace": ns.strip(),
                    "inference_pool": ip.strip() or None})
    for t in add_inference_pool:
        pid, ip = two(t, "--add-inference-pool", "POOL=INFERENCEPOOL")
        ops.append({"op": "add_inference_pool", "pool": pid, "inference_pool": ip})
    for t in set_inference_pool:
        pid, ips = two(t, "--set-inference-pool", "POOL=INFERENCEPOOL[,INFERENCEPOOL...]")
        names = [x.strip() for x in ips.split(",") if x.strip()]
        ops.append({"op": "set_inference_pool", "pool": pid, "inference_pools": names})
    for t in set_server_label:
        pid, rest = two(t, "--set-server-label", "POOL=LABEL=VALUE")
        name, value = two(rest, "--set-server-label", "POOL=LABEL=VALUE")
        ops.append({"op": "set_server_label", "pool": pid, "name": name, "value": value})
    for t in set_epp_mode:
        pid, mode = two(t, "--set-epp-mode", "POOL=" + "|".join(scope.EPP_MODES))
        ops.append({"op": "set_epp_mode", "pool": pid, "mode": _epp_mode(mode)})
    for t in set_epp:
        name, rest = two(t, "--set-epp", "NAME=POOL:ROLE or NAME=POOL:ROLE:SINCE")
        parts = rest.split(":")
        if len(parts) not in (2, 3) or not all(p.strip() for p in parts):
            raise ClusterChangeError(f"--set-epp {t!r}: write NAME=POOL:ROLE[:SINCE]")
        since = parts[2].strip() if len(parts) == 3 else None
        if since is not None and since.lower() in ("none", "null"):
            since = None
        if since is not None and not _DAY.match(since):
            raise ClusterChangeError(f"--set-epp {t!r}: SINCE is a day, YYYY-MM-DD")
        ops.append({"op": "set_epp", "name": name, "pool": parts[0].strip(),
                    "role": parts[1].strip(), "since": since})
    for pid in retire_pool:
        ops.append({"op": "retire_pool", "pool": str(pid).strip()})
    if set_prometheus_url is not None:
        ops.append({"op": "set_prometheus_url",
                    "url": url_value(set_prometheus_url, "--set-prometheus-url")})
    if set_ca_bundle is not None:
        ops.append({"op": "set_ca_bundle", "path": ca_bundle_path(set_ca_bundle)})
    if set_kube_context is not None:
        ops.append({"op": "set_kube_context", "context": kube_context_value(set_kube_context)})
    if set_kube_server is not None:
        ops.append({"op": "set_kube_server",
                    "server": url_value(set_kube_server, "--set-kube-server").rstrip("/")})
    if set_min_pause is not None:
        ops.append({"op": "set_min_pause", "seconds": min_pause_value(set_min_pause)})
    if set_max_parallel is not None:
        ops.append({"op": "set_max_parallel", "requests": max_parallel_value(set_max_parallel)})
    if set_cost_limit is not None and clear_cost_limit:
        raise ClusterChangeError("--set-cost-limit and --clear-cost-limit: give one of the two")
    if set_cost_limit is not None:
        ops.append({"op": "set_cost_limit", "limit": cost_limit_value(set_cost_limit)})
    if clear_cost_limit:
        ops.append({"op": "clear_cost_limit"})
    if set_loop_limits is not None:
        ops.append({"op": "set_loop_limits", "limits": loop_limits_value(set_loop_limits)})
    if set_notify_command is not None and clear_notify_command:
        raise ClusterChangeError("--set-notify-command and --clear-notify-command: give one of "
                                 "the two")
    if set_notify_command is not None:
        ops.append({"op": "set_notify_command",
                    "argv": notify_command_value(set_notify_command)})
    if clear_notify_command:
        ops.append({"op": "clear_notify_command"})
    if clear_helper_command and (set_helper_command is not None or set_helper_folder is not None):
        raise ClusterChangeError("--clear-helper-command takes the helper out: give it alone, "
                                 "or give --set-helper-command and --set-helper-folder")
    if set_helper_command is not None:
        ops.append({"op": "set_helper_command",
                    "argv": helper_command_value(set_helper_command)})
    if set_helper_folder is not None:
        ops.append({"op": "set_helper_folder", "path": helper_folder_value(set_helper_folder)})
    if clear_helper_command:
        ops.append({"op": "clear_helper_command"})
    return ops


def min_pause_value(text: Any) -> float:
    """prometheus.min_pause_s: seconds, 0 up to the default pause."""
    try:
        return pace.min_pause_value(text)
    except pace.PaceError as exc:
        raise ClusterChangeError(str(exc)) from None


def max_parallel_value(text: Any) -> int:
    """prometheus.max_parallel_requests: 1 up to the hard limit."""
    try:
        return pace.max_parallel_value(text)
    except pace.PaceError as exc:
        raise ClusterChangeError(str(exc)) from None


def _check_parallel(doc: Mapping[str, Any], so: str) -> None:
    """Refuse a proposed cluster.yaml whose prometheus.max_parallel_requests
    is out of range: a whole file (`--file`) has no edit that checks it."""
    try:
        pace.max_parallel(doc.get("prometheus"))
    except pace.PaceError as exc:
        raise ClusterChangeError(f"the proposed cluster.yaml is refused, so {so}: {exc}") from None


def _said_parallel(v: Any) -> str:
    """prometheus.max_parallel_requests in words, for the card."""
    if v is None:
        return "1 (the default)"
    return str(v) if isinstance(v, int) and not isinstance(v, bool) else repr(v)


def url_value(text: Any, flag: str) -> str:
    """An http(s) URL with a host and no spaces."""
    url = str(text or "").strip()
    if not _URL.match(url):
        raise ClusterChangeError(f"{flag} {text!r}: give a URL such as https://host[:port]")
    return url


def kube_context_value(text: Any) -> str:
    """A kubeconfig context name, as the collector takes it (kube.CONTEXT)."""
    from ascender.collect import kube
    ctx = str(text or "").strip()
    if not kube.CONTEXT.match(ctx):
        raise ClusterChangeError(f"--set-kube-context {text!r}: not a plain context name")
    return ctx


def notify_command_value(value: Any) -> list[str]:
    """The notify command as an argv list: a list, or its JSON text. Checked
    as ascender.notify reads it, so a draft never writes one it refuses."""
    from ascender import notify
    argv = value
    if isinstance(value, str):
        try:
            argv = json.loads(value)
        except ValueError:
            raise ClusterChangeError("--set-notify-command: give the command as a JSON list, "
                                     "such as '[\"notify-send\", \"Ascender\"]' (no shell "
                                     "line)") from None
    problem = notify.check_argv(argv, where="the notify command")
    if problem:
        raise ClusterChangeError(problem)
    return [str(a) for a in argv]


def _parts(text: Any, flag: str, parts: Sequence[str]) -> dict[str, str]:
    """`a=1,b=2` as {"a": "1", "b": "2"}: only `parts`, each once, at least one."""
    out: dict[str, str] = {}
    example = ",".join(f"{p}=N" for p in parts)
    for bit in str(text or "").split(","):
        if not bit.strip():
            continue
        k, sep, v = bit.partition("=")
        k, v = k.strip(), v.strip()
        if not sep or not k or not v:
            raise ClusterChangeError(f"{flag} {text!r}: write {example}")
        if k not in parts:
            raise ClusterChangeError(f"{flag} {text!r}: {k!r} is not one of "
                                     f"{', '.join(parts)}")
        if k in out:
            raise ClusterChangeError(f"{flag} {text!r}: {k} is given twice")
        out[k] = v
    if not out:
        raise ClusterChangeError(f"{flag} needs at least one part: {example}")
    return out


def helper_command_value(value: Any) -> list[str]:
    """The helper bot's command as an argv list: a list, or its JSON text.
    Checked as ascender.ui.helper reads it (the notify command's rules)."""
    from ascender import notify
    argv = value
    if isinstance(value, str):
        try:
            argv = json.loads(value)
        except ValueError:
            raise ClusterChangeError("--set-helper-command: give the command as a JSON list, "
                                     "such as '[\"claude\", \"-p\"]' (no shell line)") from None
    problem = notify.check_argv(argv, where=f"the helper command ({GUIDE}.{HELPER_KEY})")
    if problem:
        raise ClusterChangeError(problem)
    return [str(a) for a in argv]


def helper_folder_value(path: Any) -> str:
    """The helper's folder: a full path (~ expanded) to a folder that is
    there. The agent runs in it, with that folder's own guards."""
    text = str(path or "").strip()
    if not text:
        raise ClusterChangeError("--set-helper-folder needs the folder's path")
    p = Path(text).expanduser()
    if not p.is_absolute():
        raise ClusterChangeError(f"--set-helper-folder {text!r}: give the full path")
    if not p.is_dir():
        raise ClusterChangeError(f"--set-helper-folder {text!r}: not a folder")
    return str(p)


def cost_limit_value(text: Any) -> dict[str, Any]:
    """`hours=H,dollars=D` (either or both) as the cost limit's mapping:
    numbers of 0 or more (standing_rule.cost_limit reads anything else as
    no limit, so it is refused here)."""
    import math
    out: dict[str, Any] = {}
    for k, v in _parts(text, "--set-cost-limit", COST_PARTS).items():
        try:
            n: Any = int(v) if re.fullmatch(r"\d+", v) else float(v)
        except ValueError:
            raise ClusterChangeError(f"--set-cost-limit: {k} is {v!r}; give a number of 0 or "
                                     "more") from None
        if not math.isfinite(n) or n < 0:
            raise ClusterChangeError(f"--set-cost-limit: {k} is {v!r}; give a number of 0 or "
                                     "more")
        out[k] = n
    return {k: out[k] for k in COST_PARTS if k in out}


def loop_limits_value(text: Any) -> dict[str, Any]:
    """`steps=N,captures=N` (either or both) as the loop limits' mapping:
    whole numbers of 0 or more (standing_rule.loop_limits reads anything
    else as no loop). A part left out takes its default."""
    out: dict[str, Any] = {}
    for k, v in _parts(text, "--set-loop-limits", LOOP_PARTS).items():
        if not re.fullmatch(r"\d+", v):
            raise ClusterChangeError(f"--set-loop-limits: {k} is {v!r}; give a whole number "
                                     "of 0 or more")
        out[k] = int(v)
    return {k: out[k] for k in LOOP_PARTS if k in out}


def _guide_of(out: dict[str, Any], *, make: bool) -> Optional[dict[str, Any]]:
    g = out.get(GUIDE)
    if g is None:
        if not make:
            return None
        g = out[GUIDE] = {}
    if not isinstance(g, dict):
        raise ClusterChangeError(f"cluster.yaml's {GUIDE}: is not a mapping; edit it by hand, "
                                 "or draft the whole file with --file")
    return g


def _epp_mode(mode: Any) -> str:
    m = str(mode or "").strip()
    if m not in scope.EPP_MODES:
        raise ClusterChangeError(f"epp_mode {mode!r}: it must be one of "
                                 f"{', '.join(scope.EPP_MODES)}")
    return m


def ca_bundle_path(path: str) -> str:
    """The CA file's full path (~ expanded, absolute). Refused unless it is
    a file of PEM certificates: a wrong ca_bundle fails every request."""
    from ascender import cluster_discover
    if not str(path or "").strip():
        raise ClusterChangeError("--set-ca-bundle needs the CA file's path")
    try:
        return cluster_discover.ca_bundle_path(str(path))
    except cluster_discover.DiscoverError as exc:
        raise ClusterChangeError(f"--set-ca-bundle: {exc}") from None


def apply_to_doc(doc: Any, ops: Sequence[Mapping[str, Any]], *, whole: bool = True
                 ) -> dict[str, Any]:
    """What the file must read as after the edits (a copy; `doc` is not
    changed). The text patch is checked against this. `whole`: these are
    all the edits, so the result is checked as a whole too (patch_text
    applies them one at a time with False)."""
    out = _plain(doc or {})
    for op in ops:
        kind = op.get("op")
        if kind == "add_pool":
            if op["pool"] in _pool_ids(out):
                raise ClusterChangeError(f"pool {op['pool']!r} is already declared")
            p: dict[str, Any] = {"id": op["pool"], "namespace": op["namespace"]}
            if op.get("inference_pool"):
                p["inference_pool"] = op["inference_pool"]
            out.setdefault("pools", []).append(p)
        elif kind == "add_inference_pool":
            p = _pool_of(out, op["pool"])
            have = _ips(p.get("inference_pool"))
            if op["inference_pool"] in have:
                raise ClusterChangeError(f"pool {op['pool']} already declares InferencePool "
                                         f"{op['inference_pool']}")
            p["inference_pool"] = _ip_value(have + [op["inference_pool"]])
        elif kind == "set_inference_pool":
            p = _pool_of(out, op["pool"])
            if not op["inference_pools"]:
                raise ClusterChangeError("--set-inference-pool needs at least one name")
            p["inference_pool"] = _ip_value(op["inference_pools"])
        elif kind == "set_server_label":
            p = _pool_of(out, op["pool"])
            p["server_label"] = {"name": op["name"], "value": op["value"]}
        elif kind == "set_epp_mode":
            p = _pool_of(out, op["pool"])
            p["epp_mode"] = _epp_mode(op["mode"])
        elif kind == "set_epp":
            _pool_of(out, op["pool"])
            epps = out.setdefault("epps", [])
            if not isinstance(epps, list):
                raise ClusterChangeError("cluster.yaml's epps is not a list")
            hit = [e for e in epps if isinstance(e, Mapping) and e.get("name") == op["name"]]
            if hit:
                hit[0].update(pool=op["pool"], role=op["role"])
                if op.get("since") is not None or "since" in hit[0]:
                    hit[0]["since"] = op.get("since")
            else:
                epps.append({"name": op["name"], "pool": op["pool"], "role": op["role"],
                             "since": op.get("since")})
        elif kind == "set_ca_bundle":
            prom = out.get("prometheus")
            if not isinstance(prom, Mapping):
                raise ClusterChangeError("cluster.yaml has no prometheus: block to add "
                                         "ca_bundle to")
            prom["ca_bundle"] = ca_bundle_path(op["path"])
        elif kind == "set_cost_limit":
            if not op.get("limit"):
                raise ClusterChangeError("--set-cost-limit needs hours, dollars or both")
            _guide_of(out, make=True)[COST_KEY] = dict(op["limit"])
        elif kind == "clear_cost_limit":
            g = _guide_of(out, make=False)
            if g is None or COST_KEY not in g:
                raise ClusterChangeError("there is no cost limit to clear (cluster.yaml has no "
                                         f"{GUIDE}.{COST_KEY})")
            del g[COST_KEY]
            if not g:
                del out[GUIDE]
        elif kind == "set_loop_limits":
            if not op.get("limits"):
                raise ClusterChangeError("--set-loop-limits needs steps, captures or both")
            _guide_of(out, make=True)[LOOP_KEY] = dict(op["limits"])
        elif kind == "set_prometheus_url":
            prom = out.setdefault("prometheus", {})
            if not isinstance(prom, dict):
                raise ClusterChangeError("cluster.yaml's prometheus: is not a mapping")
            prom["url"] = url_value(op["url"], "--set-prometheus-url")
        elif kind == "set_min_pause":
            prom = out.setdefault("prometheus", {})
            if not isinstance(prom, dict):
                raise ClusterChangeError("cluster.yaml's prometheus: is not a mapping")
            prom[pace.MIN_PAUSE_KEY] = min_pause_value(op["seconds"])
        elif kind == "set_max_parallel":
            prom = out.setdefault("prometheus", {})
            if not isinstance(prom, dict):
                raise ClusterChangeError("cluster.yaml's prometheus: is not a mapping")
            prom[pace.MAX_PARALLEL_KEY] = max_parallel_value(op["requests"])
        elif kind in ("set_kube_context", "set_kube_server"):
            k = out.setdefault(KUBE, {})
            if not isinstance(k, dict):
                raise ClusterChangeError(f"cluster.yaml's {KUBE}: is not a mapping; edit it by "
                                         "hand, or draft the whole file with --file")
            if kind == "set_kube_context":
                k["context"] = kube_context_value(op["context"])
            else:
                k["server"] = url_value(op["server"], "--set-kube-server").rstrip("/")
        elif kind == "set_notify_command":
            _guide_of(out, make=True)[NOTIFY_KEY] = notify_command_value(op["argv"])
        elif kind == "clear_notify_command":
            g = _guide_of(out, make=False)
            if g is None or NOTIFY_KEY not in g:
                raise ClusterChangeError("there is no notify command to clear (cluster.yaml has "
                                         f"no {GUIDE}.{NOTIFY_KEY})")
            del g[NOTIFY_KEY]
            if not g:
                del out[GUIDE]
        elif kind == "set_helper_command":
            _guide_of(out, make=True)[HELPER_KEY] = helper_command_value(op["argv"])
        elif kind == "set_helper_folder":
            _guide_of(out, make=True)[HELPER_FOLDER_KEY] = helper_folder_value(op["path"])
        elif kind == "clear_helper_command":
            g = _guide_of(out, make=False)
            if g is None or not (HELPER_KEY in g or HELPER_FOLDER_KEY in g):
                raise ClusterChangeError("there is no helper command to clear (cluster.yaml has "
                                         f"no {GUIDE}.{HELPER_KEY})")
            g.pop(HELPER_KEY, None)
            g.pop(HELPER_FOLDER_KEY, None)
            if not g:
                del out[GUIDE]
        elif kind == "retire_pool":
            _pool_of(out, op["pool"])
            out["pools"] = [p for p in out["pools"]
                            if not (isinstance(p, Mapping) and str(p.get("id")) == op["pool"])]
            if isinstance(out.get("epps"), list):
                out["epps"] = [e for e in out["epps"]
                               if not (isinstance(e, Mapping) and e.get("pool") == op["pool"])]
        else:
            raise ClusterChangeError(f"unknown edit {kind!r}")
    if whole and any(o.get("op") in ("set_kube_context", "set_kube_server") for o in ops):
        k = out.get(KUBE) or {}
        if not (k.get("context") and k.get("server")):
            raise ClusterChangeError("the kubernetes: block needs both its context and its "
                                     "server (the collector reads neither alone); give "
                                     "--set-kube-context and --set-kube-server together")
    return out


class _Text:
    """cluster.yaml's lines, patched in place. Each method refuses, rather
    than guess, when the file is not laid out the way it reads it."""

    def __init__(self, text: str, *, note: str) -> None:
        self.lines = text.splitlines(keepends=True)
        if self.lines and not self.lines[-1].endswith("\n"):
            self.lines[-1] += "\n"
        self.note = note

    def text(self) -> str:
        return "".join(self.lines)

    def notes(self, ind: int) -> list[str]:
        """The note as comment lines at this indent, wrapped near 90 columns."""
        width = max(40, 90 - ind - 2)
        return [" " * ind + f"# {part}\n" for part in textwrap.wrap(self.note, width, break_on_hyphens=False)]

    # -- pools ---------------------------------------------------------------- #

    def _pool_block(self, pid: str) -> tuple[int, int, int]:
        """(dash line, end, key indent) of pool `pid`'s block-style entry."""
        start, end = _section(self.lines, "pools")
        for i in range(start + 1, end):
            line = self.lines[i]
            m = re.match(r"^(\s*)-\s+id\s*:\s*(.*)$", line.rstrip("\n"))
            if m:
                value, _c = _split_comment(m.group(2))
                if str(yaml.safe_load(value or "''")) != pid:
                    continue
                dash = len(m.group(1))
                key_indent = line.index("id", dash)
                stop = end
                for j in range(i + 1, end):
                    if _content(self.lines[j]) and _indent(self.lines[j]) <= dash:
                        stop = j
                        break
                return i, _last_content(self.lines, i, stop) + 1, key_indent
            if re.match(r"^\s*-\s*\{", line) and re.search(rf"\bid\s*:\s*['\"]?{re.escape(pid)}"
                                                           r"['\"]?\s*[,}]", line):
                raise ClusterChangeError(f"pool {pid} is written as one `- {{...}}` line; edit "
                                         "it by hand, or draft the whole file with --file")
        raise ClusterChangeError(f"pool {pid} has no `- id: {pid}` entry under pools:")

    def set_pool_key(self, pid: str, key: str, value: Any, *, after: str = "namespace") -> None:
        i, end, ind = self._pool_block(pid)
        text = _flow(value)
        for j in range(i, end):
            line = self.lines[j]
            body = line[ind:] if j > i else line[line.index("id", 0):]
            if j > i and _indent(line) != ind:
                continue
            m = re.match(rf"^{re.escape(key)}\s*:(.*)$", body.rstrip("\n"))
            if not m:
                continue
            if j == i:
                raise ClusterChangeError(f"pool {pid}: {key} is on its `- id:` line")
            old, comment = _split_comment(m.group(1))
            stop = j + 1
            while stop < end and _content(self.lines[stop]) and _indent(self.lines[stop]) > ind:
                stop += 1
            if not old.strip() and stop == j + 1:
                raise ClusterChangeError(f"pool {pid}: {key} has no value to replace")
            self.lines[j:stop] = self.notes(ind) + [
                                  " " * ind + f"{key}: {text}"
                                  + (f"  {comment}" if comment else "") + "\n"]
            return
        # Not there yet: after the `after` key (and anything it spans), else
        # after the id line.
        at = i + 1
        for j in range(i, end):
            body = self.lines[j][ind:] if j > i else self.lines[j][self.lines[j].index("id"):]
            if (j == i or _indent(self.lines[j]) == ind) and \
                    re.match(rf"^{re.escape(after)}\s*:", body):
                at = j + 1
                while at < end and _content(self.lines[at]) and _indent(self.lines[at]) > ind:
                    at += 1
                break
        self.lines[at:at] = self.notes(ind) + [" " * ind + f"{key}: {text}\n"]

    def add_pool(self, entry: Mapping[str, Any]) -> None:
        start, end = _section(self.lines, "pools")
        dashes = [i for i in range(start + 1, end) if re.match(r"^\s*-\s", self.lines[i])]
        dash = _indent(self.lines[dashes[0]]) if dashes else 2
        at = _last_content(self.lines, start, end) + 1
        out = ["\n"] + self.notes(dash)
        first = True
        for k, v in entry.items():
            lead = " " * dash + "- " if first else " " * (dash + 2)
            out.append(f"{lead}{k}: {_flow(v)}\n")
            first = False
        self.lines[at:at] = out

    def retire_pool(self, pid: str) -> None:
        i, end, _ind = self._pool_block(pid)
        dash = _indent(self.lines[i])
        block = self.notes(dash)
        for j in range(i, end):
            line = self.lines[j]
            block.append(line if not line.strip() else
                         line[:dash] + "# " + line[dash:] if _indent(line) >= dash else
                         "# " + line)
        self.lines[i:end] = block

    # -- prometheus ----------------------------------------------------------- #

    def set_prometheus_key(self, key: str, value: Any) -> None:
        """Set `key` in the block-style top-level `prometheus:` section."""
        self.set_top_key("prometheus", key, value)

    def _has_section(self, section: str) -> bool:
        return any(re.match(rf"^{re.escape(section)}\s*:", l) for l in self.lines)

    def set_top_key(self, section: str, key: str, value: Any, *, make: bool = False) -> None:
        """Set `key` in the block-style top-level `section:`. With `make`, a
        section that is not there is added at the end of the file, and an
        empty one (`guide:`, `guide: {}`) gets its first key."""
        if make and not self._has_section(section):
            if self.lines and self.lines[-1].strip():
                self.lines.append("\n")
            self.lines += self.notes(0) + [f"{section}:\n", f"  {key}: {_flow(value)}\n"]
            return
        start, end = _section(self.lines, section)
        head, comment = _split_comment(self.lines[start].rstrip("\n").split(":", 1)[1])
        if make and head.strip() in ("{}", "null", "~"):
            self.lines[start] = f"{section}:" + (f"  {comment}" if comment else "") + "\n"
            head = ""
        if head.strip():
            raise ClusterChangeError(f"cluster.yaml's {section} is written on one line; edit "
                                     "it by hand, or draft the whole file with --file")
        kids = [i for i in range(start + 1, end) if _content(self.lines[i])]
        if not kids:
            if not make:
                raise ClusterChangeError(f"cluster.yaml's {section}: block is empty")
            self.lines[start + 1:start + 1] = self.notes(2) + [f"  {key}: {_flow(value)}\n"]
            return
        ind = _indent(self.lines[kids[0]])
        text = _flow(value)
        for i in kids:
            line = self.lines[i]
            if _indent(line) != ind:
                continue
            m = re.match(rf"^{re.escape(key)}\s*:(.*)$", line[ind:].rstrip("\n"))
            if not m:
                continue
            _old, comment = _split_comment(m.group(1))
            stop = i + 1
            while stop < end and _content(self.lines[stop]) and _indent(self.lines[stop]) > ind:
                stop += 1
            self.lines[i:stop] = self.notes(ind) + [
                " " * ind + f"{key}: {text}" + (f"  {comment}" if comment else "") + "\n"]
            return
        at = _last_content(self.lines, start, end) + 1
        self.lines[at:at] = self.notes(ind) + [" " * ind + f"{key}: {text}\n"]

    def drop_top_key(self, section: str, key: str) -> None:
        """Take `key` out of the block-style top-level `section:`: its lines
        are kept as comments, under the note. When nothing is left in the
        section, its own line is kept as a comment too."""
        start, end = _section(self.lines, section)
        head, _c = _split_comment(self.lines[start].rstrip("\n").split(":", 1)[1])
        if head.strip():
            raise ClusterChangeError(f"cluster.yaml's {section} is written on one line; edit "
                                     "it by hand, or draft the whole file with --file")
        kids = [i for i in range(start + 1, end) if _content(self.lines[i])]
        if not kids:
            raise ClusterChangeError(f"cluster.yaml's {section}: has no {key} to take out")
        ind = _indent(self.lines[kids[0]])
        for i in kids:
            line = self.lines[i]
            if _indent(line) != ind or not re.match(rf"^{re.escape(key)}\s*:", line[ind:]):
                continue
            stop = i + 1
            while stop < end and _content(self.lines[stop]) and _indent(self.lines[stop]) > ind:
                stop += 1
            block = [(" " * ind + "# " + l[ind:]) if l.strip() else l
                     for l in self.lines[i:stop]]
            self.lines[i:stop] = self.notes(ind) + block
            start, end = _section(self.lines, section)
            if not any(_content(self.lines[j]) for j in range(start + 1, end)):
                self.lines[start] = "# " + self.lines[start]
            return
        raise ClusterChangeError(f"cluster.yaml's {section}: has no {key} line at the "
                                 f"section's own indent; edit it by hand, or draft the whole "
                                 "file with --file")

    # -- epps ----------------------------------------------------------------- #

    def _epp_entries(self) -> tuple[int, int, list[tuple[int, dict[str, Any], str, str]]]:
        start, end = _section(self.lines, "epps")
        entries = []
        for i in range(start + 1, end):
            line = self.lines[i]
            if not _content(line):
                continue
            m = _FLOW.match(line.rstrip("\n"))
            if not m:
                raise ClusterChangeError(
                    f"line {i + 1} of cluster.yaml's epps list is not one `- {{name: ..., pool: "
                    "..., role: ..., since: ...}}` line; edit it by hand, or draft the whole "
                    "file with --file")
            entries.append((i, yaml.safe_load(m.group(2)), m.group(1), m.group(3) or ""))
        return start, end, entries

    def set_epp(self, name: str, pool: str, role: str, since: Optional[str]) -> None:
        from ascender.changes.rollout import _render
        start, end, entries = self._epp_entries()
        for i, d, ind, comment in entries:
            if d.get("name") != name:
                continue
            new = dict(d, pool=pool, role=role)
            if since is not None or "since" in d:
                new["since"] = since
            self.lines[i] = f"{ind}- {_render(new)}" + (f"  {comment}" if comment else "") + "\n"
            return
        ind = entries[0][2] if entries else "  "
        at = (entries[-1][0] + 1) if entries else start + 1
        new_lines = []
        notes = self.notes(len(ind))
        if notes and notes[0] not in self.lines[start:end]:
            new_lines += notes
        new_lines.append(f"{ind}- {_render({'name': name, 'pool': pool, 'role': role, 'since': since})}\n")
        self.lines[at:at] = new_lines

    def retire_epps(self, pool: str) -> None:
        _start, _end, entries = self._epp_entries()
        for i, d, ind, _c in entries:
            if d.get("pool") == pool:
                self.lines[i] = f"{ind}# {self.lines[i][len(ind):]}"


def patch_text(text: str, ops: Sequence[Mapping[str, Any]], *, note: str) -> str:
    """cluster.yaml's text with the edits made line by line, so its comments
    and order stay. `note` goes in a comment by each edit. Refused unless
    the result reads back as exactly the old file with the edits made
    (`apply_to_doc`)."""
    want = apply_to_doc(yaml.safe_load(text) or {}, ops)
    t = _Text(text, note=note)
    doc = _plain(yaml.safe_load(text) or {})
    for op in ops:
        kind = op["op"]
        if kind == "add_pool":
            entry = {"id": op["pool"], "namespace": op["namespace"]}
            if op.get("inference_pool"):
                entry["inference_pool"] = op["inference_pool"]
            t.add_pool(entry)
        elif kind in ("add_inference_pool", "set_inference_pool"):
            doc = apply_to_doc(doc, [op])
            t.set_pool_key(op["pool"], "inference_pool",
                           _pool_of(doc, op["pool"])["inference_pool"])
            continue
        elif kind == "set_server_label":
            t.set_pool_key(op["pool"], "server_label", {"name": op["name"], "value": op["value"]})
        elif kind == "set_epp_mode":
            t.set_pool_key(op["pool"], "epp_mode", _epp_mode(op["mode"]))
        elif kind == "set_epp":
            t.set_epp(op["name"], op["pool"], op["role"], op.get("since"))
        elif kind == "retire_pool":
            t.retire_pool(op["pool"])
            t.retire_epps(op["pool"])
        elif kind == "set_ca_bundle":
            t.set_prometheus_key("ca_bundle", ca_bundle_path(op["path"]))
        elif kind == "set_cost_limit":
            t.set_top_key(GUIDE, COST_KEY, dict(op["limit"]), make=True)
        elif kind == "clear_cost_limit":
            t.drop_top_key(GUIDE, COST_KEY)
        elif kind == "set_loop_limits":
            t.set_top_key(GUIDE, LOOP_KEY, dict(op["limits"]), make=True)
        elif kind == "set_prometheus_url":
            t.set_top_key("prometheus", "url", op["url"], make=True)
        elif kind == "set_min_pause":
            t.set_top_key("prometheus", pace.MIN_PAUSE_KEY, op["seconds"], make=True)
        elif kind == "set_max_parallel":
            t.set_top_key("prometheus", pace.MAX_PARALLEL_KEY, op["requests"], make=True)
        elif kind == "set_kube_context":
            t.set_top_key(KUBE, "context", op["context"], make=True)
        elif kind == "set_kube_server":
            t.set_top_key(KUBE, "server", op["server"], make=True)
        elif kind == "set_notify_command":
            t.set_top_key(GUIDE, NOTIFY_KEY, list(op["argv"]), make=True)
        elif kind == "clear_notify_command":
            t.drop_top_key(GUIDE, NOTIFY_KEY)
        elif kind == "set_helper_command":
            t.set_top_key(GUIDE, HELPER_KEY, list(op["argv"]), make=True)
        elif kind == "set_helper_folder":
            t.set_top_key(GUIDE, HELPER_FOLDER_KEY, op["path"], make=True)
        elif kind == "clear_helper_command":
            for key in (HELPER_KEY, HELPER_FOLDER_KEY):
                if key in (doc.get(GUIDE) or {}):
                    t.drop_top_key(GUIDE, key)
        doc = apply_to_doc(doc, [op], whole=False)
    new = t.text()
    try:
        got = _plain(yaml.safe_load(new) or {})
    except yaml.YAMLError as exc:
        raise ClusterChangeError(f"the edited text is not valid YAML ({exc}); nothing was "
                                 "written. Edit it by hand, or draft it with --file") from None
    if got != want:
        raise ClusterChangeError("the edited text does not read back as the file with only "
                                 "those edits made; nothing was written. Edit it by hand, or "
                                 "draft it with --file")
    return new


# --------------------------------------------------------------------------- #
# What the change does, in plain words
# --------------------------------------------------------------------------- #


def _newest_traffic(ws: Path) -> tuple[Optional[str], dict[str, Any]]:
    """(day, pool -> traffic block) from the newest verdict that has one."""
    for p in sorted((Path(ws) / "snapshots").glob("*/verdict/summary.json"), reverse=True):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        pools = (((s.get("cluster_checks") or {}).get("traffic") or {}).get("pools"))
        if isinstance(pools, Mapping):
            return p.parent.parent.name, dict(pools)
    return None, {}


def _shared(cluster: scope.Cluster, pid: str, others: Sequence[str]) -> bool:
    """As scope.pool_scope reads it: several declared pools in the
    namespace, or traffic saw an InferencePool there no pool claims."""
    pool = cluster.pool(pid)
    claimed = {ip for p in cluster.pools_in_namespace(pool.namespace) for ip in p.inference_pools}
    return cluster.shares_namespace(pid) or any(ip not in claimed for ip in others)


def _epp_words(e: scope.Epp) -> str:
    return f"{e.name} ({e.role}" + (f", since {e.since}" if e.since else "") + f", pool {e.pool})"


def explain(ws: Path, old_doc: Mapping[str, Any], new_doc: Mapping[str, Any],
            old: scope.Cluster, new: scope.Cluster) -> dict[str, Any]:
    """{"lines": what changes, "widens": what it widens, "new_reads": the
    reads the daily run would add, "effects": how each pool's questions
    change, "also": what else to know}, each in plain words."""
    lines: list[str] = []
    widens: list[str] = []
    reads: list[str] = []
    effects: list[str] = []
    also: list[str] = []
    old_ids, new_ids = set(old.pool_ids()), set(new.pool_ids())
    for pid in [p for p in new.pool_ids() if p not in old_ids]:
        p = new.pool(pid)
        lines.append(f"Adds pool {pid} in namespace {p.namespace}"
                     + (f", InferencePool {', '.join(p.inference_pools)}" if p.inference_pools
                        else "") + ".")
        also.append(f"Pool {pid} starts as onboarding: it is recorded, but no check runs and "
                    "no finding opens until its rule fitting, baselines and cost model are in "
                    "place (`ascender rules onboard --pool " + pid + "`).")
    for pid in [p for p in old.pool_ids() if p not in new_ids]:
        lines.append(f"Removes (retires) pool {pid} (namespace {old.pool(pid).namespace}); "
                     "its EPPs go with it.")
        also.append(f"Pool {pid}'s own files (rules/fitted.yaml, baselines/{pid}/, "
                    f"cost-models/{pid}.yaml, its goals in objective.yaml) are left as they "
                    "are; nothing reads them while the pool is not declared.")
    for pid in [p for p in new.pool_ids() if p in old_ids]:
        a, b = old.pool(pid), new.pool(pid)
        if a.namespace != b.namespace:
            lines.append(f"Pool {pid} moves from namespace {a.namespace} to {b.namespace}.")
        if a.inference_pools != b.inference_pools:
            add = [x for x in b.inference_pools if x not in a.inference_pools]
            gone = [x for x in a.inference_pools if x not in b.inference_pools]
            words = [f"adds InferencePool {', '.join(add)}"] if add else []
            words += [f"drops InferencePool {', '.join(gone)}"] if gone else []
            lines.append(f"Pool {pid} " + " and ".join(words or ["reorders its InferencePools"])
                         + f": it now declares {', '.join(b.inference_pools) or 'none'}.")
            if len(b.inference_pools) > 1:
                also.append(f"With several InferencePools, the traffic check counts each one's "
                            f"router (EPP) as pool {pid}'s own, and judges each InferencePool's "
                            "share on its own (with prefill and decode split, each router "
                            "sees every request).")
                also.append(f"Pool {pid}'s EPP questions ($EPP_SELECTOR) then name every "
                            "router in use. The goals and the shape check use one router per "
                            "number (the user's side, ascender/epp_twins.py); a rule that adds "
                            "up EPP request counts across routers would count each request "
                            "once per router.")
        if a.server_label != b.server_label:
            def lab(x: Optional[scope.ServerLabel]) -> str:
                return f"{x.name}={x.value}" if x else "none"
            lines.append(f"Pool {pid}'s server label: {lab(a.server_label)} -> "
                         f"{lab(b.server_label)}.")
        for k in ("model", "gpu_type", "expected_servers", "role_label"):
            if getattr(a, k) != getattr(b, k):
                lines.append(f"Pool {pid}'s {k}: {getattr(a, k)} -> {getattr(b, k)}.")
        if a.epp_mode != b.epp_mode:
            lines.append(f"Pool {pid}'s router mode (epp_mode): {a.epp_mode} -> {b.epp_mode}.")
            if b.epp_mode == "active-active":
                also.append(f"With epp_mode active-active, every active router of pool {pid} "
                            "is measured every day, with no 90% rule: a day its routers share "
                            "the traffic is not mixed and asks nothing. A router with traffic "
                            "that is not declared active is reported as joined; an active one "
                            "with none, as left.")
        if dict(a.expected_pods or {}) != dict(b.expected_pods or {}):
            lines.append(f"Pool {pid}'s expected_pods: {dict(a.expected_pods or {})} -> "
                         f"{dict(b.expected_pods or {})}.")
    oe = {(e.pool, e.name): e for e in old.epps}
    ne = {(e.pool, e.name): e for e in new.epps}
    by_name_old = {e.name: e for e in old.epps}
    for k, e in ne.items():
        was = oe.get(k) or by_name_old.get(e.name)
        if was is None:
            lines.append(f"Adds EPP {_epp_words(e)}.")
        elif (was.pool, was.role, was.since, was.match) != (e.pool, e.role, e.since, e.match):
            lines.append(f"EPP {e.name}: {_epp_words(was)} -> {_epp_words(e)}.")
    gone_epps = [e for k, e in oe.items() if k not in ne and e.name not in
                 {x.name for x in new.epps} and e.pool in new_ids]
    for e in gone_epps:
        lines.append(f"Removes EPP {_epp_words(e)}.")

    # What it widens: new namespaces, other servers.
    from ascender.collect import kube
    kube_on = bool(new_doc.get("kubernetes"))
    for ns in sorted(set(new.namespaces()) - set(old.namespaces())):
        widens.append(f"a new namespace, {ns}: the daily run reads it from the next run "
                      "(the owner's call, A6)")
        reads.append(f"{ns}: {PROM_READS}")
        if kube_on:
            reads.append(f"{ns}: " + KUBE_READS.format(types=", ".join(kube.RESOURCE_TYPES)))
    for ns in sorted(set(old.namespaces()) - set(new.namespaces())):
        lines.append(f"Namespace {ns} is no longer read.")
    if (old.prometheus or {}).get("url") != (new.prometheus or {}).get("url"):
        lines.append(f"Prometheus URL: {(old.prometheus or {}).get('url') or 'none'} -> "
                     f"{(new.prometheus or {}).get('url') or 'none'}.")
        widens.append(f"another Prometheus server: {(new.prometheus or {}).get('url')}")
        reads.append(f"every daily read goes to {(new.prometheus or {}).get('url')}")
    op_, np_ = dict(old.prometheus or {}), dict(new.prometheus or {})
    if op_.get("ca_bundle") != np_.get("ca_bundle"):
        same = "; the same server and the same reads" if op_.get("url") == np_.get("url") else ""
        lines.append(f"Prometheus CA bundle: {op_.get('ca_bundle') or 'none'} -> "
                     f"{np_.get('ca_bundle') or 'none'} (the file the server's certificate is "
                     f"checked against{same}).")
    op_.pop("ca_bundle", None)
    np_.pop("ca_bundle", None)
    pause_was = op_.pop(pace.MIN_PAUSE_KEY, None)
    pause_now = np_.pop(pace.MIN_PAUSE_KEY, None)
    if pause_was != pause_now:
        def secs(v: Any) -> str:
            return f"{v:g} s" if isinstance(v, (int, float)) else (
                f"{pace.DEFAULT_PAUSE_S:g} s (the default)" if v is None else repr(v))

        def floor(v: Any) -> float:
            try:
                return pace.min_pause({pace.MIN_PAUSE_KEY: v})
            except pace.PaceError:
                return 0.0
        lines.append(f"Shortest pause between Prometheus requests (prometheus."
                     f"{pace.MIN_PAUSE_KEY}): {secs(pause_was)} -> {secs(pause_now)}. A "
                     "command's --pause may not go below it.")
        if floor(pause_now) < floor(pause_was):
            widens.append(f"a shorter pause between Prometheus requests: a command may send "
                          f"them {secs(pause_now)} apart, so it presses harder on Prometheus")
    par_was = op_.pop(pace.MAX_PARALLEL_KEY, None)
    par_now = np_.pop(pace.MAX_PARALLEL_KEY, None)
    if par_was != par_now:
        def most(v: Any) -> int:
            try:
                return pace.max_parallel({pace.MAX_PARALLEL_KEY: v})
            except pace.PaceError:
                return pace.HARD_MAX_PARALLEL
        lines.append(f"Most Prometheus requests open at once (prometheus."
                     f"{pace.MAX_PARALLEL_KEY}): {_said_parallel(par_was)} -> "
                     f"{_said_parallel(par_now)}. The raw data export sends its chunks up to "
                     "that many at once; every other read stays one at a time.")
        if most(par_now) > most(par_was):
            widens.append(f"more Prometheus requests open at once: up to {most(par_now)}, so "
                          "a run presses harder on Prometheus")
    if op_ != np_ and op_.get("url") == np_.get("url"):
        lines.append("The prometheus settings change (same server).")
    if (old_doc.get("kubernetes") or {}) != (new_doc.get("kubernetes") or {}):
        was_k = old_doc.get("kubernetes")
        lines.append(f"kubectl settings (kubernetes:): "
                     f"{_flow(_plain(was_k)) if was_k else 'none'} -> "
                     f"{_flow(_plain(new_doc.get('kubernetes') or {}))}.")
        widens.append("the kubectl settings (kubernetes:) change: "
                      f"{_flow(_plain(new_doc.get('kubernetes') or {}))}")
    og, ng = dict(old_doc.get("guide") or {}), dict(new_doc.get("guide") or {})
    if og.get("free_run_limit") != ng.get("free_run_limit"):
        if ng.get("free_run_limit") is None:
            lines.append(f"Clears the cost limit (was "
                         f"{_flow(_plain(og.get('free_run_limit')))}): every simulator run "
                         "asks you again, also under the standing rule.")
        else:
            widens.append(f"the cost limit: {_flow(_plain(og.get('free_run_limit')))} -> "
                          f"{_flow(_plain(ng.get('free_run_limit')))}; under the standing "
                          "rule, a simulator run under the limit starts without your go")
    if og.get("loop_limits") != ng.get("loop_limits"):
        def loop(v: Any) -> str:
            return "the defaults" if v is None else _flow(_plain(v))
        lines.append(f"The cheap loop's limits (guide.loop_limits): {loop(og.get('loop_limits'))}"
                     f" -> {loop(ng.get('loop_limits'))}: the most cheap steps in one study, "
                     "and the most read-only captures for one finding (a part left out is its "
                     "default; 0 steps is no loop).")
    if og.get("notify_command") != ng.get("notify_command") and ng.get("notify_command") is None:
        lines.append(f"Takes the notify command out (was "
                     f"{_flow(_plain(og.get('notify_command')))}): nothing is run when a "
                     "decision waits; it still shows in the inbox and the map.")
    elif og.get("notify_command") != ng.get("notify_command"):
        was_n = og.get("notify_command")
        lines.append(f"Notify command (guide.notify_command): "
                     f"{_flow(_plain(was_n)) if was_n else 'none'} -> "
                     f"{_flow(_plain(ng.get('notify_command')))}.")
        widens.append(f"the notify command: Ascender runs "
                      f"{_flow(_plain(ng.get('notify_command')))} once per decision that waits "
                      "on you")
    if og.get(HELPER_KEY) != ng.get(HELPER_KEY) and ng.get(HELPER_KEY) is None:
        lines.append(f"Takes the helper bot's command out (was "
                     f"{_flow(_plain(og.get(HELPER_KEY)))}): the page's helper answers "
                     "\"not set\".")
    elif og.get(HELPER_KEY) != ng.get(HELPER_KEY):
        was_h = og.get(HELPER_KEY)
        lines.append(f"Helper bot command (guide.helper_command): "
                     f"{_flow(_plain(was_h)) if was_h else 'none'} -> "
                     f"{_flow(_plain(ng.get(HELPER_KEY)))}.")
        widens.append(f"the helper bot: the local page runs {_flow(_plain(ng.get(HELPER_KEY)))} "
                      "once per question you ask it, with ASCENDER_UNATTENDED=1")
    if og.get(HELPER_FOLDER_KEY) != ng.get(HELPER_FOLDER_KEY):
        lines.append(f"Helper bot folder (guide.helper_folder): "
                     f"{og.get(HELPER_FOLDER_KEY) or 'none'} -> "
                     f"{ng.get(HELPER_FOLDER_KEY) or 'none'}: the folder the agent runs in.")
    for k in sorted((set(og) | set(ng)) - {"free_run_limit", "notify_command", "loop_limits",
                                           HELPER_KEY, HELPER_FOLDER_KEY}):
        if og.get(k) != ng.get(k):
            lines.append(f"guide.{k} changes.")
    for k in sorted((set(old_doc) | set(new_doc)) - {"pools", "epps", "prometheus", "kubernetes",
                                                      "guide"}):
        if _plain(old_doc.get(k)) != _plain(new_doc.get(k)):
            lines.append(f"{k} changes: {_flow(_plain(old_doc.get(k)))} -> "
                         f"{_flow(_plain(new_doc.get(k)))}.")

    # How each pool's questions change (as of the newest stored day).
    day, blocks = _newest_traffic(ws)
    for pid in new.pool_ids():
        others = [str(x) for x in (blocks.get(pid) or {}).get("other_inference_pools") or []]
        after = _shared(new, pid, others)
        before = _shared(old, pid, others) if pid in old_ids else None
        ns = new.pool(pid).namespace
        if before and not after:
            effects.append(f"Pool {pid}: namespace {ns} no longer counts as holding several "
                           f"pools (as of {day or 'the newest day'}). Its vLLM questions are "
                           f"scoped by the namespace alone (every server there), and its GPU "
                           f"(DCGM) questions are asked again ($DCGM_SELECTOR is filled).")
        elif before is False and after:
            effects.append(f"Pool {pid}: namespace {ns} now holds several pools. Its vLLM "
                           "questions need its server label, and its GPU (DCGM) questions its "
                           "server names.")
    if not widens:
        widens.append("nothing: no new namespace and no other server; the daily run reads "
                      "what it reads now")
    if not reads:
        reads.append("none")

    # Other files that name pools.
    op = Path(ws) / "objective.yaml"
    if op.is_file():
        from ascender import objective
        try:
            odoc = yaml.safe_load(op.read_text(encoding="utf-8"))
            was_errs = set(objective.validate(odoc, old))
            for err in objective.validate(odoc, new):
                if err not in was_errs:
                    also.append(f"objective.yaml would then say: {err}.")
        except (yaml.YAMLError, OSError, ValueError):
            pass
    return {"lines": lines or ["Nothing a pool or EPP reads changes (comments or layout "
                               "only)."],
            "widens": widens, "new_reads": reads, "effects": effects, "also": also,
            "as_of": day}


def explain_words(ex: Mapping[str, Any]) -> list[str]:
    out = ["What changes:"] + [f"- {x}" for x in ex["lines"]]
    out += ["", "What it widens:"] + [f"- {x}" for x in ex["widens"]]
    out += ["", "New daily reads:"] + [f"- {x}" for x in ex["new_reads"]]
    if ex.get("effects"):
        out += ["", "How the questions change:"] + [f"- {x}" for x in ex["effects"]]
    if ex.get("also"):
        out += ["", "Also:"] + [f"- {x}" for x in ex["also"]]
    return out


# --------------------------------------------------------------------------- #
# Draft
# --------------------------------------------------------------------------- #


def load(ws: Path, name: str) -> dict[str, Any]:
    d = folder(ws, name)
    p = d / "change.json"
    if not d.is_dir() or d.is_symlink() or not p.is_file():
        raise ClusterChangeError(f"no cluster change draft {_rel(ws, d)}/change.json")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:    # not UTF-8 or not JSON: one line, no traceback
        raise ClusterChangeError(f"{_rel(ws, p)} can't be read ({type(exc).__name__}); "
                                 "draft the change again") from None
    if not isinstance(doc, dict):
        raise ClusterChangeError(f"{_rel(ws, p)} can't be read (not a JSON object); draft the "
                                 "change again")
    if doc.get("schema") != SCHEMA:
        raise ClusterChangeError(f"{_rel(ws, p)}: schema must be {SCHEMA}")
    return dict(doc, folder=d, name=name,
                sha256=sha_of(str(doc.get("base_sha256")), str(doc.get("new_sha256"))))


def _decided(ws: Path, name: str) -> Optional[dict[str, Any]]:
    """The last approval or rejection of this draft: the owner's, or one
    made under their standing rule."""
    for e in reversed(_events(ws)):
        if e.get("kind") in (CHANGED, REJECTED) and \
                (e.get("detail") or {}).get("name") == name and \
                e.get("source") in ledger.HUMAN_SOURCES + (RULE_SOURCE,):
            return e
    return None


def default_name(day: str, ops: Sequence[Mapping[str, Any]]) -> str:
    words = {"set_ca_bundle": "ca-bundle", "set_cost_limit": "cost-limit",
             "clear_cost_limit": "cost-limit", "set_loop_limits": "loop-limits",
             "set_prometheus_url": "prometheus", "set_kube_context": "kubernetes",
             "set_kube_server": "kubernetes", "set_min_pause": "prometheus-pause",
             "set_max_parallel": "prometheus-parallel",
             "set_notify_command": "notify-command",
             "clear_notify_command": "notify-command", "set_helper_command": "helper",
             "set_helper_folder": "helper", "clear_helper_command": "helper"}
    what = "-".join(str(o.get("pool") or o.get("name") or words.get(str(o.get("op")), ""))
                    for o in ops[:2]) or "file"
    name = re.sub(r"[^a-z0-9-]+", "-", f"{day}-{what}".lower()).strip("-")[:63].strip("-")
    return name


def free_name(ws: Path, base: str, folder_of: Any, decided: Any) -> str:
    """`base`, or `base-2`, `base-3`, ... : the first whose draft was never
    approved or rejected. A default name is taken again for the next change
    of the same kind on the same day (the local page names no draft), and
    an open draft of that name is drafted again in place, as before."""
    name, n = base, 2
    while (folder_of(ws, name) / "change.json").is_file() and decided(ws, name) is not None:
        tail = f"-{n}"
        name = base[:63 - len(tail)].rstrip("-") + tail
        n += 1
    return name


def draft(ws: Path, *, why: str, by: str, ops: Sequence[Mapping[str, Any]] = (),
          file: Optional[Path] = None, name: Optional[str] = None,
          from_item: Optional[str] = None, pool_id: Optional[str] = None,
          ask: bool = True, note_words: str = "with the owner's go",
          source: str = "agent") -> dict[str, Any]:
    """Write the proposed file beside cluster.yaml (never over it), its
    diff, its explanation, an event and the owner's go card (none with
    `ask` False: the caller makes the change at once, apply_owner or
    apply_under_rule). Safe to run twice: the same edits on the same file
    give the same draft and item. `source`: the drafted event's source
    ("ui" when the owner drafts it on the local page)."""
    ws = Path(ws)
    why = " ".join(str(why or "").split())
    if not why:
        raise ClusterChangeError("say why (--why): the reason goes in the file and the history")
    by = str(by or "").strip()
    if not by:
        raise ClusterChangeError("say who drafts it (--by)")
    if bool(ops) == (file is not None):
        raise ClusterChangeError("give the edits (--add-inference-pool, --set-epp, ...) or the "
                                 "whole proposed file (--file), one of the two")
    cy = ws / "cluster.yaml"
    base = cy.read_bytes() if cy.is_file() else None
    if base is None:
        raise ClusterChangeError(f"no cluster.yaml in {ws}")
    text = base.decode("utf-8")
    old = scope.load_cluster(cy)
    old_doc = yaml.safe_load(text) or {}
    day = ledger.now_text()[:10]
    name = name or free_name(ws, default_name(day, ops), folder, _decided)
    d = folder(ws, name)
    note = f"{day}, cluster change {name} ({note_words}): {why}"
    if file is not None:
        fp = Path(file).expanduser()
        if not fp.is_file():
            raise ClusterChangeError(f"no file {fp}")
        new_text = fp.read_text(encoding="utf-8")
        ops = []
    else:
        new_text = patch_text(text, ops, note=note)
    try:
        new_doc = yaml.safe_load(new_text) or {}
        new = scope.cluster_from_dict(new_doc, source=f"{ROOT}/{name}/cluster.yaml")
    except (yaml.YAMLError, scope.ScopeError) as exc:
        raise ClusterChangeError(f"the proposed cluster.yaml does not load, so it is not "
                                 f"drafted: {exc}") from None
    _check_parallel(new_doc, "it is not drafted")
    new_bytes = new_text.encode("utf-8")
    if new_bytes == base:
        raise ClusterChangeError("no change: the proposed cluster.yaml is the file as it is")
    base_sha, new_sha = _sha(base), _sha(new_bytes)
    digest = sha_of(base_sha, new_sha)
    had = d / "change.json"
    if had.is_file():
        prev = load(ws, name)
        last = _decided(ws, name)
        if prev["sha256"] != digest and last is not None and last.get("kind") == CHANGED:
            raise ClusterChangeError(f"cluster change {name} was approved ({last['event_id']}); "
                                     "draft the next change under a new name (--name)")
    ex = explain(ws, old_doc, new_doc, old, new)
    diff = "".join(difflib.unified_diff(text.splitlines(keepends=True),
                                        new_text.splitlines(keepends=True),
                                        fromfile="cluster.yaml (now)",
                                        tofile=f"{ROOT}/{name}/cluster.yaml (proposed)"))
    doc = {"schema": SCHEMA, "name": name, "base_sha256": base_sha, "new_sha256": new_sha,
           "ops": [dict(o) for o in ops], "file_given": file is not None, "why": why, "by": by,
           "from_item": from_item, "explain": ex}
    if had.is_file():
        prev_doc = json.loads(had.read_text(encoding="utf-8"))
        if sha_of(str(prev_doc.get("base_sha256")), str(prev_doc.get("new_sha256"))) == digest:
            doc["when"] = prev_doc.get("when")
            doc["from_item"] = doc["from_item"] or prev_doc.get("from_item")
    doc["when"] = doc.get("when") or ledger.now_text()
    d.mkdir(parents=True, exist_ok=True)
    for fname, body in (("cluster.yaml", new_text), ("cluster.diff", diff),
                        ("change.json", json.dumps(doc, indent=1) + "\n")):
        p = d / fname
        if not p.is_file() or p.read_text(encoding="utf-8") != body:
            files.atomic_write_text(p, body)
    pid = pool_id or _pool_of_ops(ops) or ledger.CLUSTER
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "cluster-change-drafted", who=by, source=source, cluster_id=old.cluster_id, pool_id=pid,
        key=[ITEM_KIND, name, digest],
        detail={"name": name, "draft": _rel(ws, d), "sha256": digest,
                "base_sha256": base_sha, "new_sha256": new_sha, "ops": doc["ops"],
                "why": why, "from_item": doc["from_item"], "widens": ex["widens"]})])
    dr = load(ws, name)
    item = _ask(ws, dr, cluster_id=old.cluster_id, pool_id=pid) if ask else None
    return {"name": name, "folder": _rel(ws, d), "sha256": digest, "code": digest[:CODE_LEN],
            "item": item, "explain": ex, "diff": diff, "words": explain_words(ex)}


def preview(ws: Path, ops: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What `draft` would propose for these edits, and its explanation,
    with nothing written (the local page's check step). Refused, as draft
    refuses it, when the edits do not apply, the result does not load, or
    nothing a reader sees would change."""
    ws = Path(ws)
    if not ops:
        raise ClusterChangeError("give at least one edit")
    cy = ws / "cluster.yaml"
    if not cy.is_file():
        raise ClusterChangeError(f"no cluster.yaml in {ws}")
    text = cy.read_text(encoding="utf-8")
    old = scope.load_cluster(cy)
    old_doc = yaml.safe_load(text) or {}
    if apply_to_doc(old_doc, ops) == _plain(old_doc):
        raise ClusterChangeError("no change: cluster.yaml already says that")
    new_text = patch_text(text, ops, note="preview")
    try:
        new_doc = yaml.safe_load(new_text) or {}
        new = scope.cluster_from_dict(new_doc, source="the proposed cluster.yaml")
    except (yaml.YAMLError, scope.ScopeError) as exc:
        raise ClusterChangeError(f"the proposed cluster.yaml does not load, so it is not "
                                 f"drafted: {exc}") from None
    ex = explain(ws, old_doc, new_doc, old, new)
    return {"explain": ex, "words": explain_words(ex)}


def _pool_of_ops(ops: Sequence[Mapping[str, Any]]) -> Optional[str]:
    pools = sorted({str(o["pool"]) for o in ops if o.get("pool")})
    return pools[0] if len(pools) == 1 else None


# --------------------------------------------------------------------------- #
# The owner's go card
# --------------------------------------------------------------------------- #


def _existing_item(ws: Path, ref: str, digest: str) -> Optional[str]:
    for it in inbox.items(ws):
        if it.get("kind") == ITEM_KIND and list(it.get("refs") or [])[:1] == [ref] and \
                f"Draft sha256: `{digest}`" in Path(it["path"]).read_text(encoding="utf-8"):
            return str(it["item_id"])
    return None


def card_text(ws: Path, dr: Mapping[str, Any]) -> str:
    ref = _rel(ws, dr["folder"])
    digest = dr["sha256"]
    code = digest[:CODE_LEN]
    diff = (dr["folder"] / "cluster.diff").read_text(encoding="utf-8")
    lines = [f"{dr['by']} asks to change `cluster.yaml`.", "",
             f"Why: {dr['why']}", ""]
    if dr.get("from_item"):
        lines += [f"Drafted from your answer to `{dr['from_item']}`.", ""]
    lines += explain_words(dr["explain"])
    lines += ["", f"The proposed file: `{ref}/cluster.yaml` (the file now is not changed until "
              "you give your go).", "", "The edit:", "", "```diff", diff.rstrip("\n"), "```", "",
              f"Draft sha256: `{digest}`", f"Short code: `{code}`", "",
              "With your go, Ascender keeps a dated copy of the old file "
              f"(`cluster.yaml.bak-<day>-{dr['name']}`), writes the new one and records your "
              "words. If cluster.yaml changes before that, the go is refused: draft again.", "",
              "In chat: say yes in your own words, and the agent runs "
              f"`ascender inbox answer <this item> --choice go --digest {code} --who <you> "
              "--quote \"<your reply>\"` "
              f"(or `ascender cluster change approve {dr['name']} --digest {code} --who <you> "
              "--quote \"<your reply>\"`). To say no: `--choice no`, or "
              f"`ascender cluster change reject {dr['name']} --digest {code} --who <you>`.", ""]
    return "\n".join(lines)


def _ask(ws: Path, dr: Mapping[str, Any], *, cluster_id: str, pool_id: str) -> str:
    ref = _rel(ws, dr["folder"])
    digest = dr["sha256"]
    old = _existing_item(ws, ref, digest)
    if old:
        return old
    # An older card for this draft name asks about a file that is no longer
    # the draft: it is closed, so no go can be given on it.
    for it in inbox.items(ws):
        if it.get("kind") == ITEM_KIND and list(it.get("refs") or [])[:1] == [ref] and \
                inbox.status(ws, it) == "open":
            inbox.mark_handled(ws, str(it["item_id"]), by=CREATED_BY,
                               result=f"replaced: the draft was made again (sha256 "
                                      f"{digest[:CODE_LEN]})", answer_digest=None)
    day = ledger.now_text()[:10]
    iid = inbox.item_id(day, ITEM_KIND, [dr["name"], digest[:CODE_LEN]])
    refs = [ref, f"{ref}/cluster.diff"] + ([f"inbox/{dr['from_item']}.md"]
                                          if dr.get("from_item") else [])
    title = "Change cluster.yaml? " + ("; ".join(dr["explain"]["lines"][:2]))[:160]
    text = inbox.render_item(
        iid=iid, kind=ITEM_KIND, day=day, title=title, card=card_text(ws, dr),
        code=digest[:CODE_LEN], inbox=inbox.inbox_dir(ws), refs=refs,
        header={"created_by": CREATED_BY, "cluster_id": cluster_id, "pool_id": pool_id,
                "case_id": None, "draft": dr["name"]},
        approves="to change cluster.yaml as drafted")
    path = inbox._safe_target(ws, inbox.inbox_dir(ws) / f"{iid}.md")
    if not path.is_file():
        inbox.write_text_atomic(path, text.encode("utf-8"))
    return iid


# --------------------------------------------------------------------------- #
# The owner's choice
# --------------------------------------------------------------------------- #


def _person(who: Optional[str], what: str) -> str:
    who = str(who or "").strip()
    if not who or who.startswith("<") or "\n" in who:
        raise ClusterChangeError(f"{what}: say who chose (--who), the person's name")
    if who.lower() in ledger.NOT_A_PERSON or who.lower() == "standing-rule":
        raise ClusterChangeError(f"{what}: `{who}` is not a person; only the owner gives this go")
    return who


def decide(ws: Path, name: str, choice: str, *, digest: str, who: str, source: str,
           quote: Optional[str] = None, note: Optional[str] = None,
           item: Optional[str] = None,
           environ: Optional[Mapping[str, str]] = None,
           code_in_words: bool = True) -> dict[str, Any]:
    """The owner's go (`approve`) or no (`reject`) on a draft, named by its
    sha256 (12+ characters). Every check runs before the first write. A go
    needs the owner's words (`quote`, word for word: what they typed in chat
    or on the page, or their answer file), holding the short code. With
    `code_in_words` false (`ascender cluster change approve`, where the
    agent passes the code with `--digest`), the words need not hold it
    (issue #418); an inbox card's go still needs it. Refused
    unattended whatever the source, and for any source but chat, inbox and
    ui (the standing rule never gives it). Safe to run twice."""
    what = "changing cluster.yaml" if choice == "approve" else "rejecting a cluster change"
    unattended.refuse_if_set(what, environ)
    if choice not in ("approve", "reject"):
        raise ClusterChangeError("the choice is approve (the go) or reject")
    if source not in ledger.HUMAN_SOURCES:
        raise ClusterChangeError(f"{what}: only the owner does this, in chat, the inbox or the "
                                 f"page (source {source!r} is not one; the standing rule never "
                                 "approves a change to cluster.yaml)")
    who = _person(who, what)
    ws = Path(ws)
    dr = load(ws, name)
    now = dr["sha256"]
    want = str(digest or "").strip().lower()
    last = _decided(ws, name)
    if last is not None:
        det = last.get("detail") or {}
        if len(want) >= CODE_LEN and str(det.get("sha256", "")).startswith(want):
            if (last["kind"] == CHANGED) == (choice == "approve"):
                return {"state": "already", "name": name, "event": last["event_id"],
                        "was": last["kind"]}
            # the other answer on the same draft: never "already", which reads as done
            if last["kind"] == CHANGED:
                raise ClusterChangeError(f"cluster change {name} was already approved "
                                         f"({last['event_id']}) and cluster.yaml was changed; "
                                         "to undo it, draft a new change")
            raise ClusterChangeError(f"cluster change {name} was rejected ({last['event_id']}); "
                                     "nothing was written. To make this change after all, draft "
                                     "it again (the new draft gets a name of its own)")
        if last["kind"] == CHANGED:
            raise ClusterChangeError(f"cluster change {name} is already approved; draft a new "
                                     "change")
    if len(want) < CODE_LEN or not now.startswith(want):
        raise ClusterChangeError(f"cluster change {name} changed since it was asked (its sha256 "
                                 f"is {now[:CODE_LEN]}..., the answer names {want or 'none'}); "
                                 "answer the newer item")
    cy = ws / "cluster.yaml"
    cid = scope.load_cluster(cy).cluster_id
    ref = _rel(ws, dr["folder"])
    base = {"name": name, "draft": ref, "sha256": now, "base_sha256": dr["base_sha256"],
            "new_sha256": dr["new_sha256"], "ops": dr.get("ops"), "why": dr.get("why"),
            "item": item, "note": note}
    pid = _pool_of_ops(dr.get("ops") or []) or ledger.CLUSTER
    if choice == "reject":
        ev = ledger.make("cluster-change-rejected", who=who, source=source, cluster_id=cid, pool_id=pid,
                         key=["reject", name, now], detail=base)
        ledger.append(ledger.workspace_events(ws), [ev])
        _close_item(ws, ref, now, item, f"rejected ({ev['event_id']})")
        return {"state": "rejected", "name": name, "event": ev["event_id"]}
    quote = str(quote or "")
    if not quote.strip():
        raise ClusterChangeError("a go needs the owner's own words (--quote)"
                                 + ("" if not code_in_words else ", with the short code"))
    has_code = now[:CODE_LEN] in quote
    if code_in_words and not has_code:
        raise ClusterChangeError(f"the owner's words do not hold this draft's short code "
                                 f"({now[:CODE_LEN]}); a go names it")
    res = _write(ws, dr, who=who, source=source, key=["approve", name, now],
                 detail=dict(base, quote=quote, short_code=now[:CODE_LEN],
                             reply_has_code=has_code))
    _close_item(ws, ref, now, item, f"approved ({res['event']})")
    return {"state": "approved", "name": name, "event": res["event"],
            "backup": res["backup"]}


def _write(ws: Path, dr: Mapping[str, Any], *, who: str, source: str, key: Any,
           detail: Mapping[str, Any], at: Optional[str] = None) -> dict[str, Any]:
    """Every check, then the writes: cluster.yaml is still the file the
    draft was made from, the proposed file is still what was drafted, and
    it still loads. Then a dated copy of the old file, the new file
    (atomic), and the `cluster-yaml-changed` event."""
    cy = ws / "cluster.yaml"
    ref = _rel(ws, dr["folder"])
    name = dr["name"]
    data = cy.read_bytes()
    if _sha(data) != dr["base_sha256"]:
        raise ClusterChangeError("cluster.yaml changed since the draft (its sha256 is "
                                 f"{_sha(data)[:CODE_LEN]}..., the draft was made from "
                                 f"{dr['base_sha256'][:CODE_LEN]}...); nothing was written. "
                                 "Draft again")
    new_path = dr["folder"] / "cluster.yaml"
    new_bytes = new_path.read_bytes() if new_path.is_file() else b""
    if _sha(new_bytes) != dr["new_sha256"]:
        raise ClusterChangeError(f"{ref}/cluster.yaml is not the file that was drafted; "
                                 "nothing was written. Draft again")
    try:
        new_doc = yaml.safe_load(new_bytes.decode("utf-8")) or {}
        cid = scope.cluster_from_dict(new_doc, source=str(cy)).cluster_id
    except (yaml.YAMLError, scope.ScopeError) as exc:
        raise ClusterChangeError(f"the proposed cluster.yaml no longer loads ({exc}); nothing "
                                 "was written") from None
    _check_parallel(new_doc, "nothing was written")
    day = (at or ledger.now_text())[:10]
    backup = ws / f"cluster.yaml.bak-{day}-{name}"
    if backup.exists() and backup.read_bytes() != data:
        backup = ws / f"cluster.yaml.bak-{day}-{name}-{_sha(data)[:8]}"
    if not backup.exists():
        files.atomic_write_text(backup, data.decode("utf-8"))
    files.atomic_write_text(cy, new_bytes.decode("utf-8"))
    pid = _pool_of_ops(dr.get("ops") or []) or ledger.CLUSTER
    base = {"name": name, "draft": ref, "sha256": dr["sha256"],
            "base_sha256": dr["base_sha256"], "new_sha256": dr["new_sha256"],
            "ops": dr.get("ops"), "why": dr.get("why")}
    ev = ledger.make(CHANGED, who=who, source=source, cluster_id=cid, pool_id=pid, key=key,
                     at=at, detail=dict(base, **dict(detail),
                                        cluster_before_sha256=_sha(data),
                                        cluster_sha256=_sha(cy.read_bytes()),
                                        backup=_rel(ws, backup),
                                        lines=list(dr["explain"].get("lines") or [])))
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"event": ev["event_id"], "backup": _rel(ws, backup)}


def apply_owner(ws: Path, name: str, *, who: str, source: str, item: str, choice: str,
                note: Optional[str] = None,
                environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner's own answer on a pool-change item (declare, retire or fix,
    on the page, in chat or in their answer file) is their go on the edit it
    names (owner, 2026-12-03): the draft is made at once, with no second go
    card. Refused unattended and for anyone but a person."""
    unattended.refuse_if_set("changing cluster.yaml", environ)
    if source not in ledger.HUMAN_SOURCES:
        raise ClusterChangeError(f"only the owner answers this (source {source!r})")
    who = _person(who, "changing cluster.yaml")
    ws = Path(ws)
    dr = load(ws, name)
    last = _decided(ws, name)
    if last is not None and str((last.get("detail") or {}).get("sha256")) == dr["sha256"]:
        return {"state": "already", "name": name, "event": last["event_id"],
                "backup": (last.get("detail") or {}).get("backup"), "explain": dr["explain"]}
    res = _write(ws, dr, who=who, source=source, key=["answer", name, dr["sha256"], item],
                 detail={"item": item, "answer": choice, "note": note})
    return dict(res, state="approved", name=name, explain=dr["explain"])


def _at(doc: Any, path: Sequence[str]) -> Any:
    for k in path:
        if not isinstance(doc, Mapping):
            return None
        doc = doc.get(k)
    return doc


def owner_only_changes(ws: Path, dr: Mapping[str, Any]) -> list[str]:
    """The owner-only settings (OWNER_ONLY_KEYS) that differ between
    cluster.yaml and the draft's proposed file, by what the files say, not
    by the draft's op names. A file that does not load is left to `_write`,
    which refuses it."""
    try:
        old = yaml.safe_load((Path(ws) / "cluster.yaml").read_text(encoding="utf-8")) or {}
        new = yaml.safe_load((Path(dr["folder"]) / "cluster.yaml")
                             .read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return []
    return [".".join(k) for k in OWNER_ONLY_KEYS if _at(old, k) != _at(new, k)]


def _namespaces_of(text: str) -> set[str]:
    return set(scope.cluster_from_dict(yaml.safe_load(text) or {}).namespaces())


def new_namespaces(ws: Path, dr: Mapping[str, Any]) -> list[str]:
    """The namespaces a pool is in in the draft's proposed file and no pool
    is in in cluster.yaml, by what the files say, so a `--file` draft is
    held too (issue #423). A file that does not load is left to `_write`,
    which refuses it."""
    try:
        old = _namespaces_of((Path(ws) / "cluster.yaml").read_text(encoding="utf-8"))
        new = _namespaces_of((Path(dr["folder"]) / "cluster.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, scope.ScopeError):
        return []
    return sorted(new - old)


def ops_add_namespace(ws: Path, ops: Sequence[Mapping[str, Any]]) -> list[str]:
    """The namespaces these edits would add a pool in while no pool is in
    them now. Reads cluster.yaml only; [] when it does not load."""
    try:
        have = _namespaces_of((Path(ws) / "cluster.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, scope.ScopeError):
        return []
    return sorted({str(o.get("namespace")) for o in ops
                   if o.get("op") == "add_pool" and o.get("namespace")} - have)


def apply_under_rule(ws: Path, name: str, *, grant: Any, item: Optional[str] = None,
                     at: Optional[str] = None, extra: Optional[Mapping[str, Any]] = None
                     ) -> dict[str, Any]:
    """A detected change picked up by Ascender itself, under the owner's
    standing rule (its `cluster-change` step, owner 2026-12-03: "I want all
    detected cluster changes picked up automatically"). May run unattended:
    the owner's on-event is the go. Refused unless the grant is ok, and for
    an owner-only edit or a pool in a namespace no pool is in (issue #423:
    the owner asked to be asked first)."""
    if grant is None or not getattr(grant, "ok", False):
        raise ClusterChangeError("the standing rule does not cover cluster changes: "
                                 + str(getattr(grant, "why", "no grant")))
    ws = Path(ws)
    dr = load(ws, name)
    owner_only = sorted({str(o.get("op")) for o in dr.get("ops") or []} & set(OWNER_ONLY_OPS))
    if owner_only:
        raise ClusterChangeError(f"cluster change {name} changes {', '.join(owner_only)}: only "
                                 "the owner's go on its card puts that in, never the standing "
                                 "rule")
    touched = owner_only_changes(ws, dr)
    if touched:
        raise ClusterChangeError(f"cluster change {name} changes {', '.join(touched)}: only "
                                 "the owner's go on its card puts that in, never the standing "
                                 "rule")
    added = new_namespaces(ws, dr)
    if added:
        raise ClusterChangeError(f"cluster change {name} adds namespace {', '.join(added)}, "
                                 "which no pool is in: that widens the daily reads (A6, A7), "
                                 "so only the owner's yes puts it in, never the standing rule")
    last = _decided(ws, name)
    if last is not None and str((last.get("detail") or {}).get("sha256")) == dr["sha256"]:
        return {"state": "already", "name": name, "event": last["event_id"],
                "backup": (last.get("detail") or {}).get("backup"), "explain": dr["explain"]}
    rec = grant.record()
    res = _write(ws, dr, who=rec["who"], source=rec["source"],
                 key=["rule", name, dr["sha256"]], at=at,
                 detail=dict(extra or {}, item=item, standing_rule=rec))
    return dict(res, state="approved", name=name, explain=dr["explain"])


def _close_item(ws: Path, ref: str, digest: str, item: Optional[str], result: str) -> None:
    """A choice made with this module's own command closes the open card
    that asks the same; an answer to the card (item given) is marked handled
    by its caller."""
    if item is not None:
        return
    iid = _existing_item(ws, ref, digest)
    if iid and inbox.status(ws, {"item_id": iid}) == "open":
        inbox.mark_handled(ws, iid, by=CREATED_BY, result=result, answer_digest=None)


def _item_draft(ws: Path, item: Mapping[str, Any]) -> tuple[str, str]:
    """(draft name, its sha256) as the card names them."""
    name = str(item.get("draft") or "")
    text = Path(str(item.get("path") or inbox.inbox_dir(ws) / f"{item['item_id']}.md")) \
        .read_text(encoding="utf-8")
    m = re.search(r"^Draft sha256: `([0-9a-f]{64})`$", text, re.MULTILINE)
    if not name or not m:
        raise ClusterChangeError(f"item {item['item_id']} names no cluster change draft")
    if str(item.get("short_code") or "") != m.group(1)[:CODE_LEN]:
        raise ClusterChangeError(f"item {item['item_id']}'s short code is not its draft's")
    return name, m.group(1)


def check_digest(ws: Path, item: Mapping[str, Any], digest: Any) -> None:
    """Refused unless `digest` (the short code, or more of the draft's
    sha256) names the draft this card asks about (`--digest` on `ascender
    inbox answer`, issue #418)."""
    _, sha = _item_draft(ws, item)
    want = str(digest or "").strip().lower()
    if len(want) < CODE_LEN or not sha.startswith(want):
        raise ClusterChangeError(f"--digest ({want or 'none'}) does not name this card's draft "
                                 f"(its short code is {sha[:CODE_LEN]}); show the card again "
                                 "and ask the owner again")


def answer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any],
           environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on the owner's answer to a cluster-change card: from an answer
    file (source inbox: `choice: go` with the card's `code:`; the file's
    text is the owner's words) or live (chat, the page: `quote`). A live go
    with `by_digest` (`ascender inbox answer --digest`, already checked
    against this card by `check_digest`) needs the owner's words but not the
    code in them (issue #418)."""
    unattended.refuse_if_set("changing cluster.yaml", environ)
    name, digest = _item_draft(ws, item)
    src = str(ans.get("source") or "inbox")
    choice = str(ans.get("choice") or "").strip().lower()
    iid = str(item["item_id"])
    if choice in ("no", "reject"):
        res = decide(ws, name, "reject", digest=digest, who=str(ans.get("who") or ""),
                     source=src, note=ans.get("note"), item=iid, environ=environ)
        return f"cluster change {name}: {res['state']}"
    if choice != "go":
        raise ClusterChangeError(f"choice {choice!r}: write go or no")
    if src == "inbox":
        fields = dict(ans.get("fields") or {})
        try:
            inbox.check_answer(fields, iid=iid, code=str(item.get("short_code") or ""))
        except inbox.InboxError as exc:
            raise ClusterChangeError(f"the answer is refused: {exc}") from None
        quote = str(ans.get("text") or "") or inbox.render_answer(fields).decode("utf-8")
        by_digest = False
    else:
        quote = str(ans.get("quote") or "")
        by_digest = bool(ans.get("by_digest"))
    res = decide(ws, name, "approve", digest=digest, who=str(ans.get("who") or ""),
                 source=src, quote=quote, note=ans.get("note"), item=iid, environ=environ,
                 code_in_words=not by_digest)
    return (f"cluster change {name}: {res['state']}"
            + (f"; cluster.yaml written, the old file kept as {res['backup']}"
               if res.get("backup") else ""))


def status(ws: Path) -> list[dict[str, Any]]:
    """Every cluster change draft and where it stands."""
    out = []
    root = Path(ws) / ROOT
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if not (d / "change.json").is_file():
            continue
        try:
            dr = load(ws, d.name)
        except (ClusterChangeError, ValueError) as exc:
            out.append({"name": d.name, "folder": _rel(ws, d), "state": f"unreadable: {exc}"})
            continue
        last = _decided(ws, d.name)
        state = "draft"
        if last is not None:
            state = ("approved" if last["kind"] == CHANGED else "rejected") + \
                ("" if last["detail"].get("sha256") == dr["sha256"]
                 else " (the draft changed after)")
        elif _sha((Path(ws) / "cluster.yaml").read_bytes()) != dr["base_sha256"]:
            state = "out of date (cluster.yaml changed since; draft again)"
        out.append({"name": d.name, "folder": _rel(ws, d), "sha256": dr["sha256"],
                    "state": state, "why": dr.get("why"),
                    "lines": (dr.get("explain") or {}).get("lines") or []})
    return out


def out_of_date(ws: Path, item: Mapping[str, Any]) -> Optional[str]:
    """Why a go on this cluster-change card is refused now: cluster.yaml
    changed since its draft (issue #252). Several cards drafted from the
    same file wait together; the first go changes the file, and every other
    go is then refused. The card says so, and names the change that moved
    the file when one did, so it does not just look stuck. None while a go
    would still apply, once this draft was decided, or when the card, its
    draft or the file can't be read."""
    try:
        name, _ = _item_draft(ws, item)
        dr = load(ws, name)
        now = _sha((Path(ws) / "cluster.yaml").read_bytes())
    except (ClusterChangeError, OSError, ValueError):
        return None
    last = _decided(ws, name)
    if now == dr["base_sha256"] or (
            last is not None and (last.get("detail") or {}).get("sha256") == dr["sha256"]):
        return None
    moved = next((e for e in reversed(_events(ws)) if e.get("kind") == CHANGED
                  and (e.get("detail") or {}).get("cluster_before_sha256")
                  == dr["base_sha256"]), None)
    by = ""
    if moved is not None:
        det = moved.get("detail") or {}
        by = (f": cluster change {det.get('name')} was approved on "
              f"{str(moved.get('at') or '')[:10]} ({moved.get('event_id')})")
    return (f"Out of date. cluster.yaml changed since this change was drafted{by}. A go here "
            "is refused and writes nothing. Draft the same edits again from the file as it "
            "is now, and answer the new card; answer no on this one, or leave it.")


# --------------------------------------------------------------------------- #
# Pool-change answers draft the edit
# --------------------------------------------------------------------------- #


def _signal(ws: Path, item: Mapping[str, Any]) -> dict[str, Any]:
    """The change signal behind a pool-change item, from changes/<day>.json
    (its key and facts)."""
    p = Path(ws) / "changes" / f"{item.get('day')}.json"
    if not p.is_file():
        return {}
    doc = json.loads(p.read_text(encoding="utf-8"))
    rec = next((r for r in doc.get("inbox") or [] if r.get("item_id") == item.get("item_id")),
               {})
    key = list(rec.get("key") or [])
    pools = doc.get("pools") if isinstance(doc.get("pools"), Mapping) else {}
    for part in pools.values():
        for t in part if isinstance(part, list) else []:
            if isinstance(t, Mapping) and [t.get("kind"), *(t.get("key") or [])] == key:
                return dict(t, key=key)
    return {"key": key}


def _epps_of_ip(ws: Path, day: str, namespace: str, ip: str) -> list[str]:
    """The EPPs that report InferencePool `ip` in `namespace` on `day`, from
    that day's traffic check."""
    p = Path(ws) / "snapshots" / day / "verdict" / "summary.json"
    if not p.is_file():
        return []
    s = json.loads(p.read_text(encoding="utf-8"))
    rows = (((s.get("cluster_checks") or {}).get("traffic") or {}).get("cluster") or {}) \
        .get("epps") or []
    return sorted(r["name"] for r in rows if r.get("namespace") == namespace and r.get("name")
                  and ip in (r.get("inference_pools") or []) and (r.get("traffic") or 0) > 0)


def _safe_id(text: str) -> str:
    pid = scope.safe_pool_id(text)
    if pid is None:
        raise ClusterChangeError(f"{text!r} does not make a pool ID; name the pool in value:")
    return pid


def ops_active_active(cluster: scope.Cluster, pid: str, epps: Sequence[str],
                      day: Optional[str]) -> list[dict[str, Any]]:
    """The edits that say "these routers serve together": the pool's
    epp_mode becomes active-active, and each EPP of the set is active (from
    `day` when it was not active yet). Nothing is demoted."""
    if pid not in cluster.pool_ids():
        raise ClusterChangeError(f"pool {pid} is not declared in cluster.yaml")
    names = [str(e) for e in epps if str(e).strip()]
    if len(names) < 2:
        raise ClusterChangeError(f"active-active needs two or more routers; the item names "
                                 f"{', '.join(names) or 'none'}")
    if any("/" in n for n in names):
        raise ClusterChangeError("a router with no app label cannot be named in cluster.yaml "
                                 "this way; give it a match: by hand")
    ops: list[dict[str, Any]] = []
    if cluster.epp_mode(pid) != "active-active":
        ops.append({"op": "set_epp_mode", "pool": pid, "mode": "active-active"})
    for n in names:
        ops += ops_router(cluster, pid, n, "active", day)
    return ops


def ops_router(cluster: scope.Cluster, pid: str, epp: str, role: str,
               day: Optional[str]) -> list[dict[str, Any]]:
    """One router's role, from `day`: [] when cluster.yaml already says so."""
    if "/" in epp or not epp:
        raise ClusterChangeError(f"router {epp!r} has no name cluster.yaml can hold")
    pool = cluster.pool(pid)
    e = cluster.epp(epp, pool.namespace)
    if e is not None and e.pool != pid:
        raise ClusterChangeError(f"EPP {epp} is declared for pool {e.pool}, not {pid}")
    if e is not None and e.role == role:
        return []
    return [{"op": "set_epp", "name": epp, "pool": pid, "role": role, "since": day or None}]


def ops_for_pool_change(ws: Path, item: Mapping[str, Any], choice: str,
                        value: Optional[str]) -> tuple[list[dict[str, Any]], str]:
    """(edits, why) for the owner's `declare`, `retire` or `fix` on a
    pool-change item. ClusterChangeError, saying what to give, when the item
    does not say enough. `value` may name a pool: `declare` with the name of
    a declared pool adds the InferencePool to it (for a second router of the
    same pool, such as a decode router), and a new pool ID names the new
    pool."""
    sig = _signal(ws, item)
    key = list(sig.get("key") or [])
    kind = str(key[0]) if key else ""
    day = str(item.get("day") or "")
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    value = str(value or "").strip() or None
    if kind in ("possible-new-pool",) and choice == "declare":
        ns, ip = str(sig.get("namespace") or key[1]), str(sig.get("inference_pool") or key[2])
        epps = [str(e) for e in sig.get("epps") or []] or _epps_of_ip(ws, day, ns, ip)
        here = cluster.pools_in_namespace(ns)
        if value and value in cluster.pool_ids():
            target = cluster.pool(value)
            if target.namespace != ns:
                raise ClusterChangeError(f"pool {value} is in namespace {target.namespace}, not "
                                         f"{ns}")
            ops: list[dict[str, Any]] = [{"op": "add_inference_pool", "pool": value,
                                          "inference_pool": ip}]
            why = (f"InferencePool {ip} in {ns} is pool {value}'s too (another router of the "
                   f"same pool), as the owner answered on {item['item_id']}")
            pid = value
        else:
            pid = _safe_id(value or ip)
            if pid in cluster.pool_ids():
                raise ClusterChangeError(f"pool {pid} is already declared; to add {ip} to it, "
                                         f"answer declare with value: {pid}")
            ops = [{"op": "add_pool", "pool": pid, "namespace": ns, "inference_pool": ip}]
            why = (f"watch InferencePool {ip} in {ns} as its own pool, as the owner answered "
                   f"on {item['item_id']}")
            if here:
                why += (f"; namespace {ns} already holds pool(s) "
                        f"{', '.join(p.id for p in here)}: if {ip} is another router of one of "
                        "them, answer declare with value: <that pool> instead")
        for e in epps:
            if "/" in e or not e:
                continue
            if cluster.epp(e, ns) is None:
                ops.append({"op": "set_epp", "name": e, "pool": pid, "role": "active",
                            "since": day or None})
        return ops, why
    if kind == "servers-undeclared-ns" and choice == "declare":
        ns = str(sig.get("namespace") or key[1])
        here = cluster.pools_in_namespace(ns)
        if here:
            return [], f"namespace {ns} holds pool {here[0].id} now"
        pid = _safe_id(value or ns)
        if pid in cluster.pool_ids():
            raise ClusterChangeError(f"pool {pid} is already declared in namespace "
                                     f"{cluster.pool(pid).namespace}; name the new pool in "
                                     "value:")
        return [{"op": "add_pool", "pool": pid, "namespace": ns}], \
            (f"watch the vLLM servers in namespace {ns} as pool {pid}, as the owner answered "
             f"on {item['item_id']}")
    if kind == "epps-together" and choice == "active-active":
        pid = str(sig.get("pool_id") or key[1])
        epps = [str(e) for e in sig.get("epps") or []] or str(key[2]).split("+")
        return ops_active_active(cluster, pid, epps, day), \
            (f"pool {pid}'s routers {' + '.join(epps)} serve together: active-active, as the "
             f"owner answered on {item['item_id']}")
    if kind == "router-joined" and choice == "add":
        pid, epp = str(key[1]), str(key[2])
        return ops_router(cluster, pid, epp, "active", day), \
            (f"router {epp} serves active-active pool {pid}: active from {day}, as the owner "
             f"answered on {item['item_id']}")
    if kind == "router-left" and choice == "retire":
        pid, epp = str(key[1]), str(key[2])
        return ops_router(cluster, pid, epp, "retired", day), \
            (f"router {epp} of pool {pid} is gone: retired from {day}, as the owner answered "
             f"on {item['item_id']}")
    if kind == "pool-no-servers" and choice == "retire":
        pid = str(key[1])
        if pid not in cluster.pool_ids():
            raise ClusterChangeError(f"pool {pid} is not declared any more; nothing to retire")
        return [{"op": "retire_pool", "pool": pid}], \
            f"pool {pid} had no servers on {day}: retired, as the owner answered on " \
            f"{item['item_id']}"
    if choice == "fix":
        if not value:
            raise ClusterChangeError(
                "a fix needs the edit: answer again with value: naming it, for example "
                "`server_label POOL=LABEL=VALUE`, `inference_pool POOL=IP[,IP]` or "
                "`epp NAME=POOL:ROLE[:SINCE]`; or draft it with `ascender cluster change draft`")
        verb, _, rest = value.partition(" ")
        table = {"server_label": "set_server_label", "inference_pool": "set_inference_pool",
                 "epp": "set_epp"}
        if verb not in table:
            raise ClusterChangeError(f"value {value!r}: start it with server_label, "
                                     "inference_pool or epp")
        ops = parse_ops(**{table[verb]: [rest.strip()]})
        return ops, f"fix ({kind or 'pool change'}), as the owner answered on {item['item_id']}"
    if choice == "declare":
        raise ClusterChangeError(
            f"a declare on a {kind or 'pool-change'} item does not say which pool, namespace "
            "and InferencePool to add; draft it with `ascender cluster change draft "
            "--add-pool ID=NAMESPACE[:INFERENCEPOOL]`")
    raise ClusterChangeError(f"{choice} on a {kind or 'pool-change'} item drafts no edit")


def draft_for_pool_change(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any]
                          ) -> dict[str, Any]:
    """Draft the cluster.yaml edit the owner's answer asks for, and its go
    card. The answer itself changes nothing: the go does."""
    ops, why = ops_for_pool_change(ws, item, str(ans.get("choice")), ans.get("value"))
    if ans.get("note"):
        why += f" (the owner's note: {' '.join(str(ans['note']).split())})"
    name = re.sub(r"[^a-z0-9-]+", "-", f"from-{item['item_id']}".lower()).strip("-")[:63]
    return draft(ws, why=why, by=CREATED_BY, ops=ops, name=name,
                 from_item=str(item["item_id"]), pool_id=_pool_of_ops(ops))


def apply_pool_change(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
                      source: str, grant: Any = None,
                      environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner's declare, retire or fix, made at once: drafted with no go
    card, then written as the owner's (apply_owner), or, given a grant (an
    answer file read unattended), under the standing rule."""
    ops, why = ops_for_pool_change(ws, item, str(ans.get("choice")), ans.get("value"))
    return apply_ops(ws, item, ans, ops, why, source=source, grant=grant, environ=environ)


def apply_ops(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any],
              ops: Sequence[Mapping[str, Any]], why: str, *, source: str, grant: Any = None,
              environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The edits an owner's answer on an item names, made at once, as
    `apply_pool_change` makes them (an `active-active` answer on a split's
    epp-rollout item uses it too)."""
    if not ops:
        raise ClusterChangeError("no change: cluster.yaml already says so")
    if ans.get("note"):
        why += f" (the owner's note: {' '.join(str(ans['note']).split())})"
    name = re.sub(r"[^a-z0-9-]+", "-", f"from-{item['item_id']}".lower()).strip("-")[:63]
    iid = str(item["item_id"])
    dr = draft(ws, why=why, by=CREATED_BY, ops=ops, name=name, from_item=iid,
               pool_id=_pool_of_ops(ops), ask=False, note_words="the owner's answer")
    if grant is not None:
        res = apply_under_rule(ws, dr["name"], grant=grant, item=iid,
                               extra={"answer": ans.get("choice"), "answered_by": ans.get("who")})
    else:
        res = apply_owner(ws, dr["name"], who=str(ans.get("who") or ""), source=source,
                          item=iid, choice=str(ans.get("choice")), note=ans.get("note"),
                          environ=environ)
    return dict(res, words=dr["words"])


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _run(args: Any) -> int:
    from ascender.recorder import cli as rcli
    import os
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        if args.action == "list":
            rows = status(ws)
            for r in rows:
                print(f"{r['name']}: {r['state']}"
                      + (f" (sha256 {r['sha256'][:CODE_LEN]})" if r.get("sha256") else ""))
                for line in r.get("lines") or []:
                    print(f"  {line}")
            if not rows:
                print(f"no cluster change draft ({ROOT}/<name>/)")
            return 0
        if args.action == "show":
            dr = load(ws, args.name)
            print(card_text(ws, dr))
            return 0
        if args.action == "draft":
            ops = parse_ops(add_inference_pool=args.add_inference_pool or [],
                            set_inference_pool=args.set_inference_pool or [],
                            add_pool=args.add_pool or [],
                            set_server_label=args.set_server_label or [],
                            set_epp_mode=args.set_epp_mode or [],
                            set_epp=args.set_epp or [], retire_pool=args.retire_pool or [],
                            set_ca_bundle=args.set_ca_bundle,
                            set_cost_limit=args.set_cost_limit,
                            clear_cost_limit=args.clear_cost_limit,
                            set_loop_limits=args.set_loop_limits,
                            set_prometheus_url=args.set_prometheus_url,
                            set_kube_context=args.set_kube_context,
                            set_kube_server=args.set_kube_server,
                            set_min_pause=args.set_min_pause,
                            set_max_parallel=args.set_max_parallel,
                            set_notify_command=args.set_notify_command,
                            clear_notify_command=args.clear_notify_command,
                            set_helper_command=args.set_helper_command,
                            set_helper_folder=args.set_helper_folder,
                            clear_helper_command=args.clear_helper_command)
            res = draft(ws, why=args.why, by=args.by, ops=ops,
                        file=Path(args.file) if args.file else None, name=args.name)
            print(f"cluster change {res['name']} ({res['folder']}, sha256 {res['sha256'][:12]})")
            for line in res["words"]:
                print(f"  {line}")
            print(f"the owner's go card: {res['item']} (short code {res['code']})")
            print("cluster.yaml is not changed until the owner gives their go.")
            return 0
        res = decide(ws, args.name, args.action, digest=args.digest, who=args.who,
                     source="chat", quote=getattr(args, "quote", None), note=args.note,
                     code_in_words=False)
        print(f"cluster change {res['name']}: {res['state']} (event {res['event']})"
              + (f"; the old file is kept as {res['backup']}" if res.get("backup") else ""))
        if res["state"] == "approved":
            from ascender import owner_words
            print(owner_words.WARNING)
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (ClusterChangeError, inbox.InboxError, ledger.EventError, scope.ScopeError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(top: Any) -> None:
    p = top.add_parser("cluster", help="cluster.yaml: draft it from the cluster, pick up the "
                                       "detected changes, or draft a change and apply it "
                                       "with the owner's go")
    sub = p.add_subparsers(dest="cluster_command", required=True)
    q = sub.add_parser("change", help="draft a change to cluster.yaml, then the owner's go "
                                      "applies it")
    csub = q.add_subparsers(dest="action", required=True)

    def ws(c: Any) -> Any:
        c.add_argument("--workspace", default=None)
        c.set_defaults(func=_run)
        return c

    c = ws(csub.add_parser("draft", help="write the proposed cluster.yaml beside the file, "
                                         "explain it, and ask the owner for their go"))
    c.add_argument("--why", required=True, help="the reason (goes in the file and the history)")
    c.add_argument("--by", required=True, help="who drafts it")
    c.add_argument("--name", default=None, help="the draft's name (default: <day>-<pool>)")
    c.add_argument("--file", default=None, help="the whole proposed cluster.yaml instead of "
                                                "the edits below")
    c.add_argument("--add-inference-pool", action="append", metavar="POOL=IP",
                   help="add an InferencePool to a declared pool (another router of the pool)")
    c.add_argument("--set-inference-pool", action="append", metavar="POOL=IP[,IP...]",
                   help="set a pool's InferencePool(s)")
    c.add_argument("--add-pool", action="append", metavar="ID=NAMESPACE[:IP]",
                   help="declare a new pool")
    c.add_argument("--set-server-label", action="append", metavar="POOL=LABEL=VALUE",
                   help="set a pool's server label")
    c.add_argument("--set-epp-mode", action="append",
                   metavar="POOL=" + "|".join(scope.EPP_MODES),
                   help="set how a pool's routers (EPPs) serve: one (one serves, the rest are "
                        "spare), failover (one at a time) or active-active (all at once)")
    c.add_argument("--set-epp", action="append", metavar="NAME=POOL:ROLE[:SINCE]",
                   help="add an EPP, or change its pool, role or since")
    c.add_argument("--retire-pool", action="append", metavar="ID",
                   help="retire a pool and its EPPs (their lines are kept as comments)")
    c.add_argument("--set-ca-bundle", default=None, metavar="PATH",
                   help="set prometheus.ca_bundle: the CA file for the Prometheus route (from "
                        "`cluster discover ca`), stored as its full path")
    lim = c.add_mutually_exclusive_group()
    lim.add_argument("--set-cost-limit", default=None, metavar="hours=H,dollars=D",
                     help="set guide.free_run_limit, the standing rule's cost limit for a "
                          "simulator run (either part, or both)")
    lim.add_argument("--clear-cost-limit", action="store_true",
                     help="take the cost limit out: every simulator run asks again")
    c.add_argument("--set-loop-limits", default=None, metavar="steps=N,captures=N",
                   help="set guide.loop_limits, the cheap loop's limits (a part left out "
                        "takes its default)")
    c.add_argument("--set-prometheus-url", default=None, metavar="URL",
                   help="set prometheus.url: the Prometheus server every daily read goes to")
    c.add_argument("--set-kube-context", default=None, metavar="NAME",
                   help="set kubernetes.context: the kubeconfig context kubectl reads with")
    c.add_argument("--set-kube-server", default=None, metavar="URL",
                   help="set kubernetes.server: the API server that context must name")
    c.add_argument("--set-min-pause", default=None, metavar="SECONDS",
                   help="set prometheus.min_pause_s: the shortest pause between Prometheus "
                        f"requests a --pause may ask for (0 to {pace.DEFAULT_PAUSE_S:g}; "
                        "missing means the default)")
    c.add_argument("--set-max-parallel", default=None, metavar="N",
                   help="set prometheus.max_parallel_requests: the most Prometheus requests "
                        f"open at once (1 to {pace.HARD_MAX_PARALLEL}; missing means 1)")
    note = c.add_mutually_exclusive_group()
    note.add_argument("--set-notify-command", default=None, metavar="JSON_LIST",
                      help="set guide.notify_command, the program run once per decision "
                           "that waits on you, as a JSON list: '[\"notify-send\", "
                           "\"Ascender\"]' (no shell)")
    note.add_argument("--clear-notify-command", action="store_true",
                      help="take the notify command out: nothing is run")
    c.add_argument("--set-helper-command", default=None, metavar="JSON_LIST",
                   help="set guide.helper_command, the agent the local page's helper bot "
                        "runs once per question, as a JSON list: '[\"claude\", \"-p\"]' "
                        "(no shell)")
    c.add_argument("--set-helper-folder", default=None, metavar="PATH",
                   help="set guide.helper_folder, the folder the helper's agent runs in")
    c.add_argument("--clear-helper-command", action="store_true",
                   help="take the helper bot's command and folder out")
    c = ws(csub.add_parser("approve",help="the owner's go on a draft (chat)"))
    c.add_argument("name")
    c.add_argument("--digest", required=True, help="the draft's sha256 (12+ characters)")
    c.add_argument("--who", required=True)
    c.add_argument("--quote", required=True, help="the owner's reply, word for word (it need "
                                                  "not hold the short code: --digest names it)")
    c.add_argument("--note", default=None)
    c = ws(csub.add_parser("reject", help="the owner's no on a draft (chat)"))
    c.add_argument("name")
    c.add_argument("--digest", required=True)
    c.add_argument("--who", required=True)
    c.add_argument("--note", default=None)
    c = ws(csub.add_parser("list", help="each cluster change draft and where it stands"))
    c = ws(csub.add_parser("show", help="a draft's go card text"))
    c.add_argument("name")
    from ascender import cluster_discover
    cluster_discover.add_parser(sub)
    from ascender import cluster_pickup
    k = sub.add_parser("pick-up", help="put the cluster changes the daily check found into "
                                       "cluster.yaml, under the standing rule (the ones it "
                                       "can't tell wait on the owner)")
    k.add_argument("--workspace", default=None)
    k.add_argument("--dry-run", action="store_true", help="say what it would do; write nothing")
    k.add_argument("--json", action="store_true")
    k.set_defaults(func=cluster_pickup.run_cmd)
