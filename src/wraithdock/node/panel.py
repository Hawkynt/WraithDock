"""The node's status panel on the tileWin desktop (PRD-03 NODE-17, NODE-18).

One glance answers: is the node online, how does a client find it, and what is the machine doing
now and over the last day. A row per resource (CPU, memory, the system disk, the network, each
GPU and its video memory) shows the current value with what btop would add to it (kernel and
user time, each core, temperatures and clock; cache, zram and swap; read and write; in and out
and the link speed) and a graph in three time scales side by side,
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

SCHEMA = 1  # the saved history
STATUS = 2  # the status file the widget reads
TIERS = ((1, 120), (60, 60), (900, 96))  # (seconds per point, points): 2 min, 1 h, 24 h
PERCENT = "percent"
RATE = "rate"  # bytes a second, scaled to the largest value in view
# How a row's second series is drawn: inside the first (kernel time in the CPU's total), on top
# of it (cache over used memory), or as a line of its own (what is sent next to what arrives).
SPLIT, STACK, PAIR = "split", "stack", "pair"


@dataclass
class Series:
    """One resource's history: each tier holds (average, peak) points, newest last, and the
    average of a second value taken at the same moments (`second`, in step with the first)."""

    tiers: list[deque[tuple[float, float]]] = field(
        default_factory=lambda: [deque(maxlen=n) for _, n in TIERS]
    )
    second: list[deque[float]] = field(default_factory=lambda: [deque(maxlen=n) for _, n in TIERS])
    _acc: list[list[float]] = field(default_factory=lambda: [[] for _ in TIERS])

    def add(self, value: float, second: float = 0.0) -> None:
        self._push(0, value, value, second)

    def _push(self, tier: int, average: float, peak: float, second: float) -> None:
        self.tiers[tier].append((average, peak))
        self.second[tier].append(second)
        if tier + 1 == len(TIERS):
            return
        acc = self._acc[tier + 1]
        acc.extend((average, peak, second))
        if len(acc) // 3 == TIERS[tier + 1][0] // TIERS[tier][0]:
            averages, peaks, seconds = acc[0::3], acc[1::3], acc[2::3]
            acc.clear()
            n = len(averages)
            self._push(tier + 1, sum(averages) / n, max(peaks), sum(seconds) / n)

    @property
    def now(self) -> float:
        return self.tiers[0][-1][0] if self.tiers[0] else 0.0

    @property
    def now2(self) -> float:
        return self.second[0][-1] if self.second[0] else 0.0

    def dump(self) -> list[list[list[float]]]:
        return [
            [[a, p, b] for (a, p), b in zip(tier, second, strict=True)]
            for tier, second in zip(self.tiers[1:], self.second[1:], strict=True)
        ]

    def load(self, data: Sequence[Sequence[Sequence[float]]]) -> None:
        for tier, second, points in zip(self.tiers[1:], self.second[1:], data, strict=False):
            for point in points:  # [average, peak] from before the second value, or with it
                tier.append((float(point[0]), float(point[1])))
                second.append(float(point[2]) if len(point) > 2 else 0.0)


@dataclass
class Row:
    key: str
    title: str
    kind: str  # PERCENT, RATE, or unavailable
    color: tuple[float, float, float]
    subtitle: str = ""
    detail: str = ""  # the current value in words, under the big number
    series: Series = field(default_factory=Series)
    style: str = ""  # how the second series is drawn: SPLIT, STACK, PAIR, or not at all
    extra: tuple[str, ...] = ()  # up to two more lines under the detail
    bars: tuple[float, ...] = ()  # one bar each, now: the CPU's cores
    inline: tuple[str, ...] = ()  # one fact beside the title, two beside the value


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


def cpu_times(stat: str) -> list[tuple[int, int, int]]:
    """(busy, kernel, total) jiffies from /proc/stat: the whole CPU first, then each core.
    Idle and iowait are not busy; system, irq and softirq are the kernel's share."""
    out = []
    for line in stat.splitlines():
        if not line.startswith("cpu"):
            continue
        v = [int(x) for x in line.split()[1:9]] + [0] * 8
        user, nice, system, idle, iowait, irq, softirq, steal = v[:8]
        total = user + nice + system + idle + iowait + irq + softirq + steal
        out.append((total - idle - iowait, system + irq + softirq, total))
    return out or [(0, 0, 0)]


