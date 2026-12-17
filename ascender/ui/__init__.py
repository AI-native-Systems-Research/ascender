"""The local page (`ascender ui`): one window, on this machine only.

    server.py   start, token, request routing, safety checks, JSON out
    api.py      the window's JSON: folders, cards, a finding, the config
    data.py     read cases, events, inbox items, study file lists
    lists.py    which list each item belongs on
    actions.py  one step of one action -> the same code the CLI uses
    charts.py   the evidence charts and stall strips, as SVG
    links.py    the links and fixed words the actions share
    helper.py   the read-only helper bot (the owner's agent command)
    md.py       a small, safe Markdown reader
    web/        the window: HTML, CSS, ES modules and the vendored Carbon
"""
