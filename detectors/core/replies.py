"""The one reply record format, a writer for it, and two offline clients.

A reply line (JSONL, one per question; keys sorted, compact separators):

    {"body": <raw Prometheus JSON or null>,
     "captured_at": "2026-11-20T10:12:01Z",
     "elapsed_s": 0.412,
     "error": null | "non-empty text when ok is false",
     "http_status": 200 | null,
     "ok": true,
     "question": {"end": null, "kind": "instant", "label": "...", "pool": "maple",
                  "query": "...", "start": null, "step": null,
                  "time": "2026-11-17T23:59:59Z", "tool": "rule_pack"}}

This is byte-for-byte the format `ascender/recorder` writes and the three
tools' `--record-replies` write.

- `ReplyWriter` writes it: one entry per question (keyed like the recorder),
  rewritten with temp file + rename, so it is safe to run twice.
- `SnapshotClient` answers questions from saved replies. Lookup is by
  question text (spacing ignored) plus the moment asked about. A question
  with no saved reply raises `ReplyNotRecorded`. It is never empty, never 0.
- `FixtureClient` answers from canned bodies keyed by query text only (the
  rule pack's fixture format). Missing also raises `ReplyNotRecorded`.

Neither client can reach a network: there is no HTTP code in this module.
"""
from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence, Union

from detectors.core.files import atomic_write_text
from detectors.core.safety import PLACEHOLDER, Secrets, scrub, scrub_obj, secret_list
from detectors.core.timing import Moment, TimingError, epoch_seconds, parse_duration, record_time

CLUSTER = "_cluster"
BUILDINFO_LABEL = "_buildinfo"
KINDS = ("instant", "range")
QUESTION_FIELDS = ("tool", "label", "query", "kind", "time", "start", "end", "step", "pool")
REPLY_FIELDS = ("question", "captured_at", "ok", "http_status", "body", "error", "elapsed_s")


# --------------------------------------------------------------------------- #
# Records
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Question:
    """One question as asked. Same fields as ascender.recorder.model.Question."""

    tool: str
    label: str
    query: str
    kind: str = "instant"
    time: Optional[str] = None      # RFC3339, instant questions
    start: Optional[str] = None     # RFC3339, range questions
    end: Optional[str] = None
    step: Optional[str] = None      # e.g. "300s"
    pool: str = CLUSTER

    def key(self) -> str:
        """Identity within one reply file. Same as the recorder's key (the pool
        is not part of it)."""
        return f"{self.tool}\x1f{self.label}\x1f{self.query}\x1f{self.time or ''}" \
               f"\x1f{self.start or ''}\x1f{self.end or ''}\x1f{self.step or ''}"

    def to_dict(self) -> dict[str, Any]:
        return {f: getattr(self, f) for f in QUESTION_FIELDS}

    @staticmethod
    def from_dict(d: Mapping[str, Any]) -> "Question":
        unknown = set(d) - set(QUESTION_FIELDS)
        if unknown:
            raise ValueError(f"unknown question fields: {sorted(unknown)}")
        return Question(**{k: d[k] for k in QUESTION_FIELDS if k in d})


@dataclass(frozen=True)
class Failure:
    """Why a reply is not ok. Kept in memory only; never written to a file.

    kind: "transport" (no HTTP reply), "http" (status >= 400), "redirect"
    (3xx, not followed), "not_json", "prom_error" (HTTP 200 but status is not
    "success"), "budget" (not sent: budget spent), "unserializable" (body
    could not be saved as JSON).
    """

    kind: str
    detail: str
    attempts: int = 1
    exc_type: Optional[str] = None     # e.g. "ConnectionError" (transport), "JSONDecodeError" (not_json)
    text: Optional[str] = None         # first 400 chars of the raw reply text, scrubbed
    exc_message: Optional[str] = None  # str(exception), scrubbed (transport, not_json)


