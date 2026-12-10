"""DNS-SD advertisement through an Avahi static service file (PRD-03 NODE-04..07).

Avahi watches /etc/avahi/services and reloads a changed file itself, so publishing is writing
one XML file atomically, and only when its content changes.
"""

from __future__ import annotations

import os
import platform
import re
from collections.abc import Mapping
from pathlib import Path
from xml.sax.saxutils import escape

from wraithdock.node.state import write

SERVICE = "_wraithdock._tcp"
SERVICE_FILE = "etc/avahi/services/wraithdock.service"
MAX_STRING, MAX_TOTAL = 255, 1024
PRIVATE = re.compile(r"([0-9a-f]{2}[:-]){5}[0-9a-f]{2}|serial|/home/|\S@\S", re.I)


def coarse_gib(n_bytes: int) -> str:
    """Rounded to a power of two: enough to choose a node, too coarse to fingerprint one."""
    gib = max(1, n_bytes // 2**30)
    return f"{1 << (gib.bit_length() - 1)}G"


def txt(
    node: Mapping[str, object], enroll: bool, details: bool, facts: Mapping[str, str]
) -> dict[str, str]:
    record = {"v": "1", "id": str(node["id"]), "enroll": "1" if enroll else "0"}
    if details:
        record |= {"name": str(node["hostname"])} | dict(facts)
    lint(record)
    return record


def lint(record: Mapping[str, str]) -> None:
    """NODE-05: each string <= 255 bytes, all <= 1 KiB, no MACs, serials or paths."""
    total = 0
    for key, value in record.items():
        item = f"{key}={value}".encode()
        if len(item) > MAX_STRING:
            raise ValueError(f"TXT {key} longer than {MAX_STRING} bytes")
        if PRIVATE.search(value):
            raise ValueError(f"TXT {key} looks private: {value!r}")
        total += len(item) + 1
    if total > MAX_TOTAL:
        raise ValueError(f"TXT record of {total} bytes exceeds {MAX_TOTAL}")


def facts() -> dict[str, str]:
    """Coarse hardware facts for TXT (`os`, `arch`, `cores`, `mem`, `gpu`, `disk`)."""
    os_release = Path("/etc/os-release").read_text() if Path("/etc/os-release").exists() else ""
    os_id = re.search(r"^ID=\"?([\w.-]+)", os_release, re.M)
    meminfo = Path("/proc/meminfo").read_text() if Path("/proc/meminfo").exists() else ""
    mem = re.search(r"^MemTotal:\s+(\d+) kB", meminfo, re.M)
    gpu = "none"
    vendors = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
    for card in Path("/sys/class/drm").glob("card[0-9]/device/vendor"):
        gpu = vendors.get(card.read_text().strip(), "other")
    disk = os.statvfs("/")
    cpu = re.search(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(), re.M)
    return {
        "os": os_id[1] if os_id else "linux",
        "arch": platform.machine(),
        "cpu": (cpu[1].strip() if cpu else "unknown")[:64],
        "cores": str(os.cpu_count() or 1),
        "mem": coarse_gib(int(mem[1]) * 1024) if mem else "unknown",
        "gpu": gpu,
        "disk": coarse_gib(disk.f_blocks * disk.f_frsize),
    }


def service_xml(name: str, port: int, record: Mapping[str, str]) -> str:
    rows = "".join(
        f"    <txt-record>{escape(f'{k}={v}')}</txt-record>\n" for k, v in record.items()
    )
    return (
        '<?xml version="1.0" standalone="no"?>\n'
        '<!DOCTYPE service-group SYSTEM "avahi-service.dtd">\n'
        f'<service-group>\n  <name replace-wildcards="yes">{escape(name)}</name>\n'
        f"  <service>\n    <type>{SERVICE}</type>\n    <port>{port}</port>\n{rows}"
        "  </service>\n</service-group>\n"
    )


def publish(root: Path, xml: str | None) -> None:
    """Writes (or, with `xml=None`, removes) the service file; Avahi notices by itself."""
    path = root / SERVICE_FILE
    if xml is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, xml, 0o644)
