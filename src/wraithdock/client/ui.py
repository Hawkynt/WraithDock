"""The GTK node manager (PRD-06 DESK-01..07, 17, 18): a view over the client service only.

Every action is a CLI verb sent to the service socket (CLI-13); the window keeps no state of its
own. `--screenshot-demo=<scenario>:<file.png>` opens the same widgets over `DemoBackend`, a
deterministic stand-in for the service, and writes the image without network or secrets.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from wraithdock.client import service, ssh
from wraithdock.client import settings as prefs

Row = dict[str, Any]
Action = Callable[[], None]
GIB = 1024 * 1024  # KiB per GiB


# -- backends ------------------------------------------------------------------------------------


def _in_process(argv: Sequence[str]) -> tuple[int, str]:
    from wraithdock.client.cli import main

    code, output, error = service.captured(main, ["--json", *argv])  # safe on any thread
    return code, output if code == 0 or output else error


class Backend:
    """The client service over its socket; in-process when the service is not running."""

    def verb(self, *argv: str) -> tuple[int, str]:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(str(service.socket_path()))
                s.sendall((json.dumps({"verb": list(argv)}) + "\n").encode())
                reply = json.loads(s.makefile().readline())
                code, output = int(reply["code"]), str(reply["output"])
                # a failed request says why on stderr; the service carries it as "error"
                return code, output if code == 0 or output else str(reply.get("error", ""))
        except OSError:
            return _in_process(argv)

    def fingerprint(self, address: str, port: int) -> str:
        """The host key the network shows now, for the user to compare (TRUST-06); the bind
        then refuses any other key, so a key swapped in between is caught there."""
        try:
            return ssh.fingerprint(ssh.scan(address, port))
        except (OSError, RuntimeError, ValueError) as e:
            return f"unavailable: {e}"

    def bind(self, argv: list[str], code: str) -> tuple[int, str]:
        """In-process, so the code travels through a pipe and nowhere else (TRUST-09)."""
        r, w = os.pipe()
        os.write(w, code.encode() + b"\n")
        os.close(w)
        return _in_process([*argv, "--code-fd", str(r)])

    def unlock(self, node_id: str, passphrase: str, remember: bool) -> tuple[int, str]:
        """In-process like `bind`: the passphrase goes through a pipe only (TRUST-09)."""
        r, w = os.pipe()
        os.write(w, passphrase.encode() + b"\n")
        os.close(w)
        argv = ["unlock", "--node-id", node_id, "--passphrase-fd", str(r)]
        return _in_process([*argv, "--remember"] if remember else argv)

    def rows(self, *argv: str) -> list[Row]:
        code, out = self.verb(*argv)
        data = json.loads(out) if code == 0 and out else []
        return data if isinstance(data, list) else []

    def nodes(self) -> list[Row]:
        return self.rows("nodes")

    def discovered(self) -> list[Row]:
        bound = {n["id"] for n in self.nodes() if n.get("client_id")}
        return [d for d in self.rows("discover") if d.get("id") not in bound]

    def apps(self, node_id: str) -> list[Row]:
        return self.rows("apps", "--node-id", node_id)

    def sessions(self, node_id: str) -> Row:
        """Raises RuntimeError with the reason when the node does not answer: an empty list
        would say that nothing runs there."""
        code, out = self.verb("sessions", "--node-id", node_id)
        if code:
            raise RuntimeError(out.strip() or f"no answer ({code})")
        data = json.loads(out) if out else {}
        return data if isinstance(data, dict) else {}

    def preferences(self) -> prefs.Settings:
        return prefs.load()

    def save(self, value: prefs.Settings) -> None:
        prefs.save(value)


def _node(name: str, state: str, hw: tuple[str, int, str], seen: str, **kw: Any) -> Row:
    cpu, ram_gib, gpu = hw
    return {
        "id": f"0b6f{sum(map(ord, name)):04d}-1c2d-4e5f-8a9b-0c1d2e3f4a5b",
        "name": name,
        "state": state,
        "client_id": "c",
        "last_error": kw.get("error", ""),
        "last_seen": seen,
        "cert_expiry": kw.get("cert", "2026-12-10T09:30:00"),
        "addresses": [kw.get("ip", "192.168.1.20")],
        "inventory": {
            "os": {"NAME": "Arch Linux"},
            "cpu_model": cpu,
            "memory_kib": ram_gib * GIB,
            "gpu": gpu,
        },
        "favourites": kw.get("favourites", []),
    }


def _app(desktop_id: str, name: str, categories: str, icon: str, terminal: bool = False) -> Row:
    return {
        "id": desktop_id,
        "name": name,
        "categories": categories,
        "icon": icon,  # shown from this desktop's theme: the demo carries no icon bytes
        "terminal": "true" if terminal else "false",
    }


class DemoBackend(Backend):
    """Fixed, plausible data for the screenshot scenarios (DESK-17): no clock, no network."""

    NODES = [
        _node(
            "forge",
            "online",
            ("AMD Ryzen 9 7950X (32)", 64, "Radeon RX 7900 XT"),
            "2026-12-09 14:02",
            favourites=[{"id": "code", "name": "Code"}],
        ),
        _node(
            "build-box",
            "offline",
            ("Intel Core i7-12700 (20)", 32, "llvmpipe"),
            "2026-12-08 22:17",
            ip="192.168.1.31",
            error="No route to host",
        ),
        _node(
            "travel",
            "auth-failed",
            ("Intel Core Ultra 7 155H (22)", 16, "Intel Arc"),
            "2026-12-01 08:45",
            ip="10.0.0.12",
            cert="2026-12-02T08:45:00",
            error="certificate expired; renewal refused: binding revoked",
        ),
        _node(
            "lab-rack",
            "locked",
            ("AMD EPYC 4364P (16)", 128, "none"),
            "2026-12-09 07:58",
            ip="192.168.1.52",
            error="waiting for its disk passphrase",
        ),
    ]
    DISCOVERED = [
        {
            "name": "wd-hawk-test",
            "address": "192.168.1.44",
            "port": 22,
            "id": "5f3c2a1e-8d4b-4f6a-9c7e-2b1d0a9f8e7d",
            "txt": {"enroll": "open", "v": "1"},
        },
    ]
    APPS = [
        _app("code.desktop", "Code - OSS", "Development", "accessories-text-editor"),
        _app("org.gnome.Nautilus.desktop", "Files", "System", "system-file-manager"),
        _app("gimp.desktop", "GNU Image Manipulation Program", "Graphics", "applications-graphics"),
        _app("btop.desktop", "btop++", "System", "utilities-system-monitor", terminal=True),
        _app("dosbox-x.desktop", "DOSBox-X", "Emulator", "applications-games"),
        _app("org.kde.krita.desktop", "Krita", "Graphics", "applications-graphics"),
        _app("nvim.desktop", "Neovim", "Development", "", terminal=True),
        _app("wraithdock-claude.desktop", "Claude Code", "Development", "", terminal=True),
    ]
    SESSIONS = {
        "tmux": [
            {"name": "main", "attached": "1", "command": "nvim"},
            {"name": "btop-36a8", "attached": "0", "command": "btop"},
        ],
        "displays": [{"display": 100, "state": "live", "instance": "a41c"}],
        "apps": [
            {
                "id": "app:100:4211:901",
                "display": 100,
                "pid": 4211,
                "command": "NotepadNext",
                "windows": ["build.log - Notepad Next"],
            },
            {
                "id": "app:100:4377:955",
                "display": 100,
                "pid": 4377,
                "command": "blender",
                "windows": [],
            },
        ],
        "jobs": [
            {"Id": "wd-job-cargo-test.service", "ActiveState": "active", "Result": "success"},
            {"Id": "wd-job-nightly-backup.service", "ActiveState": "failed", "Result": "exit-code"},
        ],
    }

    def verb(self, *argv: str) -> tuple[int, str]:
        if argv[:1] == ("apps",):  # the picker asks the node through the service
            return 0, json.dumps(self.APPS)
        return 0, "[]"

    def fingerprint(self, address: str, port: int) -> str:
        return "SHA256:9rV1o2hQm8xYw3Kc5dTzL7pN0eJbF4uAsG6iHyWqE2M"

    def bind(self, argv: list[str], code: str) -> tuple[int, str]:
        return 0, "{}"

    def unlock(self, node_id: str, passphrase: str, remember: bool) -> tuple[int, str]:
        return 0, ""

    def nodes(self) -> list[Row]:
        return self.NODES

    def discovered(self) -> list[Row]:
        return self.DISCOVERED

    def apps(self, node_id: str) -> list[Row]:
        return self.APPS

    def sessions(self, node_id: str) -> Row:
        return self.SESSIONS

    def preferences(self) -> prefs.Settings:
        return prefs.Settings(desktop_icons=True)

    def save(self, value: prefs.Settings) -> None:
        pass


# -- the sessions of a node (DESK-04) ------------------------------------------------------------


@dataclass(frozen=True)
class SessionRow:
    stop: str  # what NODE-12's `stop` takes
    name: str
    state: str
    reattach: str = ""  # the tmux session a terminal opens again


DESKTOP_DISPLAYS = range(200, 300)  # whole desktops; single windows are on the displays below


def session_groups(reply: Row) -> list[tuple[str, list[SessionRow]]]:
    """The node's `sessions` reply as the page lists it. Node software before NODE-09 named the
    apps and the running commands sends neither."""
    apps = []
    for a in reply.get("apps", []):
        titles = [str(t) for t in a.get("windows", []) if t]
        where = f"{a['command']}  ·  process {a['pid']} on :{a['display']}"
        where += "" if a.get("windows") else "  ·  no window"
        apps.append(SessionRow(str(a["id"]), ", ".join(titles) or str(a["command"]), where))
    terminals = []
    for t in reply.get("tmux", []):
        state = "detached" if str(t.get("attached", "0")) == "0" else "attached"
        state += f"  ·  runs {t['command']}" if t.get("command") else ""
        terminals.append(SessionRow(f"tui:{t['name']}", t["name"], state, t["name"]))
    displays = [
        SessionRow(
            f"{'desktop' if d['display'] in DESKTOP_DISPLAYS else 'display'}:{d['display']}",
            f":{d['display']}",
            str(d.get("state", "")),
        )
        for d in reply.get("displays", [])
    ]
    jobs = [
        SessionRow(f"job:{j['Id']}", j["Id"], f"{j.get('ActiveState')} ({j.get('Result')})")
        for j in reply.get("jobs", [])
    ]
    return [
        ("Apps", apps),
        ("Terminals (tmux)", terminals),
        ("Displays (Xpra)", displays),
        ("Jobs", jobs),
    ]


def first_node(nodes: list[Row]) -> str:
    """The node a page opens on: the first that is online, else the first."""
    online = [n for n in nodes if n.get("state") == "online"]
    return str((online or nodes)[0]["id"]) if nodes else ""


# -- the window ----------------------------------------------------------------------------------


def _gtk() -> Any:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    return Gtk


def ordered(apps: list[Row], needle: str) -> list[Row]:
    """The app list as shown: by name, case ignored, then by id; filtered by name and id."""
    needle = needle.lower()
    found = [a for a in apps if not needle or needle in f"{a['name']} {a['id']}".lower()]
    return sorted(found, key=lambda a: (str(a["name"]).casefold(), str(a["id"])))


ICON = 32  # px, an app's icon in the list


def app_icon(gtk: Any, app: Row) -> Any:
    """The node's icon for the app (NODE-10), else this desktop's icon of that name, else a
    generic one. The bytes come from the node: only PNG and SVG loaders read them."""
    from gi.repository import GdkPixbuf, GLib

    for kind in ("png", "svg"):
        if not (data := app.get(f"icon_{kind}")):
            continue
        loader = GdkPixbuf.PixbufLoader.new_with_type(kind)
        if kind == "svg":
            loader.set_size(ICON, ICON)
        with suppress(GLib.Error, binascii.Error, ValueError):  # what it read decides below
            loader.write(base64.b64decode(data, validate=True))
        try:  # always closed: a loader dropped open complains
            loader.close()
            pix = loader.get_pixbuf()
        except GLib.Error:
            pix = None
        if pix is None:
            continue
        w, h = pix.get_width(), pix.get_height()
        if max(w, h) != ICON:
            k = ICON / max(w, h)
            pix = pix.scale_simple(max(1, round(w * k)), max(1, round(h * k)), 2)  # BILINEAR
        return gtk.Image.new_from_pixbuf(pix)
    theme = gtk.IconTheme.get_default()
    generic = "utilities-terminal" if app.get("terminal") == "true" else "application-x-executable"
    name = str(app.get("icon", ""))
    shown = name if name and not name.startswith("/") and theme.has_icon(name) else generic
    image = gtk.Image.new_from_icon_name(shown, gtk.IconSize.DND)
    image.set_pixel_size(ICON)
    return image


START_WAIT = 60  # s: how long "starting" waits for an app's first window on the node


def start_outcome(name: str, code: int, output: str) -> tuple[str, str] | None:
    """What the starting window says once the node answered, or None: close it. The node
    answers when the app showed its first window, when it has none to wait for, or after
    START_WAIT."""
    if code == 0:
        try:
            reply = json.loads(output)
        except ValueError:
            reply = {}
        window = reply.get("window") if isinstance(reply, dict) else None
        if window == "exited":
            return (
                f"<b>{_esc(name)}</b> quit while starting",
                f"It ended with exit code {reply.get('returncode')}. The node's log "
                "(journalctl --user) says why.",
            )
        if window != "late":
            return None
        return (
            f"<b>{_esc(name)}</b> showed no window yet",
            "It may still be starting, or it runs without a window: Sessions lists it.",
        )
    said = output.strip().splitlines()[-1] if output.strip() else ""
    return f"Could not start <b>{_esc(name)}</b>", said or f"the node did not answer (exit {code})"


def start_window(
    gtk: Any,
    backend: Backend,
    node_id: str,
    node_name: str,
    app: Row,
    parent: Any = None,
    on_close: Callable[[], None] | None = None,
) -> None:
    """Opening an app: the request runs off the UI thread, and after a moment a small window
    says what is starting until the node reports the app's first window, or why it failed."""
    from gi.repository import GLib

    name = str(app.get("name", app.get("id", "")))
    kind = "--tui" if app.get("terminal") == "true" else "--gui"
    w = gtk.Window(title=f"Starting {name}", resizable=False)
    if parent is not None:
        w.set_transient_for(parent)
        w.set_position(gtk.WindowPosition.CENTER_ON_PARENT)
    else:
        w.set_position(gtk.WindowPosition.CENTER)
    line = gtk.Box(spacing=16, margin=18)
    line.pack_start(app_icon(gtk, app), False, False, 0)
    text = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=8)
    head_row = gtk.Box(spacing=8)
    spinner = gtk.Spinner(active=True)
    head = gtk.Label(xalign=0)
    head.set_markup(f"Starting <b>{_esc(name)}</b> on {_esc(node_name)}…")
    head_row.pack_start(spinner, False, False, 0)
    head_row.pack_start(head, False, False, 0)
    note = gtk.Label(
        label="Its window opens here as soon as the node shows it.",
        xalign=0, wrap=True, max_width_chars=50,
    )  # fmt: skip
    note.get_style_context().add_class("dim-label")
    button = gtk.Button(label="Hide", halign=gtk.Align.END)
    button.connect("clicked", lambda _b: w.destroy())
    text.pack_start(head_row, False, False, 0)
    text.pack_start(note, False, False, 0)
    text.pack_start(button, False, False, 0)
    line.pack_start(text, True, True, 0)
    w.add(line)
    state = {"done": False, "gone": False}
    w.connect("destroy", lambda _w: state.update(gone=True))
    if on_close is not None:  # also when it closes before it ever showed
        w.connect("destroy", lambda _w: on_close())

    def appear() -> bool:  # quick starts never flash a window
        if not state["done"] and not state["gone"]:
            w.show_all()
        return False

    def done(code: int, output: str) -> bool:
        state["done"] = True
        said = start_outcome(name, code, output)
        if state["gone"]:
            return False
        if said is None:
            w.destroy()
            return False
        spinner.stop()
        spinner.hide()
        head.set_markup(said[0])
        note.set_text(said[1])
        button.set_label("Close")
        w.show_all()
        spinner.hide()
        return False

    def work() -> None:
        wait = str(START_WAIT if kind == "--gui" else 0)
        code, output = backend.verb(
            "run", "--node-id", node_id, kind, "--app", str(app["id"]), "--wait", wait
        )
        GLib.idle_add(done, code, output)

    GLib.timeout_add(400, appear)
    threading.Thread(target=work, daemon=True).start()