def _kb(meminfo: str) -> dict[str, int]:
    kb = {}
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        kb[name] = int(rest.split()[0]) if rest.split() else 0
    return kb


def memory(meminfo: str) -> tuple[float, float]:
    """(used, total) bytes: what is not available is used, as Task Manager counts it."""
    kb = _kb(meminfo)
    total = kb.get("MemTotal", 0) * 1024
    return total - kb.get("MemAvailable", 0) * 1024, total


def cache(meminfo: str) -> float:
    """The page cache htop shows (buffers, cached and reclaimable slab, less shared memory)."""
    kb = _kb(meminfo)
    parts = ("Buffers", "Cached", "SReclaimable")
    return max(0, sum(kb.get(k, 0) for k in parts) - kb.get("Shmem", 0)) * 1024.0


@dataclass(frozen=True)
class Swap:
    used: int
    size: int

    def label(self, name: str) -> str:
        if not self.size:
            return f"{name} off"
        return f"{name} {round(self.used / 2**30, 1):g}/{round(self.size / 2**30, 1):g} GiB"


def swaps(text: str) -> tuple[Swap, Swap]:
    """Used and total bytes, grouped by zram and other swap, from /proc/swaps."""
    used, size = [0, 0], [0, 0]
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4 and parts[2].isdigit() and parts[3].isdigit():
            group = 0 if parts[0].startswith("/dev/zram") else 1
            size[group] += int(parts[2]) * 1024
            used[group] += int(parts[3]) * 1024
    return Swap(used[0], size[0]), Swap(used[1], size[1])


def disk_sectors(diskstats: str, name: str) -> tuple[int, int]:
    """(read, written) bytes of the device: sectors are 512 bytes in /proc/diskstats."""
    for line in diskstats.splitlines():
        parts = line.split()
        if len(parts) > 9 and parts[2] == name:
            return int(parts[5]) * 512, int(parts[9]) * 512
    return 0, 0


def disk_ticks(diskstats: str, name: str) -> int:
    """Milliseconds the device spent doing I/O (the 10th statistic of /proc/diskstats)."""
    for line in diskstats.splitlines():
        parts = line.split()
        if len(parts) > 12 and parts[2] == name:
            return int(parts[12])
    return 0


VIRTUAL = ("lo", "docker", "veth", "br-", "virbr", "tun", "tap")


def default_route(route: str) -> str:
    """The interface of the IPv4 default route, from /proc/net/route."""
    for line in route.splitlines()[1:]:
        parts = line.split()
        if len(parts) > 2 and parts[1] == "00000000":
            return parts[0]
    return ""


def link_speed(mbits: int) -> str:
    if mbits <= 0:
        return ""
    return f"{mbits / 1000:g} Gbit/s" if mbits >= 1000 else f"{mbits} Mbit/s"


def wifi_bitrate(iw_link: str) -> int:
    """Mbit/s from `iw dev <if> link` ("tx bitrate: 866.7 MBit/s ...")."""
    for line in iw_link.splitlines():
        key, _, rest = line.strip().partition(":")
        if key == "tx bitrate" and rest.split():
            try:
                return round(float(rest.split()[0]))
            except ValueError:
                return 0
    return 0


