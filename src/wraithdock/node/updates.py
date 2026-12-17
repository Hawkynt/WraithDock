"""Updates and workloads on a running node (PRD-08 PROF-08..12, PROF-15).

- `first_boot`: the vendor installs a stick could not carry (PROF-08), run once as the development
  user by `wraithdock-first-boot.service` from the list the build left in /usr/share/wraithdock.
- `agents`: each tool's own update path, with versions before and after (PROF-09).
- `system`: a full `pacman -Syu`, never partial, after warning about kernel, Xpra and systemd;
  never reboots, never touches sessions (PROF-10, 11). A read-only snapshot of / goes to
  @snapshots first. Every step is logged to the journal as `wraithdock-update` (PROF-12).
- `workloads add/remove`: the wizard's manifests applied to the running system (PROF-15).
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

FIRST_BOOT = Path("/usr/share/wraithdock/first-boot.json")
AGENT_CONTEXT = Path("/usr/share/wraithdock/agents")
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


# -- agents: each vendor's own install and update path, as the development user (PROF-08, 09) ----

# The official installers fetch and run a script; its URL comes from the stick's own manifest and
# reaches bash as "$1", never spliced into the command text.
INSTALL = 'set -o pipefail; curl -fsSL --proto "=https" "$1" | bash'


@dataclass(frozen=True)
class Tool:
    name: str  # the command in ~/.local/bin
    install: list[str]
    update: list[str]


def tools(wanted: dict[str, list[str]], home: Path) -> list[Tool]:
    """npm packages into the user's own prefix (Codex); `name=url` official installers
    (Claude Code, agy), which update themselves with `<name> update`."""
    prefix, out = str(home / ".local"), []
    for package in wanted.get("npm", []):
        npm = ["npm", "install", "-g", "--prefix", prefix]
        name = package.rsplit("/", 1)[-1]
        out.append(Tool(name, [*npm, package], [*npm, f"{package}@latest"]))
    for item in wanted.get("installer", []):
        name, _, url = item.partition("=")
        command = str(home / ".local/bin" / name)
        out.append(
            Tool(name, ["bash", "-c", INSTALL, "wraithdock-installer", url], [command, "update"])
        )
    return out


def version(tool: Tool, home: Path, run: Run = _run) -> str:
    """The tool's own `--version` line, or "-" when it is not there (yet)."""
    try:
        done = run([str(home / ".local/bin" / tool.name), "--version"])
    except OSError:
        return "-"
    lines = (done.stdout or "").strip().splitlines()
    return lines[0].strip() if done.returncode == 0 and lines else "-"


