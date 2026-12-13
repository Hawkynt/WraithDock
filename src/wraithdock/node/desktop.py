"""The node's state on its own screen, for the tileWin session (PRD-03 NODE-17, NODE-18).

`wraithdock-node desktop` starts with the session (XDG autostart). The wallpaper stays the
theme's or the user's; the helper keeps two things current:

- cards on the desktop that say plainly whether the node is online (and what to do when it is
  not), how a client finds it, and fastfetch's summary. Each card is a tileWin `custom:` widget
  that reads one line of JSON from a file this helper rewrites when the network changes;
- CPU, memory, disk-space, GPU-load and VRAM meters on the taskbar and on the desktop, for the PC
  the stick boots on, added to the user's own layout without touching the rest of it.
"""

from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

# Lines whose values keep changing (the meters show them) or that "Find it" already says.
DROP = (
    "Uptime",
    "Shell",
    "Terminal",
    "Locale",
    "Packages",
    "Swap",
    "Display",
    "Icons",
    "Cursor",
    "Theme",
    "WM Theme",
    "Font",
    "Terminal Font",
    "Memory",
    "Disk",
    "Local IP",
    "Battery",
    "Power Adapter", "WM", "DE", "Window Manager",
)  # fmt: skip
ANSI = re.compile(r"\x1b\[[0-9;]*m")
MARK = "# >>> wraithdock hardware widgets (rewritten at every login)"
END = "# <<< wraithdock hardware widgets"
BASE = ("cpu", "memory", "storage")
CARDS = Path("~/.local/state/wraithdock/desktop")  # `~` is the shell's: tileWin runs exec there
CARDS_MARK = "# >>> wraithdock desktop cards"
CARDS_END = "# <<< wraithdock desktop cards"
CARD_SIZE = 8  # columns: fastfetch's CPU line fits
NOISE = re.compile(r"\((?:R|TM|C)\)|®|™")
DEFAULT_TASKBAR = Path("/usr/share/tileWin/config/taskbar.conf")
FULL_EVERY = 300.0  # seconds: fastfetch's memory and disk lines move slowly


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


def cards(
    hostname: str, net: Net, lines: Sequence[str], wifi: Sequence[str]
) -> list[tuple[str, dict[str, str]]]:
    """The desktop cards, top to bottom: the state, how to find the node, fastfetch's lines."""
    if net.online:
        status = {
            "text": f"● {hostname} is online",
            "tooltip": "In the WraithDock app: Add node, then type its name or an address.",
        }
        v4 = [a for a in net.addresses if ":" not in a] or list(net.addresses[:1])
        find = {
            "text": "Find it: " + " · ".join((f"{hostname}.local", *v4)),
            "tooltip": "Addresses: " + ", ".join(net.addresses or ("none",)),
        }
    else:
        status = {
            "text": "⚠ No network: plug in a cable, or pick a Wi-Fi network on the taskbar",
            "tooltip": "No WraithDock client can reach this node until it has a network.",
        }
        known = ", ".join(wifi)
        find = {
            "text": f"Wi-Fi networks this stick knows: {known}"
            if known
            else "This stick knows no Wi-Fi network yet"
        }
    info = [(f"info-{i}", {"text": _tidy(line)}) for i, line in enumerate(lines, 1)]
    return [("status", status), ("find", find), *info]


def _tidy(line: str) -> str:
    return " ".join(NOISE.sub("", line).split())


def write_cards(folder: Path, found: Sequence[tuple[str, dict[str, str]]]) -> None:
    """One line of JSON per card, replaced whole: tileWin may read it at any moment."""
    folder.mkdir(parents=True, exist_ok=True)
    for key, card in found:
        line = json.dumps(card, ensure_ascii=False) + "\n"
        path = folder / key
        if not path.exists() or path.read_text(encoding="utf-8") != line:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(line, encoding="utf-8")
            tmp.replace(path)
    keys = {key for key, _ in found}
    for old in folder.iterdir():
        if old.name not in keys:
            old.unlink()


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