def find_temperatures(root: Path) -> dict[str, str]:
    """The sensor file of the CPU package (coretemp, k10temp, zenpower) and of each AMD card's
    GPU (amdgpu), relative to the root, keyed cpu and gpu-cardN."""
    out: dict[str, str] = {}
    for hwmon in sorted((root / "sys/class/hwmon").glob("hwmon*")):
        try:
            name = (hwmon / "name").read_text().strip()
        except OSError:
            continue
        if name not in ("coretemp", "k10temp", "zenpower") or "cpu" in out:
            continue
        for label in sorted(hwmon.glob("temp*_label")):
            text = label.read_text().strip() if label.exists() else ""
            if text in ("Package id 0", "Tctl", "Tdie"):
                out["cpu"] = str(label.with_name(label.name.replace("_label", "_input"))
                                 .relative_to(root))  # fmt: skip
                break
        else:
            first = hwmon / "temp1_input"
            if first.exists():
                out["cpu"] = str(first.relative_to(root))
    for card in sorted((root / "sys/class/drm").glob("card[0-9]*")):
        for sensor in sorted((card / "device/hwmon").glob("hwmon*/temp1_input")):
            out[f"gpu-{card.name}"] = str(sensor.relative_to(root))
            break
    return out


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
    kind: str  # amd (gpu_busy_percent), intel (rc6 residency), nvidia, inventory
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


def _temp(text: str) -> str:
    return f"{int(text) / 1000:.0f} °C" if text.strip().lstrip("-").isdigit() else ""


