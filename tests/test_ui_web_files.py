"""The window's own files (ascender/ui/web/) load nothing from outside the
server, and every file they name is one the server serves.

Reads only the files in the repo."""
from __future__ import annotations

import re

import pytest

from ascender.ui import app_server

WEB = app_server.WEB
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
    assert {p.name for p in OWN} == set(app_server.WEB_FILES)


@pytest.mark.parametrize("path", OWN, ids=lambda p: p.name)
def test_every_file_named_is_on_the_servers_list(path):
    served = app_server.web_files()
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
    served = app_server.web_files()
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
    assert "script-src 'self'" in app_server.HEADERS["Content-Security-Policy"]
