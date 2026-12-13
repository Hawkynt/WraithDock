"""An existing stick changed on the builder (IMG-47): opened, chrooted, closed."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from wraithdock.node import configure
from wraithdock.stick import build, change, model, reconfigure, secrets
from wraithdock.stick.build import CHROOT, MNT

BASE = model.StickConfig("wd-forge", (model.User("dev", ("wheel",)),), wifi=("home",))
FSTAB = (
    "UUID=abc / btrfs noatime,compress=zstd:3,subvol=@ 0 0\n"
    "UUID=abc /home btrfs noatime,compress=zstd:3,subvol=@home 0 0\n"
    "UUID=abc /var/log btrfs noatime,compress=zstd:3,subvol=@log 0 0\n"
    "UUID=E2BC-0893 /boot vfat noatime,umask=0077 0 2\n"
    "tmpfs /tmp tmpfs size=50%,mode=1777,nosuid,nodev 0 0\n"
)


def test_the_partitions_are_those_the_creation_made() -> None:
    assert change.partitions("/dev/sdb") == ("/dev/sdb1", "/dev/sdb2")
    assert change.partitions("/dev/nvme1n1") == ("/dev/nvme1n1p1", "/dev/nvme1n1p2")


def test_the_subvolumes_mount_as_the_stick_s_own_fstab_says() -> None:
    steps = change.subvolume_mounts(FSTAB, "/dev/mapper/wd-change-1")
    assert [s.argv for s in steps] == [
        ("mount", "--mkdir", "-o", "noatime,compress=zstd:3,subvol=@home",
         "/dev/mapper/wd-change-1", f"{MNT}/home"),
        ("mount", "--mkdir", "-o", "noatime,compress=zstd:3,subvol=@log",
         "/dev/mapper/wd-change-1", f"{MNT}/var/log"),
    ]  # fmt: skip


def test_a_stick_runs_the_node_plan_in_its_chroot_and_counts_what_runs(tmp_path: Path) -> None:
    ran: dict[str, Any] = {}

    def run(steps: list[build.Step], feed: object, log: object, root: str,
            values: dict[str, str]) -> None:  # fmt: skip
        ran.update(steps=steps, root=root)

    (tmp_path / "etc").mkdir()
    (tmp_path / "etc/fstab").write_text(FSTAB)
    new = replace(BASE, wifi=("home", "lab"), timezone="Europe/Vienna")
    held = secrets.Secrets(secrets.Secret("x"), wifi={"lab": secrets.Secret("k")})
    lines: list[str] = []
    request = configure.request(BASE, new, held)
    assert configure.apply(request, tmp_path, run, log=lines.append,
                           shape=reconfigure.for_stick) == 0  # fmt: skip
    assert lines[0] == f"plan: {len(ran['steps'])} steps"
    assert all(s.argv[: len(CHROOT)] == CHROOT for s in ran["steps"] if s.argv and not s.outside)
    assert not any(s.running for s in ran["steps"])  # nmcli reload stays for the next boot


def test_change_opens_the_stick_and_hands_the_request_to_the_node_s_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    @contextmanager
    def opened(device: str, passphrase: secrets.Secret, log: object) -> Iterator[str]:
        seen["opened"] = (device, passphrase.reveal())
        yield "/dev/sdb2"
        seen["closed"] = True

    def apply(request: bytes, root: Path, device: Any, log: object, shape: object) -> int:
        seen["apply"] = (root, shape, device())
        return 0

    monkeypatch.setattr(change, "opened", opened)
    monkeypatch.setattr(configure, "apply", apply)
    held = secrets.Secrets(secrets.Secret("opens it"))
    request = configure.request(BASE, replace(BASE, timezone="Europe/Vienna"), held)
    assert change.change("/dev/sdb", request, lambda _: None) == 0
    assert seen["opened"] == ("/dev/sdb", b"opens it") and seen["closed"]
    assert seen["apply"] == (Path(MNT), reconfigure.for_stick, "/dev/sdb2")
    lines: list[str] = []
    bare = configure.request(BASE, BASE, secrets.Secrets())
    assert change.change("/dev/sdb", bare, lines.append) == 2
    assert lines == ["refused: passphrase: the stick's passphrase is needed to open it"]
    sent = configure.request(BASE, BASE, held, "sent", {"a-1-1-any.pkg.tar.zst": b""})
    lines.clear()
    assert change.change("/dev/sdb", sent, lines.append) == 2  # a stick builds here (#208)
    assert lines and lines[0].startswith("refused: sources:")


def test_a_stick_made_before_profiles_is_read_back(tmp_path: Path) -> None:
    (tmp_path / "var/lib/wraithdock").mkdir(parents=True)
    (tmp_path / "var/lib/wraithdock/node.json").write_text(
        '{"hostname": "wd-forge", "user": "dev"}'
    )
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc/shadow").write_text("root:!:1::::::\ndev::1::::::\n")
    read = change.read(tmp_path)
    assert read.hostname == "wd-forge" and read.developer.passwordless and read.root == "locked"
    kept = tmp_path / reconfigure.PROFILE
    kept.parent.mkdir(parents=True)
    model.save(BASE, kept)
    assert change.read(tmp_path) == BASE