def match_rank(text: str, typed: str) -> tuple[int] | None:
    """How well an app's name matches what was typed: (0,) at its start, (1,) at a word's
    start, (2,) anywhere in it; None when it does not hold it."""
    t, n = typed.strip().casefold(), text.casefold()
    if not t or n.startswith(t):
        return (0,)
    if any(word.startswith(t) for word in re.split(r"[\s\-_.:/()]+", n)):
        return (1,)
    return (2,) if t in n else None


def category_text(categories: str) -> str:
    """A desktop entry's categories as a reader wants them: no desktop-internal ones."""
    shown = [
        c for c in categories.split(";") if c and not c.startswith("X-") and c != "ConsoleOnly"
    ]
    return " · ".join(shown)


def offline_note(node: Row | None) -> str | None:
    """Why the picker shows no apps for this node (DESK-10), or None when it is online."""
    if node is None:
        return "This node is not bound on this computer."
    name, state = str(node.get("name", "")), str(node.get("state", "unknown"))
    if state == "online":
        return None
    if state == "locked":
        return f"{name} is locked: it waits for its disk passphrase."
    error = str(node.get("last_error", "")).strip().rstrip(".")
    seen = str(node.get("last_seen", ""))[:16].replace("T", " ")
    return (
        f"{name} is {state}" + (f": {error}" if error else "") + "."
        + (f" Last seen {seen}." if seen else "")
    )  # fmt: skip


