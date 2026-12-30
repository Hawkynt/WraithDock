"""What the managers started, on the node's own screen too (PRD-03 NODE-21).

`wraithdock-mirror` runs in the node's graphical session (XDG autostart). It joins the shared
display as one more Xpra client, so the remote apps' windows show here as well, and opens a local
terminal on every tmux session as it appears. tmux and Xpra let any number of viewers in at once,
so a manager and the node's own screen control the same windows and panes.

The node's own screen has the say over its hardware: closing a local terminal window ends that
session for every viewer, and closing an app's window closes the app. Detaching (tmux prefix d) or
disconnecting the local display client only leaves the view, which then stays closed until that
session or the display starts anew.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from wraithdock.node.sessions import DISPLAY

UNIT = f"wraithdock-display@{DISPLAY}.service"
INTERVAL = 3.0
AUTOSTART = """[Desktop Entry]
Type=Application
Name=WraithDock on this screen
Comment=The remote apps and terminals the managers started, on this screen too
Exec=wraithdock-mirror
NoDisplay=true
"""
Run = Callable[..., "subprocess.CompletedProcess[str]"]


# The terminal hangs up when its window closes (SIGHUP to the shell and the tmux client in it): the
# trap then ends the session. A detach or a session that ended returns without a hangup.
CLOSE_ENDS = 'trap \'tmux kill-session -t "=$1"\' HUP; tmux attach-session -t "=$1"'


def local_terminal(terminal: Sequence[str], name: str) -> list[str]:
    """A local terminal on exactly the tmux session `name` ("=": tmux would otherwise take one
    whose name starts with it). The name is an argument of the shell, never part of its code."""
    return [*terminal, "sh", "-c", CLOSE_ENDS, "wraithdock-mirror", name]


def _open(argv: list[str]) -> None:
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


class Mirror:
    def __init__(
        self,
        terminal: Sequence[str],
        run: Run = subprocess.run,
        open_: Callable[[list[str]], None] = _open,
    ) -> None:
        self.terminal = list(terminal)
        self.run = run
        self.open = open_
        self.shown: set[str] = set()  # the tmux sessions with a local terminal since they started
        self.joined = ""  # the display's invocation the local view joined

    def _ask(self, *argv: str) -> subprocess.CompletedProcess[str] | None:
        try:
            return self.run(list(argv), capture_output=True, text=True, check=False, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def sessions(self) -> set[str] | None:
        """The running tmux sessions; None when tmux gave no answer in time (a busy node)."""
        done = self._ask("tmux", "list-sessions", "-F", "#{session_name}")
        if done is None:
            return None
        if done.returncode != 0:
            return set()  # no server: no session
        return {line for line in done.stdout.splitlines() if line}

    def display(self) -> str:
        """The running display's invocation id, "" while it does not run."""
        active = self._ask("systemctl", "--user", "is-active", UNIT)
        if active is None or active.returncode != 0:
            return ""
        shown = self._ask("systemctl", "--user", "show", "-p", "InvocationID", "--value", UNIT)
        return shown.stdout.strip() if shown and shown.returncode == 0 else ""

    def step(self) -> None:
        running = self.sessions()
        if running is not None:  # NODE-21: no answer is not "no sessions"; it opens nothing again
            for name in sorted(running - self.shown):
                self.open(local_terminal(self.terminal, name))
            self.shown = running
        invocation = self.display()
        if invocation and invocation != self.joined:
            self.open(
                ["xpra", "attach", f":{DISPLAY}", "--sharing=yes", "--splash=no", "--opengl=no"]
            )
        if invocation:
            self.joined = invocation


def run(terminal: Sequence[str], interval: float = INTERVAL) -> int:
    """Once per session: a second start finds the lock taken and ends."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    lock = (runtime / "wraithdock-mirror.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0
    mirror = Mirror(terminal)
    while True:
        mirror.step()
        time.sleep(interval)
