"""`wraithdock-stick create --device`: the whole path to a real stick, short of writing to it.

PRD-02 IMG-11..13, checklist 2.15. The listing, root, the confirmation and the build runner are
stand-ins, so nothing here touches a block device; what is checked is which disk the plan names,
that the serial is typed and checked again before the first write, and that the stick is synced
and ejected afterwards without the eject deciding the outcome (an enclosure may refuse it).
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from wraithdock.stick import build, cli, devices, model

CONFIG = model.StickConfig(hostname="wd-device", users=(model.User("dev", passwordless=True),))


def disk(name: str, serial: str | None = None, **kw: object) -> dict[str, object]:
    return {
        "name": name,
        "path": f"/dev/{name}",
        "size": 64 * 10**9,
        "type": "disk",
        "rm": True,
        "hotplug": True,
        "tran": "usb",
        "model": "Stick",
        "serial": f"S-{name}" if serial is None else serial,
        "mountpoints": [None],
        "fstype": None,
    } | kw


SYSTEM = disk(
    "nvme0n1",
    rm=False,
    hotplug=False,
    tran="nvme",
    children=[{"name": "nvme0n1p2", "type": "part", "mountpoints": ["/"]}],
)


@dataclass
class Host:
    """What `create` sees of the builder, and what it did there, in order."""

    listings: list[list[dict[str, object]]]
    typed: str = ""
    eject_status: int = 0
    events: list[tuple[str, ...]] = field(default_factory=list)
    steps: list[build.Step] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)

    def lsblk(self) -> str:
        self.events.append(("lsblk",))
        current = self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
        return json.dumps({"blockdevices": current})

    def input(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.typed

    def run(
        self,
        steps: list[build.Step],
        feeds: Mapping[str, Callable[[], bytes]],
        log: Callable[[str], None],
    ) -> None:
        self.events.append(("build",))
        self.steps = steps
        assert feeds["passphrase"]() == b"correct horse battery staple"

    def subprocess_run(self, argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        self.events.append(tuple(argv))
        return subprocess.CompletedProcess(argv, self.eject_status)


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Iterator[Host]:
    fake = Host(listings=[[disk("sdb"), SYSTEM]])
    monkeypatch.setattr(devices, "lsblk", fake.lsblk)
    monkeypatch.setattr(build, "run", fake.run)
    monkeypatch.setattr(build, "missing_tools", lambda *_a, **_k: [])
    monkeypatch.setattr("wraithdock.stick.cli.os.geteuid", lambda: 0)
    monkeypatch.setattr("wraithdock.stick.cli.os.sync", lambda: fake.events.append(("sync",)))
    monkeypatch.setattr("wraithdock.stick.cli.subprocess.run", fake.subprocess_run)
    monkeypatch.setattr("builtins.input", fake.input)
    yield fake


def create(tmp_path: Path, device: str, *extra: str) -> int:
    profile = tmp_path / "p.wdstick.toml"
    model.save(CONFIG, profile)
    r, w = os.pipe()
    os.write(w, b"correct horse battery staple")
    os.close(w)
    try:
        argv = ["create", "--profile", str(profile), "--device", device, "--skip-size-check"]
        return cli.main([*argv, "--passphrase-fd", str(r), *extra])
    finally:
        with contextlib.suppress(OSError):  # read and closed when the secret was taken
            os.close(r)


def named(steps: list[build.Step]) -> set[str]:
    return {arg for step in steps for arg in step.argv if arg.startswith("/dev/")}


def test_the_confirmed_stick_is_written_then_synced_and_ejected(
    host: Host, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    host.typed = "S-sdb\n"
    assert create(tmp_path, "/dev/sdb") == 0
    assert host.prompts and "/dev/sdb" in host.prompts[0] and "S-sdb" in host.prompts[0]
    disks = named(host.steps) - {d for d in named(host.steps) if d.startswith("/dev/mapper/")}
    assert disks == {"/dev/sdb", "/dev/sdb1", "/dev/sdb2"}
    assert not any("losetup" in step.argv for step in host.steps)  # a stick, not an image
    assert host.events == [("lsblk",), ("lsblk",), ("build",), ("sync",), ("eject", "/dev/sdb")]
    assert "created wd-device on /dev/sdb" in capsys.readouterr().out


def test_a_refused_eject_still_leaves_a_created_stick(host: Host, tmp_path: Path) -> None:
    host.typed, host.eject_status = "S-sdb", 1  # the enclosure in docs/compatibility/hardware.md
    assert create(tmp_path, "/dev/sdb") == 0
    assert host.events[-1] == ("eject", "/dev/sdb")


def test_anything_but_the_serial_writes_nothing(host: Host, tmp_path: Path) -> None:
    for typed in ("yes", "wipe", "s-sdb", ""):
        host.typed = typed
        assert create(tmp_path, "/dev/sdb") == 1
    assert ("build",) not in host.events and ("sync",) not in host.events
    assert not any(event[0] == "eject" for event in host.events)


def test_a_stick_swapped_after_the_confirmation_is_never_written(
    host: Host, tmp_path: Path
) -> None:
    host.listings = [[disk("sdb"), SYSTEM], [disk("sdb", serial="OTHER"), SYSTEM]]
    host.typed = "S-sdb"
    with pytest.raises(RuntimeError, match="changed: serial"):
        create(tmp_path, "/dev/sdb")
    assert host.events == [("lsblk",), ("lsblk",)]


def test_a_stick_mounted_after_the_confirmation_is_never_written(
    host: Host, tmp_path: Path
) -> None:
    mounted = disk("sdb", children=[{"name": "sdb1", "type": "part", "mountpoints": ["/media/s"]}])
    host.listings = [[disk("sdb"), SYSTEM], [mounted, SYSTEM]]
    host.typed = "S-sdb"
    with pytest.raises(RuntimeError, match="mounted at /media/s"):
        create(tmp_path, "/dev/sdb")
    assert ("build",) not in host.events


def test_yes_skips_the_typed_serial_but_not_the_recheck(host: Host, tmp_path: Path) -> None:
    assert create(tmp_path, "/dev/sdb", "--yes") == 0
    assert host.prompts == []
    assert host.events[:3] == [("lsblk",), ("lsblk",), ("build",)]


@pytest.mark.parametrize(
    ("listing", "device", "reason"),
    [
        ([disk("sdb"), SYSTEM], "/dev/nvme0n1", "the running system boots from it"),
        (
            [disk("sdb", children=[{"name": "sdb1", "type": "part", "mountpoints": ["/m"]}])],
            "/dev/sdb",
            "mounted at /m",
        ),  # fmt: skip
        ([disk("sdb", serial="")], "/dev/sdb", "reports no serial number"),
        ([disk("sdb", rm=False, hotplug=False, tran="sata")], "/dev/sdb", "not removable"),
    ],
)
def test_a_refused_disk_is_turned_down_before_any_question(
    host: Host,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    listing: list[dict[str, object]],
    device: str,
    reason: str,
) -> None:
    host.listings = [listing]
    assert create(tmp_path, device) == 3
    assert reason in capsys.readouterr().err
    assert host.prompts == [] and ("build",) not in host.events


def test_a_fixed_disk_is_taken_only_with_allow_fixed(host: Host, tmp_path: Path) -> None:
    host.listings = [[disk("sdc", rm=False, hotplug=False, tran="sata")]]
    host.typed = "S-sdc"
    assert create(tmp_path, "/dev/sdc", "--allow-fixed") == 0
    assert "/dev/sdc2" in named(host.steps)


def test_a_disk_that_is_not_listed_is_no_target(host: Host, tmp_path: Path) -> None:
    with pytest.raises(LookupError, match="not a whole disk"):
        create(tmp_path, "/dev/sdb1")
    assert host.prompts == [] and ("build",) not in host.events


@pytest.mark.parametrize(
    ("device", "first", "second"),
    [
        ("/dev/sdb", "/dev/sdb1", "/dev/sdb2"),
        ("/dev/mmcblk0", "/dev/mmcblk0p1", "/dev/mmcblk0p2"),
        ("/dev/nvme1n1", "/dev/nvme1n1p1", "/dev/nvme1n1p2"),
    ],
)
def test_partitions_follow_the_kernels_naming(
    host: Host, tmp_path: Path, device: str, first: str, second: str
) -> None:
    name = device.removeprefix("/dev/")
    host.listings, host.typed = [[disk(name)]], f"S-{name}"
    assert create(tmp_path, device) == 0
    assert {device, first, second} <= named(host.steps)


def test_a_dry_run_on_a_device_asks_and_writes_nothing(
    host: Host, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert create(tmp_path, "/dev/sdb", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "plan for wd-device on /dev/sdb" in out and "sfdisk --wipe always /dev/sdb" in out
    assert host.prompts == [] and host.events == [("lsblk",)]
