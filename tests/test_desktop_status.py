"""The tileWin session's node status: the panel's head, hardware widgets on the taskbar."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from wraithdock.node import desktop

ROUTE = json.dumps([{"dst": "default", "gateway": "192.168.0.1", "dev": "enp0s31f6"}])
ADDRS = json.dumps(
    [
        {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1"}]},
        {
            "ifname": "enp0s31f6",
            "addr_info": [
                {"family": "inet", "local": "192.168.0.131", "scope": "global"},
                {"family": "inet6", "local": "fe80::1", "scope": "link"},
            ],
        },
        {"ifname": "docker0", "addr_info": [{"family": "inet", "local": "172.17.0.1"}]},
    ]
)


def test_online_means_a_default_route_and_lists_the_lan_addresses() -> None:
    net = desktop.connectivity(ROUTE, ADDRS)
    assert net.online and net.addresses == ("192.168.0.131",)  # no loopback, link-local, docker
    assert not desktop.connectivity("[]", ADDRS).online


def test_fastfetch_keeps_the_summary_and_drops_what_changes_every_minute() -> None:
    out = (
        "dev@wd-anvil\n------------\nOS: Arch Linux x86_64\nUptime: 18 mins\n"
        "CPU: i5-13500T\nShell: bash 5.3\n\x1b[40m   \x1b[41m   \x1b[m\n"
    )
    assert desktop.summary(out) == ["OS: Arch Linux x86_64", "CPU: i5-13500T"]


FACTS = ["OS: Arch Linux x86_64", "Host: OptiPlex Micro Plus 7010", "Kernel: Linux 7.3.8",
         "CPU: 13th Gen Intel(R) Core(TM) i5-13500T (20) @ 4.60 GHz"]  # fmt: skip


def test_the_head_says_plainly_when_there_is_no_network() -> None:
    off = desktop.header("wd-anvil", desktop.Net(False, ()), FACTS, ("Home Wi-Fi",))
    assert not off.online and off.title == "No network connection"
    assert "cable" in off.lines[0] and "Home Wi-Fi" in off.lines[1]
    assert off.lines[-1] == "Arch Linux x86_64 · Linux 7.3.8 · OptiPlex Micro Plus 7010"
    alone = desktop.header("wd-anvil", desktop.Net(False, ()), FACTS, ())
    assert "no Wi-Fi network" in alone.lines[1]


def test_the_head_says_how_to_find_the_node_in_one_line() -> None:
    net = desktop.Net(True, ("192.168.0.131", "2a02:8109::3873"))
    on = desktop.header("wd-anvil", net, FACTS, ())
    assert on.online and on.title == "wd-anvil is online"
    assert on.lines[0] == "Find it: wd-anvil.local · 192.168.0.131"  # IPv6 only without IPv4
    v6 = desktop.header("wd-anvil", desktop.Net(True, ("fd00::7",)), FACTS, ())
    assert v6.lines[0] == "Find it: wd-anvil.local · fd00::7"
    assert desktop.value(FACTS, "CPU") == "13th Gen Intel Core i5-13500T (20) @ 4.60 GHz"


def test_fastfetch_matches_gpu_models_by_card_and_counts_physical_memory() -> None:
    modules = [
        {"type": "GPU", "result": [
            {"platformApi": "DRM (card2)", "vendor": "NVIDIA", "name": "GeForce GTX 870M",
             "type": "Discrete", "memory": {"dedicated": {"total": 3 * 2**30}}},
            {"platformApi": "DRM (card1)", "vendor": "Intel", "name": "Intel HD Graphics 4600",
             "type": "Integrated"},
        ]},
        {"type": "PhysicalMemory", "result": [
            {"installed": True, "size": 8 * 2**30}, {"installed": True, "size": 8 * 2**30},
            {"installed": False, "size": None},
        ]},
    ]  # fmt: skip
    installed, names = desktop.hardware_details(json.dumps(modules))
    assert installed == 16 * 2**30
    assert names == {
        "card1": desktop.GpuInfo("Intel", "HD Graphics 4600", False, 0),
        "card2": desktop.GpuInfo("NVIDIA", "GeForce GTX 870M", True, 3 * 2**30),
    }


def test_the_widget_selects_the_largest_discrete_gpu_without_faking_usage(tmp_path: Path) -> None:
    from wraithdock.node import panel

    intel = panel.GpuSource("gpu-card1", "intel", "")
    inventory = {
        "card1": desktop.GpuInfo("Intel", "Integrated", False, 8 * 2**30),
        "card2": desktop.GpuInfo("NVIDIA", "GeForce GTX 870M", True, 3 * 2**30),
        "card3": desktop.GpuInfo("AMD", "Discrete 2 GiB", True, 2 * 2**30),
    }
    [(gpu, info)] = desktop.widget_gpu([intel], inventory, "", tmp_path)
    assert gpu.key == "gpu-card2" and info.labels() == ("NVIDIA", "GeForce GTX 870M", "3 GB")
    sampler = panel.Sampler(tmp_path, [gpu])
    sampler.tick()
    sampler.tick()
    row = sampler.row(gpu.key)
    assert panel.big(row) == "—" and not row.series.tiers[0]
    assert desktop.widget_gpu([intel], {"card1": inventory["card1"]}, "", tmp_path) == [
        (intel, inventory["card1"])
    ]


def test_nouveau_video_ram_is_assigned_by_pci_slot(tmp_path: Path) -> None:
    from wraithdock.node import panel

    card = tmp_path / "sys/class/drm/card2"
    card.mkdir(parents=True)
    (card / "device").symlink_to(tmp_path / "sys/devices/0000:01:00.0")
    detected = desktop.nouveau_memory("nouveau 0000:01:00.0: fb: 6144 MiB GDDR5\n")
    nvidia = desktop.GpuInfo("NVIDIA", "GeForce GTX 870M", True, 0)
    [(gpu, info)] = desktop.widget_gpu([], {"card2": nvidia}, "", tmp_path, detected)
    assert isinstance(gpu, panel.GpuSource) and gpu.key == "gpu-card2"
    assert info.labels() == ("NVIDIA", "GeForce GTX 870M", "6 GB GDDR5")


def test_disk_label_uses_the_physical_parent_of_the_encrypted_volume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def command(argv: list[str]) -> str:
        assert argv[0] == "lsblk" and argv[-1] == "/dev/dm-0"
        return "crypt 999112572928 dm-0\npart 999129350144 sda2\ndisk 1000204886016 sda\n"

    monkeypatch.setattr(desktop, "_out", command)
    assert desktop.disk_capacity("dm-0") == "1 TB"


def test_wifi_link_falls_back_to_networkmanagers_current_bitrate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def command(argv: list[str]) -> str:
        if argv[0] == "iw":
            return ""
        if argv[0] == "nmcli":
            return "/org/freedesktop/NetworkManager/Devices/3\n"
        assert argv[0] == "busctl" and argv[-1] == "Bitrate"
        return "u 300000\n"

    monkeypatch.setattr(desktop, "_out", command)
    assert desktop._link_bitrate("wlan0") == 300


def _card(root: Path, n: int, vendor: str, busy: bool, vram: bool) -> None:
    dev = root / f"sys/class/drm/card{n}/device"
    dev.mkdir(parents=True)
    (dev / "vendor").write_text(vendor + "\n")
    if busy:
        (dev / "gpu_busy_percent").write_text("3\n")
    if vram:
        (dev / "mem_info_vram_used").write_text("1073741824\n")
        (dev / "mem_info_vram_total").write_text("8589934592\n")
    (root / f"sys/class/drm/card{n}-DP-1").mkdir()  # a connector, not a card


def test_every_gpu_that_reports_gets_a_load_and_a_vram_widget(tmp_path: Path) -> None:
    _card(tmp_path, 0, "0x8086", busy=False, vram=False)  # Intel: reports nothing in /sys
    _card(tmp_path, 1, "0x1002", busy=True, vram=True)  # AMD
    gpus = desktop.gpus(tmp_path, nvidia="0, NVIDIA RTX A5000, 16384\n")
    assert [g.widget for g in gpus] == ["gpu:wd-card1", "gpu:wd-vram-card1", "gpu:wd-nv0",
                                        "gpu:wd-vram-nv0"]  # fmt: skip
    block = desktop.widget_block(gpus)
    assert "device card1" in block and "wraithdock-node gpu-usage card1 vram" in block
    assert "nvidia-smi -i 0 --query-gpu=utilization.gpu" in block
    assert desktop.vram_percent("card1", tmp_path) == 12  # 1 of 8 GiB
    assert desktop.vram_percent("nv0", nvidia=lambda i: "4096, 16384\n") == 25


def test_the_taskbar_gains_the_widgets_and_keeps_the_users_own(tmp_path: Path) -> None:
    conf = tmp_path / "taskbar.conf"
    conf.write_text(
        "layout window {\n\tposition bottom\n\tright tray mything clock\n}\n"
        "layout tile {\n\tright tray clock\n}\n"
    )
    gpus = desktop.gpus(tmp_path, nvidia="0, NVIDIA RTX A5000, 16384\n")
    desktop.taskbar(conf, gpus)
    text = conf.read_text()
    assert "\tright cpu memory storage gpu:wd-nv0 gpu:wd-vram-nv0 tray mything clock\n" in text
    assert "layout tile {\n\tright tray clock\n}" in text  # tile mode stays as it is
    desktop.taskbar(conf, ())  # the stick moved to a PC without that card
    again = conf.read_text()
    assert "gpu:wd" not in again and "\tright cpu memory storage tray mything clock\n" in again
    assert again.count("# >>> wraithdock") <= 1


def test_the_node_cli_offers_the_desktop_helper() -> None:
    from wraithdock.node import cli

    args = cli.parser().parse_args(["desktop", "--once"])
    assert args.command == "desktop" and args.once
    assert cli.parser().parse_args(["gpu-usage", "nv0", "vram"]).card == "nv0"


def test_the_status_widget_goes_top_right_on_the_desktop(tmp_path: Path) -> None:
    conf = tmp_path / "taskbar.conf"
    conf.write_text("layout window {\n\tright tray clock\n}\n")
    desktop.taskbar(conf, (), (5, 6))
    text = conf.read_text()
    entry = "\tcode:wraithdock-status { column -5; row 0; size 5x6; background no }\n"
    assert text.count("desktop_widgets {") == 1 and entry in text
    desktop.taskbar(conf, (), (5, 6))
    assert conf.read_text() == text  # the next login changes nothing
    desktop.taskbar(conf, (), (5, 7))  # a PC with one more GPU row
    assert "size 5x7" in conf.read_text() and "size 5x6" not in conf.read_text()


def test_the_widget_joins_a_desktop_block_of_the_users_own(tmp_path: Path) -> None:
    conf = tmp_path / "taskbar.conf"
    conf.write_text("desktop_widgets {\n\tclock { style analog; column 0; row 0 }\n}\n")
    desktop.taskbar(conf, (), (5, 6))
    text = conf.read_text()
    assert text.count("desktop_widgets {") == 1  # tileWin keeps one
    assert "clock { style analog; column 0; row 0 }" in text and "code:wraithdock-status" in text
    mine = "desktop_widgets {\n\tcode:wraithdock-status { column 0; row 3; size 6x6 }\n}\n"
    conf.write_text(mine)
    desktop.taskbar(conf, (), (5, 6))
    assert conf.read_text() == mine  # placed by the user: theirs to keep


def test_tilewin_power_defaults_keep_existing_settings(tmp_path: Path) -> None:
    home, packaged = tmp_path / "home", tmp_path / "packaged"
    packaged.mkdir()
    for mode in ("windowmode", "tilemode"):
        (packaged / f"{mode}.conf").write_text("include common.conf\n")
    (packaged / "common.conf").write_text("# tileWin defaults\n")
    desktop.seed_power(home, packaged)
    location = home / ".config/tileWin"
    conf = location / "common.conf"
    assert conf.read_text().splitlines() == [
        "# tileWin defaults",
        "",
        "lid_action closed screen_off",
        "lid_action docked screen_off",
    ]
    assert (location / "windowmode.conf").read_text() == "include common.conf\n"
    assert (location / "tilemode.conf").read_text() == "include common.conf\n"
    conf.write_text("lid_action closed lock\nlid_action docked nothing\n")
    desktop.seed_power(home, packaged)
    assert conf.read_text() == "lid_action closed lock\nlid_action docked nothing\n"


def test_the_helper_installs_the_widget_and_feeds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(desktop, "_probe", lambda: desktop.Net(True, ("192.168.0.131",)))
    monkeypatch.setattr(desktop, "_wifi", lambda: ())
    monkeypatch.setattr(desktop, "_out", lambda argv: "OS: Arch Linux x86_64\n")
    monkeypatch.setattr(desktop, "DEFAULT_TASKBAR", tmp_path / "none")
    conf = tmp_path / "home/.config/tileWin/taskbar.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("layout window {\n\tright tray clock\n}\n")
    ticks: list[float] = []

    class Done(Exception):
        pass

    def sleep(seconds: float) -> None:
        ticks.append(seconds)
        if len(ticks) == 3:
            raise Done

    with pytest.raises(Done):
        desktop.run(home=tmp_path / "home", sleep=sleep)
    widget = tmp_path / "home/.config/tileWin/widgets/wraithdock-status.c"
    assert "TW_WIDGET_CLASS" in widget.read_text()
    assert "code:wraithdock-status" in conf.read_text()
    status = (tmp_path / "run/wraithdock/status").read_text().splitlines()
    assert status[:3] == ["wraithdock-status 2", "head 1", "title " + socket.gethostname()
                          + " is online"]  # fmt: skip
    assert (tmp_path / "home/.local/state/wraithdock/history.json").exists()  # saved at the end
