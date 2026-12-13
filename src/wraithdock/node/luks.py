"""One keyslot per manager on the stick's LUKS2 root (PRD-04 TRUST-23, PRD-02 IMG-32).

A running node cannot add a keyslot on its own: LUKS2 keeps the volume key in the kernel keyring.
So the manager that types the passphrase remotely once hands it on, the node adds a slot for a
random key of that manager's own and returns the key; from then on the manager unlocks with its
key, and revoking the manager wipes the slot. cryptsetup does all of it; the secrets travel
through pipes, never argv or the environment.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

SLOTS = 32  # LUKS2's keyslot count
# The key is random (384 bits): stretching it buys nothing and would cost every unlock seconds.
PBKDF = ("--pbkdf", "pbkdf2", "--pbkdf-force-iterations", "1000")


def root_device(root: Path = Path("/")) -> str:
    """The partition under the dm-crypt mapping that holds `root`."""
    source = subprocess.run(
        ["findmnt", "-no", "SOURCE", "--target", str(root)],
        capture_output=True, text=True, check=True,
    ).stdout.split("[")[0].strip()  # fmt: skip  # btrfs adds the subvolume: /dev/mapper/x[/@]
    status = subprocess.run(
        ["cryptsetup", "status", Path(source).name], capture_output=True, text=True, check=False
    ).stdout
    for line in status.splitlines():
        key, _, value = line.strip().partition(":")
        if key == "device" and value.strip():
            return value.strip()
    raise LookupError(f"{root} is not on a LUKS device")


def used(device: str) -> set[int]:
    dump = subprocess.run(
        ["cryptsetup", "luksDump", "--dump-json-metadata", device],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return {int(k) for k in json.loads(dump).get("keyslots", {})}


def _feed(*secrets: bytes) -> list[int]:
    """Read ends of pipes already holding each secret (small enough for the pipe buffer)."""
    fds = []
    for secret in secrets:
        r, w = os.pipe()
        os.write(w, secret)
        os.close(w)
        fds.append(r)
    return fds


def add(device: str, passphrase: bytes, key: bytes) -> int:
    """A new slot for `key`, authorised by an existing passphrase; returns the slot number."""
    free = sorted(set(range(SLOTS)) - used(device))
    if not free:
        raise LookupError("no free LUKS keyslot")
    have, new = _feed(passphrase, key)
    try:
        done = subprocess.run(
            ["cryptsetup", "luksAddKey", "--batch-mode", f"--key-file=/dev/fd/{have}",
             f"--new-keyfile=/dev/fd/{new}", f"--key-slot={free[0]}", *PBKDF, device],
            pass_fds=(have, new), capture_output=True, text=True, check=False,
        )  # fmt: skip
    finally:
        os.close(have)
        os.close(new)
    if done.returncode != 0:
        raise PermissionError("the passphrase was not accepted")
    return free[0]


def kill(device: str, slot: int) -> None:
    """Wipes one manager's slot; never the last one, so the stick cannot be locked out."""
    if used(device) == {slot}:
        raise PermissionError("refusing to wipe the last keyslot")
    subprocess.run(
        ["cryptsetup", "luksKillSlot", "--batch-mode", device, str(slot)],
        capture_output=True, check=True,
    )  # fmt: skip


def change(device: str, old: bytes, new: bytes) -> None:
    """The slot that `old` opens takes `new` instead (IMG-46); both through pipes."""
    have, wanted = _feed(old, new)
    try:
        done = subprocess.run(
            ["cryptsetup", "luksChangeKey", "--batch-mode", f"--key-file=/dev/fd/{have}",
             device, f"/dev/fd/{wanted}"],
            pass_fds=(have, wanted), capture_output=True, text=True, check=False,
        )  # fmt: skip
    finally:
        os.close(have)
        os.close(wanted)
    if done.returncode != 0:
        raise PermissionError("the current disk passphrase was not accepted")


def framed(data: bytes) -> list[bytes]:
    """Length-prefixed values, as `reconfigure.feeds` writes the old and new passphrase."""
    out, at = [], 0
    while at + 4 <= len(data):
        size = int.from_bytes(data[at : at + 4], "big")
        out.append(data[at + 4 : at + 4 + size])
        at += 4 + size
    return out
