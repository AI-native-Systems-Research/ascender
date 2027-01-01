"""Progress lines for long runs (issue #424).

A first snapshot or a first tick can run for a long time. Without a word
from the run, an agent cannot tell a working run from a stuck one, and it
may stop the run or start a second one. While a run is on, it prints short
lines such as

    progress: day 2 of 5, recording, 30 of 100 requests, about 8 min left

to stderr. Every line starts with `progress:`. A line comes before each
step that may be slow (a day's questions, its raw data, the kubectl reads,
each verdict run, each check of the tick), and at least every INTERVAL_S
seconds while the run is on, also while one request is slow to come back.

The request count: each part of a day says how many requests it plans
(`expect`) once it knows, and the Prometheus client counts each request it
has sent, under a lock, when its reply is in (`request_done`). The raw data
export may have several requests open at once; each one counts when it is
done. A part only knows its count once it starts (the raw data export learns
its chunks from the series counts), so the total grows as the run goes on,
and "time left" is for the requests planned so far. With too little to go
on, the line says the time left is not known.

A line holds only counts, day numbers and the names of steps: never a
token, a URL or a host.

Nothing is printed when no run is on: a preview, a test that calls a
function on its own, or any command other than the ones that start a run
(`running`).
"""
from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

#: The most seconds between two progress lines while a run is on.
INTERVAL_S = 30.0
#: Every progress line starts with this.
PREFIX = "progress:"
#: Fewer requests done than this, or less time gone: too little to go on
#: for the time left.
MIN_DONE_FOR_ESTIMATE = 3
MIN_SECONDS_FOR_ESTIMATE = 5.0


def _to_stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def left_words(seconds: Optional[float]) -> str:
    """The time left in plain words."""
    if seconds is None:
        return "time left not known"
    if seconds < 60:
        return "less than a minute left"
    minutes = int(seconds // 60 + (1 if seconds % 60 >= 30 else 0))
    if minutes < 120:
        return f"about {minutes} min left"
    return f"about {round(minutes / 60)} h left"


class Progress:
    """The state of one run's progress lines. Safe across threads."""

    def __init__(self, *, say: Callable[[str], None] = _to_stderr,
                 clock: Callable[[], float] = time.monotonic,
                 interval: float = INTERVAL_S) -> None:
        self._say, self._clock, self.interval = say, clock, interval
        self._lock = threading.Lock()
        self.day: Optional[tuple[int, int]] = None
        self.step_words = ""
        self.expected = 0
        self.done = 0
        self._first: Optional[float] = None     # when the first planned request was
        self._last = clock()                    # when the last line went out

    # ---------------------------------------------------------------- state
    def set_day(self, n: Optional[int], of: int = 0) -> None:
        """Day `n` of `of`; None: the lines name no day."""
        with self._lock:
            self.day = None if n is None else (n, of)

    def expect(self, n: int) -> None:
        """A part of the run plans `n` more requests."""
        if n <= 0:
            return
        with self._lock:
            self.expected += n
            if self._first is None:
                self._first = self._clock()

    def request_done(self) -> None:
        """One request's reply is in (or it failed). A line goes out when the
        last one is INTERVAL_S old."""
        with self._lock:
            self.done += 1
            if self._first is None:
                self._first = self._clock()
            self._maybe_say()

    def step(self, words: str) -> None:
        """A step that may be slow starts: a line goes out now."""
        with self._lock:
            self.step_words = words
            self._say_now()

    def beat(self) -> None:
        """A line, when the last one is INTERVAL_S old (the heartbeat)."""
        with self._lock:
            self._maybe_say()

    def due_in(self) -> float:
        """Seconds until a line is due."""
        with self._lock:
            return self._last + self.interval - self._clock()

    # ---------------------------------------------------------------- words
    def seconds_left(self) -> Optional[float]:
        """For the requests planned so far, at the rate seen so far."""
        total = max(self.expected, self.done)
        if self._first is None or total == 0:
            return None
        if self.done >= total:
            return 0.0
        gone = self._clock() - self._first
        if self.done < MIN_DONE_FOR_ESTIMATE or gone < MIN_SECONDS_FOR_ESTIMATE:
            return None
        return gone / self.done * (total - self.done)

    def line(self) -> str:
        bits = []
        if self.day is not None:
            bits.append(f"day {self.day[0]} of {self.day[1]}")
        if self.step_words:
            bits.append(self.step_words)
        total = max(self.expected, self.done)
        if total:
            bits.append(f"{self.done} of {total} requests")
            bits.append(left_words(self.seconds_left()))
        return f"{PREFIX} {', '.join(bits) or 'working'}"

    def _maybe_say(self) -> None:
        if self._clock() - self._last >= self.interval:
            self._say_now()

    def _say_now(self) -> None:
        self._last = self._clock()
        try:
            self._say(self.line())
        except (OSError, ValueError):
            pass        # a closed stderr must not stop the run


_active: Optional[Progress] = None
_active_lock = threading.Lock()


def current() -> Optional[Progress]:
    return _active


@contextmanager
def running(*, say: Callable[[str], None] = _to_stderr,
            clock: Callable[[], float] = time.monotonic, interval: float = INTERVAL_S,
            heartbeat: bool = True) -> Iterator[Progress]:
    """Progress lines for the run inside. Inside another run (the tick's
    snapshot step), the outer run's lines go on and nothing new starts.
    `heartbeat`: a thread gives a line at least every `interval` seconds,
    also while no request comes back."""
    global _active
    with _active_lock:
        outer = _active
        if outer is None:
            _active = Progress(say=say, clock=clock, interval=interval)
        mine = _active
    if outer is not None:
        yield outer
        return
    stop = threading.Event()
    thread = None
    if heartbeat:
        def beat() -> None:
            # Wake when the last line is `interval` old, so no gap is longer.
            while not stop.wait(max(0.1, mine.due_in())):
                mine.beat()
        thread = threading.Thread(target=beat, name="progress", daemon=True)
        thread.start()
    try:
        yield mine
    finally:
        stop.set()
        if thread is not None:
            thread.join(timeout=5)
        with _active_lock:
            _active = None


# Calls for the code that does the work. Each does nothing when no run is on.

def set_day(n: Optional[int], of: int = 0) -> None:
    p = _active
    if p is not None:
        p.set_day(n, of)


def expect(n: int) -> None:
    p = _active
    if p is not None:
        p.expect(n)


def request_done() -> None:
    p = _active
    if p is not None:
        p.request_done()


def step(words: str) -> None:
    p = _active
    if p is not None:
        p.step(words)
