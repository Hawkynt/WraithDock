"""Finding nodes (PRD-05 CLI-05, 06): Avahi's own browser, parsed; TXT values stay hints.

`avahi-browse -p` output is untrusted network input: fields are length-checked and only the
allow-listed TXT keys are kept. Presence never means reachable (CLI-07).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field

KEYS = {"v", "id", "name", "os", "arch", "cpu", "cores", "mem", "gpu", "disk", "enroll"}
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class Seen:
    id: str
    name: str
    address: str
    port: int
    txt: dict[str, str] = field(default_factory=dict)


def _unescape(text: str) -> str:
    return re.sub(r"\\(\d{3})", lambda m: chr(int(m[1])), text)


def parse(output: str) -> list[Seen]:
    found: dict[str, Seen] = {}
    for line in output.splitlines():
        parts = line.split(";")
        if len(parts) < 10 or parts[0] != "=" or parts[4] != "_wraithdock._tcp":
            continue
        txt = {}
        for item in re.findall(r'"((?:[^"\\]|\\.)*)"', ";".join(parts[9:])):
            key, _, value = _unescape(item).partition("=")
            if key in KEYS and len(value) <= 255 and value.isprintable():
                txt[key] = value
        node_id = txt.get("id", "")
        if not UUID.match(node_id) or not parts[8].isdigit():
            continue
        name = re.sub(r"[^a-z0-9-]", "", txt.get("name", "").lower())[:63] or node_id[:8]
        address = (
            parts[7]
            if ":" not in parts[7]
            else f"{parts[7]}%{parts[1]}"
            if parts[7].startswith("fe80")
            else parts[7]
        )
        found.setdefault(node_id, Seen(node_id, name, address, int(parts[8]), txt))
    return list(found.values())


def browse(timeout: float = 5) -> list[Seen]:
    done = subprocess.run(
        ["avahi-browse", "-p", "-r", "-t", "-k", "_wraithdock._tcp"],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return parse(done.stdout)