def picker(backend: Backend, node_id: str) -> Any:
    """What a node's launcher opens: its apps with their icons, filtered as you type; Enter or a
    double click starts one (with the starting window) and closes the picker. The terminal is
    the first entry. A node that is not online shows why, with Retry (DESK-10)."""
    gtk = _gtk()
    from gi.repository import Gdk, GLib

    w = gtk.Window(title="WraithDock apps", default_width=480, default_height=600)
    w.set_position(gtk.WindowPosition.CENTER)
    w.set_icon_name("network-server")
    box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=8, margin=12)
    w.add(box)
    search = gtk.SearchEntry(placeholder_text="Type to find an app")
    box.pack_start(search, False, False, 0)
    status_line = gtk.Box(spacing=8)
    spinner = gtk.Spinner()
    status = gtk.Label(xalign=0, wrap=True)
    retry = gtk.Button(label="Retry")
    status_line.pack_start(spinner, False, False, 0)
    status_line.pack_start(status, True, True, 0)
    status_line.pack_start(retry, False, False, 0)
    box.pack_start(status_line, False, False, 0)
    scroll = gtk.ScrolledWindow(vexpand=True)
    lb = gtk.ListBox(activate_on_single_click=False)
    lb.set_selection_mode(gtk.SelectionMode.BROWSE)
    scroll.add(lb)
    box.pack_start(scroll, True, True, 0)
    apps_of: dict[Any, Row] = {}
    node: dict[str, Any] = {"name": "", "busy": False}

    def rank(row: Any) -> tuple[int, ...] | None:
        """The terminal first, then by name, then a match only in the desktop id."""
        app, typed = apps_of[row], search.get_text()
        by_name = match_rank(str(app["name"]), typed)
        if by_name is None and app.get("id") != TERMINAL:
            by_name = (3,) if match_rank(str(app["id"]), typed) is not None else None
        if by_name is None:
            return None
        return ((-1,) if app.get("id") == TERMINAL else ()) + by_name

    def order(a: Any, b: Any) -> int:
        ka = (rank(a) or (9,), str(apps_of[a]["name"]).casefold())
        kb = (rank(b) or (9,), str(apps_of[b]["name"]).casefold())
        return -1 if ka < kb else int(ka > kb)

    def matching() -> list[Any]:
        return sorted(
            (r for r in lb.get_children() if rank(r) is not None),
            key=lambda r: (rank(r), str(apps_of[r]["name"]).casefold()),
        )  # fmt: skip

    def refilter(*_a: Any) -> None:
        lb.invalidate_filter()
        lb.invalidate_sort()
        rows = matching()
        lb.select_row(rows[0] if rows else None)

    lb.set_filter_func(lambda row: rank(row) is not None)
    lb.set_sort_func(order)
    search.connect("search-changed", refilter)

    def launch(row: Any) -> None:
        app = apps_of.get(row)
        if app is None:
            return
        w.hide()
        if app.get("id") == TERMINAL:
            subprocess.Popen(
                ["wraithdock", "terminal", "--node-id", node_id], start_new_session=True
            )  # fmt: skip
            gtk.main_quit()
            return
        start_window(gtk, backend, node_id, node["name"], app, None, gtk.main_quit)

    lb.connect("row-activated", lambda _lb, row: launch(row))
    search.connect("activate", lambda _s: launch(lb.get_selected_row()))

    def key(_w: Any, event: Any) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            gtk.main_quit()
            return True
        if event.keyval in (Gdk.KEY_Down, Gdk.KEY_Up) and search.has_focus():
            rows = matching()
            if rows:
                now = lb.get_selected_row()
                i = rows.index(now) if now in rows else -1
                i = min(i + 1, len(rows) - 1) if event.keyval == Gdk.KEY_Down else max(i - 1, 0)
                lb.select_row(rows[i])
                rows[i].grab_focus()
                search.grab_focus_without_selecting()
            return True
        return False

    w.connect("key-press-event", key)
    w.connect("destroy", lambda _w: gtk.main_quit())

    def add(app: Row, subtitle: str) -> None:
        row = gtk.ListBoxRow()
        line = gtk.Box(spacing=12, margin=6)
        line.pack_start(app_icon(gtk, app), False, False, 0)
        text = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=2)
        head = gtk.Label(xalign=0)
        head.set_markup(f"<b>{_esc(app['name'])}</b>")
        sub = gtk.Label(label=subtitle, xalign=0, ellipsize=3)  # END
        sub.get_style_context().add_class("dim-label")
        text.pack_start(head, False, False, 0)
        text.pack_start(sub, False, False, 0)
        line.pack_start(text, True, True, 0)
        row.add(line)
        apps_of[row] = app
        lb.add(row)

    def busy(text: str) -> None:
        status.set_text(text)
        spinner.start()
        spinner.show()
        retry.hide()

    def failed(text: str) -> None:
        status.set_text(text)
        spinner.stop()
        spinner.hide()
        retry.show()

    def shown(code: int, output: str, found: Row | None) -> bool:
        node["busy"] = False
        for row in lb.get_children():
            lb.remove(row)
        apps_of.clear()
        why = offline_note(found)
        if why is not None:
            failed(why)
            return False
        if code != 0:
            failed(output.strip().splitlines()[-1] if output.strip() else "the node did not answer")
            return False
        try:
            rows = json.loads(output)
        except ValueError:
            rows = []
        apps = [a for a in rows if isinstance(a, dict) and "id" in a and "name" in a]
        add({"id": TERMINAL, "name": "Terminal", "terminal": "true"}, f"a shell on {node['name']}")
        for app in ordered(apps, ""):
            add(app, category_text(str(app.get("categories", ""))))
        status_line.hide()
        lb.show_all()
        refilter()
        search.grab_focus()
        return False

    def load(probe: bool = False) -> None:
        if node["busy"]:
            return
        node["busy"] = True
        status_line.show()
        busy(f"Loading apps from {node['name'] or 'the node'}…")

        def work() -> None:
            if probe:
                backend.verb("probe")
            found = next((n for n in backend.nodes() if n.get("id") == node_id), None)
            if found is not None:
                node["name"] = str(found.get("name", ""))
                GLib.idle_add(w.set_title, f"Apps on {node['name']}")
            code, output = (
                backend.verb("apps", "--node-id", node_id)
                if found is not None and found.get("state") == "online"
                else (0, "[]")
            )  # fmt: skip
            GLib.idle_add(shown, code, output, found)

        threading.Thread(target=work, daemon=True).start()

    retry.connect("clicked", lambda _b: load(probe=True))
    w.show_all()
    load()
    return w