def _wanted(manifest: Path) -> dict[str, list[str]]:
    data = json.loads(manifest.read_text()) if manifest.exists() else {}
    return {k: [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}


NETWORK_WAIT = 600.0  # seconds first boot waits for DHCP and DNS after an automatic login


def resolves(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 443)
    except OSError:
        return False
    return True


def _hosts(wanted: dict[str, list[str]]) -> list[str]:
    hosts = ["registry.npmjs.org"] if wanted.get("npm") else []
    for item in wanted.get("installer", []):
        host = urlsplit(item.partition("=")[2]).hostname
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def wait_online(hosts: list[str], limit: float = NETWORK_WAIT) -> bool:
    """True once every name the installs need resolves; False after `limit` seconds. A user
    unit cannot wait for the system's network-online.target, so first boot waits here."""
    deadline = time.monotonic() + limit
    while not all(resolves(h) for h in hosts):
        if time.monotonic() > deadline:
            return False
        time.sleep(5)
    return True


def first_boot(home: Path, manifest: Path = FIRST_BOOT, run: Run = _run) -> int:
    """Once per user: the marker is written only when every install succeeded, so a failed
    first boot (no network yet) simply tries again next boot; a tool already there is kept."""
    marker = home / ".local/state/wraithdock/first-boot.done"
    if marker.exists() or not manifest.exists():
        return 0
    wanted = _wanted(manifest)
    if not wait_online(_hosts(wanted)):
        log("first boot: no network yet; trying again in a few minutes", run)
        return 1
    failed = []
    for tool in tools(wanted, home):
        if version(tool, home, run) != "-":
            continue
        done = run(tool.install)
        if done.returncode:
            failed.append(tool.name)
            log(f"first boot: {tool.name}: {(done.stderr or done.stdout).strip()}", run)
    if failed:
        return 1
    agent_context(home, run=run)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("ok\n")
    log("first boot: agents installed", run)
    return 0


# -- what the agents know: the workloads' MCP servers and skills (PROF-27) ------------------------

# Where each agent CLI looks for Agent Skills, relative to the user's home.
SKILL_DIRS = {
    "claude": ".claude/skills",
    "codex": ".codex/skills",
    "copilot": ".copilot/skills",
    "opencode": ".config/opencode/skills",
}


def _merge_json(path: Path, key: str, entries: dict[str, object]) -> None:
    """Adds the entries under `key` the file lacks; what the user configured stays."""
    data = json.loads(path.read_text()) if path.exists() else {}
    section = data.setdefault(key, {})
    for name, entry in entries.items():
        section.setdefault(name, entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def agent_context(
    home: Path,
    root: Path = AGENT_CONTEXT,
    run: Run = _run,
    which: Callable[[str], str | None] | None = None,
) -> None:
    """Registers the installed MCP servers with each agent CLI present and links the workloads'
    skills where each looks. Through the agent's own `mcp add` where it has one (Claude Code,
    Codex), else merged into its configuration (Copilot CLI, opencode). Idempotent; a failure
    is logged and never blocks the first boot."""
    local = home / ".local/bin"

    def found(command: str) -> str | None:
        if which is not None:
            return which(command)
        return str(local / command) if (local / command).exists() else shutil.which(command)

    agents = [a for a in SKILL_DIRS if found(a)]
    manifest = root / "mcp.json"
    servers: dict[str, list[str]] = (
        json.loads(manifest.read_text()).get("servers", {}) if manifest.exists() else {}
    )
    servers = {n: argv for n, argv in servers.items() if argv and found(argv[0])}
    for agent in agents:
        exe = found(agent) or agent  # ~/.local/bin is not on a user unit's PATH
        for name, argv in servers.items():
            if agent == "claude":
                done = run([exe, "mcp", "add", "--scope", "user", name, "--", *argv])
            elif agent == "codex":
                done = run([exe, "mcp", "add", name, "--", *argv])
            else:
                continue
            out = (done.stderr or done.stdout).strip()
            if done.returncode and "already exists" not in out:
                log(f"first boot: {agent} mcp {name}: {out}", run)
        if agent == "copilot" and servers:
            entries: dict[str, object] = {
                n: {"type": "local", "command": a[0], "args": a[1:], "tools": ["*"]}
                for n, a in servers.items()
            }
            _merge_json(home / ".copilot/mcp-config.json", "mcpServers", entries)
        if agent == "opencode" and servers:
            entries = {
                n: {"type": "local", "command": a, "enabled": True} for n, a in servers.items()
            }
            _merge_json(home / ".config/opencode/opencode.json", "mcp", entries)
        skills = home / SKILL_DIRS[agent]
        for skill in sorted((root / "skills").glob("*/SKILL.md")):
            link = skills / skill.parent.name
            if not link.exists() and not link.is_symlink():
                skills.mkdir(parents=True, exist_ok=True)
                link.symlink_to(skill.parent)


def agents(home: Path, manifest: Path = FIRST_BOOT, run: Run = _run) -> list[tuple[str, str, str]]:
    """(tool, before, after) per tool; a vendor error is reported verbatim (AC-3)."""
    rows = []
    for tool in tools(_wanted(manifest), home):
        before = version(tool, home, run)
        done = run(tool.update if before != "-" else tool.install)
        if done.returncode:
            log(f"agents: {tool.name}: {(done.stderr or done.stdout).strip()}", run)
        after = version(tool, home, run)
        rows.append((tool.name, before, after))
        log(f"agents: {tool.name} {before} -> {after}", run)
    agent_context(home, run=run)  # a workload added since may have brought servers and skills
    return rows


# -- the system ----------------------------------------------------------------------------------


def pending(run: Run = _run) -> list[str]:
    """`pacman -Qu` after a database sync; the following -Su keeps it a full upgrade."""
    return [line.split()[0] for line in run(["pacman", "-Qu"]).stdout.splitlines() if line.strip()]


def watched(packages: list[str]) -> list[str]:
    return [p for p in packages if p in WATCHED or p.startswith("xpra")]


def warning(risky: list[str]) -> str:
    return (
        f"this update changes {', '.join(risky)}. Running sessions keep the old versions "
        "until they end; a kernel change takes effect at the next boot, which you choose. "
        "The previous kernel stays bootable."
    )


def pre_update_snapshot(run: Run = _run, now: Callable[[], float] = time.time) -> str:
    """PROF-12: a read-only snapshot of / before the upgrade, where @snapshots is mounted.

    Returns its path, or "" on a host without the subvolume (an existing Arch install, NODE-01).
    A snapshot that should exist but fails stops the update: it is the way back.
    """
    if run(["findmnt", "-n", "-o", "FSTYPE", "/.snapshots"]).stdout.strip() != "btrfs":
        return ""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now()))
    name = f"/.snapshots/@-pre-update-{stamp}"
    done = run(["btrfs", "subvolume", "snapshot", "-r", "/", name])
    if done.returncode:
        raise RuntimeError(f"pre-update snapshot failed: {done.stderr.strip()}")
    return name


