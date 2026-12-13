"""The node's status panel on the tileWin desktop (PRD-03 NODE-17, NODE-18).

One glance answers: is the node online, how does a client find it, and what is the machine doing
now and over the last day. A row per resource (CPU, memory, the system disk, the network, each
GPU and its video memory) shows the current value and a graph in three time scales side by side,
the way history gets less detailed the older it is: the last two minutes second by second, the
last hour minute by minute, the last day per quarter hour (average, with the peak drawn over it).
The hour and the day survive a restart of the session (~/.local/state/wraithdock/history.json).

This module reads the counters and keeps the history; `draw` paints with cairo alone, and
`show` puts the picture on the desktop's bottom layer (gtk-layer-shell), under every window.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = 1
TIERS = ((1, 120), (60, 60), (900, 96))  # (seconds per point, points): 2 min, 1 h, 24 h
PERCENT = "percent"
RATE = "rate"  # bytes a second, scaled to the largest value in view


@dataclass
class Series:
    """One resource's history: each tier holds (average, peak) points, newest last."""

    tiers: list[deque[tuple[float, float]]] = field(
        default_factory=lambda: [deque(maxlen=n) for _, n in TIERS]
    )
    _acc: list[list[float]] = field(default_factory=lambda: [[] for _ in TIERS])

    def add(self, value: float) -> None:
        self._push(0, value, value)

    def _push(self, tier: int, average: float, peak: float) -> None:
        self.tiers[tier].append((average, peak))
        if tier + 1 == len(TIERS):
            return
        acc = self._acc[tier + 1]
        acc.extend((average, peak))
        if len(acc) // 2 == TIERS[tier + 1][0] // TIERS[tier][0]:
            averages, peaks = acc[0::2], acc[1::2]
            acc.clear()
            self._push(tier + 1, sum(averages) / len(averages), max(peaks))

    @property
    def now(self) -> float:
        return self.tiers[0][-1][0] if self.tiers[0] else 0.0

    def dump(self) -> list[list[list[float]]]:
        return [[list(p) for p in tier] for tier in self.tiers[1:]]

    def load(self, data: Sequence[Sequence[Sequence[float]]]) -> None:
        for tier, points in zip(self.tiers[1:], data, strict=False):
            tier.extend((float(a), float(p)) for a, p in points)


@dataclass
class Row:
    key: str
    title: str
    kind: str  # PERCENT or RATE
    color: tuple[float, float, float]
    subtitle: str = ""
    detail: str = ""  # the current value in words, under the big number
    series: Series = field(default_factory=Series)


# Task Manager's colours: CPU blue, memory purple, disk green, network brown, GPU teal.
COLORS = {
    "cpu": (0.07, 0.49, 0.73),
    "memory": (0.55, 0.07, 0.68),
    "disk": (0.30, 0.65, 0.05),
    "net": (0.65, 0.31, 0.0),
    "gpu": (0.0, 0.55, 0.55),
    "vram": (0.0, 0.45, 0.65),
}


# -- counters ------------------------------------------------------------------------------------


def cpu_times(stat: str) -> tuple[int, int]:
    """(busy, total) jiffies from /proc/stat's first line; idle and iowait are not busy."""
    values = [int(v) for v in stat.splitlines()[0].split()[1:9]]
    return sum(values) - values[3] - values[4], sum(values)


def memory(meminfo: str) -> tuple[float, float]:
    """(used, total) bytes: what is not available is used, as Task Manager counts it."""
    kb = {}
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        kb[name] = int(rest.split()[0]) if rest.split() else 0
    total = kb.get("MemTotal", 0) * 1024
    return total - kb.get("MemAvailable", 0) * 1024, total


def disk_ticks(diskstats: str, name: str) -> int:
    """Milliseconds the device spent doing I/O (the 10th statistic of /proc/diskstats)."""
    for line in diskstats.splitlines():
        parts = line.split()
        if len(parts) > 12 and parts[2] == name:
            return int(parts[12])
    return 0


VIRTUAL = ("lo", "docker", "veth", "br-", "virbr", "tun", "tap")


