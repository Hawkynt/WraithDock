"""Secret scan of release packages and of a stick's unencrypted ESP (PRD-02 IMG-22, PRD-09 AC-5).

Gitleaks runs beside this in the release build for the generic token patterns; these are the
checks specific to what a node carries: OpenSSH and PEM private keys, crypt(3) password hashes, a
filled-in machine-id, SSH host key files and the vendor tokens a developer's machine holds. A stick
keeps all of these only inside LUKS, so finding one outside it is a defect.

Sourcing: rung 3 for the formats (OpenSSH PROTOCOL.key, crypt(5), machine-id(5)); the token
prefixes are the vendors' documented ones.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

LIMIT = 256 * 2**20  # larger files are firmware and images; their names are still checked
RULES = {
    "private-key": re.compile(
        rb"-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----"
    ),
    "crypt-hash": re.compile(
        rb"\$(?:1|2[abxy]|5|6|7|y|gy)\$[./0-9A-Za-z$,=]{8,}\$[./0-9A-Za-z]{20,}"
    ),
    "github-token": re.compile(rb"\b(?:gh[pousr]_[0-9A-Za-z]{36}|github_pat_[0-9A-Za-z_]{40,})"),
    "anthropic-key": re.compile(rb"\bsk-ant-[0-9A-Za-z_-]{20,}"),
    "openai-key": re.compile(rb"\bsk-(?:proj-)?[0-9A-Za-z_-]{32,}"),
    "aws-key": re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
}
MACHINE_ID = re.compile(rb"^[0-9a-f]{32}\s*$")
HOST_KEY = re.compile(r"^ssh_host_[a-z0-9]+_key$")


@dataclass(frozen=True)
class Finding:
    path: str
    rule: str


def files(paths: Iterable[Path]) -> Iterator[Path]:
    for path in paths:
        if path.is_dir():
            yield from (p for p in sorted(path.rglob("*")) if p.is_file() and not p.is_symlink())
        elif path.is_file():
            yield path


def scan(paths: Iterable[Path]) -> list[Finding]:
    out = []
    for path in files(paths):
        if HOST_KEY.match(path.name):
            out.append(Finding(str(path), "host-key-file"))
        if path.stat().st_size > LIMIT:
            continue
        data = path.read_bytes()
        if path.name == "machine-id" and MACHINE_ID.match(data):
            out.append(Finding(str(path), "machine-id"))
        out += [Finding(str(path), rule) for rule, rx in RULES.items() if rx.search(data)]
    return out
