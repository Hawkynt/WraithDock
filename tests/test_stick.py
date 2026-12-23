"""The stick builder's model, catalog, safety layer, secrets and plan (PRD-02, PRD-08)."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from wraithdock.stick import (
    assets,
    bootart,
    build,
    cli,
    devices,
    model,
    reconfigure,
    secrets,
    sources,
    wizard,
    workloads,
)

DEV = model.StickConfig(hostname="wd-forge", users=(model.User("dev"),))


# -- model (IMG-23, 24, 42; AC-7) ----------------------------------------------------------------


def test_default_profile_is_valid_and_round_trips(tmp_path: Path) -> None:
    config = model.with_preset(
        replace(DEV, users=(model.User("dev", ("docker",), ("ssh-ed25519 AAAA k",)),)),
        "memory-hungry",
    )
    assert model.validate(config) == []
    path = tmp_path / "p.wdstick.toml"
    model.save(config, path)
    assert model.load(path) == config


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"hostname": "-bad"}, "hostname"),
        ({"users": ()}, "users"),
        ({"users": (model.User("root"),)}, "users"),
        ({"workloads": ("rust",)}, "workloads"),
        ({"tuning": model.Tuning(swap="zram+swapfile", swapfile_gib=-1)}, "tuning.swapfile_gib"),
        ({"tuning": model.Tuning(scheduler="scx_lavd", kernel="linux-lts")}, "tuning.scheduler"),
        ({"add_packages": ("htop",), "remove_packages": ("htop",)}, "packages"),
    ],
)
def test_conflicts_are_explained_not_fixed(change: dict[str, object], field: str) -> None:
    assert field in [p.field for p in model.validate(replace(DEV, **change))]  # type: ignore[arg-type]


def test_tmpfs_without_swap_on_small_ram_is_refused() -> None:
    small = replace(DEV, tuning=model.Tuning(swap="none", swapfile_gib=0))
    assert "tuning.tmp" in [p.field for p in model.validate(small, ram_gib=2)]
    assert model.validate(small, ram_gib=16) == []


def test_profiles_never_hold_secrets_and_reject_unknown_keys() -> None:
    text = model.dumps(DEV)
    assert not re.search(r"^(password|passphrase)\b", text, re.MULTILINE)  # keys holding one
    with pytest.raises(ValueError, match="unknown profile keys: password"):
        model.loads('password = "hunter2"\n' + text)
    with pytest.raises(ValueError, match="unknown users keys: password"):
        model.loads(text + 'password = "hunter2"\n')
    with pytest.raises(ValueError, match="schema"):
        model.loads(text.replace("schema = 1", "schema = 9"))


# -- workloads (PROF-01..04, 13, 23..26) ---------------------------------------------------------


def test_catalog_loads_every_workload() -> None:
    catalog = workloads.catalog()
    assert {"core", "remote-gui", "rust", "dos-basic", "filesystems", "image"} <= set(catalog)
    assert [a.name for a in catalog["filesystems"].assets] == ["cwb", "cwb-ui"]
    assert catalog["dos-basic"].assets[0].repo == "Hawkynt/PB-Compiler"
    assert catalog["image"].assets[0].name == "pngcrushcs"
    assert "nginx" in catalog["web"].services_disabled


def test_the_stick_updates_itself_every_night_only_when_asked() -> None:
    """PROF-28: off by default; when chosen, a timer runs the full system update unattended
    (snapshot first, never a reboot) and the agents' own updates as the development user."""
    target = build.Target("x.img", 2**35, image=True)

    def files(config: model.StickConfig) -> dict[str, str]:
        steps = build.plan(config, workloads.resolve(config, workloads.catalog()), target,
                           build.Ids())  # fmt: skip
        enabled = [a for s in steps if "enable" in s.argv for a in s.argv]
        return {**{s.file: s.content for s in steps if s.file}, "enabled": " ".join(enabled)}

    assert model.StickConfig("x", (model.User("dev"),)).nightly_updates  # on unless declined
    plain = files(replace(DEV, nightly_updates=False))
    assert "etc/systemd/system/wraithdock-nightly-update.timer" not in plain
    nightly = files(replace(DEV, nightly_updates=True))
    timer = nightly["etc/systemd/system/wraithdock-nightly-update.timer"]
    assert "OnCalendar=*-*-* 03:30" in timer and "Persistent=true" in timer
    service = nightly["etc/systemd/system/wraithdock-nightly-update.service"]
    assert "ExecStart=/usr/bin/wraithdock-node update --system --unattended" in service
    assert f"runuser -u {DEV.developer.name} -- /usr/bin/wraithdock-node update --agents" in service
    assert "wraithdock-nightly-update.timer" in nightly["enabled"]
    assert model.loads(model.dumps(replace(DEV, nightly_updates=True))).nightly_updates


def test_each_workload_brings_a_skill_and_its_mcp_servers_for_the_agents() -> None:
    """PROF-27: a skill per selected workload naming what it installed, and the MCP servers
    of the selected workloads, written where the node's first boot finds them."""
    catalog = workloads.catalog()
    assert catalog["reverse-engineering"].mcp["ghidra"] == ("bridge-mcp-ghidra",)
    assert catalog["3d"].mcp["blender"] == ("mcp-for-blender",)
    assert catalog["repositories"].mcp["git"] == ("uvx", "mcp-server-git")
    config = replace(DEV, workloads=("core", "repositories", "reverse-engineering", "ai-agents"))
    selection = workloads.resolve(config, catalog)
    assert {"git", "ghidra"} <= set(selection.mcp) and "blender" not in selection.mcp
    skill = selection.skills["reverse-engineering"]
    assert skill.startswith("---\nname: wraithdock-reverse-engineering\ndescription: ")
    assert "ghidra" in skill and "analyzeHeadless" in skill and "polypiler" in skill
    assert "`ghidra` MCP server" in skill
    target = build.Target("x.img", 2**35, image=True)
    steps = build.plan(config, selection, target, build.Ids())
    files = {s.file: s.content for s in steps if s.file}
    assert json.loads(files["usr/share/wraithdock/agents/mcp.json"])["servers"]["ghidra"] == [
        "bridge-mcp-ghidra"
    ]
    assert "usr/share/wraithdock/agents/skills/wraithdock-core/SKILL.md" in files
    # two workloads with first-boot installs add up instead of the last one winning
    first = workloads.parse("x", 'schema = 1\nname = "X"\ndescription = ""\n'
                            '[first_boot]\nnpm = ["extra-cli"]\n')  # fmt: skip
    both = workloads.resolve(
        replace(DEV, workloads=("core", "ai-agents", "x")), {**catalog, "x": first}
    )
    assert {"@openai/codex", "extra-cli"} <= set(both.first_boot["npm"])


def test_version_control_3d_and_reverse_engineering_are_workloads_of_their_own() -> None:
    catalog = workloads.catalog()
    assert {"git", "git-lfs", "mercurial", "subversion", "cvs"} <= set(
        catalog["repositories"].packages
    )
    assert "git" not in catalog["core"].packages  # a stick may carry no VCS at all
    assert "htop" in catalog["core"].packages  # the process viewer on every stick
    assert "repositories" in model.StickConfig("x", (model.User("dev"),)).workloads
    assert "blender" in catalog["3d"].packages
    rev = catalog["reverse-engineering"]
    assert {"ghidra", "jadx", "radare2"} <= set(rev.packages)  # Ghidra brings analyzeHeadless
    assert "wd:ilspycmd" in rev.aur  # .NET: upstream's NuGet release, not ILSpy master
    assert sources.parse("wd:ilspycmd").kind == "dir"
    assert [a.repo for a in rev.assets] == ["Hawkynt/Polypiler"]
    editors = catalog["editors"]
    assert {"notepadnext", "visual-studio-code-bin"} <= set(editors.aur)
    assert "visual-studio-code-bin" in editors.licences  # Microsoft's build, PROF-21
    browsers = catalog["browsers"]
    assert {"firefox", "chromium"} <= set(browsers.packages) and "google-chrome" in browsers.aur
    assert "google-chrome" in browsers.licences  # Google's terms, PROF-21
    agents = catalog["ai-agents"]
    assert "opencode" in agents.packages
    assert "@github/copilot" in agents.first_boot["npm"]


def test_resolution_keeps_provenance_and_applies_changes() -> None:
    config = replace(
        DEV,
        workloads=("core", "remote-gui", "rust", "dos-basic"),
        add_packages=("btop", "qb64"),
        remove_packages=("sccache",),
    )
    sel = workloads.resolve(config, workloads.catalog())
    assert sel.packages["openssh"] == ("core",)
    assert sel.packages["btop"] == ("optional",)
    assert "sccache" not in sel.packages
    assert set(sel.aur) == {"dosbox-x", "qb64", "wd:failbrauwser", "wd:tanksmanager"}
    with pytest.raises(ValueError, match="required by core"):
        workloads.resolve(replace(DEV, remove_packages=("openssh",)), workloads.catalog())
    with pytest.raises(ValueError, match="unknown workloads"):
        workloads.resolve(replace(DEV, workloads=("core", "nope")), workloads.catalog())


def test_unknown_packages_fail_and_sizes_add_up() -> None:
    def fake(argv: list[str]) -> str:
        return {
            "-Slq": "a\nb\n",
            "-Sgq": "grp\n",
            "-Sp": "a\nb\n",
            "-Si": "Name : a\nInstalled Size  : 1,5 GiB\nName : b\nInstalled Size : 512.00 KiB\n",
        }[argv[0]]

    assert workloads.missing(["a", "grp", "zz"], fake) == ["zz"]
    assert workloads.installed_mib(["a", "b"], fake) == pytest.approx(1536.5)
    assert workloads.required_bytes(0) == int(2048 * 1.2 * 2**20)


# -- devices (IMG-11..13, AC-5) ------------------------------------------------------------------


def disk(name: str, **kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "name": name,
        "path": f"/dev/{name}",
        "size": 32 * 10**9,
        "type": "disk",
        "rm": True,
        "hotplug": True,
        "tran": "usb",
        "model": "Stick",
        "serial": f"S-{name}",
        "mountpoints": [None],
        "fstype": None,
    }
    return base | kw


def listing(*disks: dict[str, object]) -> str:
    return json.dumps({"blockdevices": list(disks)})


def test_a_wraithdock_stick_is_recognised_by_its_luks_partition() -> None:
    esp = {"name": "sdb1", "type": "part", "fstype": "vfat", "label": "WDESP"}
    luks = {"name": "sdb2", "type": "part", "fstype": "crypto_LUKS", "label": "wd-forge",
            "partlabel": "wraithdock"}  # fmt: skip
    found = devices.parse(listing(disk("sdb", children=[esp, luks]), disk("sdc")))
    assert [d.stick for d in found] == ["wd-forge", ""]  # IMG-47: offered for a change
    assert found[0].refusals == ()


def test_device_refusals() -> None:
    root = disk(
        "nvme0n1",
        rm=False,
        hotplug=False,
        tran="nvme",
        children=[{"name": "p2", "type": "part", "mountpoints": ["/"]}],
    )
    found = {
        d.path: d
        for d in devices.parse(
            listing(
                disk("sdb"),
                root,
                disk("sdc", children=[{"name": "c1", "type": "part", "mountpoints": ["/media/x"]}]),
                disk("sdd", rm=False, hotplug=False, tran="sata"),
                disk("sde", serial=None),
                disk("sdf", children=[{"name": "f1", "type": "part", "fstype": "LVM2_member"}]),
            )
        )
    }
    assert found["/dev/sdb"].refusals == ()
    assert "the running system boots from it" in found["/dev/nvme0n1"].refusals
    assert found["/dev/sdc"].refusals == ("mounted at /media/x",)
    assert found["/dev/sdd"].refusals == ("not removable (use --allow-fixed to override)",)
    assert "reports no serial" in found["/dev/sde"].refusals[0]
    assert found["/dev/sdf"].refusals == ("part of a RAID or LVM set",)
    assert (
        devices.parse(listing(disk("sdd", rm=False, hotplug=False)), allow_fixed=True)[0].refusals
        == ()
    )


