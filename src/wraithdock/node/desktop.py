"""The node's state on its own screen, for the tileWin session (PRD-03 NODE-17, NODE-18).

`wraithdock-node desktop` starts with the session (XDG autostart). The wallpaper stays the
theme's or the user's. The helper:

- puts CPU, memory, disk-space, GPU-load and VRAM widgets on the taskbar for the PC the stick
  boots on, added to the user's own layout without touching the rest of it;
- installs and places the status widget (a tileWin code widget, `panel`) on the desktop and feeds
  it: online or plainly offline and what to do, how a client finds the node, what the machine
  is, and a Task Manager-like graph per resource with its history. The head follows network
  changes within seconds.
"""

from __future__ import annotations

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
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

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
DEFAULT_TASKBAR = Path("/usr/share/tileWin/config/taskbar.conf")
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


def header(hostname: str, net: Net, lines: Sequence[str], wifi: Sequence[str]) -> panel.Header:
    """The panel's head: the state in words, what to do or how to find the node, what it is."""
    facts = " · ".join(v for k in ("OS", "Kernel", "Host") if (v := value(lines, k)))
    if net.online:
        v4 = [a for a in net.addresses if ":" not in a] or list(net.addresses[:1])
        find = "Find it: " + " · ".join((f"{hostname}.local", *v4))
        return panel.Header(True, f"{hostname} is online", (find, facts))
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
    )


def value(lines: Sequence[str], key: str) -> str:
    """The value of fastfetch's first `key: value` line with that key, without (R) and (TM)."""
    for line in lines:
        name, _, rest = line.partition(":")
        if name.strip() == key:
            return " ".join(NOISE.sub("", rest).split())
    return ""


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


def status_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime) / "wraithdock" / "status"


def run(
    once: bool = False,
    home: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Sets the taskbar and the status widget up, then feeds the widget for the life of the
    session: a sample a second, the network every five, the history saved every minute."""
    home = home or Path.home()
    conf = home / ".config/tileWin/taskbar.conf"
    if not conf.exists() and DEFAULT_TASKBAR.exists():
        conf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEFAULT_TASKBAR, conf)
    smi = ["nvidia-smi", "--query-gpu=index,name,memory.total", "--format=csv,noheader"]
    nvidia = _out(smi) if shutil.which("nvidia-smi") else ""
    sources = panel.find_gpus(Path("/"), nvidia)
    sampler = panel.Sampler(gpus=sources, nvidia=_nvidia_all, iw=_iw_link)
    install_widget(home)
    if conf.exists():
        taskbar(conf, gpus(nvidia=nvidia), panel.cells(len(sampler.rows)))
    if once:
        return 0
    hostname = socket.gethostname()
    lines = summary(_out(["fastfetch", "--pipe", "--logo", "none"]))
    sampler.row("cpu").subtitle = value(lines, "CPU")
    names = [v for line in lines if (v := value([line], "GPU"))]
    for source, name in zip(sources, names, strict=False):
        sampler.row(source.key).subtitle = name
    history = Path(str(HISTORY).replace("~", str(home), 1))
    sampler.restore(history)
    status, stamp = status_path(), time.monotonic()
    head = header(hostname, _probe(), lines, _wifi())
    # the session's end saves the history
    before = signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        for tick in itertools.count(1):
            sampler.tick()
            panel.publish(status, panel.snapshot(head, sampler.rows))
            if tick % 5 == 0:
                if time.monotonic() - stamp > FULL_EVERY:
                    lines, stamp = (
                        summary(_out(["fastfetch", "--pipe", "--logo", "none"])),
                        time.monotonic(),
                    )
                head = header(hostname, _probe(), lines, _wifi())
            if tick % 60 == 0:
                sampler.save(history)
            sleep(1)
    finally:
        signal.signal(signal.SIGTERM, before)
        sampler.save(history)
    return 0  # pragma: no cover - the loop ends by an exception


def _iw_link(interface: str) -> str:
    """`iw dev <if> link` for the Wi-Fi bitrate; nothing without iw."""
    return _out(["iw", "dev", interface, "link"]) if shutil.which("iw") else ""


def _nvidia_all() -> str:
    query = "--query-gpu=index,utilization.gpu,memory.used,memory.total,temperature.gpu"
    return _out(["nvidia-smi", query, "--format=csv,noheader,nounits"])
