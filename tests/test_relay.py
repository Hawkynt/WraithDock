"""Relay policy without Xpra (PRD-07): what is blocked, what the overlay says, what ends."""

from __future__ import annotations

import time
from collections.abc import Callable

from wraithdock.relay import xpra_6
from wraithdock.relay.xpra_6 import State


def test_only_input_is_blocked_and_only_while_not_live() -> None:
    for packet in ("key-action", "button-action", "pointer-position", "close-window",
                   "clipboard-token", "file-send", "configure-window"):  # fmt: skip
        assert xpra_6.blocked(packet, live=False) and not xpra_6.blocked(packet, live=True)
    assert not xpra_6.blocked("map-window", live=False)  # reconciling needs it
    assert not xpra_6.blocked("damage-sequence", live=False)


def test_a_reconnect_sends_its_hello_first_and_nothing_else() -> None:
    assert not xpra_6.blocked("hello", live=False, handshaking=True)
    assert xpra_6.blocked("logging", live=False, handshaking=True)
    assert xpra_6.blocked("map-window", live=False, handshaking=True)


def test_clicks_and_pointer_motion_are_gated_like_every_other_send() -> None:
    """Xpra queues clicks (send_positional) and pointer motion (send_mouse_position) without
    going through send: ungated, input made offline went out first on the next connection, and
    the server dropped that connection before its hello (RLY-03/04)."""
    assert set(xpra_6.GATED) >= {"send", "send_now", "send_positional", "send_mouse_position"}
    assert xpra_6.blocked("pointer-button", live=False) and xpra_6.blocked("pointer", live=False)
    assert xpra_6.blocked("pointer-button", live=False, handshaking=True)


def test_a_lost_window_says_what_it_is_where_from_when_lost_and_that_it_comes_back() -> None:
    """RLY-02: one still box: no countdown, nothing that changes while nothing happens."""
    now = time.time()
    state = State(node="forge", last_live=now - 90, lost=now - 60, reason="connection lost",
                  retry_at=now + 7)  # fmt: skip
    lines = xpra_6.overlay_lines(state, now, "Blender")
    assert lines[:2] == ["Blender", "from forge"]
    lost = time.strftime("%H:%M", time.localtime(now - 60))
    assert f"Connection lost at {lost}" in lines
    assert "Reconnects by itself when the connection is back" in lines
    assert not any(c.isdigit() for c in "".join(lines).replace(lost, ""))  # no countdown
    state.retry_at = xpra_6.IN_FLIGHT
    assert xpra_6.overlay_lines(state, now + 30, "Blender") == lines  # still: nothing moves
    state.reason = "node not reachable"
    assert f"Connection lost at {lost}: node not reachable" in xpra_6.overlay_lines(state, now)
    assert xpra_6.overlay_lines(state, now)[0] == "A window"  # no title known


def test_a_window_lost_on_another_day_says_the_day_and_an_ended_one_says_to_close_it() -> None:
    now = time.time()
    state = State(node="forge", lost=now - 3 * 86400)
    day = time.strftime("%d %b %H:%M", time.localtime(now - 3 * 86400))
    assert f"Connection lost on {day}" in xpra_6.overlay_lines(state, now, "Editor")
    ended = xpra_6.overlay_lines(state, now, "Editor", ended=True)
    assert ended[:2] == ["Editor", "from forge"] and any("start the app again" in x for x in ended)
    assert not any("Reconnects" in x for x in ended)


def test_a_node_that_stops_answering_says_since_when_and_a_reconnected_one_waits() -> None:
    now = time.time()
    state = State(node="forge", live=True)
    since = time.strftime("%H:%M", time.localtime(now - 20))
    lines = xpra_6.overlay_lines(state, now, "Editor", silent=now - 20)
    assert f"Not answering since {since}" in lines and lines[1] == "from forge"
    assert any("current picture" in x for x in xpra_6.overlay_lines(state, now, "Editor"))


def test_manual_detach_is_final_and_server_restarts_are_outages() -> None:
    assert not xpra_6.keeps_offline("detach request")  # RLY-12: no auto-reattach
    assert not xpra_6.keeps_offline("new client")
    assert xpra_6.keeps_offline("server shutdown") and xpra_6.keeps_offline("server upgrade")
    assert xpra_6.reason_text("CONNECTION_FAILED") == "node not reachable"


def test_signals_and_ok_are_chosen_exits_failures_are_not() -> None:
    """`wraithdock disconnect` ends the relay with SIGTERM, which Xpra reports as 128 + 15."""
    assert xpra_6.chosen_exit(0) and xpra_6.chosen_exit(128 + 15) and xpra_6.chosen_exit(130)
    assert not xpra_6.chosen_exit(1) and not xpra_6.chosen_exit(9)  # CONNECTION_LOST, ...


