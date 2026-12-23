"""The stick wizard (PRD-02 "Wizard pages", IMG-23): GTK pages over the same validated model as
`wraithdock-stick create --profile`. It writes a profile, then runs that very command (through
`pkexec` unless already root) with the secrets on pipes, never argv or the environment (IMG-14).

`--node <id>` opens the same pages on a bound node instead (IMG-45): filled from the node's own
profile, without the target and pairing pages, and Apply changes the node over SSH through one
`sudo` whose password, like every other secret, travels on stdin (IMG-46).

`--screenshot-demo=<page>:<file.png>` shows a page over `DemoHost`: fixed devices, sizes and
values, no pacman, no block devices, no secrets of anybody's.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from wraithdock.stick import build, devices, model, reconfigure, regions, secrets, workloads

GIB = 2**30


class Host:
    kind = "builder"  # what Apply changes in base mode: "node" over SSH, "stick" on this machine
    """What the wizard needs from the machine; `DemoHost` replaces it for screenshots."""

    def devices(self) -> list[devices.Device]:
        return devices.parse(devices.lsblk())

    def size_mib(self, packages: Sequence[str]) -> float:
        return workloads.installed_mib(packages)

    def search_repo(self, term: str) -> list[workloads.Found]:
        return workloads.search_repo(term)

    def search_aur(self, term: str) -> list[workloads.Found]:
        try:
            return workloads.search_aur(term)
        except OSError:
            return []

    def this_machine(self) -> dict[str, str]:
        """Locale, keymap and timezone of the running system (page 1, "this machine")."""
        found = {"locale": "", "keymap": "", "timezone": ""}
        conf = Path("/etc/locale.conf")
        if conf.exists():
            for line in conf.read_text().splitlines():
                if line.startswith("LANG="):
                    found["locale"] = line.split("=", 1)[1].strip('"')
        vconsole = Path("/etc/vconsole.conf")
        if vconsole.exists():
            for line in vconsole.read_text().splitlines():
                if line.startswith("KEYMAP="):
                    found["keymap"] = line.split("=", 1)[1].strip('"')
        zone = Path("/etc/localtime")
        if zone.is_symlink():
            found["timezone"] = str(zone.readlink()).split("zoneinfo/", 1)[-1]
        return {k: v for k, v in found.items() if v}

    def wifi(self) -> dict[str, str]:
        """SSID -> key of this machine's WPA-PSK networks, read only when the user asks for
        them (IMG-15); NetworkManager may ask for authorisation to reveal the keys."""
        if not shutil.which("nmcli"):
            return {}

        def nmcli(*args: str) -> list[list[str]]:
            done = subprocess.run(
                ["nmcli", "-t", *args], capture_output=True, text=True, check=False
            )
            return [terse(line) for line in done.stdout.splitlines() if line]

        found: dict[str, str] = {}
        for name, kind in (r[:2] for r in nmcli("-f", "NAME,TYPE", "connection", "show")):
            if kind != "802-11-wireless":
                continue
            fields = "802-11-wireless.ssid,802-11-wireless-security.psk"
            values = nmcli("-s", "-f", fields, "connection", "show", "id", name)
            got = {r[0]: ":".join(r[1:]) for r in values if r}
            ssid, key = (
                got.get("802-11-wireless.ssid", ""),
                got.get("802-11-wireless-security.psk", ""),
            )
            if ssid and key:
                found[ssid] = key
        return iwd() | found

    def known_hostnames(self) -> set[str]:
        """Hostnames of nodes this client already knows (IMG-28 warning)."""
        from wraithdock.client import registry

        try:
            return {n.name for n in registry.Registry().nodes()}
        except Exception:  # noqa: BLE001 - no registry yet means nothing known
            return set()

    def prebind_request(self, out: Path) -> None:
        from wraithdock.client import cli, registry

        cli.prebind_request(registry.Registry(), out)

    def prebind_import(self, reply: Path) -> None:
        from wraithdock.client import cli, registry

        cli.prebind_import(registry.Registry(), reply)

    def install(self, packages: list[str]) -> tuple[int, str]:  # pragma: no cover - needs root
        """Install what the builder lacks (pkexec asks for the password); code and output."""
        prefix = [] if os.geteuid() == 0 else ["pkexec"]
        done = subprocess.run(
            [*prefix, *build.install_argv(packages)], capture_output=True, text=True, check=False
        )
        return done.returncode, (done.stderr or done.stdout).strip()

    def create(
        self, argv: list[str], secret: bytes, line: Callable[[str], None]
    ) -> int:  # pragma: no cover - needs root and a stick; the CLI it runs is tested
        # pkexec hands on only descriptors 0-2, so every secret goes in on stdin (IMG-14)
        prefix = [] if os.geteuid() == 0 else ["pkexec"]
        with subprocess.Popen(
            [*prefix, *argv],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as proc:
            assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE
            try:
                proc.stdin.write(secret)
                proc.stdin.close()
            except BrokenPipeError:
                pass  # refused before reading (pkexec cancelled); its exit code says so
            for raw in proc.stdout:
                line(raw.decode(errors="replace").rstrip())
            return proc.wait()

    def build_sources(
        self, specs: list[str], repositories: tuple[str, ...], line: Callable[[str], None]
    ) -> dict[str, bytes] | None:  # pragma: no cover - root and a clean chroot
        """AUR, Git and PKGBUILD components built on this machine for a node (#208): their
        packages by file name, or None when the build failed."""
        from wraithdock.stick import sources

        stage = Path.home() / ".cache/wraithdock" / f"stage-{os.getpid()}-{time.monotonic_ns()}"
        stage.mkdir(parents=True)
        argv = [sys.executable, "-m", "wraithdock.stick.cli", "build-sources", "--stage",
                str(stage), "--repositories", ",".join(repositories), "--", *specs]  # fmt: skip
        try:
            if self.create(argv, b"", line):
                return None
            built = stage / sources.BUILT
            return {p.name: p.read_bytes() for p in sorted(built.glob("*.pkg.tar.*"))}
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    # a bound node's (NodeHost, IMG-45); a machine making sticks has none of them
    def profile(self) -> model.StickConfig:
        raise NotImplementedError

    def may_change(self, password: str) -> bool:
        raise NotImplementedError

    def change(self, request: bytes, password: str, line: Callable[[str], None]) -> int:
        raise NotImplementedError


class DemoHost(Host):
    LISTING = """{"blockdevices": [
      {"name": "nvme0n1", "path": "/dev/nvme0n1", "size": 2000398934016, "type": "disk",
       "rm": false, "hotplug": false, "tran": "nvme", "model": "Samsung SSD 990 PRO 2TB",
       "serial": "S7DNNJ0W123456", "mountpoint": null,
       "children": [{"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "type": "part",
                     "mountpoint": "/", "fstype": "btrfs"}]},
      {"name": "sda", "path": "/dev/sda", "size": 1000204886016, "type": "disk", "rm": false,
       "hotplug": true, "tran": "usb", "model": "Samsung SSD 850 EVO M.2",
       "serial": "S33ENX0J000000D", "mountpoint": null},
      {"name": "sdb", "path": "/dev/sdb", "size": 256060514304, "type": "disk", "rm": true,
       "hotplug": true, "tran": "usb", "model": "SanDisk Extreme Pro",
       "serial": "4C530001234567891234", "mountpoint": null},
      {"name": "sdc", "path": "/dev/sdc", "size": 128035676160, "type": "disk", "rm": true,
       "hotplug": true, "tran": "usb", "model": "Samsung BAR Plus", "serial": "0374520110003921",
       "mountpoint": null,
       "children": [{"name": "sdc1", "path": "/dev/sdc1", "type": "part", "fstype": "vfat",
                     "label": "WDESP"},
                    {"name": "sdc2", "path": "/dev/sdc2", "type": "part",
                     "fstype": "crypto_LUKS", "label": "wd-anvil", "partlabel": "wraithdock"}]}
    ]}"""

    def devices(self) -> list[devices.Device]:
        return devices.parse(self.LISTING)

    def size_mib(self, packages: Sequence[str]) -> float:
        return 38.5 * len(packages)

    def this_machine(self) -> dict[str, str]:
        return {"locale": "de_DE.UTF-8", "keymap": "de-latin1", "timezone": "Europe/Berlin"}

    def wifi(self) -> dict[str, str]:
        return {"home-5g": "demo-key-one", "office guest": "demo-key-two"}

    def known_hostnames(self) -> set[str]:
        return {"wd-forge"}

    def search_repo(self, term: str) -> list[workloads.Found]:
        return [
            workloads.Found("ripgrep", "extra", "14.1.1-1", "A search tool that combines the "
                            "usability of ag with the raw speed of grep"),
            workloads.Found("ripgrep-all", "extra", "0.10.6-1",
                            "rga: ripgrep, but also search in PDFs, E-Books, Office documents"),
        ]  # fmt: skip

    def search_aur(self, term: str) -> list[workloads.Found]:
        return [workloads.Found("ripgrep-git", "aur", "14.1.1.r12-1", "ripgrep from Git")]


class NodeHost(Host):
    """A bound node in place of a stick (IMG-45): its profile and its change go over SSH."""

    kind = "node"

    def __init__(self, node_id: str) -> None:
        from wraithdock.client import registry

        self.reg = registry.Registry()
        self.node = self.reg.get(node_id)
        self.name = self.node.name

    def known_hostnames(self) -> set[str]:
        return set()

    def profile(self) -> model.StickConfig:  # pragma: no cover - a bound node over SSH
        from wraithdock.client import cli, ssh

        cli.probe(self.reg, self.node)  # a fresh certificate first, like `wraithdock ssh`
        return model.loads(ssh.profile(self.node))

    def may_change(self, password: str) -> bool:  # pragma: no cover - a bound node over SSH
        from wraithdock.client import ssh

        return ssh.may_change(self.node, password.encode())

    def change(
        self, request: bytes, password: str, line: Callable[[str], None]
    ) -> int:  # pragma: no cover - a bound node over SSH; the node's half is tested
        from wraithdock.client import ssh

        return ssh.change(self.node, password.encode(), request, line)


class StickHost(Host):
    """An existing stick on this machine (IMG-47): opened, read and changed as root."""

    kind = "stick"

    def __init__(self, device: str, name: str) -> None:
        self.device, self.name = device, name

    def known_hostnames(self) -> set[str]:
        return set()

    def argv(self, verb: str) -> list[str]:
        return [sys.executable, "-m", "wraithdock.stick.cli", verb, "--device", self.device]

    def read(self, passphrase: str) -> tuple[int, str]:  # pragma: no cover - root and a stick
        held = secrets.Secrets(secrets.Secret(passphrase))
        out: list[str] = []
        code = self.create(self.argv("read-profile"), secrets.stream(held), out.append)
        held.wipe()
        return code, "\n".join(out) + "\n"

    def may_change(self, password: str) -> bool:
        return True  # pkexec asks for the administrator itself

    def change(
        self, request: bytes, password: str, line: Callable[[str], None]
    ) -> int:  # pragma: no cover - root and a stick; `stick.change` is tested
        return self.create(self.argv("change"), request, line)


class DemoNodeHost(DemoHost):
    """The node-mode screenshots: a fixed node and profile, nothing sent anywhere."""

    kind = "node"
    name = "wd-forge"

    def profile(self) -> model.StickConfig:
        return replace(DEMO, hostname="wd-forge")


def iwd(state: Path = Path("/var/lib/iwd")) -> dict[str, str]:
    """iwd's PSK networks, where readable: `<ssid>.psk`, or `=<hex>.psk` for SSIDs that are
    not plain alphanumerics, holding `Passphrase=` under [Security]."""
    found: dict[str, str] = {}
    try:
        files = sorted(state.glob("*.psk"))
    except OSError:
        return found
    for file in files:
        stem = file.stem
        try:
            ssid = bytes.fromhex(stem[1:]).decode() if stem.startswith("=") else stem
            lines = file.read_text().splitlines()
        except (OSError, ValueError):
            continue
        for line in lines:
            if line.startswith("Passphrase="):
                found[ssid] = line.split("=", 1)[1]
    return found


def terse(line: str) -> list[str]:
    """One line of `nmcli -t`: fields split at unescaped colons, `\\:` and `\\\\` unescaped."""
    fields, current, escaped = [], "", False
    for ch in line:
        if escaped:
            current, escaped = current + ch, False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append(current)
            current = ""
        else:
            current += ch
    return [*fields, current]


HOSTNAME_KEYS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def hostname_keys(text: str) -> str:
    """What typing or pasting `text` into the hostname field leaves: capitals as lowercase,
    anything RFC 1123 does not allow dropped (IMG-28)."""
    return "".join(c for c in text.lower() if c in HOSTNAME_KEYS)


def identity(config: model.StickConfig, known: set[str], fixed: bool = False) -> tuple[bool, str]:
    """Whether the identity page may go on, and what it says about the hostname (IMG-28); on
    a node or an existing stick it cannot change, and the page says why (IMG-46)."""
    if fixed:
        return True, reconfigure.FIXED["hostname"]
    refused = [p.message for p in model.validate(config) if p.field == "hostname"]
    taken = [f"a known node is already called {config.hostname}"] * (config.hostname in known)
    return not refused, "\n".join(refused + taken)


WIPE = "wipe"  # what the summary asks for before the drive is erased (IMG-11)

PAGES = (
    "profile",
    "target",
    "identity",
    "security",
    "users",
    "locale",
    "workloads",
    "tuning",
    "pairing",
    "summary",
    "create",
    "done",
)


def fresh_config(host: Host) -> model.StickConfig:
    """IMG-15: a new stick speaks, types and keeps the time of the machine creating it, until
    the locale page says otherwise; US English and UTC only where this machine names none."""
    base = model.StickConfig("", (model.User("dev", ("wheel",)),))
    here = host.this_machine()
    return replace(
        base,
        locale=here.get("locale", base.locale),
        keymap=here.get("keymap", base.keymap),
        timezone=here.get("timezone", base.timezone),
    )


REVEAL = ("view-reveal-symbolic", "Show what is typed")
CONCEAL = ("view-conceal-symbolic", "Hide what is typed")


def reveal(entry: Any, shown: bool) -> None:
    """Shows or hides a secret field's text, and turns its eye icon to the other action."""
    from gi.repository import Gtk

    icon, tip = CONCEAL if shown else REVEAL
    entry.set_visibility(shown)
    entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, icon)
    entry.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, tip)


