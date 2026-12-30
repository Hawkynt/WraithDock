"""The node status widget on this computer (PRD-06 DESK-20).

The widget a node shows on its desktop (`wraithdock.node.panel`, `wraithdock-status.c`) reads
status files; here the client service writes them: `status` for this computer, sampled as a node
samples itself, and `status.d/<node>` for every bound node. A node's file is the node's own
status, streamed over its SSH connection (`wraithdock-node desktop --follow`) while a widget asks
for it, otherwise a short one that says the node's state. A widget asks by touching
`want/<node>` (or `want/all`, `want/local`) in the same runtime directory every second; a stream
nobody asked for in `WANTED` seconds ends.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from wraithdock.client import registry
from wraithdock.node import desktop, panel

WANTED = 15.0  # seconds a widget's wish lasts
RETRY = 5.0  # seconds before a stream that ended starts again
FRAME_LIMIT = 256 * 1024  # a node's status is some 20 KiB; a longer one is not a status
LOCAL = "local"  # this computer, in a widget's `source`
ALL = "all"
STATE = {  # in a title
    "online": "online",
    "probing": "online",
    "offline": "not reachable",
    "locked": "locked",
    "auth-failed": "refuses this computer",
    "host-key-mismatch": "host key changed",
    "clock-skew": "clock is wrong",
    "disconnected": "disconnected",
}
SAYS = {
    "online": "Online",
    "probing": "Checking…",
    "offline": "Not reachable",
    "locked": "Locked: waiting for its disk passphrase",
    "auth-failed": "Refuses this computer's key",
    "host-key-mismatch": "Its host key changed",
    "clock-skew": "Its clock is wrong",
    "disconnected": "Disconnected",
}


def folder() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime) / "wraithdock"


def wanted(base: Path, now: float) -> set[str]:
    """The sources a widget asked for in the last `WANTED` seconds."""
    try:
        found = list((base / "want").iterdir())
    except OSError:
        return set()
    out = set()
    for path in found:
        try:
            if now - path.stat().st_mtime <= WANTED:
                out.add(path.name)
        except OSError:
            continue
    return out


def placeholder(node: registry.Node) -> str:
    """A node's status file while nothing streams it: its state, no rows."""
    online = node.state in ("online", "probing")
    says = SAYS.get(node.state, node.state)
    if node.last_error and not online:
        says = f"{says}: {node.last_error}"
    lines = [
        f"wraithdock-status {panel.STATUS}",
        f"head {int(online)}",
        f"title {node.name} · {STATE.get(node.state, node.state)}",
        f"name {node.name}",
        f"line {' '.join(says.split())}",
    ]
    return "\n".join(lines) + "\n"


def inflate(chunks: Iterable[bytes], limit: int = FRAME_LIMIT) -> Iterator[str]:
    """The lines of a node's deflated stream; a line past `limit` is dropped, and no chunk
    inflates past `limit` at once."""
    z = zlib.decompressobj()
    pending = b""
    for chunk in chunks:
        data = z.decompress(chunk, limit)
        while True:
            *done, pending = (pending + data).split(b"\n")
            for line in done:
                yield line.decode("utf-8", "replace") + "\n"
            if len(pending) > limit:
                pending = b""  # no status line is that long
            if not z.unconsumed_tail:
                break
            data = z.decompress(z.unconsumed_tail, limit)


def frames(lines: Iterable[str], limit: int = FRAME_LIMIT) -> Iterator[str]:
    """The statuses in a node's stream; one that runs past `limit` is dropped, not cut."""
    parts: list[str] = []
    size = 0
    for line in lines:
        if line == desktop.FRAME_END:
            if parts and size <= limit:
                yield "".join(parts)
            parts, size = [], 0
            continue
        size += len(line)
        if size <= limit:
            parts.append(line)


def spawn(node: registry.Node) -> subprocess.Popen[bytes]:
    from wraithdock.client import ssh

    return subprocess.Popen(
        ssh.node_argv(node, "wraithdock-node", "desktop", "--follow"),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )  # in the service's own session: a helper that a later start ends if it outlives this one


@dataclass
class _Stream:
    process: subprocess.Popen[bytes]
    reader: threading.Thread
    shown: list[bool] = field(default_factory=lambda: [False])  # a status arrived


