"""Asking external tools for facts without ever hanging on one."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

TOOL_WAIT = 10.0  # s: what one tool may take before its part of the answer stays empty
KILL_WAIT = 1.0  # s: an ordinary process is gone long before
_stuck: dict[str, subprocess.Popen[str]] = {}  # program -> the one that could not be ended


def output(argv: Sequence[str], timeout: float = TOOL_WAIT, must_succeed: bool = False) -> str:
    """The tool's output, or "" when it is missing or hangs. A tool can block in the kernel where
    not even SIGKILL ends it (`lspci`, `fastfetch` on a device that does not wake up), so it is
    left behind rather than waited for, as `subprocess.run` does, and not started again while it
    is there. It holds none of this process's descriptors: sshd keeps a session open until they
    are closed, and refuses new ones after ten."""
    if (old := _stuck.get(argv[0])) is not None:
        if old.poll() is None:
            return ""
        del _stuck[argv[0]]
    try:
        tool = subprocess.Popen(
            list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, errors="replace",
        )  # fmt: skip
    except OSError:
        return ""
    try:
        text = tool.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        tool.kill()
        if tool.stdout:
            tool.stdout.close()
        try:
            tool.wait(KILL_WAIT)
        except subprocess.TimeoutExpired:
            _stuck[argv[0]] = tool
        return ""
    return "" if must_succeed and tool.returncode else text