def revealable(entry: Any) -> Any:
    """IMG-25: an eye icon at the end of a secret field, to check what was typed before it is
    used; a second click hides it again."""
    reveal(entry, entry.get_visibility())
    entry.connect("icon-press", lambda e, *_: reveal(e, not e.get_visibility()))
    return entry


def held_secrets(
    config: model.StickConfig,
    passphrase: str,
    user_password: str,
    root_password: str,
    wifi: Sequence[tuple[str, str]] = (),
) -> secrets.Secrets:
    held = secrets.Secrets(secrets.Secret(passphrase))
    if not config.developer.passwordless:
        held.passwords[config.developer.name] = secrets.Secret(user_password)
    if config.root == "password":
        held.passwords["root"] = secrets.Secret(root_password)
    for name, key in wifi:
        if name.strip():
            held.wifi[name.strip()] = secrets.Secret(key)
    return held


class Wizard:
    def __init__(
        self, host: Host, config: model.StickConfig | None = None, base: bool = False
    ) -> None:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk

        self.Gtk, self.Gdk, self.GLib, self.host = Gtk, Gdk, GLib, host
        self.config = config or fresh_config(host)
        # IMG-45: on a node, `config` is what it runs now, and every change is taken against it
        self.base = self.config if base else None
        if not self.config.hostname:
            from wraithdock.stick.cli import suggest_hostname

            self.config = replace(self.config, hostname=suggest_hostname())
        self.known_hostnames = host.known_hostnames()
        self.catalog = workloads.catalog()
        self.device: devices.Device | None = None
        title = {
            "node": f"Configure {self.config.hostname}",
            "stick": f"Change the stick {self.config.hostname}",
        }.get(host.kind if self.base else "", "Create a WraithDock stick")
        self.a = Gtk.Assistant(title=title)
        self.a.set_default_size(920, 640)
        self.pages: dict[str, Any] = {}
        for name in PAGES:
            getattr(self, f"page_{name}")()
        if self.base:  # a node has its disk and its managers already
            for name in ("profile", "target", "pairing"):
                self.a.remove_page(list(self.pages).index(name))
                del self.pages[name]
        self.creating = False
        self.a.connect("cancel", lambda *_: Gtk.main_quit())
        self.a.connect("close", lambda *_: Gtk.main_quit())
        # GtkAssistant ignores the close button on an unfinished progress page, a failed
        # creation included; only a creation still running keeps the window open
        self.a.connect("delete-event", lambda *_: self.closing())
        self.a.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.a.connect("button-press-event", lambda _w, e: self.sidebar_clicked(e.x, e.y))
        self.a.connect("prepare", self.on_prepare)
        self.refresh()  # the suggested or loaded values count before the first edit

    def closing(self) -> bool:
        if self.creating:
            self.progress.set_text("still creating: the stick would be left half-written")
            return True
        self.Gtk.main_quit()
        return True

    def sidebar(self) -> list[tuple[Any, str]]:
        """The assistant's sidebar labels with the page each names (GTK offers no API for it)."""
        titles = {self.a.get_page_title(box): name for name, box in self.pages.items()}
        ours = set(self.pages.values())
        found: list[tuple[Any, str]] = []

        def walk(widget: Any) -> None:
            if widget in ours:
                return
            if (
                isinstance(widget, self.Gtk.Label)
                and widget.get_mapped()  # the header's titles of other pages are hidden
                and widget.get_text() in titles
            ):
                found.append((widget, titles[widget.get_text()]))
            if isinstance(widget, self.Gtk.Container):
                widget.forall(walk)

        walk(self.a)
        return found

    def reachable(self, name: str) -> bool:
        """Back to any earlier page; forward when every page before the target is complete.
        Never during a creation, and the Create and Done pages only through their buttons."""
        if self.creating or name in ("create", "done"):
            return False
        order, here = list(self.pages), self.a.get_current_page()
        if order.index(name) <= here:
            return True
        return all(self.a.get_page_complete(self.pages[n]) for n in order[: order.index(name)])

    def sidebar_clicked(self, x: float, y: float) -> bool:
        for label, name in self.sidebar():
            lx, ly = self.a.translate_coordinates(label, int(x), int(y)) or (-1, -1)
            size = label.get_allocation()
            if 0 <= lx < size.width and 0 <= ly < size.height:
                if self.reachable(name):
                    self.a.set_current_page(list(self.pages).index(name))
                return True
        return False

    # building blocks -------------------------------------------------------------------------

    def add(self, name: str, title: str, kind: Any = None, complete: bool = True) -> Any:
        gtk = self.Gtk
        box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=10, margin=18)
        self.a.append_page(box)
        self.a.set_page_title(box, title)
        self.a.set_page_type(box, kind or gtk.AssistantPageType.CONTENT)
        self.a.set_page_complete(box, complete)
        self.pages[name] = box
        return box

    def note(self, box: Any, text: str) -> Any:
        label = self.Gtk.Label(label=text, xalign=0, wrap=True)
        label.get_style_context().add_class("dim-label")
        box.pack_start(label, False, False, 0)
        return label

    def field(self, grid: Any, row: int, label: str, widget: Any) -> Any:
        grid.attach(self.Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
        widget.set_hexpand(True)
        grid.attach(widget, 1, row, 1, 1)
        return widget

    def grid(self, box: Any) -> Any:
        grid = self.Gtk.Grid(column_spacing=18, row_spacing=10)
        box.pack_start(grid, False, False, 0)
        return grid

    def entry(self, text: str = "", secret: bool = False, hint: str = "") -> Any:
        e = self.Gtk.Entry(text=text, visibility=not secret, placeholder_text=hint)
        e.connect("changed", lambda *_: self.refresh())
        if secret:
            revealable(e)
        return e

    def combo(self, options: dict[str, str], active: str) -> Any:
        c = self.Gtk.ComboBoxText()
        if active and active not in options:  # set on the node by hand: kept, not reset
            options = {**options, active: "as the node has it"}
        for key, text in options.items():
            c.append(key, f"{key}: {text}" if text else key)
        c.set_active_id(active)
        c.connect("changed", lambda *_: self.refresh())
        return c

    # pages -----------------------------------------------------------------------------------

    def page_profile(self) -> None:
        gtk = self.Gtk
        box = self.add("profile", "Profile", gtk.AssistantPageType.INTRO)
        self.note(
            box,
            "Start from scratch, from a saved profile, or from this machine's locale, "
            "keymap and timezone. Profiles never contain passwords.",
        )
        self.from_empty = gtk.RadioButton(label="Empty")
        self.from_file = gtk.RadioButton(label="A saved profile:", group=self.from_empty)
        self.from_here = gtk.RadioButton(label="This machine", group=self.from_empty)
        self.profile_file = gtk.FileChooserButton(
            title="Profile", action=gtk.FileChooserAction.OPEN
        )
        for w in (self.from_empty, self.from_file, self.profile_file, self.from_here):
            box.pack_start(w, False, False, 0)

    def page_target(self) -> None:
        gtk = self.Gtk
        box = self.add("target", "Target stick", complete=False)
        self.note(
            box,
            "Only removable drives are offered. The system disk and fixed drives are "
            "listed with the reason they are refused.",
        )
        self.device_list = gtk.ListBox()
        self.device_list.get_style_context().add_class("frame")
        self.device_list.connect("row-selected", lambda *_: self.refresh())
        box.pack_start(self.device_list, False, False, 0)
        buttons = gtk.Box(spacing=6)
        again = gtk.Button(label="Refresh")
        again.connect("clicked", lambda *_: self.fill_devices())
        self.change_stick = gtk.Button(label="Change this stick instead…")
        self.change_stick.connect("clicked", lambda *_: self.open_stick())
        self.change_stick.set_sensitive(False)
        buttons.pack_start(again, False, False, 0)
        buttons.pack_start(self.change_stick, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self.fill_devices()

    def fill_devices(self) -> None:
        gtk = self.Gtk
        for child in self.device_list.get_children():
            self.device_list.remove(child)
        self.found = self.host.devices()
        for d in self.found:
            reason = "; ".join(d.refusals)
            label = gtk.Label(xalign=0, margin=10)
            text = f"<b>{_esc(d.model or 'unknown model')}</b>  {d.size / 1e9:.0f} GB\n"
            text += f"{_esc(d.path)}  ·  serial {_esc(d.serial or '-')}"
            if d.stick:  # IMG-47: changed in place instead, on request
                text += f"  ·  <b>WraithDock stick {_esc(d.stick)}</b>"
            label.set_markup(text + (f"\n<i>refused: {_esc(reason)}</i>" if reason else ""))
            row = gtk.ListBoxRow()
            row.add(label)
            row.set_sensitive(not d.refusals)
            self.device_list.add(row)
        self.device_list.show_all()

    def open_stick(self) -> None:
        """IMG-47: the selected stick in a wizard of its own, which keeps what is on it."""
        if self.device and self.device.stick:
            subprocess.Popen(
                [sys.executable, "-m", "wraithdock.stick.wizard", "--stick", self.device.path],
                start_new_session=True,
            )
            self.Gtk.main_quit()

    def page_identity(self) -> None:
        box = self.add("identity", "Identity", complete=False)
        self.note(
            box,
            "The hostname is burned in: the stick announces itself under it and the "
            "unlock prompt names it.",
        )
        g = self.grid(box)
        self.hostname = self.field(g, 0, "Hostname", self.entry(hint="forge"))
        self.hostname.set_max_length(63)
        self.hostname.connect("changed", self.hostname_typed)
        self.hostname.set_text(self.config.hostname)
        self.problem_identity = self.note(box, "")
        if self.base:
            self.hostname.set_sensitive(False)
            self.problem_identity.set_text(reconfigure.FIXED["hostname"])

    def hostname_typed(self, entry: Any) -> None:
        """Keys a hostname cannot hold leave the field before it is drawn; capitals turn
        lowercase where they were typed or pasted, and the cursor stays after them."""
        text = entry.get_text()
        if hostname_keys(text) == text:
            return

        def clean() -> bool:
            now, at = entry.get_text(), entry.get_position()
            entry.set_text(hostname_keys(now))
            entry.set_position(len(hostname_keys(now[:at])))
            return False

        self.GLib.idle_add(clean, priority=self.GLib.PRIORITY_HIGH_IDLE)

    def page_security(self) -> None:
        gtk = self.Gtk
        box = self.add("security", "Security", complete=False)
        self.note(
            box,
            "The passphrase unlocks the whole stick at every boot. It is never saved; "
            "write it down.",
        )
        g = self.grid(box)
        self.current = self.entry(secret=True, hint="only to change it or add a recovery key")
        new = "New passphrase" if self.base else "Passphrase"
        self.passphrase = self.field(g, 1, new, self.entry(secret=True))
        self.passphrase2 = self.field(g, 2, "Again", self.entry(secret=True))
        gen = gtk.Button(label="Generate (diceware)", halign=gtk.Align.START)
        gen.connect("clicked", lambda *_: self.generate())
        self.field(g, 3, "", gen)
        if self.base:  # IMG-46: the slot the current passphrase opens takes the new one
            self.field(g, 0, "Current passphrase", self.current)
            self.passphrase.set_placeholder_text("empty: keep the current one")
            self.passphrase2.set_placeholder_text("empty: keep the current one")
        self.strength = self.note(box, "")
        self.root_locked = gtk.CheckButton(
            label="Lock root (sudo from the development user)", active=self.config.root == "locked"
        )
        self.root_locked.connect("toggled", lambda *_: self.refresh())
        box.pack_start(self.root_locked, False, False, 0)
        g2 = self.grid(box)
        self.root_password = self.field(g2, 0, "Root password", self.entry(secret=True))
        self.recovery = gtk.CheckButton(
            label="Also create a recovery key (shown once at the end; print it)",
            active=self.config.recovery_key,
        )
        box.pack_start(self.recovery, False, False, 0)
        self.remote = gtk.CheckButton(
            label="Remote unlock: bound computers may unlock the disk over the network",
            active=self.config.remote_unlock,
        )
        box.pack_start(self.remote, False, False, 0)
        self.remote.connect("toggled", lambda *_: self.boot_unlock_follows())

    def apply_profile(self) -> None:
        """Page 1's choice fills the pages that follow; nothing typed so far is a secret."""
        chosen = self.profile_file.get_filename()
        if self.from_file.get_active() and chosen:
            self.populate(model.load(Path(chosen)))
        elif self.from_here.get_active():
            here = self.host.this_machine()
            current = self.read()
            self.populate(
                replace(
                    current,
                    locale=here.get("locale", current.locale),
                    keymap=here.get("keymap", current.keymap),
                    timezone=here.get("timezone", current.timezone),
                )
            )

    def populate(self, c: model.StickConfig) -> None:
        self.additions, self.removals = c.add_packages, c.remove_packages
        self.hostname.set_text(c.hostname)
        self.user.set_text(c.developer.name)
        self.keys.get_buffer().set_text("\n".join(c.developer.ssh_keys))
        self.root_locked.set_active(c.root == "locked")
        self.recovery.set_active(c.recovery_key)
        self.rootless.set_active(c.docker_rootless)
        self.remote.set_active(c.remote_unlock)
        for widget, value in (
            (self.locale, c.locale),
            (self.keymap, c.keymap),
            (self.timezone, c.timezone),
        ):
            widget.set_text(value)
        for entry in list(self.wifi_rows):
            self.drop_wifi(entry)
        for ssid in c.wifi:
            self.add_wifi(ssid, "", ssid in c.unlock_wifi)
        for wid, check in self.picks.items():
            check.set_active(wid in c.workloads)
        self.preset.set_active_id(c.tuning.preset)
        for widget, value in (
            (self.swap, c.tuning.swap),
            (self.tmp, c.tuning.tmp),
            (self.scheduler, c.tuning.scheduler),
            (self.kernel, c.tuning.kernel),
        ):
            widget.set_active_id(value)
        self.config = c
        self.show_country(c.locale, c.timezone)
        self.refresh()

    def generate(self) -> None:
        phrase = secrets.diceware()
        text = phrase.reveal().decode()
        phrase.wipe()
        for e in (self.passphrase, self.passphrase2):
            e.set_text(text)
            reveal(e, True)

    def page_users(self) -> None:
        gtk = self.Gtk
        box = self.add("users", "Users", complete=False)
        g = self.grid(box)
        self.user = self.field(g, 0, "Development user", self.entry(self.config.developer.name))
        self.user_password = self.field(g, 1, "Password", self.entry(secret=True))
        self.passwordless = gtk.CheckButton(
            label="Log in without a password, also for sudo",
            active=self.config.developer.passwordless,
        )
        self.passwordless.connect("toggled", lambda *_: self.refresh())
        if self.base:  # a running node: the name stays, an empty field keeps the password
            self.user.set_sensitive(False)
            self.user_password.set_placeholder_text("empty: keep the current password")
            box.pack_start(self.passwordless, False, False, 0)
        else:
            self.note(box, "Leave the password empty to log in without one, also for sudo.")
        self.note(box, "SSH public keys to authorise for this user, one per line (optional):")
        self.keys = gtk.TextView(monospace=True)
        self.keys.get_buffer().set_text("\n".join(self.config.developer.ssh_keys))
        frame = gtk.Frame()
        frame.add(self.keys)
        frame.set_size_request(-1, 90)
        box.pack_start(frame, False, False, 0)

    def page_locale(self) -> None:
        gtk = self.Gtk
        box = self.add("locale", "Locale and network")
        self.zones = regions.zones()
        self.found_locales = regions.locales()
        self.countries = regions.countries()
        self.languages = regions.language_names()
        g = self.grid(box)
        self.country = gtk.ComboBoxText.new_with_entry()
        for code, name in self.countries.items():
            self.country.append(code, name)
        self.completion(self.country.get_child(), list(self.countries.values()))
        self.country.get_child().set_placeholder_text("type to search")
        self.country.get_child().connect("changed", lambda e: self.country_typed(e.get_text()))
        self.field(g, 0, "Country", self.country)
        self.language = gtk.ComboBoxText()
        self.field(g, 1, "Language", self.language)
        self.locale = self.entry(self.config.locale)  # what the language picks; profiles keep it
        self.keymap = self.field(g, 2, "Keymap", self.entry(self.config.keymap))
        self.completion(self.keymap, regions.keymaps())
        self.timezone = self.field(g, 3, "Timezone", self.entry(self.config.timezone))
        self.completion(self.timezone, [z.name for z in self.zones] + ["UTC"])
        self.world = gtk.DrawingArea()
        self.world.set_size_request(640, 300)
        self.world.add_events(self.Gdk.EventMask.BUTTON_PRESS_MASK)
        self.world.connect("draw", self.draw_world)
        self.world.connect("button-press-event", self.world_clicked)
        self.timezone.connect("changed", lambda *_: self.world.queue_draw())
        box.pack_start(self.world, False, False, 0)
        self.note(
            box, "Click the map where the stick will mostly be used: the nearest timezone wins."
        )
        self.coastlines = regions.coastlines()
        self.country.connect("changed", lambda *_: self.country_chosen())
        self.language.connect("changed", lambda *_: self.language_chosen())
        self.show_country(self.config.locale, self.config.timezone)
        box.pack_start(gtk.Label(label="Wi-Fi networks", xalign=0), False, False, 0)
        self.wifi_box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(self.wifi_box, False, False, 0)
        self.wifi_rows: list[tuple[Any, Any, Any, Any]] = []  # name, key, boot unlock, row
        buttons = gtk.Box(spacing=6)
        add = gtk.Button(label="Add network")
        add.connect("clicked", lambda *_: self.add_wifi("", ""))
        imported = gtk.Button(label="Import from this machine")
        imported.connect("clicked", lambda *_: self.import_wifi())
        buttons.pack_start(add, False, False, 0)
        buttons.pack_start(imported, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self.problem_locale = self.note(box, "")
        self.note(
            box,
            "Keys go onto the encrypted stick as NetworkManager connections; they are never "
            "stored in a profile. Boot unlock: the network also goes into the unencrypted boot "
            "partition, so a bound computer can unlock the disk over it; whoever holds the "
            "stick can read that network's key.",
        )
        for ssid in self.config.wifi:
            self.add_wifi(ssid, "", ssid in self.config.unlock_wifi)

    def add_wifi(self, ssid: str, key: str, boot_unlock: bool = False) -> None:
        gtk = self.Gtk
        row = gtk.Box(spacing=6)
        name = self.entry(ssid, hint="SSID")
        secret = self.entry(key, secret=True, hint="WPA key")
        unlock = gtk.CheckButton(label="Boot unlock", active=boot_unlock)
        unlock.set_tooltip_text(  # IMG-50
            "Also put this network into the unencrypted boot partition, so a bound computer can "
            "unlock the disk over Wi-Fi. Whoever holds the stick can read its key."
        )
        unlock.set_sensitive(self.remote.get_active())
        unlock.connect("toggled", lambda *_: self.refresh())
        drop = gtk.Button.new_from_icon_name("list-remove-symbolic", gtk.IconSize.BUTTON)
        for widget, grow in ((name, True), (secret, True), (unlock, False), (drop, False)):
            row.pack_start(widget, grow, grow, 0)
        entry = (name, secret, unlock, row)
        drop.connect("clicked", lambda *_: self.drop_wifi(entry))
        self.wifi_rows.append(entry)
        self.wifi_box.pack_start(row, False, False, 0)
        row.show_all()
        self.refresh()

    def drop_wifi(self, entry: tuple[Any, Any, Any, Any]) -> None:
        self.wifi_rows.remove(entry)
        entry[3].destroy()
        self.refresh()

    def boot_unlock_follows(self) -> None:
        """Without remote unlock no network goes into the boot partition (IMG-50)."""
        for _, _, unlock, _ in getattr(self, "wifi_rows", []):
            unlock.set_sensitive(self.remote.get_active())

    def import_wifi(self, ask: bool = True) -> None:
        """Lists this machine's networks; each one is taken only when ticked (IMG-15)."""
        found = self.host.wifi()
        if ask and found:
            gtk = self.Gtk
            dialog = gtk.Dialog(title="Import Wi-Fi networks", transient_for=self.a, modal=True)
            dialog.add_buttons("Cancel", gtk.ResponseType.CANCEL, "Import", gtk.ResponseType.OK)
            area = dialog.get_content_area()
            area.set_spacing(6)
            area.add(gtk.Label(label="Copy these networks and their keys to the stick?"))
            ticks = {ssid: gtk.CheckButton(label=ssid) for ssid in found}
            for tick in ticks.values():
                area.add(tick)
            dialog.show_all()
            answer = dialog.run()
            chosen = [ssid for ssid, tick in ticks.items() if tick.get_active()]
            dialog.destroy()
            if answer != gtk.ResponseType.OK:
                return
            found = {ssid: found[ssid] for ssid in chosen}
        known = {name.get_text().strip(): secret for name, secret, _, _ in self.wifi_rows}
        for ssid, key in found.items():
            if ssid in known:
                known[ssid].set_text(key)
            else:
                self.add_wifi(ssid, key)

    # locale page: country, language, map ----------------------------------------------------

    def completion(self, entry: Any, words: list[str]) -> None:
        store = self.Gtk.ListStore(str)
        for word in words:
            store.append([word])
        done = self.Gtk.EntryCompletion(model=store, text_column=0, minimum_key_length=1)
        done.set_match_func(lambda _c, key, it: key.lower() in store[it][0].lower())
        entry.set_completion(done)

    def country_typed(self, text: str) -> None:
        """A country typed or completed in full selects it, as picking it from the list does."""
        code = next((c for c, n in self.countries.items() if n.lower() == text.strip().lower()), "")
        if code and code != self.country.get_active_id():
            self.country.set_active_id(code)

    def show_country(self, locale: str, timezone: str) -> None:
        """Selects the country the locale or timezone is in, without changing either."""
        code = locale.split(".")[0].partition("_")[2] or regions.country_of(timezone, self.zones)
        if code not in self.countries:
            code = regions.country_of(timezone, self.zones)
        self.quiet = True
        self.country.set_active_id(code if code in self.countries else None)
        self.fill_languages(code, locale)
        self.quiet = False

    def fill_languages(self, code: str, locale: str) -> None:
        self.language.remove_all()
        choices = list(self.found_locales.get(code, []))
        if locale and locale not in choices:
            choices.append(locale)
        for name in choices:
            lang = name.split("_")[0]
            self.language.append(name, f"{self.languages.get(lang, lang)} ({name})")
        self.language.set_active_id(locale or None)

    def country_chosen(self) -> None:
        code = self.country.get_active_id()
        if getattr(self, "quiet", False) or not code:
            return
        here = self.host.this_machine()
        pick = regions.region(
            code, self.locale.get_text(), self.found_locales, self.zones,
            current_timezone=here.get("timezone", ""),
        )  # fmt: skip
        self.quiet = True
        self.fill_languages(code, pick.locale)
        self.quiet = False
        self.locale.set_text(pick.locale)
        self.keymap.set_text(pick.keymap)
        self.timezone.set_text(pick.timezone)

    def language_chosen(self) -> None:
        locale = self.language.get_active_id()
        if getattr(self, "quiet", False) or not locale:
            return
        self.locale.set_text(locale)
        self.keymap.set_text(regions.keymap(locale))

    def frame(self, width: int, height: int) -> tuple[float, float, float]:
        """Scale and offsets that fit 360 by 142 degrees (84 N to 58 S) without stretching."""
        scale = min(width / 360, height / 142)
        return scale, (width - 360 * scale) / 2, (height - 142 * scale) / 2

    def project(self, lon: float, lat: float, width: int, height: int) -> tuple[float, float]:
        scale, dx, dy = self.frame(width, height)
        return dx + (lon + 180) * scale, dy + (84 - lat) * scale

    def draw_world(self, area: Any, cr: Any) -> bool:
        width, height = area.get_allocated_width(), area.get_allocated_height()
        fg = area.get_style_context().get_color(self.Gtk.StateFlags.NORMAL)
        scale, dx, dy = self.frame(width, height)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.06)
        cr.rectangle(dx, dy, 360 * scale, 142 * scale)
        cr.fill()
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.28)
        for ring in self.coastlines:
            for i, (lon, lat) in enumerate(ring):
                x, y = self.project(lon, lat, width, height)
                cr.line_to(x, y) if i else cr.move_to(x, y)
            cr.close_path()
            cr.fill()
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.55)
        for z in self.zones:
            x, y = self.project(z.lon, z.lat, width, height)
            cr.arc(x, y, 1.5, 0, 6.2832)
            cr.fill()
        chosen = next((z for z in self.zones if z.name == self.timezone.get_text()), None)
        if chosen:
            x, y = self.project(chosen.lon, chosen.lat, width, height)
            cr.set_source_rgb(0.85, 0.2, 0.15)
            cr.arc(x, y, 5, 0, 6.2832)
            cr.fill()
            cr.move_to(min(x + 8, width - 7 * len(chosen.name)), max(y - 6, 12))
            cr.show_text(chosen.name)
        return False

    def world_clicked(self, area: Any, event: Any) -> bool:
        scale, dx, dy = self.frame(area.get_allocated_width(), area.get_allocated_height())
        lon = (event.x - dx) / scale - 180
        lat = 84 - (event.y - dy) / scale
        self.timezone.set_text(regions.nearest(self.zones, lat, lon).name)
        return True

    def page_workloads(self) -> None:
        gtk = self.Gtk
        box = self.add("workloads", "Workloads")
        tabs = gtk.Notebook()
        box.pack_start(tabs, True, True, 0)
        scroll = gtk.ScrolledWindow(hscrollbar_policy=gtk.PolicyType.NEVER, vexpand=True)
        scroll.set_min_content_height(380)  # a fixed height keeps the window from growing
        scroll.set_max_content_height(380)
        inner = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=4, margin=8)
        scroll.add(inner)
        tabs.append_page(scroll, gtk.Label(label="Workloads"))
        self.picks: dict[str, Any] = {}
        self.starts: dict[str, tuple[str, Any]] = {}
        self.accepted = self.config.accepted_licences
        for wid, w in sorted(self.catalog.items(), key=lambda kv: (kv[0] != "core", kv[1].name)):
            check = gtk.CheckButton(active=wid in self.config.workloads)
            needs = workloads.prerequisites(w)  # PROF-20
            text = f"{w.name} — {w.description}" + (f" ({needs})" if needs else "")
            check.add(gtk.Label(label=text, xalign=0, wrap=True))
            check.set_sensitive(wid != "core")
            check.connect("toggled", self.workload_toggled)
            inner.pack_start(check, False, False, 0)
            self.picks[wid] = check
            for service in w.services_disabled:  # PROF-19: installed, off unless chosen here
                start = gtk.CheckButton(
                    label=f"    start {service} at boot (listening on localhost only)",
                    active=service in self.config.start_services,
                )
                start.connect("toggled", self.workload_toggled)
                inner.pack_start(start, False, False, 0)
                self.starts[service] = (wid, start)
            if wid == "desktop":  # PROF-17: the default session and the greeter
                row = gtk.Box(spacing=8, margin_start=28)
                sessions = {"": "none: remote windows only"} | {
                    k: v.name for k, v in workloads.SESSIONS.items()
                }
                self.session = self.combo(sessions, self.config.desktop_session)
                self.session.connect("changed", self.workload_toggled)
                greeters = {k: "" for k in model.DISPLAY_MANAGERS}
                self.greeter = self.combo(greeters, self.config.display_manager)
                self.greeter.connect("changed", self.workload_toggled)
                row.pack_start(gtk.Label(label="Default session"), False, False, 0)
                row.pack_start(self.session, False, False, 0)
                row.pack_start(gtk.Label(label="Display manager"), False, False, 0)
                row.pack_start(self.greeter, False, False, 0)
                self.autologin = gtk.CheckButton(
                    label="Log in automatically (the disk passphrase already asked)",
                    active=self.config.autologin,
                )
                self.autologin.connect("toggled", self.workload_toggled)
                row.pack_start(self.autologin, False, False, 0)
                inner.pack_start(row, False, False, 0)
                self.session_row = row
            if wid == "containers":  # PROF-07
                self.rootless = gtk.CheckButton(
                    label="    Rootless Docker: a daemon per user, no docker group "
                    "(membership in that group is root-equivalent)",
                    active=self.config.docker_rootless,
                )
                self.rootless.connect("toggled", self.workload_toggled)
                inner.pack_start(self.rootless, False, False, 0)
        for wid, start in self.starts.values():
            start.set_sensitive(self.picks[wid].get_active())
        self.session_row.set_sensitive(self.picks["desktop"].get_active())
        self.tabs = tabs
        self.additions, self.removals = self.config.add_packages, self.config.remove_packages
        extra = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=6, margin=8)
        tabs.append_page(extra, gtk.Label(label="Individual packages"))
        row = gtk.Box(spacing=6)
        self.search = gtk.SearchEntry(placeholder_text="search the Arch repositories and the AUR")
        self.search.connect("activate", lambda *_: self.run_search())
        find = gtk.Button(label="Search")
        find.connect("clicked", lambda *_: self.run_search())
        row.pack_start(self.search, True, True, 0)
        row.pack_start(find, False, False, 0)
        extra.pack_start(row, False, False, 0)
        self.results = gtk.ListBox(selection_mode=gtk.SelectionMode.NONE)
        found = gtk.ScrolledWindow(hscrollbar_policy=gtk.PolicyType.NEVER)
        found.set_min_content_height(96)
        found.set_max_content_height(96)
        found.add(self.results)
        extra.pack_start(found, False, False, 0)
        row = gtk.Box(spacing=6)
        self.source = gtk.Entry(placeholder_text="git+https://… or /path/to/a/PKGBUILD-directory")
        self.source.connect("activate", lambda *_: self.add_spec(self.source.get_text()))
        take = gtk.Button(label="Add")
        take.connect("clicked", lambda *_: self.add_spec(self.source.get_text()))
        row.pack_start(self.source, True, True, 0)
        row.pack_start(take, False, False, 0)
        extra.pack_start(row, False, False, 0)
        self.package_note = self.note(extra, "")
        self.package_list = gtk.ListBox(selection_mode=gtk.SelectionMode.NONE)
        listed = gtk.ScrolledWindow(hscrollbar_policy=gtk.PolicyType.NEVER, vexpand=True)
        listed.set_min_content_height(170)
        listed.set_max_content_height(170)
        listed.add(self.package_list)
        extra.pack_start(listed, True, True, 0)
        self.size_note = self.note(box, "")

    def page_tuning(self) -> None:
        box = self.add("tuning", "Tuning (advanced)")
        t = self.config.tuning
        presets = {k: v[0] for k, v in model.PRESETS.items()}
        g = self.grid(box)
        self.preset = self.field(g, 0, "Preset", self.combo(presets, t.preset))
        self.preset.connect("changed", lambda c: self.apply_preset(c.get_active_id()))
        swaps = {"none": "", "zram": "recommended", "zram+swapfile": "hibernation, USB flash wear"}
        self.swap = self.field(g, 1, "Swap", self.combo(swaps, t.swap))
        tmps = {"tmpfs": "counts against RAM", "disk": ""}
        self.tmp = self.field(g, 2, "/tmp", self.combo(tmps, t.tmp))  # noqa: S108 - a label
        self.scheduler = self.field(
            g, 3, "CPU scheduler", self.combo(model.SCHEDULERS, t.scheduler)
        )
        self.kernel = self.field(g, 4, "Kernel", self.combo(model.KERNELS, t.kernel))
        self.nightly = self.Gtk.CheckButton(
            label="Update every night", active=self.config.nightly_updates
        )
        box.pack_start(self.nightly, False, False, 0)
        self.note(
            box,
            "At about 03:30, or at the next boot after a missed night: a snapshot, a full "
            "pacman -Syu and the agents' own updates. It never reboots or touches sessions; a "
            "new kernel runs from the next boot you choose, and the previous one stays bootable.",
        )
        self.problem_tuning = self.note(box, "")

    def apply_preset(self, preset: str | None) -> None:
        if preset in model.PRESETS:
            t = model.PRESETS[preset][1]
            self.swap.set_active_id(t.swap)
            self.tmp.set_active_id(t.tmp)
            self.scheduler.set_active_id(t.scheduler)
            self.kernel.set_active_id(t.kernel)

    def page_pairing(self) -> None:
        gtk = self.Gtk
        box = self.add("pairing", "Pairing")
        self.prebind = gtk.CheckButton(label="Pre-bind this machine", active=True)
        box.pack_start(self.prebind, False, False, 0)
        self.note(
            box,
            "This machine's keys are signed by the new stick's own CA while it is built, so the "
            "node is trusted and launchable on its first boot. The CA key stays inside the "
            "encrypted stick. Other machines pair later from the node's console.",
        )

    def page_summary(self) -> None:
        gtk = self.Gtk
        box = self.add("summary", "Summary", gtk.AssistantPageType.CONFIRM, complete=False)
        self.summary = gtk.Label(xalign=0, wrap=True)
        box.pack_start(self.summary, False, False, 0)
        self.install_button = gtk.Button(label="Install them now", halign=gtk.Align.START)
        self.install_button.connect("clicked", lambda *_: self.install_missing())
        self.install_button.set_no_show_all(True)
        box.pack_start(self.install_button, False, False, 0)
        save = gtk.Button(label="Save profile…", halign=gtk.Align.START)
        save.connect("clicked", lambda *_: self.save_profile())
        box.pack_start(save, False, False, 0)
        self.erase_note = self.note(box, "")
        self.confirm = self.entry(hint=WIPE)
        box.pack_start(self.confirm, False, False, 0)
        self.sudo = self.entry(secret=True, hint="empty if you log in to it without one")
        if self.base:
            self.confirm.set_no_show_all(True)
        here = gtk.RadioButton(label="Build them on this machine and send the packages")
        there = gtk.RadioButton(label=f"Build them on {self.config.hostname}", group=here)
        self.build_here, self.build_there = here, there
        self.build_choice = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=4)
        self.build_choice.pack_start(
            gtk.Label(label="Components built from source (AUR, Git, PKGBUILD):", xalign=0),
            False, False, 0,
        )  # fmt: skip

        def toggled(radio: Any) -> None:
            if radio.get_active():
                self.summarise()

        for radio in (here, there):
            radio.connect("toggled", toggled)
            self.build_choice.pack_start(radio, False, False, 0)
        self.build_choice.set_no_show_all(True)
        box.pack_start(self.build_choice, False, False, 0)
        if self.base and self.host.kind == "node":  # IMG-46: one sudo, its password on stdin
            g = self.grid(box)
            self.field(g, 0, f"Your password on {self.config.hostname}", self.sudo)

    def page_create(self) -> None:
        gtk = self.Gtk
        title = "Apply" if self.base else "Create"
        box = self.add("create", title, gtk.AssistantPageType.PROGRESS, complete=False)
        self.progress = gtk.ProgressBar(show_text=True)
        box.pack_start(self.progress, False, False, 0)
        self.log = gtk.TextView(monospace=True, editable=False)
        buf = self.log.get_buffer()
        self.log_end = buf.create_mark("end", buf.get_end_iter(), False)  # follows the newest line
        self.step, self.step_since, self.creating = "", 0.0, False
        scroll = gtk.ScrolledWindow(vexpand=True)
        scroll.add(self.log)
        box.pack_start(scroll, True, True, 0)
        self.retry = gtk.Button(label="Change settings and try again", halign=gtk.Align.START)
        self.retry.connect("clicked", lambda *_: self.try_again())
        self.retry.set_no_show_all(True)
        box.pack_start(self.retry, False, False, 0)

    def try_again(self) -> None:
        """Back from a failed creation: the secrets were cleared, so it starts at Security."""
        self.retry.hide()
        self.log.get_buffer().set_text("")
        self.progress.set_fraction(0.0)
        self.progress.set_text("")
        self.a.set_current_page(list(self.pages).index("security"))
        self.refresh()

    def page_done(self) -> None:
        gtk = self.Gtk
        box = self.add("done", "Done", gtk.AssistantPageType.SUMMARY)
        self.done_text = gtk.Label(xalign=0, wrap=True, selectable=True)
        box.pack_start(self.done_text, False, False, 0)

    # the model --------------------------------------------------------------------------------

    def read(self) -> model.StickConfig:
        """The configuration as the pages show it; secrets stay in the widgets."""
        buf = self.keys.get_buffer()
        keys = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).split("\n")
        user = model.User(
            self.user.get_text().strip(),
            ("wheel",),
            tuple(k.strip() for k in keys if k.strip()),
            passwordless=self.passwordless.get_active()
            if self.base
            else not self.user_password.get_text(),  # IMG-27: an empty field
        )
        preset = self.preset.get_active_id() or ""
        start = (  # a kept preset keeps what the pages do not show (governor, zram size, ...)
            self.config.tuning
            if preset == self.config.tuning.preset
            else model.PRESETS.get(preset, ("", model.Tuning()))[1]
        )
        tuning = replace(
            start,
            swap=self.swap.get_active_id() or "zram",
            tmp=self.tmp.get_active_id() or "tmpfs",
            scheduler=self.scheduler.get_active_id() or "eevdf",
            kernel=self.kernel.get_active_id() or "linux",
        )
        if tuning.swap != "zram+swapfile":
            tuning = replace(tuning, swapfile_gib=0)
        if self.base:
            tuning = replace(tuning, preset=preset or tuning.preset)
        elif not tuning.swapfile_gib:
            tuning = replace(tuning, swapfile_gib=8)
        if self.base:  # groups and anything else the pages do not show stay as they are
            user = replace(self.config.developer, ssh_keys=user.ssh_keys,
                           passwordless=user.passwordless)  # fmt: skip
        return replace(
            self.config,
            hostname=self.hostname.get_text().strip(),
            users=(user, *self.config.users[1:]),
            root="locked" if self.root_locked.get_active() else "password",
            recovery_key=self.recovery.get_active(),
            docker_rootless=self.rootless.get_active(),
            remote_unlock=self.remote.get_active(),
            locale=self.locale.get_text().strip(),
            keymap=self.keymap.get_text().strip(),
            timezone=self.timezone.get_text().strip(),
            wifi=tuple(
                n.get_text().strip() for n, _, _, _ in self.wifi_rows if n.get_text().strip()
            ),
            unlock_wifi=tuple(
                n.get_text().strip()
                for n, _, u, _ in self.wifi_rows
                if n.get_text().strip() and u.get_active()
            ),
            workloads=tuple(w for w, c in self.picks.items() if c.get_active()),
            add_packages=self.additions,
            remove_packages=self.removals,
            start_services=tuple(
                s
                for s, (w, c) in self.starts.items()
                if c.get_active() and self.picks[w].get_active()
            ),
            accepted_licences=self.accepted,
            desktop_session=(self.session.get_active_id() or "")
            if self.picks["desktop"].get_active()
            else "",
            display_manager=self.greeter.get_active_id() or "sddm",
            autologin=self.autologin.get_active(),
            nightly_updates=self.nightly.get_active(),
            tuning=tuning,
        )

    def refresh(self) -> None:
        """Re-validate after every change and allow "Next" only on a valid page (IMG-42)."""
        if not hasattr(self, "confirm"):
            return  # still building the pages
        config = self.read()
        problems = model.validate(config)

        def about(*names: str) -> list[str]:
            return [p.message for p in problems if p.field.split(".")[0] in names]

        if self.base:
            problems = [p for p in problems if p.field != "hostname"]
        else:
            row = self.device_list.get_selected_row()
            self.device = self.found[row.get_index()] if row else None
            self.a.set_page_complete(self.pages["target"], self.device is not None)
            self.change_stick.set_sensitive(bool(self.device and self.device.stick))
        named, why = identity(config, self.known_hostnames, fixed=bool(self.base))
        self.problem_identity.set_text(why)
        self.a.set_page_complete(self.pages["identity"], named)
        phrase = secrets.Secret(self.passphrase.get_text())
        ok, verdict = secrets.strength(phrase)
        given = bool(len(phrase))
        phrase.wipe()
        same = self.passphrase.get_text() == self.passphrase2.get_text()
        if not same:
            verdict = "the two entries differ"
        elif given and not ok:
            verdict = f"weak ({verdict}): allowed, but whoever guesses it can read the stick"
        self.strength.set_text(verdict if given else "")
        root_ok = self.root_locked.get_active() or bool(self.root_password.get_text())
        self.root_password.set_sensitive(not self.root_locked.get_active())
        if self.base:  # a node keeps its passphrase and root password unless new ones are typed
            root_ok = root_ok or self.base.root == "password"
            self.a.set_page_complete(self.pages["security"], same and root_ok)
        else:
            self.a.set_page_complete(self.pages["security"], given and same and root_ok)  # IMG-25
        self.a.set_page_complete(self.pages["users"], not about("users"))  # IMG-27
        known = set(self.base.wifi) if self.base else set()  # a node has their keys already
        keyless = [
            n.get_text()
            for n, k, _, _ in self.wifi_rows
            if n.get_text().strip() and not k.get_text() and n.get_text().strip() not in known
        ]
        wifi = about("wifi") + [f"{ssid!r} needs its key" for ssid in keyless]
        self.problem_locale.set_text("\n".join(wifi))
        self.a.set_page_complete(self.pages["locale"], not wifi)
        self.problem_tuning.set_text("\n".join(about("tuning")))
        self.a.set_page_complete(self.pages["tuning"], not about("tuning"))
        try:
            licensed = not workloads.unaccepted(config, self.catalog)  # PROF-21
        except ValueError:
            licensed = False
        if self.base:
            change = self.change(config)
            ready = licensed and not change[1] and bool(change[0] and change[0].steps)
            self.a.set_page_complete(self.pages["summary"], ready)
            return
        serial = self.device.serial if self.device else None
        ready = (
            not problems
            and licensed
            and serial is not None
            and self.confirm.get_text().strip().lower() == WIPE
            and not getattr(self, "missing", [])
        )
        self.a.set_page_complete(self.pages["summary"], ready)

    def on_prepare(self, _a: Any, page: Any) -> None:
        if page is self.pages.get("target"):
            self.apply_profile()
        elif page is self.pages["workloads"]:
            self.size_estimate()
        elif page is self.pages["summary"]:
            self.summarise()
        elif page is self.pages["create"]:
            work = self.run_apply if self.base else self.run_create
            threading.Thread(target=work, daemon=True).start()

    def size_estimate(self) -> None:
        config = self.read()
        selection = workloads.resolve(config, self.catalog)
        self.show_packages()
        capacity = self.device.size if self.device else 0
        self.size_note.set_text("estimating the installed size…")

        def work() -> None:
            needed = workloads.required_bytes(self.host.size_mib(list(selection.packages)))
            fits = "fits" if needed <= capacity else "DOES NOT FIT"
            text = f"{needed / GIB:.1f} GiB needed (with 20 % headroom) of {capacity / GIB:.0f} GiB"
            self.GLib.idle_add(self.size_note.set_text, f"{text}: {fits}")

        threading.Thread(target=work, daemon=True).start()

    def workload_toggled(self, *_: object) -> None:
        for wid, start in self.starts.values():
            start.set_sensitive(self.picks[wid].get_active())
        self.session_row.set_sensitive(self.picks["desktop"].get_active())
        self.settle_licences()
        self.refresh()
        self.show_packages()

    def settle_licences(self) -> None:
        """PROF-21: every newly selected licensed component asks before it stays selected."""
        try:
            pending = workloads.unaccepted(self.read(), self.catalog)
        except ValueError:
            return
        for name, terms in pending.items():
            if name not in workloads.unaccepted(self.read(), self.catalog):
                continue  # settled meanwhile: a decline re-enters through workload_toggled
            config = workloads.settle_licence(self.read(), name, self.confirm_licence(name, terms))
            self.accepted = config.accepted_licences
            self.additions, self.removals = config.add_packages, config.remove_packages
            if name in self.picks and name not in config.workloads:
                self.picks[name].set_active(False)  # toggles back into workload_toggled

    def confirm_licence(self, name: str, terms: str) -> bool:
        gtk = self.Gtk
        dialog = gtk.MessageDialog(
            transient_for=self.a,
            modal=True,
            message_type=gtk.MessageType.QUESTION,
            buttons=gtk.ButtonsType.NONE,
            text=f"Licence terms: {name}",
        )
        dialog.format_secondary_text(f"{terms}\n\nAccept these terms to keep {name} selected.")
        dialog.add_buttons("Decline", gtk.ResponseType.REJECT, "Accept", gtk.ResponseType.ACCEPT)
        accepted = bool(dialog.run() == gtk.ResponseType.ACCEPT)
        dialog.destroy()
        return accepted

    def show_packages(self) -> None:
        """PROF-23: every package with the workloads that chose it; uncheck to remove."""
        if not hasattr(self, "package_list"):
            return
        gtk = self.Gtk
        for child in self.package_list.get_children():
            self.package_list.remove(child)
        try:
            listed = workloads.rows(self.read(), self.catalog)
        except ValueError as e:
            self.package_note.set_text(str(e))
            return
        for r in listed:
            built = "  (built from source)" if r.built else ""
            check = gtk.CheckButton(label=f"{r.name}  —  {r.origin}{built}", active=r.checked)
            if r.required:
                check.set_sensitive(False)
                check.set_tooltip_text("required by Core, which every stick has")
            check.connect("toggled", self.toggled, r.name)
            self.package_list.add(check)
        added, removed = len(self.additions), len(self.removals)
        self.package_note.set_text(
            f"{sum(r.checked for r in listed)} packages; {added} added, {removed} removed "
            "against the workloads"
        )
        self.package_list.show_all()

    def toggled(self, check: Any, name: str) -> None:
        try:
            config = workloads.toggle(self.read(), name, check.get_active())
        except ValueError as e:
            self.package_note.set_text(str(e))
            return
        self.additions, self.removals = config.add_packages, config.remove_packages
        self.settle_licences()
        self.GLib.idle_add(self.show_packages)

    def add_spec(self, spec: str) -> None:
        try:
            config = workloads.add(self.read(), spec)
        except ValueError as e:
            self.package_note.set_text(str(e))
            return
        self.additions, self.removals = config.add_packages, config.remove_packages
        self.settle_licences()
        self.source.set_text("")
        self.show_packages()

    def run_search(self) -> None:
        term = self.search.get_text().strip()
        for child in self.results.get_children():
            self.results.remove(child)
        if not term:
            return
        self.show_found(self.host.search_repo(term)[:40])

        def aur() -> None:
            found = self.host.search_aur(term)[:40]
            self.GLib.idle_add(self.show_found, found)

        threading.Thread(target=aur, daemon=True).start()

    def show_found(self, found: list[workloads.Found]) -> bool:
        gtk = self.Gtk
        for f in found:
            row = gtk.Box(spacing=8, margin_start=4, margin_end=4)
            text = gtk.Label(xalign=0, wrap=True, hexpand=True)
            text.set_markup(
                f"<b>{_esc(f.name)}</b> {_esc(f.version)} <small>[{_esc(f.repo)}]</small>\n"
                f"<small>{_esc(f.description[:160])}</small>"
            )
            take = gtk.Button(label="Add", valign=gtk.Align.CENTER)
            take.connect("clicked", lambda _b, spec=f.spec: self.add_spec(spec))
            row.pack_start(text, True, True, 0)
            row.pack_start(take, False, False, 0)
            self.results.add(row)
        self.results.show_all()
        return False

    def held(self) -> secrets.Secrets:
        """The secrets the pages hold now, for one change (IMG-46): a typed field only."""
        c = self.read()
        held = secrets.Secrets()
        if self.current.get_text():
            held.passphrase = secrets.Secret(self.current.get_text())
        if self.passphrase.get_text():
            held.new_passphrase = secrets.Secret(self.passphrase.get_text())
        if self.user_password.get_text() and not c.developer.passwordless:
            held.passwords[c.developer.name] = secrets.Secret(self.user_password.get_text())
        if c.root == "password" and self.root_password.get_text():
            held.passwords["root"] = secrets.Secret(self.root_password.get_text())
        for name, key, _, _ in self.wifi_rows:
            if name.get_text().strip() and key.get_text():
                held.wifi[name.get_text().strip()] = secrets.Secret(key.get_text())
        return held

    def sources(self) -> str:
        """#208: a node may build itself or take packages built here; a stick is built for here."""
        here = getattr(self, "build_here", None)  # validation runs before the summary page exists
        sent = self.host.kind == "node" and here is not None and here.get_active()
        return "sent" if sent else "here"

    def change(self, c: model.StickConfig) -> tuple[reconfigure.Plan | None, list[model.Problem]]:
        """What Apply would do on the node, or why it may not (IMG-46)."""
        assert self.base is not None  # noqa: S101 - node mode only
        held = self.held()
        given = reconfigure.Given.of(held)
        held.wipe()
        found = reconfigure.problems(self.base, c, given)
        if found:
            return None, found
        try:
            plan = reconfigure.plan(self.base, c, given, catalog=self.catalog,
                                    sources=self.sources())  # fmt: skip
            return plan, []
        except ValueError as e:
            return None, [model.Problem("workloads", str(e))]

    def summarise_node(self, c: model.StickConfig) -> None:
        plan, found = self.change(c)
        name = _esc(self.config.hostname)
        if found:
            text = f"<b>{name}</b> cannot take this change:\n" + "\n".join(
                f"• {_esc(p.message)}" for p in found
            )
        elif plan is None or not plan.steps:
            text = f"<b>{name}</b> already runs this configuration: nothing to change."
        else:
            text = f"<b>Changes on {name}</b>, in this order:\n" + "\n".join(
                f"• {_esc(s.what)}" for s in plan.steps
            )
            if plan.notes:
                text += "\n\n<b>Afterwards</b>\n" + "\n".join(f"• {_esc(n)}" for n in plan.notes)
            if plan.sources and self.sources() == "sent":
                text = (f"<b>First, on this machine:</b> build {_esc(', '.join(plan.sources))} "
                        "in a clean chroot\n\n") + text  # fmt: skip
        if plan and plan.sources and self.host.kind == "node":  # #208: where to build them
            self.build_choice.show_all()
        else:
            self.build_choice.hide()
        self.summary.set_markup(text)
        self.install_button.set_visible(False)
        self.missing: list[str] = []
        how = {
            "node": "Apply runs this on the node through <tt>sudo</tt>.",
            "stick": "Apply opens the stick as administrator and changes its system in a chroot; "
            "what needs a running system happens when it boots.",
        }[self.host.kind]
        self.erase_note.set_markup(how + " Nothing else on it changes.")

    def summarise(self) -> None:
        c = self.read()
        if self.base:
            self.summarise_node(c)
            return
        d = self.device
        t = c.tuning
        self.summary.set_markup(
            f"<b>{_esc(c.hostname)}</b> on <b>{_esc(d.label if d else '-')}</b>\n\n"
            f"user {_esc(c.developer.name)} "
            f"({'no password' if c.developer.passwordless else 'password ••••••'}), root {c.root}, "
            f"passphrase ••••••\n{_esc(c.locale)}, keymap {_esc(c.keymap)}, {_esc(c.timezone)}\n"
            f"workloads: {_esc(', '.join(c.workloads))}\n"
            f"packages: {self.package_count(c)}; added: {_esc(', '.join(c.add_packages) or '-')}; "
            f"removed: {_esc(', '.join(c.remove_packages) or '-')}\n"
            f"desktop session: {_esc(c.desktop_session or '-')} ({_esc(c.display_manager)}"
            f"{', automatic login' if c.desktop_session and c.autologin else ''}); "
            f"started at boot: {_esc(', '.join(c.start_services) or '-')}; "
            f"licences accepted: {_esc(', '.join(c.accepted_licences) or '-')}\n"
            f"tuning: {t.preset}, swap {t.swap}, /tmp {t.tmp}, {t.scheduler}, {t.kernel}; "
            f"nightly updates {'on' if c.nightly_updates else 'off'}"
        )
        self.missing = self.host_missing(c)
        if self.missing:
            self.summary.set_markup(
                self.summary.get_label()
                + "\n\n<b>Install on this machine first:</b> "
                + _esc(", ".join(self.missing))
            )
        self.install_button.set_visible(bool(self.missing_packages))
        drive = f"{d.model} ({d.serial}, {d.size / GIB:.0f} GiB)" if d else "the selected drive"
        self.erase_note.set_markup(
            f"Everything on <b>{_esc(drive)}</b> will be erased. Type <b>{WIPE}</b> to confirm:"
        )

    def host_missing(self, c: model.StickConfig) -> list[str]:
        """What this machine lacks to run the plan, so creation stops here, not after the wipe."""
        self.missing_packages: list[str] = []
        try:
            selection = workloads.resolve(c, self.catalog)
        except ValueError:
            return []
        target = build.Target("stick.img", 2**35, image=True)
        needed = build.host_commands(build.plan(c, selection, target, build.Ids()))
        self.missing_packages = build.missing_packages(needed)
        return build.missing_tools(needed)

    def install_missing(self) -> None:
        """One click instead of a terminal: pacman installs the builder's missing packages."""
        packages = list(self.missing_packages)
        self.install_button.set_sensitive(False)
        self.install_button.set_label(f"Installing {', '.join(packages)}…")

        def work() -> None:
            code, out = self.host.install(packages)
            self.GLib.idle_add(self.installed, code, out)

        threading.Thread(target=work, daemon=True).start()

    def installed(self, code: int, out: str) -> bool:
        self.install_button.set_sensitive(True)
        self.install_button.set_label("Install them now")
        self.summarise()
        if code:
            self.summary.set_markup(
                self.summary.get_label()
                + f"\n\n<b>Installing failed ({code}):</b> {_esc(out[-300:])}"
            )
        self.refresh()
        return False

    def package_count(self, c: model.StickConfig) -> int:
        try:
            selection = workloads.resolve(c, self.catalog)
        except ValueError:
            return 0
        return len(selection.packages) + len(selection.aur)

    def save_profile(self, path: Path | None = None) -> Path:
        gtk = self.Gtk
        if path is None:
            chooser = gtk.FileChooserNative(title="Save profile", action=gtk.FileChooserAction.SAVE)
            chooser.set_current_name(f"{self.read().hostname or 'stick'}.wdstick.toml")
            if chooser.run() != gtk.ResponseType.ACCEPT:
                return Path()
            path = Path(chooser.get_filename())
        model.save(self.read(), path)
        return path

    def created(self, config: model.StickConfig) -> secrets.Secrets:
        """The secrets of a new stick, exactly as typed: the CLI gets these bytes (IMG-14)."""
        return held_secrets(
            config,
            self.passphrase.get_text(),
            self.user_password.get_text(),
            self.root_password.get_text(),
            [(name.get_text(), key.get_text()) for name, key, _, _ in self.wifi_rows],
        )

    def run_create(self) -> None:
        """The CLI does the work; the wizard feeds it the secrets on its stdin (IMG-14)."""
        config = self.read()
        work = Path(tempfile.mkdtemp(prefix="wd-wizard-"))
        profile = work / "stick.wdstick.toml"
        model.save(config, profile)
        request = work / "prebind.json"
        if self.prebind.get_active():
            self.host.prebind_request(request)
        held = self.created(config)
        secret = secrets.stream(held)
        held.wipe()

        assert self.device is not None  # noqa: S101 - the target page requires one
        argv = [
            sys.executable,
            "-m",
            "wraithdock.stick.cli",
            "create",
            "--profile",
            str(profile),
            "--device",
            self.device.path,
            "--yes",
            "--secrets-fd",
            "0",
        ]
        if request.exists():
            argv += ["--prebind", str(request)]
        keys = [key for _, key, _, _ in self.wifi_rows]
        for e in (self.passphrase, self.passphrase2, self.user_password, self.root_password, *keys):
            self.GLib.idle_add(e.set_text, "")
        steps = [77.0]  # until the CLI says how many its plan has
        seen = [0]

        recovery: list[str] = []

        def line(text: str) -> None:
            label, _, key = text.partition(": ")
            if label.startswith("LUKS recovery key") and key:
                recovery.append(key)  # for the Done page only, never the log view
                return
            if label == "plan" and key.endswith(" steps") and key.split()[0].isdigit():
                steps[0] = float(key.split()[0])
                return
            if text.startswith("==> "):
                seen[0] += 1
            fraction = min(seen[0] / steps[0], 0.99)
            self.GLib.idle_add(self.show_line, text, fraction)

        self.GLib.idle_add(self.start_clock)
        code = self.host.create(argv, secret, line)
        reply = request.with_suffix(".reply.json")
        if code == 0 and reply.exists():
            self.host.prebind_import(reply)
        shutil.rmtree(work, ignore_errors=True)
        self.GLib.idle_add(self.finished, code, config, "".join(recovery))

    def run_apply(self) -> None:
        """IMG-46: the node's own `config apply` under one sudo; secrets on its stdin only."""
        from wraithdock.node import configure

        assert self.base is not None  # noqa: S101 - node mode only
        config, held = self.read(), self.held()
        where = self.sources()
        packages: dict[str, bytes] | None = None
        plan, _ = self.change(config)
        password = self.sudo.get_text()
        keys = [key for _, key, _, _ in self.wifi_rows]
        for e in (self.current, self.passphrase, self.passphrase2, self.user_password,
                  self.root_password, self.sudo, *keys):  # fmt: skip
            self.GLib.idle_add(e.set_text, "")
        steps, seen, recovery = [1.0], [0], []

        def line(text: str) -> None:
            label, _, key = text.partition(": ")
            if label.startswith("LUKS recovery key") and key:
                recovery.append(key)
                return
            if label == "plan" and key.endswith(" steps") and key.split()[0].isdigit():
                steps[0] = float(key.split()[0])
                return
            if text.startswith("==> "):
                seen[0] += 1
            self.GLib.idle_add(self.show_line, text, min(seen[0] / steps[0], 0.99))

        self.GLib.idle_add(self.start_clock)
        if where == "sent" and plan is not None and plan.sources:
            repositories = workloads.resolve(config, self.catalog).repositories
            packages = self.host.build_sources(plan.sources, repositories, line)
            if packages is None:
                held.wipe()
                line("building on this machine failed; the node was not changed")
                self.GLib.idle_add(self.finished, 7, config, "")
                return
        request = configure.request(self.base, config, held, where, packages)
        held.wipe()
        try:
            if not self.host.may_change(password):
                line(f"sudo on {config.hostname} did not accept the password")
                code = 5
            else:
                code = self.host.change(request, password, line)
        except (ConnectionError, OSError) as e:
            line(f"{config.hostname} cannot be reached: {e}")
            code = 6
        if code == 0:
            self.base = config
        self.GLib.idle_add(self.finished, code, config, "".join(recovery))

    def start_clock(self) -> bool:
        """The step under way and how long it has run, every second, so a quiet step (pacstrap
        downloading for minutes) is still seen working."""
        self.step, self.step_since, self.creating = "starting", time.monotonic(), True
        self.GLib.timeout_add_seconds(1, self.tick)
        return False

    def tick(self) -> bool:
        if not self.creating:
            return False
        took = int(time.monotonic() - self.step_since)
        self.progress.set_text(f"{self.step} · {took // 60}:{took % 60:02d}")
        return True

    def show_line(self, text: str, fraction: float) -> None:
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), text + "\n")
        self.log.scroll_mark_onscreen(self.log_end)
        self.progress.set_fraction(fraction)
        if text.startswith("==> "):
            self.step, self.step_since = text.removeprefix("==> ")[:70], time.monotonic()
        self.tick()

    def finished(self, code: int, config: model.StickConfig, recovery: str = "") -> None:
        self.creating = False
        if code == 0:
            self.progress.set_text("done")
        self.progress.set_fraction(1.0 if code == 0 else self.progress.get_fraction())
        self.a.set_page_complete(self.pages["create"], code == 0)
        if code == 0 and self.base is not None:
            self.done_text.set_markup(
                f"<b>{_esc(config.hostname)}</b> "
                + (
                    "runs the new configuration. What waits for a reboot or a login"
                    if self.host.kind == "node"
                    else "on the stick has the new configuration; it was closed. What waits for "
                    "its next boot"
                )
                + " is listed in the log on the previous page."
                + (
                    "\n\nRecovery key, shown only now; print it or write it down:\n"
                    f"<tt><big>{_esc(recovery)}</big></tt>"
                    if recovery
                    else ""
                )
            )
        elif code == 0:
            self.done_text.set_markup(
                f"<b>{_esc(config.hostname)}</b> is ready and was ejected.\n\nBoot a PC from it, "
                "unlock it with the passphrase, then bind this machine from the node's console "
                "(<tt>wraithdock-node pair</tt>) with <tt>wraithdock bind</tt>."
                + (
                    "\n\nRecovery key, shown only now; print it or write it down:\n"
                    f"<tt><big>{_esc(recovery)}</big></tt>"
                    if recovery
                    else ""
                )
            )
        else:
            self.progress.set_text(f"failed ({code}); the log above says where")
            self.retry.show()