class Feeds:
    """The bound nodes' status files and the streams behind them."""

    def __init__(
        self,
        base: Path | None = None,
        start: Callable[[registry.Node], subprocess.Popen[bytes]] = spawn,
        local: Callable[[], None] | None = None,
    ) -> None:
        self.base = base or folder()
        self.start = start
        self.local = local
        self.streams: dict[str, _Stream] = {}
        self.ended: dict[str, float] = {}

    def _read(self, name: str, process: subprocess.Popen[bytes], shown: list[bool]) -> None:
        assert process.stdout is not None  # noqa: S101 - narrowing: stdout=PIPE
        path = self.base / "status.d" / name
        fd = process.stdout.fileno()
        try:
            for frame in frames(inflate(iter(lambda: os.read(fd, 65536), b""))):
                panel.publish(path, frame)
                shown[0] = True
        except (zlib.error, OSError, ValueError):
            process.kill()  # not a status stream: ended, and started again later

    def _stop(self, name: str, now: float) -> None:
        stream = self.streams.pop(name, None)
        if stream is None:
            return
        if stream.process.poll() is None:
            stream.process.terminate()
            try:
                stream.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                stream.process.kill()
                stream.process.wait()
        stream.reader.join(timeout=2)
        self.ended[name] = now

    def sync(self, nodes: Sequence[registry.Node], now: float) -> None:
        """Called every second: streams what a widget asks for and the node can give, a
        placeholder for every other bound node, nothing for a node no longer bound."""
        asked = wanted(self.base, now)
        if self.local and (LOCAL in asked or ALL in asked):
            self.local()
        bound = {n.name: n for n in nodes if n.bound and registry.SAFE_NAME.match(n.name)}
        for name in list(self.streams):
            stream = self.streams[name]
            node = bound.get(name)
            gone = stream.process.poll() is not None
            reachable = node is not None and node.state in ("online", "probing")
            if gone or not reachable or (name not in asked and ALL not in asked):
                self._stop(name, now)
        for name, node in bound.items():
            want = name in asked or ALL in asked
            if (
                name not in self.streams
                and want
                and node.state == "online"
                and now - self.ended.get(name, -RETRY) >= RETRY
            ):
                process = self.start(node)
                shown = [False]
                reader = threading.Thread(
                    target=self._read, args=(name, process, shown), daemon=True
                )
                reader.start()
                self.streams[name] = _Stream(process, reader, shown)
            stream_ = self.streams.get(name)
            if stream_ is None or not stream_.shown[0]:
                panel.publish(self.base / "status.d" / name, placeholder(node))
        try:
            files = list((self.base / "status.d").iterdir())
        except OSError:
            files = []
        for path in files:
            if path.name not in bound and not path.name.endswith(".tmp"):
                path.unlink(missing_ok=True)

    def close(self) -> None:
        for name in list(self.streams):
            self._stop(name, time.monotonic())


class Local:
    """This computer's own status, sampled as a node samples itself once a widget asks for it,
    then for the life of the service (the history grows from there). A file another helper
    keeps current (this computer is a node too) stays theirs."""

    def __init__(
        self,
        home: Path | None = None,
        path: Path | None = None,
        make: Callable[[], desktop.Feeder] | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.home = home or Path.home()
        self.path = path or folder() / "status"
        self.make = make or (lambda: desktop.Feeder(self.home, node=False))
        self.clock, self.sleep = clock, sleep
        self.thread: threading.Thread | None = None
        self.stopping = threading.Event()

    def __call__(self) -> None:
        if self.thread is not None or desktop.fresh(self.path, self.clock()) is not None:
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        feeder = self.make()
        try:
            while not self.stopping.is_set():
                panel.publish(self.path, feeder.step())
                self.sleep(1)
        finally:
            feeder.close()

    def close(self) -> None:
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(timeout=5)


def setup(home: Path, state: Path) -> bool:
    """On a tileWin desktop: the widget installed (kept current), and a compact card placed
    once, only on a desktop without cards of the user's own: a card of ours among theirs takes
    the cells one of theirs was placed in by itself, and tileWin then drops that one. One the
    user removed stays removed (`state` remembers it was placed)."""
    if not (home / ".config/tileWin").is_dir():
        return False
    desktop.install_widget(home)
    conf = home / ".config/tileWin/taskbar.conf"
    if state.exists() or not conf.exists():
        return False
    if re.search(r"^[ \t]*desktop_widgets\s*\{", conf.read_text(encoding="utf-8"), re.M):
        return False  # the user's desktop: the widget is there to add in tileWin's settings
    placed = desktop.place_card(conf, COMPACT_CARD, "mode compact; source all")
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("placed\n", encoding="utf-8")
    return placed


COMPACT_CARD = (3, 4)


def install(home: Path) -> str:
    """`wraithdock widget` (install.sh runs it): the widget into tileWin's widgets folder, the
    compact card where setup() may place one; what was done and how to place it, as text."""
    if not (home / ".config/tileWin").is_dir():
        return "No tileWin configuration here: the status widget is for tileWin desktops."
    state = home / ".local/state/wraithdock/status-card"
    placed = setup(home, state)
    path = home / ".config/tileWin/widgets" / f"{panel.WIDGET}.c"
    if placed:
        return f"Installed {path} and placed a compact card at the top right of the desktop."
    cols, rows = COMPACT_CARD
    return (
        f"Installed {path}. To show it, add to desktop_widgets in "
        f"{home / '.config/tileWin/taskbar.conf'} (or in tileWin's settings):\n"
        f"    code:{panel.WIDGET} {{ size {cols}x{rows}; mode compact; source all }}\n"
        "  mode full shows one machine at a time (click or scroll for the next)."
    )  # columns x rows of desktop cells: three or four nodes
