"""The stick wizard on a running node (PRD-02 IMG-45..47): what changed between the node's profile
and the one the wizard returns, as steps for the live system.

The plan is the creation's own `build.Step`s, written for `/` instead of the build's mount point
and without `arch-chroot`; the files are the same renderers the creation uses, so a reconfigured
node ends where a stick created with the new profile would start. Only what differs is touched,
and what cannot change on a running node (its name, the disk layout, the package snapshot) is a
problem, never a silent no-op.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from wraithdock.stick import build, model, workloads
from wraithdock.stick.build import CHROOT, MNT, SELF, Step
from wraithdock.stick.secrets import Secrets

PROFILE = "etc/wraithdock/profile.wdstick.toml"  # the node's own profile, no secrets (IMG-45)
FIXED = {  # what only a new stick changes
    "hostname": "the hostname names the disk and the boot entry: create a new stick to rename",
    "docker_rootless": "rootless Docker is built from source: create a new stick to switch",
    "archive_date": "the package snapshot is chosen when a stick is created",
}
NODE = "/usr/bin/wraithdock-node"  # inside the system: on the node, or in the stick's chroot
DISK_TOOL = (sys.executable, "-m", "wraithdock.node.cli")  # beside the disk it changes
WIFI_DIR = "etc/NetworkManager/system-connections"
DISK = "{disk}"  # the LUKS partition under /, found by the node when it applies the plan
OPTIONS = "{options}"  # the kernel command line the boot menu carries now
REBOOT = "takes effect at the next boot"
STAGED = "/var/cache/wd-built"  # sources.BUILT under the system's root: the built packages
BUILD_CONF = "var/lib/wraithdock/build-pacman.conf"
# Where source components are built (#208): "here" where the plan runs (the node itself, or the
# builder with a stick's root), "sent" when the packages arrive with the request.
SOURCES = ("here", "sent")


# IMG-36 on a running stick: an automatic swapfile is a quarter of its root, 1 to 16 GiB.
AUTO_SWAPFILE = (
    "mountpoint -q /swap || mount /swap; "
    "g=$(( ${WD_ROOT_GIB:-$(df --output=size -BG / | tail -n 1 | tr -dc 0-9)} / 4 )); "
    f"[ $g -gt {build.SWAPFILE_MAX_GIB} ] && g={build.SWAPFILE_MAX_GIB}; [ $g -lt 1 ] && g=1; "
    'exec btrfs filesystem mkswapfile --size "${g}g" /swap/swapfile'
)


@dataclass(frozen=True)
class Given:
    """Which secrets came with the change; their values never reach the plan."""

    passwords: frozenset[str] = frozenset()  # user names, "root" too
    wifi: frozenset[str] = frozenset()  # network names with a (new) key
    passphrase: bool = False  # the current disk passphrase
    new_passphrase: bool = False

    @classmethod
    def of(cls, s: Secrets) -> Given:
        return cls(
            frozenset(s.passwords),
            frozenset(s.wifi),
            s.passphrase is not None,
            s.new_passphrase is not None,
        )


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what waits for a reboot or a login
    sources: list[str] = field(default_factory=list)  # AUR, Git and PKGBUILD components to build


def problems(old: model.StickConfig, new: model.StickConfig, given: Given) -> list[model.Problem]:
    """The creation's checks, and what a running node adds to them (IMG-42, IMG-46)."""
    before = set(model.validate(old))  # what the node already had is not this change's doing
    out = [p for p in model.validate(new) if p.field != "hostname" and p not in before]
    for name, why in FIXED.items():
        if getattr(old, name) != getattr(new, name):
            out.append(model.Problem(name, why))
    if old.developer.name != new.developer.name:
        out.append(model.Problem("users", "the development user cannot be renamed on a node"))
    dev = new.developer
    if old.developer.passwordless and not dev.passwordless and dev.name not in given.passwords:
        out.append(model.Problem("users", f"{dev.name} needs a password to stop logging in "
                                          "without one"))  # fmt: skip
    if new.root == "password" and old.root != "password" and "root" not in given.passwords:
        out.append(model.Problem("root", "unlocking root needs a root password"))
    if (given.new_passphrase or (new.recovery_key and not old.recovery_key)) and not (
        given.passphrase
    ):
        out.append(model.Problem("passphrase", "the current disk passphrase is needed"))
    keyless = [s for s in new.wifi if s not in old.wifi and s not in given.wifi]
    out += [model.Problem("wifi", f"{s!r} needs its key") for s in keyless]
    return out


