"""Shared child-env keys that keep subprocess coverage working.

The env-isolation tests build a scrubbed env for their python children
(fake HOME, PATH holding only git). Those children still need to be
measured when the suite runs under ``coverage run``: the parent exports
``COVERAGE_PROCESS_START``/``COVERAGE_PROCESS_CONFIG`` (.coveragerc sets
``patch = subprocess``) and the tests forward every ``COVERAGE_*`` key.
That forwards the *config*, but not the *import*: on a ``pip install
--user`` coverage the child finds coverage (and its ``a1_coverage.pth``
startup hook) through the user site-packages, which are resolved via
``$HOME`` — scrubbed along with everything else. The child then runs
unmeasured, and a file exercised only by such tests (new_study.py) reads
0% locally while CI's system-site coverage reads 85%.

``covsite_env()`` adds the one key that closes the gap without un-scrubbing
anything: ``PYTHONPATH`` pointing at ``tests/investigation/_covsite`` (its
``sitecustomize`` runs ``coverage.process_startup()`` in the child). The
key is inert when the suite is not run under coverage (the hook checks
``COVERAGE_PROCESS_START`` / ``COVERAGE_PROCESS_CONFIG`` first), and
harmless when the child's own site already started coverage
(``process_startup`` is idempotent). Ascender's suite runs in the
checkout's .venv (scripts/coverage.sh), where coverage is in the venv's own
site-packages, so every child of that Python can import it whatever HOME
says; nothing here changes the child's sys.path.
"""
import os
from pathlib import Path

_COVSITE = Path(__file__).resolve().parent / "_covsite"


def covsite_env() -> dict:
    """Env keys a scrubbed child env needs to stay measurable."""
    keys: dict[str, str] = {}
    if os.environ.get("COVERAGE_PROCESS_START") or \
            os.environ.get("COVERAGE_PROCESS_CONFIG"):
        # Do not clobber a PYTHONPATH the caller set for its own reasons;
        # append ours after it.
        existing = os.environ.get("PYTHONPATH", "")
        parts = [p for p in existing.split(os.pathsep) if p]
        ours = str(_COVSITE)
        if ours not in parts:
            parts.append(ours)
        keys["PYTHONPATH"] = os.pathsep.join(parts)
    return keys
