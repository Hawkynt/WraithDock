"""Node state under /var/lib/wraithdock (PRD-03 NODE-01, 03; PRD-02 IMG-21).

`State(root)` points at a directory tree, so tests run against a temporary one and the stick
builder against the new root. Nothing here talks to the network.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class State:
    root: Path = Path("/")

    @property
    def base(self) -> Path:
        return self.root / "var/lib/wraithdock"

    def path(self, *parts: str) -> Path:
        return self.base.joinpath(*parts)

    def node(self) -> dict[str, object]:
        return dict(json.loads(self.path("node.json").read_text()))

    def ensure_identity(self, hostname: str) -> dict[str, object]:
        """Idempotent: an existing identity is never replaced (NODE-02)."""
        # sshd opens AuthorizedPrincipalsFile and AuthorizedKeysFile with the logging-in user's
        # uid, so the base and principals/ are searchable (not listable) by everybody
        self.base.mkdir(parents=True, exist_ok=True, mode=0o711)
        self.base.chmod(0o711)
        for sub, mode in (("ca", 0o700), ("bindings", 0o700), ("principals", 0o711)):
            self.path(sub).mkdir(exist_ok=True, mode=mode)
            self.path(sub).chmod(mode)
        if not self.path("node.json").exists():
            created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            node = {"schema": 1, "id": str(uuid.uuid4()), "hostname": hostname, "created": created}
            write(self.path("node.json"), json.dumps(node) + "\n")
        for key, comment in (("user_ca", "user CA"), ("signing_key", "signing")):
            if not self.path("ca", key).exists():
                subprocess.run(
                    [
                        "ssh-keygen",
                        "-q",
                        "-t",
                        "ed25519",
                        "-N",
                        "",
                        "-C",
                        f"wraithdock {comment} {hostname}",
                        "-f",
                        str(self.path("ca", key)),
                    ],
                    check=True,
                )
        if not self.path("krl").exists():
            subprocess.run(["ssh-keygen", "-q", "-k", "-f", str(self.path("krl"))], check=True)
        if not self.path("renew_keys").exists():
            write(self.path("renew_keys"), "", 0o644)
        return self.node()

    def boot_identity(self, current_serial: str) -> str:
        """'' when the stick is where it was created; else why it is not (IMG-21).

        A stick created as an image file has no serial yet: its first boot adopts the serial.
        """
        record_path = self.path("boot-device")
        record = json.loads(record_path.read_text()) if record_path.exists() else {}
        recorded = record.get("serial", "")
        if not recorded:
            write(record_path, json.dumps(record | {"schema": 1, "serial": current_serial}) + "\n")
            return ""
        if recorded != current_serial:
            return (
                f"moved or cloned: created on serial {recorded}, booted from {current_serial}; "
                "re-initialize identity or confirm the move"
            )
        return ""

    def confirm_move(self, current_serial: str) -> None:
        """IMG-21 "confirm move": the same stick, a new device serial (e.g. a new enclosure)."""
        record_path = self.path("boot-device")
        record = json.loads(record_path.read_text()) if record_path.exists() else {}
        write(record_path, json.dumps(record | {"schema": 1, "serial": current_serial}) + "\n")

    def reinitialize(self, current_serial: str) -> dict[str, object]:
        """IMG-21 "re-initialize identity": a clone becomes a node of its own. New UUID, CA,
        signing key and SSH host keys; every binding, principal and renewal key is dropped, so
        no client of the original trusts the copy or is trusted by it."""
        hostname = str(self.node()["hostname"]) if self.path("node.json").exists() else ""
        for name in ("node.json", "krl", "renew_keys", "boot-device"):
            self.path(name).unlink(missing_ok=True)
        for sub in ("ca", "bindings", "principals"):
            for item in self.path(sub).glob("*") if self.path(sub).exists() else ():
                if item.is_file():
                    item.unlink()
        ssh = self.root / "etc/ssh"
        for key in ssh.glob("ssh_host_*key*") if ssh.exists() else ():
            key.unlink()
        subprocess.run(["ssh-keygen", "-A", "-f", str(self.root)], check=True)
        node = self.ensure_identity(hostname)
        self.confirm_move(current_serial)
        return node


def write(path: Path, text: str, mode: int = 0o600) -> None:
    """Atomic replace; returns without touching the file when nothing changed (NODE-07)."""
    if path.exists() and path.read_text() == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(text)
    partial.chmod(mode)
    partial.replace(path)


def boot_id(root: Path = Path("/")) -> str:
    """The kernel's boot ID and the start of PID 1: a node in a container restarts without a new
    kernel boot, and its sessions end all the same (NODE-03)."""
    kernel = (root / "proc/sys/kernel/random/boot_id").read_text().strip()
    try:
        stat = (root / "proc/1/stat").read_text()
        started = stat[stat.rindex(")") + 2 :].split()[19]  # field 22, starttime
    except (OSError, ValueError, IndexError):
        return kernel
    return f"{kernel}.{started}"


def generation(runtime: Path) -> dict[str, object]:
    """Boot ID plus the instance ID of every display (NODE-03)."""
    displays = {
        p.name[len("wd-display-") : -3]: p.read_text().strip()
        for p in sorted(runtime.glob("wd-display-*.id"))
    }
    return {"boot": boot_id(), "displays": displays}


def root_disk_serial() -> str:
    """Serial of the disk holding /, through lsblk's parent chain."""
    source = (
        subprocess.run(
            ["findmnt", "-no", "SOURCE", "/"], capture_output=True, text=True, check=False
        )
        .stdout.split("[")[0]
        .strip()
    )
    tree = subprocess.run(
        ["lsblk", "-sJno", "NAME,TYPE,SERIAL", source], capture_output=True, text=True, check=False
    ).stdout
    disks: list[tuple[str, str]] = []

    def walk(nodes: list[dict[str, object]]) -> None:
        for n in nodes:
            if n.get("type") == "disk":
                disks.append((str(n.get("name", "")), str(n.get("serial") or "")))
            walk(n.get("children", []))  # type: ignore[arg-type]

    if tree:
        walk(json.loads(tree).get("blockdevices", []))
    for name, serial in disks:
        if serial:
            return serial
        # USB mass storage: lsblk may show no SERIAL where udev knows the device's own one
        props = subprocess.run(
            ["udevadm", "info", "--query=property", f"--name=/dev/{name}"],
            capture_output=True, text=True, check=False,
        ).stdout  # fmt: skip
        for line in props.splitlines():
            if line.startswith("ID_SERIAL_SHORT=") and line[16:]:
                return line[16:]
    return ""


def uid() -> int:
    return os.geteuid()
