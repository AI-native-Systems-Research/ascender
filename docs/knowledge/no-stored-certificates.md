---
title: Never commit a PEM certificate or key, even a fake one for a test
type: gotcha
layer: project
state: approved
tags: [repo:AI-native-Systems-Research/ascender, testing, certificates, secrets]
source: corrections.jsonl (no-stored-certs) and tests/fake_certs.py
---

A stored certificate, even a made-up one, trips the secret scanner that runs
before a commit, and the commit is blocked.

Tests that need a certificate get one from `tests/fake_certs.py`. It makes
fresh self-signed certificates with `openssl` when a test first asks, keeps
the keys in a temp folder, and skips the test when `openssl` is missing.
