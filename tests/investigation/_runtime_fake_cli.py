#!/usr/bin/env python3
"""Test-only: the runtime's CLI with the fake adapter registered.

Subprocess tests run this file (by path, so Python finds the fake adapter
beside it) instead of `python -m ascender.investigation.runtime`, so the
shipped CLI never has an environment or plugin hook for loading adapters.
"""
import sys

import _runtime_fake_adapter as fake  # noqa: E402
from ascender.investigation.runtime.cli import main  # noqa: E402

if __name__ == "__main__":
    fake.use_both()
    sys.exit(main())
