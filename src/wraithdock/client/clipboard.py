"""A remote program's copy onto this computer's clipboard (DESK-13).

Programs in a node's terminal copy with OSC 52 (`ESC ] 52 ; <selection> ; <base64> BEL`), and the
node's tmux passes it on to the terminal it is attached to. VTE terminals (xfce4-terminal, GNOME
Console, the manager's own) ignore it, so the terminal bridge runs ssh behind a pseudo-terminal
of its own, passes every byte on unchanged and hands each copy to the desktop's clipboard tool.
A program asking to read the clipboard (`?`) is never answered.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import fcntl
import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import termios
import tty
from collections.abc import Callable

from wraithdock.client import outage

START = b"\x1b]52;"
LIMIT = 8 * 1024 * 1024  # base64 of one copy; a larger one is dropped, never buffered on


class Scanner:
    """Finds OSC 52 copies in terminal output that arrives in pieces of any size."""

    def __init__(self) -> None:
        self.pending = b""

    def feed(self, data: bytes) -> list[tuple[str, bytes]]:
        buf, found = self.pending + data, list[tuple[str, bytes]]()
        while True:
            at = buf.find(START)
            if at < 0:  # keep only what could still become the start of one
                keep = next((n for n in range(len(START) - 1, 0, -1) if buf.endswith(START[:n])), 0)
                self.pending = buf[len(buf) - keep :] if keep else b""
                return found
            ends = [i for i in (buf.find(b"\a", at), buf.find(b"\x1b\\", at)) if i >= 0]
            if not ends:
                self.pending = buf[at:] if len(buf) - at <= LIMIT + 64 else b""
                return found
            end = min(ends)
            body = buf[at + len(START) : end]
            buf = buf[end + (1 if buf[end : end + 1] == b"\a" else 2) :]
            selection, _, encoded = body.partition(b";")
            if encoded == b"?" or len(encoded) > LIMIT:
                continue
            try:
                text = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                continue
            found.append((selection.decode("ascii", "replace") or "c", text))


def copy_argv(
    selection: str, which: Callable[[str], str | None] = shutil.which
) -> list[str] | None:
    """The desktop's clipboard tool for `selection` (`p` the primary selection), or None."""
    primary = selection == "p"
    if os.environ.get("WAYLAND_DISPLAY") and which("wl-copy"):
        return ["wl-copy", "--primary"] if primary else ["wl-copy"]
    if os.environ.get("DISPLAY"):
        if which("xclip"):
            return ["xclip", "-selection", "primary" if primary else "clipboard"]
        if which("xsel"):
            return ["xsel", "--primary" if primary else "--clipboard", "--input"]
    return None


def copy(selection: str, data: bytes) -> None:
    """Hands `data` to the clipboard tool on its stdin, never its argv; best effort."""
    argv = copy_argv(selection)
    if argv is None:
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(argv, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=False)  # fmt: skip


def relay(
    argv: list[str],
    copied: Callable[[str, bytes], None] = copy,
    stdin: int = 0,
    stdout: int = 1,
    screen: outage.Screen | None = None,
) -> int:
    """Runs `argv` behind a pseudo-terminal: keys from `stdin` go to it, its output goes to
    `stdout` as it came, and every copy in that output goes to `copied`. The window size
    follows `stdin`'s. Returns the program's exit code.

    While `screen` waits for its node, this is one more attempt to reconnect: what ssh says stays
    in `screen.said` and typed keys are dropped, until the session itself draws (its first escape
    sequence; ssh's own messages have none)."""
    screen = screen or outage.Screen("", "", stdin, stdout)
    screen.live, screen.said = False, b""
    pid, master = pty.fork()
    if pid == 0:  # pragma: no cover - the child
        try:
            os.execvp(argv[0], argv)  # noqa: S606 - an argv list, as everywhere (X-05)
        finally:
            os._exit(127)
    interactive = os.isatty(stdin)
    saved = termios.tcgetattr(stdin) if interactive else None

    def fit() -> None:
        with contextlib.suppress(OSError):
            size = fcntl.ioctl(stdin, termios.TIOCGWINSZ, b"\0" * 8)
            fcntl.ioctl(master, termios.TIOCSWINSZ, size)

    def resized() -> None:
        fit()
        screen.draw()

    scan, sources = Scanner(), [master, stdin]
    try:
        with outage.on_resize(resized) if interactive else contextlib.nullcontext():
            if interactive:
                fit()
                tty.setraw(stdin, termios.TCSANOW)  # never drops a Ctrl+C typed just now
            while True:
                ready, _, _ = select.select(sources, [], [])
                if master in ready:
                    try:
                        data = os.read(master, 65536)
                    except OSError:  # EIO: the program and its terminal are gone
                        data = b""
                    if not data:
                        break
                    if screen.waiting:
                        screen.said = (screen.said + data)[-65536:]
                        _, found, rest = screen.said.partition(outage.ESC)
                        if not found:
                            continue
                        screen.back()
                        data = found + rest
                    screen.live = screen.live or outage.ESC in data
                    outage.write(stdout, data)
                    for selection, text in scan.feed(data):
                        copied(selection, text)
                if stdin in ready:
                    keys = os.read(stdin, 65536)
                    if not keys:
                        sources.remove(stdin)  # nothing more to type: the output still comes
                    elif not screen.waiting:
                        outage.write(master, keys)
                    elif outage.INTERRUPT in keys:
                        screen.cancelled = True
                        os.kill(pid, signal.SIGTERM)
                        break
    finally:
        if saved is not None:
            termios.tcsetattr(stdin, termios.TCSANOW, saved)
        os.close(master)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


if __name__ == "__main__":  # pragma: no cover - by hand: relay a command
    sys.exit(relay(sys.argv[1:]))
