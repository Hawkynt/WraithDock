"""A node's files in this computer's file manager and file dialogs (PRD-06 DESK-21).

Nothing here moves a byte: GVFS mounts the node's home over OpenSSH's SFTP with the alias and
login certificate of the generated ssh_config, and the file manager copies and moves. This
module names the location, opens it, and keeps one GTK bookmark per bound node, which file
dialogs and file managers show in their sidebar.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

from wraithdock.client import registry

MARK = " (WraithDock)"  # ends the label of every bookmark this module manages
USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")  # a login name, never a path
Run = Callable[..., subprocess.CompletedProcess[str]]


def location(node: registry.Node) -> str:
    """The node's home through its alias; the root of the node when its user is no plain name."""
    home = f"home/{node.user}" if USER.match(node.user) else ""
    return f"sftp://{node.alias}/{home}"


def bookmarks_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "gtk-3.0" / "bookmarks"  # GTK 3 and 4 read it, so do most file managers


def bookmarks(text: str, nodes: Iterable[registry.Node]) -> str:
    """`text` with one entry per bound node and none for any other; lines of anyone else stay
    as they were."""
    kept = [line for line in text.splitlines(keepends=True) if not line.rstrip("\n").endswith(MARK)]
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    ours = sorted(
        (n.name, f"{location(n)} {n.name}{MARK}\n")
        for n in nodes
        if n.bound and registry.SAFE_NAME.match(n.name)
    )
    return "".join(kept) + "".join(line for _, line in ours)


def write_bookmarks(
    nodes: Iterable[registry.Node], path: Path | None = None, enabled: bool = True
) -> bool:
    """Atomically, and only when something changes. True when the file was written."""
    path = path or bookmarks_path()
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    after = bookmarks(before, nodes if enabled else ())
    if after == before:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.partial")
    partial.write_text(after, encoding="utf-8")
    partial.replace(path)
    return True


def sync(nodes: Iterable[registry.Node]) -> bool:
    """The sidebar entries as the settings want them (DESK-05)."""
    from wraithdock.client import settings

    return write_bookmarks(nodes, enabled=settings.load().file_bookmarks)


def open_files(node: registry.Node, run: Run = subprocess.run) -> str:
    """Mounts the node's home and opens it in the file manager. "" when it opened, else why not.
    `gio mount` also fails, in the user's language, for a location already mounted: whether
    the folder can be reached is asked separately."""
    if not shutil.which("gio"):
        return "needs gio and gvfs (with its SFTP backend) on this computer"
    where = location(node)
    quiet = {"capture_output": True, "text": True, "stdin": subprocess.DEVNULL, "check": False}
    try:
        mounted = run(["gio", "mount", "--", where], timeout=60, **quiet)
        reached = run(["gio", "info", "-a", "standard::type", "--", where], timeout=30, **quiet)
        if reached.returncode:
            return (mounted.stderr or reached.stderr).strip() or f"cannot reach {where}"
        opened = run(["gio", "open", "--", where], timeout=30, **quiet)
    except subprocess.TimeoutExpired:
        return f"{where} did not answer"
    return opened.stderr.strip() if opened.returncode else ""


MOUNTED = re.compile(r"-> sftp://(wd-[a-z0-9-]+)/", re.M)  # the aliases are ours (ssh_config)
RETRY_S = 60.0  # a mount that failed is tried again after this long, not on every tick
AWAY_S = 60.0  # offline for this long before the forced unmount, which cuts every open file off
UNDECIDED = ("unknown", "probing")  # states that say nothing yet about whether the node is away


def _listed() -> str:
    try:
        done = subprocess.run(
            ["gio", "mount", "-l"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout


def _launch(argv: list[str]) -> Callable[[], bool]:
    """gio in the background; answers whether it still runs."""
    child = subprocess.Popen(  # an argv list of fixed words and our own alias; no gio: OSError
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )  # in the service's own session: a helper that a later start ends (CLI-20)
    return lambda: child.poll() is None


class Mounts:
    """While a node is online its home is mounted, so a file manager that lists mounts but no
    network bookmarks (failBrauwser) shows it at once (DESK-21); disconnected, unbound or
    switched off, or offline for AWAY_S, the mount goes, so nothing hangs on a node that is away.
    A probe under way or a short absence leaves it alone. gio runs in the background: the
    service's tick never waits on a node."""

    def __init__(
        self,
        listed: Callable[[], str] = _listed,
        launch: Callable[[list[str]], Callable[[], bool]] = _launch,
    ) -> None:
        self.listed = listed
        self.launch = launch
        self.busy: dict[str, Callable[[], bool]] = {}
        self.tried: dict[str, float] = {}
        self.away: dict[str, float] = {}  # offline since

    def sync(self, nodes: Iterable[registry.Node], enabled: bool, now: float) -> None:
        want: dict[str, str] = {}
        keep: set[str] = set()  # not mounted now, but not unmounted either
        for n in nodes:
            if not (enabled and n.bound and registry.SAFE_NAME.match(n.name)):
                continue
            if n.state == "online":
                want[n.alias] = location(n)
                self.away.pop(n.alias, None)
            elif n.state in UNDECIDED or (
                n.state == "offline" and now - self.away.setdefault(n.alias, now) < AWAY_S
            ):
                keep.add(n.alias)
        mounted = set(MOUNTED.findall(self.listed()))
        for alias in sorted(mounted - want.keys() - keep):
            self.start(alias, ["gio", "mount", "-u", "-f", "--", f"sftp://{alias}/"])
        for alias in sorted(want.keys() - mounted):
            waited = now - self.tried.get(alias, -RETRY_S) >= RETRY_S
            if waited and self.start(alias, ["gio", "mount", "--", want[alias]]):
                self.tried[alias] = now
        for alias in mounted & want.keys():
            self.tried.pop(alias, None)

    def start(self, alias: str, argv: list[str]) -> bool:
        running = self.busy.get(alias)
        if running is not None and running():
            return False
        try:
            self.busy[alias] = self.launch(argv)
        except OSError:
            return False
        return True
