# detectors/core

Shared plumbing for the three detectors (rule pack, peer group, headroom).
Phase 1 step 1 built it; steps 3 to 12 ported the three tools onto it. This
file is the contract they keep.

Import as `from detectors.core import prom, safety, scope, traffic, replies, timing, files, facts`.
Python 3.11+. Only outside libraries: `requests` (only `prom.py`, imported
lazily) and `PyYAML` (only `scope.load_cluster`, imported lazily).

Tests: `python -m pytest -q` from the repo root runs them, with every
other test in the repo.

## Rules every module keeps

- Read requests only. `prom.PromClient.send` is the only network call under
  `detectors/`. GET only, one host, three paths.
- No subprocess, no scheduling, no sleeping, no agent product names (A10).
  `tests/test_rules.py` scans the source for all of these.
- No `kubernetes`, `httpx`, `urllib3`, `http.client`, `aiohttp`, `socket`
  imports. Only `prom.py` imports `requests`.
- Every write goes through `files.py`: temp file in the same folder, fsync,
  then rename.
- Missing is never zero. A failed reply has `ok=False` and non-empty
  `error`. A reply that was never recorded raises `ReplyNotRecorded`. A
  non-finite value is `None`. Unreadable inputs to the traffic check give
  `unknown`, never a share of 0.

## Modules

| Module | What it does | Network | Files |
| --- | --- | --- | --- |
| `safety.py` | one refusal list; startup check; secret scrubbing | no | no |
| `prom.py` | the read-only Prometheus client and the `PromReader` interface | yes (only here) | no |
| `replies.py` | reply record format; `ReplyWriter`; `SnapshotClient`; `FixtureClient` | no | via `files.py` |
| `scope.py` | `cluster.yaml`; per-pool variables; `substitute`; query linter | no | reads cluster.yaml |
| `traffic/` | per-pool traffic check; server-to-pool inference (a package, below) | no | no |
| `timing.py` | one moment per run; folder/window names; run kinds; output header | no | no |
| `files.py` | atomic writes | no | yes |
| `cli_args.py` | `at_least(n)`: the argparse type every whole-number option takes (a value below `n` is refused when the command line is read) | no | no |
| `facts.py` | per-pool facts in the workspace: rule fitting, baselines, cost model path, model, expected pods | no | reads them; `copy_facts` writes via `files.py` |

`files.py` is a seventh module, not in the original list: the rule "every
write is temp file then rename" needs one home that the source scan can check.

---

## safety.py

```python
INFERENCE_ENV_PATTERNS = ("*INFERENCE_ENDPOINT*", "*INFERENCE_URL*", "*MODEL_URL*",
                          "*MODEL_ENDPOINT*", "*LLM_BASE_URL*", "*VLLM_*_URL*")
WRITE_CREDENTIAL_ENV_NAMES = ("KUBE_TOKEN", "KUBECONFIG_WRITE", "OC_TOKEN_ADMIN")
KUBE_MODULES = ("kubernetes", "openshift", "kubernetes_asyncio")
PLACEHOLDER = "***"; PLACEHOLDER_REDACTED = "[REDACTED]"

class SafetyError(RuntimeError)          # a refusal; nothing was sent
class ConfigError(SafetyError)           # missing/malformed config (no URL, missing token file)
@dataclass(frozen=True) class Refusal: check: str; name: str; message: str
    # check is "inference_env" | "write_credential" | "kube_module"

find_inference_env(environ=None, *, patterns=INFERENCE_ENV_PATTERNS, require_value=False) -> list[str]
find_write_credentials(environ=None, *, names=WRITE_CREDENTIAL_ENV_NAMES, require_value=False) -> list[str]
find_kube_modules(*, modules=KUBE_MODULES, find_spec=None) -> list[str]
check_environment(environ=None, *, inference_patterns=..., write_names=..., kube_modules=...,
                  require_value=False, check_kube=True, find_spec=None) -> list[Refusal]
startup_check(environ=None, **check_environment_kwargs) -> dict[str, bool]
names_in(refusals, check) -> list[str]

secret_list(secrets) -> tuple[str, ...]          # str | None | iterable -> non-empty, longest first
scrub(text, secrets, placeholder="***") -> str
scrub_obj(obj, secrets, placeholder="***") -> Any # every string in a JSON value, keys too
class ScrubFilter(logging.Filter)(secrets_or_callable, placeholder="***")
```

- `environ=None` means `os.environ`. Results are sorted names.
- Inference names are matched with `fnmatch` on the UPPER-CASED name. The
  list is the union of the three tools. Vendor API-key names are not on it
  (A4). `require_value=False` (default) refuses on the name alone.
- Write credentials are exact, case-sensitive names. Default: refused when
  the name merely exists, even empty (A11).
- Kube modules: refused when `importlib.util.find_spec(name)` finds them.
  Nothing is imported.
- `check_environment` order: all inference names, then write credentials,
  then kube modules. Never raises.
- `startup_check` raises `SafetyError("refusing to run: " + " ".join(messages))`
  or returns `{"no_inference_config": True, "no_write_credentials": True,
  "no_kube_client": <check_kube>}`.
- `ScrubFilter` takes a string, list, or zero-argument callable (read at log
  time). It rewrites `record.msg` and clears `record.args` only when a secret
  was found.

## prom.py

```python
PATH_QUERY = "/api/v1/query"; PATH_RANGE = "/api/v1/query_range"
PATH_BUILDINFO = "/api/v1/status/buildinfo"; ALLOWED_PATHS = frozenset({...the three...})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
INFERENCE_PATH_RE   # /v1/(chat/)?completions, /v1/embeddings, /generate, /tokenize, /infer
DEFAULT_TIMEOUT_S = 30.0

normalize_base_url(url) -> str
check_base_url(url, *, local_hosts=LOCAL_HOSTS) -> None
resolve_token(token_file=None, environ=None) -> str
token_file_reader(path) -> Callable[[], str]

@dataclass(frozen=True) class RetryPolicy:
    attempts: int = 3
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})
    retry_transport: bool = True
    backoff_s: tuple[float, ...] = (2.0, 6.0)
    wait: Callable[[float], None] | None = None      # None: no waiting at all
    def delay(self, try_index: int) -> float          # backoff_s[min(i, len-1)]
NO_RETRY = RetryPolicy(attempts=1)

@dataclass class Budget:
    max_requests: int | None = None; max_seconds: float | None = None
    clock = time.monotonic; started: float | None = None; used_requests: int = 0
    def start(self); def spent(self) -> str | None; def take(self) -> str | None

class PromReader(Protocol):    # what every client offers
    def ask(self, q: Question) -> Reply
    def query(self, promql, *, at=None, label="", timeout=None) -> Reply
    def query_range(self, promql, *, start, end, step, label="", timeout=None) -> Reply
    def buildinfo(self, *, timeout=None) -> Reply
    def close(self) -> None

class PromClient(url, *, token=None, verify=True, timeout=30.0, retry=RetryPolicy(),
                 budget=None, allowed_paths=ALLOWED_PATHS, session=None,
                 follow_redirects=False, tool="", pool="_cluster", default_at=None,
                 recorder=None, check_env=True, environ=None, placeholder="***",
                 base_headers=None, pass_verify=True, pass_redirects=True,
                 headers_on_session=False)
    .base_url -> str            # normalised base, NO path, e.g. "https://h:9091"
    .host -> str                # lower-cased netloc
    .request_count: int         # every send, retries included (thread-safe)
    .tool, .pool, .default_at, .recorder
    .secrets() -> tuple[str, ...]    # every token value used so far
    .check_url(url) -> None          # SafetyError if other scheme/host/path or inference path
    .send(method, path, params, *, timeout=None) -> response   # the only outbound call
    .ask(q, *, params=None, timeout=None, retry=None) -> Reply
    .query(promql, *, at=None, label="", timeout=None, retry=None) -> Reply
    .query_range(promql, *, start, end, step, label="", timeout=None, retry=None) -> Reply
    .buildinfo(*, timeout=None, retry=None) -> Reply        # retry= overrides the policy for one call
    .close() -> None                 # closes the session, then the recorder

client_from_settings(prometheus: Mapping, **PromClient_kwargs) -> PromClient
    # cluster.yaml's prometheus block: url, token_file (read at every request), ca_bundle
```

**URL.** `normalize_base_url`: strip spaces, strip trailing `/`, then drop ONE
trailing suffix, first match of `/api/v1/query_range`, `/api/v1/status/buildinfo`,
`/api/v1/query`, `/api/v1`, then strip `/` again. `check_base_url` raises
`ConfigError` for an empty URL; `SafetyError` when the scheme is not http/https,
there is no host, http is used for a host not in `local_hosts`, any path is
left, or there is a query, fragment or user info.

**Token.** `resolve_token`: first hit wins: `token_file` argument, then
`PROM_TOKEN_FILE`, then `PROM_TOKEN`; stripped; `""` when none. A named file
that is missing raises `ConfigError`. `~` is expanded. `token=` on the client
may be a string, a callable (called at every send; `token_file_reader(path)`
re-reads the file each time and raises `ConfigError` if it is missing or
empty), or None (no Authorization header). The token is never in `repr`,
never in a `Reply`, and is scrubbed from every error, body and raw text.

**Construction.** In order: `safety.startup_check(environ)` when `check_env`
(default True: the strict check, kube modules included); normalise and check
the URL; `allowed_paths` must be a subset of `ALLOWED_PATHS` (else
`SafetyError`); `retry.attempts >= 1` (else `ConfigError`); `session=None`
creates `requests.Session()`.

**Sending.** `send` refuses any method but `"GET"` (`SafetyError`), checks the
URL, reads the token, then calls

    session.get(base_url + path, params=dict(params), timeout=timeout or client timeout,
                headers=base_headers + Authorization,      # unless headers_on_session
                verify=verify,                              # if pass_verify
                allow_redirects=follow_redirects)           # if pass_redirects

