"""The stick wizard (PRD-02 "Wizard pages", IMG-23): GTK pages over the same validated model as
`wraithdock-stick create --profile`. It writes a profile, then runs that very command (through
`pkexec` unless already root) with the secrets on pipes, never argv or the environment (IMG-14).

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

from wraithdock.stick import devices, model, secrets, workloads

GIB = 2**30


class Host:
    """What the wizard needs from the machine; `DemoHost` replaces it for screenshots."""

    def devices(self) -> list[devices.Device]:
        return devices.parse(devices.lsblk())

    def size_mib(self, packages: Sequence[str]) -> float:
        return workloads.installed_mib(packages)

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

    def create(
        self, argv: list[str], fds: list[int], line: Callable[[str], None]
    ) -> int:  # pragma: no cover - needs root and a stick; the CLI it runs is tested
        prefix = [] if os.geteuid() == 0 else ["pkexec"]
        with subprocess.Popen(
            [*prefix, *argv],
            pass_fds=fds,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        ) as proc:
            for fd in fds:
                os.close(fd)
            assert proc.stdout is not None  # noqa: S101 - narrowing: stdout=PIPE
            for text in proc.stdout:
                line(text.rstrip())
            return proc.wait()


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
       "serial": "4C530001234567891234", "mountpoint": null}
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


class Wizard:
    def __init__(self, host: Host, config: model.StickConfig | None = None) -> None:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk

        self.Gtk, self.GLib, self.host = Gtk, GLib, host
        self.config = config or model.StickConfig("", (model.User("dev", ("wheel",)),))
        if not self.config.hostname:
            from wraithdock.stick.cli import suggest_hostname

            self.config = replace(self.config, hostname=suggest_hostname())
        self.known_hostnames = host.known_hostnames()
        self.catalog = workloads.catalog()
        self.device: devices.Device | None = None
        self.a = Gtk.Assistant(title="Create a WraithDock stick")
        self.a.set_default_size(920, 640)
        self.pages: dict[str, Any] = {}
        for name in PAGES:
            getattr(self, f"page_{name}")()
        self.a.connect("cancel", lambda *_: Gtk.main_quit())
        self.a.connect("close", lambda *_: Gtk.main_quit())
        self.a.connect("prepare", self.on_prepare)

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
        return e

    def combo(self, options: dict[str, str], active: str) -> Any:
        c = self.Gtk.ComboBoxText()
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
        again = gtk.Button(label="Refresh", halign=gtk.Align.START)
        again.connect("clicked", lambda *_: self.fill_devices())
        box.pack_start(again, False, False, 0)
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
            label.set_markup(text + (f"\n<i>refused: {_esc(reason)}</i>" if reason else ""))
            row = gtk.ListBoxRow()
            row.add(label)
            row.set_sensitive(not d.refusals)
            self.device_list.add(row)
        self.device_list.show_all()

    def page_identity(self) -> None:
        box = self.add("identity", "Identity", complete=False)
        self.note(
            box,
            "The hostname is burned in: the stick announces itself under it and the "
            "unlock prompt names it.",
        )
        g = self.grid(box)
        self.hostname = self.field(g, 0, "Hostname", self.entry(self.config.hostname, hint="forge"))
        self.problem_identity = self.note(box, "")

    def page_security(self) -> None:
        gtk = self.Gtk
        box = self.add("security", "Security", complete=False)
        self.note(
            box,
            "The passphrase unlocks the whole stick at every boot. It is never saved; "
            "write it down.",
        )
        g = self.grid(box)
        self.passphrase = self.field(g, 0, "Passphrase", self.entry(secret=True))
        self.passphrase2 = self.field(g, 1, "Again", self.entry(secret=True))
        gen = gtk.Button(label="Generate (diceware)", halign=gtk.Align.START)
        gen.connect("clicked", lambda *_: self.generate())
        self.field(g, 2, "", gen)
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
            label="Remote unlock: this machine may type the passphrase over the network "
            "(needs pre-binding)",
            active=self.config.remote_unlock,
        )
        box.pack_start(self.remote, False, False, 0)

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
        self.hostname.set_text(c.hostname)
        self.user.set_text(c.developer.name)
        self.keys.get_buffer().set_text("\n".join(c.developer.ssh_keys))
        self.root_locked.set_active(c.root == "locked")
        self.recovery.set_active(c.recovery_key)
        self.remote.set_active(c.remote_unlock)
        for widget, value in (
            (self.locale, c.locale),
            (self.keymap, c.keymap),
            (self.timezone, c.timezone),
            (self.add_packages, " ".join(c.add_packages)),
            (self.remove_packages, " ".join(c.remove_packages)),
        ):
            widget.set_text(value)
        for entry in list(self.wifi_rows):
            self.drop_wifi(entry)
        for ssid in c.wifi:
            self.add_wifi(ssid, "")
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
        self.refresh()

    def generate(self) -> None:
        phrase = secrets.diceware()
        text = phrase.reveal().decode()
        phrase.wipe()
        for e in (self.passphrase, self.passphrase2):
            e.set_text(text)
            e.set_visibility(True)

    def page_users(self) -> None:
        gtk = self.Gtk
        box = self.add("users", "Users", complete=False)
        g = self.grid(box)
        self.user = self.field(g, 0, "Development user", self.entry(self.config.developer.name))
        self.user_password = self.field(g, 1, "Password", self.entry(secret=True))
        self.note(box, "SSH public keys to authorise for this user, one per line (optional):")
        self.keys = gtk.TextView(monospace=True)
        self.keys.get_buffer().set_text("\n".join(self.config.developer.ssh_keys))
        frame = gtk.Frame()
        frame.add(self.keys)
        frame.set_size_request(-1, 90)
        box.pack_start(frame, False, False, 0)

    def page_locale(self) -> None:
        box = self.add("locale", "Locale and network")
        g = self.grid(box)
        self.locale = self.field(g, 0, "Locale", self.entry(self.config.locale))
        self.keymap = self.field(g, 1, "Keymap", self.entry(self.config.keymap))
        self.timezone = self.field(g, 2, "Timezone", self.entry(self.config.timezone))
        gtk = self.Gtk
        box.pack_start(gtk.Label(label="Wi-Fi networks", xalign=0), False, False, 0)
        self.wifi_box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(self.wifi_box, False, False, 0)
        self.wifi_rows: list[tuple[Any, Any, Any]] = []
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
            "stored in a profile.",
        )
        for ssid in self.config.wifi:
            self.add_wifi(ssid, "")

    def add_wifi(self, ssid: str, key: str) -> None:
        gtk = self.Gtk
        row = gtk.Box(spacing=6)
        name = self.entry(ssid, hint="SSID")
        secret = self.entry(key, secret=True, hint="WPA key")
        drop = gtk.Button.new_from_icon_name("list-remove-symbolic", gtk.IconSize.BUTTON)
        for widget, grow in ((name, True), (secret, True), (drop, False)):
            row.pack_start(widget, grow, grow, 0)
        entry = (name, secret, row)
        drop.connect("clicked", lambda *_: self.drop_wifi(entry))
        self.wifi_rows.append(entry)
        self.wifi_box.pack_start(row, False, False, 0)
        row.show_all()
        self.refresh()

    def drop_wifi(self, entry: tuple[Any, Any, Any]) -> None:
        self.wifi_rows.remove(entry)
        entry[2].destroy()
        self.refresh()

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
        known = {name.get_text().strip(): secret for name, secret, _ in self.wifi_rows}
        for ssid, key in found.items():
            if ssid in known:
                known[ssid].set_text(key)
            else:
                self.add_wifi(ssid, key)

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
        for wid, w in sorted(self.catalog.items(), key=lambda kv: (kv[0] != "core", kv[1].name)):
            check = gtk.CheckButton(active=wid in self.config.workloads)
            check.add(gtk.Label(label=f"{w.name} — {w.description}", xalign=0, wrap=True))
            check.set_sensitive(wid != "core")
            check.connect("toggled", lambda *_: self.refresh())
            inner.pack_start(check, False, False, 0)
            self.picks[wid] = check
        extra = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=8, margin=12)
        tabs.append_page(extra, gtk.Label(label="Individual packages"))
        g = self.grid(extra)
        self.add_packages = self.field(g, 0, "Add", self.entry(" ".join(self.config.add_packages)))
        self.remove_packages = self.field(
            g, 1, "Remove", self.entry(" ".join(self.config.remove_packages))
        )
        self.package_view = self.note(extra, "")
        self.size_note = self.note(box, "")

    def page_tuning(self) -> None:
        box = self.add("tuning", "Tuning (advanced)")
        t = self.config.tuning
        presets = {k: v[0] for k, v in model.PRESETS.items()}
        g = self.grid(box)
        self.preset = self.field(g, 0, "Preset", self.combo(presets, t.preset))
        self.preset.connect("changed", lambda c: self.apply_preset(c.get_active_id()))
        swaps = {"none": "", "zram": "recommended", "zram+swapfile": "flash wear on USB"}
        self.swap = self.field(g, 1, "Swap", self.combo(swaps, t.swap))
        tmps = {"tmpfs": "counts against RAM", "disk": ""}
        self.tmp = self.field(g, 2, "/tmp", self.combo(tmps, t.tmp))  # noqa: S108 - a label
        self.scheduler = self.field(
            g, 3, "CPU scheduler", self.combo(model.SCHEDULERS, t.scheduler)
        )
        self.kernel = self.field(g, 4, "Kernel", self.combo(model.KERNELS, t.kernel))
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
        save = gtk.Button(label="Save profile…", halign=gtk.Align.START)
        save.connect("clicked", lambda *_: self.save_profile())
        box.pack_start(save, False, False, 0)
        self.note(
            box,
            "Everything on the selected drive will be erased. Type its serial number to confirm:",
        )
        self.confirm = self.entry(hint="serial")
        box.pack_start(self.confirm, False, False, 0)

    def page_create(self) -> None:
        gtk = self.Gtk
        box = self.add("create", "Create", gtk.AssistantPageType.PROGRESS, complete=False)
        self.progress = gtk.ProgressBar(show_text=True)
        box.pack_start(self.progress, False, False, 0)
        self.log = gtk.TextView(monospace=True, editable=False)
        scroll = gtk.ScrolledWindow(vexpand=True)
        scroll.add(self.log)
        box.pack_start(scroll, True, True, 0)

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
            self.user.get_text().strip(), ("wheel",), tuple(k.strip() for k in keys if k.strip())
        )
        tuning = replace(
            model.PRESETS.get(self.preset.get_active_id() or "", ("", model.Tuning()))[1],
            swap=self.swap.get_active_id() or "zram",
            tmp=self.tmp.get_active_id() or "tmpfs",
            scheduler=self.scheduler.get_active_id() or "eevdf",
            kernel=self.kernel.get_active_id() or "linux",
        )
        if tuning.swap != "zram+swapfile":
            tuning = replace(tuning, swapfile_gib=0)
        elif not tuning.swapfile_gib:
            tuning = replace(tuning, swapfile_gib=8)
        return replace(
            self.config,
            hostname=self.hostname.get_text().strip(),
            users=(user, *self.config.users[1:]),
            root="locked" if self.root_locked.get_active() else "password",
            recovery_key=self.recovery.get_active(),
            remote_unlock=self.remote.get_active(),
            locale=self.locale.get_text().strip(),
            keymap=self.keymap.get_text().strip(),
            timezone=self.timezone.get_text().strip(),
            wifi=tuple(n.get_text().strip() for n, _, _ in self.wifi_rows if n.get_text().strip()),
            workloads=tuple(w for w, c in self.picks.items() if c.get_active()),
            add_packages=tuple(self.add_packages.get_text().split()),
            remove_packages=tuple(self.remove_packages.get_text().split()),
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

        row = self.device_list.get_selected_row()
        self.device = self.found[row.get_index()] if row else None
        self.a.set_page_complete(self.pages["target"], self.device is not None)
        taken = config.hostname in self.known_hostnames
        warning = [f"a known node is already called {config.hostname}"] if taken else []
        self.problem_identity.set_text("\n".join(about("hostname") + warning))
        self.a.set_page_complete(self.pages["identity"], not about("hostname"))
        phrase = secrets.Secret(self.passphrase.get_text())
        ok, verdict = secrets.strength(phrase)
        phrase.wipe()
        same = self.passphrase.get_text() == self.passphrase2.get_text()
        self.strength.set_text(verdict if same else "the two entries differ")
        root_ok = self.root_locked.get_active() or bool(self.root_password.get_text())
        self.root_password.set_sensitive(not self.root_locked.get_active())
        self.a.set_page_complete(self.pages["security"], ok and same and root_ok)
        users_ok = not about("users") and bool(self.user_password.get_text())
        self.a.set_page_complete(self.pages["users"], users_ok)
        keyless = [
            n.get_text() for n, k, _ in self.wifi_rows if n.get_text().strip() and not k.get_text()
        ]
        wifi = about("wifi") + [f"{ssid!r} needs its key" for ssid in keyless]
        self.problem_locale.set_text("\n".join(wifi))
        self.a.set_page_complete(self.pages["locale"], not wifi)
        self.problem_tuning.set_text("\n".join(about("tuning")))
        self.a.set_page_complete(self.pages["tuning"], not about("tuning"))
        serial = self.device.serial if self.device else None
        ready = not problems and serial is not None and self.confirm.get_text().strip() == serial
        self.a.set_page_complete(self.pages["summary"], ready)

    def on_prepare(self, _a: Any, page: Any) -> None:
        if page is self.pages["target"]:
            self.apply_profile()
        elif page is self.pages["workloads"]:
            self.size_estimate()
        elif page is self.pages["summary"]:
            self.summarise()
        elif page is self.pages["create"]:
            threading.Thread(target=self.run_create, daemon=True).start()

    def size_estimate(self) -> None:
        config = self.read()
        selection = workloads.resolve(config, self.catalog)
        self.package_view.set_text(
            "Selected by the workloads: "
            + ", ".join(sorted(selection.packages)[:60])
            + (" …" if len(selection.packages) > 60 else "")
        )
        capacity = self.device.size if self.device else 0
        self.size_note.set_text("estimating the installed size…")

        def work() -> None:
            needed = workloads.required_bytes(self.host.size_mib(list(selection.packages)))
            fits = "fits" if needed <= capacity else "DOES NOT FIT"
            text = f"{needed / GIB:.1f} GiB needed (with 20 % headroom) of {capacity / GIB:.0f} GiB"
            self.GLib.idle_add(self.size_note.set_text, f"{text}: {fits}")

        threading.Thread(target=work, daemon=True).start()

    def summarise(self) -> None:
        c = self.read()
        d = self.device
        t = c.tuning
        self.summary.set_markup(
            f"<b>{_esc(c.hostname)}</b> on <b>{_esc(d.label if d else '-')}</b>\n\n"
            f"user {_esc(c.developer.name)} (password ••••••), root {c.root}, "
            f"passphrase ••••••\n{_esc(c.locale)}, keymap {_esc(c.keymap)}, {_esc(c.timezone)}\n"
            f"workloads: {_esc(', '.join(c.workloads))}\n"
            f"tuning: {t.preset}, swap {t.swap}, /tmp {t.tmp}, {t.scheduler}, {t.kernel}"
        )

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

    def run_create(self) -> None:
        """The CLI does the work; the wizard feeds it the secrets on fresh pipes (IMG-14)."""
        config = self.read()
        work = Path(tempfile.mkdtemp(prefix="wd-wizard-"))
        profile = work / "stick.wdstick.toml"
        model.save(config, profile)
        request = work / "prebind.json"
        if self.prebind.get_active():
            self.host.prebind_request(request)
        fds: list[int] = []

        def pipe(text: str) -> int:
            r, w = os.pipe()
            os.write(w, text.encode() + b"\n")
            os.close(w)
            fds.append(r)
            return r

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
            "--passphrase-fd",
            str(pipe(self.passphrase.get_text())),
            "--password-fd",
            f"{config.developer.name}={pipe(self.user_password.get_text())}",
        ]
        if config.root == "password":
            argv += ["--password-fd", f"root={pipe(self.root_password.get_text())}"]
        for name, key, _ in self.wifi_rows:
            if name.get_text().strip():
                argv += ["--wifi-fd", f"{name.get_text().strip()}={pipe(key.get_text())}"]
        if request.exists():
            argv += ["--prebind", str(request)]
        keys = [key for _, key, _ in self.wifi_rows]
        for e in (self.passphrase, self.passphrase2, self.user_password, self.root_password, *keys):
            self.GLib.idle_add(e.set_text, "")
        steps = 40.0
        seen = [0]

        recovery: list[str] = []

        def line(text: str) -> None:
            label, _, key = text.partition(": ")
            if label.startswith("LUKS recovery key") and key:
                recovery.append(key)  # for the Done page only, never the log view
                return
            if text.startswith("==> "):
                seen[0] += 1
            fraction = min(seen[0] / steps, 0.99)
            self.GLib.idle_add(self.show_line, text, fraction)

        code = self.host.create(argv, fds, line)
        reply = request.with_suffix(".reply.json")
        if code == 0 and reply.exists():
            self.host.prebind_import(reply)
        shutil.rmtree(work, ignore_errors=True)
        self.GLib.idle_add(self.finished, code, config, "".join(recovery))

    def show_line(self, text: str, fraction: float) -> None:
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), text + "\n")
        self.progress.set_fraction(fraction)
        self.progress.set_text(text.removeprefix("==> ")[:80])

    def finished(self, code: int, config: model.StickConfig, recovery: str = "") -> None:
        self.progress.set_fraction(1.0 if code == 0 else self.progress.get_fraction())
        self.a.set_page_complete(self.pages["create"], code == 0)
        if code == 0:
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
    workloads=("core", "remote-gui", "python", "rust", "containers"),
)


def screenshot(page: str, output: Path) -> None:
    if page not in PAGES:
        raise ValueError(f"unknown page {page!r}; one of {', '.join(PAGES)}")
    os.environ["LANGUAGE"] = "C"
    w = Wizard(DemoHost(), DEMO)
    w.a.show_all()
    w.device_list.select_row(w.device_list.get_row_at_index(1))
    w.passphrase.set_text("correct horse battery staple orbit lantern")
    w.passphrase2.set_text("correct horse battery staple orbit lantern")
    w.user_password.set_text("demo-password")
    w.import_wifi(ask=False)
    w.a.set_current_page(PAGES.index(page))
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


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wraithdock-stick wizard")
    p.add_argument("--profile", type=Path, help="start from this saved profile")
    p.add_argument("--screenshot-demo", metavar="PAGE:FILE.png")
    args = p.parse_args(argv)
    if args.screenshot_demo:
        page, _, out = args.screenshot_demo.partition(":")
        screenshot(page, Path(out or f"wizard-{page}.png"))
        return 0
    w = Wizard(Host(), model.load(args.profile) if args.profile else None)
    w.a.show_all()
    w.Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
