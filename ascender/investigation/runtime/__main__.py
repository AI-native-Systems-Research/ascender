"""AINS local runtime CLI. Thin entry point; the logic is in cli.py.

    python -m ascender.investigation.runtime [--study DIR | --db PATH] submit <msg.json|->
    python -m ascender.investigation.runtime [--study DIR | --db PATH] show <id> [--json]
    python -m ascender.investigation.runtime --study DIR export
    python -m ascender.investigation.runtime --study DIR prepare <work-id> [--target REPO] [--json]
    python -m ascender.investigation.runtime --study DIR approve <prep-id> --code <short> --source chat --quote "<reply>"
    python -m ascender.investigation.runtime --study DIR launch <prep-id>
    python -m ascender.investigation.runtime --study DIR status <inv-id|work-id>
    python -m ascender.investigation.runtime --study DIR cancel <inv-id> [--interrupt] [--reason TEXT]
    python -m ascender.investigation.runtime --study DIR recover
    python -m ascender.investigation.runtime --study DIR reconcile <inv-id> --mark-not-launched --quote "<reply>"

Run it from the checkout root (or with Ascender installed). See cli.py for
the commands and exit codes, and skills/investigation/references/
runtime-schemas/ for the message contracts.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # an install inside a target repo must not dirty it (D4)

from ascender.investigation.runtime.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
