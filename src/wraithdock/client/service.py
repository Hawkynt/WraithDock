"""The client user service (PRD-05 CLI-07, 13; PRD-06 DESK-01..06; checklist 4.2..4.4, 4.9).

`wraithdock serve` probes every bound node with backoff, keeps launchers in step with each node's
apps and state, and answers JSON lines on `$XDG_RUNTIME_DIR/wraithdock/wraithdock.sock`:
`{"verb": ["nodes"]}` runs that CLI verb with `--json`; `{"subscribe": true}` streams state
changes. The socket is the user's own (0600 directory), so no authentication beyond that.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import random
import re
import select
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from wraithdock.client import clipboard, files, machine, outage, registry, ssh, status

APPS = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "applications"
SAFE = re.compile(r"[^A-Za-z0-9._-]")


def socket_path() -> Path:
    """CLI-13's Unix-socket form: `$XDG_RUNTIME_DIR/wraithdock.sock`, JSON lines."""
    base = Path(os.environ.get("XDG_RUNTIME_DIR", ssh.runtime_dir()))
    return base / "wraithdock.sock"


def ensure_running(run: Callable[..., Any] = subprocess.run) -> bool:
    """Starts the user service when its socket does not answer (CLI-18): a desktop that never
    reaches graphical-session.target, such as tileWin, starts nothing that is wanted by it.
    True when a start was asked for."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        try:
            s.connect(str(socket_path()))
            return False
        except OSError:
            pass
    if not shutil.which("systemctl"):
        return False
    start = ["systemctl", "--user", "start", "--no-block", "wraithdock.service"]
    run(start, capture_output=True, check=False, timeout=30)
    return True


# -- launchers (DESK-08..12) ---------------------------------------------------------------------

MANAGED = "X-WraithDock-Managed=true"
WARN = "dialog-warning"
ICONS = {
    "online": "network-server",
    "auth-failed": WARN,
    "host-key-mismatch": WARN,
    "clock-skew": WARN,
    "locked": "changes-prevent",
}


def _text(value: str) -> str:
    """A desktop-entry value from untrusted text: printable, one line, no field codes."""
    return "".join(c for c in value if c.isprintable()).replace("%", "%%")[:80]


def launchers(node: registry.Node, favourites: list[dict[str, str]]) -> dict[str, str]:
    """{file name: content}. Exec lines carry only the UUID and a sanitised desktop id (AC-2)."""
    icon = ICONS.get(node.state, "network-offline")
    state = "" if node.state == "online" else f" ({node.state})"
    head = f"[Desktop Entry]\nType=Application\nIcon={icon}\nCategories=Network;\n{MANAGED}\n"
    files = {
        f"wraithdock-node-{node.id}.desktop": head
        + f"Name={_text(node.name)}{state}\nComment=Apps on {_text(node.name)}\n"
        + f"Exec=wraithdock-ui --apps {node.id}\n"  # the app picker, a terminal one click on
    }
    for app in favourites:
        app_id = SAFE.sub("", app.get("id", "")).removesuffix(".desktop")[:120]
        if app_id:
            files[f"wraithdock-node-{node.id}-{app_id}.desktop"] = (
                head + f"Name={_text(app.get('name', app_id))} on {_text(node.name)}{state}\n"
                f"Exec=wraithdock run --node-id {node.id} --app {app_id}\n"
            )
    return files


def write_launchers(
    node: registry.Node, favourites: list[dict[str, str]], base: Path = APPS
) -> int:
    """Atomic writes; stale files of this node go, but only ones that carry our key (DESK-11)."""
    from wraithdock.client import settings

    chosen = settings.load()
    base.mkdir(parents=True, exist_ok=True)
    wanted = launchers(node, favourites) if node.bound and chosen.menu_entries else {}
    desktop = desktop_dir() if base == APPS and chosen.desktop_icons else None
    if desktop:
        remove_launchers(node, desktop, keep=set(wanted))
    remove_launchers(node, base, keep=set(wanted))
    for name, entry in wanted.items():
        path = base / name
        if not path.exists() or path.read_text() != entry:
            partial = base / f".{name}.partial"
            partial.write_text(entry)
            partial.replace(path)
        if desktop:
            (desktop / name).write_text(entry)
            (desktop / name).chmod(0o755)  # desktops launch only executable ones from there
            if shutil.which("gio"):
                trust = ["gio", "set", str(desktop / name), "metadata::trusted", "true"]
                subprocess.run(trust, capture_output=True, check=False)
    if wanted and shutil.which("update-desktop-database"):  # optional: desktop-file-utils
        subprocess.run(["update-desktop-database", str(base)], capture_output=True, check=False)
    return len(wanted)


def desktop_dir() -> Path | None:
    if not shutil.which("xdg-user-dir"):
        return None
    done = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, check=False)
    path = Path(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None
    return path if path and path.is_dir() and path != Path.home() else None


def remove_launchers(node: registry.Node, base: Path = APPS, keep: set[str] | None = None) -> None:
    for path in base.glob(f"wraithdock-node-{node.id}*.desktop"):
        if path.name not in (keep or set()) and MANAGED in path.read_text().splitlines():
            path.unlink()


# -- the probe loop ------------------------------------------------------------------------------


def restore(reg: registry.Registry, nodes: list[registry.Node]) -> list[str]:
    """Starts the relay of every bound node whose display is wanted and not suspended."""
    from wraithdock.client import attachments
    from wraithdock.client.cli import attach

    wanted = set(attachments.restorable([n.id for n in nodes if n.bound]))
    started = []
    for node in nodes:
        if node.id in wanted and attachments.running(node.id) is None:
            attach(node)
            started.append(node.id)
    return started


def restore_terminals(reg: registry.Registry, nodes: list[registry.Node]) -> list[tuple[str, str]]:
    """Reopens wanted, unsuspended tmux terminals that are still alive on an online node
    and not already open here; drops sessions that ended remotely instead of relaunching."""
    from wraithdock.client import attachments
    from wraithdock.client.cli import open_terminal

    opened: list[tuple[str, str]] = []
    for node in nodes:
        if not node.bound or node.state != "online":
            continue
        wanted = attachments.restorable_terminals(node.id)
        if not wanted:
            continue
        try:
            reply = ssh.rpc(node, "sessions")
        except (ConnectionError, OSError, RuntimeError):
            continue
        raw = reply.get("tmux")
        if not isinstance(raw, list):
            continue  # CLI-19: the node could not list its sessions; forget none on a guess
        live = {str(t["name"]) for t in raw if isinstance(t, dict) and t.get("name")}
        for session in wanted:
            if session not in live:
                attachments.drop_terminal(node.id, session)
                continue
            if attachments.terminal_running(node.id, session) is None:
                open_terminal(node, session)
                opened.append((node.id, session))
    return opened


class _Outputs(io.TextIOBase):
    """The service's stdout: what a request thread prints goes to that request's own buffer.
    contextlib.redirect_stdout swaps it for the whole process, so concurrent requests took
    each other's output."""

    def __init__(self, fallback: Any) -> None:
        self.fallback = fallback
        self.local = threading.local()

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        buffer = getattr(self.local, "buffer", None)
        return int((buffer if buffer is not None else self.fallback).write(text))

    def flush(self) -> None:
        if getattr(self.local, "buffer", None) is None:
            self.fallback.flush()


