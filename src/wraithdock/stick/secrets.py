"""Secrets for one creation (PRD-02 IMG-14, 25; PRD-04 TRUST-09).

Secrets come only from the wizard's fields, a TTY prompt or a file descriptor: never from argv,
the environment, logs or profiles. They live in mutable buffers that are wiped after use, and
they reach child processes only through stdin.
"""

from __future__ import annotations

import getpass
import math
import os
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

    def wipe(self) -> None:
        for s in [self.passphrase, *self.passwords.values(), *self.wifi.values()]:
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
    """Asks twice on the TTY; with `check`, until the strength rule holds."""
    while True:
        first = Secret(getpass.getpass(f"{what}: "))
        if check and not (verdict := strength(first))[0]:
            print(f"  rejected: {verdict[1]}")
            continue
        if Secret(getpass.getpass(f"{what} (again): ")).reveal() == first.reveal():
            return first
        print("  the two entries differ")
