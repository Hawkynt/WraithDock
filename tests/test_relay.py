"""Relay policy without Xpra (PRD-07): what is blocked, what the overlay says, what ends."""

from __future__ import annotations

import time

from wraithdock.relay import xpra_6
from wraithdock.relay.xpra_6 import IN_FLIGHT, State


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


def test_overlay_names_node_last_frame_reason_and_countdown() -> None:
    now = time.time()
    state = State(node="forge", last_live=now - 90, reason="connection lost", retry_at=now + 7)
    lines = xpra_6.overlay_lines(state, now)
    assert lines[0] == "forge"
    assert lines[1] == time.strftime("last live %H:%M:%S", time.localtime(now - 90))
    assert "connection lost" in lines and "reconnecting in 7 s" in lines
    state.retry_at = IN_FLIGHT
    assert "reconnecting…" in xpra_6.overlay_lines(state, now)
    assert any("Ended" in line for line in xpra_6.overlay_lines(state, now, ended=True))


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
