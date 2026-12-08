"""Made-up replies for `run --dry-run`, so the dry run lists every question.

A dry run sends nothing, so every reply it sees is empty. With empty replies
each model stops at its first value question (`require_value` refuses an
empty reply), and every guard passes, so the dry run never sees a model's
later steps, its gate, or its dark branch (HL-003's fallback, for one).
A real run with real replies does reach them.

So the dry run runs each model again, many times, here, with replies made
up in memory, and notes every question the model asks. It is a small search:

- A plan says which made-up reply each question gets (by its text), and a
  reply for every question it does not name.
- The first plan answers every question with an empty reply (what the dry
  run itself sees).
- From a plan that found a new question, try each question it asked with
  each other reply: once for that question alone, and once for that
  question and every question after it (a gate needs several replies to
  change together).
- Stop when no plan finds a new question, or after `MAX_RUNS` runs. The
  second is a warning on stderr: the list may then miss some questions.

The made-up replies never leave this module: nothing is printed, recorded or
measured from them. `explore` returns only the questions (name, text,
window), each once, deduplicated by text with whitespace ignored, as saved
replies are matched. The dry run then asks each new one through its own
capture, which returns empty and sends nothing.

Nothing here opens a socket, reads a file or writes one. The models get a
context whose query function is the made-up one; a model has no other way
out (context.py).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from detectors.core.replies import normalize_query
from detectors.headroom.promql import QueryResult

#: The made-up replies, in the order the search tries them. "empty" first:
#: it is what the dry run itself sees.
#:   empty  no sample at all
#:   zero   one sample, 0
#:   one    one sample, 1 (an absent_over_time check reads 1 as "absent")
#:   two    two samples, 2 and 1 (two pods, say, not alike)
SHAPES = ("empty", "zero", "one", "two")

#: Runs of one model, at most. The search stops well before this on the
#: models as they are (a few hundred runs each); the limit only makes sure
#: it always ends.
MAX_RUNS = 5000


class _AnyLabels(dict):
    """A made-up sample's labels: every label name has a value, so a model
    that splits a reply by a label (pod, reason, source) sees a split."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self._n = n

    def get(self, key: Any, default: Any = None) -> Any:
        return f"made-up-{key}-{self._n}"

    def __getitem__(self, key: Any) -> Any:
        return self.get(key)

    def __contains__(self, key: Any) -> bool:
        return True


_VALUES = {"empty": (), "zero": (0.0,), "one": (1.0,), "two": (2.0, 1.0)}


def made_up_reply(name: str, pql: str, window: str, shape: str) -> QueryResult:
    """One made-up reply of the given shape."""
    values = _VALUES[shape]
    if not values:
        return QueryResult(name, pql, window, is_empty=True, result_type="vector")
    samples = tuple({"labels": _AnyLabels(i), "value": v} for i, v in enumerate(values))
    return QueryResult(name, pql, window, samples=samples, result_type="vector")


@dataclass(frozen=True)
class _Plan:
    fixed: tuple[tuple[str, str], ...]   # (question text, shape), sorted
    default: str                          # the shape of every other question

    def shape(self, text: str) -> str:
        return dict(self.fixed).get(text, self.default)


def _plan(fixed: dict[str, str], default: str) -> _Plan:
    return _Plan(tuple(sorted(fixed.items())), default)


Asked = tuple[str, str, str]   # (name, query text, window)


def _ask(run: Callable[[Any], Any], make_ctx: Callable[[Callable], Any],
         plan: _Plan) -> list[Asked]:
    """Run the model once on the plan's made-up replies; every question it
    asked, in order. A model may stop with any error: that is one outcome."""
    asked: list[Asked] = []

    def query_fn(name: str, pql: str, window: str) -> QueryResult:
        asked.append((name, pql, window))
        return made_up_reply(name, pql, window, plan.shape(normalize_query(pql)))

    try:
        run(make_ctx(query_fn))
    except Exception:
        pass
    return asked


def explore(run: Callable[[Any], Any], make_ctx: Callable[[Callable], Any],
            *, max_runs: int = MAX_RUNS) -> list[Asked]:
    """Every question `run` (one model's run(ctx)) asks across the search,
    each text once, in the order first asked. `make_ctx(query_fn)` builds the
    model's context around a query function."""
    found: dict[str, Asked] = {}
    tried: set[_Plan] = set()
    # The plans that found a new question, in the order found. The loop
    # below goes through it as it grows; `attempt` adds at most `max_runs`.
    fruitful: list[tuple[_Plan, list[str]]] = []
    cut = False

    def attempt(plan: _Plan) -> None:
        nonlocal cut
        if plan in tried:
            return
        if len(tried) >= max_runs:
            cut = True
            return
        tried.add(plan)
        texts: list[str] = []
        new = False
        for name, pql, window in _ask(run, make_ctx, plan):
            key = normalize_query(pql)
            if key not in texts:
                texts.append(key)
            if key not in found:
                found[key] = (name, pql, window)
                new = True
        if new:
            fruitful.append((plan, texts))

    attempt(_plan({}, SHAPES[0]))
    for plan, texts in fruitful:
        for i, text in enumerate(texts):
            for shape in SHAPES:
                if shape == plan.shape(text):
                    continue
                # This one reply changed.
                attempt(_plan({**dict(plan.fixed), text: shape}, plan.default))
                # This reply and every later one, asked yet or not.
                attempt(_plan({t: plan.shape(t) for t in texts[:i]}, shape))
    if cut:
        name = ".".join(str(getattr(run, k, "?")).rsplit(".", 1)[-1]
                        for k in ("__module__", "__name__"))
        print(f"warning: the dry run's question search for {name} stopped at {max_runs} "
              "runs, so its list may miss some later questions", file=sys.stderr)
    return list(found.values())


def explore_all(runs: Iterable[Callable[[Any], Any]],
                make_ctx: Callable[[Callable], Any]) -> list[Asked]:
    """`explore` for each model in turn; each text once overall."""
    out: dict[str, Asked] = {}
    for run in runs:
        for asked in explore(run, make_ctx):
            out.setdefault(normalize_query(asked[1]), asked)
    return list(out.values())