`base_headers=None` means `{"Accept": "application/json"}`; `{}` sends only
`Authorization: Bearer <token>`. `headers_on_session=True` does
`session.headers.update(headers)` before each call and passes no `headers=`.
`pass_redirects=False` leaves the session's default (requests follows
redirects); use it only to keep a port's test doubles working.

**Asking.** `ask` never raises for a failed request; only `SafetyError`
(including `ConfigError` from the token source) escapes. Loop over tries:

1. With a budget: `budget.take()`; if spent, return a failed Reply, kind
   `budget`, error `"not sent: <reason>"`, `attempts` = tries already made.
2. `send`. An exception other than `SafetyError` is a transport failure:
   retried if `retry_transport` and tries are left (calling `wait(delay(i))`
   when `wait` is set), else a failed Reply, kind `transport`, error
   `"<ExcType>: <message>"`, `http_status=None`, `body=None`.
3. A status in `retry_statuses` with tries left: wait, retry.
4. Otherwise read the reply: `body = resp.json()`; if that fails,
   `body = {"_raw_text": text[:4000]}` (or None for empty text). Body is
   scrubbed. `ok` is True only for HTTP 200, JSON object, `"status": "success"`.

Error texts (`Reply.error`, also `Reply.failure.detail`), by `failure.kind`:

| kind | when | error |
| --- | --- | --- |
| `redirect` | 3xx | `HTTP <s>: redirect not followed` |
| `not_json` | body not JSON | `HTTP <s>: reply was not JSON` (+ `: <raw text[:400]>`) |
| `prom_error` | 200 but status not success | `Prometheus returned status=<repr>: <error[:400]>` |
| `http` | any other status | `HTTP <s>: <body.error or raw text, [:400]>` |
| `transport` | no HTTP reply | `<ExcType>: <message>` |
| `budget` | not sent | `not sent: request budget of N spent` / `time budget of Ns spent` |

`Reply.failure` (never written to files) also has `attempts`, `exc_type`,
`exc_message` (scrubbed `str(exc)`, for `transport` and `not_json`) and
`text` (scrubbed raw text `[:400]`). Ports rebuild their own error strings
from these plus `http_status` and `body`.

**query / query_range / buildinfo.**
- `query`: `when = at if at is not None else default_at`. Sends
  `{"query": promql}` plus `"time": when` exactly as given (an int stays an
  int; a `datetime` becomes RFC3339). Records
  `Question(tool, label, promql, "instant", time=timing.record_time(when), pool)`;
  with no moment, `time` is the send time.
- `query_range`: an int/float step becomes `"<n>s"`; start/end are sent as
  given and recorded as RFC3339.
- `buildinfo`: `Question(label="_buildinfo", query="")`, GET buildinfo, no params.
- With `recorder` (a `ReplyWriter`), every Reply is written as it returns,
  after the client's tokens are added to the writer's secrets.

## replies.py

The record format (one JSON line per reply, `json.dumps(sort_keys=True,
separators=(",", ":"), allow_nan=False)`; identical bytes to
`ascender/recorder`):

```json
{"body": {...raw Prometheus JSON...} | null,
 "captured_at": "2026-11-20T10:12:01Z",
 "elapsed_s": 0.412 | null,
 "error": null | "non-empty when ok is false",
 "http_status": 200 | null,
 "ok": true,
 "question": {"end": null, "kind": "instant", "label": "...", "pool": "maple",
              "query": "...", "start": null, "step": null,
              "time": "2026-11-17T23:59:59Z", "tool": "rule_pack"}}
```

```python
CLUSTER = "_cluster"; BUILDINFO_LABEL = "_buildinfo"; KINDS = ("instant", "range")
@dataclass(frozen=True) class Question:
    tool: str; label: str; query: str; kind: str = "instant"
    time: str | None = None; start: str | None = None; end: str | None = None
    step: str | None = None; pool: str = "_cluster"
    def key(self) -> str      # tool,label,query,time,start,end,step joined by \x1f (no pool) == recorder's key
    def to_dict(self) -> dict; @staticmethod from_dict(d) -> Question   # unknown fields: ValueError
@dataclass(frozen=True) class Failure:
    kind: str; detail: str; attempts: int = 1; exc_type: str | None = None
    text: str | None = None; exc_message: str | None = None
@dataclass class Reply:
    question: Question; captured_at: str; ok: bool; http_status: int | None = None
    body: Any = None; error: str | None = None; elapsed_s: float | None = None
    failure: Failure | None = None      # in memory only; excluded from equality and records
    def to_record(self) -> dict; @staticmethod from_record(d) -> Reply
    def result(self) -> list            # body.data.result, [] if absent (check ok first)
class ReplyNotRecorded(LookupError)(question, reason="")   # .question, .reason

vector_rows(reply_or_body) -> list[tuple[dict[str, str], float | None]] | None
record_line(reply, *, secrets=(), placeholder="***") -> str
parse_lines(text, source="") -> list[Reply]
read_replies(path) -> list[Reply]          # missing file: []; bad line: ValueError("... line N ...")
write_replies(path, replies, *, secrets=(), placeholder="***") -> Path   # atomic
class ReplyWriter(path, *, errors_path=None, secrets=(), placeholder="***", flush_every=1, keep_ok=True)
    .write(reply); .flush(); .close(); .replies() -> list[Reply]; .add_secrets(s)
    .written: int; .kept_ok: int; context manager
normalize_query(text) -> str               # whitespace runs -> one space, trimmed
strip_query(text) -> str                   # all whitespace outside quotes removed
class SnapshotClient(replies, *, default_at=None, tool=None, pool=None, source="")
    @classmethod from_files(paths, **kw); @classmethod from_snapshot(folder, **kw)
    .find(q) -> Reply | None; .ask(q) -> Reply; .query(promql, *, at=None, label="",
    timeout=None, tool="", pool="_cluster") -> Reply; .query_range(promql, *, start, end, step,
    label="", timeout=None, tool="", pool="_cluster") -> Reply; .buildinfo(*, timeout=None) -> Reply
    .request_count == 0; .asked: int; .missing: list[Question]; .count: int; .default_at
load_fixture_dir(dir) -> dict[str, body]
class FixtureClient(bodies, *, buildinfo_body=None, tool="", pool="_cluster")
    @classmethod from_dir(dir, **kw); .ask/.query/.query_range/.buildinfo -> Reply
```

- `vector_rows`: `None` for a failed Reply, a body whose status is not
  success, or a result type other than `vector`. Each series gives
  `(labels as str->str, float value)`; NaN, ±Inf or unreadable values give
  `None`. An empty vector gives `[]`.
- `record_line`: a failed reply with no error text gets
  `"query failed (no detail)"`. If the body cannot be dumped (or holds NaN),
  `body=null, ok=false, error="reply body could not be saved as JSON: <exc>"`.
  Secrets are scrubbed from every string, then from the final text.
- `ReplyWriter`: loads the file on open. `write` replaces the entry with the
  same `Question.key()`; with `keep_ok=True` a failed reply never replaces an
  ok one (`kept_ok` counts these). New keys append in arrival order. Every
  failed reply is also appended to `errors_path` when given. Files are
  rewritten atomically every `flush_every` writes and at `close()`; nothing is
  written when there is nothing new (no empty file). Thread-safe.
- `SnapshotClient` lookup, in order: buildinfo (label `_buildinfo`, query
  `""`) is matched alone. Else the key is (`normalize_query(query)`, kind,
  moment) where the moment is the Unix second of `time` (instant) or of
  `start`, `end` and the step in seconds (range); `"5m"`, `300` and `"300s"`
  are the same step, and RFC3339/epoch/offset forms of one instant are the
  same. If that misses, the looser key with `strip_query` is used, only when
  it points at exactly one question text. Tool and label are NOT part of the
  key; `tool=`/`pool=` at construction restrict which saved replies may
  answer. Among duplicates an ok reply beats a failed one, and a later line
  beats an earlier one. An instant question with no `time` uses `default_at`;
  with no `default_at` it raises `ReplyNotRecorded` ("names no moment"). A
  saved failure is returned as that failed Reply. A miss raises
  `ReplyNotRecorded` and is appended to `.missing`.
- `from_snapshot(folder)`: reads `folder/replies/*.jsonl` except
  `errors.jsonl`; `default_at` defaults to `manifest.json`'s `moment`;
  `FileNotFoundError` when there are no reply files.
- `FixtureClient`: the rule pack's fixture format (`queries.json` mapping
  PromQL to a body, and/or `*.json` files with `{"query", "response"}`),
  keyed by `normalize_query` (then the looser key), any moment. Missing:
  `ReplyNotRecorded("no fixture for this query")`. A body whose status is not
  success is a failed Reply, kind `prom_error`. `buildinfo()` answers
  `{"status": "success", "data": {"version": "fixture"}}` unless given.

## scope.py

### cluster.yaml

```yaml
cluster_id: <text, required>
prometheus: {url, token_file, ca_bundle}     # optional; used by prom.client_from_settings
pools:                                       # required, non-empty
  - id: <text, unique>                       # stable, no version number
    namespace: <text>                        # required
    server_label: {name: <label>, value: <v>}  # optional; needed when the namespace holds >1 pool
    model: <text>                            # optional
    gpu_type: <text>                         # optional
    expected_servers: <int >= 0>             # optional
    expected_pods: {<role>: <int >= 0>, ...} # optional; per role, in file order (step 8)
    inference_pool: <text> | [<text>, ...]   # optional: the InferencePool name(s) its EPPs report (confirmed);
                                             # a list for a pool behind several routers (prefill and decode)
    role_label: <label>                      # optional, default llm_d_ai_role
    epp_mode: one|failover|active-active     # optional, default one: how its routers serve
                                             # (one: one serves, the rest spare; failover: several,
                                             # one at a time, who serves read from the data;
                                             # active-active: every active router may serve at once)
    <any other key>                          # kept in Pool.extra (later steps: cost model, thresholds)
epps:                                        # optional; HINTS / last confirmed (C4)
  - {name: <app_kubernetes_io_name>, pool: <declared pool id>, role: active|spare|retired, since: <date|null>}
  # an EPP whose series carry no app_kubernetes_io_name: the label that tells it
  # apart, once the owner confirms what the traffic check inferred (its scrape job)
  - {name: <deployment>, pool: <id>, role: active, since: null, match: {label: job, value: <job>}}
provisional_pools:                           # never in a workspace's cluster.yaml: only in the
  - {id: <text>, namespace: <text>, inference_pool: <text>}   # temporary one ascender.provisional writes
```

