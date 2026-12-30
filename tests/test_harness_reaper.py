"""The lab leaves nothing behind, also when the test run is killed (PRD-10 TEST-09)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from harness import lab


def _gone_pid() -> int:
    done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"],
                          capture_output=True, text=True, check=True)  # fmt: skip
    return int(done.stdout)


def test_what_a_run_that_is_gone_made_is_stale() -> None:
    """TEST-09: a container labelled with a run that no longer exists is left over; one of a
    run that still runs, this one, is not, and neither is one with a label that is no pid."""
    gone = _gone_pid()
    rows = f"aaa {gone}\nbbb {os.getpid()}\nccc not-a-pid\n\n"
    assert lab.stale(rows) == ["aaa"]


def test_every_container_and_network_carries_its_run() -> None:
    assert lab.owned() == ["--label", f"{lab.RUN_LABEL}={os.getpid()}"]


def test_the_reaper_removes_the_run_s_containers_once_the_run_is_gone(tmp_path: Path) -> None:
    """TEST-09: killed, a run never reaches its teardown; its watcher still removes what it made."""
    calls = tmp_path / "calls"
    fake = tmp_path / "docker"
    fake.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {calls}\n'
        'case "$1 $2" in "ps -aq") echo c1;; "network ls") echo n1;; esac\n'
    )
    fake.chmod(0o755)
    run = subprocess.Popen(["sleep", "0.3"])
    reaper = lab.start_reaper(
        run.pid, env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"}
    )
    run.wait()
    assert reaper.wait(timeout=10) == 0
    label = f"label={lab.RUN_LABEL}={run.pid}"
    assert calls.read_text().splitlines() == [
        f"ps -aq --filter {label}",
        "rm -f c1",
        f"network ls -q --filter {label}",
        "network rm n1",
    ]
