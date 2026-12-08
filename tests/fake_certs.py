"""Made-up certificates for the CA tests, made fresh by openssl when a test
first asks for one. None is stored in the repo: a stored certificate, even a
fake one, trips the secret scanners that run before a commit.

Two self-signed certificates, with names under example.test: a CA, and one
that is not a CA. Their keys stay in a temp folder that is removed at once.
A test that asks for one is skipped when openssl is not on this machine.
"""
from __future__ import annotations

import functools
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

CA_SUBJECT = "O=Example Test, CN=fake-ingress-ca.example.test"
LEAF_SUBJECT = "CN=fake-leaf.example.test"

_CONFIG = """\
[req]
distinguished_name = dn
prompt = no
x509_extensions = ext
[dn]
{dn}
[ext]
basicConstraints = critical,CA:{ca}
subjectKeyIdentifier = hash
"""


def _make(dn: str, is_ca: bool) -> str:
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is not on this machine; it makes the test certificates")
    with tempfile.TemporaryDirectory() as d:
        conf = Path(d) / "req.cnf"
        conf.write_text(_CONFIG.format(dn=dn, ca="TRUE" if is_ca else "FALSE"))
        cert = Path(d) / "cert.pem"
        # A fixed argv, no shell, a timeout; started and waited for here.
        subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", str(Path(d) / "key.pem"), "-out", str(cert),
                        "-days", "2", "-config", str(conf)],
                       check=True, capture_output=True, timeout=60)
        return cert.read_text()


@functools.lru_cache(maxsize=None)
def ca_pem() -> str:
    return _make("O = Example Test\nCN = fake-ingress-ca.example.test", True)


@functools.lru_cache(maxsize=None)
def leaf_pem() -> str:
    return _make("CN = fake-leaf.example.test", False)
