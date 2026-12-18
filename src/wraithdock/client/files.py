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
