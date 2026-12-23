"""The stick configuration model (PRD-02 IMG-23, 24, 35..42): one validated record behind both the
wizard and `wraithdock-stick create --profile`. Profiles (`*.wdstick.toml`) never hold secrets:
passwords and passphrases live in `secrets.Secrets` and are asked for again on every creation.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

SCHEMA = 1
SESSION_NAMES = ("tilewin", "plasma", "gnome", "xfce")  # wraithdock.stick.workloads.SESSIONS
DISPLAY_MANAGERS = ("sddm", "gdm", "lightdm")
HOSTNAME = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
SSID = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,32}$")
USERNAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
SCHEDULERS = {
    "eevdf": "kernel default (EEVDF): recommended, no extra service",
    "scx_lavd": "sched_ext LAVD: latency-critical interactive work and GUI apps",
    "scx_bpfland": "sched_ext bpfland: desktop responsiveness under load",
    "scx_rusty": "sched_ext rusty: throughput for build workers on many cores",
}
KERNELS = {"linux": "current stable", "linux-lts": "stability", "linux-zen": "desktop latency"}


@dataclass(frozen=True)
class User:
    name: str
    groups: tuple[str, ...] = ()
    ssh_keys: tuple[str, ...] = ()
    passwordless: bool = False  # IMG-27: the owner chose to log in without a password


@dataclass(frozen=True)
class Tuning:
    """Memory, swap, /tmp and CPU options (IMG-35..41). Fractions are of the RAM found at boot."""

    preset: str = "balanced"
    swap: str = "zram+swapfile"  # none | zram | zram+swapfile; hibernation by default (IMG-36)
    swapfile_gib: int = 0  # 0: a quarter of the stick, 1 to 16 GiB (IMG-36)
    zram_fraction: float = 0.5
    zram_cap_gib: int = 8
    zram_algorithm: str = "zstd"
    swappiness: int = 180
    page_cluster: int = 0
    tmp: str = "tmpfs"  # tmpfs | disk
    tmp_fraction: float = 0.5
    scheduler: str = "eevdf"
    governor: str = "schedutil"
    io_scheduler: str = "mq-deadline"
    kernel: str = "linux"


PRESETS: dict[str, tuple[str, Tuning]] = {
    "balanced": (
        "zram plus a swapfile to hibernate into (a quarter of the stick, at most 16 GiB), tmpfs "
        "/tmp, kernel scheduler: right for most nodes",
        Tuning(),
    ),
    "build-worker": (
        "large on-disk /tmp for big builds, throughput scheduler, performance governor",
        Tuning("build-worker", tmp="disk", scheduler="scx_rusty", governor="performance"),
    ),
    "memory-hungry": (
        "zram plus a 16 GiB swapfile on @swap; costs flash wear, survives memory spikes",
        Tuning("memory-hungry", swap="zram+swapfile", swapfile_gib=16, zram_cap_gib=16),
    ),
    "low-latency-gui": (
        "latency scheduler and zen kernel for remote GUI apps",
        Tuning("low-latency-gui", scheduler="scx_lavd", kernel="linux-zen", io_scheduler="bfq"),
    ),
}


@dataclass(frozen=True)
class StickConfig:
    hostname: str
    users: tuple[User, ...]
    root: str = "locked"  # locked | password
    locale: str = "en_US.UTF-8"
    keymap: str = "us"
    timezone: str = "UTC"
    wifi: tuple[str, ...] = ()  # network names; keys are secrets
    unlock_wifi: tuple[str, ...] = ()  # IMG-50: those ticked for boot unlock, in the initramfs
    workloads: tuple[str, ...] = ("core", "repositories", "remote-gui")
    add_packages: tuple[str, ...] = ()
    remove_packages: tuple[str, ...] = ()
    tuning: Tuning = field(default_factory=Tuning)
    archive_date: str = ""  # YYYY/MM/DD pins every package (IMG-17)
    remote_unlock: bool = True  # IMG-32: every bound manager may unlock it (TRUST-21)
    recovery_key: bool = False  # a second LUKS key from systemd-cryptenroll, shown once (IMG-25)
    docker_rootless: bool = False  # PROF-07: Docker per user instead of a root-equivalent group
    start_services: tuple[str, ...] = ()  # PROF-19: server services the user starts at boot
    accepted_licences: tuple[str, ...] = ()  # PROF-21: what the user accepted, never preset
    desktop_session: str = ""  # PROF-17: the default local session; "" = remote windows only
    display_manager: str = "sddm"
    autologin: bool = True  # PROF-17: the disk passphrase already proved who is at the stick
    nightly_updates: bool = True  # PROF-28: the stick updates itself every night unless declined
    schema: int = SCHEMA

    @property
    def developer(self) -> User:
        return self.users[0]


@dataclass(frozen=True)
class Problem:
    field: str
    message: str


def validate(config: StickConfig, ram_gib: float = 8.0) -> list[Problem]:
    """Every conflict, explained, none fixed silently (IMG-42)."""
    t, out = config.tuning, []
    if not HOSTNAME.match(config.hostname):
        out.append(
            Problem(
                "hostname",
                "use 1-63 lowercase letters, digits or '-', not starting or ending "
                "with '-' (RFC 1123)",
            )
        )
    if not config.users:
        out.append(Problem("users", "a development user is required"))
    if config.docker_rootless and "containers" not in config.workloads:
        out.append(Problem("workloads", "rootless Docker needs the Containers workload"))
    for user in config.users:
        if not USERNAME.match(user.name) or user.name == "root":
            out.append(Problem("users", f"invalid user name {user.name!r}"))
    if len({u.name for u in config.users}) != len(config.users):
        out.append(Problem("users", "user names must be unique"))
    if config.root not in ("locked", "password"):
        out.append(Problem("root", "root is either 'locked' or has a 'password'"))
    if config.desktop_session and config.desktop_session not in SESSION_NAMES:
        out.append(Problem("desktop_session", f"one of {', '.join(SESSION_NAMES)}"))
    if config.desktop_session and "desktop" not in config.workloads:
        out.append(Problem("desktop_session", "a default session needs the Desktop workload"))
    if config.display_manager not in DISPLAY_MANAGERS:
        out.append(Problem("display_manager", f"one of {', '.join(DISPLAY_MANAGERS)}"))
    if "core" not in config.workloads:
        out.append(Problem("workloads", "the core workload is always installed"))
    if t.swap not in ("none", "zram", "zram+swapfile"):
        out.append(Problem("tuning.swap", "one of none, zram, zram+swapfile"))
    if t.swap == "zram+swapfile" and t.swapfile_gib < 0:
        out.append(Problem("tuning.swapfile_gib", "a size in GiB, or 0 for a quarter of the stick"))
    if t.swap != "zram+swapfile" and t.swapfile_gib:
        out.append(Problem("tuning.swapfile_gib", "a swapfile size needs swap 'zram+swapfile'"))
    if not 0.05 <= t.zram_fraction <= 1.5:
        out.append(Problem("tuning.zram_fraction", "zram size must be 5 % to 150 % of RAM"))
    if t.zram_algorithm not in ("zstd", "lz4", "lzo-rle"):
        out.append(Problem("tuning.zram_algorithm", "one of zstd, lz4, lzo-rle"))
    if t.tmp not in ("tmpfs", "disk"):
        out.append(Problem("tuning.tmp", "the /tmp mode is 'tmpfs' or 'disk'"))
    if t.tmp == "tmpfs" and t.swap == "none" and ram_gib < 4:
        out.append(Problem("tuning.tmp", "tmpfs /tmp without any swap on < 4 GiB RAM risks OOM"))
    if t.scheduler not in SCHEDULERS:
        out.append(Problem("tuning.scheduler", f"one of {', '.join(SCHEDULERS)}"))
    if t.scheduler != "eevdf" and t.kernel == "linux-lts":
        out.append(Problem("tuning.scheduler", "sched_ext needs linux or linux-zen, not linux-lts"))
    if t.governor not in ("schedutil", "performance", "powersave"):
        out.append(Problem("tuning.governor", "one of schedutil, performance, powersave"))
    if t.io_scheduler not in ("mq-deadline", "bfq", "kyber", "none"):
        out.append(Problem("tuning.io_scheduler", "one of mq-deadline, bfq, kyber, none"))
    if t.kernel not in KERNELS:
        out.append(Problem("tuning.kernel", f"one of {', '.join(KERNELS)}"))
    if set(config.add_packages) & set(config.remove_packages):
        out.append(Problem("packages", "a package cannot be both added and removed"))
    if config.archive_date and not re.fullmatch(r"\d{4}/\d{2}/\d{2}", config.archive_date):
        out.append(Problem("archive_date", "YYYY/MM/DD"))
    for ssid in config.wifi:
        if not SSID.match(ssid) or len(ssid.encode()) > 32:
            out.append(Problem("wifi", f"{ssid!r}: 1-32 bytes of printable text, no '/' or '\\'"))
    for ssid in config.unlock_wifi:
        if ssid not in config.wifi:
            out.append(Problem("unlock_wifi", f"{ssid!r} is not one of the stick's networks"))
    return out


def with_preset(config: StickConfig, name: str) -> StickConfig:
    return replace(config, tuning=PRESETS[name][1])


# -- profiles (IMG-24) ---------------------------------------------------------------------------


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return "[" + ", ".join(_toml(v) for v in value) + "]"


def dumps(config: StickConfig) -> str:
    data = asdict(config)
    users, tuning = data.pop("users"), data.pop("tuning")
    lines = [f"{k} = {_toml(v)}" for k, v in data.items()]
    lines += ["", "[tuning]"] + [f"{k} = {_toml(v)}" for k, v in tuning.items()]
    for user in users:
        lines += ["", "[[users]]"] + [f"{k} = {_toml(v)}" for k, v in user.items()]
    return "\n".join(lines) + "\n"


def loads(text: str) -> StickConfig:
    data = tomllib.loads(text)
    if data.get("schema") != SCHEMA:
        raise ValueError(f"unsupported profile schema {data.get('schema')!r}, expected {SCHEMA}")
    known = {f.name for f in fields(StickConfig)}
    if unknown := set(data) - known:
        raise ValueError(f"unknown profile keys: {', '.join(sorted(unknown))}")

    def tuples(d: dict[str, Any]) -> dict[str, Any]:
        return {k: tuple(v) if isinstance(v, list) else v for k, v in d.items()}

    for table, cls in (("users", User), ("tuning", Tuning)):
        rows = data.get(table, [])
        for row in rows if isinstance(rows, list) else [rows]:
            if unknown := set(row) - {f.name for f in fields(cls)}:
                raise ValueError(f"unknown {table} keys: {', '.join(sorted(unknown))}")
    data["users"] = tuple(User(**tuples(u)) for u in data.get("users", []))
    data["tuning"] = Tuning(**data.get("tuning", {}))
    return StickConfig(**tuples(data))


def save(config: StickConfig, path: Path) -> None:
    path.write_text(dumps(config), encoding="utf-8")


def load(path: Path) -> StickConfig:
    return loads(path.read_text(encoding="utf-8"))
