"""The stick's boot screens on a PC that is no stick (PRD-02 IMG-51)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from wraithdock.stick import bootart, cli

ENTRIES = """BootCurrent: 0000
BootOrder: 0003,0002
Boot0002* tileWin 7.3.10-tilewin1\tHD(1,GPT,0f59,0x800,0x200000)/\\EFI\\Linux\\tilewin-7.3.10.efi
Boot0003* Arch Linux (4TB)\tHD(1,GPT,0f59,0x800,0x200000)/\\EFI\\BOOT\\BOOTX64.EFI
"""


class Firmware:
    """efibootmgr, findmnt, lsblk and mkinitcpio, as they answer on an ordinary PC."""

    def __init__(self, entries: str = ENTRIES) -> None:
        self.entries = entries
        self.ran: list[list[str]] = []

    def __call__(self, argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        self.ran.append(argv)
        out = {
            "efibootmgr": self.entries,
            "findmnt": "/dev/nvme0n1p1\n",
            "lsblk": "nvme0n1 1\n",
        }.get(argv[0], "")
        if argv[0] == "efibootmgr" and "--create" in argv:
            self.entries += (
                "Boot0009* WraithDock\tHD(1,GPT,0f59)/\\EFI\\wraithdock\\refind_x64.efi\n"
            )
        return subprocess.CompletedProcess(argv, 0, out, "")


@pytest.fixture(autouse=True)
def small_pictures(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same drawings at a size the fast tier can afford: what is tested is where they go."""
    draw = bootart.esp_art, bootart.plymouth_files
    names = list(draw[0]("x"))  # the names only: nothing is drawn yet
    monkeypatch.setattr(
        bootart, "esp_art", lambda seed: {n: lambda: bootart.bullet(8) for n in names}
    )
    tiny = {"cell.png", "cell-lit.png", "emblem.png", "field.png", "bullet.png"}
    small = {n: (lambda: bootart.bullet(8)) for n in tiny}
    monkeypatch.setattr(bootart, "plymouth_files", lambda: {**draw[1](), **small})


def pc(tmp_path: Path) -> tuple[Path, Path]:
    root, esp = tmp_path / "root", tmp_path / "root/boot"
    loader = root / "usr/share/refind/refind_x64.efi"
    loader.parent.mkdir(parents=True)
    loader.write_bytes(b"MZ refind")
    (esp / "EFI/BOOT").mkdir(parents=True)
    (esp / "EFI/BOOT/BOOTX64.EFI").write_bytes(b"MZ the loader of before")
    conf = root / "etc/plymouth/plymouthd.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("[Daemon]\nTheme=spinner\n")
    return root, esp


def test_the_menu_finds_the_pcs_own_kernels_and_starts_the_last_one() -> None:
    conf = bootart.pc_refind_conf()
    assert "scanfor internal,external" in conf and "menuentry" not in conf
    assert "default_selection +" in conf  # the last one booted, as the firmware did
    assert "dont_scan_dirs EFI/wraithdock" in conf  # not itself
    for piece in ("banner wraithdock/banner.png", "icons_dir wraithdock", "selection_big"):
        assert piece in conf  # the stick's look


def test_it_goes_in_beside_everything_else_and_first_in_the_boot_order(tmp_path: Path) -> None:
    root, esp = pc(tmp_path)
    firmware = Firmware()
    bootart.install_pc(esp, root, firmware)
    own = esp / bootart.PC_DIR
    assert (own / "refind_x64.efi").read_bytes() == b"MZ refind"
    assert "scanfor internal" in (own / "refind.conf").read_text()
    assert (own / "wraithdock/banner.png").read_bytes().startswith(b"\x89PNG")
    for icon in ("os_linux.png", "os_arch.png", "os_tilewin.png"):
        assert (own / "wraithdock" / icon).exists()
    assert (esp / "EFI/BOOT/BOOTX64.EFI").read_bytes() == b"MZ the loader of before"
    create = next(a for a in firmware.ran if "--create" in a)
    assert create[:2] == ["efibootmgr", "--create"]
    assert {"--disk", "/dev/nvme0n1", "--part", "1", "--label", "WraithDock"} <= set(create)
    assert create[create.index("--loader") + 1] == "\\EFI\\wraithdock\\refind_x64.efi"
    assert not any("-B" in a or "--delete-bootnum" in a for a in firmware.ran)  # no entry goes
    assert ["mkinitcpio", "-P"] in firmware.ran  # the images carry the prompt's new look
    theme = root / bootart.PLYMOUTH_DIR / f"{bootart.THEME}.script"
    assert theme.exists()
    plymouth = root / "etc/plymouth/plymouthd.conf"
    assert "Theme=wraithdock" in plymouth.read_text()
    assert (root / "etc/plymouth/plymouthd.conf.wraithdock-before").read_text() == (
        "[Daemon]\nTheme=spinner\n"
    )
    again = Firmware(firmware.entries)
    bootart.install_pc(esp, root, again)  # a second run: no second entry, the old conf kept
    assert not any("--create" in a for a in again.ran)
    assert "Theme=spinner" in (root / "etc/plymouth/plymouthd.conf.wraithdock-before").read_text()


