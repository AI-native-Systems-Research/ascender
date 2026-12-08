"""No test reaches the network through git.

Ascender fetches a missing commit from a clone's `origin`, and clones a repo
repos.yaml gives a url for (ascender.checkouts). Some made-up clones in these
tests name a GitHub origin, so a fetch could leave the machine. git reads
GIT_ALLOW_PROTOCOL and refuses every other transport: with `file` only, a
test may fetch from a local repo (a path or file://) and nothing else.
Set when this file is loaded, before any test or fixture runs.
"""
import os

os.environ["GIT_ALLOW_PROTOCOL"] = "file"