class Sampler:
    """Reads every counter once a second and turns the differences into the rows' values."""

    def __init__(
        self,
        root: Path = Path("/"),
        gpus: Sequence[GpuSource] = (),
        nvidia: Callable[[], str] | None = None,
        disk: str = "",
        clock: Callable[[], float] = time.monotonic,
        wifi_rate: Callable[[str], int] | None = None,
        installed_ram: int = 0,
    ) -> None:
        self.root, self.gpus, self.nvidia, self.clock = root, list(gpus), nvidia, clock
        self.wifi_rate, self.installed_ram = wifi_rate, installed_ram
        self.disk = disk or root_disk(root)
        self.sensors = find_temperatures(root)
        self.rows = [
            Row("cpu", "CPU", PERCENT, COLORS["cpu"], style=SPLIT),
            Row("memory", "Memory", PERCENT, COLORS["memory"], style=STACK),
            Row("disk", f"Disk {self.disk}".strip(), PERCENT, COLORS["disk"]),
            Row("net", "Network", RATE, COLORS["net"], style=PAIR),
        ]
        for i, gpu in enumerate(self.gpus):
            name = f"GPU {i}" if len(self.gpus) > 1 else "GPU"
            kind = "unavailable" if gpu.kind == "inventory" else PERCENT
            self.rows.append(Row(gpu.key, name, kind, COLORS["gpu"]))
            if gpu.vram:
                self.rows.append(Row(f"{gpu.key}-vram", f"{name} memory", PERCENT, COLORS["vram"]))
        self._last: dict[str, Any] = {}
        self._link: tuple[float, str, str] = (-1e9, "", "")  # time, link description, speed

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
        self._cpu(previous["cpu"], current["cpu"])
        used, size = current["mem"]
        mem = self.row("memory")
        mem.series.add(100 * used / size if size else 0.0,
                       100 * current["cache"] / size if size else 0.0)  # fmt: skip
        mem.detail = f"{gib(used)} of {gib(size)}"
        zram, swap = current["swap"]
        mem.extra = (f"cache {gib(current['cache'])}",
                     f"zram {zram.used / 2**30:.1f} · swap {gib(swap.used)}")  # fmt: skip
        total = self.installed_ram or size
        mem.inline = (f"{round(total / 2**30, 1):g} GiB" if total else "", zram.label("zram"),
                      swap.label("swap"))  # fmt: skip
        active = (current["io"] - previous["io"]) / (seconds * 10)
        disk = self.row("disk")
        disk.series.add(min(100.0, max(0.0, active)))
        disk.detail = current["space"]
        read, written = (max(0.0, (c - p) / seconds)
                         for c, p in zip(current["rw"], previous["rw"], strict=True))  # fmt: skip
        disk.extra = (f"read {human_rate(read)}", f"write {human_rate(written)}")
        rx = max(0.0, (current["net"][0] - previous["net"][0]) / seconds)
        tx = max(0.0, (current["net"][1] - previous["net"][1]) / seconds)
        net = self.row("net")
        net.series.add(rx, tx)
        net.detail = f"in {human_rate(rx)}"
        link, speed = self._link_status(now)
        net.extra = (f"out {human_rate(tx)}", link)
        net.inline = (speed,)
        smi = self._smi()
        for gpu in self.gpus:
            self._gpu(gpu, previous, current, seconds, smi)

    def _cpu(self, previous: list[tuple[int, ...]], current: list[tuple[int, ...]]) -> None:
        loads = []
        for (busy0, kernel0, total0), (busy1, kernel1, total1) in zip(previous, current,
                                                                       strict=False):  # fmt: skip
            total = total1 - total0
            loads.append((100 * (busy1 - busy0) / total if total > 0 else 0.0,
                          100 * (kernel1 - kernel0) / total if total > 0 else 0.0))  # fmt: skip
        cpu = self.row("cpu")
        load, kernel = loads[0] if loads else (0.0, 0.0)
        cpu.series.add(load, kernel)
        cpu.detail = f"user {max(0.0, load - kernel):.0f}% · kernel {kernel:.0f}%"
        cpu.bars = tuple(round(b, 1) for b, _ in loads[1:]) if len(loads) > 2 else ()
        facts = [_temp(self._read(self.sensors["cpu"]))] if "cpu" in self.sensors else []
        if freq := self._frequency():
            facts.append(freq)
        cpu.extra = (" · ".join(f for f in facts if f),)
        cpu.inline = (cpu.subtitle, *(f for f in facts if f))

    def _frequency(self) -> str:
        values = []
        for f in (self.root / "sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq"):
            try:
                values.append(int(f.read_text()))
            except (OSError, ValueError):
                continue
        return f"{sum(values) / len(values) / 1e6:.1f} GHz" if values else ""

    def _link_status(self, now: float) -> tuple[str, str]:
        """The default route's link description and negotiated speed."""
        if now - self._link[0] < 10:
            return self._link[1], self._link[2]
        name = default_route(self._read("proc/net/route"))
        text = speed = ""
        if name:
            base = f"sys/class/net/{name}"
            if any((self.root / base / field).exists() for field in ("wireless", "phy80211")):
                speed = link_speed(self.wifi_rate(name)) if self.wifi_rate else ""
                text = f"Wi-Fi {speed}".rstrip()
            else:
                rate = self._read(f"{base}/speed").strip()
                speed = link_speed(int(rate)) if rate.isdigit() else ""
                text = f"{speed} {name}".lstrip()
        self._link = (now, text, speed)
        return text, speed

    def _gpu(
        self,
        gpu: GpuSource,
        previous: dict[str, Any],
        current: dict[str, Any],
        seconds: float,
        smi: dict[str, list[float]],
    ) -> None:
        load: float | None = None
        vram, temp = None, ""
        if gpu.kind == "amd":
            busy = self._read(f"{gpu.path}/gpu_busy_percent").strip()
            load = float(busy) if busy.isdigit() else None
            used = float(self._read(f"{gpu.path}/mem_info_vram_used") or 0)
            size = float(self._read(f"{gpu.path}/mem_info_vram_total") or 0)
            vram = (used, size)
            temp = _temp(self._read(self.sensors.get(gpu.key, "-")))
        elif gpu.kind == "intel" and gpu.key in current and gpu.key in previous:
            idle = current[gpu.key] - previous[gpu.key]
            load = 100 - idle / (seconds * 10)
        elif gpu.index in smi:
            load, used, size, *rest = smi[gpu.index]
            vram = (used * 2**20, size * 2**20)
            temp = f"{rest[0]:.0f} °C" if rest else ""
        row = self.row(gpu.key)
        row.kind = "unavailable" if load is None else PERCENT
        if load is not None:
            row.series.add(min(100.0, max(0.0, load)))
        row.extra = (temp,) if temp else ()
        if gpu.vram and vram:
            mem = self.row(f"{gpu.key}-vram")
            mem.series.add(100 * vram[0] / vram[1] if vram[1] else 0.0)
            mem.detail = f"{gib(vram[0])} of {gib(vram[1])}"

    def _smi(self) -> dict[str, list[float]]:
        """index, load, memory used and total (MiB), and the temperature when asked for."""
        if not self.nvidia or not any(g.kind == "nvidia" for g in self.gpus):
            return {}
        out = {}
        for line in self.nvidia().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) in (4, 5) and parts[0].isdigit():
                try:
                    out[parts[0]] = [float(p) for p in parts[1:]]
                except ValueError:
                    continue
        return out

    def _counters(self, now: float) -> dict[str, Any]:
        meminfo = self._read("proc/meminfo")
        diskstats = self._read("proc/diskstats")
        out: dict[str, Any] = {
            "t": now,
            "cpu": cpu_times(self._read("proc/stat") or "cpu 0 0 0 0 0 0 0 0"),
            "mem": memory(meminfo),
            "cache": cache(meminfo),
            "swap": swaps(self._read("proc/swaps")),
            "io": disk_ticks(diskstats, self.disk),
            "rw": disk_sectors(diskstats, self.disk),
            "net": net_bytes(self._read("proc/net/dev")),
            "space": space(self.root),
        }
        for gpu in self.gpus:
            if gpu.kind == "intel":
                text = self._read(f"{gpu.path}/rc6_residency_ms")
                if text.strip().isdigit():
                    out[gpu.key] = int(text)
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
ROW = 96  # a row: title, the big value and three small lines beside its graph
BARS = 18  # the strip of per-core bars under the CPU's graph
MARGIN = 14
CELL = 100  # a desktop cell, in the widget's pixels at scale 1


