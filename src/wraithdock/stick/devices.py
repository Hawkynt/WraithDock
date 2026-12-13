"""Target devices and the safety layer (PRD-02 IMG-11..13, AC-5).

Lists whole disks from `lsblk --json`, explains every refusal, and checks the serial number again
right before anything is written, so a stick swapped after confirmation is never wiped.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any

COLUMNS = "NAME,PATH,SIZE,TYPE,RM,HOTPLUG,TRAN,MODEL,SERIAL,MOUNTPOINTS,FSTYPE,LABEL,PARTLABEL"


@dataclass(frozen=True)
class Device:
    path: str
    size: int
    model: str
    serial: str
    removable: bool
    refusals: tuple[str, ...]
    stick: str = ""  # the hostname of the WraithDock stick on it, if it is one (IMG-47)

    @property
    def label(self) -> str:
        return (
            f"{self.path}  {self.model or 'unknown model'}  {self.size / 1e9:.1f} GB  {self.serial}"
        )


def _tree(node: dict[str, Any]) -> list[dict[str, Any]]:
    return [node] + [d for c in node.get("children", []) for d in _tree(c)]


def parse(lsblk: str, allow_fixed: bool = False) -> list[Device]:
    out = []
    for disk in json.loads(lsblk)["blockdevices"]:
        if disk["type"] != "disk":
            continue
        tree = _tree(disk)
        mounts = [m for d in tree for m in (d.get("mountpoints") or []) if m]
        removable = bool(disk.get("rm") or disk.get("hotplug") or disk.get("tran") == "usb")
        refusals = []
        if "/" in mounts or "/boot" in mounts or "/efi" in mounts:
            refusals.append("the running system boots from it")
        elif mounts:
            refusals.append(f"mounted at {', '.join(sorted(mounts))}")
        if [m for m in mounts if m.startswith("[SWAP]")]:
            refusals.append("in use as swap")
        if any(d["type"].startswith("raid") or d["type"] == "lvm" for d in tree) or any(
            (d.get("fstype") or "") in ("linux_raid_member", "LVM2_member") for d in tree
        ):
            refusals.append("part of a RAID or LVM set")
        if not removable and not allow_fixed:
            refusals.append("not removable (use --allow-fixed to override)")
        root = next(
            (d for d in tree if d.get("partlabel") == "wraithdock"
             and d.get("fstype") == "crypto_LUKS"),
            None,
        )  # fmt: skip
        serial = disk.get("serial") or ""
        if not serial:
            refusals.append("reports no serial number, so a swap cannot be detected")
        out.append(
            Device(
                disk["path"],
                int(disk["size"]),
                (disk.get("model") or "").strip(),
                serial,
                removable,
                tuple(refusals),
                (root.get("label") or "?") if root else "",
            )
        )
    return out


def lsblk() -> str:
    argv = ["lsblk", "--json", "--bytes", "-o", COLUMNS]
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout


def find(path: str, allow_fixed: bool = False, listing: str | None = None) -> Device:
    for device in parse(listing if listing is not None else lsblk(), allow_fixed):
        if device.path == path:
            return device
    raise LookupError(f"{path} is not a whole disk")


def recheck(device: Device, allow_fixed: bool = False, listing: str | None = None) -> None:
    """Right before wiping: the same serial, and nothing refused (IMG-11, 12)."""
    now = find(device.path, allow_fixed, listing)
    if now.serial != device.serial:
        raise RuntimeError(f"{device.path} changed: serial {device.serial!r} is now {now.serial!r}")
    if now.refusals:
        raise RuntimeError(f"refusing {device.path}: {'; '.join(now.refusals)}")
