"""The status panel's numbers: counters, the compressed history and its persistence."""

from __future__ import annotations

import json
from pathlib import Path

from wraithdock.node import panel

STAT = (
    "cpu  {u} 0 {s} {i} 0 0 0 0 0 0\n"
    "cpu0 {u} 0 {s} {i} 0 0 0 0 0 0\ncpu1 0 0 0 {i} 0 0 0 0 0 0\nintr 1 2 3\n"
)
MEMINFO = (
    "MemTotal:       16000000 kB\nMemFree:  1 kB\nMemAvailable:    12000000 kB\n"
    "Buffers:  100000 kB\nCached:  2000000 kB\nSReclaimable:  100000 kB\nShmem:  200000 kB\n"
)
SWAPS = (
    "Filename\tType\tSize\tUsed\tPriority\n"
    "/dev/zram0  partition\t8022012\t524288\t100\n/swap/swapfile  file\t8388604\t1048576\t10\n"
)
DISKSTATS = (
    "   8       0 sda 1 2 3 4 5 6 7 8 0 {t} 0\n 254       0 dm-0 1 2 {r} 4 5 6 {w} 8 0 {t} 0\n"
)
NETDEV = (
    "Inter-|   Receive\n face |bytes packets\n"
    "    lo: 999 1 0 0 0 0 0 0 999 1 0 0 0 0 0 0\n"
    "enp0s31f6: {rx} 1 0 0 0 0 0 0 {tx} 1 0 0 0 0 0 0\n"
    "docker0: 555 1 0 0 0 0 0 0 555 1 0 0 0 0 0 0\n"
)


def test_the_history_compresses_into_minutes_and_quarter_hours() -> None:
    series = panel.Series()
    for second in range(3600):
        series.add(100.0 if second % 60 == 0 else 0.0)  # one busy second a minute
    seconds, minutes, quarters = series.tiers
    assert len(seconds) == 120 and series.now == 0.0
    assert len(minutes) == 60 and minutes[0] == (100 / 60, 100.0)  # average, and the peak kept
    assert len(quarters) == 4 and quarters[0][1] == 100.0
    assert abs(quarters[0][0] - 100 / 60) < 1e-9


def test_an_old_day_falls_out_of_the_longest_view() -> None:
    series = panel.Series()
    for _ in range(97 * 900):
        series.add(1.0)
    assert len(series.tiers[2]) == 96  # 24 h at a quarter hour a point


def _proc(root: Path, user: int, idle: int, ticks: int, rx: int, tx: int, system: int = 0) -> None:
    (root / "proc/net").mkdir(parents=True, exist_ok=True)
    (root / "proc/stat").write_text(STAT.format(u=user, s=system, i=idle))
    (root / "proc/meminfo").write_text(MEMINFO)
    (root / "proc/swaps").write_text(SWAPS)
    (root / "proc/diskstats").write_text(DISKSTATS.format(t=ticks, r=ticks * 8, w=ticks * 16))
    (root / "proc/net/dev").write_text(NETDEV.format(rx=rx, tx=tx))
    (root / "proc/net/route").write_text(
        "Iface\tDestination\tGateway\nenp0s31f6\t00000000\t0100A8C0\n"
        "enp0s31f6\t0000A8C0\t00000000\n"
    )


