"""Workload manifests and resolution (PRD-08 PROF-01..04, 13, 16, 19..26; PRD-02 IMG-29).

A workload is a TOML manifest in `workloads/`: repository packages, optional ones offered on the
Individual packages tab, AUR packages built at creation, GitHub release assets (own tools), and
services to enable or to ship disabled. Resolution turns the profile's workloads plus its explicit
additions and removals into one package set, remembering which workloads asked for each package.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from importlib.resources import files
from pathlib import Path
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
    project: str = ""  # what `dotnet publish` builds when only the source fits (else the repo)
    entry: str = ""  # the executable's name, when it is not the tool's


@dataclass(frozen=True)
class Session:
    """A local desktop session (PROF-17): what installs it, and its session file."""

    name: str
    package: str
    file: str  # under /usr/share
    companions: tuple[str, ...] = ()  # what its own defaults open, removable like any package


# panel included; its PKGBUILD pins an older version than the newest release
TILEWIN = "git+https://github.com/KsmBl/tileWin.git#subdir=packaging/aur&release=latest"
# tileWin's config opens xfce4-terminal and `xfce4-terminal -e btop` (Task Manager); the rest are
# the optional dependencies its taskbar flyouts call
TILEWIN_COMPANIONS = (
    "xfce4-terminal",
    "btop",
    "grim",
    "slurp",
    "wl-clipboard",
    "brightnessctl",
    "playerctl",
    "pavucontrol",
    "libpulse",
    "pacman-contrib",
    "xdg-desktop-portal-gtk",
    "noto-fonts-emoji",
    "fastfetch",  # what the node is, in the status panel's head (NODE-17)
    "gcc",  # the taskbar compiles code widgets, the node's status widget among them
    "pkgconf",
)
SESSIONS = {
    "tilewin": Session("tileWin", TILEWIN, "wayland-sessions/tilewin.desktop", TILEWIN_COMPANIONS),
    "plasma": Session("KDE Plasma", "plasma-meta", "wayland-sessions/plasma.desktop", ("konsole",)),
    "gnome": Session("GNOME", "gnome", "wayland-sessions/gnome.desktop"),
    "xfce": Session("Xfce", "xfce4", "xsessions/xfce.desktop"),
}
GREETERS = {"sddm": ("sddm",), "gdm": ("gdm",), "lightdm": ("lightdm", "lightdm-gtk-greeter")}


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
    licences: Mapping[str, str] = field(default_factory=dict)  # package or "*" -> terms
    assets: tuple[Asset, ...] = ()
    first_boot: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    repositories: tuple[str, ...] = ()  # extra Arch repositories it needs, e.g. multilib
    mcp: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # server -> argv (PROF-27)
    skill: str = ""  # what an agent should know beyond the package list (PROF-27)
    # command -> name: in the node's app list, opened in a terminal (PROF-30)
    terminal_apps: Mapping[str, str] = field(default_factory=dict)
    # desktop id -> extra arguments when it starts on the remote display (NODE-11)
    remote_args: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


REPOSITORIES = ("multilib",)
COMMAND = re.compile(r"[a-z0-9][a-z0-9._+-]*")  # what a terminal app may run: one plain name


def parse(workload_id: str, text: str) -> Workload:
    data: dict[str, Any] = tomllib.loads(text)
    if data.pop("schema", None) != 1:
        raise ValueError(f"workload {workload_id}: unsupported schema")
    assets = tuple(Asset(**a) for a in data.pop("assets", []))
    first_boot = {k: tuple(v) for k, v in data.pop("first_boot", {}).items()}
    licences = dict(data.pop("licences", {}))
    mcp = {name: tuple(argv) for name, argv in data.pop("mcp", {}).items()}
    terminal_apps = {str(c): str(n) for c, n in data.pop("terminal_apps", {}).items()}
    remote_args: dict[str, tuple[str, ...]] = {}
    for app, extra in data.pop("remote_args", {}).items():
        if not isinstance(extra, list) or not all(isinstance(a, str) for a in extra):
            raise ValueError(f"workload {workload_id}: remote_args of {app} is a list of words")
        remote_args[str(app)] = tuple(extra)
    if odd := [c for c in terminal_apps if not COMMAND.fullmatch(c)]:
        raise ValueError(f"workload {workload_id}: terminal_apps are command names, not {odd}")
    lists = {k: tuple(v) for k, v in data.items() if isinstance(v, list)}
    if bad := set(lists.get("repositories", ())) - set(REPOSITORIES):
        raise ValueError(f"workload {workload_id}: unknown repositories {sorted(bad)}")
    data.update(lists)
    return Workload(
        id=workload_id,
        **data,
        assets=assets,
        first_boot=first_boot,
        licences=licences,
        mcp=mcp,
        terminal_apps=terminal_apps,
        remote_args=remote_args,
    )


def user_workloads() -> Path:
    """`~/.config/wraithdock/workloads`; under sudo or pkexec, the invoking user's (PROF-22)."""
    from wraithdock.stick.secrets import invoker

    if user := invoker():
        return Path(os.path.expanduser(f"~{user}")) / ".config/wraithdock/workloads"
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "wraithdock/workloads"


