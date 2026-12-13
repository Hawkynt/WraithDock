"""The tileWin session's node status: desktop cards, how to find the node, hardware widgets."""

from __future__ import annotations

import json
from pathlib import Path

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


def test_the_cards_say_plainly_when_there_is_no_network() -> None:
    lines = ["OS: Arch Linux x86_64", "CPU: 13th Gen Intel(R) Core(TM) i5-13500T (20) @ 4.60 GHz"]
    off = dict(desktop.cards("wd-anvil", desktop.Net(False, ()), lines, ("Home Wi-Fi",)))
    assert "No network" in off["status"]["text"] and "cable" in off["status"]["text"]
    assert "Home Wi-Fi" in off["find"]["text"]
    net = desktop.Net(True, ("192.168.0.131", "2a02:8109::3873"))
    on = desktop.cards("wd-anvil", net, lines, ())
    texts = [c["text"] for _, c in on]
    assert "No network" not in texts[0] and "wd-anvil" in texts[0]
    assert "wd-anvil.local" in texts[1] and "192.168.0.131" in texts[1]
    assert "2a02" not in texts[1] and "2a02:8109::3873" in on[1][1]["tooltip"]  # fits one line
    v6 = dict(desktop.cards("wd-anvil", desktop.Net(True, ("fd00::7",)), lines, ()))
    assert "fd00::7" in v6["find"]["text"]  # without IPv4 the IPv6 address is the one to type
    assert texts[2:] == [
        "OS: Arch Linux x86_64",
        "CPU: 13th Gen Intel Core i5-13500T (20) @ 4.60 GHz",
    ]
    assert [k for k, _ in on] == ["status", "find", "info-1", "info-2"]


def test_each_card_is_one_line_of_json_tilewin_reads(tmp_path: Path) -> None:
    (tmp_path / "info-6").write_text("{}\n")  # a card of the PC the stick booted on last time
    cards = desktop.cards("wd-anvil", desktop.Net(True, ()), ["OS: Arch"], ())
    desktop.write_cards(tmp_path, cards)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["find", "info-1", "status"]
    status = (tmp_path / "status").read_text()
    assert status.endswith("\n") and status.count("\n") == 1
    assert json.loads(status)["text"] == cards[0][1]["text"]
    assert not list(tmp_path.glob("*.tmp"))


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


def test_the_desktop_gains_cards_and_meters_and_keeps_the_users_own(tmp_path: Path) -> None:
    conf = tmp_path / "taskbar.conf"
    conf.write_text(
        "layout window {\n\tright tray clock\n}\n"
        "desktop_widgets {\n\tclock { style analog; column 0; row 0 }\n\tcpu { style ring }\n}\n"
    )
    gpus = desktop.gpus(tmp_path, nvidia="0, NVIDIA RTX A5000, 16384\n")
    desktop.taskbar(conf, gpus, ("status", "find", "info-1"))
    text = conf.read_text()
    assert text.count("desktop_widgets {") == 1  # tileWin keeps one: ours go into the user's
    assert "clock { style analog; column 0; row 0 }" in text and "cpu { style ring }" in text
    assert "\tcustom:wd-status { column -8; row 0; size 8x1 }" in text
    assert "\tcustom:wd-info-1 { column -8; row 2; size 8x1 }" in text
    assert "widget custom:wd-find {" in text
    assert 'exec "cat ~/.local/state/wraithdock/desktop/find"' in text
    assert "\tmemory { style chart; column -6; row 3; size 2x2 }" in text
    assert "\tgpu:wd-vram-nv0 {" in text
    assert "cpu { style chart" not in text  # the user placed the CPU meter already
    desktop.taskbar(conf, gpus, ("status", "find", "info-1"))
    assert conf.read_text() == text  # nothing changes at the next login on the same PC
    desktop.taskbar(conf, (), ())
    gone = conf.read_text()
    assert "wd-" not in gone and "clock { style analog; column 0; row 0 }" in gone


def test_without_a_desktop_block_of_the_users_one_is_added(tmp_path: Path) -> None:
    conf = tmp_path / "taskbar.conf"
    conf.write_text("layout window {\n\tright tray clock\n}\n")
    desktop.taskbar(conf, (), ("status",))
    text = conf.read_text()
    assert text.count("desktop_widgets {") == 1
    assert "\tcpu { style chart; column -8; row 1; size 2x2 }" in text
