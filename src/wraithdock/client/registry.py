"""The client registry (PRD-05 CLI-01..04): SQLite with forward-only migrations, per-node keys,
and the rendered `ssh_config` / `known_hosts` that make `ssh wd-<name>` work without WraithDock.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

MIGRATIONS = [
    """CREATE TABLE nodes (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, host_key TEXT NOT NULL DEFAULT '',
        addresses TEXT NOT NULL DEFAULT '[]', port INTEGER NOT NULL DEFAULT 22,
        user TEXT NOT NULL DEFAULT '', client_id TEXT NOT NULL DEFAULT '',
        principal TEXT NOT NULL DEFAULT '', cert_expiry TEXT NOT NULL DEFAULT '',
        inventory TEXT NOT NULL DEFAULT '{}', generation TEXT NOT NULL DEFAULT '{}',
        attachments TEXT NOT NULL DEFAULT '{}', last_seen REAL NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'unknown',
        pending_revocation INTEGER NOT NULL DEFAULT 0)""",
    "ALTER TABLE nodes ADD COLUMN favourites TEXT NOT NULL DEFAULT '[]'",
]
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Node ids name key folders and launcher files: a plain word, never a path or a line break.
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "wraithdock"


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "wraithdock"


@dataclass
class Node:
    id: str
    name: str
    host_key: str = ""
    addresses: list[str] = field(default_factory=list)
    port: int = 22
    user: str = ""
    client_id: str = ""
    principal: str = ""
    cert_expiry: str = ""
    inventory: dict[str, object] = field(default_factory=dict)
    generation: dict[str, object] = field(default_factory=dict)
    attachments: dict[str, object] = field(default_factory=dict)
    last_seen: float = 0.0
    last_error: str = ""
    state: str = "unknown"
    pending_revocation: int = 0
    favourites: list[dict[str, str]] = field(default_factory=list)

    @property
    def alias(self) -> str:
        """`wd-<name>`, without doubling the prefix of a node already named wd-…"""
        return self.name if self.name.startswith("wd-") else f"wd-{self.name}"

    @property
    def bound(self) -> bool:
        return bool(self.client_id) and not self.pending_revocation


JSON_FIELDS = ("addresses", "inventory", "generation", "attachments", "favourites")


WRITE_WAIT = 30.0  # s: how long a write waits for another process's


class Registry:
    def __init__(self, base: Path | None = None) -> None:
        self.base = base or data_home()
        self.base.mkdir(parents=True, exist_ok=True, mode=0o700)
        # CLI-19: a write waits up to 30 s for another process's instead of failing at once
        self.db = sqlite3.connect(self.base / "registry.db", timeout=WRITE_WAIT)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.migrate()

    def migrate(self) -> int:
        version = int(self.db.execute("PRAGMA user_version").fetchone()[0])
        for n, sql in enumerate(MIGRATIONS[version:], version + 1):
            with self.db:
                self.db.execute(sql)
                self.db.execute(f"PRAGMA user_version = {n}")
        return len(MIGRATIONS)

    def nodes(self) -> Iterator[Node]:
        self.db.row_factory = sqlite3.Row
        # read in full first: a read left open while the caller saves a node turns that save into
        # "database is locked" as soon as another process has written meanwhile (CLI-19)
        rows = self.db.execute("SELECT * FROM nodes ORDER BY name").fetchall()
        for row in rows:
            data = dict(row)
            for k in JSON_FIELDS:
                data[k] = json.loads(data[k])
            yield Node(**data)

    def get(self, key: str) -> Node:
        for node in self.nodes():
            if key in (node.id, node.name, node.alias):
                return node
        raise LookupError(f"no node {key!r}")

    def save(self, node: Node) -> None:
        if not SAFE_ID.fullmatch(node.id):
            raise ValueError(f"unsafe node id {node.id!r}")
        if not SAFE_NAME.match(node.name):
            raise ValueError(f"unsafe node name {node.name!r}")
        data = asdict(node)
        for k in JSON_FIELDS:
            data[k] = json.dumps(data[k])
        cols = ", ".join(data)
        with self.db:
            self.db.execute(
                f"INSERT OR REPLACE INTO nodes ({cols}) VALUES ({', '.join('?' * len(data))})",  # noqa: S608 - column names are our own
                tuple(data.values()),
            )

    def delete(self, node: Node) -> None:
        with self.db:
            self.db.execute("DELETE FROM nodes WHERE id = ?", (node.id,))

    def keys(self, node_id: str) -> Path:
        if not SAFE_ID.fullmatch(node_id):
            raise ValueError(f"unsafe node id {node_id!r}")
        path = self.base / "keys" / node_id
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path


# -- ssh_config and known_hosts (CLI-04) ---------------------------------------------------------


def _quote(value: str) -> str:
    if not re.fullmatch(r"[\w.:@%/+=-]+", value):
        raise ValueError(f"refusing to write {value!r} into ssh_config")
    return value


def render(reg: Registry, runtime: Path) -> tuple[str, str]:
    """(ssh_config, known_hosts) for every bound node; values are validated, never interpolated."""
    conf, known = [], []
    for n in reg.nodes():
        if not n.bound or not n.addresses:
            continue
        keys = reg.keys(n.id)
        conf.append(
            f"Host {_quote(n.alias)}\n"
            f"    HostName {_quote(n.addresses[0])}\n    Port {int(n.port)}\n"
            f"    User {_quote(n.user)}\n"
            f"    IdentityFile {_quote(str(keys / 'login'))}\n"
            f"    CertificateFile {_quote(str(keys / 'login-cert.pub'))}\n"
            f"    IdentitiesOnly yes\n    HostKeyAlias {_quote(n.id)}\n"
            f"    UserKnownHostsFile {_quote(str(config_home() / 'known_hosts'))}\n"
            "    StrictHostKeyChecking yes\n    UpdateHostKeys no\n"
            f"    ControlMaster auto\n    ControlPath {_quote(str(runtime))}/wd-%C\n"
            "    ControlPersist 10m\n    ServerAliveInterval 10\n    ServerAliveCountMax 3\n"
        )
        known.append(
            f"{_quote(n.id)} {_quote(n.host_key.split()[0])} {_quote(n.host_key.split()[1])}"
        )
    return "\n".join(conf), "\n".join(known) + ("\n" if known else "")


def write_config(reg: Registry, runtime: Path) -> Path:
    conf, known = render(reg, runtime)
    home = config_home()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, text in (("ssh_config", conf), ("known_hosts", known)):
        partial = home / f"{name}.partial"
        partial.write_text(text)
        partial.chmod(0o600)
        partial.replace(home / name)
    return home / "ssh_config"


def include_line() -> str:
    return f"Include {config_home() / 'ssh_config'}"


def add_include(ssh_config: Path) -> bool:
    """Prepends the Include once, after the user agreed; other entries are never touched."""
    line = include_line()
    text = ssh_config.read_text() if ssh_config.exists() else ""
    if line in text.splitlines():
        return False
    ssh_config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    ssh_config.write_text(f"{line}\n{text}")
    return True
