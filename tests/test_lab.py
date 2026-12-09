"""The lab itself (PRD-10 TEST-01, TEST-02): mDNS between guests, and every link fault."""

from __future__ import annotations

import time

import pytest

from harness.lab import Lab, wait

pytestmark = pytest.mark.os_integration


def test_client_finds_the_node_by_its_mdns_name(lab: Lab) -> None:
    wait("mDNS", lambda: lab.resolve("wd-node.local") == f"{lab.subnet}.10")


def test_link_faults(lab: Lab) -> None:
    node = f"{lab.subnet}.10"
    assert lab.ping(node)

    lab.link_down(lab.node)
    assert not lab.ping(node)
    lab.link_up(lab.node)
    wait("link up", lambda: lab.ping(node))

    lab.netem(lab.node, "delay", "400ms")
    start = time.monotonic()
    assert lab.ping(node)
    assert time.monotonic() - start >= 0.4
    lab.netem(lab.node, "loss", "100%")
    assert not lab.ping(node)
    lab.netem(lab.node)
    assert lab.ping(node)

    lab.link_down(lab.node)
    moved = lab.link_up(lab.node, 11)
    try:
        wait("new address", lambda: lab.ping(moved))
        wait("mDNS follows the move", lambda: lab.resolve("wd-node.local") == moved)
    finally:
        lab.link_down(lab.node)
        lab.link_up(lab.node)