@dataclass(frozen=True)
class Header:
    online: bool
    title: str
    lines: tuple[str, ...]  # under the title: what to do or how to find it, what the node is
    name: str = ""  # the machine's name, for a compact card that lists several


def height(header: Header, rows: int, strips: int = 0) -> int:
    return 70 + LINE * len(header.lines) + rows * ROW + strips * BARS + MARGIN


def cells(rows: int, lines: int = 3, strips: int = 1) -> tuple[int, int]:
    """The card's size in desktop cells, columns x rows, for the most lines the head has and
    the rows with a strip of bars (the CPU's cores)."""
    return WIDTH // CELL, -(-height(Header(False, "", ("",) * lines), rows, strips) // CELL)


def big(row: Row) -> str:
    if row.kind == PERCENT:
        return f"{row.series.now:.0f}%"
    if row.kind == "unavailable":
        return "—"
    return human_rate(row.series.now + (row.series.now2 if row.style == PAIR else 0.0))


def _clean(text: str) -> str:
    return " ".join(text.split())  # one field: no tabs, no line breaks


def snapshot(header: Header, rows: Sequence[Row]) -> str:
    """The status file the widget reads (schema 2, see wraithdock-status.c); the time scales
    oldest first, as the widget draws them left to right, each point with the second series'
    value when the row has one."""
    out = [
        f"wraithdock-status {STATUS}",
        f"head {int(header.online)}",
        f"title {_clean(header.title)}",
        *([f"name {_clean(header.name)}"] if header.name else []),
        *(f"line {_clean(line)}" for line in header.lines),
    ]
    for row in rows:
        color = " ".join(f"{c:.3f}" for c in row.color)
        lines = [row.detail or row.subtitle, *row.extra][:3]
        lines += [""] * (3 - len(lines))
        fields = (_clean(row.title), row.kind, color, _clean(big(row)), row.style,
                  *(_clean(x) for x in lines), *(_clean(x) for x in row.inline[:3]))  # fmt: skip
        out.append("row " + "\t".join(fields))
        for tier, second in zip(reversed(row.series.tiers), reversed(row.series.second),
                                strict=True):  # fmt: skip
            points = (
                f"{a:.2f},{p:.2f},{b:.2f}" if row.style else f"{a:.2f},{p:.2f}"
                for (a, p), b in zip(tier, second, strict=True)
            )
            out.append(" ".join(["tier", *points]).rstrip())
        if row.bars:
            out.append(" ".join(["bars", *(f"{b:.0f}" for b in row.bars)]))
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
