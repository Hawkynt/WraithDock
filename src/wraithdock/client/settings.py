"""Client settings (PRD-06 DESK-05): one small versioned record in `~/.config/wraithdock`."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from pathlib import Path

from wraithdock.client import registry
from wraithdock.common import records

VERSION = 1


@dataclass(frozen=True)
class Settings:
    discovery: bool = True  # browse mDNS for unbound nodes
    retry_cap: int = 60  # seconds, the backoff ceiling (CLI-07)
    menu_entries: bool = True  # launchers in ~/.local/share/applications (DESK-08)
    desktop_icons: bool = False  # a copy on the desktop as well
    show_cert_validity: bool = True
    preview_cache: bool = False  # RLY-10: off unless the user opts in
    frame_cap_node: int = 256  # MiB of frozen frames per node (RLY-09)
    frame_cap_total: int = 1024  # MiB of frozen frames for all nodes together
    check_updates: bool = True
    terminal: str = ""  # empty: the first emulator found


def path() -> Path:
    return registry.config_home() / "settings.json"


def load(file: Path | None = None) -> Settings:
    file = file or path()
    if not file.exists():
        return Settings()
    data = records.parse(file.read_text())
    if data.get("v") != VERSION:
        return Settings()
    known = {f.name: type(getattr(Settings(), f.name)) for f in fields(Settings)}
    values = {k: v for k, v in data.items() if k in known and isinstance(v, known[k])}
    return replace(Settings(), **values)


def save(settings: Settings, file: Path | None = None) -> None:
    file = file or path()
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = file.with_suffix(".partial")
    partial.write_text(records.dumps(settings, VERSION))
    partial.replace(file)
