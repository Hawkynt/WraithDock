"""The node's state on its own screen, for the tileWin session (PRD-03 NODE-17, NODE-18).

`wraithdock-node desktop` starts with the session (XDG autostart, as `wraithdock-desktop`).
The wallpaper stays the theme's or the user's. The helper:

- puts CPU, memory, disk-space, GPU-load and VRAM widgets on the taskbar for the PC the stick
  boots on, added to the user's own layout without touching the rest of it;
- installs and places the status widget (a tileWin code widget, `panel`) on the desktop and feeds
  it: online or plainly offline and what to do, how a client finds the node, what the machine
  is, and a Task Manager-like graph per resource with its history. The head follows network
  changes within seconds.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from wraithdock.node import panel

# Lines whose values keep changing (the graphs show them) or that "Find it" already says.
DROP = (
    "Uptime", "Shell", "Terminal", "Locale", "Packages", "Swap", "Display", "Icons", "Cursor",
    "Theme", "WM Theme", "Font", "Terminal Font", "Memory", "Disk", "Local IP", "Battery",
    "Power Adapter", "WM", "DE", "Window Manager",
)  # fmt: skip
ANSI = re.compile(r"\x1b\[[0-9;]*m")
MARK = "# >>> wraithdock hardware widgets (rewritten at every login)"
END = "# <<< wraithdock hardware widgets"
BASE = ("cpu", "memory", "storage")
NOISE = re.compile(r"\((?:R|TM|C)\)|®|™")
TILEWIN_DEFAULTS = Path("/usr/share/tileWin/config")
DEFAULT_TASKBAR = TILEWIN_DEFAULTS / "taskbar.conf"
FULL_EVERY = 300.0  # seconds between fastfetch runs: what it says hardly changes
HISTORY = Path("~/.local/state/wraithdock/history.json")
DESK_MARK = "# >>> wraithdock status widget"
DESK_END = "# <<< wraithdock status widget"


@dataclass(frozen=True)
class Net:
    online: bool
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class Gpu:
    widget: str  # gpu:wd-<card> for the load, gpu:wd-vram-<card> for video memory
    options: str  # the widget's block in taskbar.conf


def connectivity(routes_json: str, addresses_json: str) -> Net:
    """Online is a default route; the addresses are those a client on the LAN can reach."""
    routes = json.loads(routes_json or "[]")
    found: list[str] = []
    for link in json.loads(addresses_json or "[]"):
        name = str(link.get("ifname", ""))
        if name == "lo" or name.startswith(("docker", "veth", "br-", "virbr")):
            continue
        for a in link.get("addr_info", []):
            if a.get("scope", "global") == "global" and a.get("family") in ("inet", "inet6"):
                found.append(str(a["local"]))
    return Net(bool(routes), tuple(found))


def summary(fastfetch: str) -> list[str]:
    """fastfetch's `Key: value` lines, without the ones that change every minute."""
    out = []
    for raw in fastfetch.splitlines():
        line = ANSI.sub("", raw).strip()
        key, sep, _ = line.partition(":")
        if sep and key and not key.startswith(DROP) and "@" not in key:
            out.append(line)
    return out


def header(
    hostname: str, net: Net, lines: Sequence[str], wifi: Sequence[str], node: bool = True
) -> panel.Header:
    """The panel's head: the state in words, what to do or how to find the node, what it is;
    for this computer on a client (`node` false) its addresses instead of how to find it, and
    nothing about a stick."""
    facts = " · ".join(v for k in ("OS", "Kernel", "Host") if (v := value(lines, k)))
    if net.online:
        v4 = [a for a in net.addresses if ":" not in a] or list(net.addresses[:1])
        find = "Find it: " + " · ".join((f"{hostname}.local", *v4))
        if not node:
            find = "This computer · " + " · ".join(v4) if v4 else "This computer"
        return panel.Header(True, f"{hostname} is online", (find, facts), hostname)
    if not node:
        return panel.Header(
            False,
            "No network connection",
            ("Plug in a network cable or join a Wi-Fi network.", facts),
            hostname,
        )
    known = ", ".join(wifi)
    return panel.Header(
        False,
        "No network connection",
        (
            "Plug in a network cable, or pick a Wi-Fi network on the taskbar.",
            f"Wi-Fi networks this stick knows: {known}"
            if known
            else "This stick knows no Wi-Fi network yet.",
            facts,
        ),
        hostname,
    )