def widget_block(found: Sequence[Gpu], keys: Sequence[str] = ()) -> str:
    body = "".join(f"widget {g.widget} {{\n\t{g.options}\n}}\n" for g in found)
    body += "".join(
        f'widget custom:wd-{k} {{\n\texec "cat {CARDS}/{k}"\n\tinterval 5\n}}\n' for k in keys
    )
    return f"{MARK}\n{body}{END}\n"


def placements(keys: Sequence[str], found: Sequence[Gpu], placed: set[str]) -> list[str]:
    """The cards stacked at the right edge, the meters in 2x2 tiles below them, four a row.
    A slot keeps its place when the user put that widget somewhere already."""
    out = [
        f"custom:wd-{k} {{ column -{CARD_SIZE}; row {row}; size {CARD_SIZE}x1 }}"
        for row, k in enumerate(keys)
    ]
    meters = [*BASE, *(g.widget for g in found)]
    for i, name in enumerate(meters):
        column, row = -CARD_SIZE + 2 * (i % 4), len(keys) + 2 * (i // 4)
        if name not in placed:
            out.append(f"{name} {{ style chart; column {column}; row {row}; size 2x2 }}")
    return out


def taskbar(conf: Path, found: Sequence[Gpu], keys: Sequence[str] = ()) -> None:
    """Adds the hardware widgets to the window mode's right section, the cards and meters to the
    desktop, and their blocks at the end; widgets of cards no longer present go, everything
    else the user set stays."""
    text = conf.read_text(encoding="utf-8")
    text = re.sub(rf"\n?{re.escape(MARK)}\n.*?{re.escape(END)}\n", "\n", text, flags=re.S)
    text = re.sub(
        rf"[ \t]*{re.escape(CARDS_MARK)}\n.*?{re.escape(CARDS_END)}\n", "", text, flags=re.S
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
    own = re.search(r"^[ \t]*desktop_widgets\s*\{[^\n]*\n(.*?)^[ \t]*\}", text, re.S | re.M)
    placed = set(re.findall(r"^[ \t]*(\S+)\s*\{", own.group(1), re.M)) if own else set()
    entries = placements(keys, found, placed) if keys or found else []
    region = "".join(f"\t{e}\n" for e in entries)
    if own and entries:
        text = (
            text[: own.start(1)] + f"\t{CARDS_MARK}\n{region}\t{CARDS_END}\n" + text[own.start(1) :]
        )
    block = widget_block(found, keys) if found or keys else ""
    if block and entries and not own:
        block = block.replace(
            f"{END}\n", f"desktop_widgets {{\n\t{CARDS_MARK}\n{region}\t{CARDS_END}\n}}\n{END}\n"
        )
    if block:
        text += "\n" + block
    if text != conf.read_text(encoding="utf-8"):
        tmp = conf.with_suffix(".wraithdock")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(conf)  # the taskbar reloads a saved config by itself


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


def run(
    once: bool = False,
    home: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Sets the taskbar and the desktop up once, then keeps the cards current."""
    home = home or Path.home()
    conf = home / ".config/tileWin/taskbar.conf"
    if not conf.exists() and DEFAULT_TASKBAR.exists():
        conf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEFAULT_TASKBAR, conf)
    folder = Path(str(CARDS).replace("~", str(home), 1))
    hostname = socket.gethostname()
    lines = summary(_out(["fastfetch", "--pipe", "--logo", "none"]))
    net = _probe()
    write_cards(folder, cards(hostname, net, lines, _wifi()))  # before tileWin first reads them
    if conf.exists():
        nvidia = _out(
            ["nvidia-smi", "--query-gpu=index,name,memory.total", "--format=csv,noheader"]
        ) if shutil.which("nvidia-smi") else ""  # fmt: skip
        keys = [k for k, _ in cards(hostname, net, lines, ())]
        taskbar(conf, gpus(nvidia=nvidia), keys)
    last, stamp = net, time.monotonic()
    while not once:
        sleep(5)
        net = _probe()
        if net != last or time.monotonic() - stamp > FULL_EVERY:
            lines = summary(_out(["fastfetch", "--pipe", "--logo", "none"]))[: len(lines)]
            write_cards(folder, cards(hostname, net, lines, _wifi()))
            last, stamp = net, time.monotonic()
    return 0