def test_remove_takes_back_exactly_what_it_put_there(tmp_path: Path) -> None:
    root, esp = pc(tmp_path)
    firmware = Firmware()
    bootart.install_pc(esp, root, firmware)
    firmware.ran.clear()
    bootart.remove_pc(esp, root, firmware)
    assert ["efibootmgr", "--bootnum", "0009", "--delete-bootnum"] in firmware.ran
    assert sum("--delete-bootnum" in a for a in firmware.ran) == 1  # only ours
    assert not (esp / bootart.PC_DIR).exists()
    assert (esp / "EFI/BOOT/BOOTX64.EFI").exists()
    assert (root / "etc/plymouth/plymouthd.conf").read_text() == "[Daemon]\nTheme=spinner\n"
    assert ["mkinitcpio", "-P"] in firmware.ran


def test_without_refind_it_says_what_to_install_and_changes_nothing(tmp_path: Path) -> None:
    root, esp = pc(tmp_path)
    (root / "usr/share/refind/refind_x64.efi").unlink()
    firmware = Firmware()
    with pytest.raises(RuntimeError, match="pacman -S refind"):
        bootart.install_pc(esp, root, firmware)
    assert firmware.ran == [] and not (esp / bootart.PC_DIR).exists()
    assert "Theme=spinner" in (root / "etc/plymouth/plymouthd.conf").read_text()


def test_boot_screens_is_a_verb_that_wants_root(monkeypatch: pytest.MonkeyPatch) -> None:
    args = cli.parser().parse_args(["boot-screens"])
    assert args.esp == Path("/boot") and not args.remove
    assert cli.parser().parse_args(["boot-screens", "--remove", "--esp", "/efi"]).esp == Path(
        "/efi"
    )
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert cli.main(["boot-screens"]) != 0


def test_plain_kernels_in_the_menu_start_with_this_pcs_own_options(tmp_path: Path) -> None:
    """rEFInd lists /boot's vmlinuz too: without refind_linux.conf it would guess the options and
    miss the encryption. The ones this boot used go there, and only ours is taken back."""
    root, esp = pc(tmp_path)
    (esp / "vmlinuz-linux").write_bytes(b"MZ kernel")
    (root / "proc").mkdir()
    (root / "proc/cmdline").write_text(
        "BOOT_IMAGE=/vmlinuz-linux cryptdevice=UUID=d2:cryptlvm root=/dev/vg/root rw quiet\n"
    )
    bootart.install_pc(esp, root, Firmware())
    conf = (esp / "refind_linux.conf").read_text()
    assert (
        '"Boot with standard options" "cryptdevice=UUID=d2:cryptlvm root=/dev/vg/root rw quiet"'
        in conf
    )
    assert "BOOT_IMAGE" not in conf
    bootart.remove_pc(esp, root, Firmware())
    assert not (esp / "refind_linux.conf").exists()
    (esp / "refind_linux.conf").write_text('"Mine" "root=/dev/sda2"\n')
    bootart.install_pc(esp, root, Firmware())
    bootart.remove_pc(esp, root, Firmware())
    assert (esp / "refind_linux.conf").read_text() == '"Mine" "root=/dev/sda2"\n'  # the owner's


def test_a_pc_without_plymouth_settings_gets_them(tmp_path: Path) -> None:
    root, esp = pc(tmp_path)
    conf = root / "etc/plymouth/plymouthd.conf"
    conf.unlink()
    conf.parent.rmdir()
    bootart.install_pc(esp, root, Firmware())
    assert "Theme=wraithdock" in conf.read_text()
    bootart.remove_pc(esp, root, Firmware())
    assert conf.read_text() == ""
