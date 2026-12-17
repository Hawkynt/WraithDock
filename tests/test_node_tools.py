"""External tools the node asks for facts, which may hang for good (NODE-08, NODE-18)."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from wraithdock.node import desktop, tools


@pytest.fixture
def unkillable(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[subprocess.Popen[str]]]:
    """Processes SIGKILL does not end, like one that waits in the kernel for a device."""
    kill, start = subprocess.Popen.kill, subprocess.Popen
    started: list[subprocess.Popen[str]] = []

    def popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        process: subprocess.Popen[str] = start(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(tools, "_stuck", {})
    monkeypatch.setattr(tools, "KILL_WAIT", 0.1)
    monkeypatch.setattr(subprocess.Popen, "kill", lambda self: None)
    monkeypatch.setattr(subprocess, "Popen", popen)
    yield started
    for process in started:
        kill(process)
        process.wait()


def test_a_tool_that_cannot_be_killed_is_left_behind_and_not_started_again(
    unkillable: list[subprocess.Popen[str]],
) -> None:
    before = time.monotonic()
    assert tools.output(["sleep", "30"], timeout=0.2) == ""
    assert tools.output(["sleep", "30"], timeout=0.2) == ""
    assert time.monotonic() - before < 5
    assert len(unkillable) == 1, "a second one would hang beside the first"
    unkillable[0].terminate()  # the device is back
    unkillable[0].wait()
    assert tools.output(["sleep", "0"], timeout=5) == ""
    assert len(unkillable) == 2


def test_output_of_a_failed_tool_counts_only_where_asked(tmp_path: Path) -> None:
    failing = ["sh", "-c", "echo partial; exit 3"]
    assert tools.output(failing) == "partial\n"
    assert tools.output(failing, must_succeed=True) == ""
    assert tools.output([str(tmp_path / "missing")]) == ""


def test_the_widget_keeps_what_it_knew_when_the_details_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NODE-18: the status goes on, with the facts of the last answer."""
    monkeypatch.setattr(desktop, "_out", lambda argv: "OS: Arch Linux x86_64\n")
    monkeypatch.setattr(desktop, "_probe", lambda: desktop.Net(True, ("192.168.0.131",)))
    monkeypatch.setattr(desktop, "_wifi", lambda: ())
    monkeypatch.setattr(desktop, "FULL_EVERY", -1.0)
    feeder = desktop.Feeder(tmp_path, keep=False)
    monkeypatch.setattr(desktop, "_out", lambda argv: "")
    texts = [feeder.step() for _ in range(6)]
    assert "Arch Linux x86_64" in texts[-1]
