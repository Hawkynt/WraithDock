"""`update --system` with a kernel change (PRD-08 AC-4, PROF-10, PROF-11).

The stick first goes back one kernel (the previous `linux` from the Arch archive) and boots it,
so the system update has a kernel to change. The update must warn about the kernel before it
asks, finish without rebooting, and leave the running kernel's copy as the previous-kernel boot
entry, which must then boot.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from harness.qemu import Builder, Machine
from wraithdock.stick import model

pytestmark = pytest.mark.end_to_end

CONFIG = model.StickConfig(hostname="wd-update", users=(model.User("dev"),), workloads=("core",))
ARCHIVE = "https://archive.archlinux.org/packages/l/linux/"
PREVIOUS = (
    "cur=$(pacman -Q linux | cut -d' ' -f2); best=; "
    f"for f in $(curl -fsSL {ARCHIVE} | grep -o 'linux-[0-9][^\"<>]*-x86_64\\.pkg\\.tar\\.zst' "
    "| sort -u); do v=${f#linux-}; v=${v%-x86_64.pkg.tar.zst}; "
    'if [ "$(vercmp "$v" "$cur")" -lt 0 ] && { [ -z "$best" ] || '
    '[ "$(vercmp "$v" "$best")" -gt 0 ]; }; then best=$v; fi; done; echo "$best"'
)


@pytest.fixture(scope="module")
def stick(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Builder]:
    with Builder(tmp_path_factory.mktemp("update")) as builder:
        builder.create(model.dumps(CONFIG), size="16G")
        yield builder


def boot(stick: Builder) -> Machine:
    machine = Machine(stick, "stick.img")
    machine.unlock_and_login("wd-update")
    return machine


def test_a_kernel_update_warns_does_not_reboot_and_keeps_the_old_kernel_bootable(
    stick: Builder,
) -> None:
    first = boot(stick)
    try:
        older = first.run(PREVIOUS, 300)
        assert older, "no older linux in the Arch archive"
        out = first.sudo(f"pacman -U --noconfirm {ARCHIVE}linux-{older}-x86_64.pkg.tar.zst 2>&1")
        assert "Keeping the running kernel" in out, (  # the previous-kernel hook (IMG-04)
            out[-1500:],
            first.sudo(
                "pacman-conf HookDir; ls -la /etc/pacman.d/hooks /usr/local/lib/wraithdock"
                "; ls -l /boot"
            ),  # fmt: skip
        )
        first.poweroff()
    finally:
        first.kill()

    second = boot(stick)
    try:
        old = second.run("uname -r")
        boot_id = second.run("cat /proc/sys/kernel/random/boot_id")
        second.sudo("true")  # sudo's timestamp, so the update below asks no password
        second.send("sudo wraithdock-node update --system; echo UPDATE-EXIT=$?\n")
        # one pattern each: expect() only reads output that arrives after it is called
        warning = second.expect(r"system: warning: ([^\n]*)[\s\S]*?Continue\? \[y/N\]", 600)[1]
        assert "linux" in warning, warning
        second.send("y\n")
        second.expect(r"\[Y/n\]", 600)  # pacman's own question
        second.send("y\n")
        done = second.expect(r"no reboot was started[\s\S]*?UPDATE-EXIT=(\d+)", 1800)
        assert done[1] == "0", done[0]
        assert second.run("cat /proc/sys/kernel/random/boot_id") == boot_id  # PROF-11
        assert second.run("uname -r") == old
        assert second.run(f"vercmp \"$(pacman -Q linux | cut -d' ' -f2)\" {older}") == "1"
        # the fallback copy must hold the kernel that was running (its version is in the image)
        kept = second.sudo(
            "strings /boot/vmlinuz-linux-previous"
            " | grep --color=never -m1 -oE '^[0-9][^ ]+-arch[^ ]+'"
        )
        assert kept == old, (kept, second.sudo("ls -l /boot /boot/loader/entries"))
        second.sudo("sed -i 's/^default .*/default wraithdock-previous.conf/' "
                    "/boot/loader/loader.conf")  # fmt: skip
        loader = second.sudo("cat /boot/loader/loader.conf; findmnt -no SOURCE,FSTYPE /boot")
        second.poweroff()
    finally:
        second.kill()

    third = boot(stick)
    try:
        # the default entry now holds the new kernel, so the old one can only come from the
        # previous-kernel entry
        now = third.run("uname -r")
        assert now == old, (
            now,
            loader,
            third.run("cat /proc/cmdline"),
            third.sudo("bootctl status --no-pager 2>&1 | grep -iE 'entry|loader'"),
        )
        third.poweroff()
    finally:
        third.kill()