TERMINAL = "\x00terminal"  # the picker's own entry: no desktop id can hold a NUL


GREY = "#757575"
BADGE = {
    "online": "#2e7d32",
    "probing": "#1565c0",
    "offline": GREY,
    "unknown": GREY,
    "disconnected": GREY,
}
BIND_ERRORS = {
    3: "node unreachable",
    4: "code wrong, expired or throttled",
    5: "fingerprint mismatch: do not bind",
}
SETTING_LABELS = {
    "discovery": "Look for nodes on the local network",
    "retry_cap": "Longest wait between reconnect attempts (seconds)",
    "menu_entries": "Launchers in the application menu",
    "desktop_icons": "Launchers on the desktop as well",
    "file_bookmarks": "Nodes in the sidebar of file managers and file dialogs",
    "show_cert_validity": "Show certificate validity",
    "preview_cache": "Keep window previews on disk (protected cache)",
    "frame_cap_node": "Frozen window pictures per node (MiB)",
    "frame_cap_total": "Frozen window pictures for all nodes (MiB)",
    "check_updates": "Check nodes for updates",
    "auto_unlock": "Unlock nodes at boot with the disk key this computer remembered",
    "terminal": "Terminal emulator (empty: first one found; vte: built in)",
}

SETTING_RANGES = {"frame_cap_node": (16, 4096, 16), "frame_cap_total": (64, 16384, 64)}


def hardware(node: Row) -> str:
    inv = node.get("inventory") or {}
    cpu = inv.get("cpu_model") or _lscpu_model(inv.get("cpu"))
    ram = f"{round(int(inv['memory_kib']) / GIB)} GiB RAM" if inv.get("memory_kib") else ""
    gpu = str(inv.get("gpu", "")).split("renderer string:")[-1].split("\n")[0].strip()
    os_name = (inv.get("os") or {}).get("NAME", "")
    return "  ·  ".join(p for p in (cpu, ram, gpu, os_name) if p) or "no inventory yet"


def _lscpu_model(lscpu: Any) -> str:
    for item in (lscpu or {}).get("lscpu", []):
        if item.get("field") == "Model name:":
            return str(item.get("data", ""))
    return ""


def later(fn: Callable[..., Any], *args: Any) -> Action:
    """A button callback bound to its row's values now, not to the loop's last ones."""

    def call() -> None:
        fn(*args)

    return call


def _clicked(_button: Any, action: Action) -> None:
    action()


def _hide(holder: list[Any]) -> None:
    holder[0].get_parent().destroy()


def _esc(text: object) -> str:
    return escape(str(text))