@dataclass
class Reply:
    """One question's reply. `ok` is True only for HTTP 200 with
    `"status": "success"`. When `ok` is False, `error` is non-empty."""

    question: Question
    captured_at: str
    ok: bool
    http_status: Optional[int] = None
    body: Any = None
    error: Optional[str] = None
    elapsed_s: Optional[float] = None
    failure: Optional[Failure] = field(default=None, compare=False, repr=False)

    def to_record(self) -> dict[str, Any]:
        """The JSON-ready record (the seven fields, no `failure`)."""
        return {
            "question": self.question.to_dict(),
            "captured_at": self.captured_at,
            "ok": bool(self.ok),
            "http_status": self.http_status,
            "body": self.body,
            "error": self.error,
            "elapsed_s": self.elapsed_s,
        }

    @staticmethod
    def from_record(d: Mapping[str, Any]) -> "Reply":
        unknown = set(d) - set(REPLY_FIELDS)
        if unknown:
            raise ValueError(f"unknown reply fields: {sorted(unknown)}")
        if "question" not in d or "ok" not in d:
            raise ValueError("a reply record needs `question` and `ok`")
        return Reply(question=Question.from_dict(d["question"]),
                     captured_at=str(d.get("captured_at") or ""), ok=bool(d["ok"]),
                     http_status=d.get("http_status"), body=d.get("body"),
                     error=d.get("error"), elapsed_s=d.get("elapsed_s"))

    def result(self) -> list[Any]:
        """`body.data.result` as a list ([] for a scalar or a failed reply).
        Callers must check `ok` first: an empty list from a failed reply is
        not "no series"."""
        try:
            res = self.body["data"]["result"]
        except (TypeError, KeyError):
            return []
        return list(res) if isinstance(res, list) else []


