"""Desired GUI attachments, one relay process per node (PRD-07 RLY-07, 08, 12).

Each node has its own record (`<data>/attachments/<id>.json`, written by the client: wanted or
suspended), its own window list (`<id>.windows.json`, written by that node's relay while live) and
its own relay process (`<runtime>/wraithdock/relay-<id>.pid`). Nothing is shared between nodes,
so one node's outage or detach never reaches another's windows (RLY-07). A manual `disconnect`
suspends the record until `reconnect` (RLY-12, CLI-12); the client service starts every wanted,
unsuspended attachment, and the relay of an unreachable node shows the stored windows as grey
placeholders until it gets through (RLY-08).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from wraithdock.client import registry
from wraithdock.common import records

VERSION = 1
DISPLAY = 100
TITLE_MAX = 200
SIZE_MAX = 32767  # X11 geometry is 16-bit
WINDOWS_MAX = 256
TERMINALS_MAX = 64
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SAFE_SESSION = re.compile(r"[^A-Za-z0-9_.-]+")
MODULE = "wraithdock.relay.xpra_6"


@dataclass(frozen=True)
class Window:
    """What a placeholder needs: the remote window id, its title and where it was."""

    wid: int
    title: str
    x: int
    y: int
    w: int
    h: int


def _base() -> Path:
    return registry.data_home() / "attachments"


def _checked(node_id: str) -> str:
    if not SAFE_ID.match(node_id):
        raise ValueError(f"not a node id: {node_id!r}")
    return node_id


def path(node_id: str) -> Path:
    return _base() / f"{_checked(node_id)}.json"


def windows_path(node_id: str) -> Path:
    return _base() / f"{_checked(node_id)}.windows.json"


def terminals_path(node_id: str) -> Path:
    return _base() / f"{_checked(node_id)}.terminals.json"


def _session(session: str) -> str:
    return SAFE_SESSION.sub("", session)[:64] or "main"


def pidfile(node_id: str) -> Path:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return runtime / "wraithdock" / f"relay-{_checked(node_id)}.pid"


def terminal_pidfile(node_id: str, session: str) -> Path:
    return pidfile(node_id).with_name(f"term-{_checked(node_id)}-{_session(session)}.pid")


def _write(file: Path, data: dict[str, object]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = file.with_name(file.name + ".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(data, separators=(",", ":"), sort_keys=True))
    partial.replace(file)


def _read(file: Path) -> dict[str, object]:
    try:
        data = records.parse(file.read_bytes())
    except (OSError, records.RecordError):
        return {}
    return data if data.get("v") == VERSION else {}


# -- the client's record: wanted and suspended ---------------------------------------------------


def _record(node_id: str, wanted: bool, suspended: bool) -> None:
    _write(path(node_id), {"v": VERSION, "wanted": wanted, "suspended": suspended})


def want(node_id: str) -> None:
    """A GUI app was started or attached: keep this node's display attached from now on."""
    _record(node_id, True, False)


def suspend(node_id: str) -> None:
    """Manual detach (RLY-12): no automatic reattach until `resume`."""
    _record(node_id, bool(_read(path(node_id)).get("wanted")), True)
    sessions, _ = _read_terminals(node_id)
    if sessions:
        _write(terminals_path(node_id), {"v": VERSION, "sessions": sessions, "suspended": True})


def resume(node_id: str) -> None:
    if _read(path(node_id)).get("wanted"):
        _record(node_id, True, False)
    sessions, _ = _read_terminals(node_id)
    if sessions:
        _write(terminals_path(node_id), {"v": VERSION, "sessions": sessions, "suspended": False})


def forget(node_id: str) -> None:
    for file in (path(node_id), windows_path(node_id), terminals_path(node_id)):
        file.unlink(missing_ok=True)


def _read_terminals(node_id: str) -> tuple[list[str], bool]:
    data = _read(terminals_path(node_id))
    raw = data.get("sessions")
    out: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            name = _session(item)
            if name not in out:
                out.append(name)
    return out[:TERMINALS_MAX], bool(data.get("suspended"))


def want_terminal(node_id: str, session: str) -> None:
    """A terminal window was opened on this session: reopen it after reboot while still alive."""
    name = _session(session)
    sessions, _ = _read_terminals(node_id)
    if name not in sessions:
        sessions.append(name)
    _write(
        terminals_path(node_id),
        {"v": VERSION, "sessions": sessions[:TERMINALS_MAX], "suspended": False},
    )


