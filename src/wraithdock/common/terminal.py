"""The terminal emulator a program opens a window in, on a client or on a node's own screen."""

from __future__ import annotations

import shlex
import shutil

# Each one runs the argv after its flag (none: the argv follows directly).
KNOWN = (
    ("kgx", "--"),
    ("gnome-terminal", "--"),
    ("konsole", "-e"),
    ("xfce4-terminal", "-x"),
    ("foot", ""),
    ("kitty", ""),
    ("alacritty", "-e"),
    ("xterm", "-e"),
)


def emulator(configured: str = "") -> list[str]:
    """`configured` (a command line), else the first emulator found."""
    if configured:
        return shlex.split(configured)
    for name, flag in KNOWN:
        if shutil.which(name):
            return [name, *([flag] if flag else [])]
    raise LookupError("no terminal emulator found; set WRAITHDOCK_TERMINAL")