def catalog(own: Path | None = None) -> dict[str, Workload]:
    """The built-in workloads, then the user's own; a built-in id is never replaced."""
    root = files("wraithdock.stick") / "workloads"
    entries = sorted((e for e in root.iterdir() if e.name.endswith(".toml")), key=lambda e: e.name)
    out = {e.name[:-5]: parse(e.name[:-5], e.read_text(encoding="utf-8")) for e in entries}
    own = own or user_workloads()
    for path in sorted(own.glob("*.toml")) if own.is_dir() else []:
        if path.stem not in out:
            try:
                out[path.stem] = parse(path.stem, path.read_text(encoding="utf-8"))
            except (ValueError, TypeError) as e:
                raise ValueError(f"{path}: {e}") from e
    return out


@dataclass(frozen=True)
class Selection:
    packages: Mapping[str, tuple[str, ...]]  # package -> workloads (or "added") that want it
    aur: Mapping[str, tuple[str, ...]]
    assets: tuple[Asset, ...]
    services: tuple[str, ...]
    services_disabled: tuple[str, ...]
    first_boot: Mapping[str, tuple[str, ...]]
    licences: Mapping[str, str]  # what is selected -> its terms (PROF-21)
    repositories: tuple[str, ...] = ()
    mcp: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # server -> argv
    skills: Mapping[str, str] = field(default_factory=dict)  # workload -> SKILL.md
    terminal_apps: Mapping[str, str] = field(default_factory=dict)  # command -> name
    remote_args: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # desktop id -> args