def drop_terminal(node_id: str, session: str) -> None:
    """The user ended or detached this terminal, or it is gone on the node."""
    name = _session(session)
    sessions, suspended = _read_terminals(node_id)
    kept = [s for s in sessions if s != name]
    if not kept:
        terminals_path(node_id).unlink(missing_ok=True)
    elif len(kept) != len(sessions):
        _write(terminals_path(node_id), {"v": VERSION, "sessions": kept, "suspended": suspended})


def restorable_terminals(node_id: str) -> list[str]:
    """The tmux sessions of this node the client service restores when the node is online."""
    sessions, suspended = _read_terminals(node_id)
    return [] if suspended else sessions


def restorable(node_ids: list[str]) -> list[str]:
    """The nodes whose display the client service keeps attached."""
    out = []
    for node_id in node_ids:
        data = _read(path(node_id))
        if data.get("wanted") is True and data.get("suspended") is False:
            out.append(node_id)
    return out


# -- the relay's record: the windows it last showed ----------------------------------------------


def save_windows(node_id: str, windows: list[Window]) -> None:
    _write(
        windows_path(node_id),
        {"v": VERSION, "windows": [asdict(w) for w in windows[:WINDOWS_MAX]]},
    )


def _clamp(value: int, low: int) -> int:
    return max(low, min(SIZE_MAX, value))


def load_windows(node_id: str) -> list[Window]:
    """Stored windows, clamped: the file is ours, but titles and sizes came from the node."""
    found = _read(windows_path(node_id)).get("windows")
    out = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        numbers = [item.get(k) for k in ("wid", "x", "y", "w", "h")]
        ints = [n for n in numbers if type(n) is int]
        if not isinstance(title, str) or len(ints) != len(numbers):
            continue
        wid, x, y, w, h = ints
        out.append(
            Window(
                wid,
                title[:TITLE_MAX],
                _clamp(x, -SIZE_MAX),
                _clamp(y, -SIZE_MAX),
                _clamp(w, 1),
                _clamp(h, 1),
            )
        )
    return out[:WINDOWS_MAX]


# -- frozen-frame memory (RLY-09) -----------------------------------------------------------------


def evictions(
    frames: list[tuple[int, int, float]], node_cap: int, others: int, total_cap: int
) -> list[int]:
    """The windows whose frozen frames go, oldest frame first, until this node fits its own cap
    and, with what the other relays hold, the global one. `frames` is (wid, bytes, last frame)."""
    held = sum(size for _, size, _ in frames)
    out = []
    for wid, size, _ in sorted(frames, key=lambda f: f[2]):
        if held <= node_cap and held + others <= total_cap:
            break
        out.append(wid)
        held -= size
    return out


def memory_path(node_id: str) -> Path:
    return pidfile(node_id).with_name(f"relay-{_checked(node_id)}.mem")


def report_memory(node_id: str, held: int) -> None:
    file = memory_path(node_id)
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = file.with_name(file.name + ".partial")
    partial.write_text(f"{held}\n")
    partial.replace(file)


def others_memory(node_id: str) -> int:
    """What the other running relays hold; reports of relays that are gone do not count."""
    total = 0
    for file in memory_path(node_id).parent.glob("relay-*.mem"):
        other = file.name.removeprefix("relay-").removesuffix(".mem")
        if other == node_id or not SAFE_ID.match(other) or running(other) is None:
            continue
        try:
            total += max(0, int(file.read_text().strip()))
        except (OSError, ValueError):
            continue
    return total


# -- the protected preview cache (RLY-10) ---------------------------------------------------------

PREVIEW_LIMIT = 64 * 1024 * 1024


def _previews() -> Path:
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache / "wraithdock" / "previews"


def preview_dir(node_id: str) -> Path:
    return _previews() / _checked(node_id)


def preview(node_id: str, wid: int) -> Path | None:
    file = preview_dir(node_id) / f"{int(wid)}.png"
    return file if file.is_file() else None


def save_preview(node_id: str, wid: int, png: bytes, limit: int = PREVIEW_LIMIT) -> None:
    """Only when the user opted in (settings.preview_cache): 0600 files in a 0700 directory, and
    the oldest go once the cache passes `limit` bytes."""
    _previews().mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_bytes(preview_dir(node_id) / f"{int(wid)}.png", png)
    files = sorted(_previews().glob("*/*.png"), key=lambda f: f.stat().st_mtime)
    held = sum(f.stat().st_size for f in files)
    for file in files:
        if held <= limit:
            break
        held -= file.stat().st_size
        file.unlink(missing_ok=True)


