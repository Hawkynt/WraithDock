"""The tileWin code widget, compiled as the taskbar compiles it and drawn on a desktop card."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from wraithdock.client import registry, status
from wraithdock.node import desktop, panel

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.slow  # a C compiler run: quick in kind, a second or so in practice


def _toolchain() -> list[str]:
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc")
    if not cc or not shutil.which("pkg-config"):
        pytest.skip("needs a C compiler and pkg-config, as the taskbar does")
    found = subprocess.run(["pkg-config", "--cflags", "--libs", "cairo"], capture_output=True,
                           text=True, check=False)  # fmt: skip
    if found.returncode != 0:
        pytest.skip("needs cairo's development files, as the taskbar does")
    return [cc, *found.stdout.split()]


@pytest.fixture(scope="module")
def harness(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The widget and a stand-in for the taskbar, with tileWin's own header (API 2)."""
    cc, *cairo = _toolchain()
    out = tmp_path_factory.mktemp("widget") / "harness"
    widget = ROOT / "src/wraithdock/node/tilewin/wraithdock-status.c"
    subprocess.run(
        [cc, "-std=gnu17", "-O2", "-Wall", "-Werror", "-I", str(ROOT / "Vendored/tileWin"),
         "-o", str(out), str(widget), str(ROOT / "tests/data/status_widget_harness.c"),
         *cairo, "-lm", "-Wl,--wrap=cairo_show_text"],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    return out


def _draw(
    harness: Path,
    runtime: Path,
    png: Path,
    at: tuple[int, int],
    options: str = "",
    clicks: int = 0,
    size: tuple[int, int] = (500, 600),
    click_at: tuple[int, int] = (10, 10),
) -> tuple[int, ...]:
    env = {**os.environ, "XDG_RUNTIME_DIR": str(runtime), "HARNESS_OPTIONS": options,
           "HARNESS_CLICKS": str(clicks), "HARNESS_CLICK_AT": f"{click_at[0]} {click_at[1]}",
           "HARNESS_COMMANDS": str(runtime / "commands"), "HOME": str(runtime)}  # fmt: skip
    done = subprocess.run(
        [str(harness), str(png), str(size[0]), str(size[1]), str(at[0]), str(at[1])],
        env=env,
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return tuple(int(v) for v in done.stdout.split())


def _rows() -> list[panel.Row]:
    sampler = panel.Sampler(Path("/nonexistent"), disk="sda")
    for second in range(300):
        sampler.row("cpu").series.add(50.0 + (second % 30))
        sampler.row("net").series.add(1000.0 * (second % 7))
    return sampler.rows


def test_the_widget_draws_the_head_green_online_and_red_offline(
    harness: Path, tmp_path: Path
) -> None:
    status = tmp_path / "wraithdock/status"
    net = desktop.Net(True, ("192.168.0.131",))
    online = desktop.header("wd-anvil", net, ["OS: Arch Linux x86_64"], ())
    panel.publish(status, panel.snapshot(online, _rows()))
    head = _draw(harness, tmp_path, tmp_path / "online.png", (250, 20))
    assert head[1] > head[0] and head[1] > head[2]  # green
    offline = desktop.header("wd-anvil", desktop.Net(False, ()), ["OS: Arch"], ("Home",))
    panel.publish(status, panel.snapshot(offline, _rows()))
    head = _draw(harness, tmp_path, tmp_path / "offline.png", (250, 20))
    assert head[0] > head[1] and head[0] > head[2]  # red
    assert (tmp_path / "online.png").stat().st_size > 10_000  # rows and graphs were drawn


def test_without_a_fresh_status_file_it_says_it_waits(harness: Path, tmp_path: Path) -> None:
    card = _draw(harness, tmp_path, tmp_path / "waiting.png", (250, 300))
    assert card == (51, 115, 204)  # below the small waiting card: the wallpaper, untouched
    status = tmp_path / "wraithdock/status"
    panel.publish(status, "something-else 7\nhead 1\n")  # another schema: nothing guessed
    assert _draw(harness, tmp_path, tmp_path / "other.png", (250, 300)) == (51, 115, 204)


def _node_status(runtime: Path, name: str, online: bool) -> None:
    net = desktop.Net(online, ("192.168.0.20",))
    head = desktop.header(name, net, ["OS: Arch Linux x86_64"], ())
    panel.publish(runtime / "wraithdock/status.d" / name, panel.snapshot(head, _rows()))


def _commands(runtime: Path) -> list[str]:
    path = runtime / "commands"
    return path.read_text().splitlines() if path.exists() else []


def test_on_a_client_a_click_opens_the_process_view_of_the_machine_shown(
    harness: Path, tmp_path: Path
) -> None:
    """DESK-20: the card keeps its machine; a click opens tanksManager for it."""
    _node_status(tmp_path, "anvil", True)
    _node_status(tmp_path, "forge", False)
    head = _draw(harness, tmp_path, tmp_path / "first.png", (250, 20), clicks=1)
    assert head[1] > head[0]  # nothing of this computer yet: the first node, online, still
    assert (tmp_path / "wraithdock/want/anvil").exists()  # asked for it to be streamed
    assert _commands(tmp_path) == ["exec tanksmanager --remote wd-anvil"]
    head = _draw(harness, tmp_path, tmp_path / "fixed.png", (250, 20), "source=forge", clicks=1)
    assert head[0] > head[1]  # forge: offline, the click changed nothing
    assert _commands(tmp_path)[-1] == "exec tanksmanager --remote wd-forge"
    panel.publish(tmp_path / "wraithdock/status", panel.snapshot(
        desktop.header("here", desktop.Net(True, ()), [], ()), _rows()))  # fmt: skip
    _draw(harness, tmp_path, tmp_path / "local.png", (250, 20), "source=local", clicks=1)
    assert _commands(tmp_path)[-1] == "exec tanksmanager"  # this computer: no ssh


def test_a_card_keeps_the_machine_picked_for_it(harness: Path, tmp_path: Path) -> None:
    """The right-click menu's choice outlives the taskbar, and wins over `source`."""
    _node_status(tmp_path, "anvil", True)
    _node_status(tmp_path, "forge", False)
    picked = tmp_path / ".config/wraithdock/widgets/wraithdock-status"
    picked.parent.mkdir(parents=True)
    picked.write_text("forge\n")
    head = _draw(harness, tmp_path, tmp_path / "picked.png", (250, 20), "source=anvil")
    assert head[0] > head[1]  # forge, offline
    picked.write_text("../../etc\n")  # not a machine's name: ignored
    head = _draw(harness, tmp_path, tmp_path / "bad.png", (250, 20), "source=anvil")
    assert head[1] > head[0]


def _menu(harness: Path, runtime: Path, options: str = "", choose: int | None = None) -> list[str]:
    """The card's own right-click entries, "label id checked" each, after choosing one."""
    env = {**os.environ, "XDG_RUNTIME_DIR": str(runtime), "HARNESS_OPTIONS": options,
           "HOME": str(runtime), "HARNESS_MENU": "1"}  # fmt: skip
    if choose is not None:
        env["HARNESS_MENU_CHOOSE"] = str(choose)
    done = subprocess.run([str(harness), str(runtime / "m.png"), "500", "600", "250", "20"],
                          env=env, capture_output=True, text=True, check=True)  # fmt: skip
    return [line.removeprefix("menu\t") for line in done.stderr.splitlines()
            if line.startswith("menu\t")]  # fmt: skip


def test_the_right_click_menu_picks_the_machine_of_a_card(harness: Path, tmp_path: Path) -> None:
    """DESK-20, tileWin widget API 2: every machine listed, the one shown ticked; a choice stays."""
    _node_status(tmp_path, "anvil", True)
    _node_status(tmp_path, "forge", False)
    assert _menu(harness, tmp_path, "source=anvil") == ["anvil\t0\t1", "forge\t1\t0"]
    after = _menu(harness, tmp_path, "source=anvil", choose=1)
    assert after == ["anvil\t0\t0", "forge\t1\t1"]
    picked = tmp_path / ".config/wraithdock/widgets/wraithdock-status"
    assert picked.read_text() == "forge\n"
    assert _menu(harness, tmp_path, "source=anvil") == ["anvil\t0\t0", "forge\t1\t1"]
    assert _menu(harness, tmp_path, "mode=compact;source=all") == []  # it shows them all


def test_a_click_on_the_compact_card_opens_the_machine_under_it(
    harness: Path, tmp_path: Path
) -> None:
    _node_status(tmp_path, "anvil", True)
    _node_status(tmp_path, "forge", False)
    _draw(harness, tmp_path, tmp_path / "c1.png", (5, 5), "mode=compact", clicks=1,
          click_at=(100, 20))  # fmt: skip
    _draw(harness, tmp_path, tmp_path / "c2.png", (5, 5), "mode=compact", clicks=1,
          click_at=(100, 580))  # fmt: skip
    assert _commands(tmp_path) == ["exec tanksmanager --remote wd-anvil",
                                   "exec tanksmanager --remote wd-forge"]  # fmt: skip


def test_the_compact_card_lists_every_machine_with_a_line_a_resource(
    harness: Path, tmp_path: Path
) -> None:
    net = desktop.Net(True, ("192.168.0.10",))
    here = desktop.header("desk", net, ["OS: Arch"], (), node=False)
    panel.publish(tmp_path / "wraithdock/status", panel.snapshot(here, _rows()))
    _node_status(tmp_path, "anvil", True)
    locked = registry.Node(id="f", name="forge", client_id="c", state="locked")
    panel.publish(tmp_path / "wraithdock/status.d/forge", status.placeholder(locked))
    # a card of 3 x 4 cells: the three machines' dots down its left edge. Its nine lines (four
    # resources each, one for the locked node) share what the card has beyond the design's 268
    line = 18 + (400 - 268) / 9
    block = 26 + 4 * line + 6  # a head, four resources, a gap
    compact = "mode=compact;source=all"
    dots = [_draw(harness, tmp_path, tmp_path / f"c{y}.png", (16, round(y)), compact,
                  size=(300, 400)) for y in (21, 21 + block, 21 + 2 * block)]  # fmt: skip
    assert (tmp_path / "wraithdock/want/all").exists()
    assert dots[0][1] > dots[0][0] and dots[1][1] > dots[1][0]  # desk and anvil: online
    assert dots[2][0] > dots[2][1]  # forge: locked, red


WALLPAPER = (51, 115, 204)  # the harness's desktop behind the card


@pytest.mark.parametrize(
    ("size", "options"),
    [
        ((400, 300), ""),  # 4 x 3 cells: the panel without its small lines
        ((800, 300), ""),  # wide: the graphs widen
        ((500, 1000), ""),  # tall: the graphs grow taller
        ((600, 400), "mode=compact;source=all"),
    ],
)
def test_the_card_fills_whatever_size_it_is_given(
    harness: Path, tmp_path: Path, size: tuple[int, int], options: str
) -> None:
    """DESK-20: the card is laid out for its size, not the design scaled into a corner of it."""
    _node_status(tmp_path, "anvil", True)
    _node_status(tmp_path, "forge", True)
    width, height = size
    inside = [(width - 20, height // 2), (width // 2, height - 20), (20, height - 20)]
    for x, y in inside:
        pixel = _draw(harness, tmp_path, tmp_path / "fill.png", (x, y), options, size=size)
        assert pixel != WALLPAPER, (size, x, y)


def test_a_small_full_card_stays_the_panel(harness: Path, tmp_path: Path) -> None:
    """DESK-20: a 4 x 3 card is still the panel with its graphs, not the compact list: its head
    is the green band across the card, not a dot beside a name."""
    _node_status(tmp_path, "anvil", True)
    head = _draw(harness, tmp_path, tmp_path / "small.png", (200, 20), size=(400, 300))
    assert head[1] > head[0] + 30 and head[1] > head[2] + 30  # green, across the middle


@pytest.mark.parametrize("legacy", [False, True])
def test_small_cards_show_the_metrics_in_the_label_column(
    harness: Path, tmp_path: Path, legacy: bool
) -> None:
    cpu, mem, disk, net = _rows()
    cpu.detail, cpu.extra = "user 49% · kernel 1%", ("62 °C · 2.4 GHz",)
    mem.detail, mem.extra = "1.3 GiB of 15.3 GiB", ("cache 6.3 GiB", "zram 0.0 · swap 0.0 GiB")
    net.detail, net.extra = "in 1 KB/s", ("out 1 KB/s", "Wi-Fi 300 Mbit/s")
    gpu = panel.Row(
        "gpu-card1", "GPU", panel.PERCENT, panel.COLORS["gpu"], subtitle="Intel UHD 770"
    )
    memory_facts = ("15.3 GiB", "zram 0.0", "swap 0.0 GiB")
    cpu_name: tuple[str, ...] = ()
    if not legacy:
        memory_facts = ("16 GiB", "zram 0/8 GiB", "swap 0/16 GiB")
        cpu_name = ("Intel Core i5-13500T",)
        cpu.inline = (*cpu_name, "62 °C", "2.4 GHz")
        mem.inline = memory_facts
        net.inline = ("300 Mbit/s",)
        gpu.inline = (gpu.subtitle,)
    header = panel.Header(True, "forge is online", ("Find it on the LAN",), "forge")
    panel.publish(
        tmp_path / "wraithdock/status", panel.snapshot(header, (cpu, mem, disk, net, gpu))
    )
    result = subprocess.run(
        [str(harness), str(tmp_path / "stats.png"), "400", "300", "20", "20"],
        env=os.environ | {"XDG_RUNTIME_DIR": str(tmp_path), "HARNESS_TRACE_TEXT": "1"},
        capture_output=True,
        check=True,
        text=True,
    )
    labels = [line.split("\t", 2) for line in result.stderr.splitlines()]
    for metric in (*cpu_name, "62 °C", "2.4 GHz", *memory_facts, "300 Mbit/s", "Intel UHD 770"):
        assert any(14 < float(x) < 154 and metric in text for x, _, text in labels), metric
