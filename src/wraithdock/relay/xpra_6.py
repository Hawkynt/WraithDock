"""Relay for the Xpra 6 client (PRD-07): windows that outlive their transport.

`python -m wraithdock.relay.xpra_6 <xpra attach arguments>` runs the stock `xpra attach` with a few
methods of its GTK client wrapped, per the M0 decision (docs/spikes/m0-transport.md): one client
process per node display that never quits on a lost connection and swaps its transport instead.

- RLY-01: a lost connection, a failed reconnect or a server-side shutdown takes the client offline
  instead of quitting, so every window object keeps its last frame.
- RLY-02: offline, stale and ended windows are painted desaturated and dimmed with an overlay:
  node, "last live HH:MM:SS", the reason and the reconnect countdown.
- RLY-03/04: while not live, input, clipboard, file transfer, close and configure packets are
  dropped where they are sent; nothing is queued, and packets queued at the moment of loss are
  discarded. Held keys are released by the Xpra server when its last client goes (upstream).
- RLY-05: a reconnect is a new protocol into the same client. Re-announced windows reuse their
  local window (metadata and geometry updated, mapped again); at `startup-complete` the windows
  the server no longer has are closed; each window stays greyed until its first new frame.
- RLY-06: windows are keyed by the server's session uuid (the display instance) plus the window
  ID: a different uuid marks every old window Ended; they are never mapped onto new ones.

This module extends Xpra, which is GPL-2.0-or-later, and is distributed under the GPL with it;
see THIRD-PARTY-NOTICE.Xpra.txt beside it.
"""

from __future__ import annotations

import random
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from wraithdock.client import attachments
from wraithdock.client.machine import backoff

# Packets that act on the remote session; never sent while not live, never queued (RLY-03/04).
BLOCKED = frozenset(
    {
        "key-action", "key-repeat", "button-action", "pointer-button", "pointer-position",
        "pointer", "wheel-motion", "close-window", "configure-window", "focus", "buffer-refresh",
        "send-file", "send-file-chunk", "ack-file-chunk", "open-url",
    }
)  # fmt: skip
BLOCKED_PREFIXES = ("clipboard-", "file-")
# Server-side disconnects that end this session for good (manual detach, RLY-12); every other
# disconnect is an outage to ride out.
FINAL = frozenset({"detach request", "new client", "client request", "client exit", "done"})
IN_FLIGHT = float("inf")  # retry_at while a reconnect attempt runs
# Every Xpra 6.4 client method that puts a packet on the queues the protocol drains: `send` and
# `send_now`, `send_positional` (clicks, wheel) and `send_mouse_position` (pointer motion), which
# append to the queues themselves. Each is gated by `blocked`: input made while offline would
# otherwise wait there and go out first on the next connection, ahead of its hello.
GATED = ("send", "send_now", "send_positional", "send_mouse_position")


@dataclass
class State:
    """One per client process, which serves one node display (RLY-07)."""

    node: str = ""
    node_id: str = ""  # names the attachment files; empty in a bare `python -m` run
    live: bool = False
    started: bool = False  # reached startup-complete once: from then on nothing quits on loss
    reason: str = ""
    last_live: float = 0.0  # wall clock of the last frame received (AC-6)
    retry_at: float = 0.0
    attempt: int = 0
    instance: str = ""  # the server session uuid: the display instance (RLY-06)
    handshaking: bool = False  # a reconnect sent its hello and waits for the server's
    seen: set[int] = field(default_factory=set)
    ticking: bool = False
    reported: int = -1  # the frozen-frame bytes last reported to the other relays (RLY-09)
    saved: list[attachments.Window] = field(default_factory=list)
    rng: random.Random = field(default_factory=random.SystemRandom)


def blocked(packet_type: str, live: bool, handshaking: bool = False) -> bool:
    """Before the server's hello only our hello may go: a server drops a connection whose first
    packet is anything else (such as the remote logging the first session switched on)."""
    if handshaking:
        return packet_type != "hello"
    return not live and (packet_type in BLOCKED or packet_type.startswith(BLOCKED_PREFIXES))


def overlay_lines(
    state: State, now: float, ended: bool = False, evicted: bool = False
) -> list[str]:
    """The text over a frozen window (RLY-02); `now` and the times are wall-clock seconds."""
    last = time.strftime("%H:%M:%S", time.localtime(state.last_live)) if state.last_live else "-"
    lines = [state.node or "node", f"last live {last}"]
    if evicted:  # RLY-09
        lines.append("picture dropped to keep memory in bounds")
    if ended:
        return [
            *lines,
            "Ended: the display restarted",
            "close this window; relaunch from WraithDock",
        ]
    if state.live:
        return [*lines, "reconnected, waiting for the current picture"]
    pending = state.retry_at - now
    wait = round(pending) if pending != IN_FLIGHT and pending > 0 else 0
    return [
        *lines,
        state.reason or "connection lost",
        f"reconnecting in {wait} s" if wait else "reconnecting…",
        "input is paused, nothing queued",
    ]


