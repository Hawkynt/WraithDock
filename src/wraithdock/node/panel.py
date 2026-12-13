"""The node's status panel on the tileWin desktop (PRD-03 NODE-17, NODE-18).

One glance answers: is the node online, how does a client find it, and what is the machine doing
now and over the last day. A row per resource (CPU, memory, the system disk, the network, each
GPU and its video memory) shows the current value and a graph in three time scales side by side,
the way history gets less detailed the older it is: the last two minutes second by second, the
last hour minute by minute, the last day per quarter hour (average, with the peak drawn over it).
The hour and the day survive a restart of the session (~/.local/state/wraithdock/history.json).

This module reads the counters and keeps the history; the tileWin code widget
`wraithdock-status` (tilewin/wraithdock-status.c) draws it from the status file this module
writes once a second to the runtime directory.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections import deque
from collections.abc import Callable, Sequence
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


# -- what the tileWin widget shows ----------------------------------------------------------------

WIDGET = "wraithdock-status"  # code:wraithdock-status, ~/.config/tileWin/widgets/<WIDGET>.c
WIDTH = 500  # the widget's own geometry (wraithdock-status.c), for the size of its card
LINE = 22  # the header's small lines
ROW = 84
MARGIN = 14
CELL = 100  # a desktop cell, in the widget's pixels at scale 1


@dataclass(frozen=True)
class Header:
    online: bool
    title: str
    lines: tuple[str, ...]  # under the title: what to do or how to find it, what the node is


def height(header: Header, rows: int) -> int:
    return 70 + LINE * len(header.lines) + rows * ROW + MARGIN


def cells(rows: int, lines: int = 3) -> tuple[int, int]:
    """The card's size in desktop cells, columns x rows, for the most lines the head has."""
    return WIDTH // CELL, -(-height(Header(False, "", ("",) * lines), rows) // CELL)


def big(row: Row) -> str:
    return f"{row.series.now:.0f}%" if row.kind == PERCENT else human_rate(row.series.now)


def _clean(text: str) -> str:
    return " ".join(text.split())  # one field: no tabs, no line breaks


def snapshot(header: Header, rows: Sequence[Row]) -> str:
    """The status file the widget reads (schema 1, see wraithdock-status.c); the time scales
    oldest first, as the widget draws them left to right."""
    out = [
        f"wraithdock-status {SCHEMA}",
        f"head {int(header.online)}",
        f"title {_clean(header.title)}",
        *(f"line {_clean(line)}" for line in header.lines),
    ]
    for row in rows:
        color = " ".join(f"{c:.3f}" for c in row.color)
        fields = (_clean(row.title), row.kind, color, _clean(big(row)),
                  _clean(row.detail or row.subtitle))  # fmt: skip
        out.append("row " + "\t".join(fields))
        for tier in reversed(row.series.tiers):
            out.append(" ".join(["tier", *(f"{a:.2f},{p:.2f}" for a, p in tier)]).rstrip())
    return "\n".join(out) + "\n"


def publish(path: Path, text: str) -> None:
    """Replaced whole: the widget reads it once a second, on the taskbar's own thread."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def widget_source() -> str:
    """The widget's C source, as it ships in this package."""
    return (Path(__file__).parent / "tilewin" / f"{WIDGET}.c").read_text(encoding="utf-8")
