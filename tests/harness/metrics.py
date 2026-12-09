"""The PRD-00 success metrics from one integration run's results (CHECKLIST 8.10).

    python tests/harness/metrics.py RESULTS_DIR... > metrics.md

RESULTS_DIR holds what the integration parts upload: JUnit files (`<part>.xml`) and the spike
reports (`spike-<scenario>.json`). Reconnect time is the spike's `seconds_to_interactive`;
survival and false-online come from the test cases that check them, by name.
"""

from __future__ import annotations

import json
import math
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

SURVIVAL = (
    "test_remote_work_survives",
    "test_client_service_restart_keeps_the_registry",
    "test_windows_reconcile_after_the_outage",
)
FALSE_ONLINE = (
    "test_node_reboot_ends_sessions_and_both_views_agree",
    "test_a_crashed_display_is_reported_lost_not_recovered",
    "test_a_restarted_display_ends_the_old_windows",
)
SECRETS = ("test_boots_unlocks_persists_and_leaves_other_disks_alone", "leak", "scan")


@dataclass(frozen=True)
class Case:
    name: str
    passed: bool


def cases(dirs: list[Path]) -> list[Case]:
    found = []
    for xml in sorted(p for d in dirs for p in d.rglob("*.xml")):
        for case in ET.parse(xml).iter("testcase"):  # noqa: S314 -- our own pytest output
            if case.find("skipped") is not None:
                continue
            bad = case.find("failure") is not None or case.find("error") is not None
            found.append(Case(case.get("name", ""), not bad))
    return found


def p95(values: list[float]) -> float:
    """Nearest-rank 95th percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _tally(found: list[Case], names: tuple[str, ...]) -> tuple[int, int]:
    picked = [c for c in found if any(c.name.startswith(n) or n in c.name for n in names)]
    return sum(c.passed for c in picked), len(picked)


def report(dirs: list[Path]) -> str:
    seconds = [
        float(json.loads(p.read_text(encoding="utf-8"))["seconds_to_interactive"])
        for d in dirs
        for p in sorted(d.rglob("spike-*.json"))
    ]
    found = cases(dirs)
    survived, survival_runs = _tally(found, SURVIVAL)
    honest, loss_runs = _tally(found, FALSE_ONLINE)
    clean, scans = _tally(found, SECRETS)
    reconnect = (
        f"p95 {p95(seconds):.1f} s over {len(seconds)} scenarios (max {max(seconds):.1f} s)"
        if seconds
        else "not measured"
    )

    def verdict(ok: bool, measured: int) -> str:
        return "not measured" if not measured else ("met" if ok else "MISSED")

    rows = [
        ("Reconnect after network return", "p95 < 10 s", reconnect,
         verdict(bool(seconds) and p95(seconds) < 10, len(seconds))),
        ("Workload survival", "100 %", f"{survived}/{survival_runs} cases",
         verdict(survived == survival_runs, survival_runs)),
        ('False "online" after node loss', "0", f"{loss_runs - honest} of {loss_runs} cases",
         verdict(honest == loss_runs, loss_runs)),
        ("Secrets in logs, mDNS or images", "0", f"{scans - clean} of {scans} scans",
         verdict(clean == scans, scans)),
    ]  # fmt: skip
    lines = ["| Metric | Target | Measured | Verdict |", "| --- | --- | --- | --- |"]
    lines += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.stdout.write(report([Path(a) for a in sys.argv[1:]]))