def _esc(text: object) -> str:
    from xml.sax.saxutils import escape

    return escape(str(text))


# -- screenshots ---------------------------------------------------------------------------------

DEMO = model.StickConfig(
    "forge",
    (
        model.User(
            "dev", ("wheel",), ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDemoKeyOnly dev@laptop",)
        ),
    ),
    locale="de_DE.UTF-8",
    keymap="de-latin1",
    timezone="Europe/Berlin",
    wifi=("home-5g",),
    unlock_wifi=("home-5g",),  # the network screenshot shows a boot-unlock tick
    nightly_updates=True,  # the tuning screenshot shows the option chosen
    workloads=(
        "core",
        "repositories",
        "remote-gui",
        "python",
        "rust",
        "containers",
        "desktop",
        "web",
    ),
    desktop_session="tilewin",
    start_services=("nginx", "php-fpm"),
)


NODE_PAGES = ("node-security", "node-summary")  # the wizard on a bound node (IMG-45, 46)


def node_screenshot(page: str) -> Wizard:
    """A demo node's change: a workload, the time zone, a new network and a new password."""
    host = DemoNodeHost()
    w = Wizard(host, host.profile(), base=True)
    w.a.show_all()
    w.picks["go"].set_active(True)
    w.picks["web"].set_active(False)
    w.timezone.set_text("Europe/Vienna")
    w.nightly.set_active(False)
    w.add_wifi("lab-2g", "demo-key-three")
    w.user_password.set_text("demo-password")
    w.sudo.set_text("demo-password")
    w.a.set_current_page(list(w.pages).index(page.removeprefix("node-")))
    return w


