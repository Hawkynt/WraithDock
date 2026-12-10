"""Client life against a real node (PRD-05 AC-3..5; checklist 4.8): the client service restarts,
the node changes its address, the node reboots. Everything goes through `wraithdock` as a user
would run it, against the same container lab as the trust tests.
"""

from __future__ import annotations

import json

import pytest

from harness.lab import Lab, docker, wait
from test_trust_lab import bind, client, pair

pytestmark = pytest.mark.os_integration


@pytest.fixture(scope="module")
def node(lab: Lab) -> Lab:
    wait("discovery", lambda: "wd-node" in client(lab, "discover", check=False), 60)
    for code, fp in pair(lab):
        assert "bound wd-" in bind(lab, code, fp)
    return lab


def state(lab: Lab) -> dict[str, object]:
    (entry,) = [n for n in json.loads(client(lab, "--json", "nodes")) if n["client_id"]]
    return dict(entry)


def online(lab: Lab) -> bool:
    client(lab, "probe", check=False)
    return state(lab)["state"] == "online"


def up(lab: Lab, check: str) -> bool:
    return lab.user(lab.client, "bash", "-c", f"{check} && echo yes", check=False) == "yes"


def test_client_service_restart_keeps_the_registry(node: Lab) -> None:
    """AC-3: the service dies and comes back; bindings and the socket API survive."""
    start = ["bash", "-c", "nohup wraithdock serve >/tmp/wd-serve.log 2>&1 &"]
    sock = "test -S $XDG_RUNTIME_DIR/wraithdock.sock"
    for _ in range(2):
        node.user(node.client, *start)
        wait("service socket", lambda: up(node, sock), 20)
        docker("exec", node.client, "pkill", "-f", "wraithdock serve", check=False)
    wait("node online", lambda: online(node), 60)
    assert state(node)["client_id"]


def test_address_change_is_followed_by_name(node: Lab) -> None:
    """AC-4: a new DHCP address while the client looks away; the binding is unchanged."""
    before = state(node)
    node.link_down(node.node)
    try:
        node.link_up(node.node, last_octet=77)
        wait("node online at its new address", lambda: online(node), 90)
        after = state(node)
        assert after["client_id"] == before["client_id"]
        assert after["host_key"] == before["host_key"]
    finally:  # the tests after this one expect the node where the lab put it
        node.link_down(node.node)
        node.link_up(node.node)


def test_node_reboot_ends_sessions_and_both_views_agree(node: Lab) -> None:
    """AC-5: after a reboot the generation changes, attachments are dropped, and `sessions`
    from the node no longer lists the old display."""
    wait("node online", lambda: online(node), 60)
    boot = dict(state(node)["generation"])["boot"]  # type: ignore[call-overload]
    node.reboot(node.node)
    wait("node back online", lambda: online(node), 120)
    after = state(node)
    assert dict(after["generation"])["boot"] != boot  # type: ignore[call-overload]
    assert after["attachments"] == {}
    sessions = json.loads(client(node, "--json", "sessions", "wd-node"))
    assert all(d.get("instance") != "" for d in sessions.get("displays", []))


def test_a_crashed_display_is_reported_lost_not_recovered(node: Lab) -> None:
    """CMP-05: the Xpra server dies; `sessions` says the display is no longer live instead of
    claiming a transparent recovery. The display is started again for the tests after this."""
    wait("node online", lambda: online(node), 60)

    def displays() -> dict[int, str]:
        reply = json.loads(client(node, "--json", "sessions", "wd-node"))
        return {int(d["display"]): str(d["state"]) for d in reply.get("displays", [])}

    assert displays().get(100) == "live"
    node.user(node.node, "systemctl", "--user", "kill", "-s", "KILL", "wd-xpra")
    try:
        wait("display reported lost", lambda: displays().get(100, "gone") != "live", 30)
    finally:
        node.user(node.node, "systemctl", "--user", "reset-failed", "wd-xpra", check=False)
        node.user(node.node, "systemctl", "--user", "restart", "wd-xpra")
        wait("fixture state", node.counter_running, 120)