class Manager:
    def __init__(self, backend: Backend) -> None:
        gtk = self.Gtk = _gtk()
        self.backend = backend
        self.win = gtk.Window(title="WraithDock")
        self.win.set_default_size(980, 640)
        bar = gtk.HeaderBar(show_close_button=True, title="WraithDock")
        self.win.set_titlebar(bar)
        self.stack = gtk.Stack(transition_type=gtk.StackTransitionType.NONE)
        bar.set_custom_title(gtk.StackSwitcher(stack=self.stack))
        self.stack.add_titled(self.nodes_page(), "nodes", "Nodes")
        self.stack.add_titled(self.apps_page(), "apps", "Apps")
        self.stack.add_titled(self.sessions_page(), "sessions", "Sessions")
        self.stack.add_titled(self.settings_page(), "settings", "Settings")
        self.stack.connect("notify::visible-child-name", lambda *_: self.page_shown())
        self.win.add(self.stack)
        self.win.connect("destroy", lambda *_: gtk.main_quit())

    # building blocks -------------------------------------------------------------------------

    def page(self) -> tuple[Any, Any]:
        gtk = self.Gtk
        box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=12, margin=18)
        scroll = gtk.ScrolledWindow(hscrollbar_policy=gtk.PolicyType.NEVER)
        scroll.add(box)
        return scroll, box

    def heading(self, box: Any, text: str) -> Any:
        label = self.Gtk.Label(xalign=0)
        label.set_markup(f"<b>{_esc(text)}</b>")
        box.pack_start(label, False, False, 0)
        return label

    def listbox(self, box: Any) -> Any:
        lb = self.Gtk.ListBox(selection_mode=self.Gtk.SelectionMode.NONE)
        lb.get_style_context().add_class("frame")
        box.pack_start(lb, False, False, 0)
        return lb

    def row(
        self,
        lb: Any,
        title: str,
        subtitle: str,
        badge: str = "",
        buttons: Sequence[tuple[str, Action]] = (),
        icon: Any = None,
    ) -> Any:
        gtk = self.Gtk
        line = gtk.Box(spacing=12, margin=10)
        if icon is not None:
            line.pack_start(icon, False, False, 0)
        text = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=2)
        head = gtk.Label(xalign=0)
        colour = BADGE.get(badge, "#c62828")
        tag = f'  <span foreground="{colour}"><b>● {_esc(badge)}</b></span>' if badge else ""
        head.set_markup(f"<b>{_esc(title)}</b>{tag}")
        sub = gtk.Label(label=subtitle, xalign=0, wrap=True)
        sub.get_style_context().add_class("dim-label")
        text.pack_start(head, False, False, 0)
        text.pack_start(sub, False, False, 0)
        line.pack_start(text, True, True, 0)
        for label, action in buttons:
            b = gtk.Button(label=label, valign=gtk.Align.CENTER)
            b.connect("clicked", _clicked, action)
            line.pack_start(b, False, False, 0)
        lb.add(line)
        return line

    def node_picker(self, box: Any, on_change: Callable[[str], None]) -> Any:
        combo = self.Gtk.ComboBoxText()
        for n in self.backend.nodes():
            combo.append(n["id"], n["name"])
        combo.connect("changed", lambda c: on_change(c.get_active_id() or ""))
        box.pack_start(combo, False, False, 0)
        return combo

    # pages (DESK-01, 03, 04, 05) -------------------------------------------------------------

    def nodes_page(self) -> Any:
        gtk = self.Gtk
        scroll, box = self.page()
        tools = gtk.Box(spacing=8)
        for label, action in (
            ("Add node…", later(self.present, self.add_dialog)),
            ("Create a stick…", later(create_stick)),
        ):
            button = gtk.Button(label=label)
            button.connect("clicked", _clicked, action)
            tools.pack_start(button, False, False, 0)
        box.pack_start(tools, False, False, 0)
        nodes = self.backend.nodes()
        if not nodes:
            intro = gtk.Label(xalign=0, wrap=True)
            intro.set_markup(WELCOME)
            box.pack_start(intro, False, False, 0)
        self.heading(box, "Bound nodes")
        lb = self.listbox(box)
        for n in nodes:
            nid = n["id"]
            seen = f"last seen {n.get('last_seen') or 'never'}"
            seen += f"  ·  certificate until {n.get('cert_expiry') or '-'}"
            err = f"\n{n['last_error']}" if n.get("last_error") else ""
            actions = [
                ("Terminal", later(self.act, "terminal", "--node-id", nid)),
                ("Files", later(self.act, "files", "--node-id", nid)),
                ("Apps", later(self.show, "apps", nid)),
                ("Sessions", later(self.show, "sessions", nid)),
                ("Configure…", later(configure_node, nid)),
                ("Unbind", later(self.confirm_unbind, nid, n["name"])),
            ]
            if n.get("state") == "locked":  # IMG-32: it waits in its initramfs
                actions = [
                    ("Unlock…", later(self.present, self.unlock_dialog, nid, n["name"])),
                    actions[-1],
                ]
            self.row(lb, n["name"], f"{hardware(n)}\n{seen}{err}", n.get("state", "?"), actions)
        if self.backend.preferences().discovery:
            self.heading(box, "Discovered on this network, not bound")
            lb = self.listbox(box)
            for d in self.backend.discovered():
                open_ = d.get("txt", {}).get("enroll") == "open"
                hint = "pairing window open" if open_ else "pairing window closed"
                where = f"{d['address']}:{d['port']}  ·  {hint}"
                self.row(lb, d["name"], where, "", [("Bind…", later(self.run_bind, d))])
        return scroll

    def apps_page(self) -> Any:
        gtk = self.Gtk
        scroll, box = self.page()
        top = gtk.Box(spacing=12)
        box.pack_start(top, False, False, 0)
        search = gtk.SearchEntry(placeholder_text="Search applications")
        lb = self.listbox(box)

        def fill(node_id: str) -> None:
            for child in lb.get_children():
                lb.remove(child)
            for a in ordered(self.backend.apps(node_id), search.get_text()):
                name = self.apps_combo.get_active_text() or ""
                run = later(start_window, self.Gtk, self.backend, node_id, name, a, self.win)
                star = later(self.act, "favourite", "--node-id", node_id, a["id"])
                info = f"{a['id']}  ·  {a.get('categories', '')}"
                icon = app_icon(self.Gtk, a)
                self.row(lb, a["name"], info, "", [("Open", run), ("☆", star)], icon)
            lb.show_all()

        self.apps_combo = self.node_picker(top, fill)
        top.pack_start(search, True, True, 0)
        search.connect("search-changed", lambda _s: fill(self.apps_combo.get_active_id() or ""))
        return scroll

    def sessions_page(self) -> Any:
        gtk = self.Gtk
        scroll, box = self.page()
        top = gtk.Box(spacing=8)
        box.pack_start(top, False, False, 0)
        self.sessions_combo = self.node_picker(top, lambda _id: self.load_sessions())
        again = gtk.Button(label="Refresh")
        again.connect("clicked", _clicked, self.load_sessions)
        top.pack_start(again, False, False, 0)
        self.sessions_note = gtk.Label(xalign=0, wrap=True, no_show_all=True)
        box.pack_start(self.sessions_note, False, False, 0)
        self.sessions_box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=12)
        box.pack_start(self.sessions_box, False, False, 0)
        self.sessions_asked = 0  # counts requests: only the latest answer is shown
        return scroll

    def page_shown(self) -> None:
        """What runs on a node changes by itself: the Sessions page asks again when it opens."""
        if self.stack.get_visible_child_name() != "sessions":
            return
        if self.sessions_combo.get_active_id():
            self.load_sessions()
        else:  # selecting one loads it
            self.sessions_combo.set_active_id(first_node(self.backend.nodes()))

    def say(self, text: str) -> None:
        self.sessions_note.set_text(text)
        self.sessions_note.set_visible(bool(text))

    def load_sessions(self, failed: str = "") -> None:
        """Asks the node off the UI thread: one that does not answer takes a while to say so.
        `failed` is what went wrong just before, and stays above the new list."""
        from gi.repository import GLib

        node_id = self.sessions_combo.get_active_id() or ""
        if not node_id:
            return
        self.sessions_asked += 1
        asked = self.sessions_asked
        self.say(failed or "Asking the node…")

        def work() -> None:
            reply: Row | None = None
            try:
                reply, error = self.backend.sessions(node_id), ""
            except (RuntimeError, ValueError, OSError) as e:
                error = f"The node did not answer: {e}"
            GLib.idle_add(done, reply, error)

        def done(reply: Row | None, error: str) -> bool:
            if asked == self.sessions_asked:
                self.say("\n".join(t for t in (failed, error) if t))
                self.fill_sessions(node_id, reply)
            return False

        threading.Thread(target=work, daemon=True).start()

    def fill_sessions(self, node_id: str, reply: Row | None) -> None:
        box = self.sessions_box
        for old in box.get_children():
            box.remove(old)
        for title, rows in session_groups(reply) if reply is not None else ():
            self.heading(box, title)
            lb = self.listbox(box)
            for r in rows:
                holder: list[Any] = []  # the row, once built: "hide" removes it here only
                actions = [("Hide locally", later(_hide, holder))]
                if r.reattach:
                    again = later(
                        self.act, "terminal", "--node-id", node_id, "--session", r.reattach
                    )
                    actions.append(("Reattach", again))
                elif r.stop.startswith("display:"):
                    number = r.stop.partition(":")[2]
                    again = later(self.act, "attach", "--node-id", node_id, "--display", number)
                    actions.append(("Attach", again))
                actions.append(("Stop remotely…", later(self.confirm_stop, node_id, r)))
                holder.append(self.row(lb, r.name, r.state, "", actions))
        box.show_all()

    def settings_page(self) -> Any:
        gtk = self.Gtk
        scroll, box = self.page()
        current = self.backend.preferences()
        grid = gtk.Grid(column_spacing=24, row_spacing=12)
        box.pack_start(grid, False, False, 0)
        widgets: dict[str, Any] = {}
        for i, f in enumerate(fields(prefs.Settings)):
            initial = getattr(current, f.name)
            grid.attach(gtk.Label(label=SETTING_LABELS[f.name], xalign=0), 0, i, 1, 1)
            if isinstance(initial, bool):
                w = gtk.Switch(active=initial, halign=gtk.Align.START)
            elif isinstance(initial, int):
                w = gtk.SpinButton.new_with_range(*SETTING_RANGES.get(f.name, (5, 600, 5)))
                w.set_value(initial)
            else:
                w = gtk.Entry(text=initial, placeholder_text="kgx, konsole, foot, …")
            widgets[f.name] = w
            grid.attach(w, 1, i, 1, 1)

        def value(w: Any) -> Any:
            if isinstance(w, gtk.Switch):
                return w.get_active()
            if isinstance(w, gtk.SpinButton):
                return int(w.get_value())
            return w.get_text()

        def save(_b: Any) -> None:
            self.backend.save(prefs.Settings(**{k: value(w) for k, w in widgets.items()}))

        apply = gtk.Button(label="Save", halign=gtk.Align.END)
        apply.connect("clicked", save)
        box.pack_start(apply, False, False, 0)
        return scroll

    # dialogs and actions (DESK-02) -----------------------------------------------------------

    def bind_dialog(self, found: Row) -> Any:
        """Identity first, fingerprint to compare, then the code or a QR image."""
        gtk = self.Gtk
        d = gtk.Dialog(title=f"Bind {found['name']}", transient_for=self.win, modal=True)
        d.add_buttons("Cancel", gtk.ResponseType.CANCEL, "Bind", gtk.ResponseType.OK)
        body = d.get_content_area()
        body.set_spacing(10)
        for side in ("start", "end", "top"):
            getattr(body, f"set_margin_{side}")(18)
        intro = gtk.Label(xalign=0, wrap=True)
        intro.set_markup(
            f"<b>{_esc(found['name'])}</b> at {_esc(found['address'])}:{found['port']}\n"
            f"node {_esc(found['id'])}"
        )
        body.add(intro)
        fp = self.backend.fingerprint(str(found["address"]), int(found["port"]))
        fpl = gtk.Label(xalign=0, selectable=True)
        fpl.set_markup(f"Compare with the node's console:\n<tt><b>{_esc(fp)}</b></tt>")
        body.add(fpl)
        code = gtk.Entry(placeholder_text="pairing code, e.g. K7QM-4XTR-92PD", visibility=False)
        body.add(code)
        qr = gtk.FileChooserButton(title="QR code image", action=gtk.FileChooserAction.OPEN)
        line = gtk.Box(spacing=8)
        line.pack_start(gtk.Label(label="or a photo of the QR code:"), False, False, 0)
        line.pack_start(qr, True, True, 0)
        body.add(line)
        error = gtk.Label(xalign=0, wrap=True)
        body.add(error)
        body.show_all()

        def respond(_d: Any, response: int) -> None:
            if response != gtk.ResponseType.OK:
                d.destroy()
                return
            image = qr.get_filename()
            argv = ["bind", "--fingerprint", fp]  # compared again by bind (TRUST-06)
            argv += ["--qr-image", image] if image else [found["address"]]
            if not (image or code.get_text()):
                status, out = 2, "enter the code or choose a QR image"
            else:
                status, out = self.backend.bind(argv, code.get_text())
            if status == 0:
                d.destroy()
            else:
                text = _esc(BIND_ERRORS.get(status, out))
                error.set_markup(f'<span foreground="#c62828">{text}</span>')

        d.connect("response", respond)
        return d

    def present(self, make: Callable[..., Any], *args: Any) -> None:
        """Builds a dialog and shows it; its own response handler closes it."""
        make(*args).show()

    def run_bind(self, found: Row) -> None:
        self.bind_dialog(found).run()
        self.refresh()

    def add_dialog(self) -> Any:
        """A node by what the user knows: the name or an address its screen shows (CLI-14).
        A node met before gets the address; a new one goes on to binding."""
        gtk = self.Gtk
        d = gtk.Dialog(title="Add a node", transient_for=self.win, modal=True)
        d.add_buttons("Cancel", gtk.ResponseType.CANCEL, "Add", gtk.ResponseType.OK)
        body = d.get_content_area()
        body.set_spacing(10)
        for side in ("start", "end", "top"):
            getattr(body, f"set_margin_{side}")(18)
        hint = gtk.Label(xalign=0, wrap=True)
        hint.set_markup(
            "Type the node's <b>name</b> or one of its <b>addresses</b>: both are on the\n"
            "node's screen, e.g. <tt>wd-ivory-anvil</tt> or <tt>192.168.0.131</tt>."
        )
        body.add(hint)
        entry = gtk.Entry(
            placeholder_text="wd-ivory-anvil or 192.168.0.131", activates_default=True
        )
        body.add(entry)
        error = gtk.Label(xalign=0, wrap=True)
        body.add(error)
        d.set_default_response(gtk.ResponseType.OK)
        body.show_all()

        def respond(_d: Any, response: int) -> None:
            target = entry.get_text().strip()
            if response != gtk.ResponseType.OK:
                d.destroy()
                return
            status, out = self.backend.verb("add", target) if target else (2, "")
            if status != 0:
                why = out or "type a name or an address"
                error.set_markup(f'<span foreground="#c62828">{_esc(why)}</span>')
                return
            d.destroy()
            node = json.loads(out) if out.startswith("{") else {}
            if node and not node.get("client_id"):  # not met before: bind it now
                address = node["addresses"][0]
                self.run_bind({**node, "address": address, "port": node.get("port", 22)})
            self.refresh()

        d.connect("response", respond)
        return d

    def unlock_dialog(self, node_id: str, name: str) -> Any:
        """The disk passphrase from here (IMG-32); remembered, this computer then unlocks the
        node by itself at every boot (TRUST-23)."""
        gtk = self.Gtk
        from gi.repository import GLib

        d = gtk.Dialog(title=f"Unlock {name}", transient_for=self.win, modal=True)
        d.add_buttons("Cancel", gtk.ResponseType.CANCEL, "Unlock", gtk.ResponseType.OK)
        body = d.get_content_area()
        body.set_spacing(10)
        for side in ("start", "end", "top"):
            getattr(body, f"set_margin_{side}")(18)
        body.add(gtk.Label(label=f"{name} waits for its disk passphrase.", xalign=0))
        entry = gtk.Entry(visibility=False, activates_default=True, placeholder_text="Passphrase")
        body.add(entry)
        keep = gtk.CheckButton(label="Remember: unlock it from this computer at every boot")
        keep.set_active(True)
        body.add(keep)
        status = gtk.Label(xalign=0, wrap=True)
        body.add(status)
        d.set_default_response(gtk.ResponseType.OK)
        body.show_all()

        def done(code: int) -> bool:
            if code == 0:
                d.destroy()
                self.refresh()
            else:
                d.set_response_sensitive(gtk.ResponseType.OK, True)
                status.set_markup('<span foreground="#c62828">not unlocked: check the '
                                  "passphrase and that the node is reachable</span>")  # fmt: skip
            return False

        def respond(_d: Any, response: int) -> None:
            if response != gtk.ResponseType.OK:
                d.destroy()
                return
            phrase, remember = entry.get_text(), keep.get_active()
            entry.set_text("")
            d.set_response_sensitive(gtk.ResponseType.OK, False)
            status.set_text("Unlocking…" + (" then waiting for it to boot" if remember else ""))

            def work() -> None:
                code, _ = self.backend.unlock(node_id, phrase, remember)
                GLib.idle_add(done, code)

            threading.Thread(target=work, daemon=True).start()

        d.connect("response", respond)
        return d

    def confirm_unbind(self, node_id: str, name: str) -> None:
        gtk = self.Gtk
        d = gtk.MessageDialog(
            transient_for=self.win,
            modal=True,
            message_type=gtk.MessageType.QUESTION,
            buttons=gtk.ButtonsType.OK_CANCEL,
            text=f"Unbind {name}?",
        )
        d.format_secondary_text(
            "This computer can no longer reach it until you bind it again with a new pairing "
            "code. Programs on the node keep running."
        )
        if d.run() == gtk.ResponseType.OK:
            self.act("unbind", "--node-id", node_id)
            self.refresh()
        d.destroy()

    def refresh(self) -> None:
        """The Nodes page again, after a node was added, bound or unbound."""
        old = self.stack.get_child_by_name("nodes")
        if old is not None:
            self.stack.remove(old)
        page = self.nodes_page()
        self.stack.add_titled(page, "nodes", "Nodes")
        self.stack.child_set_property(page, "position", 0)
        page.show_all()
        self.stack.set_visible_child(page)

    def confirm_stop(self, node_id: str, session: SessionRow) -> None:
        gtk = self.Gtk
        d = gtk.MessageDialog(
            transient_for=self.win,
            modal=True,
            message_type=gtk.MessageType.QUESTION,
            buttons=gtk.ButtonsType.OK_CANCEL,
            text=f"Stop {session.name} on the node?",
        )
        d.format_secondary_text(
            f"{session.state}\n\nWhat runs in it ends, and unsaved work in it is lost."
        )
        agreed = d.run() == gtk.ResponseType.OK
        d.destroy()
        if agreed:
            self.stop_session(node_id, session)

    def stop_session(self, node_id: str, session: SessionRow) -> None:
        """Off the UI thread: an app that hangs gets a few seconds before it is ended."""
        from gi.repository import GLib

        self.sessions_asked += 1  # an answer from before the stop no longer counts
        self.say(f"Stopping {session.name}…")

        def work() -> None:
            code, output = self.backend.verb("stop", "--node-id", node_id, session.stop)
            said = f"{session.name} was not stopped: {output.strip() or code}" if code else ""
            GLib.idle_add(done, said)

        def done(said: str) -> bool:
            self.load_sessions(said)
            return False

        threading.Thread(target=work, daemon=True).start()

    def act(self, *argv: str) -> None:
        self.backend.verb(*argv)

    def show(self, page: str, node_id: str) -> None:
        self.stack.set_visible_child_name(page)
        (self.apps_combo if page == "apps" else self.sessions_combo).set_active_id(node_id)


