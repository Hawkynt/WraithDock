"""Hardware a workload needs from the PC the stick runs on (PRD-08 PROF-20).

The stick moves between PCs, so a missing capability is reported in `wraithdock-node status`
and on the console, never made a boot failure: the same stick may run VMs on the next PC.
"""

from __future__ import annotations

import json
from pathlib import Path

NEEDS = {
    "kvm": "VT-x/AMD-V (hardware virtualisation, enabled in the firmware)",
    "vulkan": "a Vulkan driver for this PC's GPU",
}


def present(root: Path = Path("/")) -> set[str]:
    have = set()
    try:
        flags = (root / "proc/cpuinfo").read_text().split()
    except OSError:
        flags = []
    if "vmx" in flags or "svm" in flags or (root / "dev/kvm").exists():
        have.add("kvm")
    icds = list((root / "usr/share/vulkan/icd.d").glob("*.json"))
    if icds and list((root / "dev/dri").glob("renderD*")):
        have.add("vulkan")
    return have


def wanted(root: Path = Path("/")) -> dict[str, list[str]]:
    """capability -> the installed workloads (by name) that need it."""
    from wraithdock.stick import workloads

    try:
        manifest = json.loads((root / "var/lib/wraithdock/manifest.json").read_text())
    except (OSError, ValueError):
        return {}
    catalog = workloads.catalog()
    out: dict[str, list[str]] = {}
    for wid in manifest.get("selected_workloads", []):
        if wid in catalog:
            for need in catalog[wid].requires:
                out.setdefault(need, []).append(catalog[wid].name)
    return out


def missing(root: Path = Path("/")) -> list[str]:
    have = present(root)
    return [
        f"{NEEDS.get(need, need)} for {', '.join(names)}"
        for need, names in sorted(wanted(root).items())
        if need not in have
    ]
