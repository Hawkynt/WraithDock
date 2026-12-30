"""What the managers started, on the node's own screen too (PRD-03 NODE-21)."""

from __future__ import annotations

import os
import pty
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from wraithdock.common import terminal
from wraithdock.node import mirror, sessions

TERM = ["xfce4-terminal", "-x"]


class Node:
    """tmux and the display unit as the node's user manager answers."""

    def __init__(self) -> None:
        self.sessions: list[str] = []
        self.hung = False  # tmux does not answer in time (a busy node)
        self.display = ""  # the display unit's invocation id; "" while it does not run

    def __call__(self, argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if argv[0] == "tmux" and self.hung:
            raise subprocess.TimeoutExpired(argv, 10)
        if argv[0] == "tmux":
            code, out = (0, "".join(f"{s}\n" for s in self.sessions)) if self.sessions else (1, "")
        elif "is-active" in argv:
            code, out = (0, "active\n") if self.display else (3, "inactive\n")
        else:
            code, out = 0, f"{self.display}\n"
        return subprocess.CompletedProcess(argv, code, out, "")


def watch() -> tuple[Node, list[list[str]], mirror.Mirror]:
    node, opened = Node(), list[list[str]]()
    return node, opened, mirror.Mirror(TERM, node, opened.append)


def test_each_terminal_session_opens_here_once() -> None:
    node, opened, m = watch()
    node.sessions = ["main", "tui-btop"]
    m.step()
    assert opened == [mirror.local_terminal(TERM, "main"), mirror.local_terminal(TERM, "tui-btop")]
    m.step()
    assert len(opened) == 2  # the window closed here, the session still runs: not again
    node.sessions = ["main"]
    m.step()
    node.sessions = ["main", "tui-btop"]  # started anew from a manager
    m.step()
    assert opened[-1] == mirror.local_terminal(TERM, "tui-btop") and len(opened) == 3


def test_a_listing_that_hung_opens_no_terminal_a_second_time() -> None:
    """NODE-21: a busy node's tmux runs out of time; that is no answer, not "no sessions", so the
    terminals already open here are not opened once more when it answers again."""
    node, opened, m = watch()
    node.sessions = ["main", "wd"]
    m.step()
    node.hung = True
    m.step()
    node.hung = False
    m.step()
    assert len(opened) == 2


def test_the_shared_display_is_joined_once_each_time_it_starts() -> None:
    node, opened, m = watch()
    m.step()
    assert opened == []  # no remote app yet, no display
    node.display = "4f1c"
    m.step()
    m.step()
    (attach,) = opened
    assert attach[:3] == ["xpra", "attach", f":{sessions.DISPLAY}"]
    assert "--sharing=yes" in attach and "--opengl=no" in attach
    node.display = "9e02"  # the display was started anew
    m.step()
    assert len(opened) == 2


def test_no_tmux_and_no_display_mean_nothing_to_show() -> None:
    node, opened, m = watch()

    def gone(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(argv[0])

    m.run = gone
    m.step()
    assert opened == []


@pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
def test_a_real_tmux_session_opens_a_terminal_attached_to_it(tmp_path: Path) -> None:
    """The process is real: tmux on a private socket directory."""
    env = {**os.environ, "TMUX_TMPDIR": str(tmp_path)}
    env.pop("TMUX", None)
    subprocess.run(["tmux", "new-session", "-d", "-s", "main", "sleep", "30"], env=env, check=True)
    try:
        opened: list[list[str]] = []

        def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            if argv[0] != "tmux":
                return subprocess.CompletedProcess(argv, 3, "", "")
            return subprocess.run(argv, env=env, capture_output=True, text=True, check=False)

        mirror.Mirror(TERM, run, opened.append).step()
        assert opened == [mirror.local_terminal(TERM, "main")]
    finally:
        subprocess.run(["tmux", "kill-server"], env=env, check=False)


def _tmux(env: dict[str, str], *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["tmux", *argv], env=env, capture_output=True, text=True, check=False)


def _until(test: Callable[[], bool]) -> bool:
    for _ in range(100):
        if test():
            return True
        time.sleep(0.02)
    return False


def _in_a_terminal(env: dict[str, str], name: str) -> tuple[int, int]:
    """The local terminal's command on a pty of its own, as the emulator runs it."""
    argv = mirror.local_terminal([], name)
    env = {**env, "TERM": "xterm-256color"}  # what a terminal window sets; tmux needs one
    pid, master = pty.fork()
    if pid == 0:  # the child: the pty is its controlling terminal, as in the emulator
        os.execvpe(argv[0], argv, env)  # noqa: S606 -- the argv is the mirror's own
    assert _until(lambda: _tmux(env, "list-clients", "-t", f"={name}").stdout.strip() != "")
    return pid, master


@pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
def test_closing_the_terminal_on_the_node_ends_the_session_detaching_does_not(
    tmp_path: Path,
) -> None:
    """The node's own screen has the say over its hardware: its window closed, the session ends
    for every viewer. A detach (prefix d) only leaves the view, as from a manager."""
    env = {**os.environ, "TMUX_TMPDIR": str(tmp_path)}
    env.pop("TMUX", None)
    for name in ("closed", "detached"):
        _tmux(env, "new-session", "-d", "-s", name, "sleep", "30")
    try:
        pid, master = _in_a_terminal(env, "closed")
        os.close(master)  # the window is closed: the terminal hangs up
        os.waitpid(pid, 0)
        assert _until(lambda: _tmux(env, "has-session", "-t", "=closed").returncode != 0)
        pid, master = _in_a_terminal(env, "detached")
        _tmux(env, "detach-client", "-s", "=detached")
        os.waitpid(pid, 0)
        os.close(master)
        assert _tmux(env, "has-session", "-t", "=detached").returncode == 0
    finally:
        _tmux(env, "kill-server")


def test_the_terminal_is_the_configured_one_else_the_first_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: name if name in ("foot", "xterm") else None)
    assert terminal.emulator() == ["foot"]
    assert terminal.emulator("kitty --single-instance") == ["kitty", "--single-instance"]
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(LookupError):
        terminal.emulator()


def test_mirror_has_a_program_name_of_its_own() -> None:
    """tileWin skips an autostart entry whose program already runs: every manager keeps a
    `wraithdock-node` running on the node."""
    import tomllib

    scripts = tomllib.loads(Path("pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["wraithdock-mirror"] == "wraithdock.node.cli:mirror"
    assert "Exec=wraithdock-mirror\n" in mirror.AUTOSTART and "OnlyShowIn" not in mirror.AUTOSTART
    pkgbuild = Path("packaging/arch/PKGBUILD").read_text()
    assert (
        '"$srcdir/tree/usr/bin/wraithdock-mirror" "$pkgdir/usr/bin/wraithdock-mirror"' in pkgbuild
    )
    # a node from the package (no stick) gets the same entry as a stick
    assert Path("packaging/arch/wraithdock-mirror.desktop").read_text() == mirror.AUTOSTART
    assert '"$pkgdir/etc/xdg/autostart/wraithdock-mirror.desktop"' in pkgbuild