def net_bytes(netdev: str) -> tuple[int, int]:
    """(received, sent) bytes of the physical interfaces."""
    rx = tx = 0
    for line in netdev.splitlines()[2:]:
        name, _, rest = line.partition(":")
        if name.strip().startswith(VIRTUAL):
            continue
        values = rest.split()
        rx, tx = rx + int(values[0]), tx + int(values[8])
    return rx, tx


@dataclass(frozen=True)
class GpuSource:
    key: str  # gpu-card1, gpu-nv0
    kind: str  # amd (gpu_busy_percent), intel (rc6 residency), nvidia
    path: str  # the counters' directory, relative to the root; empty for nvidia
    index: str = ""
    vram: bool = False


def find_gpus(root: Path, nvidia: str) -> list[GpuSource]:
    out = []
    for card in sorted((root / "sys/class/drm").glob("card[0-9]*")):
        dev = card / "device"
        if "-" in card.name:
            continue
        if (dev / "gpu_busy_percent").exists():
            vram = (dev / "mem_info_vram_total").exists()
            out.append(GpuSource(f"gpu-{card.name}", "amd", str(dev.relative_to(root)), vram=vram))
        elif (card / "gt/gt0/rc6_residency_ms").exists():
            gt = card / "gt/gt0"
            out.append(GpuSource(f"gpu-{card.name}", "intel", str(gt.relative_to(root))))
    for row in nvidia.splitlines():
        index = row.split(",")[0].strip()
        if index.isdigit():
            out.append(GpuSource(f"gpu-nv{index}", "nvidia", "", index, vram=True))
    return out


def human_rate(value: float) -> str:
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1000 or unit == "GB/s":
            return f"{value:.0f} {unit}" if unit == "B/s" else f"{value:.1f} {unit}"
        value /= 1000
    return ""  # pragma: no cover - the loop returns


def gib(value: float) -> str:
    return f"{value / 2**30:.1f} GiB"