def test_the_sampler_turns_counters_into_task_manager_values(tmp_path: Path) -> None:
    gt = tmp_path / "sys/class/drm/card1/gt/gt0"
    gt.mkdir(parents=True)
    (gt / "rc6_residency_ms").write_text("1000\n")
    amd = tmp_path / "sys/class/drm/card2/device"
    amd.mkdir(parents=True)
    for name, value in (("gpu_busy_percent", "40"), ("mem_info_vram_used", str(2 * 2**30)),
                        ("mem_info_vram_total", str(8 * 2**30))):  # fmt: skip
        (amd / name).write_text(value + "\n")
    (amd / "hwmon/hwmon5").mkdir(parents=True)
    (amd / "hwmon/hwmon5/temp1_input").write_text("61000\n")
    core = tmp_path / "sys/class/hwmon/hwmon2"
    core.mkdir(parents=True)
    (core / "name").write_text("coretemp\n")
    for n, label, milli in ((1, "Package id 0", 54000), (2, "Core 0", 50000)):
        (core / f"temp{n}_label").write_text(label + "\n")
        (core / f"temp{n}_input").write_text(f"{milli}\n")
    for cpu_dir, khz in (("cpu0", 1_200_000), ("cpu1", 1_000_000)):
        freq = tmp_path / f"sys/devices/system/cpu/{cpu_dir}/cpufreq"
        freq.mkdir(parents=True)
        (freq / "scaling_cur_freq").write_text(f"{khz}\n")
    (tmp_path / "sys/class/net/enp0s31f6").mkdir(parents=True)
    (tmp_path / "sys/class/net/enp0s31f6/speed").write_text("1000\n")
    gpus = panel.find_gpus(tmp_path, "0, NVIDIA RTX A5000, 16384\n")
    assert [(g.key, g.kind, g.vram) for g in gpus] == [
        ("gpu-card1", "intel", False), ("gpu-card2", "amd", True), ("gpu-nv0", "nvidia", True),
    ]  # fmt: skip
    clock = iter([0.0, 2.0])
    sampler = panel.Sampler(tmp_path, gpus, nvidia=lambda: "0, 75, 4096, 16384, 66\n",
                            disk="dm-0", clock=lambda: next(clock))  # fmt: skip
    _proc(tmp_path, user=100, idle=100, ticks=0, rx=0, tx=0)
    sampler.tick()
    _proc(tmp_path, user=150, idle=250, ticks=500, rx=2_000_000, tx=200_000, system=20)
    (gt / "rc6_residency_ms").write_text("2500\n")  # 1.5 of 2 s asleep: 25 % busy
    sampler.tick()
    values = {r.key: r.series.now for r in sampler.rows}
    cpu = sampler.row("cpu")
    assert values["cpu"] == 70 * 100 / 220  # 50 user and 20 kernel jiffies busy of 220
    assert cpu.series.now2 == 20 * 100 / 220 and cpu.detail == "user 23% · kernel 9%"
    assert cpu.bars == (31.8, 0.0)  # each core: cpu0 busy as the whole, cpu1 idle
    assert cpu.extra == ("54 °C · 1.1 GHz",)  # the package sensor, the cores' mean clock
    mem = sampler.row("memory")
    assert values["memory"] == 25.0 and mem.detail.endswith("of 15.3 GiB")
    assert mem.series.now2 == 100 * 2_000_000 / 16_000_000  # cache: buffers+cached+slab-shmem
    assert mem.extra == ("cache 1.9 GiB", "zram 0.5 · swap 1.0 GiB")
    assert mem.inline == ("15.3 GiB", "zram 0.5/7.7 GiB", "swap 1/8 GiB")
    assert values["disk"] == 25.0  # 500 ms of I/O in 2 s
    assert sampler.row("disk").extra == ("read 1.0 MB/s", "write 2.0 MB/s")  # 512-byte sectors
    net = sampler.row("net")
    assert (net.series.now, net.series.now2) == (1_000_000, 100_000)  # in and out apart
    assert net.detail == "in 1.0 MB/s" and net.extra == ("out 100.0 KB/s", "1 Gbit/s enp0s31f6")
    assert panel.big(net) == "1.1 MB/s"
    assert values["gpu-card1"] == 25.0
    assert values["gpu-card2"] == 40.0 and values["gpu-card2-vram"] == 25.0
    assert values["gpu-nv0"] == 75.0 and values["gpu-nv0-vram"] == 25.0
    assert sampler.row("gpu-card2").extra == ("61 °C",)
    assert sampler.row("gpu-nv0").extra == ("66 °C",)
    assert [r.title for r in sampler.rows][:4] == ["CPU", "Memory", "Disk dm-0", "Network"]