def system(confirm: Callable[[str], bool], run: Run = _run, unattended: bool = False) -> int:
    """Interactive, or `unattended` for the nightly run the user chose at creation (PROF-28):
    then the warning is logged instead of asked and pacman takes no prompts."""
    sync = subprocess.run(["pacman", "-Sy"], check=False)
    if sync.returncode:
        return sync.returncode
    todo = pending(run)
    if not todo:
        log("system: up to date", run)
        return 0
    if risky := watched(todo):
        message = warning(risky)
        log(f"system: warning: {message}", run)
        if not unattended and not confirm(message + "\nContinue? [y/N] "):
            log("system: cancelled", run)
            return 1
    try:
        if snap := pre_update_snapshot(run):
            log(f"system: snapshot {snap}", run)
    except RuntimeError as e:
        log(f"system: {e}; nothing was upgraded", run)
        return 1
    log(f"system: upgrading {len(todo)} packages", run)
    upgrade = ["pacman", "-Su", *(["--noconfirm"] if unattended else [])]
    code = subprocess.run(upgrade, check=False).returncode
    log(f"system: pacman -Su exited {code}; no reboot was started", run)
    return code


def ask(prompt: str) -> bool:
    return sys.stdin.isatty() and input(prompt).strip().lower() in ("y", "yes")


# -- workloads on a running node (PROF-15) -------------------------------------------------------


def install(packages: list[str], run: Run = _run) -> int:
    """With a full upgrade: the mirror no longer has the versions in the stick's old package
    lists, and fresh lists alone would make it a partial one. pacman itself asks to proceed."""
    sync = subprocess.run(["pacman", "-Sy"], check=False)
    if sync.returncode:
        return sync.returncode
    if risky := watched(pending(run)):
        log(f"workloads: warning: {warning(risky)}", run)
    try:
        if snap := pre_update_snapshot(run):
            log(f"workloads: snapshot {snap}", run)
    except RuntimeError as e:
        log(f"workloads: {e}; nothing was installed", run)
        return 1
    return subprocess.run(["pacman", "-Su", "--needed", *packages], check=False).returncode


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
        code = install(packages, run)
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