REASONS = {
    "CONNECTION_LOST": "connection lost",
    "CONNECTION_FAILED": "node not reachable",
    "AUTHENTICATION_FAILED": "login refused (certificate?)",
    "PACKET_FAILURE": "connection broken",
}


def reason_text(exit_name: str) -> str:
    return REASONS.get(exit_name, exit_name.replace("_", " ").lower())


def keeps_offline(reason: str) -> bool:
    return reason not in FINAL


def chosen_exit(code: int) -> bool:
    """OK, or a signal (Xpra quits with 128 + signum): the relay is meant to end."""
    return code == 0 or code >= 128


def user_detach(code: int, reason: str) -> bool:
    """The tray's Disconnect, not a logout or a stopped service: suspend reattach (RLY-12)."""
    return code == 0 and reason == "client exit"


def snapshot(
    windows: list[tuple[int, str, tuple[int, int], tuple[int, int]]],
) -> list[attachments.Window]:
    """(wid, title, position, size) of the shown windows, as the placeholders will need them."""
    return [attachments.Window(wid, title, x, y, w, h) for wid, title, (x, y), (w, h) in windows]


# -- the hooks -----------------------------------------------------------------------------------


def install(state: State) -> None:  # pragma: no cover - runs inside Xpra; tests/test_relay_lab.py
    """Hooks Xpra's client factory: Xpra refuses to start once anything else imported GTK, so the
    client class is patched only after Xpra built it, and its packet handlers bound again."""
    from xpra.scripts import main as xpra_main

    make, connect = xpra_main.make_client, xpra_main.connect_to_server

    def remember(app: Any, display_desc: dict[str, Any], opts: Any) -> None:
        app._relay_connect = (display_desc, opts)
        connect(app, display_desc, opts)

    def make_client(opts: Any) -> Any:
        app = make(opts)
        patch(state, app, connect)
        app.init_packet_handlers()
        return app

    xpra_main.connect_to_server = remember
    xpra_main.make_client = make_client