WELCOME = (
    "<big><b>Welcome to WraithDock</b></big>\n\n"
    "A node is a PC started from a WraithDock USB stick. Its programs show up here as\n"
    "windows and terminals, even when the PC is somewhere else on your network.\n\n"
    "<b>1.</b> <b>Create a stick…</b> makes one: it asks a few questions and writes the stick.\n"
    "<b>2.</b> Start any PC from the stick and type its passphrase.\n"
    "<b>3.</b> <b>Add node…</b> and type the name or address the node's screen shows."
)


def configure_node(node_id: str) -> None:
    """The stick wizard on a bound node (IMG-45), as its own window and this user."""
    from wraithdock.client.cli import configure_argv

    subprocess.Popen(configure_argv(node_id), start_new_session=True)


def create_stick() -> None:
    """The stick wizard, as its own window: it asks for administrator rights itself."""
    exe = shutil.which("wraithdock-stick")
    argv = [exe, "wizard"] if exe else [sys.executable, "-m", "wraithdock.stick.cli", "wizard"]
    subprocess.Popen(argv, start_new_session=True)


# -- the tray (DESK-06) ---------------------------------------------------------------------------


def indicator_module() -> Any:
    import gi

    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            return __import__("gi.repository", fromlist=[name]).__dict__[name]
        except (ValueError, ImportError, KeyError):
            continue
    return None