def test_serial_is_checked_again_before_wiping() -> None:
    chosen = devices.find("/dev/sdb", listing=listing(disk("sdb")))
    devices.recheck(chosen, listing=listing(disk("sdb")))
    with pytest.raises(RuntimeError, match="changed: serial"):
        devices.recheck(chosen, listing=listing(disk("sdb", serial="OTHER")))
    with pytest.raises(RuntimeError, match="mounted"):
        mounted = disk("sdb", children=[{"name": "b1", "type": "part", "mountpoints": ["/m"]}])
        devices.recheck(chosen, listing=listing(mounted))


# -- secrets (IMG-14, 25) ------------------------------------------------------------------------


def test_secrets_hide_wipe_and_judge() -> None:
    s = secrets.Secret("correct horse")
    assert "correct" not in repr(s) and "correct" not in str(s)
    s.wipe()
    assert s.reveal() == b""
    assert not secrets.strength(secrets.Secret("short"))[0]
    assert secrets.strength(secrets.Secret("Tr0ub4dor&3xyz"))[0]
    assert secrets.strength(secrets.diceware(5))[0]
    assert len(secrets.words()) == 7776


def test_all_secrets_cross_to_root_on_one_stream() -> None:
    # pkexec closes every descriptor but 0-2, so the wizard sends them all on stdin (IMG-14)
    sent = secrets.Secrets(
        secrets.Secret("short"),
        {"dev": secrets.Secret("pa ss\nword"), "root": secrets.Secret("")},
        {"café net": secrets.Secret("k=e:y")},
    )
    r, w = os.pipe()
    os.write(w, secrets.stream(sent))
    os.close(w)
    got = secrets.from_stream(r)
    assert got.passphrase is not None and got.passphrase.reveal() == b"short"
    assert {u: p.reveal() for u, p in got.passwords.items()} == {
        "dev": b"pa ss\nword",
        "root": b"",
    }
    assert {n: k.reveal() for n, k in got.wifi.items()} == {"café net": b"k=e:y"}
    assert cli.parser().parse_args(["create", "--profile", "p", "--device", "d",
                                    "--secrets-fd", "0"]).secrets_fd == 0  # fmt: skip