def sample_value(raw: Any) -> Optional[float]:
    """The number in one Prometheus sample value (the "1.5" of
    `"value": [ts, "1.5"]`). None when it is not a finite number: a NaN (0/0)
    or an infinity is missing, never a number. Every reader of a reply's
    sample value goes through here (tests/test_reply_values.py)."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def series_value(item: Any) -> Optional[float]:
    """sample_value of one series of an instant vector (`item["value"][1]`).
    None when the series has no value."""
    try:
        raw = item["value"][1]
    except (KeyError, IndexError, TypeError):
        return None
    return sample_value(raw)


def vector_rows(reply_or_body: Any) -> Optional[list[tuple[dict[str, str], Optional[float]]]]:
    """(labels, value) for each series of an instant vector. None when the
    reply is not ok or not a vector (missing is never []). A value that is
    not a finite number comes back as None (missing, never 0)."""
    if isinstance(reply_or_body, Reply):
        if not reply_or_body.ok:
            return None
        body = reply_or_body.body
    else:
        body = reply_or_body
    if not isinstance(body, Mapping) or body.get("status") != "success":
        return None
    data = body.get("data") or {}
    if data.get("resultType") != "vector" or not isinstance(data.get("result"), list):
        return None
    out: list[tuple[dict[str, str], Optional[float]]] = []
    for item in data["result"]:
        labels = dict((item or {}).get("metric") or {})
        value = series_value(item)
        out.append(({str(k): str(v) for k, v in labels.items()}, value))
    return out


class ReplyNotRecorded(LookupError):
    """No saved reply answers this question. A distinct, loud result: callers
    must report "reply not recorded", never treat it as empty or zero."""

    def __init__(self, question: Question, reason: str = "") -> None:
        self.question = question
        self.reason = reason or "no reply was recorded for this question at this moment"
        moment = question.time or (f"{question.start}..{question.end} step {question.step}"
                                   if question.kind == "range" else "(no moment)")
        super().__init__(f"reply not recorded: {question.label or question.query!r} at "
                         f"{moment}: {self.reason}")


def record_line(reply: Reply, *, secrets: Secrets = (), placeholder: str = PLACEHOLDER) -> str:
    """One JSON line (no newline) for a reply, with every secret scrubbed.

    A failed reply with no error text gets "query failed (no detail)". A body
    that cannot be saved as JSON (or holds NaN) is replaced by null, and the
    line is marked not ok with the reason.
    """
    rec = reply.to_record()
    if not rec["ok"] and not rec["error"]:
        rec["error"] = "query failed (no detail)"
    found = secret_list(secrets)
    rec = scrub_obj(rec, found, placeholder)
    try:
        text = json.dumps(rec, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        rec["body"] = None
        rec["ok"] = False
        rec["error"] = f"reply body could not be saved as JSON: {exc}"
        text = json.dumps(rec, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return scrub(text, found, placeholder)  # belt and braces: escaped forms too


def parse_lines(text: str, source: str = "") -> list[Reply]:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(Reply.from_record(json.loads(line)))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{source or 'replies'} line {n}: not a reply record: {exc}") from exc
    return out


def read_replies(path: Union[str, Path]) -> list[Reply]:
    """Every reply in a JSONL file, in file order. A missing file is []. A
    malformed line raises ValueError naming the line (never skipped)."""
    p = Path(path)
    if not p.is_file():
        return []
    return parse_lines(p.read_text(encoding="utf-8"), str(p))


def write_replies(path: Union[str, Path], replies: Iterable[Reply], *, secrets: Secrets = (),
                  placeholder: str = PLACEHOLDER) -> Path:
    """Write replies as JSONL, atomically, in the order given."""
    return atomic_write_text(path, "".join(record_line(r, secrets=secrets, placeholder=placeholder)
                                           + "\n" for r in replies))


class ReplyWriter:
    """Keeps one reply per question in a JSONL file. Safe to run twice.

    - Opening loads what the file already holds.
    - `write(reply)` replaces the entry with the same `Question.key()` (newest
      wins), except that with `keep_ok=True` (default) a failed reply never
      replaces an ok one. New questions are appended in arrival order.
    - Every failed reply is also appended to `errors_path` when given, so a
      later success never hides an earlier failure (the recorder's rule).
    - The files are rewritten with temp file + rename every `flush_every`
      writes and on `close()`. Thread-safe.
    """

    def __init__(self, path: Union[str, Path], *, errors_path: Union[str, Path, None] = None,
                 secrets: Secrets = (), placeholder: str = PLACEHOLDER, flush_every: int = 1,
                 keep_ok: bool = True) -> None:
        self.path = Path(path)
        self.errors_path = Path(errors_path) if errors_path is not None else None
        self._secrets = secret_list(secrets)
        self._placeholder = placeholder
        self._flush_every = max(1, int(flush_every))
        self._keep_ok = keep_ok
        self._lock = threading.Lock()
        self._entries: dict[str, Reply] = {}
        for r in read_replies(self.path):
            self._entries[r.question.key()] = r
        self._errors: list[Reply] = read_replies(self.errors_path) if self.errors_path else []
        self._pending = 0
        self.written = 0        # replies passed to write() in this session
        self.kept_ok = 0        # failed replies that did not replace an ok one

    def add_secrets(self, secrets: Secrets) -> None:
        self._secrets = secret_list(self._secrets + secret_list(secrets))

    def write(self, reply: Reply) -> None:
        with self._lock:
            key = reply.question.key()
            old = self._entries.get(key)
            if not reply.ok and self.errors_path is not None:
                self._errors.append(reply)
            if old is not None and old.ok and not reply.ok and self._keep_ok:
                self.kept_ok += 1
            else:
                self._entries[key] = reply
            self.written += 1
            self._pending += 1
            if self._pending >= self._flush_every:
                self._flush_locked()

    def _flush_locked(self) -> None:
        write_replies(self.path, self._entries.values(), secrets=self._secrets,
                      placeholder=self._placeholder)
        if self.errors_path is not None:
            write_replies(self.errors_path, self._errors, secrets=self._secrets,
                          placeholder=self._placeholder)
        self._pending = 0

    def flush(self) -> None:
        """Write unwritten changes. With none, nothing is touched (a run that
        asked nothing leaves no file behind)."""
        with self._lock:
            if self._pending:
                self._flush_locked()

    def close(self) -> None:
        self.flush()

    def replies(self) -> list[Reply]:
        with self._lock:
            return list(self._entries.values())

    def __enter__(self) -> "ReplyWriter":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# --------------------------------------------------------------------------- #
# Query text normalisation
# --------------------------------------------------------------------------- #


def normalize_query(text: str) -> str:
    """Runs of whitespace become one space; ends trimmed (the rule pack's rule)."""
    return " ".join((text or "").split())


def strip_query(text: str) -> str:
    """Every whitespace character outside quoted strings removed. Used as a
    second, looser lookup key (`sum by(x)` == `sum by (x)`)."""
    out: list[str] = []
    quote: Optional[str] = None
    escaped = False
    for ch in text or "":
        if quote:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\" and quote != "`":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in "\"'`":
            quote = ch
            out.append(ch)
        elif not ch.isspace():
            out.append(ch)
    return "".join(out)


def _moment_key(value: Optional[Moment]) -> Optional[int]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return int(round(epoch_seconds(value)))
    except TimingError:
        return None


def _step_key(value: Optional[Union[str, int, float]]) -> Optional[float]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return parse_duration(value)
    except TimingError:
        return None


def _lookup_keys(q: Question) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    if q.kind == "range":
        when: tuple[Any, ...] = (_moment_key(q.start), _moment_key(q.end), _step_key(q.step))
    else:
        when = (_moment_key(q.time),)
    return (normalize_query(q.query), q.kind, *when), (strip_query(q.query), q.kind, *when)


# --------------------------------------------------------------------------- #
# Offline clients
# --------------------------------------------------------------------------- #


def _better(new: Reply, old: Optional[Reply]) -> bool:
    """Prefer an ok reply; among equals, the later one in file order."""
    if old is None:
        return True
    if old.ok and not new.ok:
        return False
    return True


class SnapshotClient:
    """Answers questions from saved replies. No network, no token.

    Same methods as `prom.PromClient`: `ask`, `query`, `query_range`,
    `buildinfo`. Each returns the saved `Reply` (a saved failure comes back
    as that failure) or raises `ReplyNotRecorded`.

    `default_at` is used when `query(..., at=None)`: the snapshot's moment.
    `tool` / `pool`, when set, restrict which saved replies may answer.
    """

    def __init__(self, replies: Iterable[Reply], *, default_at: Optional[Moment] = None,
                 tool: Optional[str] = None, pool: Optional[str] = None,
                 source: str = "") -> None:
        self.default_at = default_at
        self.source = source
        self._exact: dict[tuple[Any, ...], Reply] = {}
        self._loose: dict[tuple[Any, ...], dict[str, Reply]] = {}
        self._buildinfo: Optional[Reply] = None
        self.count = 0
        self.asked = 0
        self.missing: list[Question] = []
        for r in replies:
            q = r.question
            if tool is not None and q.tool != tool and q.label != BUILDINFO_LABEL:
                continue
            if pool is not None and q.pool != pool and q.label != BUILDINFO_LABEL:
                continue
            self.count += 1
            if q.label == BUILDINFO_LABEL and q.query == "":
                if _better(r, self._buildinfo):
                    self._buildinfo = r
                continue
            exact, loose = _lookup_keys(q)
            if _better(r, self._exact.get(exact)):
                self._exact[exact] = r
            bucket = self._loose.setdefault(loose, {})
            if _better(r, bucket.get(exact[0])):
                bucket[exact[0]] = r

    # -- construction ------------------------------------------------------

    @classmethod
    def from_files(cls, paths: Sequence[Union[str, Path]], **kwargs: Any) -> "SnapshotClient":
        replies: list[Reply] = []
        for p in paths:
            if not Path(p).is_file():
                raise FileNotFoundError(f"reply file not found: {p}")
            replies.extend(read_replies(p))
        kwargs.setdefault("source", ", ".join(str(p) for p in paths))
        return cls(replies, **kwargs)

    @classmethod
    def from_snapshot(cls, folder: Union[str, Path], **kwargs: Any) -> "SnapshotClient":
        """All `replies/*.jsonl` except `errors.jsonl`. `default_at` defaults
        to manifest.json's `moment` when there is one."""
        root = Path(folder)
        files = sorted(p for p in (root / "replies").glob("*.jsonl") if p.name != "errors.jsonl")
        if not files:
            raise FileNotFoundError(f"no reply files in {root / 'replies'}")
        if "default_at" not in kwargs:
            manifest = root / "manifest.json"
            if manifest.is_file():
                kwargs["default_at"] = json.loads(manifest.read_text(encoding="utf-8")).get("moment")
        kwargs.setdefault("source", str(root))
        return cls.from_files(files, **kwargs)

    # -- the client interface ----------------------------------------------

    @property
    def request_count(self) -> int:
        """Network requests sent: always 0."""
        return 0

    def close(self) -> None:
        return None

    def find(self, q: Question) -> Optional[Reply]:
        """The saved reply for a question, or None. Does not count as asked."""
        if q.label == BUILDINFO_LABEL and q.query == "":
            return self._buildinfo
        exact, loose = _lookup_keys(q)
        hit = self._exact.get(exact)
        if hit is not None:
            return hit
        bucket = self._loose.get(loose) or {}
        if len(bucket) == 1:
            return next(iter(bucket.values()))
        return None

    def ask(self, q: Question) -> Reply:
        self.asked += 1
        if q.kind not in KINDS:
            raise ValueError(f"unknown question kind {q.kind!r}")
        if q.kind == "instant" and q.time is None and q.label != BUILDINFO_LABEL:
            if self.default_at is None:
                self.missing.append(q)
                raise ReplyNotRecorded(q, "the question names no moment and the snapshot "
                                          "has no default moment")
            q = Question(**{**q.to_dict(), "time": record_time(self.default_at)})
        hit = self.find(q)
        if hit is None:
            self.missing.append(q)
            raise ReplyNotRecorded(q)
        return hit

    def query(self, promql: str, *, at: Optional[Moment] = None, label: str = "",
              timeout: Optional[float] = None, tool: str = "", pool: str = CLUSTER) -> Reply:
        del timeout
        time = record_time(at) if at is not None else None
        return self.ask(Question(tool=tool, label=label, query=promql, kind="instant",
                                 time=time, pool=pool))

    def query_range(self, promql: str, *, start: Moment, end: Moment, step: Union[str, int, float],
                    label: str = "", timeout: Optional[float] = None, tool: str = "",
                    pool: str = CLUSTER) -> Reply:
        del timeout
        return self.ask(Question(tool=tool, label=label, query=promql, kind="range",
                                 start=record_time(start), end=record_time(end),
                                 step=_step_text(step), pool=pool))

    def buildinfo(self, *, timeout: Optional[float] = None) -> Reply:
        del timeout
        return self.ask(Question(tool="", label=BUILDINFO_LABEL, query="", kind="instant"))

    def __iter__(self) -> Iterator[Reply]:
        return iter(self._exact.values())


def _step_text(step: Union[str, int, float]) -> str:
    if isinstance(step, (int, float)) and not isinstance(step, bool):
        return f"{int(step)}s" if float(step).is_integer() else f"{step}s"
    return str(step)


def load_fixture_dir(fixtures_dir: Union[str, Path]) -> dict[str, Any]:
    """The rule pack's fixture format: `queries.json` mapping PromQL to a
    reply body, and/or `*.json` files each holding {"query", "response"}.
    Returns {normalized query: body}."""
    root = Path(fixtures_dir)
    out: dict[str, Any] = {}
    index = root / "queries.json"
    if index.is_file():
        loaded = json.loads(index.read_text(encoding="utf-8"))
        out.update({normalize_query(k): v for k, v in loaded.items()})
    for path in sorted(root.glob("*.json")):
        if path.name == "queries.json":
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, Mapping) and "query" in payload and "response" in payload:
            out[normalize_query(str(payload["query"]))] = payload["response"]
    return out


class FixtureClient:
    """Canned reply bodies keyed by query text only (any moment). No network.

    `bodies` maps PromQL text to a Prometheus reply body. A query with no
    body raises `ReplyNotRecorded`. A body whose status is not "success" comes
    back as a failed Reply (kind "prom_error").
    """

    def __init__(self, bodies: Mapping[str, Any], *, buildinfo_body: Optional[Mapping[str, Any]] = None,
                 tool: str = "", pool: str = CLUSTER) -> None:
        self._bodies = {normalize_query(k): v for k, v in bodies.items()}
        self._loose: dict[str, list[str]] = {}
        for k in self._bodies:
            self._loose.setdefault(strip_query(k), []).append(k)
        self._buildinfo = buildinfo_body or {"status": "success", "data": {"version": "fixture"}}
        self.tool, self.pool = tool, pool
        self.asked = 0
        self.missing: list[Question] = []

    @classmethod
    def from_dir(cls, fixtures_dir: Union[str, Path], **kwargs: Any) -> "FixtureClient":
        return cls(load_fixture_dir(fixtures_dir), **kwargs)

    @property
    def request_count(self) -> int:
        return 0

    def close(self) -> None:
        return None

    def _reply(self, q: Question, body: Any) -> Reply:
        ok = isinstance(body, Mapping) and body.get("status") == "success"
        failure = None
        error = None
        if not ok:
            detail = (f"Prometheus returned status={body.get('status')!r}: {body.get('error')!r}"
                      if isinstance(body, Mapping) else "fixture body is not a JSON object")
            error = detail
            failure = Failure(kind="prom_error", detail=detail)
        return Reply(question=q, captured_at=record_time(None), ok=ok, http_status=None,
                     body=body, error=error, elapsed_s=0.0, failure=failure)

    def ask(self, q: Question) -> Reply:
        self.asked += 1
        if q.label == BUILDINFO_LABEL and q.query == "":
            return self._reply(q, self._buildinfo)
        key = normalize_query(q.query)
        if key not in self._bodies:
            loose = self._loose.get(strip_query(key)) or []
            if len(loose) != 1:
                self.missing.append(q)
                raise ReplyNotRecorded(q, "no fixture for this query")
            key = loose[0]
        return self._reply(q, self._bodies[key])

    def query(self, promql: str, *, at: Optional[Moment] = None, label: str = "",
              timeout: Optional[float] = None, tool: Optional[str] = None,
              pool: Optional[str] = None) -> Reply:
        del timeout
        return self.ask(Question(tool=self.tool if tool is None else tool, label=label,
                                 query=promql, kind="instant",
                                 time=record_time(at) if at is not None else None,
                                 pool=self.pool if pool is None else pool))

    def query_range(self, promql: str, *, start: Moment, end: Moment, step: Union[str, int, float],
                    label: str = "", timeout: Optional[float] = None) -> Reply:
        del timeout
        return self.ask(Question(tool=self.tool, label=label, query=promql, kind="range",
                                 start=record_time(start), end=record_time(end),
                                 step=_step_text(step), pool=self.pool))

    def buildinfo(self, *, timeout: Optional[float] = None) -> Reply:
        del timeout
        return self.ask(Question(tool=self.tool, label=BUILDINFO_LABEL, query="", kind="instant"))