def value(lines: Sequence[str], key: str) -> str:
    """The value of fastfetch's first `key: value` line with that key, without (R) and (TM)."""
    for line in lines:
        name, _, rest = line.partition(":")
        if name.strip() == key:
            return " ".join(NOISE.sub("", rest).split())
    return ""


@dataclass(frozen=True)
class GpuInfo:
    vendor: str
    model: str
    discrete: bool
    vram: int
    memory_type: str = ""

    def labels(self) -> tuple[str, str, str]:
        if self.vram:
            memory = f"{self.vram / 2**30:.3g} GB {self.memory_type}".rstrip()
        else:
            memory = "VRAM —" if self.discrete else "Shared memory"
        return self.vendor, self.model, memory


def hardware_details(text: str) -> tuple[int, dict[str, GpuInfo]]:
    """Fastfetch's installed RAM bytes and GPU names keyed by their DRM card."""
    try:
        modules = json.loads(text)
    except ValueError:
        return 0, {}
    installed = 0
    models: dict[str, GpuInfo] = {}
    for module in modules if isinstance(modules, list) else []:
        if not isinstance(module, dict) or not isinstance(module.get("result"), list):
            continue
        for item in module["result"]:
            if not isinstance(item, dict):
                continue
            if module.get("type") == "PhysicalMemory":
                size = item.get("size")
                if item.get("installed") is True and type(size) is int and size > 0:
                    installed += size
            elif module.get("type") == "GPU":
                card = re.fullmatch(r"DRM \((card\d+)\)", str(item.get("platformApi")))
                name, vendor = item.get("name"), item.get("vendor")
                if card and isinstance(name, str) and name:
                    vendor = vendor if isinstance(vendor, str) else ""
                    if vendor and name.lower().startswith(vendor.lower() + " "):
                        name = name[len(vendor) :].lstrip()
                    memory = item.get("memory")
                    memory = memory if isinstance(memory, dict) else {}
                    dedicated = memory.get("dedicated")
                    total = dedicated.get("total") if isinstance(dedicated, dict) else None
                    models[card[1]] = GpuInfo(
                        vendor, name, item.get("type") == "Discrete",
                        total if type(total) is int and total > 0 else 0,
                        str(memory.get("type") or ""),
                    )  # fmt: skip
    return installed, models


def nouveau_memory(messages: str) -> dict[str, tuple[int, str]]:
    """The framebuffer size and memory type Nouveau detects and logs at boot, by PCI slot."""
    found = re.findall(r"nouveau ([\da-f:.]+): fb: (\d+) MiB(?: ([A-Z0-9]+))?", messages)
    return {pci: (int(mib) * 2**20, kind) for pci, mib, kind in found}