_OUTPUTS_LOCK = threading.Lock()


def captured(fn: Callable[[Any], int], arg: Any) -> tuple[int, str, str]:
    """fn(arg) with what it prints on this thread captured: (its result, stdout, stderr)."""
    with _OUTPUTS_LOCK:
        if not isinstance(sys.stdout, _Outputs):
            sys.stdout = _Outputs(sys.stdout)
        if not isinstance(sys.stderr, _Outputs):
            sys.stderr = _Outputs(sys.stderr)
        streams = (sys.stdout, sys.stderr)
    buffers = (io.StringIO(), io.StringIO())
    for stream, buffer in zip(streams, buffers, strict=True):
        stream.local.buffer = buffer
    try:
        try:
            code = fn(arg)
        except SystemExit as e:  # argparse refusing a command line: an answer, with its why
            code = e.code if isinstance(e.code, int) else 2
    finally:
        for stream in streams:
            stream.local.buffer = None
    return code, buffers[0].getvalue().strip(), buffers[1].getvalue().strip()


class Service:
    def __init__(self) -> None:
        self.subscribers: list[socket.socket] = []
        self.lock = threading.Lock()
        self.rng = random.SystemRandom()
        self.attempts: dict[str, int] = {}
        self.due: dict[str, float] = {}
        self.unlocking: set[str] = set()
        self.restored_terminals: set[str] = set()
        self.feeds: status.Feeds | None = None
        self.mounts = files.Mounts()

    def broadcast(self, event: dict[str, object]) -> None:
        line = (json.dumps(event) + "\n").encode()
        with self.lock:
            for s in list(self.subscribers):
                try:
                    s.sendall(line)
                except OSError:
                    self.subscribers.remove(s)

    def revoke_pending(self, reg: registry.Registry, now: float) -> None:
        """Unbinds that could not reach their node: retried with backoff until the node confirms
        the revocation, then the last key and the entry go (TRUST-17)."""
        for node in reg.nodes():
            if not node.pending_revocation or now < self.due.get(node.id, 0):
                continue
            if ssh.revoke_self(reg, node):
                shutil.rmtree(reg.keys(node.id), ignore_errors=True)
                reg.delete(node)
                self.attempts.pop(node.id, None)
                self.due.pop(node.id, None)
            else:
                n = self.attempts[node.id] = self.attempts.get(node.id, 0) + 1
                self.due[node.id] = now + machine.backoff(n, random.SystemRandom(), cap=3600)

    def auto_unlock(self, reg: registry.Registry, node: registry.Node) -> bool:
        """TRUST-23: a node waiting for its passphrase gets this computer's disk key, once at a
        time, in the background (the agent's prompt can take a moment)."""
        from wraithdock.client.cli import unlock

        key = reg.keys(node.id) / ssh.UNLOCK_KEY
        if node.id in self.unlocking or not key.exists():
            return False
        self.unlocking.add(node.id)

        def run() -> None:
            try:
                code = unlock(reg, node, list(node.addresses), key.read_bytes().strip(), node.port)
                self.broadcast({"event": "unlock", "node": node.name, "ok": code == 0})
            except (OSError, LookupError, subprocess.SubprocessError):
                self.broadcast({"event": "unlock", "node": node.name, "ok": False})
            finally:
                self.unlocking.discard(node.id)
                self.due.pop(node.id, None)  # probe again right away: it should be booting

        threading.Thread(target=run, daemon=True).start()
        return True

    def tick(self, now: float) -> None:
        from wraithdock.client import settings
        from wraithdock.client.cli import probe  # the CLI owns the probe/renew sequence

        prefs = settings.load()
        cap = prefs.retry_cap
        reg = registry.Registry()
        self.revoke_pending(reg, now)
        for node in reg.nodes():
            if node.state == "disconnected":
                self.restored_terminals.discard(node.id)
            if (
                not node.bound
                or now < self.due.get(node.id, 0)
                or not (machine.wants_probe(node.state) or node.state == "probing")
            ):
                continue
            before = node.state
            probe(reg, node)
            if node.state == "online":
                self.attempts[node.id] = 0
                self.due[node.id] = now + 30
            else:
                n = self.attempts[node.id] = self.attempts.get(node.id, 0) + 1
                self.due[node.id] = now + machine.backoff(n, self.rng, cap=cap)
            if node.state == "locked" and prefs.auto_unlock:
                self.auto_unlock(reg, node)
            if node.state == "online":
                restore(reg, [node])  # a relay that gave up before its first session
                if node.id not in self.restored_terminals:
                    restore_terminals(reg, [node])  # CLI-02: once per login/reconnect
                    self.restored_terminals.add(node.id)
            write_launchers(node, node.favourites)  # icons follow the state (DESK-09)
            if node.state != before:
                self.broadcast(
                    {
                        "event": "state",
                        "node": node.name,
                        "state": node.state,
                        "error": node.last_error,
                    }
                )
        with contextlib.suppress(OSError):  # the sidebar of file dialogs follows (DESK-21)
            files.sync(reg.nodes())
            self.mounts.sync(reg.nodes(), prefs.file_bookmarks, now)  # and of file managers
        if self.feeds is not None:
            with contextlib.suppress(OSError):  # the status widget (DESK-20)
                self.feeds.sync(list(reg.nodes()), time.time())

    def network_changed(self) -> None:
        """NetworkManager connectivity or resume from sleep: probe everything now (CLI-07)."""
        self.due.clear()
        self.attempts.clear()

    def handle(self, conn: socket.socket) -> None:
        from wraithdock.client.cli import main

        with conn, conn.makefile("rwb") as f:
            for raw in f:
                request = json.loads(raw[:65536])
                if request.get("subscribe"):
                    with self.lock:
                        self.subscribers.append(conn)
                    threading.Event().wait()  # held open; broadcast() writes to it
                verb = [str(v) for v in request.get("verb", [])]
                code, output, error = captured(main, ["--json", *verb])
                reply = {"code": code, "output": output, "error": error}
                f.write((json.dumps(reply) + "\n").encode())
                f.flush()

    def serve(self) -> None:
        end_strays()  # CLI-20: what an earlier start of the unit left behind
        reg = registry.Registry()
        restore(reg, list(reg.nodes()))  # RLY-08: reachable or not; placeholders meanwhile
        with contextlib.suppress(OSError):
            status.setup(Path.home(), Path.home() / ".local/state/wraithdock/status-card")
        self.feeds = status.Feeds(local=status.Local())
        path = socket_path()
        path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(8)
        # logind's PrepareForSleep(false) means "resumed": probe everything at once (CLI-07)
        watcher = login_watcher()
        assert watcher.stdout is not None  # noqa: S101 - narrowing: stdout=PIPE
        events = watcher.stdout
        while True:
            ready, _, _ = select.select([server.fileno(), events.fileno()], [], [], 1.0)
            if server.fileno() in ready:
                conn, _ = server.accept()
                threading.Thread(target=self.handle, args=(conn,), daemon=True).start()
            if events.fileno() in ready and "PrepareForSleep (false" in events.readline():
                self.network_changed()
            self.step(time.monotonic())

    def step(self, now: float) -> None:
        """One probe round. A busy registry or a failing file is tried again on the next
        round instead of ending the service, and with it every launcher's state (CLI-19)."""
        try:
            self.tick(now)
        except (sqlite3.Error, OSError) as e:
            print(f"wraithdock: this round failed, the next one tries again: {e}", file=sys.stderr)