def patch(state: State, app: Any, connect: Callable[..., None]) -> None:  # pragma: no cover
    import cairo
    from gi.repository import GLib, Gtk
    from xpra.client.gtk3 import cairo_backing_base

    from wraithdock.client import settings

    config = settings.load()
    mib = 1024 * 1024

    cls: Any = type(app)
    original: dict[str, Callable[..., Any]] = {
        name: getattr(cls, name)
        for name in (
            "quit", "server_disconnect", *GATED, "_process_hello",
            "_process_new_common", "_process_startup_complete", "_process_draw",
            "window_close_event", "disconnect_and_quit",
        )
    }  # fmt: skip
    ended: dict[int, Any] = {}  # local windows of a display instance that is gone
    placeholders: list[Any] = []  # RLY-08: stored windows while the node was never reached

    def save(client: Any) -> None:
        """The shown windows, for the placeholders after a client reboot (RLY-08)."""
        shown = [
            (wid, str(w.get_title() or ""), tuple(w.get_position()), tuple(w.get_size()))
            for wid, w in client._id_to_window.items()
            if not w.is_tray()
        ]
        now = snapshot(shown)
        if now != state.saved:
            state.saved = now
            attachments.save_windows(state.node_id, now)

    def show_placeholders() -> bool:
        if placeholders:
            return True
        stored = attachments.load_windows(state.node_id) if state.node_id else []
        try:
            since = attachments.windows_path(state.node_id).stat().st_mtime if stored else 0.0
        except OSError:
            since = 0.0
        for item in stored:
            window = Gtk.Window(title=f"{item.title} (offline)")
            window.set_default_size(item.w, item.h)
            window.move(item.x, item.y)
            area = Gtk.DrawingArea()

            def draw(widget: Any, context: Any, wid: int = item.wid) -> bool:
                wait = state.retry_at - time.time()
                lines = attachments.placeholder_lines(
                    state.node, since, round(wait) if wait != IN_FLIGHT and wait > 0 else 0
                )
                size = widget.get_allocation()
                context.set_source_rgb(0.32, 0.32, 0.32)
                context.paint()
                paint_picture(context, attachments.preview(state.node_id, wid), *size_of(size))
                paint_text(context, size.width, lines)
                return False

            def closed(window: Any, *_: object) -> bool:
                placeholders.remove(window)  # no remote window to ask: it just goes
                return False

            area.connect("draw", draw)
            window.connect("delete-event", closed)
            window.add(area)
            window.show_all()
            placeholders.append(window)
        return bool(placeholders)

    def evict(client: Any) -> None:
        """RLY-09: frozen frames past the caps go, oldest first; the window stays, grey."""
        held = []
        if not state.live:
            for wid, window in [*client._id_to_window.items(), *ended.items()]:
                backing = window._backing
                if backing and backing._backing and not getattr(backing, "_relay_evicted", False):
                    w, h = backing.size
                    held.append((wid, w * h * 4, getattr(backing, "_relay_drawn", 0.0)))
        others = attachments.others_memory(state.node_id)
        caps = config.frame_cap_node * mib, config.frame_cap_total * mib
        gone = set(attachments.evictions(held, caps[0], others, caps[1]))
        windows = {**client._id_to_window, **ended}
        for wid in gone:
            backing = windows[wid]._backing
            if config.preview_cache:  # RLY-10, opt-in: a small copy survives on disk
                attachments.save_preview(state.node_id, wid, small_png(backing._backing))
            backing._backing.finish()
            backing._backing = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
            backing._relay_evicted = True
            windows[wid].redraw()
        kept = sum(n for w, n, _ in held if w not in gone)
        if kept != state.reported:
            state.reported = kept
            attachments.report_memory(state.node_id, kept)

    def drop_placeholders() -> None:
        while placeholders:
            placeholders.pop().destroy()

    def redraw(client: Any) -> None:
        for window in [*client._id_to_window.values(), *ended.values()]:
            if not window.is_tray():
                window.redraw()
        for window in placeholders:
            window.queue_draw()

    def tick(client: Any) -> bool:
        """Once a second for the life of the process: overlays, countdown, reconnect."""
        if not state.live or ended or any(stale(w) for w in client._id_to_window.values()):
            redraw(client)
        if state.live and state.node_id:
            save(client)
        if state.node_id:
            evict(client)
        if not state.live and client._protocol is None and time.time() >= state.retry_at:
            state.retry_at = IN_FLIGHT  # one attempt at a time; its failure reschedules
            state.seen.clear()
            state.handshaking = True
            client._on_handshake = []  # Xpra sets it to None after the first handshake
            drop_queued(client)  # nothing but the hello opens the new connection
            connect(client, *client._relay_connect)
        return True

    def stale(window: Any) -> bool:
        backing = window._backing
        return bool(backing and getattr(backing, "_relay_stale", False))

    def go_offline(client: Any, reason: str) -> None:
        was_live, state.live, state.handshaking = state.live, False, False
        state.last_live = state.last_live or time.time()
        state.reason = reason
        state.attempt += 1
        state.retry_at = time.time() + backoff(state.attempt, state.rng)
        drop_queued(client)
        protocol, client._protocol = client._protocol, None
        if protocol:
            protocol.close()
        for window in client._id_to_window.values():
            if window._backing:
                window._backing._relay_stale = True
        if was_live:
            redraw(client)

    def quit(client: Any, exit_code: Any = 0) -> None:
        if chosen_exit(int(exit_code or 0)) or not (state.started or show_placeholders()):
            original["quit"](client, exit_code)  # a chosen exit, or nothing to keep on screen
            return
        if not state.ticking:  # the first session never came: placeholders wait for it
            state.ticking = True
            GLib.timeout_add(1000, tick, client)
        waiting = client._protocol is None and not state.live and state.retry_at != IN_FLIGHT
        if not waiting:  # a live session or a reconnect attempt just failed; repeats are ignored
            go_offline(client, reason_text(str(getattr(exit_code, "name", exit_code))))

    def disconnect_and_quit(client: Any, exit_code: Any, reason: Any) -> None:
        if state.node_id and user_detach(int(exit_code or 0), str(reason)):
            attachments.suspend(state.node_id)
        original["disconnect_and_quit"](client, exit_code, reason)

    def server_disconnect(client: Any, reason: str, *extra: Any) -> None:
        if state.started and keeps_offline(str(reason)):
            go_offline(client, f"the node said: {reason}")
            return
        original["server_disconnect"](client, reason, *extra)

    def send(client: Any, packet_type: str, *parts: Any) -> None:
        if not blocked(packet_type, state.live, state.handshaking):
            original["send"](client, packet_type, *parts)

    def send_now(client: Any, packet_type: str, *parts: Any) -> None:
        if not blocked(packet_type, state.live, state.handshaking):
            original["send_now"](client, packet_type, *parts)

    def send_positional(client: Any, packet_type: str, *parts: Any) -> None:
        if not blocked(packet_type, state.live, state.handshaking):
            original["send_positional"](client, packet_type, *parts)

    def send_mouse_position(client: Any, *args: Any, **kwargs: Any) -> None:
        if not blocked("pointer", state.live, state.handshaking):
            original["send_mouse_position"](client, *args, **kwargs)

    def drop_queued(client: Any) -> None:
        """Sent nowhere and never later (RLY-04): the queues and a pending pointer position."""
        client._priority_packets.clear()
        client._ordinary_packets.clear()
        client._mouse_position = client._mouse_position_pending = None

    def process_hello(client: Any, packet: Any) -> None:
        uuid = str(packet.get_dict(1).get("uuid", ""))
        if state.instance and uuid and uuid != state.instance:  # RLY-06: a new display instance
            for wid, window in list(client._id_to_window.items()):
                if window.is_tray():
                    continue
                if window._backing:
                    window._backing._relay_ended = True
                ended[wid] = window
                del client._id_to_window[wid]
                client._window_to_id.pop(window, None)
        state.instance = uuid or state.instance
        state.handshaking = False
        original["_process_hello"](client, packet)

    def process_new_common(client: Any, packet: Any, override_redirect: bool) -> Any:
        wid = packet.get_wid()
        state.seen.add(wid)
        window = client._id_to_window.get(wid)
        if window is None or not state.started:
            return original["_process_new_common"](client, packet, override_redirect)
        x, y, w, h = (packet.get_i16(2), packet.get_i16(3), packet.get_u16(4), packet.get_u16(5))
        backing = window._backing
        if backing and getattr(backing, "_relay_evicted", False):  # a full frame follows
            backing._relay_evicted = False
            backing.create_surface()
        window.update_metadata(client.cook_metadata(True, packet[6]))
        window.move_resize(
            client.sx(x), client.sy(y), max(1, client.sx(w)), max(1, client.sy(h)), -1
        )
        window.process_map_event()  # the server sends frames for mapped windows only
        return window

    def process_startup_complete(client: Any, packet: Any) -> None:
        again = state.started
        if again:  # the barrier: what was not re-announced is gone remotely (RLY-05)
            for wid, window in list(client._id_to_window.items()):
                if wid not in state.seen and not window.is_tray():
                    del client._id_to_window[wid]
                    client._window_to_id.pop(window, None)
                    client.destroy_window(wid, window)
        drop_placeholders()  # the real windows came, where the server keeps them
        state.started, state.live, state.attempt, state.reason = True, True, 0, ""
        original["_process_startup_complete"](client, packet)
        focused = getattr(client, "_focused", None)
        if again and focused:  # Xpra sends focus on a change only, and to the new session the
            client.send_focus(focused)  # kept window's is none: input would go where it raised
        if not state.ticking:
            state.ticking = True
            GLib.timeout_add(1000, tick, client)

    def process_draw(client: Any, packet: Any) -> None:
        window = client._id_to_window.get(packet.get_wid())
        if window is not None and window._backing:
            window._backing._relay_stale = False
            window._backing._relay_drawn = time.time()
        state.last_live = time.time()
        original["_process_draw"](client, packet)

    def window_close_event(client: Any, wid: int) -> None:
        if wid in ended:  # nothing remote to ask: an Ended window just goes
            ended.pop(wid).destroy()
            return
        original["window_close_event"](client, wid)

    for name, fn in (
        ("quit", quit), ("server_disconnect", server_disconnect), ("send", send),
        ("send_now", send_now), ("send_positional", send_positional),
        ("send_mouse_position", send_mouse_position), ("_process_hello", process_hello),
        ("_process_new_common", process_new_common),
        ("_process_startup_complete", process_startup_complete), ("_process_draw", process_draw),
        ("window_close_event", window_close_event), ("disconnect_and_quit", disconnect_and_quit),
    ):  # fmt: skip
        setattr(cls, name, fn)

    backing_cls: Any = cairo_backing_base.CairoBackingBase
    draw_alert = backing_cls.cairo_draw_alert
    draw_backing = backing_cls.cairo_draw_backing

    def cairo_draw_backing(backing: Any, context: Any, surface: Any) -> None:
        if not getattr(backing, "_relay_evicted", False):
            draw_backing(backing, context, surface)
            return
        context.set_source_rgb(0.32, 0.32, 0.32)
        context.paint()
        paint_picture(context, attachments.preview(state.node_id, backing.wid), *backing.size)

    backing_cls.cairo_draw_backing = cairo_draw_backing

    def cairo_draw_alert(backing: Any, context: Any) -> None:
        gone = getattr(backing, "_relay_ended", False)
        if not (gone or not state.live or getattr(backing, "_relay_stale", False)):
            draw_alert(backing, context)
            return
        w, h = backing.size
        evicted = getattr(backing, "_relay_evicted", False)
        paint_frozen(context, w, h, overlay_lines(state, time.time(), gone, evicted))

    backing_cls.cairo_draw_alert = cairo_draw_alert


