#!/usr/bin/env python3
"""Vendor IBM Carbon for the page: pinned files, checked by hash.

The page (`ascender ui`) draws with Carbon, IBM's own implementation of the
IBM Design Language. It loads every file from this machine: no CDN, no
Node, no build step. This script puts the files in ascender/ui/web/vendor/
and checks them.

    vendor_carbon.py            check the files in vendor/ against
    vendor_carbon.py --check    manifest.json (no network). Exit 1 on any
                                missing, changed or extra file.
    vendor_carbon.py --fetch    download the pinned versions, and write them
                                only if every file has the hash in
                                manifest.json (a fresh copy of the same files)
    vendor_carbon.py --update   download the pinned versions and write a new
                                manifest.json and VENDOR.md (after a version
                                below is changed on purpose)

What it fetches, all pinned below:

* the Carbon Web Components bundles (self-contained ES modules from IBM's
  CDN, one per component, and every chunk they import), each by sha256 in
  manifest.json;
* npm tarballs, each by its sha512 integrity here: @carbon/styles (only the
  theme tokens are kept, for the g10 and g100 themes), @carbon/icons (only
  the icons in ICONS, as one module), IBM Plex Sans and Mono (the Latin-1
  woff2 files) and the license files.

Stdlib only.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path
from typing import Callable, Mapping, Optional

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "ascender" / "ui" / "web" / "vendor"
MANIFEST = "manifest.json"
README = "VENDOR.md"

CARBON_WC = "2.70.0"
CDN = f"https://1.www.s81c.com/common/carbon/web-components/version/v{CARBON_WC}/"
#: The Carbon Web Components the page uses (each is <name>.min.js on the CDN).
COMPONENTS = ("ui-shell", "button", "icon-button", "modal", "tabs", "text-input",
              "textarea", "select", "checkbox", "tag", "notification", "search",
              "accordion", "structured-list", "toggle", "inline-loading", "radio-button")

#: npm tarballs: name -> (version, sha512 integrity, license).
NPM = {
    "@carbon/web-components": (CARBON_WC, "sha512-plnkUNcgSEy5Gdsqn7Y3dSH5Rs6qE5aBfv0yADI1QyHJ"
                                          "+X7QeTFk22iRTNraAA4RegIXQPA4Fudz2LAQvGniHw==",
                               "Apache-2.0"),
    "@carbon/styles": ("1.122.0", "sha512-ODVJI6A4fiIu0Xc13ZemrAjohtTaAERxVbK36WMg3ZDaLXexR/"
                                  "aWMK3IsSE9Iew0shNv5j2KyNJxA4Qol9lEkg==", "Apache-2.0"),
    "@carbon/icons": ("11.94.0", "sha512-hKqrxI8rJszEbf3qWEeZPhJuKxKaFAOfviqBoxux0aO/CrSzGazF"
                                 "apmX9tJ04eXtuGZfoonn+BgwNOgDF/x4mg==", "Apache-2.0"),
    "@ibm/plex-sans": ("2.0.0", "sha512-iGvuyYd1nBw5ojlspC+uMKvQNd1rlbPR4LX9bzn6KsnXULPemANY"
                                "mHyZPlrDGDBWaJb84crU/A4rNoH5dl3/Wg==", "OFL-1.1"),
    "@ibm/plex-mono": ("2.5.0", "sha512-STBJIPxPomOYPmBMO7z5TKPJUotAF9u3gAUumTqVgwgrAO+K4FRN"
                                "h0MlhsoJjKhJKsMbBJR10/bk4inkj/wc1w==", "OFL-1.1"),
}

#: vendor file -> (npm package, path in its tarball).
FILES = {
    "fonts/IBMPlexSans-Regular.woff2": ("@ibm/plex-sans",
                                        "package/fonts/split/woff2/IBMPlexSans-Regular-Latin1.woff2"),
    "fonts/IBMPlexSans-SemiBold.woff2": ("@ibm/plex-sans",
                                         "package/fonts/split/woff2/IBMPlexSans-SemiBold-Latin1.woff2"),
    "fonts/IBMPlexMono-Regular.woff2": ("@ibm/plex-mono",
                                        "package/fonts/split/woff2/IBMPlexMono-Regular-Latin1.woff2"),
    "LICENSE-carbon.txt": ("@carbon/web-components", "package/LICENSE"),
    "LICENSE-plex.txt": ("@ibm/plex-sans", "package/LICENSE.txt"),
}

#: The Carbon icons the page draws (32 px artboard), written as one module.
ICONS = ("email", "folder", "settings", "chat", "light", "asleep", "send", "stop--filled",
         "close", "checkmark", "checkmark--filled", "warning--filled", "error--filled",
         "information", "document", "filter", "add", "arrow--left", "renew", "bot",
         "list--checked", "launch", "copy", "circle-dash", "incomplete", "help", "view",
         "user", "email--new", "pin", "pin--filled", "dashboard", "arrow--up", "chat--launch",
         "maximize", "minimize")

#: The theme blocks kept from @carbon/styles' css/styles.css: the tokens of
#: the g10 (light) and g100 (dark) themes, and the :root blocks that set
#: tokens every theme shares (layout, layers).
THEME_SELECTORS = (":root", ".cds--g10", ".cds--g100")

_IMPORT = re.compile(r"""\bfrom\s*["']([^"']+)["']|\bimport\s*\(?\s*["']([^"']+)["']""")

Fetch = Callable[[str], bytes]


class VendorError(Exception):
    pass


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:    # noqa: S310 (pinned https hosts)
        return r.read()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def tarball_url(name: str, version: str) -> str:
    return f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"


def npm_tarball(name: str, fetch: Fetch) -> tarfile.TarFile:
    """The pinned tarball, checked against its sha512 integrity."""
    version, integrity, _ = NPM[name]
    blob = fetch(tarball_url(name, version))
    got = "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()
    if got != integrity:
        raise VendorError(f"{name}@{version}: the tarball's sha512 is not the pinned one")
    return tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz")


def _member(tar: tarfile.TarFile, path: str) -> bytes:
    f = tar.extractfile(path)
    if f is None:
        raise VendorError(f"{path} is not a file in the tarball")
    return f.read()


def imports(js: str) -> list[str]:
    """The module paths a bundle imports. VendorError for a bare name (it
    would not load in a browser without a build step)."""
    out = []
    for m in _IMPORT.finditer(js):
        spec = m.group(1) or m.group(2)
        if not spec.startswith("./") or "/" in spec[2:] or ".." in spec:
            raise VendorError(f"an import that is not a file next to it: {spec!r}")
        out.append(spec[2:])
    return out


def crawl(fetch: Fetch) -> dict[str, bytes]:
    """Every Carbon bundle the components need: each entry and every chunk
    it imports, transitively."""
    todo = [f"{c}.min.js" for c in COMPONENTS]
    got: dict[str, bytes] = {}
    while todo:
        name = todo.pop()
        if name in got:
            continue
        got[name] = fetch(CDN + name)
        todo += imports(got[name].decode("utf-8"))
    return {f"carbon/{k}": v for k, v in sorted(got.items())}


def _blocks(css: str) -> list[tuple[str, str]]:
    """The top-level rules of a stylesheet: (selector, body), nested blocks
    (@media, @font-face, ...) skipped whole."""
    out, i, n = [], 0, len(css)
    while i < n:
        j = css.find("{", i)
        if j < 0:
            break
        sel = css[i:j].strip()
        depth, k = 1, j + 1
        while k < n and depth:
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            k += 1
        out.append((sel.split("*/")[-1].strip(), css[j + 1:k - 1]))
        i = k
    return out


def themes_css(styles: str) -> bytes:
    keep = [f"{sel} {{{body}}}\n" for sel, body in _blocks(styles)
            if sel in THEME_SELECTORS and "--cds-" in body]
    if not any(s.startswith(".cds--g100") for s in keep) or \
            not any(s.startswith(".cds--g10 ") for s in keep):
        raise VendorError("the g10 or g100 theme is missing from @carbon/styles")
    head = (f"/* IBM Carbon theme tokens (g10, g100), from @carbon/styles "
            f"{NPM['@carbon/styles'][0]}. Apache-2.0: see LICENSE-carbon.txt. */\n")
    return (head + "".join(keep)).encode("utf-8")


def icons_js(tar: tarfile.TarFile) -> bytes:
    lines = [f"// IBM Carbon icons from @carbon/icons {NPM['@carbon/icons'][0]} (32 px).",
             "// Apache-2.0: see LICENSE-carbon.txt. Written by scripts/vendor_carbon.py.",
             "export const ICONS = {"]
    for name in ICONS:
        svg = _member(tar, f"package/svg/32/{name}.svg").decode("utf-8")
        inner = re.sub(r"^.*?<svg[^>]*>|</svg>\s*$", "", svg.strip(), flags=re.S)
        inner = re.sub(r"<title>.*?</title>", "", inner, flags=re.S).strip()
        lines.append(f"  {json.dumps(name)}: {json.dumps(inner)},")
    lines.append("};")
    return ("\n".join(lines) + "\n").encode("utf-8")


def build(fetch: Fetch = _get) -> dict[str, bytes]:
    """Every vendored file, by its path under vendor/."""
    out = crawl(fetch)
    tars = {name: npm_tarball(name, fetch) for name in NPM}
    for path, (pkg, member) in FILES.items():
        out[path] = _member(tars[pkg], member)
    out["carbon-themes.css"] = themes_css(
        _member(tars["@carbon/styles"], "package/css/styles.css").decode("utf-8"))
    out["icons.js"] = icons_js(tars["@carbon/icons"])
    return out


def readme(hashes: Mapping[str, str]) -> str:
    rows = [f"| `{p}` | `{h}` |" for p, h in sorted(hashes.items())]
    lines = [
        "# Vendored IBM Carbon",
        "",
        "Written by `scripts/vendor_carbon.py --update`. Do not edit these files by hand;",
        "`scripts/vendor_carbon.py --check` checks them against `manifest.json`.",
        "",
        "| Package | Version | License |",
        "| --- | --- | --- |",
        f"| Carbon Web Components (IBM CDN bundles) | {CARBON_WC} | Apache-2.0 |",
        *(f"| {n} | {v} | {lic} |" for n, (v, _, lic) in NPM.items()),
        "",
        "Carbon and its icons: Apache-2.0 (`LICENSE-carbon.txt`). IBM Plex: SIL Open Font",
        "License 1.1 (`LICENSE-plex.txt`).",
        "",
        "## Files and their sha256",
        "",
        "| File | sha256 |",
        "| --- | --- |",
        *rows,
        "",
    ]
    return "\n".join(lines)


def manifest(vendor: Path = VENDOR) -> dict[str, str]:
    return json.loads((vendor / MANIFEST).read_text(encoding="utf-8"))


def on_disk(vendor: Path = VENDOR) -> set[str]:
    return {p.relative_to(vendor).as_posix() for p in vendor.rglob("*")
            if p.is_file() and p.name not in (MANIFEST, README)}


def check(vendor: Path = VENDOR) -> list[str]:
    """What is wrong with vendor/: each missing, changed or extra file."""
    want = manifest(vendor)
    bad = []
    for p, h in sorted(want.items()):
        f = vendor / p
        if not f.is_file():
            bad.append(f"missing: {p}")
        elif sha256(f.read_bytes()) != h:
            bad.append(f"changed: {p}")
    bad += [f"not in the manifest: {p}" for p in sorted(on_disk(vendor) - set(want))]
    return bad


def write(files: Mapping[str, bytes], vendor: Path = VENDOR) -> dict[str, str]:
    for p in on_disk(vendor) - set(files):
        (vendor / p).unlink()
    for p, b in files.items():
        (vendor / p).parent.mkdir(parents=True, exist_ok=True)
        (vendor / p).write_bytes(b)
    return {p: sha256(b) for p, b in sorted(files.items())}


def main(argv: Optional[list[str]] = None, *, fetch: Fetch = _get,
         vendor: Path = VENDOR) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="the default")
    mode.add_argument("--fetch", action="store_true")
    mode.add_argument("--update", action="store_true")
    args = ap.parse_args(argv)
    if args.fetch or args.update:
        try:
            files = build(fetch)
        except (VendorError, OSError, tarfile.TarError, KeyError) as exc:
            print(f"vendor_carbon: {exc}", file=sys.stderr)
            return 2
        if args.fetch:
            want = manifest(vendor)
            got = {p: sha256(b) for p, b in files.items()}
            if got != want:
                diff = sorted(set(got.items()) ^ set(want.items()))
                print("vendor_carbon: the download is not the pinned set: "
                      + ", ".join(sorted({p for p, _ in diff})), file=sys.stderr)
                return 1
        vendor.mkdir(parents=True, exist_ok=True)
        hashes = write(files, vendor)
        (vendor / MANIFEST).write_text(json.dumps(hashes, indent=1) + "\n", encoding="utf-8")
        (vendor / README).write_text(readme(hashes), encoding="utf-8")
        total = sum(len(b) for b in files.values())
        print(f"vendor_carbon: {len(files)} files, {total / 1e6:.2f} MB")
        return 0
    bad = check(vendor)
    for b in bad:
        print(b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
