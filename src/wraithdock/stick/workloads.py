"""Workload manifests and resolution (PRD-08 PROF-01..04, 13, 16, 19..26; PRD-02 IMG-29).

A workload is a TOML manifest in `workloads/`: repository packages, optional ones offered on the
Individual packages tab, AUR packages built at creation, GitHub release assets (own tools), and
services to enable or to ship disabled. Resolution turns the profile's workloads plus its explicit
additions and removals into one package set, remembering which workloads asked for each package.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Any

from wraithdock.stick import sources
from wraithdock.stick.model import StickConfig

HEADROOM = 1.2  # IMG-29: refuse sticks smaller than estimate + 20 %
BASE_MIB = 2048  # ESP, filesystem metadata and logs before any package


@dataclass(frozen=True)
class Asset:
    """A GitHub release asset installed under /opt/<name> (PROF-26)."""

    name: str
    repo: str
    pattern: str
    source: str = ""


@dataclass(frozen=True)
class Workload:
    id: str
    name: str
    description: str
    packages: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    aur: tuple[str, ...] = ()
    aur_optional: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    services_disabled: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    licence: str = ""
    assets: tuple[Asset, ...] = ()
    first_boot: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def parse(workload_id: str, text: str) -> Workload:
    data: dict[str, Any] = tomllib.loads(text)
    if data.pop("schema", None) != 1:
        raise ValueError(f"workload {workload_id}: unsupported schema")
    assets = tuple(Asset(**a) for a in data.pop("assets", []))
    first_boot = {k: tuple(v) for k, v in data.pop("first_boot", {}).items()}
    lists = {k: tuple(v) for k, v in data.items() if isinstance(v, list)}
    return Workload(id=workload_id, **(data | lists), assets=assets, first_boot=first_boot)


def catalog() -> dict[str, Workload]:
    root = files("wraithdock.stick") / "workloads"
    entries = sorted((e for e in root.iterdir() if e.name.endswith(".toml")), key=lambda e: e.name)
    return {e.name[:-5]: parse(e.name[:-5], e.read_text(encoding="utf-8")) for e in entries}


@dataclass(frozen=True)
class Selection:
    packages: Mapping[str, tuple[str, ...]]  # package -> workloads (or "added") that want it
    aur: Mapping[str, tuple[str, ...]]
    assets: tuple[Asset, ...]
    services: tuple[str, ...]
    services_disabled: tuple[str, ...]
    first_boot: Mapping[str, tuple[str, ...]]
    licences: tuple[str, ...]


def resolve(config: StickConfig, workloads: Mapping[str, Workload]) -> Selection:
    """Workloads preselect, the profile's additions and removals adjust (PROF-23, 25)."""
    if unknown := [w for w in config.workloads if w not in workloads]:
        raise ValueError(f"unknown workloads: {', '.join(unknown)}")
    chosen = [workloads[w] for w in config.workloads]
    offered = {p for w in chosen for p in w.optional + w.aur_optional}
    packages: dict[str, list[str]] = {}
    aur: dict[str, list[str]] = {}
    for w in chosen:
        for p in w.packages:
            packages.setdefault(p, []).append(w.id)
        for p in w.aur:
            aur.setdefault(p, []).append(w.id)
    required = {p: ws for p, ws in packages.items() if "core" in ws}
    if blocked := sorted(set(config.remove_packages) & set(required)):
        raise ValueError(f"required by core, cannot be removed: {', '.join(blocked)}")
    for p in config.remove_packages:
        packages.pop(p, None)
        aur.pop(p, None)
    built = {q for w in chosen for q in w.aur_optional}
    for p in config.add_packages:  # aur:, git+ and /dir additions are built (PROF-24)
        target = aur if p in built or sources.is_source(p) else packages
        target.setdefault(p, []).append("added" if p not in offered else "optional")
    return Selection(
        packages={p: tuple(ws) for p, ws in sorted(packages.items())},
        aur={p: tuple(ws) for p, ws in sorted(aur.items())},
        assets=tuple(a for w in chosen for a in w.assets),
        services=tuple(dict.fromkeys(s for w in chosen for s in w.services)),
        services_disabled=tuple(dict.fromkeys(s for w in chosen for s in w.services_disabled)),
        first_boot={k: tuple(v) for w in chosen for k, v in w.first_boot.items()},
        licences=tuple(w.licence for w in chosen if w.licence),
    )


# -- the Arch sync database: names and sizes -----------------------------------------------------

Pacman = Callable[[list[str]], str]


def pacman(argv: list[str]) -> str:
    return subprocess.run(["pacman", *argv], capture_output=True, text=True, check=False).stdout


def missing(names: Iterable[str], run: Pacman = pacman) -> list[str]:
    """Names that are neither a repository package nor a group (PROF-13: fail, never skip)."""
    known = set(run(["-Slq"]).split()) | set(run(["-Sgq"]).split())
    return sorted(n for n in names if n not in known)


_UNITS = {"B": 1 / 2**20, "KiB": 1 / 1024, "MiB": 1.0, "GiB": 1024.0}


def installed_mib(names: Iterable[str], run: Pacman = pacman) -> float:
    """Installed size of the packages with all their dependencies (`pacman -Sp` resolves them)."""
    targets = list(names)
    if not targets:
        return 0.0
    resolved = run(["-Sp", "--noconfirm", "--print-format", "%n", *targets]).split()
    info = run(["-Si", *dict.fromkeys(resolved)])
    sizes = re.findall(r"^Installed Size\s*:\s*([\d.,]+)\s*(B|KiB|MiB|GiB)", info, re.M)
    return sum(float(v.replace(",", ".")) * _UNITS[u] for v, u in sizes)


def required_bytes(estimate_mib: float) -> int:
    return int((estimate_mib + BASE_MIB) * HEADROOM * 2**20)
