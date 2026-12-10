"""The embedded terminal (PRD-06 DESK-15): a VTE window around the same supervised bridge
(`wraithdock attach`) the external emulators run, for desktops whose emulator cannot show the
outage. The bridge titles the window `<node> (offline)` while it waits; the window then turns grey
and back to its colours when the session returns. Chosen with the terminal setting `vte`.
"""

from __future__ import annotations

import sys
from typing import Any

OFFLINE = " (offline)"


def grey(red: float, green: float, blue: float) -> tuple[float, float, float]:
    """Rec. 709 luma, dimmed: the colour of a surface that does not take input right now."""
    luma = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    dim = luma * 0.6
    return dim, dim, dim


def offline(title: str) -> bool:
    return title.endswith(OFFLINE)


def main(argv: list[str]) -> int:  # pragma: no cover - needs a display; grey() and offline() are
    import gi  # tested, the window is glue

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("Vte", "2.91")
    from gi.repository import Gdk, GLib, Gtk, Vte

    node_id, session = argv[0], (argv[1] if len(argv) > 1 else "main")
    win = Gtk.Window(title="WraithDock")
    term = Vte.Terminal()
    win.add(term)
    win.set_default_size(960, 600)
    base = [Gdk.RGBA() for _ in range(16)]
    for n, rgba in enumerate(base):
        rgba.parse(f"#{(n & 1) * 0xAA:02x}{(n >> 1 & 1) * 0xAA:02x}{(n >> 2 & 1) * 0xAA:02x}")
    fg, bg = Gdk.RGBA(0.86, 0.86, 0.86, 1), Gdk.RGBA(0.08, 0.08, 0.08, 1)

    def paint(dim: bool) -> None:
        def tone(c: Any) -> Any:
            return Gdk.RGBA(*grey(c.red, c.green, c.blue), 1) if dim else c

        term.set_colors(tone(fg), tone(bg), [tone(c) for c in base])

    def titled(*_: object) -> None:
        title = term.get_window_title() or "WraithDock"
        win.set_title(title)
        paint(offline(title))

    term.connect("window-title-changed", titled)
    term.connect("child-exited", lambda *_: Gtk.main_quit())
    win.connect("destroy", lambda *_: Gtk.main_quit())
    paint(False)
    bridge = [sys.executable, "-m", "wraithdock.client.cli", "attach", "--node-id", node_id]
    term.spawn_async(
        Vte.PtyFlags.DEFAULT, None, [*bridge, "--session", session], None,
        GLib.SpawnFlags.DEFAULT, None, None, -1, None, None,
    )  # fmt: skip
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