def test_only_the_tray_disconnect_is_a_manual_detach() -> None:
    assert xpra_6.user_detach(0, "client exit")
    assert not xpra_6.user_detach(0, "exit on signal SIGTERM")  # logout, service stop
    assert not xpra_6.user_detach(1, "client exit")


def test_window_snapshots_change_only_when_windows_do() -> None:
    a = xpra_6.snapshot([(3, "editor", (10, 20), (640, 480))])
    assert a == xpra_6.snapshot([(3, "editor", (10, 20), (640, 480))])
    assert a != xpra_6.snapshot([(3, "editor", (11, 20), (640, 480))])
    assert a[0].title == "editor" and a[0].w == 640


def test_an_evicted_window_says_why_it_has_no_picture() -> None:
    state = State(node="forge", reason="connection lost")
    lines = xpra_6.overlay_lines(state, time.time(), evicted=True)
    assert any("memory" in line for line in lines)
    assert not any("memory" in line for line in xpra_6.overlay_lines(state, time.time()))


def test_the_demo_knows_its_scenarios_only() -> None:
    import pytest

    from wraithdock.relay import demo

    with pytest.raises(ValueError, match="unknown scenario"):
        demo.render("nonsense")


def test_the_relay_draws_with_the_backing_it_paints_frozen_windows_on() -> None:
    """RLY-02: the frozen picture is painted through Xpra's cairo backing. Where the desktop
    offers GLX (GNOME's Xwayland does) Xpra picks its OpenGL backing instead, which none of those
    hooks reach, and the frozen window stayed the live picture."""
    argv = xpra_6.attach_argv(["ssh://node/100", "--splash=no"])
    assert argv[:2] == ["xpra", "attach"] and "--opengl=no" in argv
    assert argv[-2:] == ["ssh://node/100", "--splash=no"]


def test_the_relay_shares_the_display_with_other_clients() -> None:
    """Multiple clients attached to the same node share its windows instead of kicking each other
    off with `new client`."""
    argv = xpra_6.attach_argv(["ssh://node/100", "--splash=no"])
    assert "--sharing=yes" in argv


class XpraWindow:
    """The contract of Xpra 6.4's ClientWindowBase: `draw_region` runs on the draw thread and notes
    the region before its pixels are decoded; the paint callbacks run later, on the UI thread, and
    the last one redraws every region noted so far."""

    def __init__(self) -> None:
        self.pending_refresh: list[tuple[int, int, int, int]] = []
        self.painted: set[tuple[int, int, int, int]] = set()
        self.shown: set[tuple[int, int, int, int]] = set()

    def draw_region(
        self, x: int, y: int, width: int, height: int, coding: str, img_data: bytes,
        rowstride: int, options: dict[str, int], callbacks: list[Callable[..., None]],
    ) -> None:  # fmt: skip
        self.pending_refresh.append((x, y, width, height))
        if options.get("flush", 0) == 0:
            callbacks.append(self.after_draw_refresh)

    def after_draw_refresh(self, success: bool, message: str = "") -> None:
        noted, self.pending_refresh = self.pending_refresh, []
        self.shown |= self.painted & set(noted)


def _receive(
    window: XpraWindow, region: tuple[int, int, int, int], flush: int = 0
) -> Callable[[], None]:
    """A frame arrives; the result paints it, as the UI thread does later."""
    callbacks: list[Callable[..., None]] = []
    draw = xpra_6.redrawn_once_painted(XpraWindow.draw_region)
    draw(window, *region, "webp", b"", 0, {"flush": flush}, callbacks)

    def paint() -> None:
        window.painted.add(region)
        for callback in callbacks:
            callback(True)

    return paint


def test_a_frame_that_arrives_while_the_one_before_is_painted_is_shown() -> None:
    """RLY-13: the refresh of the first frame took the note of the second, whose pixels were not
    there yet; the second was then never drawn, until a key press brought another frame (#178)."""
    window = XpraWindow()
    top, rest = (0, 0, 800, 200), (0, 200, 800, 200)
    paint_top = _receive(window, top)
    paint_rest = _receive(window, rest)
    paint_top()
    paint_rest()
    assert window.shown == {top, rest}


def test_a_frame_in_several_parts_is_shown_whole_with_its_last_part() -> None:
    """RLY-13: the parts of one update still come up together."""
    window = XpraWindow()
    first, last = (0, 0, 800, 200), (0, 200, 800, 200)
    paint_first, paint_last = _receive(window, first, flush=1), _receive(window, last)
    paint_first()
    assert not window.shown
    paint_last()
    assert window.shown == {first, last}