def live(step: Step) -> Step:
    """A creation step for the running system: no chroot, and paths under / instead of MNT."""
    argv = step.argv[len(CHROOT) :] if step.argv[: len(CHROOT)] == CHROOT else step.argv
    argv = tuple("/" if a == MNT else a.replace(f"{MNT}/", "/") for a in argv)
    return replace(step, argv=argv)


def _packages(c: model.StickConfig, s: workloads.Selection) -> set[str]:
    k = c.tuning.kernel
    unlock = {"mkinitcpio-systemd-tool", "dropbear"} if c.remote_unlock else set()
    return set(s.packages) | {k, f"{k}-headers"} | unlock


def _services(c: model.StickConfig, s: workloads.Selection) -> list[str]:
    extra = ["scx.service"] if c.tuning.scheduler != "eevdf" else []
    return [*s.services, *extra, *(["wraithdock-nightly-update.timer"] * c.nightly_updates)]


def named(names: Iterable[str], most: int = 6) -> str:
    """A list for a summary line: the first few, then how many more."""
    shown = list(names)
    more = len(shown) - most
    return ", ".join(shown[:most]) + (f" and {more} more" if more > 0 else "")


def _files(steps: Iterable[Step]) -> dict[str, Step]:
    return {s.file: s for s in steps if s.file}


UNLOCK_WIFI = "etc/wraithdock/boot-unlock-wifi"  # IMG-50, as node/unlock.py keeps it


def wifi_file(ssid: str) -> str:
    """One keyfile per network, named by a digest: a network name may hold any printable byte."""
    return (
        f"{WIFI_DIR}/wraithdock-wifi-{hashlib.sha256(ssid.encode()).hexdigest()[:12]}.nmconnection"
    )


def retune_fstab(text: str, tuning: model.Tuning) -> str:
    """The node's fstab with the /tmp and swapfile lines of `tuning`; every other line, the UUIDs
    the creation wrote included, stays as it is."""
    keep = [
        line
        for line in text.splitlines()
        if not re.match(r"^tmpfs\s+/tmp\s", line) and not line.startswith("/swap/swapfile ")
    ]
    rows = [line for line in keep if not re.search(r"\s/swap\s", line)]
    swap_volume = [line for line in keep if re.search(r"\s/swap\s", line)]
    swapfile = tuning.swap == "zram+swapfile"
    if swapfile and not swap_volume:
        root = next((line for line in keep if re.search(r"\s/\s.*subvol=@(,|\s)", line)), "")
        if root:
            swap_volume = [root.replace(" / ", " /swap ", 1).replace("subvol=@", "subvol=@swap")]
    rows += swap_volume if swapfile else []
    if tuning.tmp == "tmpfs":
        rows.append(
            f"tmpfs /tmp tmpfs size={round(tuning.tmp_fraction * 100)}%,mode=1777,nosuid,nodev 0 0"
        )
    if tuning.swap == "zram+swapfile":
        rows.append("/swap/swapfile none swap defaults,pri=10 0 0")
    return "\n".join(rows) + "\n"


def source_steps(specs: list[str], repositories: tuple[str, ...], where: str) -> list[Step]:
    """Build in a clean chroot (`sources.build`, PROF-16) and install with pacman -U. "{root}"
    is the system's root when the steps run: / on a node, the mount point for a stick."""
    install = Step(
        f"install {named(specs)} built from source",
        ("sh", "-c", f"exec pacman -U --needed --noconfirm {STAGED}/*.pkg.tar.*"),
    )
    if where == "sent":  # staged by `configure.apply` from the request
        return [install]
    conf = "{root}/" + BUILD_CONF
    return [
        Step(
            "tools to build from source",
            ("pacman", "-S", "--needed", "--noconfirm", "devtools", "git"),
            running=True,
        ),  # fmt: skip
        Step("pacman for the builds", file=BUILD_CONF, content=build.pacman_conf("", repositories)),
        Step("no packages of earlier builds", ("rm", "-rf", STAGED)),
        *[
            Step(f"build {spec} from source", (*SELF, "build-source", spec, "{root}", conf))
            for spec in specs
        ],  # fmt: skip
        install,
    ]


