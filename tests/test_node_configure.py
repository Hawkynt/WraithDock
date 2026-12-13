"""`wraithdock-node config`: the wizard's change carried out on the node (IMG-45, 46)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from wraithdock.node import configure, luks
from wraithdock.stick import build, model, reconfigure, secrets

BASE = model.StickConfig("forge", (model.User("dev", ("wheel",)),), wifi=("home",))
REFIND = (
    'menuentry "forge" {\n    loader /vmlinuz-linux\n    options "root=/dev/mapper/forge rw"\n}\n'
)


def request(new: model.StickConfig, held: secrets.Secrets) -> bytes:
    return configure.request(BASE, new, held)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        steps: list[build.Step],
        feed: Mapping[str, Callable[[], bytes]],
        log: Callable[[str], None],
        root: str,
        values: Mapping[str, str],
    ) -> None:
        fed = {s.stdin: feed[s.stdin]() for s in steps if s.stdin}
        self.calls.append({"steps": steps, "fed": fed, "root": root, "values": dict(values)})


def test_apply_runs_the_difference_on_slash_and_keeps_the_profile(tmp_path: Path) -> None:
    (tmp_path / "boot/EFI/BOOT").mkdir(parents=True)
    (tmp_path / "boot/EFI/BOOT/refind.conf").write_text(REFIND)
    new = replace(model.with_preset(BASE, "low-latency-gui"), timezone="Europe/Berlin")
    held = secrets.Secrets(passwords={"dev": secrets.Secret("s3cret")})
    run, lines = Recorder(), list[str]()
    code = configure.apply(request(new, held), tmp_path, run, lambda: "/dev/sda2", lines.append)
    assert code == 0
    call = run.calls[0]
    assert call["values"] == {"options": "root=/dev/mapper/forge rw", "root": str(tmp_path)}
    assert call["root"] == str(tmp_path) and call["fed"]["chpasswd"] == b"dev:s3cret\n"
    assert lines[0] == f"plan: {len(call['steps'])} steps"
    assert any(line.startswith("note: kernel linux-zen") for line in lines)
    assert model.load(tmp_path / reconfigure.PROFILE) == new
    assert '"selected_workloads"' in (tmp_path / configure.MANIFEST).read_text()


def test_a_refused_change_runs_nothing(tmp_path: Path) -> None:
    run, lines = Recorder(), list[str]()
    renamed = replace(BASE, hostname="anvil")
    assert (
        configure.apply(request(renamed, secrets.Secrets()), tmp_path, run, log=lines.append) == 2
    )
    assert run.calls == [] and lines[0].startswith("refused: hostname")
    assert not (tmp_path / reconfigure.PROFILE).exists()


def test_the_disk_passphrase_change_finds_the_disk_and_feeds_both(tmp_path: Path) -> None:
    held = secrets.Secrets(secrets.Secret("old"), new_passphrase=secrets.Secret("brand new"))
    run = Recorder()
    configure.apply(request(BASE, held), tmp_path, run, lambda: "/dev/sda2", lambda _: None)
    assert run.calls[0]["values"] == {"disk": "/dev/sda2", "root": str(tmp_path)}
    assert luks.framed(run.calls[0]["fed"]["rekey"]) == [b"old", b"brand new"]


def test_show_prefers_the_kept_profile_and_reads_back_otherwise(tmp_path: Path) -> None:
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc/locale.conf").write_text("LANG=de_DE.UTF-8\n")
    shown = model.loads(configure.show(tmp_path, "dev", "forge", lambda: ["home"]))
    assert (shown.hostname, shown.locale, shown.wifi) == ("forge", "de_DE.UTF-8", ("home",))
    kept = tmp_path / reconfigure.PROFILE
    kept.parent.mkdir(parents=True)
    model.save(BASE, kept)
    assert model.loads(configure.show(tmp_path, "x", "y", list)) == BASE


def test_boot_options_come_from_the_boot_menu(tmp_path: Path) -> None:
    (tmp_path / "boot/EFI/BOOT").mkdir(parents=True)
    (tmp_path / "boot/EFI/BOOT/refind.conf").write_text(REFIND)
    assert configure.boot_options(tmp_path) == "root=/dev/mapper/forge rw"


def test_a_password_line_sudo_left_unread_is_dropped(tmp_path: Path) -> None:
    run = Recorder()
    unread = b"my-password\n" + request(replace(BASE, timezone="Europe/Vienna"), secrets.Secrets())
    assert configure.apply(unread, tmp_path, run, log=lambda _: None) == 0
    assert run.calls[0]["steps"][0].argv[-2].endswith("Europe/Vienna")


def test_packages_built_elsewhere_are_staged_and_installed(tmp_path: Path) -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "browsers"))
    held = secrets.Secrets()
    sent = {"google-chrome-1-1-x86_64.pkg.tar.zst": b"PKG"}
    old = tmp_path / reconfigure.STAGED.lstrip("/") / "stale.pkg.tar.zst"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"OLD")
    run = Recorder()
    req = configure.request(BASE, new, held, "sent", sent)
    assert configure.apply(req, tmp_path, run, lambda: "/dev/sda2", lambda _: None) == 0
    staged = tmp_path / reconfigure.STAGED.lstrip("/")
    assert {p.name: p.read_bytes() for p in staged.iterdir()} == sent
    assert not [s for s in run.calls[0]["steps"] if "build-source" in s.argv]


def test_sent_sources_without_packages_are_refused(tmp_path: Path) -> None:
    new = replace(BASE, workloads=(*BASE.workloads, "browsers"))
    run = Recorder()
    req = configure.request(BASE, new, secrets.Secrets(), "sent", {})
    assert configure.apply(req, tmp_path, run, lambda: "/dev/sda2", lambda _: None) != 0
    assert run.calls == []


def test_a_package_name_may_not_leave_the_staging_directory() -> None:
    req = configure.request(BASE, BASE, secrets.Secrets(), "sent", {"../evil.pkg.tar.zst": b""})
    try:
        configure.parse(req)
    except ValueError:
        return
    raise AssertionError("a path in a package name was accepted")
