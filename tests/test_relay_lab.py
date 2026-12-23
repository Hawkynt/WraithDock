"""Relay against the lab node (PRD-07 RLY-01..06, AC-1..3; checklist 5.1, 5.3..5.6).

Every behaviour runs twice: with the pinned stock `xpra attach` as a strict xfail, which is the
proof PRD-00 X-01 asks for before custom code exists, and through `wraithdock.relay.xpra_6`, which
must pass. An outage is the client's link pulled for longer than its SSH keepalive (15 s), so the
transport really dies, as in the M0 spike.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from harness.lab import Lab, wait

pytestmark = pytest.mark.os_integration

GAP = 25.0
CLIENTS = [pytest.param(False, marks=pytest.mark.xfail(strict=True), id="stock"),
           pytest.param(True, id="relay")]  # fmt: skip
EXTRA = "import tkinter as t; r = t.Tk(); r.title('{}'); r.geometry('200x80'); r.mainloop()"


@pytest.fixture(params=CLIENTS)
def attached(lab: Lab, request: pytest.FixtureRequest) -> Iterator[Lab]:
    lab.attach(relay=request.param)
    lab.interactive()
    yield lab
    stop_client(lab)


def stop_client(lab: Lab) -> None:
    lab.kill_client()
    lab.user(lab.client, "systemctl", "--user", "reset-failed", "wd-attach", check=False)
    wait("client gone", lambda: not lab.client_windows(), 30)


def window(lab: Lab, title: str, up: bool) -> None:
    """A second app window on the node's display, opened or closed there."""
    unit = f"wd-extra-{title}"
    if up:  # a window an earlier parameter left (stopped by a failed test) must not block it
        lab.user(lab.node, "systemctl", "--user", "stop", unit, check=False)
        lab.user(lab.node, "systemctl", "--user", "reset-failed", unit, check=False)
        lab.user(lab.node, "systemd-run", "--user", f"--unit={unit}", "--collect",
                 "--setenv=DISPLAY=:100",
                 "python", "-c", EXTRA.format(title))  # fmt: skip
    else:
        lab.user(lab.node, "systemctl", "--user", "stop", unit, check=False)


def test_windows_outlive_an_outage(attached: Lab) -> None:
    """RLY-01: the window objects stay through the outage, and the same session is interactive
    afterwards."""
    lab = attached
    lab.link_down(lab.client)
    time.sleep(GAP)
    during = lab.client_windows()
    lab.link_up(lab.client)
    assert during, "the fixture window vanished while the link was down"
    lab.interactive()


def test_input_during_an_outage_never_arrives(attached: Lab) -> None:
    """RLY-03/04, AC-2: keys and clicks typed while offline are neither delivered nor queued."""
    lab = attached
    lab.link_down(lab.client)
    time.sleep(GAP)
    assert lab.client_windows()
    lab.client_input("type", "--delay", "50", "qz")
    lab.client_input("click", "3")
    lab.link_up(lab.client)
    lab.interactive()
    time.sleep(2)
    inputs = lab.counter().inputs
    assert "key:q" not in inputs and "key:z" not in inputs and "click:3" not in inputs


def test_windows_reconcile_after_the_outage(attached: Lab) -> None:
    """RLY-05, AC-1: a window closed remotely meanwhile goes, one opened meanwhile comes, the
    rest are the same windows, live again."""
    lab = attached
    window(lab, "wd-old", True)
    wait("old window shown", lambda: bool(lab.client_windows("wd-old")), 30)
    before = set(lab.client_windows())
    lab.link_down(lab.client)
    time.sleep(GAP)
    window(lab, "wd-old", False)
    window(lab, "wd-new", True)
    assert lab.client_windows("wd-old"), "the old window must stay, frozen, while offline"
    lab.link_up(lab.client)
    wait("new window shown", lambda: bool(lab.client_windows("wd-new")), 90)
    wait("closed window gone", lambda: not lab.client_windows("wd-old"), 30)
    assert set(lab.client_windows()) == before, "the fixture window was recreated, not kept"
    lab.interactive()
    window(lab, "wd-new", False)


def test_a_restarted_display_ends_the_old_windows(attached: Lab) -> None:
    """RLY-06, AC-3: the node's display restarts during the outage. The old window stays as Ended
    and is never mapped onto the new display's window, which comes up beside it."""
    lab = attached
    old, count = set(lab.client_windows()), lab.counter().counter
    lab.link_down(lab.client)
    time.sleep(GAP)
    lab.user(lab.node, "systemctl", "--user", "restart", "wd-xpra")
    wait("new display", lambda: 0 < lab.counter().counter < count, 60)
    lab.link_up(lab.client)
    wait("new window shown", lambda: len(set(lab.client_windows()) - old) == 1, 90)
    assert old <= set(lab.client_windows()), "the old window must stay, marked Ended"


@pytest.mark.parametrize("client", [
    pytest.param("stock", marks=pytest.mark.xfail(strict=True)), "relay",
])  # fmt: skip
def test_every_frame_is_shown_when_two_follow_each_other_closely(lab: Lab, client: str) -> None:
    """RLY-13 (#178): with Xpra's own window class, a frame that arrives while the one before it
    is being painted gets onto the window without a further one."""
    shown = lab.user(lab.client, "python3", "/opt/wd/fixtures/repaint.py", client)
    assert shown.split() == ["first", "second"]
