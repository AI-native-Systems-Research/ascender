"""Cases: one suspected cause each, built from signals (plan Phase 3).

    store.py   the case record (case.json), its events, and the local work queue
    group.py   what the tick does with new signals: attach, repeat, or wait
               for grouping; and applying a grouping the agent wrote
    edit.py    the owner's choices: merge, split, close, reopen, a typed question

A case lives in `cases/<case-id>/`: case.json, events.jsonl, grouping.md.
Later phases add study/ and verdict.json.
"""
