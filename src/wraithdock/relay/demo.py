"""Screenshot demos of the relay's window states (PRD-06 DESK-18, checklist 5.10).

A real GTK window with fixed content stands in for a remote app; its picture then goes through
the relay's own painting (`xpra_6.paint_box`, `overlay_lines`,
`attachments.placeholder_lines`), so the screenshot shows what a user sees, without Xpra or a
node. Fixed clock and time zone: the same image on every run.

- `disconnected`: a window frozen during an outage (RLY-01/02).
- `reconciled`: after the reconnect, side by side: a window live again, one Ended because the
  display restarted (RLY-06), and a placeholder after a client reboot (RLY-08).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from wraithdock.client import attachments
from wraithdock.relay import xpra_6

SCENARIOS = ("disconnected", "reconciled")
NODE = "wd-hawk-test"
NOW = 1_765_000_000.0  # a fixed wall clock: 2025-12-06 05:46:40 UTC
CODE = '''import asyncio
from pathlib import Path


async def build(target: Path) -> int:
    """Compile, then run the test suite."""
    proc = await asyncio.create_subprocess_exec(
        "make", "-C", str(target), "check",
    )
    return await proc.wait()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(build(Path("."))))
'''


def _gtk() -> Any:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gtk

    return Gtk


def app_picture(title: str, width: int = 560, height: int = 340) -> Any:
    """The stand-in remote app, rendered by GTK into a cairo surface."""
    import cairo

    gtk = _gtk()
    from gi.repository import Gdk

    win = gtk.OffscreenWindow()
    box = gtk.Box(orientation=gtk.Orientation.VERTICAL)
    bar = gtk.Label(label=title, xalign=0, margin=6)
    view = gtk.TextView(editable=False, cursor_visible=False, left_margin=12, top_margin=8)
    view.get_buffer().set_text(CODE)
    css = gtk.CssProvider()
    css.load_from_data(
        b"textview, textview text { background: #fdf6e3; color: #073642; "
        b"font-family: 'DejaVu Sans Mono'; font-size: 10pt; } "
        b"label { background: #268bd2; color: #fff; font-weight: bold; }"
    )
    for widget in (view, bar):
        widget.get_style_context().add_provider(css, gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    box.pack_start(bar, False, False, 0)
    box.pack_start(view, True, True, 0)
    win.add(box)
    win.set_size_request(width, height)
    win.show_all()
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        while gtk.events_pending():
            gtk.main_iteration_do(False)
        time.sleep(0.02)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    context = cairo.Context(surface)
    Gdk.cairo_set_source_pixbuf(context, win.get_pixbuf(), 0, 0)
    context.paint()
    win.destroy()
    return surface


def frozen(surface: Any, lines: list[str]) -> Any:
    import cairo

    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, surface.get_width(), surface.get_height())
    context = cairo.Context(out)
    context.set_source_surface(surface, 0, 0)
    context.paint()
    xpra_6.paint_box(context, out.get_width(), out.get_height(), lines)
    return out


def placeholder(width: int, height: int, lines: list[str]) -> Any:
    """What the relay paints for a stored window it has no picture of (RLY-08)."""
    import cairo

    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    context = cairo.Context(out)
    context.set_source_rgb(0.32, 0.32, 0.32)
    context.paint()
    xpra_6.paint_box(context, width, height, lines)
    return out


def strip(panels: list[tuple[Any, str]]) -> Any:
    """Panels side by side on a desktop-grey background, each captioned below."""
    import cairo

    gap, caption = 24, 34
    width = sum(p.get_width() for p, _ in panels) + gap * (len(panels) + 1)
    height = max(p.get_height() for p, _ in panels) + gap * 2 + caption
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    context = cairo.Context(out)
    context.set_source_rgb(0.17, 0.19, 0.22)
    context.paint()
    x = gap
    context.select_font_face("sans-serif", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
    context.set_font_size(15)
    for panel, text in panels:
        context.set_source_surface(panel, x, gap)
        context.paint()
        context.set_source_rgb(0.9, 0.9, 0.9)
        context.move_to(x, gap + panel.get_height() + 24)
        context.show_text(text)
        x += panel.get_width() + gap
    return out


def render(scenario: str) -> Any:
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; one of {', '.join(SCENARIOS)}")
    os.environ["TZ"] = "UTC"
    time.tzset()
    state = xpra_6.State(node=NODE, last_live=NOW - 42, lost=NOW - 40, reason="connection lost",
                         retry_at=NOW + 7)  # fmt: skip
    editor = app_picture(f"build.py - editor on {NODE}")
    if scenario == "disconnected":
        return frozen(editor, xpra_6.overlay_lines(state, NOW, "build.py - editor"))
    notes = xpra_6.overlay_lines(state, NOW, "notes.md - editor", ended=True)
    ended = frozen(app_picture(f"notes.md - editor on {NODE}"), notes)
    lines = attachments.placeholder_lines(NODE, "todo.md - editor", NOW - 3600 * 9)
    return strip(
        [
            (editor, "live again: the same window"),
            (ended, "Ended: the display restarted"),
            (
                placeholder(editor.get_width(), editor.get_height(), lines),
                "placeholder after a reboot",
            ),
        ]
    )


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wraithdock-relay-demo", description=__doc__)
    p.add_argument("--screenshot-demo", metavar="SCENARIO:FILE.png", required=True)
    args = p.parse_args(argv)
    scenario, _, out = args.screenshot_demo.partition(":")
    output = Path(out or f"{scenario}.png")
    output.parent.mkdir(parents=True, exist_ok=True)
    render(scenario).write_to_png(str(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
