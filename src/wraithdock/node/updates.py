"""Updates and workloads on a running node (PRD-08 PROF-08..12, PROF-15).

- `first_boot`: the vendor installs a stick could not carry (PROF-08), run once as the development
  user by `wraithdock-first-boot.service` from the list the build left in /usr/share/wraithdock.
- `agents`: each tool's own update path, with versions before and after (PROF-09).
- `system`: a full `pacman -Syu`, never partial, after warning about kernel, Xpra and systemd;
  never reboots, never touches sessions (PROF-10, 11). Every step is logged to the journal as
  `wraithdock-update` (PROF-12).
- `workloads add/remove`: the wizard's manifests applied to the running system (PROF-15).
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

FIRST_BOOT = Path("/usr/share/wraithdock/first-boot.json")
WATCHED = ("linux", "linux-lts", "linux-zen", "xpra", "systemd")
Run = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def log(message: str, run: Run = _run) -> None:
    """To the node journal under `wraithdock-update`, and to the user."""
    print(message)
    subprocess.run(
        ["systemd-cat", "-t", "wraithdock-update"], input=message, text=True, check=False
    )


# -- agents (npm into the user's own prefix: no root, no system package conflicts) ---------------


def npm_versions(home: Path, run: Run = _run) -> dict[str, str]:
    out = run(["npm", "ls", "-g", "--prefix", str(home / ".local"), "--json", "--depth=0"]).stdout
    deps = json.loads(out or "{}").get("dependencies", {})
    return {name: str(info.get("version", "?")) for name, info in deps.items()}


def install_npm(packages: list[str], home: Path, run: Run = _run) -> str:
    done = run(["npm", "install", "-g", "--prefix", str(home / ".local"), *packages])
    return "" if done.returncode == 0 else (done.stderr or done.stdout).strip()


def first_boot(home: Path, manifest: Path = FIRST_BOOT, run: Run = _run) -> int:
    """Once per user: the marker is written only when every install succeeded, so a failed
    first boot (no network yet) simply tries again next boot."""
    marker = home / ".local/state/wraithdock/first-boot.done"
    if marker.exists() or not manifest.exists():
        return 0
    wanted = json.loads(manifest.read_text())
    if error := install_npm([*wanted.get("npm", [])], home, run) if wanted.get("npm") else "":
        log(f"first boot: npm install failed: {error}", run)
        return 1
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("ok\n")
    log(f"first boot: installed {', '.join(wanted.get('npm', [])) or 'nothing'}", run)
    return 0


def agents(home: Path, manifest: Path = FIRST_BOOT, run: Run = _run) -> list[tuple[str, str, str]]:
    """(tool, before, after) per tool; a vendor error is reported verbatim (AC-3)."""
    wanted = json.loads(manifest.read_text()).get("npm", []) if manifest.exists() else []
    before = npm_versions(home, run)
    if wanted and (error := install_npm([f"{p}@latest" for p in wanted], home, run)):
        log(f"agents: {error}", run)
    after = npm_versions(home, run)
    rows = [(p, before.get(p, "-"), after.get(p, "-")) for p in wanted]
    for tool, old, new in rows:
        log(f"agents: {tool} {old} -> {new}", run)
    return rows


# -- the system ----------------------------------------------------------------------------------


def pending(run: Run = _run) -> list[str]:
    """`pacman -Qu` after a database sync; the following -Su keeps it a full upgrade."""
    return [line.split()[0] for line in run(["pacman", "-Qu"]).stdout.splitlines() if line.strip()]


def watched(packages: list[str]) -> list[str]:
    return [p for p in packages if p in WATCHED or p.startswith("xpra")]


def system(confirm: Callable[[str], bool], run: Run = _run) -> int:
    sync = subprocess.run(["pacman", "-Sy"], check=False)
    if sync.returncode:
        return sync.returncode
    todo = pending(run)
    if not todo:
        log("system: up to date", run)
        return 0
    if risky := watched(todo):
        message = (
            f"this update changes {', '.join(risky)}. Running sessions keep the old versions "
            "until they end; a kernel change takes effect at the next boot, which you choose. "
            "The previous kernel stays bootable."
        )
        log(f"system: warning: {message}", run)
        if not confirm(message + "\nContinue? [y/N] "):
            log("system: cancelled", run)
            return 1
    log(f"system: upgrading {len(todo)} packages", run)
    code = subprocess.run(["pacman", "-Su"], check=False).returncode
    log(f"system: pacman -Su exited {code}; no reboot was started", run)
    return code


def ask(prompt: str) -> bool:
    return sys.stdin.isatty() and input(prompt).strip().lower() in ("y", "yes")


# -- workloads on a running node (PROF-15) -------------------------------------------------------


def workloads_change(action: str, names: list[str], run: Run = _run) -> int:
    from wraithdock.stick import workloads
    from wraithdock.stick.model import StickConfig, User

    catalog = workloads.catalog()
    if unknown := [n for n in names if n not in catalog]:
        print(f"unknown workloads: {', '.join(unknown)}", file=sys.stderr)
        return 2
    if action == "remove" and "core" in names:
        print("core cannot be removed", file=sys.stderr)
        return 2
    chosen = workloads.resolve(StickConfig("x", (User("x"),), workloads=("core", *names)), catalog)
    core = workloads.resolve(StickConfig("x", (User("x"),), workloads=("core",)), catalog)
    packages = sorted(set(chosen.packages) - set(core.packages))
    if action == "add":
        code = subprocess.run(["pacman", "-S", "--needed", *packages], check=False).returncode
        if code == 0 and chosen.services:
            run(["systemctl", "enable", "--now", *chosen.services])
    else:
        installed = set(run(["pacman", "-Qq"]).stdout.split())
        drop = [p for p in packages if p in installed]
        code = subprocess.run(["pacman", "-Rs", *drop], check=False).returncode if drop else 0
    if code == 0:
        record(action, names)
    log(f"workloads {action} {' '.join(names)}: exit {code}", run)
    return code


def record(
    action: str, names: list[str], path: Path = Path("/var/lib/wraithdock/manifest.json")
) -> None:
    """The stick manifest keeps the workload list current (AC-7)."""
    data = json.loads(path.read_text()) if path.exists() else {}
    current = list(data.get("selected_workloads", []))
    if action == "add":
        current += [n for n in names if n not in current]
    else:
        current = [n for n in current if n not in names]
    data["selected_workloads"] = current
    path.write_text(json.dumps(data, indent=2) + "\n")