def test_the_invoking_user_is_found_under_sudo_and_pkexec(monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd

    me = pwd.getpwuid(os.getuid()).pw_name
    monkeypatch.delenv("SUDO_USER", raising=False)
    monkeypatch.setenv("PKEXEC_UID", str(os.getuid()))
    assert secrets.invoker() == me
    monkeypatch.setenv("SUDO_USER", "alice")
    assert secrets.invoker() == "alice"
    monkeypatch.delenv("SUDO_USER")
    monkeypatch.delenv("PKEXEC_UID")
    assert secrets.invoker() == ""


def test_secret_from_fd_strips_the_newline() -> None:
    r, w = os.pipe()
    os.write(w, b"hunter2-hunter2\n")
    os.close(w)
    assert secrets.from_fd(r).reveal() == b"hunter2-hunter2"


# -- plan (IMG-01..10, 13, 18, 33, 36..41) -------------------------------------------------------


def make_plan(config: model.StickConfig = DEV) -> tuple[list[build.Step], build.Ids]:
    ids = build.Ids()
    target = build.Target("x.img", 16 * 2**30, image=True)
    return build.plan(config, workloads.resolve(config, workloads.catalog()), target, ids), ids


def test_plan_encrypts_by_uuid_and_feeds_secrets_on_stdin() -> None:
    steps, ids = make_plan()
    luks = next(s for s in steps if "luksFormat" in s.argv)
    assert {"--type", "luks2", "--pbkdf", "argon2id", ids.luks} <= set(luks.argv)
    assert luks.stdin == "passphrase"
    assert all("passphrase" not in " ".join(s.argv) for s in steps)
    fstab = next(s for s in steps if s.file == "etc/fstab").content
    assert f"UUID={ids.btrfs} / btrfs noatime" in fstab and "/dev/" not in fstab
    theme = next(s for s in steps if "boot-theme" in s.argv)  # rEFInd and Plymouth (IMG-03, 44)
    options = theme.argv[theme.argv.index("--options") + 1]
    assert f"rd.luks.name={ids.luks}=wd-forge" in options and "noresume" in options
    assert "splash" in options.split() and not any("bootctl" in s.argv for s in steps)
    order = [s.what for s in steps]
    assert order.index(theme.what) < order.index("initramfs (generic)")  # the theme goes in
    hooks = next(s for s in steps if s.file == "etc/mkinitcpio.conf").content
    assert "autodetect" not in hooks and "systemd plymouth keyboard" in hooks
    pacstrap = next(s for s in steps if "pacstrap" in s.argv)
    assert {"refind", "plymouth"} <= set(pacstrap.argv)


def test_stick_gets_its_own_pacman_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    host = tmp_path / "pacman.conf"
    host.write_text(
        "[options]\nNoExtract = usr/share/man/*\n[core]\nInclude = /etc/pacman.d/mirrorlist\n"
    )
    real = Path
    monkeypatch.setattr(build, "Path", lambda p: host if p == "/etc/pacman.conf" else real(p))
    steps, _ = make_plan()
    files = {s.file: s.content for s in steps if s.file}
    assert "NoExtract" not in files["etc/pacman.conf"] and "[core]" in files["etc/pacman.conf"]
    assert files["etc/pacman.d/mirrorlist"].startswith("Server = https://")
    names = [s.what for s in steps]
    assert names.index("install the system (pacstrap)") < names.index("clean the package cache")
    assert next(i for i, s in enumerate(steps) if s.file == "etc/pacman.conf") > names.index(
        "install the system (pacstrap)"
    )


def test_plan_renders_tuning() -> None:
    config = model.with_preset(DEV, "memory-hungry")
    steps, _ = make_plan(config)
    files = {s.file: s.content for s in steps if s.file}
    assert "min(ram * 0.5, 16384)" in files["etc/systemd/zram-generator.conf"]
    assert any("mkswapfile" in s.argv for s in steps)
    assert "/swap/swapfile none swap" in files["etc/fstab"]
    steps, _ = make_plan(model.with_preset(DEV, "build-worker"))
    files = {s.file: s.content for s in steps if s.file}
    assert files["etc/default/scx"].startswith("SCX_SCHEDULER=scx_rusty")
    assert "tmpfs /tmp" not in files["etc/fstab"]


def test_disk_swap_enables_hibernation_on_the_stick_only() -> None:
    options = "root=/dev/mapper/wd-forge rootflags=subvol=@ rw noresume quiet"
    config = model.with_preset(DEV, "memory-hungry")
    steps, _ = make_plan(config)
    theme = next(step for step in steps if "boot-theme" in step.argv)
    assert "--hibernate" in theme.argv
    assert steps.index(theme) > next(i for i, step in enumerate(steps) if "mkswapfile" in step.argv)
    conf = next(step.content for step in steps if step.file == build.LOGIND_POWER)
    assert "HandlePowerKey=hibernate\n" in conf
    resume = bootart.resume_options(options, 421)
    text = bootart.refind_conf(build.boot_entries(config.hostname, "linux"), resume)
    primary, fallback = [line for line in text.splitlines() if 'options "' in line]
    assert "resume=/dev/mapper/wd-forge resume_offset=421" in primary
    assert "noresume" not in primary
    assert "noresume" in fallback and "resume_offset" not in fallback
    steps, _ = make_plan(replace(DEV, tuning=model.Tuning(swap="zram")))
    assert "--hibernate" not in next(step.argv for step in steps if "boot-theme" in step.argv)


def test_a_new_stick_keeps_its_work_and_stays_current_unattended() -> None:
    """IMG-36, IMG-49, IMG-52, PROF-28 by default: a swapfile to hibernate into, the power key
    and a low battery hibernate, the lid locks, and the node updates itself every night."""
    config = model.StickConfig("x", (model.User("dev"),))
    assert config.tuning.swap == "zram+swapfile" and config.tuning.swapfile_gib == 0  # automatic
    assert config.nightly_updates and not model.validate(config, ram_gib=16)
    steps, _ = make_plan(config)
    files = {s.file: s.content for s in steps if s.file}
    assert "HandlePowerKey=hibernate\n" in files[build.LOGIND_POWER]
    upower = files["etc/UPower/UPower.conf.d/60-wraithdock-power.conf"]
    assert "CriticalPowerAction=Hibernate\n" in upower and "PercentageAction=5.0\n" in upower
    assert "UsePercentageForPolicy=true\n" in upower
    core = workloads.catalog()["core"]
    assert "upower" in core.packages and "upower" in core.services  # also without a desktop
    assert "etc/systemd/system/wraithdock-nightly-update.timer" in files
    assert "--hibernate" in next(step.argv for step in steps if "boot-theme" in step.argv)
    no_swap = {s.file for s in make_plan(replace(config, tuning=model.Tuning(swap="zram")))[0]}
    assert "etc/UPower/UPower.conf.d/60-wraithdock-power.conf" not in no_swap  # nowhere to go


def test_the_stick_keeps_its_profile_for_later_changes() -> None:
    config = model.with_preset(DEV, "build-worker")
    steps, _ = make_plan(config)
    kept = next(s for s in steps if s.file == "etc/wraithdock/profile.wdstick.toml")  # IMG-45
    assert model.loads(kept.content) == config and kept.mode == 0o644


def test_plan_runner_writes_under_any_root_with_values_known_up_front(tmp_path: Path) -> None:
    steps = [
        build.Step("file", file="etc/x.conf", content="x\n"),
        build.Step("fill", ("sh", "-c", f"echo {{disk}} > {tmp_path}/disk")),
    ]
    build.run(steps, {}, lambda _: None, str(tmp_path), {"disk": "/dev/sda2"})  # IMG-46
    assert (tmp_path / "etc/x.conf").read_text() == "x\n"
    assert (tmp_path / "disk").read_text() == "/dev/sda2\n"


def test_dry_run_prints_the_plan(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    profile = tmp_path / "p.wdstick.toml"
    model.save(DEV, profile)
    assert (
        cli.main(
            [
                "create",
                "--profile",
                str(profile),
                "--image-file",
                str(tmp_path / "x.img"),
                "--dry-run",
                "--skip-size-check",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "luksFormat" in out and "pacstrap" in out and not (tmp_path / "x.img").exists()


def test_plan_runner_feeds_secrets_and_captures(tmp_path: Path) -> None:
    out = tmp_path / "out"
    steps = [
        build.Step("capture", ("echo", "LOOP"), capture="loop"),
        build.Step("feed", ("sh", "-c", f"cat > {out}"), stdin="passphrase"),
        build.Step("fill", ("sh", "-c", f"echo {{loop}} >> {out}")),
    ]
    build.run(steps, {"passphrase": lambda: b"pw:"}, lambda _: None)
    assert out.read_text() == "pw:LOOP\n"


def test_plan_runner_creates_with_the_usual_umask_whatever_its_caller_had(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller's umask 077 must not make /etc and /home unreadable to the greeter (IMG-26)."""
    monkeypatch.setattr(build, "MNT", str(tmp_path))
    steps = [
        build.Step("a file", file="etc/new/conf", content="x\n"),
        build.Step("a dir", ("mkdir", "-p", str(tmp_path / "home"))),
    ]
    before = os.umask(0o077)
    try:
        build.run(steps, {}, lambda _: None)
        assert os.umask(0o077) == 0o077  # the caller's own umask is back
    finally:
        os.umask(before)
    assert (tmp_path / "etc/new").stat().st_mode & 0o777 == 0o755
    assert (tmp_path / "home").stat().st_mode & 0o777 == 0o755


def test_plan_runner_shows_step_output_as_it_comes() -> None:
    seen: list[str] = []
    steps = [
        build.Step("loud", ("sh", "-c", "printf 'one\\rtwo\\nthree\\n'; echo four")),
        build.Step("quiet", ("echo", "LOOP"), capture="loop"),
    ]
    build.run(steps, {}, seen.append)
    assert seen == ["==> loud", "one", "two", "three", "four", "==> quiet"]  # captured stays


# -- release assets (PROF-26) --------------------------------------------------------------------


def test_asset_pick_prefers_stable_then_nightly() -> None:
    nightly = {
        "tag_name": "nightly-1",
        "prerelease": True,
        "assets": [{"name": "pbc-linux-x64.tar.gz", "browser_download_url": "n"}],
    }
    stable = {
        "tag_name": "v1",
        "prerelease": False,
        "assets": [{"name": "pbc-linux-x64.tar.gz", "browser_download_url": "s"}],
    }
    assert assets.pick([nightly, stable], "pbc-linux-*.tar.gz") == (
        "v1",
        "pbc-linux-x64.tar.gz",
        "s",
    )
    assert assets.pick([nightly], "pbc-linux-*.tar.gz")[2] == "n"  # type: ignore[index]
    assert assets.pick([nightly], "*win*") is None


def test_unpack_rejects_traversal_and_finds_entry(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../evil", "x")
    with pytest.raises(ValueError, match="unsafe"):
        assets.unpack(bad, tmp_path / "out")
    good = tmp_path / "good.tar.gz"
    with tarfile.open(good, "w:gz") as t:
        data = b"\x7fELF..."
        info = tarfile.TarInfo("pbc/pbc")
        info.size, info.mode = len(data), 0o755
        t.addfile(info, io.BytesIO(data))
    assets.unpack(good, tmp_path / "opt")
    assert assets.entry_point(tmp_path / "opt", "pbc") == tmp_path / "opt/pbc/pbc"


def test_a_zip_made_on_windows_still_yields_an_executable_entry(tmp_path: Path) -> None:
    """CompressionWorkbench's Linux zip carries no Unix modes: `cwb` would land unexecutable
    (PROF-26)."""
    archive = tmp_path / "cwb.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for name, data in (("cwb", b"\x7fELF..."), ("run.sh", b"#!/bin/sh\n"), ("a.dll", b"MZ")):
            info = zipfile.ZipInfo(name)
            info.create_system, info.external_attr = 0, 0x20  # MS-DOS "archive", no Unix mode
            z.writestr(info, data)
    assets.unpack(archive, tmp_path / "opt")
    assert os.access(tmp_path / "opt/cwb", os.X_OK) and os.access(tmp_path / "opt/run.sh", os.X_OK)
    assert not os.access(tmp_path / "opt/a.dll", os.X_OK)  # data stays data
    assert assets.entry_point(tmp_path / "opt", "cwb") == tmp_path / "opt/cwb"


def test_a_source_fallback_publishes_the_named_project_and_finds_its_executable() -> None:
    """PNGCrushCS ships Windows builds only: its CLI is Crush.Image, whose executable is
    `crush` (PROF-26)."""
    catalog = workloads.catalog()
    crush = next(a for a in catalog["image"].assets if a.name == "pngcrushcs")
    assert (crush.project, crush.entry) == ("Crush.Image/Crush.Image.csproj", "crush")
    argv = assets.publish_argv(Path("/src"), crush.project, Path("/opt/pngcrushcs"))
    assert argv[:3] == ["dotnet", "publish", "/src/Crush.Image/Crush.Image.csproj"]
    assert assets.publish_argv(Path("/src"), "", Path("/o"))[2] == "/src"  # the repository
    c = replace(DEV, workloads=("core", "image"))
    step = next(
        s
        for s in build.plan(
            c, workloads.resolve(c, catalog), build.Target("s", 2**35, True), build.Ids()
        )
        if s.what.startswith("install pngcrushcs")
    )
    argv = list(step.argv)
    assert argv[argv.index("--project") + 1] == "Crush.Image/Crush.Image.csproj"
    assert argv[argv.index("--entry") + 1] == "crush"
    with pytest.raises(ValueError, match="project"):
        assets.publish_argv(Path("/src"), "../elsewhere.csproj", Path("/o"))


def test_the_entry_point_may_be_named_unlike_the_tool(tmp_path: Path) -> None:
    for name in ("crush", "createdump"):
        (tmp_path / name).write_bytes(b"\x7fELF")
        (tmp_path / name).chmod(0o755)
    assert assets.entry_point(tmp_path, "pngcrushcs") is None  # two ELFs: ambiguous
    assert assets.entry_point(tmp_path, "crush") == tmp_path / "crush"


def test_wizard_demo_host_offers_only_the_removable_drives() -> None:
    found = wizard.DemoHost().devices()
    usable = [d.path for d in found if not d.refusals]
    assert usable == ["/dev/sda", "/dev/sdb", "/dev/sdc"]  # the NVMe system disk stays refused
    assert [d.stick for d in found if d.stick] == ["wd-anvil"]  # IMG-47: changeable instead
    assert model.validate(wizard.DEMO) == []
    assert cli.parser().parse_args([]).command is None  # no command opens the wizard


def test_the_identity_page_accepts_the_suggested_hostname_and_explains_refusals() -> None:
    suggested = replace(DEV, hostname=cli.suggest_hostname())
    assert wizard.identity(suggested, set()) == (True, "")  # "Next" without editing it
    ok, why = wizard.identity(replace(DEV, hostname="Stick1"), set())
    assert not ok and "lowercase" in why
    ok, why = wizard.identity(replace(DEV, hostname="forge"), {"forge"})
    assert ok and "already called forge" in why  # a warning, not a refusal (IMG-28)


def test_a_node_s_hostname_stays_and_the_identity_page_says_why() -> None:
    """IMG-46: greyed out on a node or an existing stick, with the reason under it."""
    ok, why = wizard.identity(replace(DEV, hostname="forge"), {"forge"}, fixed=True)
    assert ok and why == reconfigure.FIXED["hostname"]


def test_the_hostname_field_takes_only_what_a_hostname_may_hold() -> None:
    assert wizard.hostname_keys("Stick1") == "stick1"  # capitals become lowercase
    assert wizard.hostname_keys("my stick_ä.lan!") == "mysticklan"  # the rest is dropped
    assert wizard.hostname_keys("wd-forge") == "wd-forge"


def test_plan_prebinds_after_the_node_identity_exists() -> None:
    selection = workloads.resolve(DEV, workloads.catalog())
    target = build.Target("x.img", 16 * 2**30, image=True)
    steps = build.plan(DEV, selection, target, build.Ids(), prebind_reply="/home/u/r.json")
    names = [s.what for s in steps]
    pre = names.index("pre-bind the creating client (TRUST-20)")
    assert pre > next(i for i, n in enumerate(names) if "wraithdock-node init" in n)
    assert steps[pre].stdin == "prebind" and steps[pre].argv[-1] == "/home/u/r.json"
    assert "pre-bind the creating client (TRUST-20)" not in [s.what for s in make_plan()[0]]


def test_wifi_keys_reach_networkmanager_only_through_stdin() -> None:
    config = replace(DEV, wifi=("home 5G",))
    selection = workloads.resolve(config, workloads.catalog())
    steps = build.plan(config, selection, build.Target("x.img", 2**34, image=True), build.Ids())
    (step,) = [s for s in steps if s.what == "Wi-Fi home 5G"]
    assert step.stdin == "wifi:home 5G" and "hunter2" not in " ".join(step.argv)
    s = secrets.Secrets(wifi={"home 5G": secrets.Secret("hunter2-wifi")})
    keyfile = build.feeds(config, s)["wifi:home 5G"]().decode()
    assert "ssid=home 5G" in keyfile and "psk=hunter2-wifi" in keyfile
    assert model.validate(replace(DEV, wifi=("a/b",)))[0].field == "wifi"


def test_a_user_may_have_no_password() -> None:
    config = replace(DEV, users=(model.User("dev", ("wheel",), passwordless=True),))
    assert model.loads(model.dumps(config)) == config  # the choice is kept, it is no secret
    selection = workloads.resolve(config, workloads.catalog())
    steps = build.plan(config, selection, build.Target("x.img", 2**34, image=True), build.Ids())
    names = [s.what for s in steps]
    assert "no password for dev" in names
    (cleared,) = [s for s in steps if s.what == "no password for dev"]
    assert cleared.argv[-3:] == ("passwd", "--delete", "dev")
    assert not any("chpasswd" in s.argv for s in steps)  # nobody left to set a password for
    r, w = os.pipe()
    os.write(w, b"a passphrase")
    os.close(w)
    args = cli.parser().parse_args(
        ["create", "--profile", "p", "--image-file", "x", "--passphrase-fd", str(r)]
    )
    assert cli.gather(config, args, prompt=lambda *_, **__: pytest.fail("asked")).passwords == {}


def test_a_short_passphrase_is_warned_about_and_only_an_empty_one_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def args(fd: int) -> argparse.Namespace:
        return cli.parser().parse_args(["create", "--profile", "p", "--image-file", "x",
                                        "--passphrase-fd", str(fd)])  # fmt: skip

    def fd(text: bytes) -> int:
        r, w = os.pipe()
        os.write(w, text)
        os.close(w)
        return r

    keep = cli.gather(DEV, args(fd(b"abc")), prompt=lambda *_, **__: secrets.Secret("pw"))
    assert keep.passphrase is not None and keep.passphrase.reveal() == b"abc"
    assert "weak passphrase" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="empty"):
        cli.gather(DEV, args(fd(b"")), prompt=lambda *_, **__: secrets.Secret("pw"))


def test_nmcli_terse_lines_split_at_unescaped_colons_only() -> None:
    assert wizard.terse("cafe\\:net:802-11-wireless") == ["cafe:net", "802-11-wireless"]
    assert wizard.terse("802-11-wireless-security.psk:a\\\\b:c") == [
        "802-11-wireless-security.psk",
        "a\\b",
        "c",
    ]


def test_iwd_networks_are_read_with_their_encoded_names(tmp_path: Path) -> None:
    (tmp_path / "home.psk").write_text("[Security]\nPassphrase=one two\n")
    (tmp_path / f"={'café net'.encode().hex()}.psk").write_text("[Security]\nPassphrase=x\n")
    (tmp_path / "open.open").write_text("")
    assert wizard.iwd(tmp_path) == {"home": "one two", "café net": "x"}
    assert wizard.iwd(tmp_path / "missing") == {}


def test_recovery_key_comes_from_systemd_cryptenroll_and_is_only_shown() -> None:
    config = replace(DEV, recovery_key=True)
    selection = workloads.resolve(config, workloads.catalog())
    steps = build.plan(config, selection, build.Target("x.img", 2**34, image=True), build.Ids())
    (step,) = [s for s in steps if s.argv[:1] == ("systemd-cryptenroll",)]
    assert "--recovery-key" in step.argv and step.stdin == "passphrase" and step.show
    names = [s.what for s in steps]
    assert names.index(step.what) < names.index("open the root")
    assert model.loads(model.dumps(config)).recovery_key


def test_a_failed_build_cleans_up_and_chroot_drops_tmpdir(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []

    def fake(argv: list[str], **_: object) -> object:
        ran.append(argv)
        return type(
            "Done", (), {"returncode": 1 if argv[0] == "false" else 0, "stdout": b"", "stderr": ""}
        )()

    monkeypatch.setattr("wraithdock.stick.build.subprocess.run", fake)
    steps = [
        build.Step("attach", ("losetup",), capture="loop1"),
        build.Step("fails", ("false",)),
        build.Step("unmount", ("umount", "-R", build.MNT), teardown=True),
        build.Step("detach", ("losetup", "--detach", "{loop1}", "{loop2}"), teardown=True),
    ]
    with pytest.raises(RuntimeError):
        build.run(steps, {}, lambda _: None)
    assert ["umount", "-R", build.MNT] in ran and ["losetup", "--detach", ""] in ran
    assert build.CHROOT[:3] == ("env", "-u", "TMPDIR")


def test_source_components_are_built_on_the_builder_then_installed_and_checked() -> None:
    """PROF-16/24: no makepkg inside the new root; a clean-chroot build per component, one
    pacstrap -U with the creation's snapshot, then the DKMS check."""
    steps = build.source_steps(["zfs-dkms", "git+https://example.org/a/tool.git"])
    whats = [s.what for s in steps]
    assert whats[:2] == [
        "build zfs-dkms from source",
        "build git+https://example.org/a/tool.git from source",
    ]
    assert steps[0].argv[-4:] == (
        "build-source",
        "zfs-dkms",
        build.MNT,
        f"{build.MNT}/../wd-pacman.conf",
    )
    assert (
        "pacstrap -C" in steps[2].argv[-1]
        and "wd-pacman.conf -U" in steps[2].argv[-1]
        and steps[3].argv[-2:] == ("check-dkms", build.MNT)
    )
    assert build.source_steps([]) == []


def test_additions_from_aur_git_and_directories_are_built(tmp_path: Path) -> None:
    config = replace(
        DEV,
        add_packages=("htop", "aur:yay-bin", "git+https://example.org/a/tool.git", "/srv/p/mine"),
    )
    sel = workloads.resolve(config, workloads.catalog())
    assert "htop" in sel.packages
    assert {"aur:yay-bin", "git+https://example.org/a/tool.git", "/srv/p/mine"} <= set(sel.aur)


# -- the Individual packages tab (PROF-23..25) ---------------------------------------------------

RUST = replace(DEV, workloads=("core", "rust"))


def test_every_package_shows_which_workloads_chose_it() -> None:
    rows = {r.name: r for r in workloads.rows(RUST, workloads.catalog())}
    core_pkg = workloads.catalog()["core"].packages[0]
    rust_pkg = workloads.catalog()["rust"].packages[0]
    assert rows[core_pkg].required and "Core" in rows[core_pkg].origin
    assert not rows[rust_pkg].required and rows[rust_pkg].checked
    assert "Rust" in rows[rust_pkg].origin


def test_unchecking_removes_checking_restores_and_additions_go_away_again() -> None:
    rust_pkg = workloads.catalog()["rust"].packages[0]
    c = workloads.toggle(RUST, rust_pkg, False)
    assert c.remove_packages == (rust_pkg,)
    assert not {r.name: r for r in workloads.rows(c, workloads.catalog())}[rust_pkg].checked
    assert workloads.toggle(c, rust_pkg, True).remove_packages == ()
    c = workloads.add(RUST, "htop")
    assert c.add_packages == ("htop",)
    assert workloads.toggle(c, "htop", False).add_packages == ()


def test_a_required_package_cannot_be_unchecked() -> None:
    core_pkg = workloads.catalog()["core"].packages[0]
    with pytest.raises(ValueError, match="Core"):
        workloads.toggle(RUST, core_pkg, False)


def test_additions_are_validated_and_stored_as_written() -> None:
    """PROF-25: the profile keeps workloads plus additions and removals, not a flat list."""
    c = workloads.add(RUST, "aur:yay-bin")
    c = workloads.add(c, "git+https://example.org/a/tool.git")
    c = workloads.add(c, "aur:yay-bin")  # once only
    assert c.add_packages == ("aur:yay-bin", "git+https://example.org/a/tool.git")
    assert c.workloads == RUST.workloads
    for bad in ("git+ssh://x/y", "-rf", "a b", ""):
        with pytest.raises(ValueError):
            workloads.add(RUST, bad)


def test_repository_search_reads_pacman_ss() -> None:
    out = (
        "extra/ripgrep 14.1.1-1 [installed]\n"
        "    A search tool that combines the usability of ag with the raw speed of grep\n"
        "extra/ripgrep-all 0.10.6-1\n    rga: ripgrep, but also search in PDFs\n"
    )
    found = workloads.search_repo("ripgrep", lambda argv: out)
    assert [(f.name, f.repo) for f in found] == [("ripgrep", "extra"), ("ripgrep-all", "extra")]
    assert found[0].spec == "ripgrep" and "raw speed" in found[0].description


def test_aur_search_reads_the_rpc_answer_and_marks_the_spec() -> None:
    answer = json.dumps({"version": 5, "type": "search", "resultcount": 2, "results": [
        {"Name": "yay-bin", "Version": "12.4.2-1", "Description": "AUR helper"},
        {"Name": "../evil", "Version": "1", "Description": "x"},
    ]}).encode()  # fmt: skip
    found = workloads.parse_aur(answer)
    assert [(f.name, f.repo, f.spec) for f in found] == [("yay-bin", "aur", "aur:yay-bin")]
    assert workloads.parse_aur(b"not json") == []


# -- the Containers workload (PROF-07) -----------------------------------------------------------

DOCKER = replace(DEV, workloads=("core", "containers"))


def plan_for(config: model.StickConfig) -> list[build.Step]:
    sel = workloads.resolve(config, workloads.catalog())
    return build.plan(config, sel, build.Target("x.img", 2**36, image=True), build.Ids())


def test_rootful_docker_puts_the_developer_in_the_docker_group() -> None:
    """The documented, root-equivalent default: the daemon runs, the developer may use it."""
    sel = workloads.resolve(DOCKER, workloads.catalog())
    assert "docker" in sel.services and "docker-rootless-extras" not in sel.aur
    useradd = next(s for s in plan_for(DOCKER) if s.what == "user dev")
    assert "docker" in useradd.argv[useradd.argv.index("-G") + 1].split(",")


def test_rootless_docker_has_no_system_daemon_and_no_docker_group() -> None:
    rootless = replace(DOCKER, docker_rootless=True)
    sel = workloads.resolve(rootless, workloads.catalog())
    assert "docker" not in sel.services and "docker" in sel.services_disabled
    assert "docker-rootless-extras" in sel.aur
    steps = plan_for(rootless)
    useradd = next(s for s in steps if s.what == "user dev")
    assert "docker" not in useradd.argv[useradd.argv.index("-G") + 1].split(",")
    argvs = [" ".join(s.argv) for s in steps]
    assert any("--add-subuids" in a and "dev" in a for a in argvs)
    assert any("--global enable docker.socket" in a for a in argvs)
    env = next(s for s in steps if s.file == "etc/profile.d/docker-rootless.sh")
    assert "XDG_RUNTIME_DIR/docker.sock" in env.content


def test_rootless_needs_the_containers_workload() -> None:
    problems = model.validate(replace(DEV, docker_rootless=True))
    assert any(p.field == "workloads" and "Containers" in p.message for p in problems)


def test_docker_never_listens_on_tcp() -> None:
    """PROF-07: no daemon.json hosts and no -H tcp:// anywhere in the plan."""
    for config in (DOCKER, replace(DOCKER, docker_rootless=True)):
        text = " ".join(" ".join(s.argv) + s.content for s in plan_for(config))
        assert "tcp://" not in text


def test_the_rootless_socket_is_enabled_after_its_package_is_installed() -> None:
    whats = [s.what for s in plan_for(replace(DOCKER, docker_rootless=True))]
    installed = whats.index("install the packages built from source")
    assert whats.index("rootless Docker in every user session") > installed
    assert whats.index("subordinate user and group IDs for dev") > whats.index("user dev")


# -- server workloads and licences (PROF-19, PROF-21) --------------------------------------------


def test_server_services_ship_disabled_unless_started_at_boot() -> None:
    web = replace(DEV, workloads=("core", "web"))
    selection = workloads.resolve(web, workloads.catalog())
    assert "nginx" in selection.services_disabled and "nginx" not in selection.services
    started = workloads.resolve(replace(web, start_services=("nginx",)), workloads.catalog())
    assert "nginx" in started.services and "nginx" not in started.services_disabled
    assert "httpd" in started.services_disabled


def test_only_the_chosen_workloads_server_services_can_start_at_boot() -> None:
    with pytest.raises(ValueError, match="mariadb"):
        workloads.resolve(replace(DEV, start_services=("mariadb",)), workloads.catalog())


def test_a_profile_with_started_services_and_licences_round_trips() -> None:
    config = replace(
        DEV,
        workloads=("core", "web"),
        start_services=("nginx",),
        accepted_licences=("unrar",),
    )
    assert model.loads(model.dumps(config)) == config


def test_server_configs_listen_on_localhost_only(tmp_path: Path) -> None:
    from wraithdock.stick import servers

    nginx = tmp_path / "etc/nginx/nginx.conf"
    httpd = tmp_path / "etc/httpd/conf/httpd.conf"
    for f in (nginx, httpd):
        f.parent.mkdir(parents=True)
    nginx.write_text("http {\n    server {\n        listen       80;\n        server_name  x;\n")
    httpd.write_text("ServerRoot /etc/httpd\nListen 80\n#Listen 12.34.56.78:80\n")
    (tmp_path / "etc/my.cnf.d").mkdir(parents=True)
    done = servers.localhost_only(tmp_path)
    assert "listen       127.0.0.1:80;" in nginx.read_text()
    assert "\nListen 127.0.0.1:80\n" in httpd.read_text()
    assert "#Listen 12.34.56.78:80" in httpd.read_text()
    cnf = (tmp_path / "etc/my.cnf.d/wraithdock-localhost.cnf").read_text()
    assert "[mysqld]" in cnf and "bind-address=127.0.0.1" in cnf
    assert len(done) == 3
    assert servers.localhost_only(tmp_path) == done  # idempotent: nothing rewritten twice
    assert nginx.read_text().count("127.0.0.1") == 1


def test_the_plan_makes_servers_localhost_only() -> None:
    steps, _ = make_plan(replace(DEV, workloads=("core", "web"), start_services=("nginx",)))
    names = [s.what for s in steps]
    local = names.index("server services listen on localhost only (PROF-19)")
    assert local < names.index("enable services")


def test_licensed_components_need_explicit_acceptance() -> None:
    catalog = workloads.catalog()
    vms = replace(DEV, workloads=("core", "vms"))
    assert workloads.unaccepted(vms, catalog) == {}
    vmware = replace(vms, add_packages=("vmware-workstation",))
    assert list(workloads.unaccepted(vmware, catalog)) == ["vmware-workstation"]
    accepted = replace(vmware, accepted_licences=("vmware-workstation",))
    assert workloads.unaccepted(accepted, catalog) == {}
    agents = replace(DEV, workloads=("core", "ai-agents"))
    assert list(workloads.unaccepted(agents, catalog)) == ["ai-agents"]
    unrar = replace(DEV, workloads=("core", "archives"), add_packages=("unrar",))
    assert list(workloads.unaccepted(unrar, catalog)) == ["unrar"]


def test_no_default_profile_or_preset_preselects_a_licensed_component() -> None:
    catalog = workloads.catalog()
    for preset in model.PRESETS:
        config = model.with_preset(DEV, preset)
        assert workloads.unaccepted(config, catalog) == {}
    licensed = {k for w in catalog.values() for k in w.licences}
    assert licensed and not licensed & set(model.StickConfig("x", ()).workloads)


def test_create_refuses_unaccepted_licences(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = tmp_path / "p.toml"
    model.save(replace(DEV, workloads=("core", "ai-agents")), profile)
    argv = [
        "create",
        "--profile",
        str(profile),
        "--image-file",
        str(tmp_path / "x.img"),
        "--size",
        "64G",
    ]
    assert cli.main([*argv, "--dry-run", "--skip-size-check"]) == 2
    assert "ai-agents" in capsys.readouterr().err


def test_accepting_records_and_declining_drops_the_component() -> None:
    catalog = workloads.catalog()
    config = replace(
        DEV, workloads=("core", "vms", "ai-agents"), add_packages=("vmware-workstation",)
    )
    taken = workloads.settle_licence(config, "vmware-workstation", True)
    assert taken.accepted_licences == ("vmware-workstation",)
    dropped = workloads.settle_licence(config, "vmware-workstation", False)
    assert "vmware-workstation" not in dropped.add_packages and "vms" in dropped.workloads
    agents = workloads.settle_licence(config, "ai-agents", False)
    assert "ai-agents" not in agents.workloads
    assert list(workloads.unaccepted(agents, catalog)) == ["vmware-workstation"]


def test_missing_host_tools_are_named_before_anything_is_written() -> None:
    plain = replace(DEV, workloads=("core",))
    target = build.Target("x.img", 2**35, image=True)
    steps = build.plan(plain, workloads.resolve(plain, workloads.catalog()), target, build.Ids())
    needed = build.host_commands(steps)
    assert {"sfdisk", "cryptsetup", "mkfs.btrfs", "pacstrap", "arch-chroot"} <= needed
    assert "mkarchroot" not in needed  # no source build, no build chroot
    dos = replace(DEV, workloads=("core", "dos-basic"))
    steps = build.plan(dos, workloads.resolve(dos, workloads.catalog()), target, build.Ids())
    assert {"mkarchroot", "makechrootpkg", "arch-nspawn", "git"} <= build.host_commands(steps)
    missing = build.missing_tools(
        {"mkarchroot", "sh"}, which=lambda c: None if c == "mkarchroot" else c
    )
    assert missing == ["mkarchroot (pacman -S devtools)"]


def test_the_builder_s_missing_tools_install_in_one_step() -> None:
    gone = {"mkarchroot", "makechrootpkg", "fuser", "mystery"}
    packages = build.missing_packages(
        {"mkarchroot", "makechrootpkg", "fuser", "mystery", "sh"},
        which=lambda c: None if c in gone else c,
    )
    assert packages == ["devtools", "psmisc"]  # each package once; unknown commands not guessed
    assert build.install_argv(packages) == [
        "pacman", "-S", "--needed", "--noconfirm", "devtools", "psmisc"
    ]  # fmt: skip


def test_the_wizard_states_hardware_prerequisites() -> None:
    catalog = workloads.catalog()
    assert "VT-x/AMD-V" in workloads.prerequisites(catalog["vms"])
    assert "Vulkan" in workloads.prerequisites(catalog["windows"])
    assert workloads.prerequisites(catalog["python"]) == ""


def test_user_workloads_join_the_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PROF-22: one manifest file in ~/.config/wraithdock/workloads/ is one more workload."""
    monkeypatch.delenv("SUDO_USER", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    own = tmp_path / "wraithdock/workloads"
    own.mkdir(parents=True)
    (own / "lab-tools.toml").write_text(
        'schema = 1\nname = "Lab tools"\ndescription = "mine"\npackages = ["nmap"]\n'
    )
    (own / "python.toml").write_text('schema = 1\nname = "Not Python"\ndescription = "x"\n')
    catalog = workloads.catalog()
    assert catalog["lab-tools"].packages == ("nmap",) and catalog["python"].name == "Python"
    selection = workloads.resolve(replace(DEV, workloads=("core", "lab-tools")), catalog)
    assert selection.packages["nmap"] == ("lab-tools",)
    (own / "broken.toml").write_text("schema = 7\n")
    with pytest.raises(ValueError, match="broken"):
        workloads.catalog()


def test_nginx_hands_php_to_php_fpm(tmp_path: Path) -> None:
    """AC-11: http://localhost/info.php is PHP output from nginx + php-fpm."""
    from wraithdock.stick import servers

    nginx = tmp_path / "etc/nginx/nginx.conf"
    nginx.parent.mkdir(parents=True)
    (tmp_path / "etc/php/php-fpm.d").mkdir(parents=True)
    nginx.write_text(
        "    server {\n        listen       80;\n        location / {\n"
        "            root   /usr/share/nginx/html;\n        }\n"
        "        #location ~ \\.php$ {\n        #    fastcgi_pass   127.0.0.1:9000;\n"
    )
    servers.localhost_only(tmp_path)
    servers.localhost_only(tmp_path)
    text = nginx.read_text()
    assert text.count("fastcgi_pass unix:/run/php-fpm/php-fpm.sock;") == 1
    assert text.index("fastcgi_pass unix:") < text.index("location / {")


# -- desktop session (PROF-17, PROF-18, AC-9) ----------------------------------------------------

TILE = replace(
    DEV,
    workloads=("core", "remote-gui", "desktop"),
    desktop_session="tilewin",
    display_manager="sddm",
    add_packages=("wd:failbrauwser",),
)


def test_the_default_session_and_display_manager_are_installed_and_enabled() -> None:
    selection = workloads.resolve(TILE, workloads.catalog())
    assert workloads.SESSIONS["tilewin"].package in selection.aur
    assert "wd:failbrauwser" in selection.aur and "sddm" in selection.packages
    assert "sddm" in selection.services
    gnome = replace(TILE, desktop_session="gnome", display_manager="gdm")
    picked = workloads.resolve(gnome, workloads.catalog())
    assert "gnome" in picked.packages and "gdm" in picked.services and "sddm" not in picked.packages


def test_a_session_brings_what_its_own_defaults_open() -> None:
    """tileWin's config opens xfce4-terminal and `xfce4-terminal -e btop` as the Task Manager."""
    selection = workloads.resolve(TILE, workloads.catalog())
    assert {"xfce4-terminal", "btop", "grim", "wl-clipboard"} <= set(selection.packages)
    plasma = replace(TILE, desktop_session="plasma")
    assert "konsole" in workloads.resolve(plasma, workloads.catalog()).packages
    dropped = replace(TILE, remove_packages=("btop",))
    assert "btop" not in workloads.resolve(dropped, workloads.catalog()).packages


def test_the_status_helper_is_not_taken_for_the_first_boot_installs() -> None:
    """NODE-17: tileWin starts an autostart entry only when no process of its program's name
    runs (/proc/<pid>/comm, 15 characters). `wraithdock-node first-boot` runs while the first
    session starts, so `Exec=wraithdock-node desktop` was skipped on every new stick."""
    import tomllib

    exec_line = next(line for line in build.DESKTOP_HELPER.splitlines() if line.startswith("Exec="))
    program = exec_line.removeprefix("Exec=").split()[0]
    scripts = tomllib.loads(Path("pyproject.toml").read_text())["project"]["scripts"]
    assert program in scripts
    first_boot = "wraithdock-node"  # the program of the first-boot unit and every node verb
    others = {first_boot, *(s for s in scripts if s != program)}
    assert all(program[:15] != other[:15] for other in others)
    pkgbuild = Path("packaging/arch/PKGBUILD").read_text()
    assert f'"$srcdir/tree/usr/bin/{program}" "$pkgdir/usr/bin/{program}"' in pkgbuild


def test_a_tilewin_session_starts_the_node_status_helper() -> None:
    """NODE-17: the status widget with the network state and fastfetch, hardware widgets."""
    steps, _ = make_plan(TILE)
    files = {s.file: s.content for s in steps if s.file}
    entry = files["etc/xdg/autostart/wraithdock-desktop.desktop"]
    assert "Exec=wraithdock-desktop" in entry and "OnlyShowIn=tileWin;" in entry
    packages = workloads.resolve(TILE, workloads.catalog()).packages
    assert {"fastfetch", "gcc", "pkgconf"} <= set(packages)
    steps, _ = make_plan(replace(TILE, desktop_session="gnome", display_manager="gdm"))
    assert not any(s.file == "etc/xdg/autostart/wraithdock-desktop.desktop" for s in steps)


def test_stick_installs_the_autostart_launcher(tmp_path: Path) -> None:
    from wraithdock.stick.cli import install_self

    (tmp_path / "usr/bin").mkdir(parents=True)
    install_self(tmp_path)
    launcher = tmp_path / "usr/bin/wraithdock-desktop"
    assert launcher.stat().st_mode & 0o111
    result = subprocess.run(
        [sys.executable, str(launcher), "--version"],
        env=os.environ | {"PYTHONPATH": str(tmp_path / "usr/lib/wraithdock")},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.startswith("wraithdock-desktop ")


def test_tilewin_lid_policy_is_seeded_as_the_desktop_user() -> None:
    steps, _ = make_plan(TILE)
    logind = next(step.content for step in steps if step.file == build.LOGIND_POWER)
    for mode in ("", "ExternalPower", "Docked"):
        assert f"HandleLidSwitch{mode}=ignore\n" in logind
    seed = next(step for step in steps if "--seed-power" in step.argv)
    assert seed.argv[-6:] == ("runuser", "-u", "dev", "--", "wraithdock-desktop", "--seed-power")
    assert steps.index(seed) > next(i for i, s in enumerate(steps) if "check-dkms" in s.argv)


def test_the_development_user_logs_in_to_fish() -> None:
    """IMG-27: fish is the login shell, so the local and the remote terminal open it."""
    steps, _ = make_plan(DEV)
    useradd = next(s.argv for s in steps if "useradd" in s.argv)
    assert useradd[useradd.index("-s") + 1] == "/usr/bin/fish"
    assert "fish" in workloads.catalog()["core"].packages


def test_no_session_means_no_display_manager() -> None:
    plain = replace(TILE, desktop_session="", display_manager="sddm")
    assert "sddm" not in workloads.resolve(plain, workloads.catalog()).services


def test_session_choices_are_validated() -> None:
    assert set(model.SESSION_NAMES) == set(workloads.SESSIONS)
    assert model.validate(TILE) == []
    fields = {p.field for p in model.validate(replace(TILE, desktop_session="cde"))}
    assert "desktop_session" in fields
    fields = {p.field for p in model.validate(replace(TILE, display_manager="xdm"))}
    assert "display_manager" in fields
    no_workload = replace(TILE, workloads=("core",))
    assert "desktop_session" in {p.field for p in model.validate(no_workload)}


def test_any_file_manager_goes_with_any_session() -> None:
    """PROF-18: no fixed pairings."""
    for session in workloads.SESSIONS:
        for manager in ("wd:failbrauwser", "thunar", "dolphin", "nautilus"):
            config = replace(TILE, desktop_session=session, add_packages=(manager,))
            selection = workloads.resolve(config, workloads.catalog())
            assert manager in {*selection.packages, *selection.aur}


def test_the_plan_makes_the_chosen_session_the_default() -> None:
    steps, _ = make_plan(TILE)
    files = {s.file: s.content for s in steps if s.file}
    user = files["var/lib/AccountsService/users/dev"]
    assert "Session=tilewin" in user
    assert "Session=/usr/share/wayland-sessions/tilewin.desktop" in files["var/lib/sddm/state.conf"]


def test_the_user_is_logged_into_the_default_session_by_each_display_manager() -> None:
    """PROF-17: the disk passphrase already proved who is at the stick."""
    steps, _ = make_plan(TILE)
    files = {s.file: s.content for s in steps if s.file}
    sddm = files["etc/sddm.conf.d/20-wraithdock-autologin.conf"]
    assert "[Autologin]" in sddm and "User=dev" in sddm and "Session=tilewin.desktop" in sddm
    steps, _ = make_plan(replace(TILE, desktop_session="gnome", display_manager="gdm"))
    gdm = {s.file: s.content for s in steps if s.file}["etc/gdm/custom.conf"]
    assert "AutomaticLoginEnable=True" in gdm and "AutomaticLogin=dev" in gdm
    steps, _ = make_plan(replace(TILE, display_manager="lightdm"))
    light = {s.file: s.content for s in steps if s.file}
    conf = light["etc/lightdm/lightdm.conf.d/20-wraithdock-autologin.conf"]
    assert "autologin-user=dev" in conf and "autologin-session=tilewin" in conf
    argvs = [s.argv for s in steps]
    assert any(a[-3:] == ("groupadd", "-rf", "autologin") for a in argvs)  # its PAM checks it
    assert any(a[-3:] == ("-a", "dev", "autologin") for a in argvs)
    steps, _ = make_plan(replace(TILE, autologin=False))
    assert not any("autologin" in (s.file or "") for s in steps)
    assert model.loads(model.dumps(replace(TILE, autologin=False))).autologin is False


# -- secret scan of release packages and the ESP (IMG-22, REL AC-5) ------------------------------


# The samples are put together at run time: the sdist carries this file, and the release scan
# must not find them in it.
BEGIN = "-----BEGIN "


def test_the_secret_scan_finds_keys_hashes_ids_and_tokens(tmp_path: Path) -> None:
    from wraithdock.stick import scan

    clean = tmp_path / "clean"
    (clean / "EFI/BOOT").mkdir(parents=True)
    (clean / "EFI/BOOT/BOOTX64.EFI").write_bytes(b"MZ\0\0" + bytes(64))
    (clean / "loader.conf").write_text("timeout 3\n# the $6$ prefix marks SHA-512 crypt\n")
    (clean / "machine-id").write_text("uninitialized\n")
    assert scan.scan([clean]) == []
    dirty = tmp_path / "dirty"
    dirty.mkdir()
    (dirty / "id").write_text(BEGIN + "OPENSSH PRIVATE KEY-----\nb3Blbg==\n")
    hashed = "$".join(("", "y", "j9T", "abcdefghijklmnop", "ABCDEFGHIJKLMNOPQRSTUVWXYZ01234"))
    (dirty / "shadow").write_text(f"dev:{hashed}:1::\n")
    (dirty / "machine-id").write_text("0123456789abcdef0123456789abcdef\n")
    (dirty / "ssh_host_ed25519_key").write_text("x")
    (dirty / "env").write_text("TOKEN=" + "_".join(("ghp", "a" * 36)) + "\n")
    rules = sorted(f.rule for f in scan.scan([dirty]))
    assert rules == ["crypt-hash", "github-token", "host-key-file", "machine-id", "private-key"]


def test_the_scan_cli_fails_on_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "k").write_text(BEGIN + "RSA PRIVATE KEY-----\n")
    assert cli.main(["scan", str(tmp_path)]) == 1
    assert "private-key" in capsys.readouterr().out
    (tmp_path / "k").unlink()
    assert cli.main(["scan", str(tmp_path)]) == 0


def test_the_manifest_lists_each_packages_licences() -> None:
    """REL-15: the licence review reads the Arch package licences from the manifest."""
    qi = (
        "Name            : bash\nVersion         : 5.3\nLicenses        : GPL-3.0-or-later\n"
        "\nName            : zlib\nLicenses        : Zlib\n"
        "\nName            : linux-firmware\nLicenses        : GPL-2.0-only  custom\n"
        "                  LicenseRef-x\n"
    )
    assert build.licences(qi) == {
        "bash": ["GPL-3.0-or-later"],
        "zlib": ["Zlib"],
        "linux-firmware": ["GPL-2.0-only", "custom", "LicenseRef-x"],
    }


def test_a_workload_can_switch_on_multilib() -> None:
    """Proton's umu-launcher needs the 32-bit libraries: the Windows apps workload asks for
    multilib, and both the creation and the stick's own pacman configuration carry it."""
    from wraithdock.stick import build, workloads

    windows = workloads.catalog()["windows"]
    assert windows.repositories == ("multilib",)
    conf = build.pacman_conf("2026/12/01", ("multilib",))
    assert "\n[multilib]\nServer = https://archive.archlinux.org/repos/2026/12/01/" in conf
    with pytest.raises(ValueError, match="repositories"):
        workloads.parse("x", 'schema = 1\nname = "x"\ndescription = "x"\nrepositories = ["evil"]\n')


def test_the_package_check_can_ask_the_sticks_own_repositories(tmp_path: Path) -> None:
    """A workload's extra repository (multilib) may be missing on the builder: the check syncs
    a database of its own from the stick's pacman.conf and asks that one."""
    from unittest import mock

    from wraithdock.stick import workloads

    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> mock.Mock:
        calls.append(argv)
        return mock.Mock(stdout="lib32-x\n")

    with mock.patch("subprocess.run", run):
        query = workloads.sync_view("[options]\n[multilib]\n", tmp_path)
        assert workloads.missing(["lib32-x"], query) == []
    assert (tmp_path / "pacman.conf").read_text() == "[options]\n[multilib]\n"
    view = ["pacman", "--config", str(tmp_path / "pacman.conf"), "--dbpath", str(tmp_path / "db")]
    assert calls[0] == [*view, "-Sy"] and calls[1][:5] == view


def test_graphical_logins_get_the_console_keymaps_layout_and_us(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IMG-43: Xorg, localed and wlroots never read vconsole.conf."""
    from wraithdock.stick import build, regions

    kbd = tmp_path / "kbd-model-map"
    kbd.write_text(
        "de-latin1-nodeadkeys\tde\tpc105\tnodeadkeys\tterminate:ctrl_alt_bksp\t-\n"
        "us\tus\tpc105+inet\t-\tterminate:ctrl_alt_bksp\ten-US,en\n"
    )
    monkeypatch.setattr(regions, "KBD_MODEL_MAP", kbd)
    target = build.Target("/dev/null", 2**34, image=True)
    files = build.system_files(replace(DEV, keymap="de-latin1-nodeadkeys"), build.Ids(), target)
    x11 = files["etc/X11/xorg.conf.d/00-keyboard.conf"]
    assert 'Option "XkbLayout" "de,us"' in x11 and 'Option "XkbVariant" "nodeadkeys,"' in x11
    assert 'Option "XkbOptions" "terminate:ctrl_alt_bksp,grp:alt_shift_toggle"' in x11
    env = files["etc/environment.d/20-wraithdock-keyboard.conf"].splitlines()
    assert "XKB_DEFAULT_LAYOUT=de,us" in env and "XKB_DEFAULT_VARIANT=nodeadkeys," in env
    us = build.system_files(DEV, build.Ids(), target)
    assert 'Option "XkbLayout" "us"' in us["etc/X11/xorg.conf.d/00-keyboard.conf"]
    assert "XkbVariant" not in us["etc/X11/xorg.conf.d/00-keyboard.conf"]
    assert "grp:" not in us["etc/X11/xorg.conf.d/00-keyboard.conf"]  # one layout, no switching


def test_the_unlock_prompt_types_with_the_console_keymaps_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IMG-48: Plymouth reads only the XKB* lines of vconsole.conf; KEYMAP alone types US."""
    from wraithdock.stick import build, regions

    kbd = tmp_path / "kbd-model-map"
    kbd.write_text(
        "de-latin1-nodeadkeys\tde\tpc105\tnodeadkeys\tterminate:ctrl_alt_bksp\t-\n"
        "us\tus\tpc105+inet\t-\tterminate:ctrl_alt_bksp\ten-US,en\n"
    )
    monkeypatch.setattr(regions, "KBD_MODEL_MAP", kbd)
    target = build.Target("/dev/null", 2**34, image=True)
    files = build.system_files(replace(DEV, keymap="de-latin1-nodeadkeys"), build.Ids(), target)
    assert files["etc/vconsole.conf"].splitlines() == [
        "KEYMAP=de-latin1-nodeadkeys",
        "XKBLAYOUT=de",  # one layout: no Alt+Shift switch to US while typing the passphrase
        "XKBMODEL=pc105",
        "XKBVARIANT=nodeadkeys",
        "XKBOPTIONS=terminate:ctrl_alt_bksp",
    ]
    us = build.system_files(DEV, build.Ids(), target)["etc/vconsole.conf"].splitlines()
    assert us == ["KEYMAP=us", "XKBLAYOUT=us", "XKBMODEL=pc105+inet",
                  "XKBOPTIONS=terminate:ctrl_alt_bksp"]  # fmt: skip


def test_the_unlock_prompt_never_gives_up_into_emergency_mode() -> None:
    """IMG-48: systemd-cryptsetup gives up after three tries, and the root device after 90 s;
    either drops the stick into an emergency shell whose root account is locked."""
    from wraithdock.stick import build

    ids = build.Ids()
    options = build.cmdline(DEV, ids).split()
    assert "rootflags=subvol=@,x-systemd.device-timeout=0" in options
    steps = {s.file: s for s in plan_for(DEV) if s.file}
    loop = steps[build.UNLOCK_LOOP.lstrip("/")]
    assert loop.mode == 0o755 and loop.content.startswith("#!/bin/sh\n")
    dropin = steps[build.UNLOCK_DROPIN.lstrip("/")].content.splitlines()
    assert dropin[dropin.index("ExecStart=") + 1].startswith(f"ExecStart={build.UNLOCK_LOOP} %I ")
    assert "TimeoutSec=infinity" in dropin
    initcpio = build.mkinitcpio(DEV)
    assert f"FILES=({build.UNLOCK_LOOP} {build.UNLOCK_DROPIN})" in initcpio


def test_the_unlock_loop_pauses_longer_after_each_wrong_passphrase(tmp_path: Path) -> None:
    """IMG-48: a real shell runs the loop; systemd-cryptsetup, sleep and plymouth are stand-ins
    that refuse four passphrases, then take the fifth."""
    from wraithdock.stick import build

    script = tmp_path / "unlock-loop"
    script.write_text(build.unlock_loop())
    script.chmod(0o755)
    bin_, log = tmp_path / "bin", tmp_path / "log"
    bin_.mkdir()
    fakes = {
        "systemd-cryptsetup": f'echo "$*" >>{log}\n[ "$(grep -c attach {log})" -ge 5 ]\n',
        "sleep": f'echo "sleep $1" >>{log}\n',
        "plymouth": f'echo "plymouth $*" >>{log}\n',
    }
    for name, body in fakes.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}")
        (bin_ / name).chmod(0o755)
    env = {"PATH": f"{bin_}:/usr/bin:/bin"}
    done = subprocess.run(
        [str(script), "wd-test-no-such-mapper", "/dev/disk/by-uuid/x"], env=env, check=False
    )
    assert done.returncode == 0
    lines = log.read_text().splitlines()
    attaches = [line for line in lines if line.startswith("attach")]
    assert len(attaches) == 5
    assert attaches[0] == (
        "attach wd-test-no-such-mapper /dev/disk/by-uuid/x  discard,tries=1,password-cache=no"
    )
    assert [line for line in lines if line.startswith("sleep")] == [
        "sleep 1", "sleep 2", "sleep 4", "sleep 8"
    ]  # fmt: skip
    assert any("Wrong passphrase" in line for line in lines if line.startswith("plymouth"))


def test_the_unlock_pause_stops_growing_at_a_minute(tmp_path: Path) -> None:
    from wraithdock.stick import build

    script = tmp_path / "unlock-loop"
    script.write_text(build.unlock_loop())
    script.chmod(0o755)
    bin_, log = tmp_path / "bin", tmp_path / "log"
    bin_.mkdir()
    (bin_ / "systemd-cryptsetup").write_text(
        f'#!/bin/sh\necho attach >>{log}\n[ "$(grep -c attach {log})" -ge 10 ]\n'
    )
    (bin_ / "sleep").write_text(f'#!/bin/sh\necho "$1" >>{log}.sleep\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    env = {"PATH": f"{bin_}:/usr/bin:/bin"}
    assert subprocess.run([str(script), "wd-x", "/dev/null"], env=env, check=False).returncode == 0
    pauses = [int(x) for x in Path(f"{log}.sleep").read_text().split()]
    assert pauses == [1, 2, 4, 8, 16, 32, 60, 60, 60]


GERMAN = "xydox14041989 Zäh#ß"
# the physical keys a German keyboard types GERMAN with, as X key codes ("+": with Shift);
# the same keys on a US layout give "xzdox14041989 Y'h\\-"
GERMAN_KEYS = "53 52 40 32 53 10 13 19 13 10 18 17 18 65 +29 48 43 51 20"


def test_the_passphrase_typed_in_the_wizard_reaches_luks_byte_for_byte() -> None:
    """IMG-14, IMG-48: the wizard's fields, the secrets stream on the CLI's stdin, and the
    bytes the LUKS steps read on theirs are one and the same passphrase."""
    from wraithdock.stick import build, wizard

    config = replace(DEV, root="password")
    held = wizard.held_secrets(config, GERMAN, "pw dev", "pw root", [("home", "wifi key")])
    read, write = os.pipe()
    os.write(write, secrets.stream(held))
    os.close(write)
    args = argparse.Namespace(
        secrets_fd=read, generate_passphrase=False, passphrase_fd=None, dry_run=True,
        password_fd=[], wifi_fd=[],
    )  # fmt: skip
    got = cli.gather(config, args)
    feeds = build.feeds(config, got)
    assert feeds["passphrase"]() == GERMAN.encode()
    assert feeds["chpasswd"]() == b"dev:pw dev\nroot:pw root\n"
    luks = [s for s in plan_for(config) if s.stdin == "passphrase"]
    assert [s.argv[1] for s in luks] == ["luksFormat", "open"]  # both read the whole of stdin
    assert all(s.argv[s.argv.index("--key-file") + 1] == "-" for s in luks)


@contextlib.contextmanager
def wizard_display(*tools: str) -> Iterator[tuple[str, dict[str, str]]]:
    """A Python with PyGObject and the environment of a private Xvfb display for it."""
    from wraithdock.stick import build

    if missing := [t for t in ("Xvfb", *tools) if not shutil.which(t)]:
        pytest.skip(f"needs {', '.join(missing)}")
    probe = "import gi; gi.require_version('Gtk', '3.0')"
    gtk = [  # the wizard needs PyGObject, which a virtualenv may lack and the system has
        py
        for py in dict.fromkeys((sys.executable, shutil.which("python3") or "", "/usr/bin/python3"))
        if py and subprocess.run([py, "-c", probe], capture_output=True).returncode == 0
    ]
    if not gtk:
        pytest.skip("needs PyGObject and the GTK 3 bindings")
    x11 = Path("/tmp")  # noqa: S108 - where every X server keeps its lock and socket
    number = next(  # -displayfd alone picks :0 here, which another session's server holds
        n
        for n in range(90, 200)
        if not (x11 / f".X{n}-lock").exists() and not (x11 / ".X11-unix" / f"X{n}").exists()
    )
    read, write = os.pipe()
    xvfb = subprocess.Popen(
        ["Xvfb", f":{number}", "-displayfd", str(write), "-screen", "0", "1280x800x24",
         "-nolisten", "tcp", "-noreset"],  # a reset, when setxkbmap disconnects, drops the layout
        pass_fds=(write,), stderr=subprocess.DEVNULL,
    )  # fmt: skip
    os.close(write)
    try:
        said = b""
        while not said.endswith(b"\n") and (chunk := os.read(read, 16)):
            said += chunk  # the number and its newline come apart; Xvfb dies on a closed pipe
        os.close(read)
        assert said.strip(), "Xvfb did not start"
        src = str(Path(build.__file__).parents[2])
        env = {**os.environ, "DISPLAY": f":{number}", "GDK_BACKEND": "x11", "NO_AT_BRIDGE": "1",
               "PYTHONPATH": src}  # fmt: skip
        env.pop("WAYLAND_DISPLAY", None)
        yield gtk[0], env
    finally:
        xvfb.terminate()
        xvfb.wait()


@pytest.mark.slow
def test_a_passphrase_typed_on_a_german_keyboard_opens_the_disk(tmp_path: Path) -> None:
    """IMG-48: the wizard on a German desktop, typed with real key codes (XTest on Xvfb), then
    the plan's own LUKS step on an image file: the volume opens with what the keys say."""
    from wraithdock.stick import build

    presses, typed = tmp_path / "keys", tmp_path / "typed"
    presses.write_text(GERMAN_KEYS.replace(" ", "\n"))
    with wizard_display("setxkbmap", "cryptsetup") as (python, env):
        subprocess.run(["setxkbmap", "-layout", "de"], env=env, check=True)
        helper = Path(__file__).parent / "data" / "wizard_typing.py"
        done = subprocess.run(
            [python, str(helper), str(typed), str(presses)],
            env=env, capture_output=True, text=True, timeout=120, check=False,
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        assert "both fields agree" in done.stderr
    assert typed.read_bytes() == GERMAN.encode()

    image = tmp_path / "root.img"
    with image.open("wb") as f:
        f.truncate(32 * 2**20)
    step = next(s for s in plan_for(DEV) if s.argv[1:2] == ("luksFormat",))
    step = replace(step, argv=(*step.argv[:-1], "--pbkdf-memory", "65536", str(image)))
    build.run([step], {"passphrase": typed.read_bytes}, lambda _line: None, root=str(tmp_path))
    for phrase, opens in ((GERMAN, True), ("xzdox14041989 Y'h\\-", False)):
        check = subprocess.run(
            ["cryptsetup", "open", "--test-passphrase", "--key-file", "-", str(image)],
            input=phrase.encode(), capture_output=True, check=False,
        )  # fmt: skip
        assert (check.returncode == 0) == opens, (phrase, check.stderr)


EYES = """
from wraithdock.stick import wizard

w = wizard.Wizard(wizard.DemoHost(), wizard.DEMO)  # it asks for GTK 3 before anything else
Gtk, Gdk = w.Gtk, w.Gdk
w.add_wifi("home", "key")
end = Gtk.EntryIconPosition.SECONDARY
click = Gdk.Event.new(Gdk.EventType.BUTTON_PRESS)
fields = [w.current, w.passphrase, w.passphrase2, w.root_password, w.user_password,
          w.wifi_rows[0][1]]
for e in fields:
    seen = [(e.get_visibility(), e.get_icon_name(end))]
    e.emit("icon-press", end, click)
    seen.append((e.get_visibility(), e.get_icon_name(end)))
    e.emit("icon-press", end, click)
    seen.append((e.get_visibility(), e.get_icon_name(end)))
    print(seen)
w.generate()
print([(e.get_visibility(), e.get_icon_name(end)) for e in (w.passphrase, w.passphrase2)])
print(w.user.get_icon_name(end))
"""


@pytest.mark.slow
def test_every_secret_field_has_an_eye_to_show_what_was_typed() -> None:
    """IMG-25: the passphrase can be checked before the stick is made with it."""
    with wizard_display() as (python, env):
        done = subprocess.run(
            [python, "-c", EYES], env=env, capture_output=True, text=True, timeout=120,
            check=False,
        )  # fmt: skip
    assert done.returncode == 0, done.stderr
    *fields, generated, plain = done.stdout.splitlines()
    hidden, shown = (False, "view-reveal-symbolic"), (True, "view-conceal-symbolic")
    assert fields == [str([hidden, shown, hidden])] * 6
    assert generated == str([shown, shown])  # a generated passphrase is shown, to write down
    assert plain == "None"  # a field that is no secret has no eye


def test_a_new_stick_starts_from_this_machines_locale_keymap_and_timezone() -> None:
    """IMG-15: not US English and UTC on a German machine; a profile's own values still win."""

    class Bare(wizard.DemoHost):
        def this_machine(self) -> dict[str, str]:
            return {}

    c = wizard.fresh_config(wizard.DemoHost())
    assert (c.locale, c.keymap, c.timezone) == ("de_DE.UTF-8", "de-latin1", "Europe/Berlin")
    assert model.validate(replace(c, hostname="wd-forge")) == []
    bare = wizard.fresh_config(Bare())
    assert (bare.locale, bare.keymap, bare.timezone) == ("en_US.UTF-8", "us", "UTC")


def test_fish_finds_what_the_user_installed_for_themselves() -> None:
    """IMG-27, PROF-08: the agents' installers and npm's prefix put their programs into
    ~/.local/bin and tell only bash; the login shell is fish."""
    from wraithdock.stick import build

    files = build.system_files(DEV, build.Ids(), build.Target("/dev/null", 2**34, image=True))
    fish = files["etc/fish/conf.d/50-wraithdock-user-path.fish"]
    assert "fish_add_path --path --move $HOME/.local/bin" in fish


def test_the_previous_kernel_hook_runs_before_mkinitcpio_removes_the_image() -> None:
    """IMG-04: pacman runs hooks of one phase in file-name order, and mkinitcpio's
    60-mkinitcpio-remove deletes /boot/vmlinuz-linux before the upgrade."""
    from wraithdock.stick import build

    files = build.system_files(DEV, build.Ids(), build.Target("/dev/null", 2**34, image=True))
    hook = "etc/pacman.d/hooks/10-wraithdock-previous-kernel.hook"
    assert Path(hook).name < "60-mkinitcpio-remove.hook"
    assert "PreTransaction" in files[hook]


def test_the_previous_kernel_keeps_its_modules_across_the_upgrade(tmp_path: Path) -> None:
    """IMG-04: pacman deletes the old kernel's module tree; without it the previous entry
    cannot mount /boot. The hooks set it aside and put it back, and drop it one upgrade later."""
    from wraithdock.stick import build

    files = build.system_files(DEV, build.Ids(), build.Target("/dev/null", 2**34, image=True))
    assert "PostTransaction" in files["etc/pacman.d/hooks/90-wraithdock-previous-modules.hook"]
    keep = files["usr/local/lib/wraithdock/keep-previous-kernel.sh"]
    restore = files["usr/local/lib/wraithdock/restore-previous-modules.sh"]
    env = {"PATH": os.environ["PATH"], "WRAITHDOCK_ROOT": str(tmp_path)}
    modules = tmp_path / "usr/lib/modules"

    def install(version: str) -> None:
        tree = modules / version
        (tree / "kernel").mkdir(parents=True)
        (tree / "pkgbase").write_text("linux\n")
        (tree / "kernel/vfat.ko.zst").write_text(version)
        (tmp_path / "boot/vmlinuz-linux").write_text(version)
        (tmp_path / "boot/initramfs-linux.img").write_text(version)

    def upgrade(old: str, new: str) -> None:
        subprocess.run(["sh", "-c", keep], input="linux\n", env=env, text=True, check=True)
        shutil.rmtree(modules / old)  # what pacman does to the old package's files
        install(new)
        subprocess.run(["sh", "-c", restore], env=env, check=True)

    (tmp_path / "boot").mkdir()
    install("7.1-arch1-1")
    upgrade("7.1-arch1-1", "7.2-arch1-1")
    assert (tmp_path / "boot/vmlinuz-linux-previous").read_text() == "7.1-arch1-1"
    assert (modules / "7.1-arch1-1/kernel/vfat.ko.zst").read_text() == "7.1-arch1-1"
    assert (modules / "7.2-arch1-1/kernel/vfat.ko.zst").exists()
    assert not (modules / ".wraithdock-previous").exists()
    upgrade("7.2-arch1-1", "7.3-arch1-1")
    assert sorted(p.name for p in modules.iterdir()) == ["7.2-arch1-1", "7.3-arch1-1"]
    assert (tmp_path / "boot/vmlinuz-linux-previous").read_text() == "7.2-arch1-1"


def test_a_cut_off_download_is_tried_again(tmp_path: Path) -> None:
    """An Arch mirror resetting its streams fails one pacstrap transaction, not the stick."""
    from wraithdock.stick import build

    counter = tmp_path / "tries"
    flaky = f'n=$(cat {counter} 2>/dev/null || echo 0); echo $((n+1)) > {counter}; [ "$n" -ge 1 ]'
    done = subprocess.run(["sh", "-c", build.RETRY, "pacstrap", "sh", "-c", flaky],
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"]}
                          | {"RETRY_PAUSE": "0"})  # fmt: skip
    assert done.returncode == 0 and counter.read_text().strip() == "2", done.stderr
    assert "pacstrap failed, trying again (1 of 2)" in done.stderr


def test_build_sources_takes_a_stage_the_repositories_and_the_specs() -> None:
    args = cli.parser().parse_args(
        [
            "build-sources",
            "--stage",
            "/x",
            "--repositories",
            "chaotic",
            "--",
            "a",
            "git+https://h/b.git",
        ]
    )
    assert args.stage == Path("/x") and args.repositories == "chaotic"
    assert args.specs == ["a", "git+https://h/b.git"]


def test_the_wizard_verb_hands_node_and_stick_to_the_wizard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wraithdock.stick import wizard

    seen: list[list[str]] = []

    def main(argv: list[str]) -> int:
        seen.append(list(argv))
        return 0

    monkeypatch.setattr(wizard, "main", main)
    assert cli.main(["wizard", "--node", "0b6f-node"]) == 0  # IMG-45: Configure… runs this
    assert cli.main(["wizard", "--stick", "/dev/sdc"]) == 0  # IMG-47
    assert seen == [["--node", "0b6f-node"], ["--stick", "/dev/sdc"]]


def test_the_agents_appear_in_the_app_list_and_open_in_a_terminal(tmp_path: Path) -> None:
    """PROF-30: a workload's command-line programs get desktop entries with Terminal=true, so
    the node's app list (NODE-10) offers them; fish runs them, which finds ~/.local/bin."""
    from wraithdock.node import sessions

    catalog = workloads.catalog()
    assert catalog["ai-agents"].terminal_apps["claude"] == "Claude Code"
    config = replace(DEV, workloads=("core", "ai-agents"))
    selection = workloads.resolve(config, catalog)
    assert {"claude", "codex", "copilot", "agy", "opencode"} <= set(selection.terminal_apps)
    steps = build.plan(config, selection, build.Target("x.img", 2**35, image=True), build.Ids())
    files = {s.file: s.content for s in steps if s.file}
    entry = files["usr/share/applications/wraithdock-claude.desktop"]
    (tmp_path / "wraithdock-claude.desktop").write_text(entry)
    app = sessions.desktop_entries([tmp_path])["wraithdock-claude.desktop"]
    assert app["name"] == "Claude Code" and app["terminal"] == "true"
    assert sessions.exec_argv(app["exec"]) == ["fish", "-c", "claude"]


def test_a_terminal_app_must_be_a_plain_command_name() -> None:
    text = 'schema = 1\nname = "x"\ndescription = "x"\npackages = []\n[terminal_apps]\n'
    assert workloads.parse("x", text + 'tool = "Tool"\n').terminal_apps == {"tool": "Tool"}
    with pytest.raises(ValueError, match="terminal_apps"):
        workloads.parse("x", text + '"rm -rf ~" = "Gone"\n')


def test_the_3d_workload_starts_blender_with_opengl_on_the_remote_display() -> None:
    """NODE-11: written where the node's launch reads it, for the selected workloads only."""
    catalog = workloads.catalog()
    assert catalog["3d"].remote_args["blender.desktop"] == ("--gpu-backend", "opengl")
    config = replace(DEV, workloads=("core", "3d"))
    selection = workloads.resolve(config, catalog)
    steps = build.plan(config, selection, build.Target("x.img", 2**35, image=True), build.Ids())
    files = {s.file: s.content for s in steps if s.file}
    written = json.loads(files["usr/share/wraithdock/remote-args.json"])
    assert written == {"schema": 1, "apps": {"blender.desktop": ["--gpu-backend", "opengl"]}}
    with pytest.raises(ValueError, match="remote_args"):
        workloads.parse("x", 'schema = 1\nname = "x"\ndescription = "x"\n'
                        '[remote_args]\n"blender.desktop" = "--gpu-backend opengl"\n')  # fmt: skip


def test_every_stick_with_remote_windows_has_a_file_and_a_task_manager() -> None:
    """PROF-31: failBrauwser and tanksManager, without choosing them; removing them still works."""
    plain = replace(DEV, workloads=("core", "remote-gui"), add_packages=(), remove_packages=())
    chosen = {"wd:failbrauwser", "wd:tanksmanager"}
    assert chosen <= set(workloads.resolve(plain, workloads.catalog()).aur)
    without = replace(plain, remove_packages=("wd:tanksmanager",))
    assert "wd:tanksmanager" not in workloads.resolve(without, workloads.catalog()).aur
    for spec in chosen:
        assert Path(sources.parse(spec).location, "PKGBUILD").is_file()


def test_a_stick_does_not_listen_for_llmnr() -> None:
    """NODE-04, PROF-19: Avahi does the discovery; systemd-resolved's default would open port
    5355 on every network the stick visits."""
    target = build.Target("x.img", 2**35, image=True)
    steps = build.plan(DEV, workloads.resolve(DEV, workloads.catalog()), target, build.Ids())
    files = {s.file: s.content for s in steps if s.file}
    assert files["etc/systemd/resolved.conf.d/50-wraithdock.conf"] == "[Resolve]\nLLMNR=no\n"


def test_only_the_wifi_ticked_for_boot_unlock_reaches_the_initramfs() -> None:
    """IMG-50: one tick per network; a tick is only for a network the stick knows."""
    config = replace(DEV, wifi=("home 5G", "café"), unlock_wifi=("home 5G",))
    assert not model.validate(config)
    assert model.validate(replace(config, unlock_wifi=("lab",)))[0].field == "unlock_wifi"
    assert model.loads(model.dumps(config)).unlock_wifi == ("home 5G",)
    assert model.StickConfig("wd-x", DEV.users).unlock_wifi == ()  # none unless ticked
    (step,) = [s for s in plan_for(config) if "boot unlock" in s.what]
    assert step.argv[-2:] == ("--allow-hex", b"home 5G".hex())
    setup = next(i for i, s in enumerate(plan_for(config)) if "unlock-setup" in s.argv)
    assert plan_for(config).index(step) > setup
    plain = replace(config, unlock_wifi=())
    (step,) = [s for s in plan_for(plain) if "boot unlock" in s.what]
    assert step.argv[-1] == "--allow-hex"  # nothing ticked: nothing goes in
    assert not [
        s for s in plan_for(replace(config, remote_unlock=False)) if "boot unlock" in s.what
    ]


BOOT_UNLOCK = """
from wraithdock.stick import wizard

w = wizard.Wizard(wizard.DemoHost(), wizard.DEMO)
w.add_wifi("office", "key two")
print([(n.get_text(), u.get_active(), u.get_label()) for n, _, u, _ in w.wifi_rows])
w.wifi_rows[-1][2].set_active(True)
print(w.read().unlock_wifi)
w.remote.set_active(False)
print([u.get_sensitive() for _, _, u, _ in w.wifi_rows])
"""


def test_each_wifi_row_has_a_boot_unlock_tick() -> None:
    with wizard_display() as (python, env):
        done = subprocess.run(
            [python, "-c", BOOT_UNLOCK], env=env, capture_output=True, text=True, timeout=120,
            check=False,
        )  # fmt: skip
    assert done.returncode == 0, done.stderr
    rows, chosen, sensitive = done.stdout.splitlines()
    assert rows == str([("home-5g", True, "Boot unlock"), ("office", False, "Boot unlock")])
    assert chosen == str(("home-5g", "office"))
    assert sensitive == str([False, False])  # without remote unlock no network goes in


def test_a_stick_with_a_desktop_shows_the_remote_apps_and_terminals_there_too() -> None:
    """NODE-20: on any desktop session; a stick without one has no screen session to show."""
    from wraithdock.node import mirror

    for session in ("tilewin", "gnome"):
        steps, _ = make_plan(replace(TILE, desktop_session=session, display_manager="gdm"))
        files = {s.file: s.content for s in steps if s.file}
        assert files["etc/xdg/autostart/wraithdock-mirror.desktop"] == mirror.AUTOSTART
    steps, _ = make_plan(replace(TILE, desktop_session=""))
    assert not any(s.file == "etc/xdg/autostart/wraithdock-mirror.desktop" for s in steps)


def test_stick_installs_the_mirror_launcher(tmp_path: Path) -> None:
    from wraithdock.stick.cli import install_self

    (tmp_path / "usr/bin").mkdir(parents=True)
    install_self(tmp_path)
    assert (tmp_path / "usr/bin/wraithdock-mirror").stat().st_mode & 0o111


def test_the_swapfile_takes_a_quarter_of_the_stick_unless_sized() -> None:
    """IMG-36: automatic (0) is a quarter of the stick, at least 1 and at most 16 GiB; a size
    chosen is kept; the @swap subvolume comes with any swapfile."""
    auto, chosen = model.Tuning(), model.Tuning(swapfile_gib=5)
    gib = 2**30
    assert [build.swapfile_gib(auto, n * gib) for n in (2, 8, 24, 64, 256)] == [1, 2, 6, 16, 16]
    assert build.swapfile_gib(chosen, 8 * gib) == 5
    for tuning, size, want in ((auto, 24, "6g"), (chosen, 24, "5g")):
        target = build.Target("x.img", size * gib, image=True)
        steps = build.plan(replace(DEV, tuning=tuning), workloads.resolve(DEV,
                           workloads.catalog()), target, build.Ids())  # fmt: skip
        (swap,) = [s for s in steps if "mkswapfile" in s.argv]
        assert swap.argv[swap.argv.index("--size") + 1] == want
        fstab = next(s.content for s in steps if s.file == "etc/fstab")
        assert "subvol=@swap" in fstab