`provisional_pools` (issue 177 step 2) become `Cluster.provisional`.
`cluster.pool(id)` and `watched_pool_ids()` find them; `pools`,
`pool_ids()` and the namespace helpers stay the declared ones. An id that
is already a pool's is refused.

Refused with `ClusterConfigError` (a `ScopeError`, a `ValueError`): missing
`cluster_id`/`pools`/`id`/`namespace`, repeated pool ids, a bad
`server_label`, negative or non-int `expected_servers`, an EPP naming an
undeclared pool, a role outside the three, an `epp_mode` outside
`EPP_MODES`, an EPP declared twice in one
namespace, two pools with the same `inference_pool` (or one name in both
lists; an empty list or a name twice in one list is refused too) or the same
`server_label` in one namespace, and a pool `id` that is not a safe folder
name (`SAFE_POOL_ID`: letters, digits, `-` and `_`, starting with a letter
or digit, at most 80 long; the tools and the runner name folders by it). A pool with no EPP, or no active EPP, is
allowed. YAML dates become `YYYY-MM-DD` text.

```python
SAFE_POOL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
ROLES = ("active", "spare", "retired"); DEFAULT_ROLE_LABEL = "llm_d_ai_role"; DEFAULT_LOOKBACK = "1d"
EPP_MODES = ("one", "failover", "active-active"); DEFAULT_EPP_MODE = "one"
VARIABLES = ("VLLM_SELECTOR", "NAMESPACE_SELECTOR", "EPP_SELECTOR", "DCGM_SELECTOR",
             "ROLE_LABEL", "NAMESPACE", "EPP_ACTIVE", "LOOKBACK")
@dataclass(frozen=True) class ServerLabel: name: str; value: str
@dataclass(frozen=True) class Pool: id, namespace, server_label=None, model=None, gpu_type=None,
                                    expected_servers=None, inference_pool=None,
                                    role_label="llm_d_ai_role", extra={},
                                    inference_pools=(),  # every name; inference_pool is the first
                                    epp_mode="one"
@dataclass(frozen=True) class Epp: name, pool, role, since=None
@dataclass(frozen=True) class Cluster: cluster_id, pools: tuple[Pool], epps: tuple[Epp] = (),
                                       prometheus: Mapping | None = None, source: str = ""
    .pool(id) -> Pool (ScopeError if undeclared); .pool_ids(); .pools_in_namespace(ns);
    .shares_namespace(id) -> bool; .namespaces() -> sorted list; .epps_for(id, roles=None);
    .active_epps(id); .routers(id) -> active + spare EPPs (the watched routers; who serves
    is read from the data, ascender/routers.py); .epp(name, namespace=None) -> Epp | None
load_cluster(path) -> Cluster; cluster_from_dict(doc, source="") -> Cluster
```

### Per-pool variables

```python
pool_scope(cluster, pool_id, *, active_epps=None, traffic=None, lookback="1d",
           server_label=None, servers=None) -> PoolScope
@dataclass(frozen=True) class PoolScope:
    cluster_id; pool_id; namespace
    values: Mapping[str, str]        # name without $ -> rendered text
    unavailable: Mapping[str, str]   # name without $ -> reason it cannot be rendered
    shared_namespace: bool           # the namespace holds more than one declared pool
    epps: tuple[str, ...]            # EPP names in use, sorted
    epps_from: "traffic" | "cluster.yaml"
    server_label: ServerLabel | None
    server_label_source: "not_needed" | "cluster.yaml" | "inferred" | "missing"
    notes: tuple[str, ...]           # e.g. "server label X=Y is inferred, not confirmed in cluster.yaml"
    def as_dict(self) -> dict        # {"$NAME": text} under "variables"; for a snapshot's stored values
```