def tray_menu(backend: Backend, gtk: Any, menu: Any) -> None:
    """Node states and a terminal per online node; rebuilt from the service every few seconds."""
    for child in menu.get_children():
        menu.remove(child)
    for n in backend.nodes():
        item = gtk.MenuItem(label=f"{n['name']}: {n.get('state', '?')}")
        if n.get("state") == "online":
            sub = gtk.Menu()
            term = gtk.MenuItem(label="Terminal")
            term.connect(
                "activate", _clicked, later(backend.verb, "terminal", "--node-id", n["id"])
            )
            sub.append(term)
            item.set_submenu(sub)
        else:
            item.set_sensitive(False)
        menu.append(item)
    menu.append(gtk.SeparatorMenuItem())
    manager = gtk.MenuItem(label="Open WraithDock")
    manager.connect("activate", _clicked, later(_spawn_manager))
    menu.append(manager)
    leave = gtk.MenuItem(label="Quit tray")
    leave.connect("activate", lambda *_: gtk.main_quit())
    menu.append(leave)
    menu.show_all()


def _spawn_manager() -> None:
    import subprocess

    subprocess.Popen([sys.executable, "-m", "wraithdock.client.ui"], start_new_session=True)


def tray(backend: Backend) -> int:
    from gi.repository import GLib

    gtk = _gtk()
    module = indicator_module()
    if module is None:
        print("no AppIndicator/StatusNotifierItem support on this desktop", file=sys.stderr)
        return 1
    ind = module.Indicator.new(
        "wraithdock", "network-server", module.IndicatorCategory.APPLICATION_STATUS
    )
    ind.set_status(module.IndicatorStatus.ACTIVE)
    menu = gtk.Menu()
    tray_menu(backend, gtk, menu)
    ind.set_menu(menu)

    def refresh() -> bool:
        tray_menu(backend, gtk, menu)
        return True

    GLib.timeout_add_seconds(10, refresh)
    gtk.main()
    return 0