def plan(
    old: model.StickConfig,
    new: model.StickConfig,
    given: Given,
    fstab: str = "",
    catalog: Mapping[str, workloads.Workload] | None = None,
    sources: str = "here",
) -> Plan:
    """Every step that takes a node configured as `old` to `new`, in an order that never leaves
    it without what a later step needs: secrets and packages first, removals last."""
    catalog = catalog if catalog is not None else workloads.catalog()
    so, sn = workloads.resolve(old, catalog), workloads.resolve(new, catalog)
    t0, t1 = old.tuning, new.tuning
    dev = new.developer.name
    out = Plan()
    write: dict[str, str] = {}
    run: list[Step] = []
    initramfs = False

    # -- the disk ---------------------------------------------------------------------------------
    if given.new_passphrase:
        out.steps.append(
            Step(
                "change the disk passphrase",
                (*DISK_TOOL, "disk-passphrase", DISK),
                stdin="rekey",
                outside=True,
            )
        )
    now = "new-passphrase" if given.new_passphrase else "passphrase"
    if new.recovery_key and not old.recovery_key:
        out.steps.append(
            Step(
                "add a recovery key (systemd-cryptenroll)",
                ("systemd-cryptenroll", "--unlock-key-file=/dev/stdin", "--recovery-key", DISK),
                stdin=now,
                show="LUKS recovery key (write it down, shown once)",
                outside=True,
            )
        )
    if old.recovery_key and not new.recovery_key:
        out.steps.append(
            Step(
                "wipe the recovery key",
                ("systemd-cryptenroll", "--wipe-slot=recovery", DISK),
                outside=True,
            )
        )

    # -- packages ---------------------------------------------------------------------------------
    have, want = _packages(old, so), _packages(new, sn)
    if add := sorted(want - have):
        out.steps.append(
            Step(
                f"install {named(add)} (pacman -Syu: Arch upgrades as a whole)",
                ("pacman", "-Syu", "--needed", "--noconfirm", *add),
            )
        )
    kernels = {k for k in model.KERNELS} | {f"{k}-headers" for k in model.KERNELS}
    drop = sorted(set(so.packages) - want - kernels)
    if built := sorted(set(sn.aur) - set(so.aur)):
        out.sources = built
        out.steps += source_steps(built, sn.repositories, sources)

    # -- files ------------------------------------------------------------------------------------
    if (old.locale, old.keymap) != (new.locale, new.keymap):
        files = build.system_files(new, build.Ids(), build.Target("", 0, False))
        for name in ("etc/locale.gen", "etc/locale.conf", "etc/vconsole.conf"):
            if (
                files[name]
                != build.system_files(old, build.Ids(), build.Target("", 0, False))[name]
            ):
                write[name] = files[name]
        if old.keymap != new.keymap:
            write |= build.keyboard_files(new.keymap)
            initramfs = True  # sd-vconsole: the passphrase prompt types with the new keymap
            out.notes.append(f"keymap {new.keymap}: the console and the unlock prompt {REBOOT}, "
                             "desktop sessions at the next login")  # fmt: skip
        if old.locale != new.locale:
            run.append(Step("locales", ("locale-gen",)))
            out.notes.append(f"language {new.locale}: at the next login")
    if old.timezone != new.timezone:
        run.append(
            Step(
                f"time zone {new.timezone}",
                ("ln", "-sf", f"/usr/share/zoneinfo/{new.timezone}", "/etc/localtime"),
            )
        )
    old_tuning, new_tuning = build.tuning_files(old), build.tuning_files(new)
    write |= {k: v for k, v in new_tuning.items() if old_tuning.get(k) != v}
    gone = [k for k in old_tuning if k not in new_tuning]
    if fstab and (t0.tmp, t0.swap, t0.swapfile_gib, t0.tmp_fraction) != (
        t1.tmp,
        t1.swap,
        t1.swapfile_gib,
        t1.tmp_fraction,
    ):
        write["etc/fstab"] = retune_fstab(fstab, t1)
    if (t0.swap, t0.zram_fraction, t0.zram_cap_gib, t0.zram_algorithm) != (
        t1.swap,
        t1.zram_fraction,
        t1.zram_cap_gib,
        t1.zram_algorithm,
    ):
        out.notes.append(f"swap {t1.swap}: {REBOOT}")
    if t1.swap == "zram+swapfile" and t0.swap != "zram+swapfile":
        run.append(
            Step(
                "swapfile on @swap",
                (
                    "sh",
                    "-c",
                    'mountpoint -q /swap || mount /swap; exec "$@"',
                    "sh",
                    "btrfs",
                    "filesystem",
                    "mkswapfile",
                    "--size",
                    f"{t1.swapfile_gib}g",
                    "/swap/swapfile",
                )
                if t1.swapfile_gib
                else ("sh", "-c", AUTO_SWAPFILE),
            )  # fmt: skip
        )
    if t0.swap == "zram+swapfile" and t1.swap != "zram+swapfile":
        run.append(
            Step(
                "remove the swapfile",
                ("sh", "-c", "swapoff /swap/swapfile 2>/dev/null; rm -f /swap/swapfile"),
            )
        )
    if t0.tmp != t1.tmp:
        verb = "mask" if t1.tmp == "disk" else "unmask"
        where = f"/tmp on {t1.tmp}"  # noqa: S108 - a label
        run.append(Step(where, ("systemctl", verb, "tmp.mount")))
        out.notes.append(f"{where}: {REBOOT}")
    if t0.governor != t1.governor:
        run.append(
            Step(
                f"CPU governor {t1.governor}",
                ("systemd-tmpfiles", "--create", "/etc/tmpfiles.d/wraithdock-governor.conf"),
                running=True,
            )
        )
    if t0.io_scheduler != t1.io_scheduler:
        rules = "/etc/udev/rules.d/60-wraithdock-disks.rules"
        run.append(
            Step(
                f"I/O scheduler {t1.io_scheduler}",
                (
                    "sed",
                    "-i",
                    "-E",
                    f's|ATTR\\{{queue/scheduler\\}}="[^"]*"|ATTR{{queue/scheduler}}="{t1.io_scheduler}"|',
                    rules,
                ),
            )  # fmt: skip
        )
        out.notes.append(f"I/O scheduler {t1.io_scheduler}: {REBOOT}")
    if t0.scheduler != t1.scheduler and t0.scheduler != "eevdf" and t1.scheduler != "eevdf":
        run.append(
            Step(
                f"CPU scheduler {t1.scheduler}",
                ("systemctl", "restart", "scx.service"),
                running=True,
            )
        )
    hibernate = t1.swap == "zram+swapfile"
    if t0.kernel != t1.kernel or (t0.swap == "zram+swapfile") != hibernate:
        run.append(
            Step(
                f"the boot menu for {t1.kernel}",
                (
                    *SELF,
                    "boot-theme",
                    "/",
                    "--hostname",
                    new.hostname,
                    "--kernel",
                    t1.kernel,
                    "--options",
                    OPTIONS,
                    *(("--hibernate",) if hibernate else ()),
                ),
            )  # fmt: skip
        )
    if t0.kernel != t1.kernel:
        out.notes.append(f"kernel {t1.kernel}: {REBOOT}; {t0.kernel} stays installed")

    # -- users ------------------------------------------------------------------------------------
    if old.developer.ssh_keys != new.developer.ssh_keys:
        keys = new.developer.ssh_keys
        write[f"home/{dev}/.ssh/authorized_keys"] = "\n".join(keys) + ("\n" if keys else "")
        run.append(Step(f"own ~{dev}/.ssh", ("chown", "-R", f"{dev}:{dev}", f"/home/{dev}/.ssh")))
    if given.passwords & {dev, "root"}:
        run.append(Step("passwords (yescrypt via chpasswd)", ("chpasswd",), stdin="chpasswd"))
    if new.developer.passwordless and not old.developer.passwordless:
        run.append(Step(f"no password for {dev}", ("passwd", "--delete", dev)))
    if new.root == "locked" and old.root != "locked":
        run.append(Step("lock root", ("passwd", "--lock", "root")))
    joined = "containers" in new.workloads and "containers" not in old.workloads
    if joined and not new.docker_rootless:  # PROF-07: the docker group the package just created
        run.append(Step(f"{dev} may use Docker", ("gpasswd", "-a", dev, "docker")))

    # -- Wi-Fi ------------------------------------------------------------------------------------
    for ssid in old.wifi:
        if ssid not in new.wifi or ssid in given.wifi:
            run.append(
                Step(
                    f"forget Wi-Fi {ssid}",
                    (
                        "sh",
                        "-c",
                        'nmcli connection delete id "$1" >/dev/null 2>&1; rm -f "$2"',
                        "sh",
                        ssid,
                        "/" + wifi_file(ssid),
                    ),
                )  # fmt: skip
            )
    for ssid in new.wifi:
        if ssid in given.wifi:  # IMG-15: the key arrives on stdin, never in the plan
            run.append(
                Step(
                    f"Wi-Fi {ssid}",
                    ("install", "-D", "-m", "600", "/dev/stdin", "/" + wifi_file(ssid)),
                    stdin=f"wifi:{ssid}",
                )
            )
    if any(s.argv[:1] in (("install",), ("sh",)) and "Wi-Fi" in s.what for s in run):
        run.append(
            Step(
                "NetworkManager reads the networks",
                ("nmcli", "connection", "reload"),
                running=True,
            )
        )

    # -- remote unlock ----------------------------------------------------------------------------
    if old.remote_unlock != new.remote_unlock:
        initramfs = True
        write["etc/mkinitcpio.conf"] = build.mkinitcpio(new)
        if new.remote_unlock:
            run.append(
                Step(
                    "remote unlock in the initramfs (IMG-32)", (NODE, "unlock-setup", "--root", "/")
                )
            )
        else:
            run.append(
                Step(
                    "no remote unlock",
                    (
                        "systemctl",
                        "disable",
                        "wraithdock-unlock.service",
                        "wraithdock-unlock-wifi.service",
                        "wraithdock-unlock-keys.path",
                    ),
                )  # fmt: skip
            )
        out.notes.append(f"remote unlock {'on' if new.remote_unlock else 'off'}: {REBOOT}")
    turned_on = new.remote_unlock and not old.remote_unlock
    if new.remote_unlock and (turned_on or set(old.unlock_wifi) != set(new.unlock_wifi)):
        initramfs = True  # IMG-50: only the ticked networks' keys go into the initramfs
        ticked = (s.encode().hex() for s in new.unlock_wifi)
        run.append(
            Step(
                "Wi-Fi for boot unlock (IMG-50)",
                (NODE, "unlock-wifi", "--root", "/", "--allow-hex", *ticked),
            )
        )

    # -- what the workloads bring -----------------------------------------------------------------
    for asset in sn.assets:
        if asset not in so.assets:
            run.append(
                live(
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
                    )  # fmt: skip
                )
            )
    if sn.mcp != so.mcp:
        write["usr/share/wraithdock/agents/mcp.json"] = (
            json.dumps({"schema": 1, "servers": sn.mcp}) + "\n"
        )
    for wid, text in sn.skills.items():
        if so.skills.get(wid) != text:
            write[f"usr/share/wraithdock/agents/skills/wraithdock-{wid}/SKILL.md"] = text
    gone_skills = [f"/usr/share/wraithdock/agents/skills/wraithdock-{w}" for w in so.skills
                   if w not in sn.skills]  # fmt: skip
    if sn.remote_args != so.remote_args:  # NODE-11
        write[build.REMOTE_ARGS] = build.remote_args_json(sn.remote_args)
    apps0 = build.terminal_app_files(so.terminal_apps)  # PROF-30
    apps1 = build.terminal_app_files(sn.terminal_apps)
    write |= {path: entry[1] for path, entry in apps1.items() if apps0.get(path) != entry}
    gone += [path for path in apps0 if path not in apps1]
    if sn.first_boot != so.first_boot:
        write["usr/share/wraithdock/first-boot.json"] = json.dumps(sn.first_boot) + "\n"
        run.append(
            Step(
                f"{dev}'s tools install at the next login",
                ("rm", "-f", f"/home/{dev}/.local/state/wraithdock/first-boot.done"),
            )
        )
        out.notes.append("the agents and tools of new workloads: at the next login")
    if new.nightly_updates and not old.nightly_updates:
        write |= build.nightly_units(dev)

    # -- the desktop ------------------------------------------------------------------------------
    desk0 = (old.desktop_session, old.display_manager, old.autologin, dev)
    desk1 = (new.desktop_session, new.display_manager, new.autologin, dev)
    autologin_files = {s.file for m in model.DISPLAY_MANAGERS for s in build.autologin(m, dev, "x")}
    if desk0 != desk1:
        session = _files(map(live, build.default_session(new))) if new.desktop_session else {}
        for path in sorted(autologin_files - set(session)):
            gone.append(path)
        if not new.desktop_session:
            gone.append("etc/xdg/autostart/wraithdock-desktop.desktop")
        write |= {p: s.content for p, s in session.items()}
        run += (
            [live(s) for s in build.default_session(new) if not s.file]
            if new.desktop_session
            else []
        )
        if new.desktop_session == "tilewin":
            run.append(live(build.tilewin_power_defaults(dev)))
        out.notes.append(f"desktop session {new.desktop_session or 'none'}: {REBOOT}")

    out.steps += [
        Step(
            f"write /{name}",
            file=name,
            content=text,
            mode=0o600 if name.endswith("authorized_keys") else 0o644,
        )
        for name, text in write.items()
    ]
    out.steps += run

    # -- services, then what goes ----------------------------------------------------------------
    on, off = _services(old, so), _services(new, sn)
    managers = set(model.DISPLAY_MANAGERS)
    start = [s for s in off if s not in on]
    stop = [s for s in on if s not in off]
    if now_on := [s for s in start if s not in managers]:
        out.steps.append(Step(f"start {named(now_on)}", ("systemctl", "enable", "--now", *now_on)))
    if later_on := [s for s in start if s in managers]:  # never under the running session
        out.steps.append(Step("the display manager", ("systemctl", "enable", *later_on)))
    if now_off := [s for s in stop if s not in managers]:
        out.steps.append(
            Step(f"stop {named(now_off)}", ("systemctl", "disable", "--now", *now_off))
        )
    if later_off := [s for s in stop if s in managers]:
        out.steps.append(Step("the old display manager", ("systemctl", "disable", *later_off)))
    newly_off = [s for s in sn.services_disabled if s not in so.services_disabled]
    if newly_off:
        out.steps.append(
            Step(
                "server services stay off (PROF-19)", ("systemctl", "disable", "--now", *newly_off)
            )
        )
    if drop:
        out.steps.append(
            Step(
                f"remove {named(drop)} unless something else needs them",
                (
                    "sh",
                    "-c",
                    'set -- $(pacman -Qq "$@" 2>/dev/null)\n'
                    '[ $# -eq 0 ] || pacman -Rsu --noconfirm "$@"',
                    "sh",
                    *drop,
                ),
            )  # fmt: skip
        )
    if old.nightly_updates and not new.nightly_updates:
        gone += list(build.nightly_units(dev))
    if gone or gone_skills:
        out.steps.append(
            Step(
                "remove what is no longer chosen",
                ("rm", "-rf", *("/" + g for g in gone), *gone_skills),
            )  # fmt: skip
        )
    if initramfs or t0.kernel != t1.kernel:
        out.steps.append(Step("initramfs", ("mkinitcpio", "-P")))
    return out


