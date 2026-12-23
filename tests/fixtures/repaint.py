"""Two frames for one window of the real Xpra client, the second arriving while the first is being
painted (RLY-13): `repaint.py stock|relay` prints the frames whose pixels got onto the window."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

from gi.repository import GLib
from xpra.client.gui.window_base import ClientWindowBase
from xpra.util.objects import typedict

from wraithdock.relay.xpra_6 import redrawn_once_painted

FRAMES = {"first": (0, 0, 800, 200), "second": (0, 200, 800, 200)}


class Backing:
    """Paints when told to, as a decoder that takes its time does."""

    draw_needs_refresh, repaint_all = True, False

    def __init__(self) -> None:
        self.waiting: list[tuple[tuple[int, ...], list[Any]]] = []
        self.painted: set[tuple[int, ...]] = set()

    def draw_region(self, *args: Any) -> None:
        self.waiting.append((args[:4], args[8]))

    def paint_next(self) -> None:
        region, callbacks = self.waiting.pop(0)
        self.painted.add(region)
        for callback in callbacks:
            callback(True)


class Window(ClientWindowBase):  # type: ignore[misc]
    def __init__(self) -> None:
        self.wid, self.window_offset = 1, None
        self.pending_refresh: list[tuple[int, ...]] = []
        self._xscale = self._yscale = 1
        self._client = SimpleNamespace(srect=lambda *rect: rect)
        self._backing = Backing()
        self.shown: set[tuple[int, ...]] = set()

    def __repr__(self) -> str:
        return "Window"

    def repaint(self, *region: int) -> None:
        self.shown |= {region} & self._backing.painted


def main(client: str) -> None:
    if client == "relay":
        ClientWindowBase.draw_region = redrawn_once_painted(ClientWindowBase.draw_region)
    window = Window()
    for region in FRAMES.values():
        window.draw_region(*region, "webp", b"", 0, typedict(), [])
    for _ in FRAMES:
        window._backing.paint_next()
        while GLib.MainContext.default().iteration(False):
            pass
    print(*(name for name, region in FRAMES.items() if region in window.shown))


if __name__ == "__main__":
    main(sys.argv[1])
