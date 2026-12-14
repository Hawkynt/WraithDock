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


def zram_mib(machine: Machine) -> float:
    return int(machine.run("cat /sys/block/zram0/disksize")) / 2**20


def sentinel(builder: Builder) -> str:
    return hashlib.sha256((builder.work / "sentinel.img").read_bytes()).hexdigest()


def test_boots_unlocks_persists_and_leaves_other_disks_alone(stick: Builder) -> None:
    before = sentinel(stick)
    first = Machine(stick, "stick.img", ram_mib=2048, serial="STICK1")
    try:
        # IMG-48: three wrong ones once failed the unlock into emergency mode; the third would
        # still be refused, so the right one after it is the proof
        first.unlock_and_login("wd-e2e", wrong=3)
        assert first.run("hostname") == "wd-e2e"
        assert "XKBLAYOUT=us" in first.run("cat /etc/vconsole.conf")
        node = first.sudo("cat /var/lib/wraithdock/node.json")
        assert '"hostname": "wd-e2e"' in node
        assert "Permission denied" in first.run("cat /var/lib/wraithdock/node.json 2>&1")
        # The node really is one: software, CA, sshd drop-in, accounts, manifest. A build step
        # that silently did nothing once produced a stick with none of these.
        assert "WraithDock node wd-e2e" in first.run("wraithdock-node status")
        assert first.sudo("stat -c %a /var/lib/wraithdock") == "711"  # sshd reads as the user
        assert first.sudo("test -s /var/lib/wraithdock/ca/user_ca && echo ca") == "ca"
        assert "trustedusercakeys" in first.sudo("sshd -T").lower()
        assert first.run("getent passwd wd-enroll wd-renew | wc -l") == "2"
        assert first.sudo("test -s /var/lib/wraithdock/manifest.json && echo m") == "m"
        assert first.run("findmnt -no FSTYPE /") == "btrfs"
        assert "crypt" in first.run("lsblk -no TYPE | sort -u")
        assert 900 <= zram_mib(first) <= 1024  # half of the RAM the kernel reports at 2 GiB
        host_key = first.run("ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub")
        assert first.run("findmnt -no FSTYPE /tmp") == "tmpfs"
        assert first.sudo("passwd -S root | cut -d' ' -f2") == "L"
        recorded = first.sudo("cat /var/lib/wraithdock/boot-device")  # IMG-21: the first boot
        assert "STICK1" in recorded, (recorded, first.run("lsblk -o NAME,TYPE,SERIAL"))
        first.run("echo persisted > ~/mark")
        first.poweroff()
    finally:
        first.kill()
    assert sentinel(stick) == before

    # Other virtual hardware: more RAM and CPUs, another network card. Same node (AC-3).
    second = Machine(stick, "stick.img", ram_mib=16384, serial="STICK1", nic="e1000e", cpus=4)
    try:
        second.unlock_and_login("wd-e2e")
        assert second.run("cat ~/mark") == "persisted"
        assert second.sudo("cat /var/lib/wraithdock/node.json") == node
        assert second.run("ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub") == host_key
        assert 7000 <= zram_mib(second) <= 8192  # half the RAM, capped at 8 GiB (AC-11)
        second.run("echo synced > ~/after-sync && sync")
        boot = second.run("cat /proc/sys/kernel/random/boot_id")
    finally:
        second.kill()  # power loss, no shutdown (CMP-05)

    # What was safely written survives the hard reset; the node comes back as a new generation.
    third = Machine(stick, "stick.img", ram_mib=2048, serial="STICK1")
    try:
        third.unlock_and_login("wd-e2e")
        assert third.run("cat ~/after-sync ~/mark") == "synced\npersisted"
        assert third.run("cat /proc/sys/kernel/random/boot_id") != boot
        assert third.sudo("cat /var/lib/wraithdock/node.json") == node
        assert "WraithDock node wd-e2e" in third.run("wraithdock-node status")
        third.poweroff()
    finally:
        third.kill()


def test_no_plaintext_identity_on_the_image(stick: Builder) -> None:
    """The node record lives only inside LUKS (IMG-18, 22): the raw image must not contain it."""
    hits = stick.sh(
        """grep -c --binary-files=text '"hostname": "wd-e2e"' /work/stick.img || true"""
    )
    assert hits.strip() == "0"


def test_the_esp_carries_no_secret(stick: Builder) -> None:
    """IMG-22, PRD-09 AC-5: the only unencrypted filesystem holds no key, hash, ID or token."""
    out = stick.sh(
        "mkdir -p /mnt/esp && mount -o ro,loop,offset=1048576 /work/stick.img /mnt/esp && "
        "{ wraithdock-stick scan /mnt/esp; echo rc=$?; ls /mnt/esp/EFI; umount /mnt/esp; }"
    )
    assert "rc=0" in out and "BOOT" in out, out


def test_a_copied_stick_is_told_apart_and_can_become_a_node_of_its_own(stick: Builder) -> None:
    """AC-4 / IMG-21: a byte copy on another device blocks enrollment until it is re-initialised,
    which gives it an identity of its own."""
    stick.sh("cp --reflink=auto /work/stick.img /work/clone.img")
    clone = Machine(stick, "clone.img", ram_mib=2048, serial="CLONE9")
    try:
        clone.unlock_and_login("wd-e2e")
        before = clone.sudo("cat /var/lib/wraithdock/node.json")
        assert "moved or cloned" in clone.sudo("wraithdock-node status 2>&1")
        assert "pairing blocked" in clone.sudo("wraithdock-node pair 2>&1; echo rc=$?")
        assert "every client must bind again" in clone.sudo("wraithdock-node identity reinitialize")
        assert clone.sudo("cat /var/lib/wraithdock/node.json") != before
        assert "moved or cloned" not in clone.sudo("wraithdock-node status 2>&1")
        clone.poweroff()
    finally:
        clone.kill()
        stick.sh("rm -f /work/clone.img")