def for_stick(steps: Iterable[Step]) -> list[Step]:
    """The node's plan for a stick that is not running: its system in a chroot at MNT, the disk
    and the boot menu from the builder, and nothing that needs the system to be up."""
    out = []
    for s in steps:
        if s.running:
            continue
        if s.file or s.outside:
            out.append(s)
        elif s.argv[: len(SELF)] == SELF:  # the builder's own helpers, given the stick's root
            out.append(replace(s, argv=tuple(MNT if a == "/" else a for a in s.argv), outside=True))
        else:  # a stopped system starts what is enabled at its next boot
            out.append(replace(s, argv=(*CHROOT, *(a for a in s.argv if a != "--now"))))
    return out


def feeds(new: model.StickConfig, s: Secrets) -> dict[str, Callable[[], bytes]]:
    """The secrets as the steps read them: the creation's, and the two a running disk needs."""
    out = build.feeds(replace(new, wifi=tuple(s.wifi)), s)

    def chpasswd() -> bytes:
        return b"".join(n.encode() + b":" + p.reveal() + b"\n" for n, p in s.passwords.items())

    def rekey() -> bytes:
        if s.passphrase is None or s.new_passphrase is None:
            raise RuntimeError("the current and the new disk passphrase are needed")
        old, new_ = s.passphrase.reveal(), s.new_passphrase.reveal()
        return len(old).to_bytes(4, "big") + old + len(new_).to_bytes(4, "big") + new_

    def new_passphrase() -> bytes:
        if s.new_passphrase is None:
            raise RuntimeError("no new disk passphrase given")
        return s.new_passphrase.reveal()

    return out | {"chpasswd": chpasswd, "rekey": rekey, "new-passphrase": new_passphrase}