def widget_gpu(
    measured: Sequence[panel.GpuSource],
    inventory: dict[str, GpuInfo],
    nvidia: str,
    root: Path = Path("/"),
    boot_memory: dict[str, tuple[int, str]] | None = None,
) -> list[tuple[panel.GpuSource, GpuInfo]]:
    """Select the discrete GPU with most VRAM, or one integrated GPU if there is no discrete one."""
    devices = root / "sys/class/drm"
    inventory = inventory.copy()
    cards = {card: (devices / card / "device").resolve().name for card in inventory}
    boot_memory = boot_memory or {}
    for card, slot in cards.items():
        size, kind = boot_memory.get(slot, (0, ""))
        info = inventory[card]
        inventory[card] = replace(
            info, vram=info.vram or size, memory_type=info.memory_type or kind
        )
    info_by_slot = {pci: inventory[card] for card, pci in cards.items() if pci != "device"}
    nvidia_cards = {}
    for line in nvidia.splitlines():
        fields = [field.strip() for field in line.split(",")]
        if len(fields) == 4 and fields[0].isdigit():
            index, name, mib, slot = fields
            size = int(mib) * 2**20 if mib.isdigit() else 0
            nvidia_cards[index] = (name, size, slot[-12:].lower())
    candidates = []
    used_slots = {slot for _, _, slot in nvidia_cards.values()}
    for source in measured:
        card = source.key.removeprefix("gpu-")
        if source.kind == "nvidia" and source.index in nvidia_cards:
            name, size, slot = nvidia_cards[source.index]
            info = info_by_slot.get(slot, GpuInfo("NVIDIA", name.removeprefix("NVIDIA "), True, 0))
            info = replace(info, discrete=True, vram=size or info.vram)
        else:
            info = inventory.get(card, GpuInfo("", "", source.kind == "nvidia", 0))
            if source.vram and source.path and not info.vram:
                with contextlib.suppress(OSError, ValueError):
                    size = int((root / source.path / "mem_info_vram_total").read_text())
                    info = replace(info, vram=size)
        candidates.append((source, info))
    present = {source.key for source, _ in candidates}
    for card, info in inventory.items():
        key = f"gpu-{card}"
        if key not in present and cards[card] not in used_slots:
            candidates.append((panel.GpuSource(key, "inventory", ""), info))
    if not candidates:
        return []
    best = max(candidates, key=lambda pair: (pair[1].discrete,
                                           pair[1].vram if pair[1].discrete else 0,
                                           pair[0].kind != "inventory"))  # fmt: skip
    return [best]


def disk_capacity(disk: str) -> str:
    """The physical parent drive's advertised capacity, in decimal units."""
    if not disk:
        return ""
    devices = _out(["lsblk", "--bytes", "--inverse", "--list", "--noheadings", "--output",
                    "TYPE,SIZE,KNAME", f"/dev/{disk}"])  # fmt: skip
    sizes = {name: int(size) for kind, size, name in
             (line.split() for line in devices.splitlines() if len(line.split()) == 3)
             if kind == "disk" and size.isdigit()}  # fmt: skip
    if len(sizes) != 1:
        return ""
    size = next(iter(sizes.values()))
    return f"{size / 10**12:.3g} TB" if size >= 10**12 else f"{size / 10**9:.3g} GB"


def gpus(root: Path = Path("/"), nvidia: str = "") -> tuple[Gpu, ...]:
    """A load and a VRAM widget for each GPU that reports them: AMD (and others with
    gpu_busy_percent) from sysfs, NVIDIA from `nvidia-smi` rows `index, name, memory.total`."""
    out: list[Gpu] = []
    for card in sorted((root / "sys/class/drm").glob("card[0-9]*")):
        dev = card / "device"
        if "-" in card.name or not (dev / "gpu_busy_percent").exists():
            continue
        out.append(Gpu(f"gpu:wd-{card.name}", f'device {card.name}\n\tformat "GPU {{usage}}%"'))
        if (dev / "mem_info_vram_total").exists():
            out.append(_vram(card.name))
    for row in nvidia.splitlines():
        index = row.split(",")[0].strip()
        if index.isdigit():
            load = (
                f"nvidia-smi -i {index} --query-gpu=utilization.gpu --format=csv,noheader,nounits"
            )
            out.append(Gpu(f"gpu:wd-nv{index}", f'command "{load}"\n\tformat "GPU {{usage}}%"'))
            out.append(_vram(f"nv{index}"))
    return tuple(out)


def _vram(card: str) -> Gpu:
    command = f"wraithdock-node gpu-usage {card} vram"
    return Gpu(f"gpu:wd-vram-{card}", f'command "{command}"\n\tformat "VRAM {{usage}}%"')


def vram_percent(
    card: str, root: Path = Path("/"), nvidia: Callable[[str], str] | None = None
) -> int:
    """Video memory in use, in percent: sysfs for cardN, `nvidia-smi` for nvN."""
    if card.startswith("nv"):
        query = (nvidia or _nvidia)(card[2:])
        used, total = (float(v) for v in query.split(",")[:2])
    else:
        dev = root / "sys/class/drm" / card / "device"
        used, total = (float((dev / f"mem_info_vram_{k}").read_text()) for k in ("used", "total"))
    return round(used * 100 / total) if total else 0


