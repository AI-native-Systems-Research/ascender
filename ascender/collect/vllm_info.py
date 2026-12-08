"""Which vLLM version each server image runs, from the server's own log.

vLLM reports no build-info metric, and the pods often name their image by
digest only, so the image says nothing either. But vLLM writes its version
in its log when it starts:

    vLLM server version 0.9.9.dev100+g1a2b3c4d5, serving model ...
    vLLM API server version 0.10.1 (older)
    Initializing a V1 LLM engine (v0.9.9.dev100+g1a2b3c4d5) with config: ...

The daily tail rarely holds that line (it is near the top). So, for each
server container of the sampled pod (the same pods whose tail is read):

1. the tail holds the line: use it;
2. else the image digest was read before: use what was found then (the same
   digest is the same build, so it runs the same version);
3. else read the start of the log once (kube.head_argv) and look there;
4. else the image's own tag, when the image is an upstream vLLM image
   (`vllm/vllm-openai:v0.27.1`) and the tag is a release. A long-running
   pod's log start is gone (the node keeps only the newest part of a log),
   so for a pod started weeks ago this is often the only place left that
   names the version. Other images' tags are never read as a vLLM version:
   llm-d's `llm-d-cuda:v0.3.0` names llm-d's release, not vLLM's.

What was found is kept per image digest in the workspace's
`image-versions.json`, so the start of a log is read once per new image.
A container whose log start holds no version line (a sidecar, or a log the
node already rotated) is kept as "not found" for that pod and restart, and
read again only when a new pod or restart runs the image.

The version gives the code: `+g<sha>` is the commit vLLM was built from
(setuptools-scm), and a release version `0.11.0` is the tag `v0.11.0`.
Nothing is guessed: a version with neither gives no commit.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from detectors.core import files

CACHE_FILE = "image-versions.json"
SCHEMA = "image-versions/1"
#: Components whose pods are not vLLM servers.
NOT_SERVERS = ("epp", "epp-spare", "other")
#: The version lines vLLM writes when it starts, newest wording first.
VERSION_LINES = (
    re.compile(r"vLLM (?:API )?server version ([0-9][^\s,]*)"),
    re.compile(r"LLM engine \(v([0-9][^\s)]*)\)"),
    re.compile(r"Launching vLLM \(v([0-9][^\s)]*)\)"),
)
_SCM_COMMIT = re.compile(r"\+g([0-9a-f]{7,40})(?:\b|\.)")
_RELEASE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:(?:rc|a|b)[0-9]+)?(?:\.post[0-9]+)?$")
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z$")
MAX_LINE = 400

HOW_TAIL = "log tail"
HOW_START = "log start"
HOW_REMEMBERED = "remembered"
HOW_TAG = "image tag"

#: An upstream vLLM image: the last part of its name is `vllm` or starts
#: `vllm-` (vllm/vllm-openai, vllm/vllm-openai-rocm, vllm/vllm-tpu).
_VLLM_IMAGE = re.compile(r"^vllm(?:-[a-z0-9]+)*$")
#: A release tag of such an image: `v0.27.1` or `0.27.1` (rc and post too).
_RELEASE_TAG = re.compile(r"^v?([0-9]+\.[0-9]+\.[0-9]+(?:(?:rc|a|b)[0-9]+)?(?:\.post[0-9]+)?)$")


def find(text: str) -> Optional[dict[str, Any]]:
    """The first version line in `text`: {version, line, line_at}, or None."""
    for raw in str(text or "").splitlines():
        for pat in VERSION_LINES:
            m = pat.search(raw)
            if not m:
                continue
            version = m.group(1).rstrip(".,;:")
            first = raw.split(" ", 1)[0]
            at = first if _TIMESTAMP.match(first) else None
            line = raw.strip()
            return {"version": version, "line": line[:MAX_LINE], "line_at": at}
    return None


def from_tag(image: Optional[str]) -> Optional[dict[str, Any]]:
    """The vLLM release an image's tag names: {version, line, line_at}, or
    None. Only an upstream vLLM image (see _VLLM_IMAGE) with a release tag;
    a tag like `latest` or `nightly` names no version, and any other
    image's tag is its own project's version, not vLLM's."""
    name = str(image or "").strip().split("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    if ":" not in last:
        return None
    repo, tag = last.rsplit(":", 1)
    if not _VLLM_IMAGE.match(repo):
        return None
    m = _RELEASE_TAG.match(tag)
    if not m:
        return None
    return {"version": m.group(1), "line": f"image {name}"[:MAX_LINE], "line_at": None}


def spec_image(pod: Mapping[str, Any], container: str) -> Optional[str]:
    """The image name the pod spec gives a container (it holds the tag; the
    status's imageID often holds only the digest)."""
    for c in (pod.get("spec") or {}).get("containers") or []:
        if c.get("name") == container and c.get("image"):
            return str(c["image"])
    return None


def ref(version: Optional[str]) -> dict[str, Optional[str]]:
    """{commit, tag}: the vLLM code a version names. `commit` is the short
    sha after `+g`; `tag` is `v<version>` for a release. Neither: both None."""
    v = str(version or "").strip()
    m = _SCM_COMMIT.search(v)
    if m:
        return {"commit": m.group(1), "tag": None}
    public = v.split("+", 1)[0]
    if _RELEASE.match(public):
        return {"commit": None, "tag": f"v{public}"}
    return {"commit": None, "tag": None}


def pod_run(pod: Mapping[str, Any], container: str) -> str:
    """One run of a container: the pod's uid and the container's restarts."""
    uid = str((pod.get("metadata") or {}).get("uid") or (pod.get("metadata") or {}).get("name"))
    for s in (pod.get("status") or {}).get("containerStatuses") or []:
        if s.get("name") == container:
            return f"{uid}:{s.get('restartCount', 0)}"
    return f"{uid}:?"


def image_id(pod: Mapping[str, Any], container: str) -> Optional[str]:
    for s in (pod.get("status") or {}).get("containerStatuses") or []:
        if s.get("name") == container and s.get("imageID"):
            return str(s["imageID"])
    return None


def digest(image: Optional[str]) -> Optional[str]:
    """`sha256:...` from an image ID or name, or None."""
    m = re.search(r"sha256:[0-9a-f]{64}", str(image or ""))
    return m.group(0) if m else None


# --------------------------------------------------------------------------- #
# The workspace's image-versions.json
# --------------------------------------------------------------------------- #


def empty() -> dict[str, Any]:
    return {"schema": SCHEMA, "images": {}, "not_found": {}}


def load(workspace: Optional[Path]) -> dict[str, Any]:
    if workspace is None:
        return empty()
    p = Path(workspace) / CACHE_FILE
    if not p.is_file():
        return empty()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return empty()
    if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA:
        return empty()
    out = empty()
    out["images"] = dict(doc.get("images") or {})
    out["not_found"] = dict(doc.get("not_found") or {})
    return out


def save(workspace: Path, doc: Mapping[str, Any]) -> None:
    files.atomic_write_json(Path(workspace) / CACHE_FILE, dict(doc), sort_keys=True)


def known(doc: Mapping[str, Any], image: Optional[str]) -> Optional[dict[str, Any]]:
    """What was found for this image (by digest), or None."""
    d = digest(image)
    return dict(doc["images"][d]) if d and d in (doc.get("images") or {}) else None


def tried(doc: Mapping[str, Any], image: Optional[str], run: str) -> bool:
    d = digest(image)
    return bool(d) and run in ((doc.get("not_found") or {}).get(d) or {}).get("runs", [])


def remember(doc: dict[str, Any], image: str, *, found: Mapping[str, Any], how: str,
             pod: str, container: str, read_on: str) -> dict[str, Any]:
    d = digest(image)
    entry = {"version": found["version"], **ref(found["version"]), "line": found["line"],
             "line_at": found.get("line_at"), "from": how, "pod": pod,
             "container": container, "read_on": read_on, "image_id": image}
    if d:
        doc["images"][d] = entry
        doc["not_found"].pop(d, None)
    return entry


def remember_none(doc: dict[str, Any], image: str, *, run: str, why: str,
                  read_on: str) -> None:
    d = digest(image)
    if not d:
        return
    nf = doc["not_found"].setdefault(d, {"runs": []})
    if run not in nf["runs"]:
        nf["runs"] = sorted(set(nf["runs"]) | {run})
    nf.update(why=why, last=read_on)