def current(root: Path = Path("/")) -> model.StickConfig | None:
    """The node's profile as the last creation or change left it, if it has one."""
    path = root / PROFILE
    return model.load(path) if path.exists() else None


def _read(root: Path, name: str) -> str:
    try:
        return (root / name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):  # absent, or root's alone while the user asks
        return ""


def _value(text: str, key: str) -> str:
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == key:
            return v.strip().strip('"')
    return ""


def _enabled(root: Path, unit: str) -> bool:
    return any((root / "etc/systemd/system").glob(f"*.wants/{unit}"))


def derive(
    root: Path,
    user: str,
    hostname: str,
    networks: Iterable[str] | None = None,
    catalog: Mapping[str, workloads.Workload] | None = None,
) -> model.StickConfig:
    """The profile of a node created before nodes kept one: read back from the files a creation
    writes. What only root may read counts as unchanged-by-default (root locked, no recovery key),
    which is safe because a change is always taken against what was shown (IMG-45)."""
    catalog = catalog if catalog is not None else workloads.catalog()
    shadow = {
        line.split(":")[0]: line.split(":")[1]
        for line in _read(root, "etc/shadow").splitlines()
        if line.count(":") >= 2
    }
    groups = tuple(
        line.split(":")[0]
        for line in _read(root, "etc/group").splitlines()
        if user in line.rsplit(":", 1)[-1].split(",") and line.split(":")[0] != "wheel"
    )
    keys = _read(root, f"home/{user}/.ssh/authorized_keys").splitlines()
    developer = model.User(
        user,
        ("wheel", *groups),
        tuple(k.strip() for k in keys if k.strip() and not k.startswith("#")),
        passwordless=shadow.get(user) == "",
    )
    fstab = _read(root, "etc/fstab")
    zram = _read(root, "etc/systemd/zram-generator.conf")
    size = re.search(r"ram \* ([0-9.]+), (\d+)\)", zram)
    swapfile = "/swap/swapfile " in fstab
    gib = 0
    if swapfile:
        try:
            gib = max(1, round((root / "swap/swapfile").stat().st_size / 2**30))
        except OSError:
            gib = 8
    tmpfs = re.search(r"^tmpfs\s+/tmp\s.*size=(\d+)%", fstab, re.M)
    sysctl = _read(root, "etc/sysctl.d/90-wraithdock-swap.conf").replace(".", "_")
    governor = re.search(r"- (\w+)\s*$", _read(root, "etc/tmpfiles.d/wraithdock-governor.conf"))
    io = re.search(
        r'queue/scheduler\}="([^"]+)"', _read(root, "etc/udev/rules.d/60-wraithdock-disks.rules")
    )
    loader = re.search(r"loader /vmlinuz-(\S+)", _read(root, "boot/EFI/BOOT/refind.conf"))
    t = model.Tuning(
        swap="none" if "[zram0]" not in zram else "zram+swapfile" if swapfile else "zram",
        swapfile_gib=gib,
        zram_fraction=float(size.group(1)) if size else 0.5,
        zram_cap_gib=int(size.group(2)) // 1024 if size else 8,
        zram_algorithm=_value(zram, "compression-algorithm") or "zstd",
        swappiness=int(_value(sysctl, "vm_swappiness") or 180),
        page_cluster=int(_value(sysctl, "vm_page-cluster") or 0),
        tmp="tmpfs" if tmpfs else "disk",
        tmp_fraction=int(tmpfs.group(1)) / 100 if tmpfs else 0.5,
        scheduler=_value(_read(root, "etc/default/scx"), "SCX_SCHEDULER") or "eevdf",
        governor=governor.group(1) if governor else "schedutil",
        io_scheduler=io.group(1) if io else "mq-deadline",
        kernel=loader.group(1) if loader else "linux",
    )
    preset = next(
        (
            n
            for n, (_, p) in model.PRESETS.items()
            if replace(p, preset="") == replace(t, preset="")
        ),
        "balanced",
    )
    manifest = _read(root, "var/lib/wraithdock/manifest.json")
    chosen = tuple(json.loads(manifest).get("selected_workloads", [])) if manifest else ()
    chosen = tuple(w for w in chosen if w in catalog) or ("core",)
    autologin = {
        "sddm": _read(root, "etc/sddm.conf.d/20-wraithdock-autologin.conf"),
        "gdm": _read(root, "etc/gdm/custom.conf"),
        "lightdm": _read(root, "etc/lightdm/lightdm.conf.d/20-wraithdock-autologin.conf"),
    }
    try:
        manager = (root / "etc/systemd/system/display-manager.service").readlink().stem
    except OSError:
        manager = ""
    remembered = _value(_read(root, f"var/lib/AccountsService/users/{user}"), "Session")
    remembered = remembered or _value(autologin.get(manager, ""), "Session").removesuffix(
        ".desktop"
    )
    session = next(
        (k for k, s in workloads.SESSIONS.items() if s.file.endswith(f"/{remembered}.desktop")), ""
    )
    if wifi := networks:
        found = tuple(wifi)
    else:
        found = tuple(
            _value(_read(root, str(p.relative_to(root))), "ssid")
            for p in sorted((root / WIFI_DIR).glob("*.nmconnection"))
            if "type=wifi" in _read(root, str(p.relative_to(root)))
        )
    config = model.StickConfig(
        hostname=hostname,
        users=(developer,),
        root="locked" if shadow.get("root", "!").startswith(("!", "*")) else "password",
        locale=_value(_read(root, "etc/locale.conf"), "LANG") or "en_US.UTF-8",
        keymap=_value(_read(root, "etc/vconsole.conf"), "KEYMAP") or "us",
        timezone=str(_link(root / "etc/localtime")).partition("zoneinfo/")[2] or "UTC",
        wifi=tuple(n for n in found if n),
        unlock_wifi=tuple(
            n for n in found if n and n.encode().hex() in _read(root, f"{UNLOCK_WIFI}").split()
        ),
        workloads=chosen,
        tuning=replace(t, preset=preset),
        remote_unlock=_enabled(root, "wraithdock-unlock.service"),
        docker_rootless=(root / "etc/profile.d/docker-rootless.sh").exists(),
        desktop_session=session if "desktop" in chosen else "",
        display_manager=manager if manager in model.DISPLAY_MANAGERS else "sddm",
        autologin=bool(autologin.get(manager, "").strip()),
        nightly_updates=_enabled(root, "wraithdock-nightly-update.timer"),
    )
    offered = {s for w in chosen for s in catalog[w].services_disabled}
    started = tuple(s for s in sorted(offered) if _enabled(root, f"{s}.service"))
    config = replace(config, start_services=started)
    try:  # what is installed was accepted when it was chosen (PROF-21)
        accepted = tuple(sorted(workloads.resolve(config, catalog).licences))
    except ValueError:
        accepted = ()
    return replace(config, accepted_licences=accepted)


def _link(path: Path) -> Path:
    try:
        return path.readlink()
    except OSError:
        return Path()
