"""The helper's Markdown reader (ascender/ui/web/md.js): what parse()
makes of the replies an agent gives. It runs the module with Node, which
the page does not need; without Node these tests are skipped.

Reads only the file in the repo."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from ascender.ui import server

MD = server.WEB / "md.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="no node on this machine")


def _run(expr: str):
    """The JSON of `expr`, with parse, inline and safeHref from md.js."""
    script = (f"import {{ parse, inline, safeHref }} from {json.dumps(MD.as_uri())};\n"
              f"console.log(JSON.stringify({expr}));\n")
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True,
                         text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def _texts(pieces):
    return "".join(p.get("v", "") if p["t"] in ("text", "code") else _texts(p["c"])
                   for p in pieces)


def test_a_list_is_a_list():
    text = "I can explain:\n\n- what a card means\n- why it asks\n\nTo act, use the buttons."
    p, lst, end = _run(f"parse({json.dumps(text)})")
    assert p["t"] == "p" and end["t"] == "p"
    assert lst["t"] == "list" and not lst["ordered"]
    assert [_texts(i[0]["c"]) for i in lst["items"]] == ["what a card means", "why it asks"]


def test_a_list_under_an_item_is_nested_in_it():
    (lst,) = _run('parse("1. one\\n2. two\\n   - a\\n   - b\\n3. three")')
    assert lst["ordered"] and len(lst["items"]) == 3
    two = lst["items"][1]
    assert _texts(two[0]["c"]) == "two" and two[1]["t"] == "list" and len(two[1]["items"]) == 2


def test_a_code_block_keeps_its_text_and_a_fence_not_closed_runs_on():
    p, code, done = _run('parse("Run:\\n```bash\\nascender map --top\\n```\\nDone")')
    assert code == {"t": "code", "lang": "bash", "text": "ascender map --top"}
    (still,) = _run('parse("```\\nnot closed yet")')
    assert still["t"] == "code" and still["text"] == "not closed yet"


def test_inline_marks():
    pieces = _run('inline("a **b** *c* snake_case `x*y` [l](https://made-up.example)")')
    kinds = [p["t"] for p in pieces if p["t"] != "text"]
    assert kinds == ["strong", "em", "code", "link"]
    assert "snake_case" in _texts(pieces)                   # no italic inside a word
    assert next(p for p in pieces if p["t"] == "code")["v"] == "x*y"


def test_markup_stays_text_and_only_safe_links_are_followed():
    (p,) = _run('parse("<script>alert(1)</script> <b>x</b>")')
    assert p["c"] == [{"t": "text", "v": "<script>alert(1)</script> <b>x</b>"}]
    assert _run('["javascript:alert(1)", "data:x", "https://a.example", "#/needs", "/api/x"]'
                '.map(safeHref)') == [False, False, True, True, False]


def test_a_table_a_heading_a_quote_and_a_rule():
    out = _run('parse("## Title\\n\\n| a | b |\\n|---|---|\\n| 1 | `x` |\\n\\n> said\\n\\n---")')
    assert [b["t"] for b in out] == ["h", "table", "quote", "hr"]
    assert out[0]["level"] == 2 and len(out[1]["rows"]) == 1
