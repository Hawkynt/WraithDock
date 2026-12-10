"""A desktop stick: tileWin and failBrauwser, both built from source (PRD-08 AC-9, PROF-16..18).

The stick boots to SDDM with tileWin preselected on its (virtual) screen, and failBrauwser, from
the bundled PKGBUILD, still opens as a remote window on the node's Xpra display (PROF-17: a
desktop session does not stop single windows).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator

import pytest

from harness.qemu import Builder, Machine
from wraithdock.stick import model

pytestmark = pytest.mark.end_to_end

CONFIG = model.StickConfig(
    hostname="wd-desktop",
    users=(model.User("dev"),),
    workloads=("core", "remote-gui", "desktop"),
    desktop_session="tilewin",
    display_manager="sddm",
    add_packages=("wd:failbrauwser",),
)


@pytest.fixture(scope="module")
def node(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Machine]:
    with Builder(tmp_path_factory.mktemp("desktop")) as builder:
        builder.create(model.dumps(CONFIG), size="24G")
        machine = Machine(builder, "stick.img", ram_mib=4096, cpus=4)
        try:
            machine.unlock_and_login("wd-desktop")
            yield machine
        finally:
            machine.kill()


def test_both_components_were_built_from_source_and_recorded(node: Machine) -> None:
    assert node.run("pacman -Q tilewin failbrauwser | wc -l") == "2"
    built = json.loads(node.sudo("cat /var/lib/wraithdock/built.json"))
    assert {"tileWin", "failbrauwser"} <= set(built)
    assert built["tileWin"]["source"] == "https://github.com/KsmBl/tileWin.git"


def test_the_greeter_runs_with_tilewin_preselected(node: Machine) -> None:
    assert node.run("systemctl is-enabled sddm") == "enabled"
    deadline = time.monotonic() + 120
    while node.run("systemctl is-active sddm") != "active" and time.monotonic() < deadline:
        time.sleep(3)
    assert node.run("systemctl is-active sddm") == "active"
    state = node.sudo("cat /var/lib/sddm/state.conf")
    assert "Session=/usr/share/wayland-sessions/tilewin.desktop" in state
    assert node.run("test -f /usr/share/wayland-sessions/tilewin.desktop && echo y") == "y"


def test_failbrauwser_still_opens_as_a_remote_window(node: Machine) -> None:
    # app ids are desktop-file ids, suffix included (NODE-10)
    request = json.dumps({"op": "launch", "app_id": "org.failbrauwser.FailBrauwser.desktop"})
    reply = json.loads(node.run(f"echo '{request}' | wraithdock-node rpc", 180))
    assert str(reply.get("session", "")).startswith("gui:"), reply
    display = reply["session"].split(":")[1]
    pid = ""
    for _ in range(40):
        pid = node.run("pgrep -xo failbrauwser || true")
        if pid:
            break
        time.sleep(3)
    assert pid, "failBrauwser did not start"
    env = node.run(f"tr '\\0' '\\n' < /proc/{pid}/environ | grep ^DISPLAY=")
    assert env == f"DISPLAY=:{display}"
