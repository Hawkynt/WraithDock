"""The tileWin code widget, compiled as the taskbar compiles it and drawn on a desktop card."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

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
    """The widget and a stand-in for the taskbar, with tileWin's own header (v1.14)."""
    cc, *cairo = _toolchain()
    out = tmp_path_factory.mktemp("widget") / "harness"
    widget = ROOT / "src/wraithdock/node/tilewin/wraithdock-status.c"
    subprocess.run(
        [cc, "-std=gnu17", "-O2", "-Wall", "-Werror", "-I", str(ROOT / "Vendored/tileWin"),
         "-o", str(out), str(widget), str(ROOT / "tests/data/status_widget_harness.c"),
         *cairo, "-lm"],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    return out


def _draw(harness: Path, runtime: Path, png: Path, at: tuple[int, int]) -> tuple[int, ...]:
    done = subprocess.run(
        [str(harness), str(png), "500", "600", str(at[0]), str(at[1])],
        env={**os.environ, "XDG_RUNTIME_DIR": str(runtime)},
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