Exact rendering (`ns` = the pool's namespace):

| Variable | One pool in the namespace | Several pools in the namespace |
| --- | --- | --- |
| `$NAMESPACE` | `maple-serving` | same |
| `$NAMESPACE_SELECTOR` | `namespace="maple-serving"` | same |
| `$VLLM_SELECTOR` | `namespace="maple-serving"` | `namespace="ns", <label>="<value>"`; unavailable without a label |
| `$DCGM_SELECTOR` | `exported_namespace="maple-serving"` | `exported_namespace="ns", exported_pod=~"p1\|p2"` (one pod: `exported_pod="p1"`); unavailable without `servers` |
| `$EPP_SELECTOR` | one EPP: `app_kubernetes_io_name="maple-production-epp-v7"`; several: `app_kubernetes_io_name=~"a\|b"` | same |
| `$EPP_SELECTOR`, EPP with no app label | `job="<its scrape job>"`: the label the traffic check told it apart by (block `epp_match`), or cluster.yaml's `match` | same |
| `$EPP_SELECTOR`, pods form, routers not named by one app label | `namespace="ns", pod=~"<router>-[bcdfghjklmnpqrstvwxz2456789]{6,10}-[bcdfghjklmnpqrstvwxz2456789]{5}"` (block `epp_selector` form `pods`; see "The pods form" below) | same |
| `$EPP_ACTIVE` | `maple-production-epp-v7`; several: `a,b` | same |
| `$ROLE_LABEL` | `llm_d_ai_role` (or the pool's `role_label`) | same |
| `$LOOKBACK` | the `lookback` argument, default `1d` | same |

- "Several pools in the namespace" also holds when the traffic block lists
  an undeclared InferencePool there (`other_inference_pools`); a note says so.
- Pool members from the endpoint lists (issue 177 step 2): when the traffic
  block has `servers_from: "endpoint_lists"` (a pods day whose carry has
  `scope_by_endpoints`), in every namespace `$VLLM_SELECTOR` is
  `namespace="ns", pod=~"p1|p2"` and `$DCGM_SELECTOR` is
  `exported_namespace="ns", exported_pod=~"p1|p2"`, from the block's
  `endpoint_servers` (one pod: `pod="p1"`), escaped as below; no server label
  is needed and the undeclared-InferencePool note is not added. Else the
  rows above apply, and `PoolScope.servers_from` is `"label"` with the
  block's `servers_why`. A provisional pool (`Cluster.provisional`, read
  from a temporary cluster.yaml's `provisional_pools:`) always counts as
  sharing its namespace; with no list, both selectors are unavailable.
- Separator inside a selector is `, ` (comma space), namespace first.
  Values are PromQL double-quoted strings (`\` and `"` escaped). Several
  values are sorted, de-duplicated, regex-escaped (`.^$*+?()[]{}|\` get a
  backslash, which the string then doubles: `a.b` -> `"a\\.b"`).
- The label for `$VLLM_SELECTOR` in a shared namespace: cluster.yaml's
  `server_label` (`cluster.yaml`), else the `server_label` argument
  (`inferred`, plus a note), else unavailable (`missing`). If both are given
  and differ, cluster.yaml's wins and a note says so.
- EPPs, first match wins: (1) `traffic` = the pool's traffic block: its `epps`;
  if its `epp_rules_stopped` is true, `$EPP_SELECTOR` and `$EPP_ACTIVE` are
  unavailable with reason `"EPP rules are stopped for pool <id> (traffic
  <status>): <reasons joined by '; '>"`. (2) `active_epps`. (3) cluster.yaml's
  `active` EPPs. No EPP at all: unavailable, `"pool <id> has no EPP in use"`.
- A pods-form block (`form: "pods"`) picks the text by its `epp_selector`:
  form `app` gives today's app-label text, byte for byte; form `pods` gives
  `namespace="ns", pod=~"..."` from `pod_pattern_matcher(routers,
  avoid=other_pods)`. The namespace is inside this selector, because pod
  names are unique per namespace only. In a `{...}` block that also holds
  `$NAMESPACE_SELECTOR` (the rule pack's `{$NAMESPACE_SELECTOR,
  $EPP_SELECTOR}`), `substitute` drops the leading `namespace="ns", ` part,
  so the block names the namespace once: `{namespace="ns", pod=~"..."}`.
  `$EPP_SELECTOR` alone keeps it. The rule is keyed on the value (it starts
  with exactly `<$NAMESPACE_SELECTOR>, pod=~`), so a stored mapping gives
  the same text as the PoolScope, and every other value (app label,
  headroom's namespace-in-front case) renders as before. A Deployment's pattern covers every
  ReplicaSet, so a 7-day window still sees the old pods. A pattern that
  would also match another router's pods that day lists the router's own
  pods instead, with a note. Routers with no pod label: unavailable, with
  the reason. The block's `provisional` flag is kept as
  `PoolScope.provisional`.
- `tests/test_scope.py` fills the rule pack's rule-file templates and the
  peer group's metrics.yaml from testdata/cluster-test.yaml and lints every
  template.
- `$EPP_SELECTOR` carries no namespace. Write `{$NAMESPACE_SELECTOR, $EPP_SELECTOR}`
  where today's query has both (rule pack, peer group) and `{$EPP_SELECTOR}`
  where it has only the EPP (headroom).

### Substitution

```python
VARIABLE_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
variables_in(template) -> list[str]          # names without $, first-use order
substitute(template, scope: PoolScope | Mapping[str, str]) -> str
uses_variable(template, name) -> bool
uses_epp_selector(template) -> bool          # uses $EPP_SELECTOR or $EPP_ACTIVE
class ScopeError(ValueError); class UnknownVariable(ScopeError)(name)   # .name
class VariableUnavailable(ScopeError)(name, reason)                     # .name, .reason
```

`$1` and `${1}` (label_replace) are not variables. Every `$NAME` is replaced
in one pass. A name not in `VARIABLES` (any case) raises `UnknownVariable`.
A known name with no value raises `VariableUnavailable` with the scope's
reason (or `"not provided"` for a plain mapping, whose keys may carry `$`).
The rule pack's stop rule: a question whose template `uses_epp_selector` is
skipped when `pool_scope(..., traffic=block)` makes it unavailable; just
catch `VariableUnavailable`.

### The linter

```python
lint_query(template, *, cluster=None, allow_unscoped_epp=False) -> list[LintProblem]
@dataclass(frozen=True) class LintProblem: code: str; message: str
iter_selectors(promql) -> Iterator[Selector]
@dataclass(frozen=True) class Selector: name: str | None; matchers: str; start: int
```

Run on the TEMPLATE, before substitution. `[]` means ok. Codes:

| code | refuses |
| --- | --- |
| `unknown_variable` | `$NAME` not in `VARIABLES` |
| `names_namespace` | a literal `namespace` or `exported_namespace` matcher (`=`, `!=`, `=~`, `!~`) in `{...}` |
| `names_epp` | a literal `app_kubernetes_io_name` matcher in `{...}` |
| `names_pod` | a literal `pod` matcher in `{...}` (a router's or a server's pods come from the scope variables) |
| `names_cluster_value` | with `cluster`: any declared namespace, EPP name, `inference_pool` or server-label value anywhere in the text |
| `display_variable_in_matcher` | `$NAMESPACE` or `$EPP_ACTIVE` inside `{...}` |
| `vllm_scoped_by_namespace_only` | a `vllm:` selector with `$NAMESPACE_SELECTOR` but no `$VLLM_SELECTOR` |
| `vllm_unscoped` | a `vllm:` selector with neither |
| `dcgm_scoped_by_namespace_only` | a `DCGM_` selector with `$NAMESPACE_SELECTOR` but no `$DCGM_SELECTOR` |
| `dcgm_unscoped` | a `DCGM_` selector without `$DCGM_SELECTOR` |
| `epp_unscoped` | an `llm_d_epp_` selector without `$EPP_SELECTOR` (unless `allow_unscoped_epp`) |
| `unscoped_selector` | any other selector with none of the four selector variables (also an `llm_d_epp_` one with `allow_unscoped_epp` and no scope at all) |

`iter_selectors` skips quoted strings, `[...]` (durations, subqueries),
grouping lists after `by`/`without`/`on`/`ignoring`/`group_left`/`group_right`,
function names and keywords, and numbers. A bare `{...}` takes its name from
`__name__="..."`/`__name__=~"..."` (alternatives split on `|`).

## traffic/

A package split by job: `questions.py` (the question texts, reading the
answers, the EPP rows), `check.py` (`check_traffic`), `placement.py`
(router identity, InferencePool placement, the carry), `servers.py` (the
pod checks, `infer_servers`) and `endpoints.py` (each EPP's endpoint list
and the pools built from it). Its `__init__.py` re-exports every name, so
`from detectors.core import traffic` and `traffic.<name>` work as before.

### Questions

```python
TRAFFIC_QUERY = "sum by (namespace, app_kubernetes_io_name) (increase(llm_d_epp_request_total[1d]))"
EPP_POOL_QUERY = ("group by (namespace, app_kubernetes_io_name, name) "
                  "(last_over_time(llm_d_epp_std_dev_kv_cache_utilization[1d]))")
EPP_POOL_FALLBACK_QUERY = "last_over_time(llm_d_epp_ready_endpoints[1d])"
SERVERS_BY_LABEL_QUERY = ("count by (namespace, llm_d_ai_guide) (count by (namespace, llm_d_ai_guide, pod) "
                          "(last_over_time(vllm:kv_cache_usage_perc[1d])))")
TOOL_QUESTIONS = (("traffic", TRAFFIC_QUERY), ("epp_pools", EPP_POOL_QUERY),
                  ("epp_pools_fallback", EPP_POOL_FALLBACK_QUERY))   # what every detector asks
traffic_questions(moment, form="legacy") -> list[Question]   # tool "extra", pool "_cluster", the recorder's labels:
    # traffic_check.request_total, epp_pool.std_dev_name, epp_pool.ready_endpoints, vllm_servers.by_pool_label
POD_TRAFFIC_QUERY = ("sum by (namespace, pod, app_kubernetes_io_name, target_model_name) "
                     "(increase(llm_d_epp_request_total[1d]))")   # the pods form; label traffic_check.requests_by_pod
tool_questions(form="legacy") -> TOOL_QUESTIONS, with POD_TRAFFIC_QUERY under "traffic" for "pods"
question_label(key, form="legacy") -> the recorder's label of one question in a form
all_traffic_texts() -> both forms' texts and ENDPOINTS_QUERY (what a detector never lists under a tool)
ENDPOINTS_QUERY = ("group by (namespace, pod, app_kubernetes_io_name, name, model_server_endpoint) "
                   "(last_over_time(llm_d_epp_per_endpoint_queue_size[1d]))")
    # each EPP's endpoint list (issue 177); label epp_endpoints.per_endpoint_queue_size,
    # asked by the recorder from recording.yaml's endpoint_lists_from on; it scopes a
    # day's pools when the day's carry has scope_by_endpoints (step 2, below)
endpoints_question(moment) -> Question                 # tool "extra", pool "_cluster", instant
endpoint_shape(name) -> "pod" | "pod_rank" | "ip_port" | "other"
    # ip_port: IPv4 or IPv6, with or without a port; pod_rank: <pod>-rank-<n>;
    # pod: a Kubernetes object name (a StatefulSet's decode-0 too); other: anything else
parse_endpoint_lists(rows) -> [{"namespace", "inference_pool", "epp_pod", "epp_app", "endpoints"}]
endpoint_report(reply, cluster_block) -> {"schema": "epp-endpoints/1", "status", "why", "lists",
                                          "epps", "unmatched"}
    # each EPP the traffic check saw, matched by its router pod (pods form) or app label
    # (legacy), else by InferencePool; "listed" with the name shapes, or "no_list".
    # A reply not there or failed names no EPP ("not recorded this day", never "no list").
```

These are the recorder's exact texts, so every recorded day answers them. They
cover all namespaces on purpose. They are not pool templates and are not linted.

### Inputs

A *source* is a `Reply`, a raw body dict, `ReplyNotRecorded`, `Unavailable(reason)`
or `None` ("not asked"). `read_rows(source) -> (rows | None, "ok" | reason)`;
reasons: `not asked`, the `Unavailable` reason, `reply not recorded`,
`reply failed: <error>`, `not an instant-vector reply`.

```python
parse_epp_traffic(rows, *, default_namespace=None) -> dict[(ns, app), float | None]
parse_epp_pools(rows, *, default_namespace=None, pool_label="name") -> dict[(ns, app), set[str]]
```

An EPP is keyed `(namespace, app_kubernetes_io_name or "")`. EPPs in some
namespaces have no `app_kubernetes_io_name`; they are keyed `(ns, "")` and
shown as `ns/<InferencePool>` (or `ns/(no app name)`). Rows with no
`namespace` take `default_namespace` (for the tools' older
`sum by (app_kubernetes_io_name) (...{namespace="..."})` queries).
Repeated keys are added up; if any part is missing (None) the key is None,
never a partial sum.

### check_traffic

```python
check_traffic(cluster, traffic, epp_pools, *, previous=None, min_share=0.9,
              default_namespace=None, form="legacy", carry=None) -> dict
stopped_pools(result) -> list[str]
```

This section is the **legacy form** (the default): a day that recorded
`TRAFFIC_QUERY`. It is checked exactly as before. `form="pods"` is a
separate check; see "The pods form" below.

`epp_pools` may be one source or a list (e.g. `[EPP_POOL_QUERY reply,
EPP_POOL_FALLBACK_QUERY reply]`); rows of every usable one are combined.
`previous` is the previous run's whole result or its `"discovery"` part.

How it decides, per declared pool, independently:

1. **InferencePool to pool.** For each reported `(namespace, InferencePool)`:
   a pool's `inference_pool` in cluster.yaml (`source "cluster.yaml"`,
   confirmed); else the pools whose declared **active** EPPs report it (or, if
   none, any declared EPP of a pool whose active EPPs report no InferencePool
   at all; pools with an explicit `inference_pool` never claim by inference): exactly one -> `inferred`; several -> `conflict`; else the
   previous run's mapping (`previous_run`); else `undeclared`.
2. **EPP to pool.** By the InferencePool(s) it reports (one name, or several
   that resolve to one pool; else `ambiguous`). An EPP that reports none: its
   cluster.yaml pool (`cluster.yaml`), else the previous run's (`previous_run`),
   else `unmapped`. Mapping reply unavailable: `unavailable`.
3. **Status**, first that applies:
   - traffic reply unavailable -> `unknown`
   - pool mapping unavailable -> `unknown`
   - a declared active EPP of the pool reports an InferencePool that belongs
     to another pool / no declared pool, or an InferencePool in the pool's
     namespace is a `conflict` claimed by this pool -> `setup_error`
   - an `unmapped`/`ambiguous` EPP with traffic > 0 in the pool's namespace -> `unknown`
   - no member EPP traffic > 0 -> `unknown`
   - shares are member traffic / sum of member traffic > 0 (WITHIN the pool,
     never cluster-wide). Top share >= `min_share` -> use `[top]`: `ok` when
     it equals the expected set, else `adapted`. Else `mixed`: use every member
     with traffic > 0.
   - a pool that declares several InferencePools (`inference_pool: [a, b]`):
     the same, within each InferencePool's own EPPs (each router sees every
     request when prefill and decode are split): one EPP in use per
     InferencePool, `ok` when they are the expected set, else `adapted`;
     `mixed` when one InferencePool's traffic is split. The block's
     `inference_pool_shares` gives each one's shares. An InferencePool with
     no traffic leaves the others in use; one whose traffic is missing, or
     whose EPP has no app label, is `unknown`.
   - a member EPP's traffic is missing (NaN, or seen in the which-pool reply
     but not in the traffic reply) and the result would not be the expected
     set (`adapted` or `mixed`) -> `unknown`: the shares are incomplete, so a
     move cannot be told. With the expected EPP on top it stays `ok`, with a
     reason naming the missing EPP.
   - an EPP to use with no app name -> `unknown` (queries cannot be scoped to it)
   - expected set = previous run's `active_epps[pool]` when present
     (`expected_from "previous_run"`), else cluster.yaml's active EPPs
     (`"cluster.yaml"`).
4. `epp_rules_stopped` is true exactly for `unknown` and `setup_error`; then
   `epps` is `[]`.

An unmapped EPP with traffic in a namespace that holds two pools makes both
`unknown` (its traffic could be either's). Pools in other namespaces are never
touched. With one pool declared this is today's check: the active EPP against
every EPP of the pool, limit 90%.

### The traffic block (`result["pools"][pool_id]`, key order as listed)

```json
{
  "schema": "traffic/1",
  "pool_id": "maple",
  "namespace": "maple-serving",
  "status": "ok | adapted | mixed | unknown | setup_error",
  "epp_rules_stopped": false,
  "epps": ["maple-production-epp-v7"],
  "expected_epps": ["maple-production-epp-v7"],
  "expected_from": "cluster.yaml | previous_run",
  "declared_active": ["maple-production-epp-v7"],
  "min_share": 0.9,
  "pool_traffic": 1000000.0,
  "pool_share_of_cluster": 0.9,
  "previous_pool_share_of_cluster": null,
  "top_epp": "maple-production-epp-v7",
  "top_share": 1.0,
  "mode": "one | failover | active-active",
  "primary_epp": "maple-production-epp-v7",
  "primary_epps": ["maple-production-epp-v7"],
  "router_changes": null,
  "shares": {"maple-production-epp-v5": 0.0, "...": 0.0, "maple-production-epp-v7": 1.0},
  "traffic": {"maple-production-epp-v5": 0.0, "...": 0.0, "maple-production-epp-v7": 1000000.0},
  "roles": {"maple-production-epp-v5": "spare", "maple-production-epp-v7": "active"},
  "inference_pools": [{"name": "maple-production", "source": "inferred", "confirmed": false}],
  "other_inference_pools": [],
  "changes": [],
  "to_confirm": [],
  "reasons": ["maple-production-epp-v7 carries 100.0% of pool maple's EPP traffic (limit 90.0%)"]
}
```

- `epps`: EPP names to use, sorted; `[]` when stopped. Feed the whole block
  to `scope.pool_scope(..., traffic=block)`. This is the measured set:
  every EPP of the pool with traffic above 0 (backlog item 3), not only the
  main one, so a 95/5 day measures both. An EPP with no app label, or one
  beside a main router told apart by its job, cannot be scoped by name and
  is left out; a reason says so ("not measured"). Each other EPP measured
  adds a reason "also measured: X (4.1%)". The status is worked out from
  the serving set as before (the 90% rule), so it does not change.
- `mode`: the pool's `epp_mode` from cluster.yaml (`one` by default;
  `failover` is read as `one` for now). In `active-active` every router
  with traffic is measured, the status is `ok` (or `adapted` when a router
  joined) and never `mixed`; missing traffic is `unknown`, never 0.
- `primary_epp`: the main router: the top EPP when it carries `min_share`
  or more, else `None` (a split, or active-active routers that share
  evenly). With several InferencePool groups, set only when they name the
  same one. `pool_scope` passes it on as `PoolScope.primary_epp` when more
  than one EPP is measured, and the rule pack's `$EPP_ACTIVE` baseline
  goes to it. `primary_epps`: the main router of each InferencePool group
  (prefill and decode). The change step asks about a new main router from
  this list only, so a stray 4% EPP is never taken for a rollout.
- `router_changes`: `active-active` only: `{"joined": [...], "left":
  [...]}`, routers with traffic not declared active, and declared active
  routers with no traffic. `None` in the other modes.
- `shares`, `traffic`, `roles`: keyed by EPP display name, for every EPP
  mapped to the pool (spares at 0 included). `None` = missing (NaN, or no
  traffic in the pool). `roles` value: the cluster.yaml role, or `"undeclared"`.
- `pool_traffic`: sum of member traffic > 0; `None` when the pool has no
  member EPP. `pool_share_of_cluster`: `pool_traffic / total_traffic`
  (context only; it moves when other pools' traffic moves).
  `previous_pool_share_of_cluster`: from `previous`, or `None`.
- `other_inference_pools`: InferencePools with traffic in the pool's
  namespace that no declared pool claims (the `possible_new_pool` findings
  there). Non-empty means the namespace holds another pool even if
  cluster.yaml declares only this one: `scope.pool_scope(traffic=block)` and
  `infer_servers(traffic_result=...)` then treat the namespace as shared, so
  `$VLLM_SELECTOR` needs the pool's server label and `$DCGM_SELECTOR` its
  server names (else they are unavailable and those questions stop). A
  reason and a `to_confirm` line say so.
- `changes` (plain words): `active EPP changed from X to Y`;
  `EPPs in use changed from X to A + B`. Empty when nothing changed against
  the expected set.
- `to_confirm`: `cluster.yaml lists X as the active EPP of pool P; traffic says
  Y. Confirm it in cluster.yaml.` (repeated every run until cluster.yaml
  agrees); `EPP Y is not in cluster.yaml; add it to pool P`;
  `pool P's traffic is split across A + B; if this is a move, record it in
  cluster.yaml`; `fix pool P's EPPs in cluster.yaml` (setup_error).
- `reasons`: why the status, in plain words.

### The cluster part (`result["cluster"]`) and discovery

```json
{"schema": "traffic-cluster/1",
 "inputs": {"traffic": "ok | <reason>", "epp_pools": "ok | <reasons joined by '; '>"},
 "total_traffic": 2159233.2,                      // all EPPs, all namespaces; null if traffic unavailable
 "epps": [{"namespace", "name", "display", "traffic", "inference_pools": [...], "pool",
           "pool_source", "declared_pool", "declared_role"}],      // sorted by (namespace, name)
 "inference_pools": [{"namespace", "name", "pool", "source", "confirmed", "claimed_by": [...]}],
 "findings": [
   {"kind": "possible_new_pool", "namespace", "inference_pool", "epps": [...], "traffic", "message"},
   {"kind": "unmapped_epp_with_traffic", "namespace", "epp", "traffic", "message"},
   {"kind": "declared_epp_reports_other_pool", "namespace", "epp", "declared_pool",
    "reported_pool", "message"}]}
```

`possible_new_pool`: EPPs with traffic > 0 that report an InferencePool no
declared pool claims. Warn only. On a day scoped by the endpoint lists, one
the check watches as a provisional pool says so (`provisional_pool`, see
"Provisional pools" below); any other is never watched until added to
cluster.yaml (that widens the daily reads, A6). EPPs with zero traffic are
not reported.
`declared_epp_reports_other_pool`: a spare/retired EPP that reports another
pool, or an InferencePool no declared pool claims (`reported_pool` null:
its pool's active EPPs report a different one, so the spare cannot claim
it); an active one is a `setup_error` instead.

`result["discovery"]` (pass as `previous` next run):

```json
{"schema": "traffic-discovery/1",
 "active_epps": {"<pool>": ["<epp>", ...]},           // only pools with EPPs in use
 "inference_pools": {"<namespace>/<InferencePool>": "<pool>"},
 "epp_pools": {"<namespace>/<epp>": "<pool>"},         // EPPs with an app name only
 "pool_share": {"<pool>": 0.963}}
```

Top level: `{"schema": "traffic-check/1", "pools": {...}, "cluster": {...}, "discovery": {...}}`.
Everything is JSON-ready (`json.dumps(result, allow_nan=False)` works).

### The pods form (router facts, Step 0)

A day is checked in one of two forms. The form comes from what the day
recorded, so an old day always reads the same:

- **legacy**: the day recorded `TRAFFIC_QUERY` (requests per app label).
  Every day before the recording key `pod_traffic_from` is legacy, and
  stays legacy. Its check, selectors and outputs are exactly as before.
- **pods**: the day recorded `POD_TRAFFIC_QUERY` (requests per router pod,
  with the app label and the served name kept). The recorder asks it in
  `TRAFFIC_QUERY`'s place from `pod_traffic_from` on (recording.yaml). A
  day that already holds the legacy reply stays legacy, so a stored day
  never becomes due again.

```python
recorded_form(client, moment=None) -> "legacy" | "pods"
recorded_sources(client, moment=None, *, ask=None, form=None) -> (form, {"traffic", "epp_pools", "epp_pools_fallback": source})
```

`recorded_form` looks the replies up with `find_text(text, moment)` or
`find(question)`, so a look-up is never counted as a miss. Legacy reply
found: legacy. Else pods reply found: pods. Else legacy: the legacy text
is asked, and its miss is the usual "reply not recorded" stop. A client
with neither method is a live Prometheus: always pods. All six copies of
the check (the runner, the three detectors, the manifest, the recorder's
lists) use these two helpers, so they agree on the form.

**Which router a pod belongs to** (`router_identity(pod)`), first that fits:

1. a Deployment's pod, `<name>-<6 to 10 hash letters>-<5 letters>` in the
   letters Kubernetes uses (`bcdfghjklmnpqrstvwxz2456789`):
   `router-v2-6fd477d685-4njlx` is router `router-v2`;
2. a StatefulSet's pod, `<name>-<ordinal>`: `epp-a-1` is router `epp-a`;
3. the pod alone. Splitting one router's replicas is a safe mistake;
   merging two routers is not.

The scrape `job` and the `llm_d_router_gateway` label are recorded only.
They never merge routers: one job or gateway can span the old and the new
router. A traffic row with no `pod` (an older build, or a test fake) goes
by its app label value instead.

**Names.** A router keeps its pods' app label value as its name when every
pod carries exactly that one value, no other router in the namespace
carries it that day, and it is not another router's Deployment name. So a
labelled pool reads exactly as before, with the same selector text. Else
the name is the Deployment's (the StatefulSet's, the pod's).

**Which InferencePool a router reports** comes from the ready-servers rows
(`EPP_POOL_FALLBACK_QUERY`, by pod), else from the std-dev rows
(`EPP_POOL_QUERY`) by app label.

**Which pool an InferencePool belongs to** (`place_inference_pools`), first
rule that fits. Nothing is guessed:

| rule | when | `source` |
| --- | --- | --- |
| `a` | cluster.yaml names it for a pool | `cluster.yaml` |
| `carried` | the last stored day placed it (by a, b, c, an answer or the first-day seed) in a pool still declared in its namespace | `inferred` |
| `b` | checks 1 to 4 pass | `inferred` |
| `c` | several pools in the namespace; exactly one lost an InferencePool that served on the last stored day; checks 2 and 3 pass for it | `inferred` |
| `waiting` | b or c would pass, but the old InferencePool still carried traffic today (one day only) | `undeclared` |
| `d` | none of these: not placed | `undeclared` |

The checks: (1) the namespace holds one declared pool; (2) it served
exactly the names (`target_model_name`) the pool served on the last stored
day, else cluster.yaml's `model` (model files are not read in Step 0);
(3) its ready servers are no more than the pool's `expected_servers` or
its ready count on the last stored day; (4) the pool has a server label,
or one of its InferencePools that served on the last stored day carries
none today. When more new InferencePools qualify by replacement than the
pool has stopped ones, none is placed that way.

**Rule d.** The InferencePool is measured on its own and is one finding
(`possible_new_pool`, with `rule: "d"`). Each pool in its namespace that
lost its router since the last stored day (every pool, on a day with no
earlier day) runs on it **provisionally**: the block's `provisional` is
true and `provisional_why` says why. A provisional pool-day opens no case:
the runner copies the flag into the summary (`traffic_provisional`) and
every signal of that pool-day is watch-only. Several candidate pools each
run on it. The routers it runs on are not the pool's own, so a
provisional block's status is `ok` (or `unknown` when traffic is missing),
with no `changes` and no `router_changes`: the one item is the
`possible_new_pool` finding. The discovery's `active_epps` and the carry
keep the pool's own routers, share and served names. An InferencePool that
waited its one day stays rule d (the carry keeps it under `waiting`) while
it carries traffic and is not placed; it never waits again.

**Stops.** In the pods form a pool's EPP rules stop for three reasons
only (`stop_kind`): `traffic_reply` (no traffic reply), `which_pool_reply`
(neither which-pool reply), `no_router_traffic` (no placed or provisional
router of the pool carried traffic). There is no `setup_error`, and no
stop for a missing name or label. A router whose traffic is missing (NaN)
keeps being measured: `traffic_complete` is false and the status
`unknown`, and nothing stops. `to_confirm` is always empty: placements are
`report` lines, and rule d is one finding.

**The carry** (`snapshots/<day>/traffic-carry.json`, schema
`traffic-carry/1`): what the pods form needs from the last stored day
(placements, InferencePools waiting, which served, each pool's main
routers, served names and ready count). It is built once from earlier
days' stored replies, then never rewritten, so a day re-run later gets
the same answer. The first pods day's carry is seeded from the last
legacy day's verdict of record (its discovery); until that verdict is
there the recorder leaves the file to the verdict run. Expected names that
do not exist under the new naming are dropped from that one comparison,
with a report line. A file that is not a `traffic-carry/1` document is not
used by any reader: the day is checked with no carry (only the
`--traffic-previous` a run is given), with the note "the day's traffic
carry is not used: <why>".

```python
carry_of(result, carry, day, *, from_day=None) -> dict     # pure; a legacy result seeds one
day_carry(snapshot_dir) -> dict | None                       # the stored file; ValueError if not a carry
carry_from_previous(previous) -> dict | None                 # a live run's carry, from --traffic-previous
saved_discovery(result, carry=None, previous=None, *, day=None) -> dict  # what a run saves for the next
empty_carry(day) -> dict
```

A run saves `saved_discovery(...)` for the next live run's
`--traffic-previous`: a legacy result's discovery as before, a pods
result's facts in the carry's shape (the rule pack's `traffic_discovery`,
the runner's discovery file), so the history goes on from run to run.
A stored day replayed live against a local Prometheus (`rules replay
--local`, the busy pass) keeps its form: the rule pack's `--traffic-form`,
and on a pods day the day's carry as `--traffic-previous` (none when the
file cannot be used: that replay runs with no history and says so).

**The pods block**: today's keys first, in today's order (`expected_from`
is `cluster.yaml` or `last_stored_day`; `inference_pools` items gain `rule`
and `why`), then:

```json
{"form": "pods", "stop_kind": null, "provisional": false, "provisional_why": [],
 "traffic_complete": true,
 "routers": {"router-v2": {"deployment": "router-v2", "kind": "deployment",
   "named_by": "pod_name", "name_basis": "deployment",
   "pods": ["router-v2-6fd477d685-4njlx"], "inference_pools": ["ip-a2"],
   "ip_source": "ready_endpoints", "traffic": 86400.0, "traffic_basis": "requests",
   "served_models": ["m-1"], "models_complete": true, "serving": "main",
   "provisional": false, "jobs": [], "gateways": []}},
 "epp_pods": ["router-v2-6fd477d685-4njlx"],
 "epp_selector": {"form": "pods", "routers": [{"name": "router-v2", "kind": "deployment",
                  "pods": ["router-v2-6fd477d685-4njlx"]}], "other_pods": []},
 "epp_match": {"label": "pod", "values": ["router-v2-6fd477d685-4njlx"], "source": "pods",
               "confirmed": true},
 "waiting_inference_pools": [], "report": ["InferencePool ip-a2 placed in pool pool-a by rule b: ..."]}
```

`epp_selector` is `{"form": "app", "routers": [{"name", "kind": "app_label"}]}`
when every measured router goes by its app label; then there is no
`epp_match`. The result also carries `"form": "pods"` and `"check":
"pods/1"` at the top, and `cluster.inference_pools` and `cluster.routers`
give every placement and router of the day.

**Dry runs.** On a pods day the recorder writes the day's check result to a
file and passes `--traffic-result FILE` to each detector's `--dry-run`.
The dry run then fills the pool's router variables, and on a day scoped by
the endpoint lists its servers, from the same block the snapshot run uses,
so both ask the same text. A pool left out of the file (a stopped one) uses
cluster.yaml's active routers, as before; a stopped pool is scoped by label
on both sides. The day's provisional pools are added to the file, and the
dry runs read a temporary cluster.yaml that names them
(`ascender/provisional.py`); headroom is not run for them.

### Pool members from the endpoint lists (issue 177 step 2)

Only on a pods day whose carry has `scope_by_endpoints: true` (the
recorder stamps it on a day that asks `ENDPOINTS_QUERY` and has a readable
reply to it saved before the day's list is built, `record.endpoints_read`;
a reply that failed then leaves the day by label even when a retry later
succeeds; `carry_of` never copies it) and that has the `endpoints` reply. Any other day's result is
byte for byte as before.

```python
SCOPE_BY_ENDPOINTS = "scope_by_endpoints"
endpoint_pod(name) -> str | None          # a pod name, or a pod name with "-rank-N" dropped; else None
endpoint_servers_by_ip(rows) -> dict      # {(ns, InferencePool): {"state": "usable"|"unusable", "servers"|"why"}}
pool_block(result, pool_id) -> dict       # a pool's or provisional pool's block; a stopped block if neither
```

- A pool's block gets `servers_from: "endpoint_lists"` and
  `endpoint_servers` (sorted pod names) when every InferencePool it holds
  that day has a usable list (the union over its EPP pods). The pool's
  InferencePools are the ones placed in it (rule a, b, c or carried), plus
  an unplaced one it runs on provisionally (rule d) only when that is the
  only one and the pool is its only candidate. Else
  `servers_from: "label"` and `servers_why` ("no InferencePool of the pool
  was seen today", "no EPP gave an endpoint list for InferencePool X",
  "InferencePool X: its endpoint names are IP addresses, not pod names",
  "cannot tell which unplaced InferencePool is the pool's (X + Y)", or
  "its EPP rules stopped today, so the day's list asks it by label").
- `cluster.endpoint_lists`: `{"status": "ok", "inference_pools": {...}}`
  or `{"status": <why>}`.
- **Provisional pools.** An InferencePool placed by rule d with no candidate
  pool, or waiting its one day for a pool that may take it over, whose name
  matches no single pool's name stem, in a namespace with
  a declared pool, with traffic and a usable list, is watched as a
  provisional pool: `result["provisional_pools"][id]` holds its block
  (`provisional_pool: true`, `inference_pool`, `since`, status `ok` or
  `mixed`, `expected_from: "provisional_pool"`). Its id is the carried one,
  else the InferencePool's name, else `<namespace>-<name>`, as a safe pool
  id. It is never in `pools`, in a row's `pool` or in the discovery. Its
  `possible_new_pool` finding says "Watched from today as provisional
  pool P". The carry keeps `provisional_pools: {"<ns>/<ip>": {pool, since,
  last_seen}}` while it is not placed, so a quiet one keeps its name; it is
  dropped once rule a, b, c or carried places the InferencePool. A
  namespace with no declared pool gets `unwatched_why` on its
  `cluster.inference_pools` row instead.

### infer_servers (C2)

```python
DEFAULT_SERVER_LABEL = "llm_d_ai_guide"
infer_servers(cluster, *, by_label=None, server_pods=None, epp_servers=None,
              traffic_result=None, label_name="llm_d_ai_guide",
              seen_pods=None, endpoints=None) -> dict
server_label_for(result, pool_id) -> ServerLabel | None    # for pool_scope(server_label=...)
servers_for(result, pool_id) -> list[str] | None           # for pool_scope(servers=...)
```

- `by_label`: reply to `SERVERS_BY_LABEL_QUERY`. `server_pods`: optional reply
  with one series per server (labels `namespace`, `pod`, `<label_name>`).
  `epp_servers`: optional `{EPP name or (namespace, EPP name): [server names]}`.
  `traffic_result`: a `check_traffic` result (EPP owners, InferencePool names).
- One pool in a namespace: every server there is the pool's; the label is not
  needed. Several: by label value. The value is cluster.yaml's `server_label`
  (confirmed), else inferred = the pool's single InferencePool name from
  `traffic_result` (or its `inference_pool`), marked "inferred, not
  confirmed"; else unknown. Namespaces with no declared pool are ignored.
- A label group or server matching no pool goes to `unassigned`; matching
  two (two inferred labels alike, or a server labelled for one pool and
  listed by another pool's EPP) goes to `in_two_pools`. Nothing is silent.
- A pool whose traffic block has `servers_from: "endpoint_lists"` (step 2)
  takes its members from `endpoint_servers`: `servers`, `servers_counted`
  (their number), `servers_counted_by_label` (the label's count, for
  reference), `server_label: null`, `server_label_source: "not_needed"`,
  `servers_from`, and no label note. A pod in the lists of two pools goes
  to `in_two_pools`. A label-based pool says `servers_from: "label"` and
  `servers_why`. The label rows are then only for servers no list names: a
  pod an endpoint list names is left out of the pod rows, and a namespace
  where every pool and every InferencePool with traffic is scoped by the
  lists reports no count row in `unassigned` or `in_two_pools` (its counts
  still go to `servers_counted_by_label`). The result also has
  `provisional_pools` (their members) and `inputs.endpoint_lists` when the
  check had them.
- On a day scoped by the lists (step 3) the result also has
  `unrouted.namespaces`, per namespace with a declared pool. `seen_pods`:
  `{namespace: [pod, ...]}`, the vLLM pods the day's stored series name.
  `endpoints`: the `endpoint_report` result. A namespace where every EPP
  gave a usable list reports its servers in no list as
  `{"state": "unrouted", "pods": [...]}` (from the pod rows and
  `seen_pods`), not as `unassigned`; with no pod names at all it says
  `{"state": "names_not_known", "why"}`. So does a namespace not scoped
  by the lists (an InferencePool with no pool yet, say) when the day's pod
  names are known and every pool there has usable lists: a pod in some
  list is routed and not reported. A namespace where an EPP gave no
  usable list (also an unusable list no traffic row names) reports the
  servers it cannot place as
  `{"state": "not_placed", "servers", "label_name", "label_values",
  "epps": [{"epp", "why"}], "pods"?}`. A pod in the lists of EPPs of two
  pools is an `in_two_pools` row with `"from": "endpoint_lists"`. The
  GPU-hours are added after, from stored files (`ascender/unrouted.py`).

```json
{"schema": "servers/1", "label_name": "llm_d_ai_guide",
 "inputs": {"by_label": "ok | <reason>", "server_pods": "...", "epp_servers": "ok | not given"},
 "pools": {"<pool>": {"namespace", "shared_namespace": bool,
           "server_label": {"name", "value", "source": "cluster.yaml|inferred", "confirmed": bool} | null,
           "server_label_source": "not_needed | cluster.yaml | inferred | unknown",
           "servers_counted": int | null, "expected_servers": int | null,
           "servers": [pod, ...] | null,        // null unless pod-level input was given
           "notes": ["42 servers counted; cluster.yaml expects 40", ...]}},
 "unassigned": [{"namespace", "label_value", "servers", "pod", "message"}],
 "in_two_pools": [{"namespace", "label_value", "servers", "pod", "pools", "message", "from"?}],
 "unrouted": {"namespaces": {"<ns>": {"state": "unrouted | names_not_known | not_placed", ...}}},
 "findings": ["<message>", ...]}
```

## timing.py

```python
RUN_KINDS = ("live", "snapshot", "whatif"); HISTORY_RUN_KINDS = {"live", "snapshot"}
class TimingError(ValueError)
utc_now() -> datetime; format_rfc3339(dt) -> "YYYY-MM-DDTHH:MM:SSZ"
parse_moment(value) -> aware UTC datetime   # RFC3339 (any offset), Unix seconds (int/float/digits), datetime
epoch_seconds(value) -> float
record_time(at, sent=None) -> str           # RFC3339 of at; send time (or now) when at is None/"";
                                            # unreadable text returned unchanged
parse_day(value) -> date; moment_for_day(day) -> "YYYY-MM-DDT23:59:59Z"; data_day(moment) -> "YYYY-MM-DD"
last_complete_day(now=None) -> "YYYY-MM-DD"  # yesterday, UTC
@dataclass(frozen=True) class RunMoment: at: datetime; iso: str; epoch: int; day: str
    @staticmethod of(value) -> RunMoment     # fractions of a second dropped
fixed_moment(at=None, day=None, *, now=None) -> RunMoment
    # at -> that instant; else day -> 23:59:59Z of it; else 23:59:59Z of yesterday. Both: TimingError
folder_name(moment) -> "YYYY-MM-DD"          # data day; same as the snapshot ID
window_index(moment, window_seconds=86400) -> int
window_id(moment, window_seconds=86400) -> str
    # "W24-YYYYMMDD"; whole hours: "W<h>-YYYYMMDDTHH"; else "W<s>s-YYYYMMDDTHHMM" (window start, UTC)
parse_duration(value) -> float seconds       # "1d", "30m", "1h30m", "300s", 300, "2.5"
lookback_text(seconds) -> str                # $LOOKBACK text: 86400 "24h", n days "<n>d", else h, m, s
WHATIF_DIRNAME = "whatif"
output_dir(out, moment, run_kind) -> Path    # --out DIR: DIR/<data day>/, a what-if DIR/<data day>/whatif/
check_run_kind(kind) -> kind; counts_for_history(kind) -> bool
output_header(*, cluster_id, pool_id, moment, run_kind, tool, versions=None, traffic=None,
              snapshot_id=None) -> dict
```

The output header, key order fixed:

```json
{"schema": "detector-header/1", "cluster_id": "maple", "pool_id": "maple",
 "moment": "2026-11-17T23:59:59Z", "data_day": "2026-11-17", "run_kind": "snapshot",
 "counts_for_history": true, "snapshot_id": "2026-11-17", "tool": "rule_pack",
 "versions": {"core": "1.0.0", "tool": "1.0.0"}, "traffic": {<the pool's traffic block>} }
```

Every detector writes this header under the top-level `"header"` key of
each output JSON; the runner reads it only from there.

The rules every detector keeps for a run (tested in
`tests/test_detector_agreement.py` at the repo root):

- `--out DIR` writes `output_dir(DIR, moment, run_kind)`: `DIR/<data day>/`,
  and a what-if `DIR/<data day>/whatif/`, never over the day's real output.
- A what-if runs only from a snapshot (`--from-snapshot`) and never writes
  the real state.
- The traffic check asks exactly `traffic.TOOL_QUESTIONS`.
- `detectors.core` is the copy in the same checkout as the tool (its root
  goes first on the import path), never another installed copy.

`pool_id` is `"_cluster"` for cluster-wide outputs (then `traffic` is
usually `null`). Empty `cluster_id`, `pool_id` or `tool`, or an unknown run
kind, raise `TimingError`. `versions` keys are sorted; `traffic` is copied.
`detectors.core.CORE_VERSION = "1.0.0"`.

## files.py

```python
atomic_write_bytes(path, data) -> Path
atomic_write_text(path, text) -> Path        # UTF-8, no newline added
atomic_write_json(path, doc, *, indent=2, sort_keys=False, ensure_ascii=False, allow_nan=False) -> Path
    # json.dumps(...) + "\n": the rule pack's write_json_atomic bytes, except NaN is refused
with folder_locked(folder): ...             # exclusive flock on the folder; the same thread may re-enter
```

Parent folders are created. The temp file is `.<name>.<random>.tmp` in the
same folder and is removed if the write fails.

## facts.py

Per-pool facts that live in the workspace, not in the tools (Phase 1 step 8).
The workspace is the folder that holds cluster.yaml:

```
<workspace>/cluster.yaml                     each pool: model (served model name), gpu_type,
                                             expected_servers, expected_pods
<workspace>/rules/fitted.yaml                per pool, per rule: state, why, levels, threshold source/note
<workspace>/baselines/<pool>/rule-pack.yaml  per rule: baseline, baseline_by_label, baseline_date
<workspace>/cost-models/<pool>.yaml          the headroom tool's cost model for the pool
```

```python
STATES = ("on", "off", "blind")
LEVEL_KEYS = ("warn_above", "crit_above", "warn_below", "crit_below", "expect_zero",
              "expect_nonzero", "saturation_threshold", "baseline_drift_warn_pct")
class FactsError(ScopeError)                  # names the file and what to write
workspace_of(cluster | path) -> Path          # folder of cluster.yaml; in-memory cluster: FactsError
fitted_path(ws); baselines_path(ws, pool, name="rule-pack.yaml"); cost_model_path(ws, pool)
@dataclass RuleFit: rule_id, state, why, levels, threshold_source, threshold_note,
    levels_given                              # False: no `levels` mapping was written
    .rule_fields() -> dict                    # levels, then threshold_source/note when set
@dataclass PoolFitting: pool_id, source, fitted_by, fitted_on, rules
    .rule(id) -> RuleFit | None; .not_fitted_reason(id); .as_dict()
load_fitting(ws, pool) -> PoolFitting; fitting_from_dict(doc, pool, source)
@dataclass Baseline: rule_id, baseline, baseline_by_label, baseline_date; .rule_fields()
@dataclass PoolBaselines: pool_id, source, rules; .rule(id) -> Baseline | None; .as_dict()
load_baselines(ws, pool) -> PoolBaselines; baselines_from_dict(doc, pool, source)
pool_model(cluster, pool) -> str | None; expected_pods(cluster, pool) -> dict | None
fingerprint_text(*facts) -> str; fact_files(ws, pool_ids=None) -> list[Path]
copy_facts(src_ws, dst_ws) -> list[Path]      # for scratch copies; temp file then rename
```

```yaml
# rules/fitted.yaml
schema: fitted/1
pools:
  <pool id>:
    fitted_by: <text>         # optional
    fitted_on: <date>         # optional
    rules:
      <rule id>:
        state: on | off | blind   # a bare YAML on/off is read as on/off
        why: <text>               # required, kept as written
        threshold_source: <text>  # optional
        threshold_note: <text>    # optional, kept as written (line ends too)
        levels: {warn_above: <n>, ..., expect_zero: <bool>}   # only LEVEL_KEYS;
                                  # `levels: {}`: no levels on purpose (reports only)

# baselines/<pool>/rule-pack.yaml
schema: baselines/1
pool: <pool id>               # must be this file's pool
rules:                        # {} when the pool has none yet
  <rule id>: {baseline: <n>, baseline_by_label: {<label>: <n>}, baseline_date: <date>}
```

Missing is never zero, and nothing is borrowed from another pool:

- No fitted.yaml, or no entry for the pool: `FactsError`. A rule with no
  entry inside the pool's fitting is "not fitted" (the tool says so for that
  rule; `not_fitted_reason`). A rule that is on with no `levels` mapping is
  not fitted either (the rule pack stops it and says to write the levels, or
  `levels: {}` for a rule that only reports): missing levels are never "no
  levels". An `on` entry whose levels, threshold source or note fail the
  rule pack's fit lint is stopped the same way, for that rule only (issue
  13): one bad entry never stops the pool's other rules.
- No baselines file for the pool: `FactsError` (it cannot tell "none yet"
  from "lost"; an empty `rules: {}` says none yet). A rule with no entry has
  no baseline for the pool, shown as none. If its fitting checks drift
  (`baseline_drift_warn_pct`), the rule pack gives drift_exceeded `null`
  (unknown), not false. `baseline: null` says on purpose that no baseline was
  recorded; then drift is not checked, as the rule pack always did.
- No `cost-models/<pool>.yaml`: `FactsError`.
- No `model` or `expected_pods` for the pool: `None`, never another pool's
  and never 0. The tool decides what that means for it.
- Numbers are kept as written (an int stays an int); NaN, infinity, text
  and booleans are refused where a number is needed.

Who reads what:

- rule pack: the fitting and its baselines; the model from cluster.yaml.
- peer group: model, gpu_type and expected_pods from cluster.yaml (the
  expected pods also size rank_score's group factor).
- headroom: its cost model; and, for the levels and words both tools use,
  the same fitting and baselines (`detectors.headroom.headroom.pool_fact_fns`): NIXL's
  escalate level is `nixl-kv-expired-reqs` crit_above, the KV-imbalance
  sustained share is `capacity-waiting-share-of-day` warn_above, and the
  prefix-placement words quote the pool's Gap A, Gap B, miss and
  local_compute baselines. The MFU words name the pool's gpu_type. A fact
  the pool does not record reads "not recorded for this pool"; a missing
  sustained share makes the gate unknown.

## testdata/cluster-test.yaml

An invented cluster for tests: one pool (`maple`), a P/D shape, three EPPs,
a made-up GPU and model. No value in it comes from a real cluster (owner,
2026-12-04). Beside it, as in a workspace, the same per-pool facts a
workspace holds (`rules/fitted.yaml`, `baselines/maple/rule-pack.yaml`,
`cost-models/maple.yaml`), invented to match. Tests never read a real
workspace: the root `conftest.py` points `$ASCENDER_WORKSPACE` at an empty
folder.

**Finding the workspace.** The recorder, when no `--workspace` is given,
finds the workspace through configuration, never a path that names a
cluster (`facts.find_workspace`): `$ASCENDER_WORKSPACE` when it is set,
else the one folder under `~/ascender-workspaces` that holds a
`cluster.yaml`. None there, or several: it stops (exit 2) and says so.

## Where the three tools differ (for step 3)

Core's defaults are the strict versions (A11). Step 3 must keep each tool's
outputs byte-identical, so it passes parameters; step 4 then removes them.

| Topic | rule pack | peer group | headroom | core default; how to keep a tool's behaviour |
| --- | --- | --- | --- | --- |
| Inference names | 5 `*...*` patterns; name present | exact `MODEL_ENDPOINT`, `INFERENCE_URL`; needs a value | exact same two; name present | union, name present. Pass `patterns=`/`require_value=`. The peer group test `test_readonly_assertion_ignores_lookalike_names` (`MODEL_ENDPOINT_X` allowed) contradicts the union; step 4 must change it. |
| Write credentials | needs a value | needs a value | name present | name present. Call `find_write_credentials(require_value=True)` separately (the rule pack mixes "present" for inference with "value" for credentials, so one `check_environment` call cannot express it). |
| Kube package check | none | none | yes | on. Pass `check_kube=False` (and `PromClient(check_env=False)`) until step 4. |
| Refusal messages | own wording, pinned by tests | own wording | own wording | core returns names; each tool keeps formatting its own message. |
| Scrub placeholder | `***` | `[REDACTED]` | `[REDACTED]` | `***`; pass `placeholder=PLACEHOLDER_REDACTED`. |
| URL | strips `/api/v1/query`, `/api/v1`; a leftover path must be an allowed API path; https unless localhost | same strip; no path allowed; no https rule | same strip; no path rule; no https rule; allowlist = netloc of the raw `PROM_URL` | core strips more suffixes, requires https (unless localhost) and no path. Peer group and headroom would newly refuse `http://` to a remote host. Error texts differ. |
| Retries | 3 tries; transport + 429/502/503/504; 400 never; real sleep 2s, 6s via its own `_backoff_wait` | none | 3 tries; transport + any >= 500; no waiting code at all (tests forbid sleep) | 3 tries, {429,500,502,503,504}, no wait. Rule pack: `RetryPolicy(retry_statuses=frozenset({429,502,503,504}), wait=_backoff_wait)` (its one sleep stays in its own file). Peer group: `NO_RETRY`. Headroom: `RetryPolicy(retry_statuses=frozenset(range(500, 600)))`. Rule pack's `buildinfo` is never retried and uses `raise_for_status`: call `buildinfo(retry=NO_RETRY)` and raise on `not ok`. |
| Failures | raises `QueryError` with its own texts (`HTTP 400 from Prometheus (bad query, not retried): ...`, `Prometheus response was not JSON: ...`) | raises `PromError("prometheus returned HTTP <s>")`; transport exceptions propagate | raises `QueryError`/`PrometheusUnreachable` (`... after 3 attempts ...`) | core never raises; ports rebuild their texts from `http_status`, `body`, `failure.kind/attempts/exc_type/exc_message/text`. These texts reach outputs (verdict errors, `query_failures`). |
| Session call | `requests.Session`, token on `session.headers`, `get(url, params, timeout, verify)`; test double `get(url, params=None, timeout=None, verify=None)` | `requests.get(url, params, headers, timeout)` | `requests.get(url, params, headers, timeout)`; test doubles `get(url, params=None, headers=None, timeout=None)` | `get(url, params, headers, timeout, verify, allow_redirects=False)` + `Accept` header. Rule pack: `headers_on_session=True, base_headers={}, pass_redirects=False`. Peer group / headroom: `session=requests, base_headers={}, pass_verify=False, pass_redirects=False`. All three follow redirects today. |
| `time` parameter | RFC3339 text or epoch text from `--at` | int epoch | RFC3339 text | sent exactly as given by `query(at=...)`; recorded as RFC3339. |
| `base_url` in output | `prom_url` = configured URL | `prom_url` = `https://host/api/v1/query` | `prom_url` = env value | core's `base_url` has no path: peer group must write `client.base_url + PATH_QUERY`. |
| Reply lines | appended; `elapsed_s` 3 dp; query scrubbed; own error texts | appended; 6 dp; `allow_nan=False` | appended lazily (no file if nothing asked); 6 dp; `default=str` | `ReplyWriter` keeps one line per question and rewrites atomically (running twice no longer duplicates lines); client `elapsed_s` 6 dp. Same field set and key order. |
| Missing fixture | `QueryError("no fixture for query: ...")` | n/a | n/a | `ReplyNotRecorded` (step 11 makes it loud everywhere). |
| Atomic writes | `write_json_atomic` (fixed `.tmp` name) | plain `write_text` (not atomic) | SQLite state | `files.py`; same final bytes. Pass `allow_nan=True` only if a tool really writes NaN today. |
| Window IDs | n/a | `W24-...`, `W<h>-...`, `W<s>s-...` | `W24-...`, `W<h>-...` | the peer group's rule (a superset). |
| EPP selector | `{namespace=..., app_kubernetes_io_name=...}` | same | `{app_kubernetes_io_name=...}` only | both expressible; the linter accepts both. |
| Traffic check (step 7, not step 3) | the old router rule (named after the live EPP's version): `rate(llm_d_epp_disagg_decision_total[30m])`, per-label baselines, 1% drift | `rate(llm_d_epp_request_total[30m])` by app, live EPP found by a substring of its version, warn only | same metric, `classify_epp_share`, degraded at < 90% | `increase(llm_d_epp_request_total[1d])` by (namespace, app), adapt and report (C4). On every recorded day both metrics name the same live EPP (tested). |
| Module state | objects | objects | module globals (allowlist, token, recorder) | `PromClient` is an object; headroom keeps one in a module global. |
