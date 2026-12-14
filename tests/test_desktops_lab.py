"""The client on the desktops of PRD-11 CMP-01, against the real node of the container lab.

Each desktop runs headless in the client container (`Containerfile.desktops`): Sway and KDE
Plasma on their headless Wayland back ends with Xwayland, GNOME Shell with `--headless`, Xfce on
Xvfb. Plasma 6.8 has no X11 session to run (no `kwin_x11`), so that row is a record only. On each
desktop the Relay client attaches to the node's display and the test records the four things
CMP-01 names, into `desktop-<name>.json` in TEST_RESULTS_DIR:

- window placement: the window manager that took the window and the window's geometry, which
  must lie on the screen;
- frozen-window rendering: the window captured live and again with the link cut, where the frozen
  picture must be the dimmed one (where the desktop lets a GTK3 window repaint at all: headless
  GNOME Shell does not, which is recorded), and the same window interactive once the link is
  back (a click on Sway and Xfce; on GNOME and KWin, whose headless Xwayland routes synthetic
  input through libei, a change made on the node that must show on the client);
- desktop icons: the launchers `wraithdock favourite` writes validate and GIO lists them;
- tray: whether the desktop runs a StatusNotifierWatcher, and if it does, that the tray icon
  registered with it. GNOME (without the AppIndicator extension) and plain Sway (without a bar)
  have none, which is recorded rather than failed.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from harness.lab import Lab, docker, wait
from test_client_lab import node  # noqa: F401 - the bound node fixture
from test_trust_lab import client

pytestmark = pytest.mark.os_integration

GAP = 25.0
# headless GNOME and KWin hand XTEST to libei (mutter through the portal), so no synthetic click
# reaches an X client there; their way back is checked from the node's side instead
CLICKS = ("sway", "xfce")
RT = "/run/user/1000"
SESSIONS = {
    "sway": "printf 'xwayland enable\\noutput HEADLESS-1 resolution 1280x800\\n' > /tmp/wd-sway"
    " && WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman"
    " exec sway -c /tmp/wd-sway",
    "kde-wayland": "kwin_wayland --virtual --xwayland --width 1280 --height 800 &"
    " sleep 4; export WAYLAND_DISPLAY=wayland-0; kded6 & plasmashell & wait",
    "gnome": "exec gnome-shell --headless --virtual-monitor 1280x800 --wayland",
    "xfce": "Xvfb :5 -screen 0 1280x800x24 & sleep 2; DISPLAY=:5 exec xfce4-session",
}
STATS = (
    "import sys; from PIL import Image; im = Image.open(sys.argv[1]).convert('RGB');"
    "px = list(im.getdata()); n = len(px);"
    "print(sum(sum(p) / 3 for p in px) / n, sum(max(p) - min(p) for p in px) / n)"
)
# a GTK3 window whose label changes; two captures 2 s apart differ if the desktop lets it repaint
REPAINTS = (
    "import gi, hashlib, subprocess, time; gi.require_version('Gtk', '3.0');"
    "from gi.repository import Gtk, GLib; w = Gtk.Window(title='wd-repaint'); l = Gtk.Label();"
    "w.add(l); w.set_default_size(200, 100); w.show_all(); n = [0];"
    "GLib.timeout_add(300, lambda: (n.__setitem__(0, n[0] + 1), l.set_text(str(n[0])), True)[2]);"
    "shots = [];"
    "grab = lambda: shots.append(hashlib.md5(subprocess.run(['import', '-window', str("
    "w.get_window().get_xid()), 'rgb:-'], capture_output=True).stdout).hexdigest()) or False;"
    "GLib.timeout_add(2000, grab); GLib.timeout_add(4000, grab);"
    "GLib.timeout_add(4500, Gtk.main_quit); Gtk.main(); print(len(set(shots)) > 1)"
)
GIO = (
    "from gi.repository import Gio; print('\\n'.join(a.get_id() or '' for a in"
    " Gio.AppInfo.get_all() if 'wraithdock' in (a.get_id() or '') or"
    " 'wd-' in (a.get_id() or '')))"
)


def sh(lab: Lab, script: str, check: bool = False) -> str:
    return lab.user(lab.client, "sh", "-c", script, check=check)


def x_display(lab: Lab) -> str:
    out = sh(lab, "ls /tmp/.X11-unix 2>/dev/null | sed -n 's/^X//p' | sort -n | head -1")
    return f":{out}" if out else ""


def start(lab: Lab, desktop: str) -> None:
    """The desktop session as one user unit; its X display (Xvfb or the compositor's Xwayland)
    becomes the client display the relay attaches to."""
    lab.user(lab.client, "systemd-run", "--user", "--unit=wd-desktop", "--collect",
             "sh", "-c", SESSIONS[desktop])  # fmt: skip
    wait(f"{desktop}'s X display", lambda: bool(x_display(lab)), 90)
    lab.client_display = x_display(lab)
    if desktop == "gnome":  # mutter's Xwayland wants its cookie
        wait("mutter's Xauthority", lambda: bool(sh(lab, f"ls {RT}/.mutter-Xwaylandauth.*")), 60)
        lab.client_env = {"XAUTHORITY": sh(lab, f"ls {RT}/.mutter-Xwaylandauth.* | head -1")}
    time.sleep(8)  # panels, kded and the session's own start-up


def stop(lab: Lab) -> None:
    for unit in ("wd-tray", "wd-attach", "wd-desktop"):
        lab.user(lab.client, "systemctl", "--user", "stop", unit, check=False)
        lab.user(lab.client, "systemctl", "--user", "reset-failed", unit, check=False)
    # GNOME and KWin export their session into the user manager; the next desktop must not
    # inherit a WAYLAND_DISPLAY or XAUTHORITY of a compositor that is gone
    lab.user(lab.client, "systemctl", "--user", "unset-environment", "WAYLAND_DISPLAY", "DISPLAY",
             "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", check=False)  # fmt: skip
    docker("exec", lab.client, "sh", "-c", "rm -f /tmp/.X11-unix/X* /tmp/.X*-lock", check=False)
    lab.client_display, lab.client_env = ":0", {}


@pytest.fixture
def session(node: Lab, request: pytest.FixtureRequest) -> Iterator[Lab]:  # noqa: F811
    stop(node)
    start(node, request.param)
    yield node
    stop(node)


def capture(lab: Lab, window: str, name: str) -> tuple[float, float]:
    """Mean brightness and mean saturation of the window as the desktop shows it."""
    path = f"/home/dev/wd-{name}.png"  # inside the client container
    lab.user(lab.client, *lab.x11(), "import", "-window", window, path)
    brightness, saturation = lab.user(lab.client, "python3", "-c", STATS, path).split()
    return float(brightness), float(saturation)


def repaints(lab: Lab) -> bool:
    """Whether a GTK3 window repaints on this desktop as X captures it. Headless GNOME Shell
    never lets one (its frame clock gets no frames), so a frozen picture cannot show there."""
    out = lab.user(lab.client, *lab.x11(), "env", "GDK_BACKEND=x11", "python3", "-c", REPAINTS,
                   check=False)  # fmt: skip
    return out.strip().endswith("True")


def tray(lab: Lab) -> dict[str, object]:
    lab.user(lab.client, "systemd-run", "--user", "--unit=wd-tray", "--collect",
             *(f"--setenv={k}" for k in lab.x11()[1:]),
             "python3", "-m", "wraithdock.client.ui", "--tray")  # fmt: skip
    time.sleep(10)
    watched = "busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus"
    has = sh(lab, f"{watched} NameHasOwner s org.kde.StatusNotifierWatcher") == "b true"
    items = ""
    if has:
        items = sh(lab, "busctl --user get-property org.kde.StatusNotifierWatcher"
                        " /StatusNotifierWatcher org.kde.StatusNotifierWatcher"
                        " RegisteredStatusNotifierItems")  # fmt: skip
    running = lab.user(lab.client, "systemctl", "--user", "is-active", "wd-tray", check=False)
    return {"watcher": has, "items": items, "tray_process": running}


def launchers(lab: Lab) -> dict[str, object]:
    client(lab, "favourite", "wd-node", "org.wraithdock.fixture.desktop", check=False)
    apps = "$HOME/.local/share/applications"
    files = sh(lab, f"ls {apps} | grep -i wraithdock").split()
    invalid = sh(lab, f"cd {apps} && for f in $(ls | grep -i wraithdock); do"
                      " desktop-file-validate \"$f\"; done")  # fmt: skip
    listed = lab.user(lab.client, "python3", "-c", GIO, check=False).split()
    return {"files": files, "validate": invalid, "gio": listed}


@pytest.mark.parametrize("session", sorted(SESSIONS), indirect=True)
def test_client_desktop(session: Lab, request: pytest.FixtureRequest, results: Path) -> None:
    lab, desktop = session, request.node.callspec.params["session"]
    found: dict[str, object] = {"desktop": desktop, "display": lab.client_display}
    found["window_manager"] = lab.user(lab.client, *lab.x11(), "wmctrl", "-m",
                                       check=False).splitlines()[:1]  # fmt: skip
    try:
        back = lab.interactive if desktop in CLICKS else lab.live
        found["checked_by"] = "click" if desktop in CLICKS else "node-side change"
        lab.attach(relay=True)
        back(180)
        window = lab.client_windows()[0]
        geometry = dict(
            line.split("=", 1)
            for line in lab.user(
                lab.client, *lab.x11(), "xdotool", "getwindowgeometry", "--shell", window
            ).splitlines()  # fmt: skip
        )
        screen = lab.user(lab.client, *lab.x11(), "xdotool", "getdisplaygeometry").split()
        found["placement"] = {"window": geometry, "screen": screen}
        live = capture(lab, window, f"{desktop}-live")
        lab.link_down(lab.client)
        time.sleep(GAP)
        still = lab.client_windows()
        frozen = capture(lab, still[0], f"{desktop}-frozen") if still else (0.0, 0.0)
        lab.link_up(lab.client)
        back(180)
        found["frozen"] = {"live": live, "offline": frozen, "kept": bool(still),
                           "gtk_repaints": repaints(lab)}  # fmt: skip
        found["launchers"] = launchers(lab)
        found["tray"] = tray(lab)
    finally:
        (results / f"desktop-{desktop}.json").write_text(json.dumps(found, indent=2))
    x, y = int(geometry["X"]), int(geometry["Y"])
    w, h = int(geometry["WIDTH"]), int(geometry["HEIGHT"])
    sw, sh_ = (int(v) for v in screen)
    assert w > 0 and h > 0 and 0 <= x < sw and 0 <= y < sh_, found["placement"]
    assert still, "the window must stay while the link is down (RLY-01)"
    observed = found["frozen"]
    assert isinstance(observed, dict)
    if observed["gtk_repaints"]:
        assert frozen != live, f"the frozen picture carries the status box (RLY-02): {observed}"
    marks = found["launchers"]
    assert isinstance(marks, dict) and marks["files"] and not marks["validate"], marks
    assert marks["gio"], marks
    t = found["tray"]
    assert isinstance(t, dict)
    if t["watcher"]:
        assert "org.kde.StatusNotifierItem" in str(t["items"]) or str(t["items"]).count('"') > 1, t