def screenshot(page: str, output: Path) -> None:
    """A wizard page; `packages` is the workloads page on its Individual packages tab, and
    `node-<page>` the page on a bound node."""
    if page not in (*PAGES, "packages", *NODE_PAGES):
        known = ", ".join((*PAGES, "packages", *NODE_PAGES))
        raise ValueError(f"unknown page {page!r}; one of {known}")
    os.environ["LANGUAGE"] = "C"
    if page in NODE_PAGES:
        _capture(node_screenshot(page), output)
        return
    w = Wizard(DemoHost(), DEMO)
    w.a.show_all()
    w.device_list.select_row(w.device_list.get_row_at_index(1))
    w.passphrase.set_text("correct horse battery staple orbit lantern")
    w.passphrase2.set_text("correct horse battery staple orbit lantern")
    w.user_password.set_text("demo-password")
    w.import_wifi(ask=False)
    if page == "packages":  # PROF-23..25: an addition of each kind and one removal
        for spec in ("htop", "aur:yay-bin", "git+https://github.com/Hawkynt/failBrauwser.git"):
            w.add_spec(spec)
        w.additions, w.removals = w.additions, ("sccache",)
        w.search.set_text("ripgrep")
        w.run_search()
        w.tabs.set_current_page(1)
        page = "workloads"
    w.a.set_current_page(PAGES.index(page))
    _capture(w, output)


