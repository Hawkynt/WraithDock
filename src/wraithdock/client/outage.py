"""What a terminal shows while its node is out of reach (DESK-14): the last picture turned grey
under one still box, as the remote windows do it (RLY-02).

It works in any terminal emulator: the program's picture stays on the screen when ssh ends, and
the colours on it come from the terminal's palette, which OSC 4, 10 and 11 replace and OSC 104,
110 and 111 give back. Colours named as RGB values are not in the palette: terminals with DECCARA
(VTE: xfce4-terminal, GNOME Console) set those cells to the default colours, others keep them.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import select
import signal
import struct
import termios
import threading
import time
import tty
from collections.abc import Callable, Iterator

from wraithdock.client.vte import OFFLINE, grey

ESC = b"\x1b"
INTERRUPT = b"\x03"  # Ctrl+C, which a raw terminal sends as a key
ST = "\x1b\\"
ANSI = (
    (0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0),
    (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229),
    (127, 127, 127), (255, 0, 0), (0, 255, 0), (255, 255, 0),
    (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
)  # fmt: skip
CUBE = (0, 95, 135, 175, 215, 255)  # xterm's 256 colours: 16, a 6x6x6 cube, 24 greys


def _palette() -> list[tuple[int, int, int]]:
    cube = [(r, g, b) for r in CUBE for g in CUBE for b in CUBE]
    return [*ANSI, *cube, *((8 + 10 * n,) * 3 for n in range(24))]


def _tone(rgb: tuple[int, int, int]) -> str:
    level = round(grey(*(c / 255 for c in rgb))[0] * 255)
    return f"rgb:{level:02x}/{level:02x}/{level:02x}"


# what the lost program had switched on: a cut-off escape sequence, synchronized output, mouse
# reports, focus reports, bracketed paste, application keys, a scroll region
RESET = "\x18" + ST + "\x1b[?2026l" + "".join(
    f"\x1b[?{mode}l" for mode in (1000, 1002, 1003, 1004, 1006, 2004, 1)
) + "\x1b>\x1b[r\x1b[0m"  # fmt: skip
GREY_ON = (
    RESET + "\x1b[?25l"
    + "".join(f"\x1b]4;{n};{_tone(rgb)}{ST}" for n, rgb in enumerate(_palette()))
    + f"\x1b]10;rgb:84/84/84{ST}\x1b]11;rgb:2a/2a/2a{ST}"
).encode()  # fmt: skip


def plain(columns: int, lines: int) -> bytes:
    """DECCARA: every cell on the screen in the default colours, its text as it was. DECSACE
    first: the whole rectangle, the cells no text was written to included."""
    return f"\x1b[2*x\x1b[1;1;{lines};{columns};39;49$r\x1b[*x".encode()


GREY_OFF = f"\x1b]104{ST}\x1b]110{ST}\x1b]111{ST}\x1b[0m\x1b[?25h".encode()
ALTERNATE, NORMAL = b"\x1b[?1049h\x1b[2J", b"\x1b[?1049l"
CLOSE = GREY_OFF + NORMAL
BOX, HEAD = "\x1b[0;38;2;225;225;225;48;2;62;62;62m", "\x1b[1m"
WIDEST = 72


def reason(said: bytes) -> str:
    """Why ssh gave up, from the last line it wrote: printable, without the address it repeats."""
    lines = re.findall(r"[^\r\n]*\S[^\r\n]*", said.decode("utf-8", "replace"))
    if not lines:
        return ""
    text = re.sub(r"[^ -~]", "", lines[-1]).strip()
    text = re.sub(r"^ssh: connect to host \S+ port \d+: |^ssh: |^\S+@\S+: ", "", text)
    return text[:200]


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(width - 1, 0)] + "…"


def box(said: list[str], columns: int, lines: int) -> bytes:
    """The box in the middle of a window of that size; its first line is the heading."""
    inner = min(max(map(len, said)), WIDEST, columns - 4)
    if inner < 1 or lines < 3:
        return f"\x1b[1;1H{BOX}{_cut(said[0], columns)}\x1b[0m".encode()
    said = said[: lines - 2]
    rows = ["┌" + "─" * (inner + 2) + "┐"]
    rows += [f"│ {_cut(text, inner):^{inner}} │" for text in said]
    rows.append("└" + "─" * (inner + 2) + "┘")
    top, left = (lines - len(rows)) // 2 + 1, (columns - inner - 4) // 2 + 1
    drawn = [
        f"\x1b[{top + n};{left}H{BOX}{HEAD if n == 1 else ''}{row}" for n, row in enumerate(rows)
    ]
    return "".join([*drawn, "\x1b[0m\x1b[1;1H"]).encode()


PLACED = re.compile("(\x1b\\[\\d+;\\d+H)(?:\x1b\\[[0-9;]*m)*([^\x1b]+)")


def wipe(drawn: bytes) -> bytes:
    """Blanks where a box was drawn: the next one can be smaller or, after a resize, elsewhere.
    Without wrapping, so nothing spills when the window has become narrower."""
    blanks = [at + " " * len(text) for at, text in PLACED.findall(drawn.decode())]
    return "".join(["\x1b[0m\x1b[?7l", *blanks, "\x1b[?7h"]).encode()


def write(fd: int, data: bytes) -> None:
    while data:
        try:
            data = data[os.write(fd, data) :]
        except InterruptedError:
            continue
        except BlockingIOError:
            select.select([], [fd], [])


@contextlib.contextmanager
def on_resize(act: Callable[[], None]) -> Iterator[None]:
    """`act` whenever the window changes its size; Python takes signals on the main thread only."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGWINCH, lambda *_: act())
    try:
        yield
    finally:
        signal.signal(signal.SIGWINCH, previous)


