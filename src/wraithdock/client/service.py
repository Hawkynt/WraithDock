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
import socket
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

from wraithdock.client import machine, registry, ssh

APPS = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "applications"
SAFE = re.compile(r"[^A-Za-z0-9._-]")


def socket_path() -> Path:
    return ssh.runtime_dir() / "wraithdock.sock"


# -- launchers (DESK-01..04) ---------------------------------------------------------------------


def launcher(node: registry.Node, app: dict[str, str]) -> tuple[str, str]:
    """(file name, content) of one desktop entry; remote strings never reach Exec unescaped."""
    app_id = SAFE.sub("", app["id"]).removesuffix(".desktop")[:120]
    name = "".join(c for c in app.get("name", app_id) if c.isprintable() and c not in "\n\r")[:80]
    state = "" if node.state == "online" else f" ({node.state})"
    entry = (
        "[Desktop Entry]\nType=Application\n"
        f"Name={name} on {node.name}{state}\n"
        f"Exec=wraithdock run {node.name} --gui --app {app_id}\n"
        f"Icon={'network-server' if node.state == 'online' else 'network-offline'}\n"
        f"Categories=WraithDock;\nX-WraithDock-Node={node.id}\nX-WraithDock-App={app_id}\n"
    )
    return f"wraithdock-{node.name}-{app_id}.desktop", entry


def write_launchers(node: registry.Node, apps: list[dict[str, str]], base: Path = APPS) -> int:
    """Atomic writes; launchers of apps that went away are removed (DESK-02)."""
    base.mkdir(parents=True, exist_ok=True)
    wanted = dict(launcher(node, a) for a in apps)
    for old in base.glob(f"wraithdock-{node.name}-*"):
        if old.name not in wanted:
            old.unlink()
    for name, entry in wanted.items():
        path = base / name
        if not path.exists() or path.read_text() != entry:
            partial = base / f".{name}.partial"
            partial.write_text(entry)
            partial.replace(path)
    return len(wanted)


# -- the probe loop ------------------------------------------------------------------------------


class Service:
    def __init__(self) -> None:
        self.subscribers: list[socket.socket] = []
        self.lock = threading.Lock()
        self.rng = random.SystemRandom()
        self.attempts: dict[str, int] = {}
        self.due: dict[str, float] = {}
        self.apps: dict[str, list[dict[str, str]]] = {}

    def broadcast(self, event: dict[str, object]) -> None:
        line = (json.dumps(event) + "\n").encode()
        with self.lock:
            for s in list(self.subscribers):
                try:
                    s.sendall(line)
                except OSError:
                    self.subscribers.remove(s)

    def tick(self, now: float) -> None:
        from wraithdock.client.cli import probe  # the CLI owns the probe/renew sequence

        reg = registry.Registry()
        for node in reg.nodes():
            if (
                not node.bound
                or now < self.due.get(node.id, 0)
                or not machine.wants_probe(node.state)
            ):
                continue
            before = node.state
            probe(reg, node)
            if node.state == "online":
                self.attempts[node.id] = 0
                self.due[node.id] = now + 30
                with contextlib.suppress(ConnectionError, RuntimeError, ValueError):
                    apps = ssh.rpc(node, "apps").get("apps")
                    if isinstance(apps, list):
                        self.apps[node.id] = [a for a in apps if isinstance(a, dict)]
            else:
                n = self.attempts[node.id] = self.attempts.get(node.id, 0) + 1
                self.due[node.id] = now + machine.backoff(n, self.rng)
            write_launchers(node, self.apps.get(node.id, []))  # the state shows in the name
            if node.state != before:
                self.broadcast(
                    {
                        "event": "state",
                        "node": node.name,
                        "state": node.state,
                        "error": node.last_error,
                    }
                )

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
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main(["--json", *verb])
                f.write(
                    (json.dumps({"code": code, "output": out.getvalue().strip()}) + "\n").encode()
                )
                f.flush()

    def serve(self) -> None:
        path = socket_path()
        path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(8)
        # logind's PrepareForSleep(false) means "resumed": probe everything at once (CLI-07)
        watcher = subprocess.Popen(
            ["gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert watcher.stdout is not None  # noqa: S101 - narrowing: stdout=PIPE
        events = watcher.stdout
        while True:
            ready, _, _ = select.select([server.fileno(), events.fileno()], [], [], 1.0)
            if server.fileno() in ready:
                conn, _ = server.accept()
                threading.Thread(target=self.handle, args=(conn,), daemon=True).start()
            if events.fileno() in ready and "PrepareForSleep (false" in events.readline():
                self.network_changed()
            self.tick(time.monotonic())


# -- the terminal bridge (DESK-07..09) -----------------------------------------------------------


def terminal(node_name: str) -> int:
    """`ssh -t … tmux new-session -A`, supervised: on loss, a status line and a retry; keys typed
    while offline are discarded, never replayed (RLY-04 applies to terminals too)."""
    from wraithdock.client.cli import ssh_argv_tty

    reg = registry.Registry()
    rng = random.SystemRandom()
    attempt = 0
    while True:
        node = reg.get(node_name)
        code = subprocess.call(ssh_argv_tty(node, ["tmux", "new-session", "-A", "-s", "wd"], True))
        if code in (0, 1):  # tmux detached or exited: the user ended it
            return 0
        attempt += 1
        delay = machine.backoff(attempt, rng)
        sys.stdout.write(
            f"\r\x1b[2K[{node.alias} offline - retrying in {delay:.0f} s, Ctrl-C to quit]"
        )
        sys.stdout.flush()
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            print()
            return 3
        if sys.stdin.isatty():
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