def _nvidia(index: str) -> str:
    return _out(
        ["nvidia-smi", "-i", index, "--query-gpu=memory.used,memory.total",
         "--format=csv,noheader,nounits"]
    )  # fmt: skip


def widget_block(found: Sequence[Gpu]) -> str:
    body = "".join(f"widget {g.widget} {{\n\t{g.options}\n}}\n" for g in found)
    return f"{MARK}\n{body}{END}\n"


def taskbar(conf: Path, found: Sequence[Gpu], card: tuple[int, int] | None = None) -> None:
    """Adds the hardware widgets to the window mode's right section and their blocks at the end,
    and the status widget (a card of `card` cells, top right) to the desktop; widgets of cards
    no longer present go, everything else the user set stays, a status widget they placed too."""
    text = conf.read_text(encoding="utf-8")
    text = re.sub(rf"\n?{re.escape(MARK)}\n.*?{re.escape(END)}\n", "\n", text, flags=re.S)
    text = re.sub(
        rf"[ \t]*{re.escape(DESK_MARK)}\n.*?{re.escape(DESK_END)}\n", "", text, flags=re.S
    )
    lines = text.splitlines(keepends=True)
    inside = False
    for i, line in enumerate(lines):
        if re.match(r"\s*layout\s+window\s*\{", line):
            inside = True
        elif inside and line.strip() == "}":
            break
        elif inside and line.strip().startswith("right "):
            indent = line[: len(line) - len(line.lstrip())]
            words = [w for w in line.split()[1:] if not w.startswith("gpu:wd-")]
            present = [b for b in BASE if b in words]
            missing = [b for b in BASE if b not in words]
            at = max((words.index(b) for b in present), default=-1) + 1
            words = missing + words[:at] + [g.widget for g in found] + words[at:]
            lines[i] = f"{indent}right {' '.join(words)}\n"
            break
    text = "".join(lines).rstrip("\n") + "\n"
    own = re.search(r"^[ \t]*desktop_widgets\s*\{[^\n]*\n", text, re.M)
    entry = ""
    if card and f"code:{panel.WIDGET}" not in text:  # one the user placed is theirs to keep
        cols, rows = card
        entry = (f"\t{DESK_MARK}\n\tcode:{panel.WIDGET} {{ column -{cols}; row 0; "
                 f"size {cols}x{rows}; background no }}\n\t{DESK_END}\n")  # fmt: skip
    if entry and own:
        text = text[: own.end()] + entry + text[own.end() :]
    block = widget_block(found) if found or (entry and not own) else ""
    if entry and not own:
        block = block.replace(f"{END}\n", f"desktop_widgets {{\n{entry}}}\n{END}\n")
    if block:
        text += "\n" + block
    if text != conf.read_text(encoding="utf-8"):
        tmp = conf.with_suffix(".wraithdock")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(conf)  # the taskbar reloads a saved config by itself


def place_card(conf: Path, size: tuple[int, int], options: str = "") -> bool:
    """A status card of `size` cells at the top right of the desktop, with the widget's options
    (`mode compact; source all`), unless the user placed one; True when it was added."""
    text = conf.read_text(encoding="utf-8")
    if f"code:{panel.WIDGET}" in text:
        return False
    cols, rows = size
    extra = f"; {options}" if options else ""
    entry = (f"\t{DESK_MARK}\n\tcode:{panel.WIDGET} {{ column -{cols}; row 0; "
             f"size {cols}x{rows}; background no{extra} }}\n\t{DESK_END}\n")  # fmt: skip
    own = re.search(r"^[ \t]*desktop_widgets\s*\{[^\n]*\n", text, re.M)
    if own:
        text = text[: own.end()] + entry + text[own.end() :]
    else:
        text = text.rstrip("\n") + f"\n\ndesktop_widgets {{\n{entry}}}\n"
    tmp = conf.with_suffix(".wraithdock")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(conf)  # the taskbar reloads a saved config by itself
    return True