class Screen:
    """The terminal window of one bridge, over the life of all its connections."""

    def __init__(self, node: str, session: str, stdin: int, stdout: int) -> None:
        self.node, self.session, self.stdin, self.stdout = node, session, stdin, stdout
        self.live = False  # the last connection showed the session
        self.waiting = False  # grey, with the box
        self.cancelled = False  # the user closed it with Ctrl+C
        self.said = b""  # what ssh wrote during an attempt nobody saw
        self.lines: list[str] = []
        self.drawn, self.since, self.own_screen = b"", "", False

    def title(self, suffix: str = "") -> None:
        write(self.stdout, f"\x1b]2;{self.node}{suffix}\x07".encode())

    @contextlib.contextmanager
    def raw(self) -> Iterator[None]:
        """Keys arrive one by one and are not echoed onto the picture."""
        if not os.isatty(self.stdin):
            yield
            return
        saved = termios.tcgetattr(self.stdin)
        tty.setraw(self.stdin)
        try:
            yield
        finally:
            termios.tcsetattr(self.stdin, termios.TCSAFLUSH, saved)

    def size(self) -> tuple[int, int]:
        with contextlib.suppress(OSError):
            packed = fcntl.ioctl(self.stdout, termios.TIOCGWINSZ, b"\0" * 8)
            lines, columns = struct.unpack("HHHH", packed)[:2]
            if lines and columns:
                return columns, lines
        return 80, 24

    def draw(self) -> None:
        if not self.waiting:
            return
        columns, lines = self.size()
        now = box(self.lines, columns, lines)
        write(self.stdout, wipe(self.drawn) + now)
        # all of them: a part cut off by a narrower window shows again in a wider one
        self.drawn += now if now not in self.drawn else b""

    def lost(self) -> None:
        """The connection ended or an attempt failed. Drawn only when what it says changes."""
        if not self.waiting:
            self.waiting, self.since, self.own_screen = True, time.strftime("%H:%M"), not self.live
            self.what = "Connection lost at" if self.live else "Cannot reach it since"
            columns, lines = self.size()
            write(self.stdout, GREY_ON + (ALTERNATE if self.own_screen else plain(columns, lines)))
            self.title(OFFLINE)
        why = reason(self.said)
        said = [
            f"{self.session} on {self.node}",
            f"{self.what} {self.since}" + (f": {why}" if why else ""),
            "It reconnects by itself as soon as the node answers",
            "Ctrl+C closes this window; the session keeps running",
        ]
        if said != self.lines:
            self.lines = said
            self.draw()

    def back(self) -> None:
        """The session is there again and paints its whole picture itself."""
        write(self.stdout, GREY_OFF + (NORMAL if self.own_screen else b""))
        self.waiting, self.lines, self.drawn = False, [], b""
        self.title()

    def close(self) -> None:
        if self.waiting:
            write(self.stdout, CLOSE)

    def wait(self, seconds: float) -> bool:
        """Until the next attempt, throwing typed keys away; False when the user pressed Ctrl+C."""
        deadline, sources = time.monotonic() + seconds, [self.stdin]
        with on_resize(self.draw):
            while (left := deadline - time.monotonic()) > 0:
                if select.select(sources, [], [], left)[0]:
                    keys = os.read(self.stdin, 65536)
                    if INTERRUPT in keys:
                        self.cancelled = True
                        return False
                    if not keys:
                        sources = []  # nothing more to type
        return True