PREVIEW_WIDTH = 480


def size_of(allocation: Any) -> tuple[int, int]:  # pragma: no cover - GTK
    return int(allocation.width), int(allocation.height)


def small_png(surface: Any) -> bytes:  # pragma: no cover - cairo
    """A copy at most PREVIEW_WIDTH wide, for the opt-in preview cache (RLY-10)."""
    import io

    import cairo

    w, h = surface.get_width(), surface.get_height()
    scale = min(1.0, PREVIEW_WIDTH / max(1, w))
    small = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, int(w * scale)), max(1, int(h * scale)))
    context = cairo.Context(small)
    context.scale(scale, scale)
    context.set_source_surface(surface, 0, 0)
    context.paint()
    out = io.BytesIO()
    small.write_to_png(out)
    return out.getvalue()


def paint_picture(context: Any, png: Any, width: int, height: int) -> None:  # pragma: no cover
    """A stored preview stretched over the window, if the user keeps previews (RLY-10)."""
    import cairo

    if png is None:
        return
    try:
        picture = cairo.ImageSurface.create_from_png(str(png))
    except (cairo.Error, OSError):
        return
    context.save()
    context.scale(width / max(1, picture.get_width()), height / max(1, picture.get_height()))
    context.set_source_surface(picture, 0, 0)
    context.paint()
    context.restore()