def skill(
    w: Workload, packages: list[str], mcp: Mapping[str, tuple[str, ...]], assets: list[str]
) -> str:
    """The Agent Skill that tells an agent what this workload put on the node (PROF-27)."""
    summary = f"What the {w.name} workload installed on this WraithDock node: {w.description}"
    lines = [
        "---",
        f"name: wraithdock-{w.id}",
        "description: " + " ".join(summary.split()),
        "---",
        "",
        f"# {w.name}",
        "",
        "Installed packages (use `pacman -Ql <package>` for their commands): "
        + (", ".join(f"`{p}`" for p in packages) or "none"),
    ]
    if assets:
        lines += [
            "",
            "Tools from release assets, under /opt: " + ", ".join(f"`{a}`" for a in assets),
        ]
    if mcp:
        lines += ["", "MCP servers (registered with the agents when their command is installed):"]
        lines += [f"- `{n}` MCP server: `{' '.join(argv)}`" for n, argv in mcp.items()]
    if w.skill.strip():
        lines += ["", w.skill.strip()]
    return "\n".join(lines) + "\n"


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
    services = list(dict.fromkeys(s for w in chosen for s in w.services))
    disabled = list(dict.fromkeys(s for w in chosen for s in w.services_disabled))
    if config.docker_rootless and "containers" in config.workloads:  # PROF-07
        aur.setdefault("docker-rootless-extras", []).append("containers")
        services = [s for s in services if s != "docker"]
        disabled.append("docker")
    offered_services = set(disabled)
    if stray := [s for s in config.start_services if s not in offered_services]:
        raise ValueError(f"not a server service of the chosen workloads: {', '.join(stray)}")
    services += [s for s in config.start_services if s not in services]  # PROF-19
    disabled = [s for s in disabled if s not in config.start_services]
    if config.desktop_session in SESSIONS and "desktop" in config.workloads:  # PROF-17
        session = SESSIONS[config.desktop_session]
        target = aur if sources.is_source(session.package) else packages
        target.setdefault(session.package, []).append("desktop")
        for p in (*session.companions, *GREETERS.get(config.display_manager, ())):
            packages.setdefault(p, []).append("desktop")
        services.append(config.display_manager)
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
        services=tuple(services),
        services_disabled=tuple(disabled),
        first_boot=_first_boot(chosen),
        licences={
            (w.id if key == "*" else key): terms
            for w in chosen
            for key, terms in w.licences.items()
            if key == "*" or key in packages or key in aur
        },
        repositories=tuple(sorted({r for w in chosen for r in w.repositories})),
        mcp={n: argv for w in chosen for n, argv in w.mcp.items()},
        terminal_apps={c: n for w in chosen for c, n in w.terminal_apps.items()},
        remote_args={a: x for w in chosen for a, x in w.remote_args.items()},
        skills={
            w.id: skill(
                w,
                [p for p, ws in sorted({**packages, **aur}.items()) if w.id in ws],
                w.mcp,
                [a.name for a in w.assets],
            )
            for w in chosen
        },
    )


def _first_boot(chosen: list[Workload]) -> dict[str, tuple[str, ...]]:
    """Each kind of first-boot install from every workload, in order, each item once."""
    out: dict[str, list[str]] = {}
    for w in chosen:
        for kind, items in w.first_boot.items():
            out.setdefault(kind, []).extend(i for i in items if i not in out.get(kind, []))
    return {k: tuple(v) for k, v in out.items()}


def unaccepted(config: StickConfig, workloads: Mapping[str, Workload]) -> dict[str, str]:
    """Selected components whose terms the user has not accepted (PROF-21)."""
    licences = resolve(config, workloads).licences
    return {k: v for k, v in licences.items() if k not in config.accepted_licences}


# -- the Arch sync database: names and sizes -----------------------------------------------------

Pacman = Callable[[list[str]], str]


def pacman(argv: list[str]) -> str:
    return subprocess.run(["pacman", *argv], capture_output=True, text=True, check=False).stdout


SYNC_VIEW = Path("/var/cache/wraithdock/sync")


def sync_view(conf_text: str, base: Path = SYNC_VIEW) -> Pacman:
    """pacman answering from the stick's own repositories (multilib included when a workload
    asks for it) instead of the builder's: its configuration and a database of its own, synced
    once here. Needs root, like every pacman sync."""
    base.mkdir(parents=True, exist_ok=True)
    conf = base / "pacman.conf"
    conf.write_text(conf_text)
    view = ["--config", str(conf), "--dbpath", str(base / "db")]
    (base / "db").mkdir(exist_ok=True)
    subprocess.run(["pacman", *view, "-Sy"], capture_output=True, check=False)
    return lambda argv: pacman([*view, *argv])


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


# -- the Individual packages tab (PROF-23..25) ---------------------------------------------------

REPO_NAME = re.compile(r"^[a-z0-9@_+][a-z0-9@._+-]{0,127}$")


@dataclass(frozen=True)
class Row:
    """One package on the tab: why it is there, and whether the user may uncheck it."""

    name: str
    origin: str
    checked: bool
    required: bool
    built: bool  # from the AUR, Git or a PKGBUILD directory (PROF-16)


