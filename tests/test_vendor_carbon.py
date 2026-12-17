"""The vendored Carbon files (scripts/vendor_carbon.py).

The page loads IBM Carbon from ascender/ui/web/vendor/, never from a CDN.
These tests check the files there against their pinned hashes, and run the
script's download path against a fake fetcher: made-up bundles and made-up
tarballs, built in memory. Nothing here touches the network.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vendor_carbon.py"


def _load():
    spec = importlib.util.spec_from_file_location("vendor_carbon", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


vc = _load()


# -- the files in the repo ---------------------------------------------------- #


def test_vendored_files_match_the_manifest():
    assert vc.check() == []


def test_vendor_readme_lists_every_hash():
    text = (vc.VENDOR / vc.README).read_text(encoding="utf-8")
    for path, digest in vc.manifest().items():
        assert f"| `{path}` | `{digest}` |" in text


def test_vendored_size_is_small_enough():
    total = sum((vc.VENDOR / p).stat().st_size for p in vc.manifest())
    assert total < 3_000_000


def test_main_check_is_the_default(capsys):
    assert vc.main([]) == 0
    assert capsys.readouterr().out == ""


# -- the download path, with fakes -------------------------------------------- #


def _tgz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _integrity(blob: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()


STYLES = (":root { color-scheme: light; }\n"
          ":root {\n  --cds-layer: #f4f4f4;\n}\n"
          "@media (min-width: 1px) { :root { --cds-grid-columns: 8; } }\n"
          ".cds--white {\n  --cds-background: #ffffff;\n}\n"
          "/* the light theme */ .cds--g10 {\n  --cds-background: #f4f4f4;\n}\n"
          ".cds--g100 {\n  --cds-background: #161616;\n}\n"
          ".cds--g100 .cds--thing { color: red; }\n")
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><title>x</title>'
       '<path d="M1 1h30v30H1z"/></svg>')


@pytest.fixture
def fake(monkeypatch):
    """A fake CDN and npm: (fetch, the URLs it was asked for)."""
    monkeypatch.setattr(vc, "COMPONENTS", ("button", "modal"))
    monkeypatch.setattr(vc, "ICONS", ("email", "bot"))
    cdn = {
        "button.min.js": b'import{a}from"./chunk-A.js";import"./chunk-B.js";',
        "modal.min.js": b'export{b}from"./chunk-B.js";const c=()=>import("./chunk-C.js");',
        "chunk-A.js": b"export const a=1;",
        "chunk-B.js": b'import{a}from"./chunk-A.js";export const b=a;',
        "chunk-C.js": b"export default 1;",
    }
    tars = {
        "@carbon/web-components": _tgz({"package/LICENSE": b"Apache"}),
        "@carbon/styles": _tgz({"package/css/styles.css": STYLES.encode()}),
        "@carbon/icons": _tgz({"package/svg/32/email.svg": SVG.encode(),
                               "package/svg/32/bot.svg": SVG.encode()}),
        "@ibm/plex-sans": _tgz({
            "package/fonts/split/woff2/IBMPlexSans-Regular-Latin1.woff2": b"sans",
            "package/fonts/split/woff2/IBMPlexSans-SemiBold-Latin1.woff2": b"sans-bold",
            "package/LICENSE.txt": b"OFL"}),
        "@ibm/plex-mono": _tgz({
            "package/fonts/split/woff2/IBMPlexMono-Regular-Latin1.woff2": b"mono"}),
    }
    monkeypatch.setattr(vc, "NPM", {n: (v, _integrity(tars[n]), lic)
                                     for n, (v, _, lic) in vc.NPM.items()})
    asked = []
    urls = {vc.CDN + k: v for k, v in cdn.items()}
    urls.update({vc.tarball_url(n, vc.NPM[n][0]): b for n, b in tars.items()})

    def fetch(url: str) -> bytes:
        asked.append(url)
        return urls[url]
    return fetch, asked


def test_crawl_follows_every_import(fake):
    fetch, asked = fake
    got = vc.crawl(fetch)
    assert sorted(got) == ["carbon/button.min.js", "carbon/chunk-A.js", "carbon/chunk-B.js",
                           "carbon/chunk-C.js", "carbon/modal.min.js"]
    assert len(asked) == 5          # each file once


@pytest.mark.parametrize("js", ['import{x}from"lit";', 'import"./a/b.js";',
                                'import("../up.js")'])
def test_imports_refuse_anything_but_a_file_next_to_it(js):
    with pytest.raises(vc.VendorError):
        vc.imports(js)


def test_themes_keep_only_the_token_blocks():
    css = vc.themes_css(STYLES).decode()
    assert ".cds--g10 {" in css and ".cds--g100 {" in css
    assert "--cds-layer: #f4f4f4" in css
    assert "cds--white" not in css and "cds--thing" not in css
    assert "color-scheme" not in css       # a :root with no token
    assert "grid-columns" not in css       # inside @media: skipped whole


def test_themes_refuse_styles_with_no_dark_theme():
    with pytest.raises(vc.VendorError):
        vc.themes_css(".cds--g10 { --cds-x: 1; }")


def test_build_makes_every_file(fake):
    fetch, _ = fake
    files = vc.build(fetch)
    assert files["fonts/IBMPlexMono-Regular.woff2"] == b"mono"
    assert files["LICENSE-plex.txt"] == b"OFL"
    icons = files["icons.js"].decode()
    assert '"email": "<path d=\\"M1 1h30v30H1z\\"/>"' in icons
    assert "<title>" not in icons


def test_a_tarball_with_another_hash_is_refused(fake, monkeypatch):
    fetch, _ = fake
    monkeypatch.setitem(vc.NPM, "@ibm/plex-mono", ("2.5.0", "sha512-AAAA", "OFL-1.1"))
    with pytest.raises(vc.VendorError, match="plex-mono"):
        vc.build(fetch)


def test_update_then_check_then_fetch(fake, tmp_path, capsys):
    fetch, _ = fake
    vendor = tmp_path / "vendor"
    assert vc.main(["--update"], fetch=fetch, vendor=vendor) == 0
    hashes = json.loads((vendor / vc.MANIFEST).read_text())
    assert "carbon/chunk-C.js" in hashes
    assert "| `icons.js` |" in (vendor / vc.README).read_text()
    assert vc.main(["--check"], fetch=fetch, vendor=vendor) == 0
    # A fresh download of the same files passes, and puts back a lost one.
    (vendor / "carbon" / "chunk-A.js").unlink()
    assert vc.main([], fetch=fetch, vendor=vendor) == 1
    assert "missing: carbon/chunk-A.js" in capsys.readouterr().out
    assert vc.main(["--fetch"], fetch=fetch, vendor=vendor) == 0
    assert vc.check(vendor) == []


def test_check_names_changed_and_extra_files(fake, tmp_path, capsys):
    fetch, _ = fake
    vendor = tmp_path / "vendor"
    vc.main(["--update"], fetch=fetch, vendor=vendor)
    (vendor / "icons.js").write_text("changed")
    (vendor / "stray.js").write_text("x")
    assert vc.check(vendor) == ["changed: icons.js", "not in the manifest: stray.js"]


def test_fetch_refuses_a_download_that_is_not_the_pinned_set(fake, tmp_path, capsys):
    fetch, _ = fake
    vendor = tmp_path / "vendor"
    vc.main(["--update"], fetch=fetch, vendor=vendor)
    m = json.loads((vendor / vc.MANIFEST).read_text())
    m["carbon/chunk-A.js"] = "0" * 64
    (vendor / vc.MANIFEST).write_text(json.dumps(m))
    assert vc.main(["--fetch"], fetch=fetch, vendor=vendor) == 1
    assert "chunk-A.js" in capsys.readouterr().err


def test_a_failed_download_says_so(fake, tmp_path, capsys):
    def broken(url: str) -> bytes:
        raise OSError("offline")
    assert vc.main(["--update"], fetch=broken, vendor=tmp_path / "v") == 2
    assert "offline" in capsys.readouterr().err
