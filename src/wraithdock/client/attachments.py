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
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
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


def pidfile(node_id: str) -> Path:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return runtime / "wraithdock" / f"relay-{_checked(node_id)}.pid"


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


def resume(node_id: str) -> None:
    if _read(path(node_id)).get("wanted"):
        _record(node_id, True, False)


def forget(node_id: str) -> None:
    for file in (path(node_id), windows_path(node_id)):
        file.unlink(missing_ok=True)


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


def placeholder_lines(node: str, last_live: float, wait: int) -> list[str]:
    """The text on a placeholder (RLY-08): only metadata is known, never a picture."""
    last = time.strftime("%Y-%m-%d %H:%M", time.localtime(last_live)) if last_live else "-"
    return [
        node or "node",
        f"last seen {last}",
        "node not reachable since this computer started",
        f"reconnecting in {wait} s" if wait > 0 else "reconnecting…",
    ]


# -- the relay process ---------------------------------------------------------------------------


def relay_argv(node: registry.Node, ssh_config: Path) -> tuple[list[str], dict[str, str]]:
    argv = [
        sys.executable, "-m", MODULE, f"ssh://{node.alias}/{DISPLAY}",
        f"--ssh=ssh -F {ssh_config}", "--splash=no",
    ]  # fmt: skip
    return argv, {"WRAITHDOCK_NODE": node.name, "WRAITHDOCK_NODE_ID": node.id}


def record_pid(node_id: str, pid: int) -> None:
    file = pidfile(node_id)
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = file.with_name(file.name + ".partial")
    partial.write_text(f"{pid}\n")
    partial.replace(file)


def running(node_id: str) -> int | None:
    """The pid of this node's relay, if the pidfile names a live relay process."""
    try:
        pid = int(pidfile(node_id).read_text().strip())
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    return pid if MODULE.encode() in cmdline else None


def stop(node_id: str) -> bool:
    pid = running(node_id)
    if pid is None:
        return False
    os.kill(pid, signal.SIGTERM)
    pidfile(node_id).unlink(missing_ok=True)
    return True