def paint_frozen(
    context: Any, width: int, height: int, lines: list[str]
) -> None:  # pragma: no cover
    """RLY-02: the last picture, desaturated and dimmed, with the overlay text over it."""
    import cairo

    context.save()
    context.set_operator(cairo.OPERATOR_HSL_SATURATION)  # grey source: zero saturation
    context.set_source_rgb(0.5, 0.5, 0.5)
    context.rectangle(0, 0, width, height)
    context.fill()
    context.set_operator(cairo.OPERATOR_OVER)
    context.set_source_rgba(0, 0, 0, 0.35)
    context.rectangle(0, 0, width, height)
    context.fill()
    paint_text(context, width, lines)
    context.restore()


def paint_text(context: Any, width: int, lines: list[str]) -> None:  # pragma: no cover - cairo
    """Shadowed white lines, shrunk to fit narrow windows, never clipped (RLY-02)."""
    import cairo

    context.select_font_face("sans-serif", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    size = 14.0
    context.set_font_size(size)
    widest = max(context.text_extents(line).x_advance for line in lines)
    if widest > width - 24:  # small windows get smaller text, never clipped text
        size = max(7.0, size * (width - 24) / widest)
        context.set_font_size(size)
    step = size * 1.4
    widest = max(context.text_extents(line).x_advance for line in lines)
    context.set_source_rgba(0.08, 0.08, 0.08, 0.78)  # a panel: legible over any picture
    context.rectangle(6, 6, min(width - 12, widest + 12), step * len(lines) + size * 0.7)
    context.fill()
    for n, line in enumerate(lines):
        context.set_source_rgb(1, 1, 1) if n else context.set_source_rgb(1, 0.85, 0.4)
        context.move_to(12, 8 + step * (n + 1) - size * 0.25)
        context.show_text(line)


def attach_argv(argv: list[str]) -> list[str]:
    """`xpra attach` for the relay: reconnecting is the relay's own job (RLY-04), and the windows
    draw through the cairo backing, the one the frozen picture is painted on (RLY-02); Xpra's
    OpenGL backing, taken wherever GLX works, bypasses it."""
    return ["xpra", "attach", "--reconnect=no", "--opengl=no", *argv]


def main(argv: list[str]) -> int:  # pragma: no cover - the process the client service starts
    """`<xpra attach arguments>`; the node name for the overlay comes from WRAITHDOCK_NODE."""
    import os

    from xpra.scripts.main import main as xpra

    node_id = os.environ.get("WRAITHDOCK_NODE_ID", "")
    if node_id:  # `wraithdock disconnect` finds this process by it (RLY-12)
        attachments.record_pid(node_id, os.getpid())
    install(State(node=os.environ.get("WRAITHDOCK_NODE", ""), node_id=node_id))
    return int(xpra("xpra", attach_argv(argv)) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
