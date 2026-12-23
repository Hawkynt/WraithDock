"""Stick creation (PRD-02 IMG-01..10, 16, 18, 21, 26..28, 33, 36..41; PRD-08 PROF-16, 19, 26).

`plan()` turns a validated configuration into an ordered list of steps: argv lists for upstream
tools (sfdisk, cryptsetup, mkfs, pacstrap, arch-chroot, ssh-keygen) and files rendered
into the new root. The builder picks every UUID itself, so the plan is complete before anything
runs: `--dry-run` prints exactly what a real run executes (IMG-13). Secrets reach tools only on
stdin (IMG-14).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets as random
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from wraithdock.stick import bootart, sources
from wraithdock.stick.model import StickConfig, Tuning, dumps
from wraithdock.stick.secrets import Secrets
from wraithdock.stick.workloads import Selection

MIB = 2**20
ESP_MIB = 1024
MNT = "/mnt/wraithdock"
SUBVOLUMES = {
    "@": "/",
    "@home": "/home",
    "@docker": "/var/lib/docker",
    "@log": "/var/log",
    "@pkg": "/var/cache/pacman/pkg",
    "@snapshots": "/.snapshots",
    "@swap": "/swap",
}
MOUNT_OPTIONS = "noatime,compress=zstd:3"
SELF = (sys.executable, "-m", "wraithdock.stick.cli")
SERVERS = {"nginx", "httpd", "mariadb"}  # what `localhost-only` rebinds (PROF-19)


@dataclass(frozen=True)
class Ids:
    """Every identifier of one stick, chosen before the first write."""

    node: str = field(default_factory=lambda: str(uuid.uuid4()))
    disk: str = field(default_factory=lambda: str(uuid.uuid4()))
    esp_part: str = field(default_factory=lambda: str(uuid.uuid4()))
    root_part: str = field(default_factory=lambda: str(uuid.uuid4()))
    luks: str = field(default_factory=lambda: str(uuid.uuid4()))
    btrfs: str = field(default_factory=lambda: str(uuid.uuid4()))
    esp_volume: str = field(default_factory=lambda: random.token_hex(4).upper())
    machine: str = field(default_factory=lambda: random.token_hex(16))

    @property
    def esp_fs(self) -> str:
        return f"{self.esp_volume[:4]}-{self.esp_volume[4:]}"


@dataclass(frozen=True)
class Target:
    """A whole stick (`--device`) or a loop-backed image file (`--image-file`, IMG-01)."""

    path: str
    size: int
    image: bool
    serial: str = ""

    def partition(self, n: int) -> str:
        if self.image:
            return f"{{loop{n}}}"  # filled in when the loop device exists
        return f"{self.path}{'p' if self.path[-1].isdigit() else ''}{n}"


# The caller's TMPDIR names a directory outside the new root; inside it mkinitcpio and makepkg fail.
CHROOT = ("env", "-u", "TMPDIR", "arch-chroot", MNT)


@dataclass(frozen=True)
class Step:
    what: str
    argv: tuple[str, ...] = ()
    stdin: str = ""  # a key of the creation's secret feeds
    file: str = ""  # path inside the new root, written with `content`
    content: str = ""
    mode: int = 0o644
    capture: str = ""  # store stdout under this name (loop devices)
    show: str = ""  # print stdout to the user under this label, once, never to a file
    teardown: bool = False  # also run, best effort, when an earlier step failed
    running: bool = False  # only on a booted system (a reconfigured node, IMG-46), not a stick
    outside: bool = False  # on the builder, not in the stick's system (its disk, its ESP)


# -- rendered files ------------------------------------------------------------------------------


def cmdline(config: StickConfig, ids: Ids, serial_console: bool = False) -> str:
    """The mapper name is the hostname, so the unlock prompt names the stick (IMG-33)."""
    args = [
        f"rd.luks.name={ids.luks}={config.hostname}",
        "rd.luks.options=discard",
        f"root=/dev/mapper/{config.hostname}",
        # IMG-48: the root device waits for the unlock however long it takes, never 90 s
        "rootflags=subvol=@,x-systemd.device-timeout=0",
        "rw",
        "systemd.gpt_auto=0",
        "noresume",
        "quiet",
    ]
    if serial_console:  # the plain prompt on the serial line, where the tests type (IMG-33)
        args += ["console=tty0", "console=ttyS0,115200", "plymouth.enable=0"]
    else:  # the themed prompt (IMG-44)
        args.append("splash")
    return " ".join(args)


SWAPFILE_MAX_GIB = 16


def swapfile_gib(tuning: Tuning, size: int) -> int:
    """IMG-36: the size chosen, or for 0 a quarter of the stick's `size` bytes, 1 to 16 GiB."""
    return tuning.swapfile_gib or max(1, min(SWAPFILE_MAX_GIB, size // 4 // 2**30))


def fstab(config: StickConfig, ids: Ids) -> str:
    rows = [
        f"UUID={ids.btrfs} {mnt} btrfs {MOUNT_OPTIONS},subvol={sv} 0 0"
        for sv, mnt in SUBVOLUMES.items()
        if sv != "@swap" or config.tuning.swap == "zram+swapfile"
    ]
    rows.append(f"UUID={ids.esp_fs} /boot vfat noatime,umask=0077 0 2")
    t = config.tuning
    if t.tmp == "tmpfs":
        rows.append(
            f"tmpfs /tmp tmpfs size={round(t.tmp_fraction * 100)}%,mode=1777,nosuid,nodev 0 0"
        )
    if t.swap == "zram+swapfile":
        rows.append("/swap/swapfile none swap defaults,pri=10 0 0")
    return "\n".join(rows) + "\n"


UNLOCK_LOOP = "/usr/local/lib/wraithdock/unlock-loop"
# a template drop-in reaches the instance systemd-cryptsetup-generator makes from rd.luks.name
UNLOCK_DROPIN = "/etc/systemd/system/systemd-cryptsetup@.service.d/wraithdock-unlock.conf"
UNLOCK_MAX_PAUSE = 60


def unlock_loop() -> str:
    """IMG-48: one try per systemd-cryptsetup run, as often as it takes, the pause doubling up
    to a minute. Three failed tries would fail the unit, the root device with it, and so the
    boot into an emergency shell. No password cache: it would answer the next try with the
    wrong passphrase instead of asking. busybox sh in the initramfs."""
    return f"""#!/bin/sh
# IMG-48: ask until the passphrase opens the disk, pausing longer after each wrong one.
PATH="$PATH:/usr/lib/systemd"
name="$1"
device="$2"
pause=1
until [ -e "/dev/mapper/$name" ]; do
    systemd-cryptsetup attach "$name" "$device" '' 'discard,tries=1,password-cache=no' && exit 0
    plymouth display-message --text="Wrong passphrase: the next try in $pause s" 2>/dev/null
    sleep "$pause"
    pause=$((pause * 2))
    [ "$pause" -gt {UNLOCK_MAX_PAUSE} ] && pause={UNLOCK_MAX_PAUSE}
done
"""


def unlock_dropin(ids: Ids) -> str:
    return (
        "# IMG-48: ask until the passphrase opens the disk, never fail into emergency mode\n"
        "[Service]\nTimeoutSec=infinity\nExecStart=\n"
        f"ExecStart={UNLOCK_LOOP} %I /dev/disk/by-uuid/{ids.luks}\n"
    )


def mkinitcpio(config: StickConfig) -> str:
    """Generic, no `autodetect`: the stick boots on any PC (IMG-04)."""
    return (
        "MODULES=(usb_storage uas xhci_pci ehci_pci ahci nvme sd_mod btrfs)\n"
        f"BINARIES=()\nFILES=({UNLOCK_LOOP} {UNLOCK_DROPIN})\n"
        "HOOKS=(base systemd plymouth keyboard sd-vconsole microcode modconf block sd-encrypt"
        f" filesystems fsck{' systemd-tool' if config.remote_unlock else ''})\n"
    )


def boot_entries(hostname: str, kernel: str) -> list[bootart.Entry]:
    """The kernel and the one before it, under the stick's name (IMG-10, IMG-33)."""
    return [
        bootart.Entry(hostname, f"vmlinuz-{kernel}", f"initramfs-{kernel}.img",
                      "os_wraithdock.png"),
        bootart.Entry(f"{hostname} (previous kernel)", f"vmlinuz-{kernel}-previous",
                      f"initramfs-{kernel}-previous.img", "os_previous.png", resume=False),
    ]  # fmt: skip


REFIND_HOOK = f"""[Trigger]
Type = Package
Operation = Upgrade
Target = refind

[Action]
Description = Updating rEFInd on the removable path (IMG-03)
When = PostTransaction
Exec = /usr/bin/install -m 0644 /usr/share/refind/refind_x64.efi /boot/{bootart.ESP_DIR}/BOOTX64.EFI
"""


PREVIOUS_KERNEL_HOOK = """[Trigger]
Type = Package
Operation = Upgrade
Target = linux
Target = linux-lts
Target = linux-zen

[Action]
Description = Keeping the running kernel as the fallback boot entry (WraithDock)
When = PreTransaction
Exec = /usr/bin/sh /usr/local/lib/wraithdock/keep-previous-kernel.sh
NeedsTargets
"""

# The upgrade removes the old kernel's /usr/lib/modules/<version>, and without it the previous
# entry boots into emergency mode (no vfat for /boot). The tree is set aside before the upgrade
# and put back after it; a kept tree is marked, and the next upgrade drops it unless it runs.
PREVIOUS_MODULES_HOOK = """[Trigger]
Type = Package
Operation = Upgrade
Target = linux
Target = linux-lts
Target = linux-zen

[Action]
Description = Keeping the previous kernel's modules (WraithDock)
When = PostTransaction
Exec = /usr/bin/sh /usr/local/lib/wraithdock/restore-previous-modules.sh
"""

KEEP_PREVIOUS_KERNEL = """R=${WRAITHDOCK_ROOT:-}
M=$R/usr/lib/modules
S=$M/.wraithdock-previous
while read -r pkg; do
  k=$R/boot/vmlinuz-$pkg
  [ -e "$k" ] || continue
  cp -f "$k" "$k-previous"
  cp -f "$R/boot/initramfs-$pkg.img" "$R/boot/initramfs-$pkg-previous.img"
  for d in "$M"/*/; do
    [ -f "$d/pkgbase" ] && [ ! -e "$d/.wraithdock-previous" ] || continue
    [ "$(cat "$d/pkgbase")" = "$pkg" ] || continue
    v=$(basename "$d")
    mkdir -p "$S"
    rm -rf "${S:?}/$v"
    cp -a "$d" "$S/$v"
  done
done
"""

RESTORE_PREVIOUS_MODULES = """R=${WRAITHDOCK_ROOT:-}
M=$R/usr/lib/modules
S=$M/.wraithdock-previous
running=$(uname -r)
kept=
for s in "$S"/*/; do
  [ -d "$s" ] || continue
  v=$(basename "$s")
  if [ -f "$M/$v/pkgbase" ] && [ ! -e "$M/$v/.wraithdock-previous" ]; then
    rm -rf "$s"  # the same version again: the package still owns it
    continue
  fi
  rm -rf "${M:?}/$v"
  mv "$s" "$M/$v"
  touch "$M/$v/.wraithdock-previous"
  kept="$kept $v "
done
rmdir "$S" 2>/dev/null || true
for d in "$M"/*/; do
  [ -e "$d/.wraithdock-previous" ] || continue
  v=$(basename "$d")
  case "$kept" in *" $v "*) continue ;; esac
  [ "$v" = "$running" ] || rm -rf "${M:?}/$v"
done
"""


LOGIND_POWER = "etc/systemd/logind.conf.d/60-wraithdock-power.conf"
UPOWER_POWER = "etc/UPower/UPower.conf.d/60-wraithdock-power.conf"


def tuning_files(config: StickConfig) -> dict[str, str]:
    t = config.tuning
    out = {
        LOGIND_POWER: "[Login]\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\n"
        "HandleLidSwitchDocked=ignore\n",
    }
    if t.swap == "zram+swapfile":
        out[LOGIND_POWER] += "HandlePowerKey=hibernate\n"
        out[UPOWER_POWER] = (  # IMG-52: hibernate before the battery runs out
            "[UPower]\nUsePercentageForPolicy=true\nPercentageLow=15.0\n"
            "PercentageCritical=8.0\nPercentageAction=5.0\nCriticalPowerAction=Hibernate\n"
        )
        # The boot entry names the swapfile explicitly. Keep systemd's optional EFI
        # hibernation location off the host's NVRAM for every disk sleep mode (IMG-03).
        for mode in ("hibernate", "hybrid-sleep", "suspend-then-hibernate"):
            out[f"etc/systemd/system/systemd-{mode}.service.d/60-wraithdock-efi.conf"] = (
                "[Service]\nInaccessiblePaths=-/sys/firmware/efi/efivars\n"
            )
    if t.swap != "none":
        cap = f"min(ram * {t.zram_fraction}, {t.zram_cap_gib * 1024})"
        out["etc/systemd/zram-generator.conf"] = (
            f"[zram0]\nzram-size = {cap}\ncompression-algorithm = {t.zram_algorithm}\n"
            "swap-priority = 100\n"
        )
        out["etc/sysctl.d/90-wraithdock-swap.conf"] = (
            f"vm.swappiness = {t.swappiness}\nvm.page-cluster = {t.page_cluster}\n"
        )
    else:
        out["etc/systemd/zram-generator.conf"] = "# swap disabled in the stick profile\n"
    if t.tmp == "disk":
        out["etc/tmpfiles.d/wraithdock-tmp.conf"] = "D /tmp 1777 root root -\n"
    if t.scheduler != "eevdf":
        out["etc/default/scx"] = f"SCX_SCHEDULER={t.scheduler}\nSCX_FLAGS=\n"
    out["etc/tmpfiles.d/wraithdock-governor.conf"] = (
        f"w- /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor - - - - {t.governor}\n"
    )
    return out


def vconsole(keymap: str) -> str:
    """IMG-48: KEYMAP for the text console, the XKB* lines for Plymouth's prompt, which reads
    only those. One layout: no switch to US while typing the passphrase."""
    from wraithdock.stick import regions

    kb = regions.x11_keyboard(keymap)
    xkb = {"LAYOUT": kb.layout, "MODEL": kb.model, "VARIANT": kb.variant, "OPTIONS": kb.options}
    return f"KEYMAP={keymap}\n" + "".join(f"XKB{k}={v}\n" for k, v in xkb.items() if v)


def keyboard_files(keymap: str) -> dict[str, str]:
    """IMG-43: the console keymap's X11 layout for the graphical login and sessions, with US
    beside it (Alt+Shift switches). Xorg and localed read 00-keyboard.conf (localectl's file);
    wlroots compositors take XKB_DEFAULT_* from environment.d."""
    from wraithdock.stick import regions

    kb = regions.x11_keyboard(keymap)
    layouts, variants, options = [kb.layout], [kb.variant], [o for o in [kb.options] if o]
    if kb.layout != "us":
        layouts.append("us")
        variants.append("")
        options.append("grp:alt_shift_toggle")
    xkb = {
        "Layout": ",".join(layouts),
        "Model": kb.model,
        "Variant": ",".join(variants) if any(variants) else "",
        "Options": ",".join(options),
    }
    lines = [f'        Option "Xkb{k}" "{v}"\n' for k, v in xkb.items() if v]
    return {
        "etc/X11/xorg.conf.d/00-keyboard.conf": (
            f"# The layout of the console keymap {keymap}, as localectl would write it.\n"
            'Section "InputClass"\n'
            '        Identifier "system-keyboard"\n'
            '        MatchIsKeyboard "on"\n' + "".join(lines) + "EndSection\n"
        ),
        "etc/environment.d/20-wraithdock-keyboard.conf": "".join(
            f"XKB_DEFAULT_{k.upper()}={v}\n" for k, v in xkb.items() if v
        ),
    }


REMOTE_ARGS = "usr/share/wraithdock/remote-args.json"  # read by the node's launch (NODE-11)


def remote_args_json(args: Mapping[str, tuple[str, ...]]) -> str:
    apps = {app: list(extra) for app, extra in sorted(args.items())}
    return json.dumps({"schema": 1, "apps": apps}) + "\n"


def terminal_app_files(apps: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """PROF-30: a desktop entry per command-line program a workload offers, so the node's app
    list (NODE-10) shows it and opens it in a terminal. fish runs it: its PATH has ~/.local/bin,
    where the agents' installers put them, and the entry is valid before they are installed."""
    return {
        f"usr/share/applications/wraithdock-{command}.desktop": (
            name,
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={name}\n"
            f"Exec=fish -c {command}\n"
            "Terminal=true\n"
            "Icon=utilities-terminal\n"
            "Categories=Development;ConsoleOnly;\n",
        )
        for command, name in sorted(apps.items())
    }


def system_files(config: StickConfig, ids: Ids, target: Target) -> dict[str, str]:
    """Identity, flash wear, internal-disk lockout (IMG-08, 09, 18, 21)."""
    stick = f'ENV{{ID_PART_TABLE_UUID}}=="{ids.disk}"'
    return {
        "etc/hostname": config.hostname + "\n",
        "etc/hosts": f"127.0.0.1 localhost\n::1 localhost\n127.0.1.1 {config.hostname}\n",
        "etc/machine-id": ids.machine + "\n",
        "etc/locale.gen": f"{config.locale} UTF-8\n",
        "etc/locale.conf": f"LANG={config.locale}\n",
        "etc/vconsole.conf": vconsole(config.keymap),
        UNLOCK_DROPIN.lstrip("/"): unlock_dropin(ids),
        **keyboard_files(config.keymap),
        "var/lib/wraithdock/node.json": json.dumps(
            {"schema": 1, "id": ids.node, "hostname": config.hostname, "created": created()}
        )
        + "\n",
        "var/lib/wraithdock/boot-device": json.dumps(
            {"schema": 1, "disk": ids.disk, "serial": target.serial}
        )
        + "\n",
        "etc/systemd/journald.conf.d/50-wraithdock.conf": "[Journal]\nSystemMaxUse=200M\n",
        # Avahi does the discovery; LLMNR would listen on every network the stick visits
        "etc/systemd/resolved.conf.d/50-wraithdock.conf": "[Resolve]\nLLMNR=no\n",
        "etc/fish/conf.d/50-wraithdock-user-path.fish": (
            "# What the user installs for themselves: the agents' installers and npm's prefix\n"
            "# (PROF-08) go to ~/.local/bin and add it for bash only. Missing ones are skipped.\n"
            "fish_add_path --path --move $HOME/.local/bin $HOME/.local/share/pnpm/bin\n"
        ),
        "etc/udev/rules.d/60-wraithdock-disks.rules": (
            "# Only the boot stick is used: other disks are never auto-mounted (IMG-09).\n"
            f'SUBSYSTEM=="block", ENV{{DEVTYPE}}=="disk|partition", {stick.replace("==", "!=")}, '
            'ENV{UDISKS_IGNORE}="1", ENV{UDISKS_AUTO}="0"\n'
            f'ACTION=="add|change", SUBSYSTEM=="block", ENV{{DEVTYPE}}=="disk", {stick}, '
            f'ATTR{{queue/scheduler}}="{config.tuning.io_scheduler}"\n'
        ),
        "etc/sudoers.d/10-wheel": "%wheel ALL=(ALL:ALL) ALL\n",
        # 10-: before mkinitcpio's 60-mkinitcpio-remove, which deletes the running kernel's
        # image in the same pre-transaction phase
        "etc/pacman.d/hooks/10-wraithdock-previous-kernel.hook": PREVIOUS_KERNEL_HOOK,
        "usr/local/lib/wraithdock/keep-previous-kernel.sh": KEEP_PREVIOUS_KERNEL,
        "etc/pacman.d/hooks/90-wraithdock-previous-modules.hook": PREVIOUS_MODULES_HOOK,
        "usr/local/lib/wraithdock/restore-previous-modules.sh": RESTORE_PREVIOUS_MODULES,
        "etc/pacman.d/hooks/95-wraithdock-refind.hook": REFIND_HOOK,
    }


def created() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


MIRRORLIST = "Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch\n"


# A download the mirror cut off fails the whole transaction and installs nothing; what did arrive
# stays in the target's cache, so another try fetches only the rest. The arguments stay argv.
RETRY = (
    'for i in 1 2 3; do "$@" && exit 0; [ "$i" = 3 ] && break; '
    'echo "$0 failed, trying again ($i of 2)" >&2; sleep "${RETRY_PAUSE:-15}"; done; exit 1'
)


def pacman_conf(archive_date: str, repositories: tuple[str, ...] = ()) -> str:
    """With an archive date, every repository reads from that snapshot (IMG-17). The builder's
    NoExtract/NoUpgrade lines (container images trim docs and locales) never reach the stick.
    `repositories` switches on extra ones a workload needs (multilib for Proton)."""
    base = Path("/etc/pacman.conf").read_text() if Path("/etc/pacman.conf").exists() else ""
    base = "".join(
        line
        for line in base.splitlines(keepends=True)
        if not line.startswith(("NoExtract", "NoUpgrade"))
    )
    for repo in repositories:
        if f"\n[{repo}]" not in base:
            base += f"\n[{repo}]\nInclude = /etc/pacman.d/mirrorlist\n"
    if not archive_date:
        return base
    server = f"Server = https://archive.archlinux.org/repos/{archive_date}/$repo/os/$arch"
    return base.replace("Include = /etc/pacman.d/mirrorlist", server)


# -- the plan ------------------------------------------------------------------------------------


def plan(
    config: StickConfig,
    selection: Selection,
    target: Target,
    ids: Ids,
    serial_console: bool = False,
    prebind_reply: str = "",
) -> list[Step]:
    disk, esp, root = target.path, target.partition(1), target.partition(2)
    mapper = f"/dev/mapper/wd-build-{ids.luks[:8]}"
    chroot = CHROOT
    t = config.tuning
    esp_start, root_start = MIB, (1 + ESP_MIB) * MIB
    root_size = target.size - root_start - MIB  # leave room for the backup GPT
    steps = [
        Step(
            "partition: GPT, ESP, LUKS2 root",
            ("sfdisk", "--wipe", "always", disk),
            stdin=f"sfdisk:label: gpt\nlabel-id: {ids.disk}\n"
            f"start=2048, size={ESP_MIB * 2048}, type=U, uuid={ids.esp_part}, name=ESP\n"
            f"type=L, uuid={ids.root_part}, name=wraithdock\n",
        ),
    ]
    if target.image:
        steps += [
            Step(
                "loop device for the ESP",
                (
                    "losetup",
                    "--find",
                    "--show",
                    "--offset",
                    str(esp_start),
                    "--sizelimit",
                    str(ESP_MIB * MIB),
                    disk,
                ),
                capture="loop1",
            ),
            Step(
                "loop device for the root",
                (
                    "losetup",
                    "--find",
                    "--show",
                    "--offset",
                    str(root_start),
                    "--sizelimit",
                    str(root_size),
                    disk,
                ),
                capture="loop2",
            ),
        ]
    steps += [
        Step(
            "format the ESP (FAT32)",
            ("mkfs.fat", "-F", "32", "-n", "WDESP", "-i", ids.esp_volume, esp),
        ),
        Step(
            "encrypt the root (LUKS2, argon2id)",
            (
                "cryptsetup",
                "luksFormat",
                "--batch-mode",
                "--type",
                "luks2",
                "--pbkdf",
                "argon2id",
                "--uuid",
                ids.luks,
                "--label",
                config.hostname,
                "--key-file",
                "-",
                root,
            ),
            stdin="passphrase",
        ),
        *(
            [
                Step(
                    "add a recovery key (systemd-cryptenroll)",
                    ("systemd-cryptenroll", "--unlock-key-file=/dev/stdin", "--recovery-key", root),
                    stdin="passphrase",
                    show="LUKS recovery key (write it down, shown once)",
                )
            ]
            if config.recovery_key
            else []
        ),
        Step(
            "open the root",
            ("cryptsetup", "open", "--key-file", "-", root, mapper.rsplit("/", 1)[1]),
            stdin="passphrase",
        ),
        Step(
            "format the root (Btrfs)",
            ("mkfs.btrfs", "-q", "-L", config.hostname, "-U", ids.btrfs, mapper),
        ),
        Step("mount the top level", ("mount", "--mkdir", mapper, MNT)),
        *[
            Step(f"subvolume {sv}", ("btrfs", "subvolume", "create", f"{MNT}/{sv}"))
            for sv in SUBVOLUMES
        ],
        Step("unmount the top level", ("umount", MNT)),
        Step("mount @", ("mount", "-o", f"{MOUNT_OPTIONS},subvol=@", mapper, MNT)),
        *[
            Step(
                f"mount {sv}",
                ("mount", "--mkdir", "-o", f"{MOUNT_OPTIONS},subvol={sv}", mapper, MNT + mnt),
            )
            for sv, mnt in SUBVOLUMES.items()
            if sv != "@"
        ],
        Step("no copy-on-write for swap", ("chattr", "+C", f"{MNT}/swap")),
        Step("mount the ESP", ("mount", "--mkdir", "-o", "umask=0077", esp, f"{MNT}/boot")),
    ]
    packages = [*selection.packages, t.kernel, f"{t.kernel}-headers"]
    packages += ["refind", "plymouth", "ttf-dejavu"]  # the boot menu and prompt (IMG-03, 44)
    packages += ["dkms"] if any("dkms" in spec for spec in selection.aur) else []
    packages += ["mkinitcpio-systemd-tool", "dropbear"] if config.remote_unlock else []
    steps += [
        Step(
            "pacman configuration",
            file="../wd-pacman.conf",
            content=pacman_conf(config.archive_date, selection.repositories),
        ),
        Step(
            "install the system (pacstrap)",
            (
                "sh",
                "-c",
                RETRY,
                "pacstrap",
                "pacstrap",
                "-K",
                "-C",
                f"{MNT}/../wd-pacman.conf",
                MNT,
                *dict.fromkeys(packages),
            ),  # fmt: skip
        ),
        Step(
            "pacman for the stick's own updates",
            file="etc/pacman.conf",
            content=pacman_conf("", selection.repositories),
        ),
        Step("a mirror that resolves", file="etc/pacman.d/mirrorlist", content=MIRRORLIST),
        Step("filesystem table by UUID", file="etc/fstab", content=fstab(config, ids)),
        Step(
            "unlock until it opens", file=UNLOCK_LOOP.lstrip("/"), content=unlock_loop(), mode=0o755
        ),  # fmt: skip
        *[
            Step(f"write /{name}", file=name, content=content)
            for name, content in {
                **system_files(config, ids, target),
                **tuning_files(config),
                "etc/mkinitcpio.conf": mkinitcpio(config),
            }.items()
        ],
        Step(
            "time zone",
            (*chroot, "ln", "-sf", f"/usr/share/zoneinfo/{config.timezone}", "/etc/localtime"),
        ),
        Step("locales", (*chroot, "locale-gen")),
    ]
    if t.swap == "zram+swapfile":
        steps.append(
            Step(
                "swapfile on @swap",
                (
                    "btrfs",
                    "filesystem",
                    "mkswapfile",
                    "--size",
                    f"{swapfile_gib(t, target.size)}g",
                    f"{MNT}/swap/swapfile",
                ),
            )
        )
    if t.tmp == "disk":
        steps.append(Step("on-disk /tmp", (*chroot, "systemctl", "mask", "tmp.mount")))
    containers = "containers" in config.workloads
    # PROF-07: rootful Docker means the docker group, which is root-equivalent (README, Containers)
    docker = ("docker",) if containers and not config.docker_rootless else ()
    for i, user in enumerate(config.users):
        groups = ",".join(dict.fromkeys(("wheel", *docker) * (i == 0) + user.groups))
        steps.append(
            Step(
                f"user {user.name}",
                (
                    *chroot,
                    "useradd",
                    "-m",
                    "-s",
                    "/usr/bin/fish",  # IMG-27: easier for newcomers than bash
                    *(("-G", groups) if groups else ()),
                    user.name,
                ),
            )
        )
        if user.ssh_keys:
            steps.append(
                Step(
                    f"ssh keys of {user.name}",
                    file=f"home/{user.name}/.ssh/authorized_keys",
                    content="\n".join(user.ssh_keys) + "\n",
                    mode=0o600,
                )
            )
            steps.append(
                Step(
                    f"own ~{user.name}/.ssh",
                    (*chroot, "chown", "-R", f"{user.name}:{user.name}", f"/home/{user.name}/.ssh"),
                )
            )
    if config.root == "password" or any(not u.passwordless for u in config.users):
        steps.append(
            Step("passwords (yescrypt via chpasswd)", (*chroot, "chpasswd"), stdin="chpasswd")
        )
    for user in (u for u in config.users if u.passwordless):  # IMG-27: the owner's choice
        steps.append(
            Step(f"no password for {user.name}", (*chroot, "passwd", "--delete", user.name))
        )
    if config.root == "locked":
        steps.append(Step("lock root", (*chroot, "passwd", "--lock", "root")))
    for n, ssid in enumerate(config.wifi):  # IMG-15: the key arrives on stdin, never in the plan
        path = f"{MNT}/etc/NetworkManager/system-connections/wraithdock-wifi-{n}.nmconnection"
        steps.append(
            Step(
                f"Wi-Fi {ssid}",
                ("install", "-D", "-m", "600", "/dev/stdin", path),
                stdin=f"wifi:{ssid}",
            )
        )
    steps += [
        Step("SSH host keys", (*chroot, "ssh-keygen", "-A")),
        Step("node software", (*SELF, "install-self", MNT)),
        Step(
            "node identity, sshd, PAM and units (wraithdock-node init, NODE-02)",
            (
                sys.executable,
                "-m",
                "wraithdock.node.cli",
                "init",
                "--root",
                MNT,
                "--user",
                config.developer.name,
                "--hostname",
                config.hostname,
            ),
        ),
    ]
    if config.remote_unlock:  # IMG-32, before the pre-binding, whose keys it then carries
        steps.append(
            Step(
                "remote unlock in the initramfs (IMG-32)",
                (sys.executable, "-m", "wraithdock.node.cli", "unlock-setup", "--root", MNT),
            )
        )
        steps.append(
            Step(
                "Wi-Fi for boot unlock (IMG-50)",
                (
                    sys.executable,
                    "-m",
                    "wraithdock.node.cli",
                    "unlock-wifi",
                    "--root",
                    MNT,
                    "--allow-hex",
                    *(s.encode().hex() for s in config.unlock_wifi),
                ),
            )  # fmt: skip
        )
    if prebind_reply:  # TRUST-20: the request arrives on stdin, the reply goes to the client
        steps.append(
            Step(
                "pre-bind the creating client (TRUST-20)",
                (
                    sys.executable,
                    "-m",
                    "wraithdock.node.cli",
                    "prebind",
                    "--root",
                    MNT,
                    "--user",
                    config.developer.name,
                    "--reply",
                    prebind_reply,
                ),
                stdin="prebind",
            )
        )
    if config.desktop_session and "desktop" in config.workloads:  # PROF-17: the default session
        steps += default_session(config)
    if selection.services_disabled or set(selection.services) & SERVERS:
        steps.append(
            Step(
                "server services listen on localhost only (PROF-19)", (*SELF, "localhost-only", MNT)
            )
        )
    services = list(selection.services) + (["scx.service"] if t.scheduler != "eevdf" else [])
    if config.nightly_updates:  # PROF-28
        steps += [
            Step(f"write /{name}", file=name, content=content, mode=0o644)
            for name, content in nightly_units(config.developer.name).items()
        ]
        services.append("wraithdock-nightly-update.timer")
    if services:
        steps.append(Step("enable services", (*chroot, "systemctl", "enable", *services)))
    if selection.services_disabled:
        steps.append(
            Step(
                "ship server services disabled (PROF-19)",
                (*chroot, "systemctl", "disable", *selection.services_disabled),
            )
        )
    steps += source_steps(list(selection.aur))
    if config.desktop_session == "tilewin" and "desktop" in config.workloads:
        steps.append(tilewin_power_defaults(config.developer.name))
    if containers and config.docker_rootless:  # its user units came with the source builds
        steps += rootless_docker(config.developer.name)
    for asset in selection.assets:
        steps.append(
            Step(
                f"install {asset.name} from {asset.repo}",
                (
                    *SELF,
                    "install-asset",
                    asset.repo,
                    asset.pattern,
                    asset.name,
                    MNT,
                    *((asset.source,) if asset.source else ()),
                    *(("--project", asset.project) if asset.project else ()),
                    *(("--entry", asset.entry) if asset.entry else ()),
                ),
            )
        )
    if selection.first_boot:
        steps.append(
            Step(
                "first-boot installs",
                file="usr/share/wraithdock/first-boot.json",  # the user's installer reads it
                content=json.dumps(selection.first_boot) + "\n",
                mode=0o644,
            )
        )
    if selection.mcp:  # PROF-27: the node registers them with each agent at first boot
        steps.append(
            Step(
                "MCP servers for the agents",
                file="usr/share/wraithdock/agents/mcp.json",
                content=json.dumps({"schema": 1, "servers": selection.mcp}) + "\n",
                mode=0o644,
            )
        )
    if selection.remote_args:  # NODE-11: what an app needs on the remote display
        steps.append(
            Step(
                "app arguments on the remote display",
                file=REMOTE_ARGS,
                content=remote_args_json(selection.remote_args),
                mode=0o644,
            )
        )
    steps += [
        Step(f"{name} in the app list", file=path, content=text, mode=0o644)
        for path, (name, text) in terminal_app_files(selection.terminal_apps).items()
    ]
    for workload_id, text in selection.skills.items():
        steps.append(
            Step(
                f"agent skill for {workload_id}",
                file=f"usr/share/wraithdock/agents/skills/wraithdock-{workload_id}/SKILL.md",
                content=text,
                mode=0o644,
            )
        )
    steps += [
        Step(
            "rEFInd on the removable path and the boot theme (IMG-03, IMG-44)",
            (
                *SELF,
                "boot-theme",
                MNT,
                "--hostname",
                config.hostname,
                "--kernel",
                config.tuning.kernel,
                "--options",
                cmdline(config, ids, serial_console),
                *(("--hibernate",) if t.swap == "zram+swapfile" else ()),
            ),
        ),  # fmt: skip
        Step("initramfs (generic)", (*chroot, "mkinitcpio", "-P")),
        Step("clean the package cache", (*chroot, "pacman", "-Scc", "--noconfirm")),
        Step("manifest", (*SELF, "manifest", MNT, "--workloads", ",".join(config.workloads))),
        Step(  # IMG-45: the wizard changes the node later from what it was made of
            "the stick's own profile (no secrets)",
            file="etc/wraithdock/profile.wdstick.toml",
            content=dumps(config),
        ),
        Step(  # pacstrap -K leaves gpg-agent/dirmngr holding the target's keyring open
            "stop the keyring agents",
            ("gpgconf", "--homedir", f"{MNT}/etc/pacman.d/gnupg", "--kill", "all"),
            teardown=True,
        ),
        Step("unmount", ("umount", "--recursive", MNT), teardown=True),
        Step("close the root", ("cryptsetup", "close", mapper.rsplit("/", 1)[1]), teardown=True),
    ]
    if target.image:
        steps += [
            Step("detach loops", ("losetup", "--detach", "{loop1}", "{loop2}"), teardown=True)
        ]
    return steps


ROOTLESS_ENV = (
    "# Docker per user (rootless, PROF-07): the client talks to the user's own daemon\n"
    'export DOCKER_HOST="unix://$XDG_RUNTIME_DIR/docker.sock"\n'
)


def rootless_docker(user: str) -> list[Step]:
    """Subordinate IDs for the developer and the user socket of docker-rootless-extras for
    every user session; no system daemon, no docker group."""
    return [
        Step(
            f"subordinate user and group IDs for {user}",
            (
                *CHROOT,
                "usermod",
                "--add-subuids",
                "100000-165535",
                "--add-subgids",
                "100000-165535",
                user,
            ),
        ),  # fmt: skip
        Step(
            "rootless Docker in every user session",
            (*CHROOT, "systemctl", "--global", "enable", "docker.socket"),
        ),  # fmt: skip
        Step(
            "DOCKER_HOST for the user daemon",
            file="etc/profile.d/docker-rootless.sh",
            content=ROOTLESS_ENV,
        ),  # fmt: skip
    ]


def source_steps(specs: Iterable[str]) -> list[Step]:
    """AUR, Git and PKGBUILD components: built on the builder in a clean chroot, installed
    prebuilt, never at first boot; a DKMS module must build for every kernel (PROF-16, 24)."""
    if not specs:
        return []
    conf = f"{MNT}/../wd-pacman.conf"
    steps = [
        Step(f"build {spec} from source", (*SELF, "build-source", spec, MNT, conf))
        for spec in specs
    ]
    return [
        *steps,
        Step(
            "install the packages built from source",
            # through the creation's pacman.conf, so dependencies come from the same snapshot
            ("sh", "-c", f"pacstrap -C {conf} -U {MNT} {MNT}/{sources.BUILT}/*.pkg.tar.*"),
        ),
        Step("DKMS modules built for every kernel", (*SELF, "check-dkms", MNT)),
    ]


# -- running a plan ------------------------------------------------------------------------------


def feeds(config: StickConfig, secrets: Secrets) -> dict[str, Callable[[], bytes]]:
    def chpasswd() -> bytes:
        rows = [
            u.name.encode() + b":" + secrets.passwords[u.name].reveal()
            for u in config.users
            if not u.passwordless
        ]
        if config.root == "password":
            rows.append(b"root:" + secrets.passwords["root"].reveal())
        return b"\n".join(rows) + b"\n"

    def passphrase() -> bytes:
        if secrets.passphrase is None:
            raise RuntimeError("no FDE passphrase given")
        return secrets.passphrase.reveal()

    def wifi(ssid: str) -> Callable[[], bytes]:
        def keyfile() -> bytes:
            key = secrets.wifi[ssid].reveal()
            head = (
                f"[connection]\nid={ssid}\ntype=wifi\n\n[wifi]\nmode=infrastructure\n"
                f"ssid={ssid}\n\n[wifi-security]\nkey-mgmt=wpa-psk\npsk="
            )
            tail = "\n\n[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\n"
            return head.encode() + key + tail.encode()

        return keyfile

    feeds = {"passphrase": passphrase, "chpasswd": chpasswd}
    return feeds | {f"wifi:{ssid}": wifi(ssid) for ssid in config.wifi}


def fill(text: str, values: Mapping[str, str]) -> str:
    for k, v in values.items():
        text = text.replace("{" + k + "}", v)
    return text


# The package that brings each command a plan may run on the builder, for the message that
# names what to install before anything is written.
TOOL_PACKAGES = {
    "sfdisk": "util-linux", "losetup": "util-linux", "mount": "util-linux",
    "umount": "util-linux", "fuser": "psmisc", "mkfs.fat": "dosfstools",
    "mkfs.btrfs": "btrfs-progs", "btrfs": "btrfs-progs", "chattr": "e2fsprogs",
    "cryptsetup": "cryptsetup", "gpgconf": "gnupg", "pacstrap": "arch-install-scripts",
    "arch-chroot": "arch-install-scripts", "genfstab": "arch-install-scripts",
    "mkarchroot": "devtools", "makechrootpkg": "devtools", "arch-nspawn": "devtools",
    "git": "git", "systemd-cryptenroll": "systemd",
}  # fmt: skip
SOURCE_BUILD = ("mkarchroot", "makechrootpkg", "arch-nspawn", "git")  # sources.build runs them


def _command(argv: tuple[str, ...]) -> str:
    """The program a step really runs, looking through `env [-u VAR]... cmd` and `sh -c 'cmd'`."""
    rest = list(argv)
    if rest[:1] == ["env"]:
        rest = rest[1:]
        while rest and (rest[0].startswith("-") or "=" in rest[0]):
            rest = rest[2:] if rest[0] in ("-u", "--unset", "-C", "--chdir") else rest[1:]
    if rest[:2] == ["sh", "-c"] and '"$@"' in rest[2] and len(rest) > 4:
        return rest[4]  # RETRY: sh -c SCRIPT NAME CMD ARGS..., the script runs "$@"
    if rest[:2] == ["sh", "-c"] and len(rest) > 2:
        words = rest[2].split()
        rest = [w for w in words if w not in ("set", "-e", "-eu", "exec")][:1] or ["sh"]
    return rest[0] if rest else ""


def host_commands(steps: list[Step]) -> set[str]:
    """Every program on the builder the plan needs: what its steps run, and the clean-chroot
    tools when it builds a package from source (PROF-16)."""
    found = {_command(s.argv) for s in steps if s.argv and not s.file}
    found = {c for c in found if c and not c.endswith(("python", "python3")) and "/" not in c}
    if any("build-source" in s.argv for s in steps):
        found |= set(SOURCE_BUILD)
    return found


def missing_tools(
    commands: set[str], which: Callable[[str], str | None] = shutil.which
) -> list[str]:
    """The commands the builder lacks, each with the package that brings it."""
    return [
        f"{c} (pacman -S {TOOL_PACKAGES[c]})" if c in TOOL_PACKAGES else c
        for c in sorted(commands)
        if which(c) is None
    ]


def nightly_units(user: str) -> dict[str, str]:
    """PROF-28: the opt-in nightly self-update. A snapshot and a full `pacman -Syu` as root,
    then the agents' own updates as the development user; it never reboots, and a missed night
    runs at the next boot."""
    node = "/usr/bin/wraithdock-node"
    return {
        "etc/systemd/system/wraithdock-nightly-update.service": (
            "[Unit]\nDescription=WraithDock nightly self-update (PROF-28)\n"
            "Wants=network-online.target\nAfter=network-online.target\n\n"
            "[Service]\nType=oneshot\n"
            f"ExecStart={node} update --system --unattended\n"
            f"ExecStart=-/usr/bin/runuser -u {user} -- {node} update --agents\n"
            "Nice=10\nIOSchedulingClass=idle\n"
        ),
        "etc/systemd/system/wraithdock-nightly-update.timer": (
            "[Unit]\nDescription=WraithDock nightly self-update (PROF-28)\n\n"
            "[Timer]\nOnCalendar=*-*-* 03:30\nRandomizedDelaySec=30min\nPersistent=true\n\n"
            "[Install]\nWantedBy=timers.target\n"
        ),
    }


def missing_packages(
    commands: set[str], which: Callable[[str], str | None] = shutil.which
) -> list[str]:
    """The packages that bring what the builder lacks, each once; a command no known package
    provides stays for the user to resolve (`missing_tools` names it)."""
    return sorted({TOOL_PACKAGES[c] for c in commands if c in TOOL_PACKAGES and which(c) is None})


def install_argv(packages: list[str]) -> list[str]:
    """pacman installing them on the builder; the names come from TOOL_PACKAGES, never input."""
    return ["pacman", "-S", "--needed", "--noconfirm", *packages]


def describe(steps: list[Step]) -> Iterator[str]:
    for n, step in enumerate(steps, 1):
        what = f"write {step.file}" if step.file else " ".join(step.argv)
        fed = f"  < {step.stdin.split(':')[0]}" if step.stdin else ""
        yield f"{n:3}. {step.what}\n     {what}{fed}"


def run(
    steps: list[Step],
    feed: Mapping[str, Callable[[], bytes]],
    log: Callable[[str], None],
    root: str | None = None,  # the new stick's mount point unless named
    values: Mapping[str, str] | None = None,
) -> None:
    """Runs the plan under umask 022, whatever the caller's: directories the plan or pacstrap
    create (/etc, /home, /var/log) must be readable by the greeter and login (IMG-26). Secret
    files keep the explicit modes their steps set."""
    caller = os.umask(0o022)
    try:
        _run(steps, feed, log, root or MNT, dict(values or {}))
    finally:
        os.umask(caller)


def _run(
    steps: list[Step],
    feed: Mapping[str, Callable[[], bytes]],
    log: Callable[[str], None],
    root: str,
    values: dict[str, str],
) -> None:
    for step in steps:
        log(f"==> {step.what}")
        if step.file:
            path = Path(root) / step.file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(step.content, encoding="utf-8")
            path.chmod(step.mode)
            continue
        data = None
        if step.stdin.startswith("sfdisk:"):
            data = step.stdin[7:].encode()
        elif step.stdin:
            data = feed[step.stdin]()
        argv = [fill(a, values) for a in step.argv]
        if step.capture or step.show:
            done = subprocess.run(
                argv, input=data, stdout=subprocess.PIPE, stderr=sys.stderr, check=False
            )
        else:  # nothing kept: its output goes on as it comes, so a long step is seen working
            done = _streamed(argv, data, log)
        if data:
            data = b"\0" * len(data)
        if done.returncode:
            # say what holds the target, the usual reason to fail late
            if root == MNT and Path(MNT).is_mount():
                holders = subprocess.run(["fuser", "-vm", MNT], capture_output=True, text=True)
                log(holders.stderr.strip())
            teardown(steps, values, log)
            raise RuntimeError(f"step failed ({done.returncode}): {step.what}")
        if step.capture:
            values[step.capture] = done.stdout.decode().strip()
        if step.show:
            print(f"{step.show}: {done.stdout.decode().strip()}", flush=True)


def _streamed(
    argv: list[str], data: bytes | None, log: Callable[[str], None]
) -> subprocess.CompletedProcess[bytes]:
    """Runs one step, handing each line of its output to `log` as it arrives. Progress lines
    that end in a carriage return (pacman, curl) count as lines too."""
    with subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if data is not None else None,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
    ) as proc:
        assert proc.stdout is not None  # noqa: S101 - narrowing: stdout=PIPE
        if proc.stdin is not None:
            try:
                proc.stdin.write(data or b"")
                proc.stdin.close()
            except BrokenPipeError:
                pass  # it stopped reading; its exit code says why
        pending = b""
        while chunk := os.read(proc.stdout.fileno(), 65536):
            pending += chunk
            *lines, pending = pending.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
            for line in lines:
                if line.strip():
                    log(line.decode(errors="replace").rstrip())
        if pending.strip():
            log(pending.decode(errors="replace").rstrip())
        code = proc.wait()
    return subprocess.CompletedProcess(argv, code, b"", None)


def teardown(steps: list[Step], values: Mapping[str, str], log: Callable[[str], None]) -> None:
    """After a failure: unmount, close and detach whatever got that far, so a retry starts clean.
    Loop devices that were never attached are left out rather than guessed."""
    for step in steps:
        if not step.teardown:
            continue
        argv = [a for a in (fill(a, values) for a in step.argv) if "{" not in a]
        if argv[-1:] == ["--detach"]:
            continue
        log(f"==> clean up: {step.what}")
        subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


# -- manifest and assets -------------------------------------------------------------------------


def manifest(
    root: Path, selection: Selection | None = None, selected: tuple[str, ...] = ()
) -> dict[str, object]:
    """Packages, versions and sources on the stick (IMG-16); no secrets are in scope here."""
    listing = subprocess.run(
        ["pacman", "--root", str(root), "-Q"], capture_output=True, text=True, check=True
    ).stdout
    packages = dict(line.split(" ", 1) for line in listing.splitlines() if " " in line)
    info = subprocess.run(
        ["pacman", "--root", str(root), "-Qi"],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "LC_ALL": "C"},
    ).stdout
    assets_file = root / "var/lib/wraithdock/assets.json"
    assets = json.loads(assets_file.read_text()) if assets_file.exists() else {}
    return {
        "schema": 1,
        "packages": packages,
        "assets": assets,
        "licences": licences(info),  # REL-15
        "workloads": dict(selection.packages) if selection else {},
        "selected_workloads": list(selected),
    }


def licences(qi: str) -> dict[str, list[str]]:
    """`pacman -Qi` (C locale): each package's licence field, including the indented lines
    pacman wraps a long field onto."""
    out: dict[str, list[str]] = {}
    name, field = "", ""
    for line in qi.splitlines():
        if line[:1].isspace() and field == "Licenses" and name:
            out[name] += line.split()
            continue
        key, _, value = line.partition(":")
        field = key.strip()
        if field == "Name":
            name = value.strip()
        elif field == "Licenses" and name:
            out[name] = value.split()
    return out


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(MIB), b""):
            h.update(chunk)
    return h.hexdigest()