def rows(config: StickConfig, catalog: Mapping[str, Workload]) -> list[Row]:
    """Every package the workloads and additions bring, removed ones included (unchecked)."""
    names = {w: catalog[w].name for w in catalog}
    whole = resolve(replace(config, remove_packages=()), catalog)
    removed = set(config.remove_packages)

    def origin(ws: tuple[str, ...]) -> str:
        return ", ".join(names.get(w, w) for w in ws)

    out = [
        Row(p, origin(ws), p not in removed, "core" in ws, built)
        for built, group in ((False, whole.packages), (True, whole.aur))
        for p, ws in group.items()
    ]
    changed = set(config.add_packages) | removed  # the user's own changes first, Core last

    def order(r: Row) -> tuple[int, str]:
        return (0 if r.name in changed else 2 if r.required else 1), r.name

    return sorted(out, key=order)


def toggle(config: StickConfig, name: str, on: bool) -> StickConfig:
    added, removed = list(config.add_packages), list(config.remove_packages)
    if on:
        if name in removed:
            removed.remove(name)
        elif name not in added:
            added.append(name)
    elif name in added:
        added.remove(name)
    else:
        core = catalog().get("core")
        if core and name in core.packages:
            raise ValueError(f"{name} is required by Core, which every stick has")
        removed.append(name)
    return replace(config, add_packages=tuple(added), remove_packages=tuple(removed))


def add(config: StickConfig, spec: str) -> StickConfig:
    """A package by name, `aur:name`, `git+https://…` or a PKGBUILD directory (PROF-24)."""
    spec = spec.strip()
    if sources.is_source(spec):
        sources.parse(spec)  # raises on anything unclear
    elif not REPO_NAME.match(spec):
        raise ValueError(f"not a package name: {spec!r}")
    return toggle(config, spec, True)


@dataclass(frozen=True)
class Found:
    name: str
    repo: str
    version: str
    description: str

    @property
    def spec(self) -> str:
        return f"aur:{self.name}" if self.repo == "aur" else self.name


def search_repo(term: str, run: Pacman = pacman) -> list[Found]:
    """`pacman -Ss` over the builder's sync database, by name and description."""
    out, lines = [], run(["-Ss", "--", term]).splitlines()
    for head, text in zip(lines[::2], lines[1::2], strict=False):
        m = re.match(r"^(\S+)/(\S+) (\S+)", head)
        if m and REPO_NAME.match(m[2]):
            out.append(Found(m[2], m[1], m[3], text.strip()))
    return out


AUR_RPC = "https://aur.archlinux.org/rpc/v5/search/{}?by=name-desc"


def parse_aur(answer: bytes) -> list[Found]:
    try:
        data = json.loads(answer)
    except ValueError:
        return []
    found = data.get("results") if isinstance(data, dict) else None
    out = []
    for item in found if isinstance(found, list) else []:
        name = item.get("Name") if isinstance(item, dict) else None
        if isinstance(name, str) and REPO_NAME.match(name) and ".." not in name:
            out.append(
                Found(name, "aur", str(item.get("Version", "")), str(item.get("Description", "")))
            )
    return out


def search_aur(term: str, limit: int = 2 * 1024 * 1024) -> list[Found]:  # pragma: no cover
    """The AUR's own search API; network, so the wizard calls it off the GTK thread."""
    import urllib.parse
    import urllib.request

    url = AUR_RPC.format(urllib.parse.quote(term, safe=""))
    with urllib.request.urlopen(url, timeout=10) as answer:  # noqa: S310 - a fixed https URL
        return parse_aur(answer.read(limit))


def settle_licence(config: StickConfig, name: str, accept: bool) -> StickConfig:
    """The wizard's answer to a licence: recorded, or the component is dropped (PROF-21)."""
    if accept:
        return replace(config, accepted_licences=(*config.accepted_licences, name))
    if name in config.workloads:
        return replace(config, workloads=tuple(w for w in config.workloads if w != name))
    return toggle(config, name, False)


def prerequisites(workload: Workload) -> str:
    """What the PC the stick runs on must have; the node checks it again at boot (PROF-20)."""
    from wraithdock.node.hardware import NEEDS

    return "; ".join(f"needs {NEEDS.get(r, r)}" for r in workload.requires)
