"""Plain English, but always the correct term (issue #173).

Ascender writes in plain words, yet a real term from llm-d, vLLM or
Kubernetes is never swapped for a made-up one: "decode server", not
"reply server". A made-up stand-in spread from the word list in
skills/ascender-tick/plain-words.md into every note and plan, so this test
reads the skills, the docs and the code for the old stand-ins.

In a doc, a stand-in in double quotes is a mention (a "wrong:" example),
not a use, and is allowed. In code, a quoted string is text Ascender shows,
so it counts.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: Made-up stand-ins, and the correct term to write instead.
STAND_INS = {
    r"reply[\s-]+(?:server|writ)": "decode server, decode",
    r"prompt[\s-]+reading": "prefill server, prefill",
    r"prompt\s+words": "prompt tokens",
    r"reply\s+speed": "time per output token (TPOT)",
    r"reply\s+tokens": "output tokens",
    r"reply\s+length": "output length",
    r"shared\s+(?:prompt\s+)?starts?\b": "shared prefix",
}
SUFFIXES = {".md", ".py", ".html", ".tmpl", ".yaml", ".yml", ".txt"}
WHERE = ("skills", "docs", "ascender", "detectors", "README.md", "CONTRIBUTING.md",
         "AGENTS.md")


def _files():
    for name in WHERE:
        path = ROOT / name
        found = [path] if path.is_file() else path.rglob("*")
        for f in found:
            if (f.is_file() and f.suffix in SUFFIXES
                    and "tests" not in f.relative_to(ROOT).parts):
                yield f


def test_no_made_up_stand_ins_for_real_terms():
    bad = []
    for f in _files():
        text = f.read_text(errors="replace")
        for rx, instead in STAND_INS.items():
            for m in re.finditer(rx, text, re.I):
                quoted = m.start() > 0 and text[m.start() - 1] == '"'
                if quoted and f.suffix != ".py":
                    continue
                line = text.count("\n", 0, m.start()) + 1
                bad.append(f"{f.relative_to(ROOT)}:{line}: {m.group(0)!r} "
                           f"(write: {instead})")
    assert not bad, "\n".join(bad)


def test_the_word_guide_keeps_real_terms_and_explains_them():
    text = (ROOT / "skills" / "ascender-tick" / "plain-words.md").read_text()
    flat = " ".join(text.split())
    assert "Use the correct term, and explain it the first time." in flat
    assert "or use the plain word instead" not in flat
    for term in ("prefill server / decode server", "TTFT", "TPOT", "KV cache", "tokens"):
        assert term in text, term
