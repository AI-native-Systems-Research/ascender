"""The five seams between the loop and the world outside it (design: "Making
Hive and Crux optional"). The loop calls the interface, never a local
version directly, so a Hive or Crux version can take its place later.

    signals in    signals_in.py   built in Phase 3
    work queue    work_queue.py   built in Phase 3
    approvals     approvals.py    built in Phase 4
    memory        memory.py       built in Phase 4
    actions out   actions.py      built in Phase 6

Each interface is a `typing.Protocol`; `local(workspace)` returns the local
version.
"""