def _out(argv: Sequence[str]) -> str:
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _probe() -> Net:
    return connectivity(
        _out(["ip", "-json", "route", "show", "default"]), _out(["ip", "-json", "address"])
    )


def _wifi() -> tuple[str, ...]:
    rows = _out(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"]).splitlines()
    return tuple(r.rsplit(":", 1)[0] for r in rows if r.endswith(":802-11-wireless"))


def install_widget(home: Path) -> Path:
    """The widget's source in tileWin's widgets folder; the taskbar compiles it when it changes."""
    path = home / ".config/tileWin/widgets" / f"{panel.WIDGET}.c"
    source = panel.widget_source()
    if not path.exists() or path.read_text(encoding="utf-8") != source:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")  # not .c: the taskbar compiles every .c it sees saved
        tmp.write_text(source, encoding="utf-8")
        tmp.replace(path)
    return path


def seed_power(home: Path, packaged: Path = TILEWIN_DEFAULTS) -> None:
    """Keep the hardware lid event in tileWin so it can turn off the appropriate display."""
    config = home / ".config/tileWin"
    config.mkdir(parents=True, exist_ok=True)
    for name in ("tilemode.conf", "windowmode.conf", "common.conf"):
        path = config / name
        if not path.exists():
            shutil.copyfile(packaged / name, path)
    common = config / "common.conf"
    text = common.read_text(encoding="utf-8")
    missing = [
        f"lid_action {mode} screen_off\n"
        for mode in ("closed", "docked")
        if not re.search(rf"^[ \t]*lid_action[ \t]+{mode}\b", text, re.M)
    ]
    if missing:
        common.write_text(text.rstrip("\n") + "\n\n" + "".join(missing), encoding="utf-8")


def status_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime) / "wraithdock" / "status"


class Feeder:
    """Samples this machine for the status widget: a sample a second, the network every five,
    fastfetch every few minutes, the history saved every minute (`keep`: only the one feeder that
    owns it saves it). `node`: the head speaks of a node and its stick, else of this computer."""

    def __init__(self, home: Path, node: bool = True, keep: bool = True) -> None:
        smi = ["nvidia-smi", "--query-gpu=index,name,memory.total,pci.bus_id",
               "--format=csv,noheader"]  # fmt: skip
        self.nvidia = _out(smi) if shutil.which("nvidia-smi") else ""
        sources = panel.find_gpus(Path("/"), self.nvidia)
        installed, models = hardware_details(
            _out(["fastfetch", "--format", "json", "-s", "GPU:PhysicalMemory"])
        )
        boot_memory = {}
        if any(info.discrete and not (info.vram and info.memory_type) for info in models.values()):
            boot_memory = nouveau_memory(_out(["journalctl", "-k", "-b", "-o", "cat", "--no-pager",
                                               "--grep", "nouveau .*: fb:"]))  # fmt: skip
        chosen = widget_gpu(sources, models, self.nvidia, boot_memory=boot_memory)
        self.sampler = panel.Sampler(
            gpus=[source for source, _ in chosen], nvidia=_nvidia_all, wifi_rate=_link_bitrate,
            installed_ram=installed,
        )  # fmt: skip
        self.sampler.row("disk").inline = (disk_capacity(self.sampler.disk),)
        for source, info in chosen:
            row = self.sampler.row(source.key)
            row.subtitle = f"{info.vendor} {info.model}".strip()
            row.inline = info.labels()
        self.node, self.keep = node, keep
        self.hostname = socket.gethostname()
        self.lines = summary(_out(["fastfetch", "--pipe", "--logo", "none"]))
        self.stamp = time.monotonic()
        cpu = value(self.lines, "CPU").split(" @ ", 1)[0]
        self.sampler.row("cpu").subtitle = re.sub(
            r"^\d+(?:st|nd|rd|th) Gen |\s+\(\d+(?:\+\d+)*\)$", "", cpu
        )
        self.history = Path(str(HISTORY).replace("~", str(home), 1))
        self.sampler.restore(self.history)
        self.head = self._head()
        self.ticks = 0

    def _head(self) -> panel.Header:
        return header(self.hostname, _probe(), self.lines, _wifi() if self.node else (), self.node)

    def step(self) -> str:
        """One second: the status file's text."""
        self.ticks += 1
        self.sampler.tick()
        text = panel.snapshot(self.head, self.sampler.rows)
        if self.ticks % 5 == 0:
            if time.monotonic() - self.stamp > FULL_EVERY:
                self.lines = summary(_out(["fastfetch", "--pipe", "--logo", "none"]))
                self.stamp = time.monotonic()
            self.head = self._head()
        if self.keep and self.ticks % 60 == 0:
            self.sampler.save(self.history)
        return text

    def close(self) -> None:
        if self.keep:
            self.sampler.save(self.history)