def _capture(w: Wizard, output: Path) -> None:
    gtk = w.Gtk
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        while gtk.events_pending():
            gtk.main_iteration_do(False)
        time.sleep(0.02)
    from gi.repository import Gdk

    window = w.a.get_window()
    pixbuf = Gdk.pixbuf_get_from_window(window, 0, 0, window.get_width(), window.get_height())
    output.parent.mkdir(parents=True, exist_ok=True)
    pixbuf.savev(str(output), "png", [], [])


def open_existing(
    device: str,
) -> tuple[StickHost, model.StickConfig, str] | None:  # pragma: no cover - a dialog and root
    """Asks for the stick's passphrase until it opens the stick or the user gives up."""
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    found = next((d for d in Host().devices() if d.path == device), None)
    if found is None or not found.stick:
        print(f"{device}: no WraithDock stick", file=sys.stderr)
        return None
    host, problem = StickHost(device, found.stick), ""
    while True:
        dialog = Gtk.Dialog(title=f"Open the stick {found.stick}", modal=True)
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Open", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(10)
        box.set_border_width(18)
        text = f"{found.label}\nIts passphrase opens it to read and change its configuration."
        box.pack_start(Gtk.Label(label=text + (f"\n\n{problem}" if problem else ""), xalign=0),
                       False, False, 0)  # fmt: skip
        entry = revealable(Gtk.Entry(visibility=False, activates_default=True))
        box.pack_start(entry, False, False, 0)
        dialog.show_all()
        answer = dialog.run()
        phrase = entry.get_text()
        dialog.destroy()
        if answer != Gtk.ResponseType.OK:
            return None
        code, out = host.read(phrase)
        if code == 0:
            return host, model.loads(out), phrase
        problem = "The passphrase did not open it." if code == 5 else out.strip()[-300:]


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wraithdock-stick wizard")
    p.add_argument("--profile", type=Path, help="start from this saved profile")
    p.add_argument("--node", help="change this bound node instead of creating a stick (IMG-45)")
    p.add_argument("--stick", help="change the WraithDock stick in this drive (IMG-47)")
    p.add_argument("--screenshot-demo", metavar="PAGE:FILE.png")
    args = p.parse_args(argv)
    if args.screenshot_demo:
        page, _, out = args.screenshot_demo.partition(":")
        screenshot(page, Path(out or f"wizard-{page}.png"))
        return 0
    if args.node:
        host = NodeHost(args.node)
        try:
            current = host.profile()
        except (ConnectionError, RuntimeError, ValueError, OSError) as e:
            print(f"{host.name}: {e}", file=sys.stderr)
            return 6
        w = Wizard(host, current, base=True)
    elif args.stick:
        opened = open_existing(args.stick)
        if opened is None:
            return 1
        w = Wizard(opened[0], opened[1], base=True)
        w.current.set_text(opened[2])  # the disk steps need it; it opened the stick already
    else:
        w = Wizard(Host(), model.load(args.profile) if args.profile else None)
    w.a.show_all()
    w.Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