def test_the_hour_and_the_day_survive_a_restart(tmp_path: Path) -> None:
    sampler = panel.Sampler(tmp_path, disk="sda")
    for _ in range(120):
        sampler.row("cpu").series.add(50.0)
    path = tmp_path / "history.json"
    sampler.save(path)
    assert json.loads(path.read_text())["v"] == panel.SCHEMA
    again = panel.Sampler(tmp_path, disk="sda")
    again.restore(path)
    assert list(again.row("cpu").series.tiers[1]) == [(50.0, 50.0), (50.0, 50.0)]
    old = {"v": 1, "saved": json.loads(path.read_text())["saved"],
           "series": {"cpu": [[[40.0, 60.0]], []]}}  # fmt: skip  # before the second value
    path.write_text(json.dumps(old))
    older = panel.Sampler(tmp_path, disk="sda")
    older.restore(path)
    assert list(older.row("cpu").series.tiers[1]) == [(40.0, 60.0)]
    assert list(older.row("cpu").series.second[1]) == [0.0]
    assert not again.row("cpu").series.tiers[0]  # seconds are not kept: they are stale anyway
    stale = panel.Sampler(tmp_path, disk="sda")
    stale.restore(path, now=json.loads(path.read_text())["saved"] + 2 * 86400)
    assert not stale.row("cpu").series.tiers[1]


def test_the_card_grows_with_its_rows_and_the_head_with_its_lines() -> None:
    row = panel.Row("net", "Network", panel.RATE, panel.COLORS["net"])
    assert panel.big(row) == "0 B/s" and panel.human_rate(1_500_000) == "1.5 MB/s"
    one = panel.Header(True, "x", ("a",))
    three = panel.Header(False, "x", ("a", "b", "c"))
    assert panel.height(three, 4) - panel.height(one, 4) == 2 * panel.LINE
    assert panel.height(one, 4, strips=1) - panel.height(one, 4) == panel.BARS
    assert panel.cells(5) == (5, 7)  # 500 x 662 pixels of the widget at scale 1
    assert panel.cells(7)[1] > panel.cells(5)[1]


def test_the_status_file_says_what_the_widget_draws() -> None:
    """Schema 2 of wraithdock-status.c: one item a line, tab-separated rows, the time scales
    oldest first with the second value when the row draws one, no tab or line break inside a
    field."""
    head = panel.Header(False, "No network\tconnection", ("Plug in\na cable.", "Arch"))
    cpu = panel.Row("cpu", "CPU", panel.PERCENT, (0.07, 0.49, 0.73), subtitle="i5\t13500T",
                    style=panel.SPLIT, extra=("54 °C",), bars=(12.0, 3.4))  # fmt: skip
    for value in (10.0, 30.0):
        cpu.series.add(value, value / 10)
    cpu.series.tiers[1].append((20.0, 30.0))
    cpu.series.second[1].append(2.0)
    disk = panel.Row("disk", "Disk", panel.PERCENT, (0.3, 0.65, 0.05), detail="30 of 930 GiB")
    disk.series.add(5.0)
    text = panel.snapshot(head, [cpu, disk])
    assert text.splitlines() == [
        "wraithdock-status 2",
        "head 0",
        "title No network connection",
        "line Plug in a cable.",
        "line Arch",
        "row CPU\tpercent\t0.070 0.490 0.730\t30%\tsplit\ti5 13500T\t54 °C\t",
        "tier",
        "tier 20.00,30.00,2.00",
        "tier 10.00,10.00,1.00 30.00,30.00,3.00",
        "bars 12 3",
        "row Disk\tpercent\t0.300 0.650 0.050\t5%\t\t30 of 930 GiB\t\t",
        "tier",
        "tier",
        "tier 5.00,5.00",
    ]
    assert "wraithdock-status.c" in panel.WIDGET + ".c"
    assert "TW_WIDGET_CLASS" in panel.widget_source()


def test_the_disk_is_the_device_under_the_root_mount(tmp_path: Path) -> None:
    (tmp_path / "proc/self").mkdir(parents=True)
    (tmp_path / "proc/self/mounts").write_text(
        "proc /proc proc rw 0 0\n/dev/mapper/root / btrfs rw,subvol=/@ 0 0\n"
        "/dev/sda1 /boot vfat rw 0 0\n"
    )
    links = {"/dev/mapper/root": "/dev/dm-0"}
    assert panel.root_disk(tmp_path, resolve=lambda p: links.get(p, p)) == "dm-0"
    (tmp_path / "proc/self/mounts").write_text("overlay / overlay rw 0 0\n")
    assert panel.root_disk(tmp_path) == ""
