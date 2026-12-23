"""The wizard on a running node or an existing stick (IMG-45..47): only what changed, live."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

from wraithdock.stick import build, model, reconfigure
from wraithdock.stick.build import CHROOT, MNT
from wraithdock.stick.reconfigure import Given
from wraithdock.stick.secrets import Secret, Secrets

BASE = model.StickConfig(
    "forge",
    (model.User("dev", ("wheel",), ("ssh-ed25519 AAAA dev@laptop",)),),
    wifi=("home",),
    workloads=("core", "repositories", "remote-gui"),
    tuning=model.Tuning(swap="zram", swapfile_gib=0),  # a stick from before hibernation was default
)
FSTAB = (
    "UUID=abc / btrfs noatime,compress=zstd:3,subvol=@ 0 0\n"
    "UUID=abc /home btrfs noatime,compress=zstd:3,subvol=@home 0 0\n"
    "UUID=E2BC-0893 /boot vfat noatime,umask=0077 0 2\n"
    "tmpfs /tmp tmpfs size=50%,mode=1777,nosuid,nodev 0 0\n"
)


def argvs(p: reconfigure.Plan) -> list[tuple[str, ...]]:
    return [s.argv for s in p.steps if s.argv]


def files(p: reconfigure.Plan) -> dict[str, str]:
    return {s.file: s.content for s in p.steps if s.file}


def test_nothing_changed_is_nothing_to_do() -> None:
    p = reconfigure.plan(BASE, BASE, Given(), FSTAB)
    assert p.steps == [] and p.notes == [] and p.sources == []


def test_a_new_workload_installs_its_packages_and_starts_its_services() -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "containers"))
    p = reconfigure.plan(BASE, new, Given(), FSTAB)
    install = next(a for a in argvs(p) if a[:2] == ("pacman", "-Syu"))
    assert "docker" in install and "--noconfirm" in install
    assert ("systemctl", "enable", "--now", "docker") in argvs(p)
    assert ("gpasswd", "-a", "dev", "docker") in argvs(p)  # PROF-07: rootful, the group
    assert argvs(p).index(install) < argvs(p).index(("gpasswd", "-a", "dev", "docker"))


def test_a_dropped_workload_removes_only_what_nothing_else_wants() -> None:
    old = replace(BASE, workloads=(*BASE.workloads, "containers"))
    p = reconfigure.plan(old, BASE, Given(), FSTAB)
    remove = next(a for a in argvs(p) if a[:2] == ("sh", "-c") and "pacman -Rsu" in a[2])
    assert "docker" in remove and "openssh" not in remove
    assert ("systemctl", "disable", "--now", "docker") in argvs(p)
    assert argvs(p).index(remove) > argvs(p).index(("systemctl", "disable", "--now", "docker"))


def test_passwords_and_keys_change_only_when_given() -> None:
    keys = replace(BASE.developer, ssh_keys=("ssh-ed25519 BBBB new@desk",))
    new = replace(BASE, users=(keys,), root="password")
    p = reconfigure.plan(BASE, new, Given(passwords=frozenset({"dev", "root"})), FSTAB)
    assert ("chpasswd",) in argvs(p)
    step = next(s for s in p.steps if s.file == "home/dev/.ssh/authorized_keys")
    assert step.content == "ssh-ed25519 BBBB new@desk\n" and step.mode == 0o600
    assert ("chown", "-R", "dev:dev", "/home/dev/.ssh") in argvs(p)
    back = reconfigure.plan(new, BASE, Given(), FSTAB)
    assert ("passwd", "--lock", "root") in argvs(back) and ("chpasswd",) not in argvs(back)


def test_what_only_a_new_stick_can_change_is_a_problem_not_a_silent_skip() -> None:
    renamed = replace(BASE, hostname="anvil", archive_date="2026/01/01")
    found = {p.field for p in reconfigure.problems(BASE, renamed, Given())}
    assert {"hostname", "archive_date"} <= found
    user = replace(BASE, users=(replace(BASE.developer, name="ops"),))
    assert any("renamed" in p.message for p in reconfigure.problems(BASE, user, Given()))
    rekey = reconfigure.problems(BASE, BASE, Given(new_passphrase=True))
    assert [p.field for p in rekey] == ["passphrase"]  # the current one opens the slot
    assert not reconfigure.problems(BASE, BASE, Given(passphrase=True, new_passphrase=True))
    wifi = replace(BASE, wifi=("home", "office"))
    assert [p.message for p in reconfigure.problems(BASE, wifi, Given())] == [
        "'office' needs its key"
    ]


def test_the_disk_changes_through_stdin_and_outside_the_system() -> None:
    new = replace(BASE, recovery_key=True)
    p = reconfigure.plan(BASE, new, Given(passphrase=True, new_passphrase=True), FSTAB)
    rekey, recovery = p.steps[0], p.steps[1]
    assert rekey.argv[-2:] == ("disk-passphrase", reconfigure.DISK) and rekey.stdin == "rekey"
    assert recovery.stdin == "new-passphrase" and recovery.show and recovery.outside
    held = Secrets(Secret("old one"), new_passphrase=Secret("new one"))
    framed = reconfigure.feeds(new, held)["rekey"]()
    assert framed == b"\0\0\0\x07old one\0\0\0\x07new one"


def test_wifi_keys_go_to_a_root_only_file_through_stdin() -> None:
    new = replace(BASE, wifi=("office",))
    p = reconfigure.plan(BASE, new, Given(wifi=frozenset({"office"})), FSTAB)
    add = next(s for s in p.steps if s.what == "Wi-Fi office")
    assert add.argv[:4] == ("install", "-D", "-m", "600") and add.stdin == "wifi:office"
    forget = next(s for s in p.steps if s.what == "forget Wi-Fi home")
    assert forget.argv[4] == "home"  # the name is data after the script, never inside it
    assert any(s.running and s.argv[0] == "nmcli" for s in p.steps)
    key = reconfigure.feeds(new, Secrets(wifi={"office": Secret("k3y")}))["wifi:office"]()
    assert b"ssid=office" in key and b"psk=k3y" in key


def test_tuning_rewrites_its_files_and_fstab_keeps_the_uuids() -> None:
    new = model.with_preset(BASE, "memory-hungry")
    p = reconfigure.plan(BASE, new, Given(), FSTAB)
    fstab = files(p)["etc/fstab"]
    assert "UUID=abc /swap btrfs noatime,compress=zstd:3,subvol=@swap 0 0" in fstab
    assert "/swap/swapfile none swap defaults,pri=10 0 0" in fstab
    assert "UUID=E2BC-0893 /boot" in fstab and "tmpfs /tmp" in fstab
    create_swap = next(i for i, step in enumerate(p.steps) if "mkswapfile" in step.argv)
    boot_menu = next(i for i, step in enumerate(p.steps) if "boot-theme" in step.argv)
    assert create_swap < boot_menu and "--hibernate" in p.steps[boot_menu].argv
    assert "zram-size = min(ram * 0.5, 16384)" in files(p)["etc/systemd/zram-generator.conf"]
    assert any("swap zram+swapfile" in n for n in p.notes)
    back = reconfigure.plan(new, BASE, Given(), fstab)
    assert "/swap/swapfile" not in files(back)["etc/fstab"]
    assert "--hibernate" not in next(s.argv for s in back.steps if "boot-theme" in s.argv)
    disk = replace(BASE, tuning=replace(BASE.tuning, tmp="disk"))
    p = reconfigure.plan(BASE, disk, Given(), FSTAB)
    assert "tmpfs /tmp" not in files(p)["etc/fstab"]
    assert ("systemctl", "mask", "tmp.mount") in argvs(p)


def test_a_new_kernel_is_installed_and_the_boot_menu_follows() -> None:
    new = model.with_preset(BASE, "low-latency-gui")
    p = reconfigure.plan(BASE, new, Given(), FSTAB)
    install = next(a for a in argvs(p) if a[:2] == ("pacman", "-Syu"))
    assert {"linux-zen", "linux-zen-headers", "scx-scheds"} & set(install) >= {"linux-zen"}
    theme = next(s for s in p.steps if "boot-theme" in s.argv)
    at = theme.argv.index("--options")
    assert theme.argv[at + 1] == reconfigure.OPTIONS and "linux-zen" in theme.argv
    assert ("systemctl", "enable", "--now", "scx.service") in argvs(p)
    assert argvs(p)[-1] == ("mkinitcpio", "-P")
    assert not any("linux" in a for a in argvs(p) if "pacman -Rs" in " ".join(a))


def test_the_desktop_session_never_stops_the_running_greeter() -> None:
    old = replace(BASE, workloads=(*BASE.workloads, "desktop"), desktop_session="xfce")
    new = replace(old, display_manager="gdm")
    p = reconfigure.plan(old, new, Given(), FSTAB)
    assert ("systemctl", "enable", "gdm") in argvs(p)
    assert ("systemctl", "disable", "sddm") in argvs(p)
    assert "etc/gdm/custom.conf" in files(p)
    gone = next(a for a in argvs(p) if a[:2] == ("rm", "-rf"))
    assert "/etc/sddm.conf.d/20-wraithdock-autologin.conf" in gone


def test_the_same_plan_runs_on_a_stick_in_a_chroot() -> None:
    new = replace(model.with_preset(BASE, "low-latency-gui"), wifi=("office",), recovery_key=True)
    given = Given(wifi=frozenset({"office"}), passphrase=True)
    steps = reconfigure.for_stick(reconfigure.plan(BASE, new, given, FSTAB).steps)
    assert not any(s.running for s in steps)
    assert not any(s.argv and s.argv[0] == "nmcli" for s in steps)
    inside = [s.argv for s in steps if s.argv and not s.outside]
    assert all(a[: len(CHROOT)] == CHROOT and "--now" not in a for a in inside)
    theme = next(s for s in steps if "boot-theme" in s.argv)
    assert theme.outside and MNT in theme.argv and "/" not in theme.argv
    assert next(s for s in steps if s.show).argv[0] == "systemd-cryptenroll"


def test_the_profile_is_read_back_from_a_node_created_before_profiles(tmp_path: Path) -> None:
    def put(name: str, text: str) -> None:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)

    put("etc/locale.conf", "LANG=de_DE.UTF-8\n")
    put("etc/vconsole.conf", "KEYMAP=de\n")
    (tmp_path / "etc/localtime").symlink_to("/usr/share/zoneinfo/Europe/Berlin")
    put("etc/group", "wheel:x:998:developer\ndocker:x:970:developer\n")
    put("etc/fstab", FSTAB.replace("tmpfs /tmp", "#") + "/swap/swapfile none swap defaults 0 0\n")
    put("swap/swapfile", "")
    put("etc/systemd/zram-generator.conf", "[zram0]\nzram-size = min(ram * 0.5, 16384)\n")
    put("boot/EFI/BOOT/refind.conf", "menuentry x {\n    loader /vmlinuz-linux-zen\n}\n")
    put("var/lib/wraithdock/manifest.json", '{"selected_workloads": ["core", "containers"]}')
    put("etc/sddm.conf.d/20-wraithdock-autologin.conf", "[Autologin]\nUser=developer\n")
    put("etc/systemd/system/timers.target.wants/wraithdock-nightly-update.timer", "")
    put("etc/systemd/system/sysinit.target.wants/wraithdock-unlock.service", "")
    put("home/developer/.ssh/authorized_keys", "ssh-ed25519 AAAA a@b\n")
    put("etc/wraithdock/boot-unlock-wifi", b"home".hex() + "\n" + b"gone".hex() + "\n")
    c = reconfigure.derive(tmp_path, "developer", "anvil", networks=["home"])
    assert c.unlock_wifi == ("home",)  # IMG-50: the ticks the node has, of networks it knows
    assert (c.hostname, c.locale, c.keymap, c.timezone) == (
        "anvil", "de_DE.UTF-8", "de", "Europe/Berlin"
    )  # fmt: skip
    assert c.developer.groups == ("wheel", "docker")
    assert c.developer.ssh_keys == ("ssh-ed25519 AAAA a@b",)
    assert (c.tuning.swap, c.tuning.swapfile_gib, c.tuning.zram_cap_gib) == ("zram+swapfile", 1, 16)
    assert (c.tuning.tmp, c.tuning.kernel) == ("disk", "linux-zen")
    assert c.workloads == ("core", "containers") and c.wifi == ("home",)
    assert c.nightly_updates and c.remote_unlock and c.root == "locked"
    assert not model.validate(c)
    assert reconfigure.plan(c, c, Given(), FSTAB).steps == []


def test_live_steps_drop_the_build_mount_and_the_chroot() -> None:
    step = build.Step("x", (*CHROOT, "useradd", f"{MNT}/home/dev", MNT))
    assert reconfigure.live(step).argv == ("useradd", "/home/dev", "/")


def test_a_value_the_wizard_does_not_know_blocks_only_when_it_is_the_change() -> None:
    odd = replace(BASE, tuning=replace(BASE.tuning, scheduler="scx_cosmos"))  # set by hand
    assert not reconfigure.problems(odd, replace(odd, timezone="Europe/Vienna"), Given())
    assert reconfigure.problems(BASE, odd, Given())


def test_a_source_component_is_built_on_the_node_in_a_clean_chroot() -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "browsers"))
    p = reconfigure.plan(BASE, new, Given(), FSTAB)
    assert p.sources == ["google-chrome"]
    tools = next(s for s in p.steps if "devtools" in s.argv)
    assert tools.running  # a stick's builder has them already
    assert reconfigure.BUILD_CONF in files(p)
    builds = [a for a in argvs(p) if "build-source" in a]
    assert builds == [(*build.SELF, "build-source", "google-chrome", "{root}",
                       "{root}/" + reconfigure.BUILD_CONF)]  # fmt: skip
    install = next(a for a in argvs(p) if a[:2] == ("sh", "-c") and "pacman -U" in a[2])
    assert reconfigure.STAGED in install[2]
    assert argvs(p).index(builds[0]) < argvs(p).index(install)


def test_packages_built_on_this_machine_are_only_installed_on_the_node() -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "browsers"))
    p = reconfigure.plan(BASE, new, Given(), FSTAB, sources="sent")
    assert p.sources == ["google-chrome"]
    assert not [a for a in argvs(p) if "build-source" in a or "devtools" in a]
    assert any(a[:2] == ("sh", "-c") and "pacman -U" in a[2] for a in argvs(p))


def test_a_stick_builds_its_source_components_on_this_machine() -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "browsers"))
    steps = reconfigure.for_stick(reconfigure.plan(BASE, new, Given(), FSTAB).steps)
    assert not [s for s in steps if "devtools" in s.argv]
    built = next(s for s in steps if "build-source" in s.argv)
    assert built.outside and built.argv[: len(build.SELF)] == build.SELF
    install = next(s for s in steps if s.argv and "pacman -U" in s.argv[-1])
    assert install.argv[: len(CHROOT)] == CHROOT


def test_terminal_apps_follow_their_workload() -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "ai-agents"))
    added = reconfigure.plan(BASE, new, Given(), FSTAB)
    assert "Terminal=true" in files(added)["usr/share/applications/wraithdock-claude.desktop"]
    dropped = reconfigure.plan(new, BASE, Given(), FSTAB)
    rm = next(a for a in argvs(dropped) if a[:2] == ("rm", "-rf"))
    assert "/usr/share/applications/wraithdock-claude.desktop" in rm


def test_remote_display_arguments_follow_their_workload() -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "3d"))
    assert (
        "blender.desktop"
        in files(reconfigure.plan(BASE, new, Given(), FSTAB))[
            "usr/share/wraithdock/remote-args.json"
        ]
    )
    dropped = files(reconfigure.plan(new, BASE, Given(), FSTAB))[
        "usr/share/wraithdock/remote-args.json"
    ]
    assert json.loads(dropped) == {"schema": 1, "apps": {}}


def test_a_changed_boot_unlock_tick_rebuilds_the_initramfs() -> None:
    """IMG-50 on a running node: the choice goes to the node, which rebuilds its initramfs."""
    new = replace(BASE, wifi=("home", "office"), unlock_wifi=("office",))
    p = reconfigure.plan(replace(BASE, wifi=("home", "office")), new, Given(), FSTAB)
    (step,) = [s for s in p.steps if "boot unlock" in s.what]
    assert step.argv == (
        reconfigure.NODE, "unlock-wifi", "--root", "/", "--allow-hex", b"office".hex()
    )  # fmt: skip
    assert reconfigure.plan(new, new, Given(), FSTAB).steps == []


def test_an_automatic_swapfile_is_sized_on_the_node_from_its_root() -> None:
    """IMG-36 on a running stick: a quarter of its root filesystem, 1 to 16 GiB."""
    new = replace(BASE, tuning=model.Tuning())  # zram+swapfile, automatic size
    p = reconfigure.plan(BASE, new, Given(), FSTAB)
    (swap,) = [s for s in p.steps if "mkswapfile" in " ".join(s.argv)]
    script = swap.argv[2]
    assert "df" in script and "/swap/swapfile" in " ".join(swap.argv)
    assert "subvol=@swap" in files(p)["etc/fstab"]
    for total, want in ((8, "2g"), (24, "6g"), (200, "16g"), (2, "1g")):
        done = subprocess.run(["sh", "-c", script.replace("exec btrfs", "echo"), "sh"],
                              env={"PATH": "/usr/bin:/bin", "WD_ROOT_GIB": str(total)},
                              capture_output=True, text=True, check=True)  # fmt: skip
        assert want in done.stdout.split(), (total, done.stdout)
