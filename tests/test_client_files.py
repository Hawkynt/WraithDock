"""A node's files in this computer's file manager and file dialogs (PRD-06 DESK-21, AC-7)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from wraithdock.client import cli, files, registry, settings


@pytest.fixture(autouse=True)
def private_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))


def node(name: str = "forge", user: str = "dev", client_id: str = "ab" * 16) -> registry.Node:
    return registry.Node(id=f"{name}-id", name=name, user=user, client_id=client_id, state="online")


def test_a_node_s_files_are_its_home_over_sftp_through_its_alias() -> None:
    assert files.location(node()) == "sftp://wd-forge/home/dev"
    assert files.location(node("wd-anvil", "claudette")) == "sftp://wd-anvil/home/claudette"
    for hostile in ("dev/../root", "a b", "$(id)", "", "-x"):
        assert files.location(node(user=hostile)) == "sftp://wd-forge/"  # its root, never a guess


def test_bound_nodes_join_the_sidebar_and_other_bookmarks_stay_as_they_were() -> None:
    mine = "file:///home/me/Projekte Projekte\nsmb://nas/share\n\nsftp://wd-forge/home/dev forge\n"
    text = files.bookmarks(mine, [node(), node("anvil", "claudette"), node("gone", client_id="")])
    assert text == mine + (
        "sftp://wd-anvil/home/claudette anvil (WraithDock)\n"
        "sftp://wd-forge/home/dev forge (WraithDock)\n"
    )
    assert files.bookmarks(text, [node()]) == mine + "sftp://wd-forge/home/dev forge (WraithDock)\n"
    assert files.bookmarks(text, []) == mine  # unbind: only our entries go
    assert files.bookmarks("", [node()]) == "sftp://wd-forge/home/dev forge (WraithDock)\n"


def test_the_sidebar_file_is_written_only_when_it_changes_and_can_be_switched_off(
    tmp_path: Path,
) -> None:
    path = tmp_path / "gtk-3.0/bookmarks"
    assert files.write_bookmarks([node()], path)
    assert path.read_text() == "sftp://wd-forge/home/dev forge (WraithDock)\n"
    assert not files.write_bookmarks([node()], path)
    path.write_text("file:///tmp tmp\n" + path.read_text())
    assert files.write_bookmarks([node()], path, enabled=False)
    assert path.read_text() == "file:///tmp tmp\n"
    assert not files.write_bookmarks([], tmp_path / "none/bookmarks")  # nothing to say, no file
    assert not (tmp_path / "none").exists()


def test_files_mounts_the_home_then_opens_it_in_the_file_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[list[str]] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(shutil, "which", lambda tool: f"/usr/bin/{tool}")
    assert files.open_files(node(), run) == ""
    assert ran == [
        ["gio", "mount", "--", "sftp://wd-forge/home/dev"],
        ["gio", "info", "-a", "standard::type", "--", "sftp://wd-forge/home/dev"],
        ["gio", "open", "--", "sftp://wd-forge/home/dev"],
    ]

    def mounted(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        code = 2 if argv[1] == "mount" else 0  # "already mounted", in the user's language
        return subprocess.CompletedProcess(argv, code, "", "gio: Ort ist bereits eingehängt\n")

    assert files.open_files(node(), mounted) == ""

    def refused(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 2, "", "gio: Permission denied\n")

    assert "Permission denied" in files.open_files(node(), refused)
    monkeypatch.setattr(shutil, "which", lambda tool: None)
    assert "gvfs" in files.open_files(node(), run)


def test_files_is_a_verb_with_a_node_and_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli.parser().parse_args(["files", "forge"]).node == "forge"
    assert settings.Settings().file_bookmarks
    reg = registry.Registry()
    reg.save(node())
    opened: list[str] = []
    monkeypatch.setattr(cli, "probe", lambda _reg, _node: 0)

    def open_files(n: registry.Node) -> str:
        opened.append(n.name)
        return ""

    monkeypatch.setattr(files, "open_files", open_files)
    assert cli.main(["files", "forge"]) == 0
    assert opened == ["forge"]
    monkeypatch.setattr(files, "open_files", lambda n: "gio: no route to host")
    assert cli.main(["files", "forge"]) != 0


def test_unbind_takes_the_node_out_of_the_sidebar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wraithdock.client import ssh

    reg = registry.Registry()
    forge, anvil = node(), node("anvil", "claudette")
    for n in (forge, anvil):
        reg.save(n)
        reg.keys(n.id).mkdir(parents=True, exist_ok=True)
    path = files.bookmarks_path()
    path.parent.mkdir(parents=True)
    path.write_text("file:///tmp tmp\n")
    files.write_bookmarks(list(reg.nodes()), path)
    monkeypatch.setattr(ssh, "revoke_self", lambda _reg, _node: True)
    assert cli.main(["unbind", "forge"]) == 0
    assert (
        path.read_text() == "file:///tmp tmp\nsftp://wd-anvil/home/claudette anvil (WraithDock)\n"
    )
    assert replace(forge, client_id="").bound is False


def test_the_client_service_puts_every_bound_node_in_the_sidebar_as_it_comes_and_goes() -> None:
    """DESK-21: no step of bind or of the user's: the service's tick keeps the entries."""
    from wraithdock.client import service

    reg = registry.Registry()
    path = files.bookmarks_path()
    path.parent.mkdir(parents=True)
    path.write_text("file:///tmp tmp\n")
    svc = service.Service()
    gio = Gio()
    svc.mounts = files.Mounts(listed=gio.listed, launch=gio.launch)
    forge, anvil = node(), node("anvil", "claudette")

    def tick() -> str:
        for n in reg.nodes():
            svc.due[n.id] = float("inf")  # no probe: nothing here reaches a network
        svc.tick(0.0)
        return path.read_text()

    reg.save(forge)
    assert tick() == "file:///tmp tmp\nsftp://wd-forge/home/dev forge (WraithDock)\n"
    assert gio.started == [["gio", "mount", "--", "sftp://wd-forge/home/dev"]]  # and mounted
    reg.save(anvil)  # bound later, by the CLI, the manager or a pre-bound stick
    assert tick() == (
        "file:///tmp tmp\n"
        "sftp://wd-anvil/home/claudette anvil (WraithDock)\n"
        "sftp://wd-forge/home/dev forge (WraithDock)\n"
    )
    reg.delete(forge)
    assert tick() == "file:///tmp tmp\nsftp://wd-anvil/home/claudette anvil (WraithDock)\n"
    settings.save(settings.Settings(file_bookmarks=False))
    assert tick() == "file:///tmp tmp\n"


class Gio:
    """`gio mount -l` as GVFS answers it, and the mounts and unmounts started in the background."""

    def __init__(self, mounted: str = "") -> None:
        self.mounted = mounted
        self.started: list[list[str]] = []
        self.running = False

    def listed(self) -> str:
        return self.mounted

    def launch(self, argv: list[str]) -> Callable[[], bool]:
        self.started.append(argv)
        return lambda: self.running


def test_an_online_node_is_mounted_so_file_managers_list_it_at_once() -> None:
    """DESK-21: file managers that list mounts but no network bookmarks (failBrauwser) show the
    node as soon as it is online; offline, unbound or switched off, its mount goes."""
    gio = Gio("Mount(0): Musik on nas -> smb://nas/musik/\n")
    mounts = files.Mounts(listed=gio.listed, launch=gio.launch)
    forge, anvil = node(), replace(node("anvil", "claudette"), state="offline")
    mounts.sync([forge, anvil], enabled=True, now=0.0)
    assert gio.started == [["gio", "mount", "--", "sftp://wd-forge/home/dev"]]
    gio.running = True
    mounts.sync([forge, anvil], enabled=True, now=1.0)  # still mounting: not a second gio
    assert len(gio.started) == 1
    gio.running = False
    mounts.sync([forge, anvil], enabled=True, now=2.0)  # it failed: not again within a minute
    assert len(gio.started) == 1
    mounts.sync([forge, anvil], enabled=True, now=62.0)
    assert len(gio.started) == 2
    gio.started.clear()
    gio.mounted += (
        "Mount(1): wd-forge -> sftp://wd-forge/\nMount(2): wd-anvil -> sftp://wd-anvil/\n"
    )
    mounts.sync([forge, anvil], enabled=True, now=63.0)
    assert gio.started == [["gio", "mount", "-u", "-f", "--", "sftp://wd-anvil/"]]  # not nas
    gio.started.clear()
    mounts.sync([anvil], enabled=True, now=64.0)  # forge unbound
    assert ["gio", "mount", "-u", "-f", "--", "sftp://wd-forge/"] in gio.started
    gio.started.clear()
    mounts.sync([forge], enabled=False, now=65.0)
    assert ["gio", "mount", "-u", "-f", "--", "sftp://wd-forge/"] in gio.started
    assert not any(a[2] == "--" for a in gio.started)  # switched off: nothing mounted


def test_a_probe_or_a_short_absence_leaves_an_open_file_its_mount() -> None:
    """DESK-21: the forced unmount cuts every open file off, so a routine probe or one missed
    probe never starts it; a node that stays away for a minute loses its mount."""
    gio = Gio("Mount(0): wd-forge -> sftp://wd-forge/\n")
    mounts = files.Mounts(listed=gio.listed, launch=gio.launch)
    unmount = ["gio", "mount", "-u", "-f", "--", "sftp://wd-forge/"]

    def sync(state: str, now: float) -> list[list[str]]:
        gio.started.clear()
        mounts.sync([replace(node(), state=state)], enabled=True, now=now)
        return list(gio.started)

    assert sync("online", 0.0) == []
    assert sync("probing", 1.0) == []
    assert sync("probing", 500.0) == []  # however long the probe takes
    assert sync("offline", 501.0) == []
    assert sync("probing", 530.0) == []
    assert sync("offline", 560.0) == []
    assert sync("online", 560.5) == []  # back in time: the minute starts over
    assert sync("offline", 562.0) == []
    assert sync("probing", 600.0) == []  # a retry does not start it over
    assert sync("offline", 621.0) == []
    assert sync("offline", 622.0) == [unmount]
    assert sync("online", 623.0) == []
    assert sync("disconnected", 624.0) == [unmount]  # the user's own choice: at once


def test_a_node_being_probed_is_not_mounted_before_it_answers() -> None:
    """DESK-21: only an online node gets a mount."""
    gio = Gio()
    mounts = files.Mounts(listed=gio.listed, launch=gio.launch)
    mounts.sync([replace(node(), state="probing")], enabled=True, now=0.0)
    mounts.sync([replace(node(), state="offline")], enabled=True, now=1.0)
    assert gio.started == []