# -- screenshots (DESK-17, 18) -------------------------------------------------------------------

SCENARIOS = ("manager", "binding", "add", "console", "catalog", "sessions", "settings", "picker")


def console_window() -> Any:
    """The node's VT while pairing, from the node's own screen code with synthetic values: a
    made-up host key and code, and a QR that points at nothing (DESK-18 "node console")."""
    from wraithdock.node import cli as node_cli
    from wraithdock.node import trust

    gtk = _gtk()
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeHostKeyForTheScreenshotOnly0000000000 x"
    uri = trust.pair_uri("0b6f3c2e-demo", "wd-hawk-test", 22, key, "DEMO" * 8)
    text = node_cli.pair_screen(
        "wd-hawk-test",
        10,
        "SHA256:Zm9yLXRoZS1zY3JlZW5zaG90LW9ubHktbm90LWEta2V5",
        "7KQ2M9XW4HPD",
        uri,
    )
    win = gtk.Window(title="wd-hawk-test - tty1")
    view = gtk.TextView(editable=False, cursor_visible=False, left_margin=16, top_margin=12)
    view.get_buffer().set_text("wd-hawk-test login: dev\n$ sudo wraithdock-node pair" + text)
    css = gtk.CssProvider()
    css.load_from_data(b"textview, textview text { background: #000; color: #ddd; "
                       b"font-family: 'DejaVu Sans Mono'; font-size: 11pt; }")  # fmt: skip
    view.get_style_context().add_provider(css, gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    win.add(view)
    win.set_default_size(760, 720)
    return win


def screenshot(scenario: str, output: Path) -> None:
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; one of {', '.join(SCENARIOS)}")
    os.environ["LANGUAGE"] = "C"  # the same words on every machine
    gtk = _gtk()
    m = Manager(DemoBackend())
    node = DemoBackend.NODES[0]["id"]
    m.win.show_all()  # a GtkStack only switches to children that are shown
    target: Any = m.win
    if scenario in ("catalog", "sessions"):
        m.show("apps" if scenario == "catalog" else "sessions", node)
    elif scenario == "settings":
        m.stack.set_visible_child_name("settings")
    elif scenario == "binding":
        target = m.bind_dialog(DemoBackend.DISCOVERED[0])
    elif scenario == "add":
        target = m.add_dialog()
    elif scenario == "console":
        m.win.hide()
        target = console_window()
    elif scenario == "picker":  # what a node's launcher opens
        m.win.hide()
        target = picker(DemoBackend(), node)
    target.show_all()
    target.set_focus(None)
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        while gtk.events_pending():
            gtk.main_iteration_do(False)
        time.sleep(0.02)
    from gi.repository import Gdk

    window = target.get_window()
    pixbuf = Gdk.pixbuf_get_from_window(window, 0, 0, window.get_width(), window.get_height())
    output.parent.mkdir(parents=True, exist_ok=True)
    pixbuf.savev(str(output), "png", [], [])


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wraithdock-ui", description="the WraithDock node manager")
    p.add_argument("--screenshot-demo", metavar="SCENARIO:FILE.png")
    p.add_argument("--tray", action="store_true", help="a tray icon with node states (DESK-06)")
    p.add_argument("--apps", metavar="NODE_ID", help="pick an app on this node (DESK-08)")
    args = p.parse_args(argv)
    if not args.screenshot_demo:
        service.ensure_running()  # CLI-18: tileWin starts nothing graphical-session.target wants
    if args.tray:
        return tray(Backend())
    if args.apps:
        picker(Backend(), args.apps)
        _gtk().main()
        return 0
    if args.screenshot_demo:
        scenario, _, out = args.screenshot_demo.partition(":")
        screenshot(scenario, Path(out or f"{scenario}.png"))
        return 0
    Manager(Backend()).win.show_all()
    _gtk().main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
