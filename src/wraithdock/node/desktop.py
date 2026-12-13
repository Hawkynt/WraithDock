"""The node's state on its own screen, for the tileWin session (PRD-03 NODE-17, NODE-18).

`wraithdock-node desktop` starts with the session (XDG autostart). It keeps two things current:

- a wallpaper that says plainly whether the node is online, with fastfetch's summary and how a
  client finds the node, turned into the normal picture as soon as a network is there;
- the taskbar's CPU, memory, disk-space, GPU-load and VRAM widgets for the PC the stick boots on,
  added to the user's own layout without touching the rest of it.

tileWin renders SVG wallpapers itself (librsvg) and takes a new one with `tilewinmsg wallpaper`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

DROP = (
    "Uptime", "Shell", "Terminal", "Locale", "Packages", "Swap", "Display", "Icons", "Cursor",
    "Theme", "WM Theme", "Font", "Terminal Font",
)  # fmt: skip
ANSI = re.compile(r"\x1b\[[0-9;]*m")
MARK = "# >>> wraithdock hardware widgets (rewritten at every login)"
END = "# <<< wraithdock hardware widgets"
BASE = ("cpu", "memory", "storage")
WALLPAPER = Path("~/.local/state/wraithdock/wallpaper.svg")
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


def wallpaper(
    hostname: str, net: Net, lines: Sequence[str], wifi: Sequence[str], width: int = 1920
) -> str:
    """The status wallpaper as SVG: offline it is red and says what to do."""
    height = width * 9 // 16
    if net.online:
        top, bottom, title = "#0b2545", "#13315c", f"{hostname} is online"
        find = [
            "Find this node from a WraithDock client:",
            f"   {hostname}.local",
            *(f"   {a}" for a in net.addresses),
            "In the WraithDock app: Add node, then type one of these.",
        ]
    else:
        top, bottom, title = "#4a0d0d", "#2b0707", "No network connection"
        known = ", ".join(wifi) or "none"
        find = [
            "This node cannot be reached until it has a network.",
            "Plug in a network cable, or click the network icon on the taskbar",
            "and pick a Wi-Fi network.",
            f"Wi-Fi networks this stick knows: {known}",
        ]
    text: list[str] = []
    y = height // 6
    text.append(_line(width // 12, y, title, 64, bold=True))
    y += 90
    for line in find:
        text.append(_line(width // 12, y, line, 30))
        y += 44
    y += 30
    for line in lines:
        text.append(_line(width // 12, y, line, 24, mono=True, opacity=0.85))
        y += 34
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/>'
        f'</linearGradient></defs><rect width="{width}" height="{height}" fill="url(#g)"/>'
        + "".join(text)
        + "</svg>\n"
    )


def _line(
    x: int, y: int, text: str, size: int, bold: bool = False, mono: bool = False, opacity: float = 1
) -> str:
    family = "monospace" if mono else "sans-serif"
    weight = ' font-weight="bold"' if bold else ""
    return (
        f'<text xml:space="preserve" x="{x}" y="{y}" font-family="{family}" '
        f'font-size="{size}"{weight} '
        f'fill="#ffffff" fill-opacity="{opacity}">{escape(text)}</text>'
    )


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


def taskbar(conf: Path, found: Sequence[Gpu]) -> None:
    """Adds the hardware widgets to the window mode's right section and their blocks at the end;
    widgets of cards no longer present go, everything else the user set stays."""
    text = conf.read_text(encoding="utf-8")
    text = re.sub(rf"\n?{re.escape(MARK)}\n.*?{re.escape(END)}\n", "\n", text, flags=re.S)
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
    if found:
        text += "\n" + widget_block(found)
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
    """Sets the taskbar up once, then keeps the wallpaper current while the session runs."""
    home = home or Path.home()
    conf = home / ".config/tileWin/taskbar.conf"
    if not conf.exists() and DEFAULT_TASKBAR.exists():
        conf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEFAULT_TASKBAR, conf)
    if conf.exists():
        nvidia = _out(
            ["nvidia-smi", "--query-gpu=index,name,memory.total", "--format=csv,noheader"]
        ) if shutil.which("nvidia-smi") else ""  # fmt: skip
        taskbar(conf, gpus(nvidia=nvidia))
    path = Path(str(WALLPAPER).replace("~", str(home), 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    last, stamp, lines = None, 0.0, [""]
    hostname = socket.gethostname()
    while True:
        net = _probe()
        if net != last or time.monotonic() - stamp > FULL_EVERY:
            lines = summary(_out(["fastfetch", "--pipe", "--logo", "none"]))
            svg = wallpaper(hostname, net, lines, _wifi())
            if not path.exists() or path.read_text(encoding="utf-8") != svg:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(svg, encoding="utf-8")
                tmp.replace(path)
                if os.environ.get("SWAYSOCK") or shutil.which("tilewinmsg"):
                    _out(["tilewinmsg", "wallpaper", "image", str(path), "fill"])
            last, stamp = net, time.monotonic()
        if once:
            return 0
        sleep(5)