LOGIN_WATCHER = ["gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1"]
PR_SET_PDEATHSIG = 1  # prctl(2)


def _end_with_parent() -> None:
    """In the child before exec: SIGTERM when the service ends, however it ends."""
    import ctypes

    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


UNIT = "wraithdock.service"


def _session(pid: int) -> int | None:
    """The process session of `pid`; None once it has ended (a zombie has too)."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] == "Z" else int(fields[3])


def strays(own: int, members: list[int]) -> list[int]:
    """The processes of `members` left from an earlier start (CLI-20). Its helpers ran in its own
    session; what it launched for the user has a session of its own and is not among them. So a
    stray is a process whose session's leader has ended."""
    left = []
    for pid in members:
        sid = _session(pid)
        if pid != own and sid is not None and sid != own and _session(sid) is None:
            left.append(pid)
    return left


def end_strays(
    own: int | None = None,
    cgroup: Path = Path("/proc/self/cgroup"),
    root: Path = Path("/sys/fs/cgroup"),
) -> list[int]:
    """Ends the strays in the unit's control group. Started from a terminal the group is the
    terminal's, shared with the user's programs: then it ends nothing."""
    own = os.getpid() if own is None else own
    try:
        group = cgroup.read_text().splitlines()[0].split("::", 1)[1]
        members = [int(p) for p in (root / group.lstrip("/") / "cgroup.procs").read_text().split()]
    except (OSError, IndexError, ValueError):
        return []
    if not group.endswith(f"/{UNIT}"):
        return []
    left = strays(own, members)
    for pid in left:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGTERM)
    return left


