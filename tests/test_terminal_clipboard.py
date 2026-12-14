"""A remote program's copy reaches this computer's clipboard (DESK-13): OSC 52 from the node's
tmux, caught in the terminal bridge, since VTE terminals ignore it."""

from __future__ import annotations

import base64
import os
import sys

import pytest

from wraithdock.client import clipboard, registry, service


def osc(text: str, selection: str = "c", end: str = "\a") -> bytes:
    return f"\x1b]52;{selection};{base64.b64encode(text.encode()).decode()}{end}".encode()


def test_a_copy_is_found_in_the_output_however_it_is_cut() -> None:
    stream = b"before " + osc("hello wörld") + b" between " + osc("two", end="\x1b\\") + b" after"
    for cut in range(len(stream)):
        scan = clipboard.Scanner()
        found = scan.feed(stream[:cut]) + scan.feed(stream[cut:])
        assert found == [("c", "hello wörld".encode()), ("c", b"two")], cut


def test_a_query_and_broken_data_copy_nothing() -> None:
    scan = clipboard.Scanner()
    assert scan.feed(b"\x1b]52;c;?\a") == []  # asking for the clipboard: never answered
    assert scan.feed(b"\x1b]52;c;!!not base64!!\a") == []
    assert scan.feed(b"\x1b]52;c;" + b"A" * (clipboard.LIMIT + 8) + b"\a") == []  # too large
    assert scan.feed(osc("after")) == [("c", b"after")]  # and it goes on working


def test_the_bridge_passes_the_output_on_and_copies(tmp_path: object) -> None:
    """A real program behind a pseudo-terminal, as ssh runs in the bridge."""
    copied: list[tuple[str, bytes]] = []
    stdin_r, stdin_w = os.pipe()
    os.close(stdin_w)  # nothing typed
    out_r, out_w = os.pipe()
    program = "import sys; sys.stdout.buffer.write(b'x' + sys.argv[1].encode('latin-1') + b'y')"
    code = clipboard.relay(
        [sys.executable, "-c", program, osc("from the node").decode("latin-1")],
        lambda sel, data: copied.append((sel, data)),
        stdin_r,
        out_w,
    )
    os.close(out_w)
    shown = b""
    while chunk := os.read(out_r, 4096):
        shown += chunk
    assert code == 0
    assert copied == [("c", b"from the node")]
    assert shown.startswith(b"x\x1b]52;c;") and shown.endswith(b"y")  # passed on as it came


def test_the_bridge_says_how_the_program_ended() -> None:
    stdin_r, stdin_w = os.pipe()
    os.close(stdin_w)
    out_r, out_w = os.pipe()
    code = clipboard.relay([sys.executable, "-c", "raise SystemExit(255)"], lambda *_: None,
                           stdin_r, out_w)  # fmt: skip
    assert code == 255  # ssh's own code: the node was lost


@pytest.mark.parametrize(
    ("env", "argv"),
    [
        ({"WAYLAND_DISPLAY": "wayland-1"}, ["wl-copy"]),
        ({"DISPLAY": ":1"}, ["xclip", "-selection", "clipboard"]),
    ],
)
def test_the_copy_goes_to_the_desktops_own_tool(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], argv: list[str]
) -> None:
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert clipboard.copy_argv("c", which=lambda _name: "/usr/bin/x") == argv
    assert clipboard.copy_argv("c", which=lambda _name: None) is None


def test_the_terminal_lets_tmux_pass_copies_on() -> None:
    """tmux drops a program's OSC 52 unless set-clipboard is on, and a wrapped one unless
    allow-passthrough is; both before the session, in the one command ssh runs."""
    node = registry.Node(id="n", name="forge", addresses=["192.0.2.7"], client_id="c")
    remote = service.tmux_argv("main")
    assert remote[:2] == ["tmux", "start-server"]
    joined = " ".join(remote)
    assert "set -s set-clipboard on" in joined and "set -g allow-passthrough on" in joined
    assert remote[-4:] == ["new-session", "-A", "-s", "main"]
    assert remote.count("\\;") == 3  # tmux's separator, through the node's shell
    assert node.name == "forge"
