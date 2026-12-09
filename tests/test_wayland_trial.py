"""Xpra's experimental Wayland backend, tried against the fixture app (PRD-11 CMP-03).

A trial, not a gate: it starts `xpra start --backend=wayland` on the lab node, launches the
fixture under it when the server comes up, and writes what happened to TEST_RESULTS_DIR as
`wayland-trial.json`. It fails only when the README and docs/compatibility disagree with that
outcome: the "Wayland GUI (node)" row stays Experimental until the trial shows a window.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.lab import Lab
from test_compatibility import compat, table

pytestmark = pytest.mark.os_integration

TRIAL = (
    "cd /home/dev; timeout 25 xpra start :120 --backend=wayland --daemon=no --mdns=no "
    "--systemd-run=no --start='python3 /opt/wd/fixtures/counter.py wd-wayland.json' "
    ">wd-wayland.log 2>&1 & sleep 15; "
    "xpra info :120 2>/dev/null | grep -c 'title=wd-fixture' || true; "
    "wait; tail -n 15 wd-wayland.log"
)


def test_the_wayland_backend_trial_is_recorded(lab: Lab, results: Path) -> None:
    out = lab.user(lab.node, "sh", "-c", TRIAL, check=False).splitlines()
    windows = int(out[0]) if out and out[0].isdigit() else 0
    finding = {
        "xpra": lab.user(lab.node, "xpra", "--version"),
        "windows": windows,
        "log": out[1:],
    }
    (results / "wayland-trial.json").write_text(json.dumps(finding, indent=2), encoding="utf-8")
    status = {r[0]: r[1] for r in table(compat(), "Workload / environment")}
    if windows == 0:
        assert status["Wayland GUI (node)"] in ("Experimental", "Broken"), finding