def default_session(config: StickConfig) -> list[Step]:
    """The display manager opens the chosen session (PROF-17, AC-9).

    GDM and LightDM read the user's session from AccountsService; SDDM preselects the session it
    remembers in its state file. The user can pick any other installed session at the greeter.
    """
    from wraithdock.stick.workloads import SESSIONS

    session = SESSIONS[config.desktop_session]
    name = session.file.rsplit("/", 1)[-1].removesuffix(".desktop")
    user = config.developer.name
    kind = "wayland" if session.file.startswith("wayland") else "x11"
    steps = [
        Step(
            f"{session.name} is {user}'s default session",
            file=f"var/lib/AccountsService/users/{user}",
            content=f"[User]\nSession={name}\nXSession={name}\nSessionType={kind}\n",
        )
    ]
    if config.display_manager == "sddm":
        steps.append(
            Step(
                f"the greeter preselects {session.name}",
                file="var/lib/sddm/state.conf",
                content=f"[Last]\nSession=/usr/share/{session.file}\nUser={user}\n",
            )
        )
    if config.autologin:
        steps += autologin(config.display_manager, user, name)
    # NODE-17: tileWin starts XDG autostart entries, but not one whose program already runs:
    # wraithdock-desktop, never wraithdock-node, which the first-boot installs run as
    if config.desktop_session:  # NODE-20: what the managers started, on this screen too
        from wraithdock.node import mirror

        steps.append(
            Step(
                "remote apps and terminals on the node's own screen",
                file="etc/xdg/autostart/wraithdock-mirror.desktop",
                content=mirror.AUTOSTART,
            )
        )
    if config.desktop_session == "tilewin":
        steps.append(
            Step(
                "the node's state on its own screen",
                file="etc/xdg/autostart/wraithdock-desktop.desktop",
                content=DESKTOP_HELPER,
            )
        )
    return steps