def clear_previews(node_id: str | None = None) -> None:
    shutil.rmtree(preview_dir(node_id) if node_id else _previews(), ignore_errors=True)


def _write_bytes(file: Path, data: bytes) -> None:
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = file.with_name(file.name + ".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    partial.replace(file)


def placeholder_lines(node: str, title: str, last_live: float) -> list[str]:
    """The box on a placeholder (RLY-08): only metadata is known, never a picture; still, like
    the box on a waiting window (RLY-02)."""
    last = time.strftime("%Y-%m-%d %H:%M", time.localtime(last_live)) if last_live else "-"
    return [
        title or "A window",
        f"from {node or 'its node'}",
        f"Not reachable since this computer started (last seen {last})",
        "Reconnects by itself when the connection is back",
    ]


# -- the relay process ---------------------------------------------------------------------------


def relay_argv(node: registry.Node, ssh_config: Path) -> tuple[list[str], dict[str, str]]:
    argv = [
        sys.executable, "-m", MODULE, f"ssh://{node.alias}/{DISPLAY}",
        f"--ssh=ssh -F {ssh_config}", "--splash=no",
    ]  # fmt: skip
    # XWayland on a Wayland desktop (README support matrix): the relay's frozen windows, input
    # blocking and placement are X11 work; GTK would otherwise follow WAYLAND_DISPLAY
    env = {"WRAITHDOCK_NODE": node.name, "WRAITHDOCK_NODE_ID": node.id, "GDK_BACKEND": "x11"}
    return argv, env


def _started(pid: int) -> int | None:
    """When the process began, in clock ticks since boot (proc(5), stat field 22): with the pid,
    one process for good, however it retitles itself."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = stat[stat.rindex(")") + 2 :].split()  # the name in parentheses may hold spaces
    return int(fields[19])


def record_pid(node_id: str, pid: int) -> None:
    file = pidfile(node_id)
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = file.with_name(file.name + ".partial")
    partial.write_text(f"{pid} {_started(pid) or 0}\n")
    partial.replace(file)


def running(node_id: str) -> int | None:
    """The pid of this node's relay, if the pidfile names it and it still runs. Xpra retitles
    its process (`xpra attach …`), so the start time recorded with the pid identifies it, not
    the command line (#205); a file of an older client, pid alone, is judged by the latter."""
    try:
        pid, *start = (int(x) for x in pidfile(node_id).read_text().split())
    except (OSError, ValueError):
        return None
    if start and start[0]:
        return pid if _started(pid) == start[0] else None
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return pid if MODULE.encode() in cmdline else None


def stop(node_id: str) -> bool:
    pid = running(node_id)
    if pid is None:
        return False
    os.kill(pid, signal.SIGTERM)
    pidfile(node_id).unlink(missing_ok=True)
    return True


def record_terminal_pid(node_id: str, session: str, pid: int) -> None:
    file = terminal_pidfile(node_id, session)
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = file.with_name(file.name + ".partial")
    partial.write_text(f"{pid} {_started(pid) or 0}\n")
    partial.replace(file)


def clear_terminal_pid(node_id: str, session: str, pid: int) -> None:
    file = terminal_pidfile(node_id, session)
    try:
        recorded = int(file.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return
    if recorded == pid:
        file.unlink(missing_ok=True)


def _running_pid(file: Path) -> int | None:
    try:
        pid, *start = (int(x) for x in file.read_text().split())
    except (OSError, ValueError):
        return None
    return pid if start and start[0] and _started(pid) == start[0] else None


def terminal_running(node_id: str, session: str) -> int | None:
    """The pid of this client's bridge for `(node_id, session)`, if still alive."""
    return _running_pid(terminal_pidfile(node_id, session))


def stop_terminals(node_id: str) -> int:
    """Stops every terminal bridge this client holds open for `node_id`."""
    stopped = 0
    prefix = f"term-{_checked(node_id)}-"
    for file in pidfile(node_id).parent.glob(f"{prefix}*.pid"):
        pid = _running_pid(file)
        if pid is not None:
            try:
                os.kill(pid, signal.SIGTERM)
                stopped += 1
            except ProcessLookupError:
                pass
        file.unlink(missing_ok=True)
    return stopped
