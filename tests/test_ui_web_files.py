"""The window's own files (ascender/ui/web/) load nothing from outside the
server, and every file they name is one the server serves.

Reads only the files in the repo."""
from __future__ import annotations

import re

import pytest

from ascender.ui import server

WEB = server.WEB
OWN = sorted(p for p in WEB.iterdir() if p.is_file())
#: The one outside-looking string allowed: the SVG namespace, which is a
#: name, never fetched.
NAMES_ONLY = ("http://www.w3.org/2000/svg",)
_REF = re.compile(r"""(?:src|href)="(/[^"#]*)"|from\s*"(/[^"]+)"|import\s*"(/[^"]+)"|"""
                  r"""import\(\s*"(/[^"]+)"\s*\)|url\(\s*["']?(/[^"')]+)["']?\s*\)""")
_URL = re.compile(r"""https?://[^\s"'`)]+""")


def _refs(text: str) -> set[str]:
    return {next(g for g in m.groups() if g) for m in _REF.finditer(text)}


def test_there_are_files_to_check():
    names = {p.name for p in OWN}
    assert {"index.html", "app.js", "app.css"} <= names


def test_every_own_file_is_served():
    assert {p.name for p in OWN} == set(server.WEB_FILES)


@pytest.mark.parametrize("path", OWN, ids=lambda p: p.name)
def test_every_file_named_is_on_the_servers_list(path):
    served = server.web_files()
    for ref in _refs(path.read_text(encoding="utf-8")):
        if not ref.startswith("/web/"):
            assert ref == "/", (path.name, ref)
            continue
        rel = ref[len("/web/"):]
        assert rel in served, (path.name, ref)
        assert served[rel].is_file(), (path.name, ref)


@pytest.mark.parametrize("path", OWN, ids=lambda p: p.name)
def test_nothing_is_loaded_from_outside(path):
    urls = [u for u in _URL.findall(path.read_text(encoding="utf-8")) if u not in NAMES_ONLY]
    assert urls == [], path.name


def test_the_vendored_modules_import_only_each_other():
    served = server.web_files()
    imp = re.compile(r"""(?:from|import)\s*\(?\s*["']([^"']+)["']""")
    for rel, p in served.items():
        if not (rel.startswith("vendor/") and rel.endswith(".js")):
            continue
        for spec in imp.findall(p.read_text(encoding="utf-8")):
            assert not re.match(r"^[a-z]+:", spec), (rel, spec)
            if spec.startswith("."):
                base = rel.rsplit("/", 1)[0]
                target = (WEB / base / spec).resolve().relative_to(WEB.resolve()).as_posix()
                assert target in served, (rel, spec)


def test_the_page_has_no_inline_script_or_style():
    """The CSP forbids them (script-src 'self', no 'unsafe-inline')."""
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert " style=" not in html and "<style" not in html
    assert not re.search(r"\son[a-z]+=", html)
    assert "script-src 'self'" in server.HEADERS["Content-Security-Policy"]


def test_the_pools_view_has_its_own_button_and_no_config_tab():
    """Pools: goals and rules is read only, so it is a view of its own, with
    a header button between the inbox and Configuration, not a
    Configuration tab."""
    html = (WEB / "index.html").read_text(encoding="utf-8")
    order = [html.index(f'id="nav-{v}"') for v in ("inbox", "pools", "config")]
    assert order == sorted(order) and 'id="pools-view"' in html
    app = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'icon("dashboard", 20)' in app and 'go("#/pools")' in app
    assert '["goals",' not in (WEB / "config.js").read_text(encoding="utf-8")
    assert "function goals()" in (WEB / "pools.js").read_text(encoding="utf-8")


def test_the_helpers_markdown_classes_are_its_own():
    """The server's Markdown (ascender.ui.md) uses .md, .md-code and
    .md-table, and .md scrolls on its own. The helper's replies use their
    own names, so a long reply never gets a second scroll bar."""
    js = (WEB / "md.js").read_text(encoding="utf-8") + (WEB / "helper.js").read_text(encoding="utf-8")
    used = set(re.findall(r'class: "([^"]+)"', js))
    words = {w for c in used for w in c.split()}
    assert not words & {"md", "md-code", "md-table", "md-copy", "md-h"}
    assert {"chat-md", "chat-code", "chat-copy", "chat-table"} <= words


def test_only_the_floating_panel_can_expand():
    """Expand is in the floating panel's top row, next to Close, not in
    the pane. New chat goes where each one puts the thread's tools. The
    icons are vendored, and the big size is kept to wide screens."""
    js = (WEB / "helper.js").read_text(encoding="utf-8")
    css = (WEB / "app.css").read_text(encoding="utf-8")
    icons = (WEB / "vendor" / "icons.js").read_text(encoding="utf-8")
    pane = (WEB / "pane.js").read_text(encoding="utf-8")
    head = js.split('head = h("div", { class: "bp-head" }', 1)[1].split(";", 1)[0]
    assert head.index('"thread-tools"') < head.index("expandTool()") < head.index('tool("close"')
    assert '"Expand"' in js and '"Collapse"' in js
    assert "expand" not in pane and "helper.tools(el)" in pane
    assert '"maximize":' in icons and '"minimize":' in icons
    wide = css.split("@media (min-width: 672px) {", 1)[1].split("\n}\n", 1)[0]
    assert ".bot-panel.big {" in wide and ".bot-panel.big .msgs { max-height: none; }" in wide
    assert ".tool.expand { display: none; }" in css


def test_a_thread_keeps_its_place():
    """Each drawing of a thread puts it back where it was scrolled to. A
    new question goes to the top, with its reply below it; a new chat goes
    to the end. The page's own scrolling is never taken for the owner's."""
    js = (WEB / "helper.js").read_text(encoding="utf-8")
    assert "keepScroll(key, el, msgs, was);" in js and "msgs.scrollTop = msgs.scrollHeight;" not in js
    body = lambda fn: js.split(fn, 1)[1].split("\n}\n", 1)[0]
    assert "scrollNext(key, ASKED);" in body("async function send(")
    assert "scrollNext(key, END);" in body("async function newChat(")
    assert "msgs.scrollTop === ours.at) return;" in body("function keepScroll(")


def test_the_glide_and_the_fade_respect_reduced_motion():
    """A new question glides to the top and the reply fades in, each on one
    clock that a redraw carries on. With reduced motion, neither moves."""
    js = (WEB / "helper.js").read_text(encoding="utf-8")
    css = (WEB / "app.css").read_text(encoding="utf-8")
    assert "!calm()" in js and 'matchMedia("(prefers-reduced-motion: reduce)")' in js
    assert "glides.get(where())" in js and "b.style.animationDelay" in js
    assert ".msg.fresh { animation: msg-in 240ms" in css and "const FADE_MS = 240;" in js
    assert "@media (prefers-reduced-motion: reduce) { * { transition: none !important; animation: none !important; } }" in css
