"""The desktop-session fallback (PRD-11 CMP-04) against real Xpra in the container lab.

A program that draws on the root window (`xsetroot`) shows nothing as single windows: seamless
mode forwards windows, not the root. Launched with `kind: desktop` it gets its own
`xpra start-desktop` display, whose picture is the root window it painted.
"""

from __future__ import annotations

import json

import pytest

from harness.lab import Lab, wait

pytestmark = pytest.mark.os_integration

PAINT = ["sh", "-c", "xsetroot -solid '#ff0000' && exec sleep 600"]
RED = (
    "import sys; from PIL import Image; im = Image.open(sys.argv[1]).convert('RGB');"
    "px = list(im.getdata()); print(sum(p[0] > 200 and p[1] < 60 and p[2] < 60 for p in px)"
    " / len(px))"
)


def red_share(lab: Lab, display: str) -> float:
    path = f"/home/dev/wd-shot-{display}.png"  # inside the node container
    lab.user(lab.node, "xpra", "screenshot", path, f":{display}", check=False)  # FILE, DISPLAY
    out = lab.user(lab.node, "python3", "-c", RED, path, check=False)
    try:
        return float(out)
    except ValueError:
        return 0.0


def launch(lab: Lab, kind: str) -> str:
    request = json.dumps({"op": "launch", "kind": kind, "argv": PAINT})
    reply = json.loads(lab.user(lab.node, "wraithdock-node", "rpc", stdin=request))
    return str(reply["session"])


def test_a_root_window_program_shows_only_in_a_desktop_session(lab: Lab) -> None:
    session = launch(lab, "desktop")
    display = session.split(":")[1]
    assert int(display) >= 200, session
    try:
        try:
            wait("the red desktop", lambda: red_share(lab, display) > 0.9, 60)
        except TimeoutError as e:
            state = lab.user(lab.node, "sh", "-c",
                             f"systemctl --user status --no-pager -n 30 wd-desktop-{display};"
                             f" xpra list; xpra screenshot /home/dev/probe.png :{display} 2>&1"
                             " | tail -5; ls -l /home/dev/probe.png", check=False)  # fmt: skip
            measured = lab.user(lab.node, "python3", "-c",
                                RED.replace("print(", "print(im.size, im.getpixel((5, 5)), "),
                                "/home/dev/probe.png", check=False)  # fmt: skip
            state += f"\nmeasured: {measured}"
            raise AssertionError(f"{e}; session {session}:\n{state}") from e
    finally:
        reply = lab.user(
            lab.node,
            "wraithdock-node",
            "rpc",
            stdin=json.dumps({"op": "stop", "session": session}),
            check=False,
        )
    assert "stopped" in reply
    # the same program on the seamless display paints nothing a client would see
    lab.user(lab.node, "sh", "-c", "DISPLAY=:100 xsetroot -solid '#ff0000'")
    assert red_share(lab, "100") < 0.05


def test_an_app_on_the_remote_display_has_its_own_session_bus_and_can_be_ended(lab: Lab) -> None:
    """NODE-19: the portal of the display's own bus opens file dialogs there; on the node's bus
    they open on the node's screen. NODE-09/12: the app is listed and ended, window or not."""
    show = 'echo "$DBUS_SESSION_BUS_ADDRESS" > /home/dev/wd-bus; exec sleep 600'

    def rpc(op: str, **body: object) -> dict[str, object]:
        request = json.dumps({"op": op, **body})
        out = lab.user(lab.node, "wraithdock-node", "rpc", stdin=request)
        return dict(json.loads(out))

    # the product's own unit on the display number the lab's fixture uses
    lab.user(lab.node, "systemctl", "--user", "stop", "wd-xpra")
    try:
        rpc("launch", kind="gui", argv=["sh", "-c", show])

        def bus() -> str:
            return lab.user(lab.node, "cat", "/home/dev/wd-bus", check=False).strip()

        wait("the app's session bus", lambda: bool(bus()), 60)
        assert bus() != "unix:path=/run/user/1000/bus"

        def apps() -> list[str]:
            found = rpc("sessions")["apps"]
            assert isinstance(found, list)
            return [a["id"] for a in found if a["command"] == "sleep"]

        wait("the app in the list", lambda: len(apps()) == 1, 30)
        rpc("stop", session=apps()[0])
        wait("the app to be gone", lambda: not apps(), 30)
    finally:
        lab.user(lab.node, "systemctl", "--user", "stop", "wraithdock-display@100", check=False)
        lab.user(lab.node, "systemctl", "--user", "start", "wd-xpra")
        # the lab is shared: the tests after this one find its display and fixture as they were
        up = "xprop -display :100 -root _NET_SUPPORTING_WM_CHECK | grep -q 0x && echo up"
        wait("the lab's display", lambda: "up" in lab.user(lab.node, "sh", "-c", up, check=False))
        wait("the lab's fixture", lab.counter_running)