DESKTOP_HELPER = """[Desktop Entry]
Type=Application
Name=WraithDock node status
Comment=The node's status panel on the desktop and hardware widgets on the taskbar
Exec=wraithdock-desktop
OnlyShowIn=tileWin;
NoDisplay=true
"""


def tilewin_power_defaults(user: str) -> Step:
    return Step(
        f"screen-off lid action for {user}'s tileWin session",
        (*CHROOT, "runuser", "-u", user, "--", "wraithdock-desktop", "--seed-power"),
    )


def autologin(manager: str, user: str, session: str) -> list[Step]:
    """Each display manager's own automatic login into the default session (PROF-17). LightDM's
    PAM file lets only members of the `autologin` group in without a password."""
    if manager == "gdm":
        return [
            Step(
                f"GDM logs {user} in",
                file="etc/gdm/custom.conf",
                content=f"[daemon]\nAutomaticLoginEnable=True\nAutomaticLogin={user}\n",
            )
        ]
    if manager == "lightdm":
        return [
            Step("the autologin group", (*CHROOT, "groupadd", "-rf", "autologin")),
            Step(f"{user} may log in automatically", (*CHROOT, "gpasswd", "-a", user, "autologin")),
            Step(
                f"LightDM logs {user} in",
                file="etc/lightdm/lightdm.conf.d/20-wraithdock-autologin.conf",
                content=f"[Seat:*]\nautologin-user={user}\nautologin-session={session}\n",
            ),
        ]
    return [
        Step(
            f"SDDM logs {user} in",
            file="etc/sddm.conf.d/20-wraithdock-autologin.conf",
            content=f"[Autologin]\nUser={user}\nSession={session}.desktop\n",
        )
    ]
