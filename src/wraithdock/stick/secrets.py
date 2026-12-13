"""Secrets for one creation (PRD-02 IMG-14, 25; PRD-04 TRUST-09).

Secrets come only from the wizard's fields, a TTY prompt or a file descriptor: never from argv,
the environment, logs or profiles. They live in mutable buffers that are wiped after use, and
they reach child processes only through stdin.
"""

from __future__ import annotations

import getpass
import math
import os
import pwd
import secrets
from dataclasses import dataclass, field
from importlib.resources import files

MIN_LENGTH = 12
MIN_WORDS = 5


class Secret:
    """A wipeable secret. `str()` and `repr()` never show it."""

    def __init__(self, value: bytes | bytearray | str) -> None:
        self._buf = bytearray(value.encode() if isinstance(value, str) else value)

    def reveal(self) -> bytes:
        return bytes(self._buf)

    def wipe(self) -> None:
        for i in range(len(self._buf)):
            self._buf[i] = 0
        self._buf = bytearray()

    def __len__(self) -> int:
        return len(self._buf)

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__


@dataclass
class Secrets:
    """Everything secret for one stick, keyed by purpose. Never serialised."""

    passphrase: Secret | None = None
    passwords: dict[str, Secret] = field(default_factory=dict)  # user -> password; "root" too
    wifi: dict[str, Secret] = field(default_factory=dict)  # network name -> key
    new_passphrase: Secret | None = None  # changing a node's or stick's disk (IMG-46)

    def wipe(self) -> None:
        held = [self.passphrase, self.new_passphrase, *self.passwords.values(), *self.wifi.values()]
        for s in held:
            if s is not None:
                s.wipe()


def words() -> list[str]:
    text = (files("wraithdock.stick") / "eff_large_wordlist.txt").read_text(encoding="utf-8")
    return text.split()


def diceware(count: int = 6) -> Secret:
    pool = words()
    return Secret(" ".join(secrets.choice(pool) for _ in range(count)))


def strength(secret: Secret) -> tuple[bool, str]:
    """Accepts >= 12 characters, or >= 5 words of the diceware list (IMG-25)."""
    text = secret.reveal().decode(errors="replace")
    tokens = text.split()
    if len(tokens) >= MIN_WORDS and set(tokens) <= set(words()):
        return True, f"diceware, about {len(tokens) * math.log2(7776):.0f} bits"
    if len(text) < MIN_LENGTH:
        return False, f"too short: at least {MIN_LENGTH} characters or {MIN_WORDS} diceware words"
    classes = sum(any(f(c) for c in text) for f in (str.islower, str.isupper, str.isdigit))
    classes += any(not c.isalnum() for c in text)
    if len(set(text)) < 6:
        return False, "too repetitive"
    return True, f"{len(text)} characters from {classes} character classes"


def from_fd(fd: int) -> Secret:
    """Reads one secret, without its trailing newline, from an inherited file descriptor."""
    chunks = bytearray()
    while chunk := os.read(fd, 4096):
        chunks += chunk
    os.close(fd)
    while chunks.endswith((b"\n", b"\r")):
        del chunks[-1]
    secret = Secret(chunks)
    chunks[:] = bytes(len(chunks))
    return secret


def prompt(what: str, check: bool = True) -> Secret:
    """Asks twice on the TTY; with `check`, until it is not empty, warning when it is weak."""
    while True:
        first = Secret(getpass.getpass(f"{what}: "))
        if check and not len(first):
            print("  rejected: it cannot be empty")
            continue
        if check and not (verdict := strength(first))[0]:
            print(f"  weak: {verdict[1]}; it is your choice")
        if Secret(getpass.getpass(f"{what} (again): ")).reveal() == first.reveal():
            return first
        print("  the two entries differ")


def _field(data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + data


def stream(s: Secrets) -> bytes:
    """Every secret of `s` as one byte stream for `from_stream`: records of kind, name and value,
    each length-prefixed, so a value may hold any byte. pkexec passes on only descriptors 0-2,
    so the wizard writes this to the root process's stdin."""
    records = [(b"passphrase", b"", s.passphrase)] if s.passphrase is not None else []
    if s.new_passphrase is not None:
        records.append((b"new-passphrase", b"", s.new_passphrase))
    records += [(b"password", u.encode(), p) for u, p in s.passwords.items()]
    records += [(b"wifi", n.encode(), k) for n, k in s.wifi.items()]
    return b"".join(_field(k) + _field(n) + _field(v.reveal()) for k, n, v in records)


def from_stream(fd: int) -> Secrets:
    """Reads what `stream` wrote, to the end of `fd`, and wipes the buffer it read into."""
    data = bytearray()
    while chunk := os.read(fd, 4096):
        data += chunk
    os.close(fd)
    return _parse(data)


def from_stream_bytes(raw: bytes) -> Secrets:
    """What `stream` wrote, already read (the tail of a node's change request, IMG-46)."""
    return _parse(bytearray(raw))


def _parse(data: bytearray) -> Secrets:
    out, at = Secrets(), 0
    try:
        while at < len(data):
            parts = []
            for _ in range(3):
                size = int.from_bytes(data[at : at + 4], "big")
                if at + 4 + size > len(data):
                    raise ValueError("truncated secrets stream")
                parts.append(data[at + 4 : at + 4 + size])
                at += 4 + size
            kind, name, value = bytes(parts[0]), bytes(parts[1]).decode(), Secret(parts[2])
            if kind == b"passphrase":
                out.passphrase = value
            elif kind == b"new-passphrase":
                out.new_passphrase = value
            elif kind == b"password":
                out.passwords[name] = value
            elif kind == b"wifi":
                out.wifi[name] = value
            else:
                raise ValueError(f"unknown secret kind {kind!r}")
            parts[2][:] = bytes(len(parts[2]))
    finally:
        data[:] = bytes(len(data))
    return out


def invoker() -> str:
    """The user who asked for root: sudo names them, pkexec gives their uid; "" when neither."""
    if (user := os.environ.get("SUDO_USER", "")) and user != "root":
        return user
    uid = os.environ.get("PKEXEC_UID", "")
    if uid.isdigit() and uid != "0":
        try:
            return pwd.getpwuid(int(uid)).pw_name
        except KeyError:
            return ""
    return ""