def run(
    once: bool = False,
    home: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Sets the taskbar and the status widget up, then feeds the widget for the life of the
    session."""
    home = home or Path.home()
    conf = home / ".config/tileWin/taskbar.conf"
    if not conf.exists() and DEFAULT_TASKBAR.exists():
        conf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEFAULT_TASKBAR, conf)
    install_widget(home)
    feeder = Feeder(home)
    if conf.exists():
        taskbar(conf, gpus(nvidia=feeder.nvidia), panel.cells(len(feeder.sampler.rows)))
    if once:
        return 0
    status = status_path()
    # the session's end saves the history
    before = signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        while True:
            panel.publish(status, feeder.step())
            sleep(1)
    finally:
        signal.signal(signal.SIGTERM, before)
        feeder.close()
    return 0  # pragma: no cover - the loop ends by an exception


FRAME_END = "end\n"  # after each status in a stream: no line of the file starts with it
FRESH = 10.0  # seconds: an older status file belongs to a helper that stopped (as the widget says)


def fresh(path: Path, now: float) -> str | None:
    """The status file's text while its helper keeps writing it, else nothing."""
    try:
        if now - path.stat().st_mtime > FRESH:
            return None
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def follow(
    out: BinaryIO,
    path: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    own: Callable[[], Feeder] | None = None,
    ticks: int | None = None,
) -> int:
    """This node's status once a second on `out`, each followed by `FRAME_END`, for a client's
    widget (PRD-06 DESK-20): the session's status file while its helper writes it, else this
    process samples the node itself (a node with nobody logged in on its screen); that feeder
    leaves the history to the session's. One deflate stream, flushed after each status: a status
    is mostly the one before, which the window still holds, so a second costs little."""
    path = path or status_path()
    feeder: Feeder | None = None
    deflate = zlib.compressobj(6)
    try:
        for tick in itertools.count(1):
            text = fresh(path, clock())
            if text is None:
                if feeder is None:
                    feeder = own() if own else Feeder(Path.home(), keep=False)
                text = feeder.step()
            out.write(deflate.compress((text + FRAME_END).encode()))
            out.write(deflate.flush(zlib.Z_SYNC_FLUSH))
            out.flush()
            if ticks is not None and tick >= ticks:
                break
            sleep(1)
    except (BrokenPipeError, KeyboardInterrupt):
        pass  # the client went away
    return 0


def _link_bitrate(interface: str) -> int:
    """Current Wi-Fi transmit bitrate in Mbit/s, from iw or NetworkManager."""
    if speed := panel.wifi_bitrate(_out(["iw", "dev", interface, "link"])):
        return speed
    path = _out(["nmcli", "-g", "GENERAL.DBUS-PATH", "device", "show", interface]).strip()
    if not re.fullmatch(r"/org/freedesktop/NetworkManager/Devices/\d+", path):
        return 0
    rate = _out(["busctl", "--system", "get-property", "org.freedesktop.NetworkManager", path,
                 "org.freedesktop.NetworkManager.Device.Wireless", "Bitrate"]).split()  # fmt: skip
    return round(int(rate[1]) / 1000) if len(rate) == 2 and rate[1].isdigit() else 0


def _nvidia_all() -> str:
    query = "--query-gpu=index,utilization.gpu,memory.used,memory.total,temperature.gpu"
    return _out(["nvidia-smi", query, "--format=csv,noheader,nounits"])