def login_watcher(argv: list[str] | None = None) -> subprocess.Popen[str]:
    """logind's signals as text lines. The unit's KillMode=process keeps relays and ssh masters
    through a restart; this helper must end with the service, or each start leaves one (CLI-19)."""
    return subprocess.Popen(
        argv or LOGIN_WATCHER,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        preexec_fn=_end_with_parent,  # noqa: PLW1509 - only prctl, no locks taken
    )


# -- the terminal bridge (DESK-07..09) -----------------------------------------------------------


def tmux_argv(session: str) -> list[str]:
    """The node's tmux, letting a program's copy (OSC 52) through to this computer: tmux drops
    it unless set-clipboard is on, and one wrapped for tmux unless allow-passthrough is. `\\;`
    reaches tmux as its command separator through the node's shell."""
    return [
        "tmux", "start-server", "\\;", "set", "-s", "set-clipboard", "on",
        "\\;", "set", "-g", "allow-passthrough", "on",
        "\\;", "new-session", "-A", "-s", session,
    ]  # fmt: skip


def terminal(
    reg: registry.Registry,
    node: registry.Node,
    session: str = "main",
    stdin: int = 0,
    stdout: int = 1,
) -> int:
    """`ssh -t … tmux new-session -A -s <session>`, supervised (DESK-13, 14). The window stays
    open on loss: grey, with one still box; keys typed meanwhile are discarded, never replayed."""
    from wraithdock.client import attachments
    from wraithdock.client.cli import ssh_argv_tty

    session = SAFE.sub("", session) or "main"
    track = isinstance(reg, registry.Registry)
    pid = os.getpid()
    if track:
        with contextlib.suppress(OSError, ValueError):
            attachments.want_terminal(node.id, session)
            attachments.record_terminal_pid(node.id, session, pid)
    rng = random.SystemRandom()
    attempt = 0
    screen = outage.Screen(SAFE.sub("", node.name), session, stdin, stdout)
    screen.title()  # the window title; tmux may refine it
    try:
        with screen.raw():
            while True:
                # nobody would see a question ssh asks during an outage: it fails instead
                argv = ssh_argv_tty(node, tmux_argv(session), True, batch=screen.waiting)
                code = clipboard.relay(argv, clipboard.copy, stdin, stdout, screen)
                # 255 is ssh's own code; any other: tmux detached or exited, so the user ended it
                if code == 255 and not screen.cancelled:
                    attempt = 1 if screen.live else attempt + 1  # it was up: a fresh outage
                    screen.lost()
                    if screen.wait(machine.backoff(attempt, rng)):
                        # CLI-19: busy (another process writes) or gone: keep what we had
                        with contextlib.suppress(sqlite3.Error, LookupError):
                            node = reg.get(node.id)
                        continue
                screen.close()
                if track and not screen.cancelled:
                    with contextlib.suppress(OSError, ValueError):
                        attachments.drop_terminal(node.id, session)
                return ssh.EXIT_OFFLINE if screen.cancelled else 0
    finally:
        if track:
            with contextlib.suppress(OSError, ValueError):
                attachments.clear_terminal_pid(node.id, session, pid)
