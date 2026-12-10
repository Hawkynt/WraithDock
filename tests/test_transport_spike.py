"""M0 transport spike (PRD-01 SPK-05, SPK-06, AC-1, AC-2): remote work survives losing the client.

Each scenario breaks the client's side, restores it, re-attaches with stock `xpra attach` and checks
that nothing on the node noticed: the same Xpra, tmux and fixture processes, a counter that kept
ticking, the unsaved text, an unbroken scrollback, and a build job that finished meanwhile. What the
client showed during the outage and the time back to interactive are written to TEST_RESULTS_DIR
as `spike-<scenario>.json` for the spike report; they are findings, not assertions.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

import pytest

from fixtures.pattern import verify
from harness.lab import Lab, docker, wait

pytestmark = pytest.mark.os_integration

TEXT = "unsaved work"
GAP = 20.0  # longer than the client's ServerAlive window (15 s), so its SSH link really dies
LONG_GAP = float(os.environ.get("WD_LONG_GAP", "1800"))


def interactive(lab: Lab) -> None:
    lab.interactive()


@pytest.fixture(scope="module")
def session(lab: Lab) -> Lab:
    """The client attached, the unsaved text typed through the client's own display."""
    lab.attach()
    interactive(lab)
    lab.client_input("type", "--delay", "50", TEXT)
    wait("unsaved text", lambda: lab.counter().text == TEXT)
    return lab


def outage(lab: Lab, seconds: float) -> list[str]:
    lab.link_down(lab.client)
    time.sleep(seconds)
    during = lab.client_windows()
    lab.link_up(lab.client)
    return during


def client_kill(lab: Lab) -> list[str]:
    lab.kill_client()
    time.sleep(2)
    return lab.client_windows()


def client_reboot(lab: Lab) -> list[str]:
    lab.reboot(lab.client)
    return lab.client_windows()


def client_suspend(lab: Lab) -> list[str]:
    """Suspend of the client (CMP-05): every client process frozen past the keepalive, then
    thawed with the clock jumped, as after a laptop's sleep."""
    docker("pause", lab.client)
    time.sleep(GAP)
    docker("unpause", lab.client)
    return lab.client_windows()


def ssh_killed(lab: Lab) -> list[str]:
    """The SSH connection dies (CMP-05) while the client itself runs on."""
    lab.user(lab.client, "pkill", "-KILL", "-x", "ssh", check=False)
    time.sleep(2)
    return lab.client_windows()


# Each breaks the client's side and returns the fixture windows its display showed meanwhile.
SCENARIOS: dict[str, Callable[[Lab], list[str]]] = {
    "link_drop": lambda lab: outage(lab, GAP),
    "client_kill": client_kill,
    "client_reboot": client_reboot,
    "client_suspend": client_suspend,
    "ssh_killed": ssh_killed,
    "long_gap": lambda lab: outage(lab, LONG_GAP),
}


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_remote_work_survives(session: Lab, scenario: str, results: Path) -> None:
    lab = session
    pids = {unit: lab.unit_pid(lab.node, unit) for unit in ("wd-xpra", "wd-tmux")}
    before = lab.counter()
    first, last = verify(lab.scrollback())
    job = f"/home/dev/build-{scenario}.out"
    lab.user(lab.client, "ssh", f"dev@{lab.node_host}.local",
             f"tmux new-window -d -t wd 'sleep 10; echo built > {job}'")  # fmt: skip

    during = SCENARIOS[scenario](lab)
    restored = time.monotonic()
    lab.attach()
    interactive(lab)
    to_interactive = time.monotonic() - restored

    after = lab.counter()
    scrolled = verify(lab.scrollback())
    report = {
        "scenario": scenario,
        "xpra": lab.user(lab.node, "xpra", "--version"),
        "client_windows_during_outage": len(during),
        "client_windows_after": len(lab.client_windows()),
        "seconds_to_interactive": round(to_interactive, 1),
        "pids": pids,
        "before": asdict(before) | {"inputs": len(before.inputs)},
        "after": asdict(after) | {"inputs": len(after.inputs)},
        "scrollback": {"before": [first, last], "after": list(scrolled)},
    }
    (results / f"spike-{scenario}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    assert {unit: lab.unit_pid(lab.node, unit) for unit in pids} == pids
    assert (after.pid, after.text) == (before.pid, TEXT)
    assert after.counter > before.counter
    assert scrolled[0] <= first and scrolled[1] > last
    wait("build job", lambda: lab.user(lab.node, "cat", job, check=False) == "built", 30)