class Sampler:
    """Reads every counter once a second and turns the differences into the rows' values."""

    def __init__(
        self,
        root: Path = Path("/"),
        gpus: Sequence[GpuSource] = (),
        nvidia: Callable[[], str] | None = None,
        disk: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.root, self.gpus, self.nvidia, self.clock = root, list(gpus), nvidia, clock
        self.disk = disk or root_disk(root)
        self.rows = [
            Row("cpu", "CPU", PERCENT, COLORS["cpu"]),
            Row("memory", "Memory", PERCENT, COLORS["memory"]),
            Row("disk", f"Disk {self.disk}".strip(), PERCENT, COLORS["disk"]),
            Row("net", "Network", RATE, COLORS["net"]),
        ]
        for i, gpu in enumerate(self.gpus):
            name = f"GPU {i}" if len(self.gpus) > 1 else "GPU"
            self.rows.append(Row(gpu.key, name, PERCENT, COLORS["gpu"]))
            if gpu.vram:
                self.rows.append(Row(f"{gpu.key}-vram", f"{name} memory", PERCENT, COLORS["vram"]))
        self._last: dict[str, Any] = {}

    def row(self, key: str) -> Row:
        return next(r for r in self.rows if r.key == key)

    def _read(self, path: str) -> str:
        try:
            return (self.root / path).read_text()
        except OSError:
            return ""

    def tick(self) -> None:
        now = self.clock()
        previous, current = self._last, self._counters(now)
        self._last = current
        if not previous:
            return  # rates need two readings
        seconds = max(now - previous["t"], 1e-3)
        busy = current["cpu"][0] - previous["cpu"][0]
        total = current["cpu"][1] - previous["cpu"][1]
        self.row("cpu").series.add(100 * busy / total if total else 0.0)
        used, size = current["mem"]
        mem = self.row("memory")
        mem.series.add(100 * used / size if size else 0.0)
        mem.detail = f"{gib(used)} of {gib(size)}"
        active = (current["io"] - previous["io"]) / (seconds * 10)
        disk = self.row("disk")
        disk.series.add(min(100.0, max(0.0, active)))
        disk.detail = current["space"]
        rx = (current["net"][0] - previous["net"][0]) / seconds
        tx = (current["net"][1] - previous["net"][1]) / seconds
        net = self.row("net")
        net.series.add(max(0.0, rx + tx))
        net.detail = f"in {human_rate(max(0.0, rx))} · out {human_rate(max(0.0, tx))}"
        smi = self._smi()
        for gpu in self.gpus:
            self._gpu(gpu, previous, current, seconds, smi)

    def _gpu(
        self,
        gpu: GpuSource,
        previous: dict[str, Any],
        current: dict[str, Any],
        seconds: float,
        smi: dict[str, list[float]],
    ) -> None:
        load, vram = 0.0, None
        if gpu.kind == "amd":
            load = float(self._read(f"{gpu.path}/gpu_busy_percent") or 0)
            used = float(self._read(f"{gpu.path}/mem_info_vram_used") or 0)
            size = float(self._read(f"{gpu.path}/mem_info_vram_total") or 0)
            vram = (used, size)
        elif gpu.kind == "intel":
            idle = current.get(gpu.key, 0) - previous.get(gpu.key, 0)
            load = 100 - idle / (seconds * 10)
        elif gpu.index in smi:
            load, used, size = smi[gpu.index]
            vram = (used * 2**20, size * 2**20)
        self.row(gpu.key).series.add(min(100.0, max(0.0, load)))
        if gpu.vram and vram:
            row = self.row(f"{gpu.key}-vram")
            row.series.add(100 * vram[0] / vram[1] if vram[1] else 0.0)
            row.detail = f"{gib(vram[0])} of {gib(vram[1])}"

    def _smi(self) -> dict[str, list[float]]:
        if not self.nvidia or not any(g.kind == "nvidia" for g in self.gpus):
            return {}
        out = {}
        for line in self.nvidia().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 4 and parts[0].isdigit():
                out[parts[0]] = [float(p) for p in parts[1:]]
        return out

    def _counters(self, now: float) -> dict[str, Any]:
        out: dict[str, Any] = {
            "t": now,
            "cpu": cpu_times(self._read("proc/stat") or "cpu 0 0 0 0 0 0 0 0"),
            "mem": memory(self._read("proc/meminfo")),
            "io": disk_ticks(self._read("proc/diskstats"), self.disk),
            "net": net_bytes(self._read("proc/net/dev")),
            "space": space(self.root),
        }
        for gpu in self.gpus:
            if gpu.kind == "intel":
                text = self._read(f"{gpu.path}/rc6_residency_ms")
                out[gpu.key] = int(text) if text.strip().isdigit() else 0
        return out

    def save(self, path: Path) -> None:
        data = {"v": SCHEMA, "saved": time.time(),
                "series": {r.key: r.series.dump() for r in self.rows}}  # fmt: skip
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)

    def restore(self, path: Path, now: float | None = None) -> None:
        """The hour and the day from the last session; nothing if it is older than a day."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data.get("v") != SCHEMA or (now or time.time()) - float(data.get("saved", 0)) > 86400:
            return
        for row in self.rows:
            if row.key in data.get("series", {}):
                row.series.load(data["series"][row.key])


def root_disk(root: Path, resolve: Callable[[str], str] = os.path.realpath) -> str:
    """The block device under / (dm-0 for the stick's LUKS volume), from the mount table: btrfs
    reports an anonymous device number that no /sys/dev/block entry names."""
    try:
        mounts = (root / "proc/self/mounts").read_text()
    except OSError:
        return ""
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) > 1 and parts[1] == "/" and parts[0].startswith("/dev/"):
            return Path(resolve(parts[0])).name
    return ""


def space(root: Path) -> str:
    try:
        usage = shutil.disk_usage(root)
    except OSError:
        return ""
    return f"{usage.used / 2**30:.0f} of {usage.total / 2**30:.0f} GiB used"


# -- the picture ---------------------------------------------------------------------------------

WIDTH = 500
LINE = 22  # the header's small lines
ROW = 84
MARGIN = 14
SHARES = (0.28, 0.28, 0.44)  # the day, the hour, the minutes
LABELS = ("24 h", "1 h", "2 min")


@dataclass(frozen=True)
class Header:
    online: bool
    title: str
    lines: tuple[str, ...]  # under the title: what to do or how to find it, what the node is


def header_height(header: Header) -> int:
    return 70 + LINE * len(header.lines)


def height(header: Header, rows: int) -> int:
    return header_height(header) + rows * ROW + MARGIN


def scale(row: Row, tier: Iterable[tuple[float, float]]) -> float:
    """100 for percentages; for rates the largest value of that time scale, at least 1 KB/s,
    so the morning's download does not flatten the last two minutes."""
    if row.kind == PERCENT:
        return 100.0
    return max((p for _, p in tier), default=0.0) * 1.1 or 1000.0


def big(row: Row) -> str:
    return f"{row.series.now:.0f}%" if row.kind == PERCENT else human_rate(row.series.now)


def draw(cr: Any, header: Header, rows: Iterable[Row]) -> None:  # pragma: no cover - cairo
    """The whole panel, painted on a cairo context of WIDTH x height(len(rows))."""
    import math

    rows = list(rows)
    h, top = height(header, len(rows)), header_height(header)
    cr.save()
    _rounded(cr, 0, 0, WIDTH, h, 12)
    cr.set_source_rgba(0.06, 0.07, 0.09, 0.82)
    cr.fill()
    # header: a coloured state, how to find the node, what it is
    _rounded(cr, 8, 8, WIDTH - 16, top - 16, 9)
    if header.online:
        cr.set_source_rgba(0.10, 0.36, 0.18, 0.95)
    else:
        cr.set_source_rgba(0.62, 0.12, 0.10, 0.95)
    cr.fill()
    cr.set_source_rgb(1, 1, 1)
    cr.arc(30, 34, 7, 0, 2 * math.pi)
    cr.fill()
    _text(cr, 46, 41, header.title, 19, bold=True)
    for i, line in enumerate(header.lines):
        last = i == len(header.lines) - 1  # what the node is: quieter
        _text(cr, 22, 68 + LINE * i, line, 12 if last else 13.5, alpha=0.75 if last else 1.0,
              fit=WIDTH - 44)  # fmt: skip
    for i, row in enumerate(rows):
        _row(cr, top + i * ROW, row)
    cr.restore()


def _row(cr: Any, top: float, row: Row) -> None:  # pragma: no cover - cairo
    left, label_w = MARGIN, 128
    r, g, b = row.color
    _text(cr, left, top + 20, row.title, 14, bold=True)
    cr.set_source_rgb(r, g, b)
    _text(cr, left, top + 46, big(row), 22, bold=True, color=(r * 0.6 + 0.4, g * 0.6 + 0.4,
                                                             b * 0.6 + 0.4))  # fmt: skip
    _text(cr, left, top + 66, row.detail or row.subtitle, 10.5, alpha=0.7, fit=label_w - 6)
    x0, y0 = left + label_w, top + 8
    w, h = WIDTH - MARGIN - x0, ROW - 18
    cr.set_source_rgba(1, 1, 1, 0.04)
    cr.rectangle(x0, y0, w, h)
    cr.fill()
    x = float(x0)
    oldest_first = zip(reversed(row.series.tiers), SHARES, LABELS, reversed(TIERS), strict=True)
    for tier, share, label, (every, slots) in oldest_first:
        seg = w * share
        _grid(cr, x, y0, seg, h)
        points = list(tier)
        top_value = max(scale(row, points), 1e-9)
        step = seg / max(1, slots - 1)
        start = x + seg - step * (len(points) - 1)
        for which, alpha in ((0, 1.0), (1, 0.45)):  # the average, then the peak above it
            if which == 1 and (every == 1 or len(points) < 2):
                continue  # single seconds have no peak of their own
            cr.new_path()
            for j, point in enumerate(points):
                px = start + j * step
                py = y0 + h - h * min(1.0, point[which] / top_value)
                (cr.move_to if j == 0 else cr.line_to)(px, py)
            if which == 0 and points:
                cr.set_source_rgba(r, g, b, 0.95)
                cr.set_line_width(1.4)
                path = cr.copy_path()
                cr.stroke()
                cr.append_path(path)
                cr.line_to(start + step * (len(points) - 1), y0 + h)
                cr.line_to(start, y0 + h)
                cr.close_path()
                cr.set_source_rgba(r, g, b, 0.28)
                cr.fill()
            elif points:
                cr.set_source_rgba(r, g, b, alpha)
                cr.set_line_width(0.8)
                cr.stroke()
        _text(cr, x + 3, y0 + h - 3, label, 9, alpha=0.45)
        x += seg
        if share != SHARES[-1]:
            cr.set_source_rgba(1, 1, 1, 0.25)
            cr.set_line_width(1)
            cr.move_to(x + 0.5, y0)
            cr.line_to(x + 0.5, y0 + h)
            cr.stroke()
    cr.set_source_rgba(r, g, b, 0.9)
    cr.set_line_width(1)
    cr.rectangle(x0 + 0.5, y0 + 0.5, w - 1, h - 1)
    cr.stroke()


def _grid(cr: Any, x: float, y: float, w: float, h: float) -> None:  # pragma: no cover - cairo
    cr.set_source_rgba(1, 1, 1, 0.07)
    cr.set_line_width(1)
    for i in range(1, 4):
        cr.move_to(x, y + h * i / 4 + 0.5)
        cr.line_to(x + w, y + h * i / 4 + 0.5)
    cr.stroke()


def _rounded(cr: Any, x: float, y: float, w: float, h: float, r: float) -> None:  # pragma: no cover
    import math

    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _text(
    cr: Any,
    x: float,
    y: float,
    text: str,
    size: float,
    bold: bool = False,
    alpha: float = 1.0,
    fit: float = 0,
    color: tuple[float, float, float] = (1, 1, 1),
) -> None:  # pragma: no cover - cairo
    import cairo

    weight = cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL
    cr.select_font_face("sans-serif", cairo.FONT_SLANT_NORMAL, weight)
    cr.set_font_size(size)
    if fit:
        while len(text) > 3 and cr.text_extents(text).x_advance > fit:
            text = text[:-2].rstrip() + "…"
    cr.set_source_rgba(*color, alpha)
    cr.move_to(x, y)
    cr.show_text(text)


def show(
    sampler: Sampler,
    head: Callable[[], Header],
    probe: Callable[[], bool],
    history: Path,
) -> int:  # pragma: no cover - GTK and the compositor
    """The panel on the desktop's bottom layer, top right, under every window; a sample a
    second, the network every five, the history saved every minute and at the end."""
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GLib, Gtk, GtkLayerShell

    window = Gtk.Window(title="WraithDock node status")
    if not GtkLayerShell.is_supported():
        print("no layer-shell compositor: the status panel needs a Wayland session")
        return 1
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "wraithdock-status")
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.BOTTOM)
    for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.RIGHT):
        GtkLayerShell.set_anchor(window, edge, True)
        GtkLayerShell.set_margin(window, edge, 16)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    visual = window.get_screen().get_rgba_visual()
    if visual is not None:
        window.set_visual(visual)
    window.set_app_paintable(True)
    area = Gtk.DrawingArea()
    window.add(area)

    def paint(_: Any, cr: Any) -> bool:
        draw(cr, head(), sampler.rows)
        return False

    def resize() -> None:
        area.set_size_request(WIDTH, height(head(), len(sampler.rows)))

    ticks = [0]

    def tick() -> bool:
        sampler.tick()
        ticks[0] += 1
        if ticks[0] % 5 == 0:
            probe()
            resize()
        if ticks[0] % 60 == 0:
            sampler.save(history)
        area.queue_draw()
        return True

    area.connect("draw", paint)
    window.connect("destroy", lambda *_: Gtk.main_quit())
    resize()
    sampler.tick()
    window.show_all()
    GLib.timeout_add(1000, tick)
    try:
        Gtk.main()
    finally:
        sampler.save(history)
    return 0
