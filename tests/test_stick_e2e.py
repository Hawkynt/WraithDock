"""A wizard-created stick, booted (PRD-02 AC-1..4, 6, 11..13; checklist 2.12, 2.13).

One image is built from a core-only test profile and booted twice in QEMU with OVMF: the passphrase
goes in at a prompt that names the stick, a file survives the reboot, the sentinel disk beside it
is untouched, the node identity stays put across different virtual hardware, and the tuning
resolves against the RAM of each boot.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator

import pytest

from harness.qemu import Builder, Machine
from wraithdock.stick import model

pytestmark = pytest.mark.end_to_end

CONFIG = model.StickConfig(hostname="wd-e2e", users=(model.User("dev"),), workloads=("core",))


@pytest.fixture(scope="module")
def stick(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Builder]:
    work = tmp_path_factory.mktemp("stick")
    (work / "sentinel.img").write_bytes(bytes(range(256)) * 4096)
    with Builder(work) as builder:
        builder.create(model.dumps(CONFIG))
        yield builder


def sentinel(builder: Builder) -> str:
    return hashlib.sha256((builder.work / "sentinel.img").read_bytes()).hexdigest()


def test_boots_unlocks_persists_and_leaves_other_disks_alone(stick: Builder) -> None:
    before = sentinel(stick)
    first = Machine(stick, "stick.img", ram_mib=2048, serial="STICK1")
    try:
        first.unlock_and_login("wd-e2e")
        assert first.run("hostname") == "wd-e2e"
        node = first.sudo("cat /var/lib/wraithdock/node.json")
        assert '"hostname": "wd-e2e"' in node
        assert "Permission denied" in first.run("cat /var/lib/wraithdock/node.json 2>&1")
        # The node really is one: software, CA, sshd drop-in, accounts, manifest. A build step
        # that silently did nothing once produced a stick with none of these.
        assert "WraithDock node wd-e2e" in first.run("wraithdock-node status")
        assert first.sudo("stat -c %a /var/lib/wraithdock") == "700"
        assert first.sudo("test -s /var/lib/wraithdock/ca/user_ca && echo ca") == "ca"
        assert "trustedusercakeys" in first.sudo("sshd -T").lower()
        assert first.run("getent passwd wd-enroll wd-renew | wc -l") == "2"
        assert first.sudo("test -s /var/lib/wraithdock/manifest.json && echo m") == "m"
        assert first.run("findmnt -no FSTYPE /") == "btrfs"
        assert "crypt" in first.run("lsblk -no TYPE | sort -u")
        assert first.run("cat /sys/block/zram0/disksize") == str(1024 * 2**20)  # 2 GiB * 0.5
        assert first.run("findmnt -no FSTYPE /tmp") == "tmpfs"
        assert first.run("passwd -S root | cut -d' ' -f2") == "L"
        first.run("echo persisted > ~/mark")
        first.poweroff()
    finally:
        first.kill()
    assert sentinel(stick) == before

    second = Machine(stick, "stick.img", ram_mib=4096, serial="STICK1")
    try:
        second.unlock_and_login("wd-e2e")
        assert second.run("cat ~/mark") == "persisted"
        assert second.sudo("cat /var/lib/wraithdock/node.json") == node
        assert second.run("cat /sys/block/zram0/disksize") == str(2048 * 2**20)
        second.poweroff()
    finally:
        second.kill()


def test_no_plaintext_identity_on_the_image(stick: Builder) -> None:
    """The node record lives only inside LUKS (IMG-18, 22): the raw image must not contain it."""
    hits = stick.sh(
        """grep -c --binary-files=text '"hostname": "wd-e2e"' /work/stick.img || true"""
    )
    assert hits.strip() == "0"
