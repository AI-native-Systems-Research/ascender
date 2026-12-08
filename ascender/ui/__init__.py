"""The local case page (`ascender ui`).

    server.py   start, token, request routing, safety checks
    data.py     read cases, events, inbox items, study file lists; no HTML
    pages.py    turn that data into HTML (escaped); no file reads
    actions.py  form -> edit.close / reopen / merge / split / ask
    static/     style.css (a copy of docs/starter/style.css), ui.css, ui.js
"""
