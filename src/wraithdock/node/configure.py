"""`wraithdock-node config`: the stick wizard's changes, applied on the running node (IMG-45, 46).

`show` prints the node's profile for the wizard to start from. `apply` runs as root under the
`sudo` the client opens: it reads, on stdin, the profile the wizard started from, the one it
returns and the secrets, and carries out only the difference. The profile it started from, not
whatever this node holds now, is the base, so a value the wizard could not see is never changed
behind the user's back.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from wraithdock.stick import build, model, reconfigure, secrets

MANIFEST = "var/lib/wraithdock/manifest.json"
# The request's own start: sudo reads the password line before it only when PAM asks for one (an
# empty password is accepted unasked), so whatever precedes the mark is dropped, never parsed.
MARK = b"WRAITHDOCK-CONFIG-2\n"  # 2: options and packages built elsewhere follow the profiles
PACKAGE = re.compile(r"^[A-Za-z0-9@_+][A-Za-z0-9@._+-]*\.pkg\.tar\.[a-z0-9]+$")


def networks() -> list[str]:
    """The Wi-Fi networks NetworkManager knows; their keyfiles are root's alone."""
    done = subprocess.run(
        ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    out = []
    for line in done.stdout.splitlines():
        name, _, kind = line.replace("\\:", "\0").rpartition(":")
        if kind == "802-11-wireless":
            out.append(name.replace("\0", ":"))
    return out


def show(root: Path, user: str, hostname: str, wifi: Callable[[], list[str]] = networks) -> str:
    kept = reconfigure.current(root)
    if kept is not None:
        return model.dumps(kept)
    return model.dumps(reconfigure.derive(root, user, hostname, wifi()))


def frame(*parts: bytes) -> bytes:
    return b"".join(len(p).to_bytes(4, "big") + p for p in parts)


def request(
    base: model.StickConfig,
    new: model.StickConfig,
    held: secrets.Secrets,
    sources: str = "here",
    packages: dict[str, bytes] | None = None,
) -> bytes:
    """What the client sends after the sudo password line (IMG-46): the two profiles, where
    source components are built (#208), the packages built here if any, then the secrets."""
    built = packages or {}
    options = json.dumps({"sources": sources, "packages": list(built)}).encode()
    profiles = frame(model.dumps(base).encode(), model.dumps(new).encode(), options)
    return MARK + profiles + frame(*built.values()) + secrets.stream(held)


def parse(
    request: bytes,
) -> tuple[model.StickConfig, model.StickConfig, str, dict[str, bytes], secrets.Secrets]:
    at = request.find(MARK)
    if at < 0 or b"\n" in request[: max(at - 1, 0)]:
        raise ValueError("not a configuration request")
    (base_text, new_text, options_text), rest = unframe(request[at + len(MARK) :], 3)
    options = json.loads(options_text)
    sources, names = str(options.get("sources", "here")), [str(n) for n in options["packages"]]
    if sources not in reconfigure.SOURCES or not all(PACKAGE.match(n) for n in names):
        raise ValueError("a request names an unknown build place or package file")
    blobs, rest = unframe(rest, len(names))
    base, new = model.loads(base_text.decode()), model.loads(new_text.decode())
    built = dict(zip(names, blobs, strict=True))
    return base, new, sources, built, secrets.from_stream_bytes(rest)


def unframe(data: bytes, count: int) -> tuple[list[bytes], bytes]:
    out, at = [], 0
    for _ in range(count):
        size = int.from_bytes(data[at : at + 4], "big")
        if at + 4 + size > len(data):
            raise ValueError("truncated request")
        out.append(data[at + 4 : at + 4 + size])
        at += 4 + size
    return out, data[at:]


def boot_options(root: Path) -> str:
    """The kernel command line the boot menu passes now, for a new kernel's entries."""
    text = (root / "boot/EFI/BOOT/refind.conf").read_text(encoding="utf-8")
    found = re.search(r'^\s*options\s+"([^"]*)"', text, re.M)
    if not found:
        raise LookupError("the boot menu names no kernel options")
    return found.group(1)


def record(root: Path, config: model.StickConfig) -> None:
    """The node's profile and its manifest's workload list follow every change (AC-7)."""
    path = root / reconfigure.PROFILE
    path.parent.mkdir(parents=True, exist_ok=True)
    model.save(config, path)
    path.chmod(0o644)
    manifest = root / MANIFEST
    data = json.loads(manifest.read_text()) if manifest.exists() else {}
    data["selected_workloads"] = list(config.workloads)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(data, indent=2) + "\n")


def apply(
    request: bytes,
    root: Path = Path("/"),
    run: Callable[..., None] = build.run,
    device: Callable[[], str] | None = None,
    log: Callable[[str], None] = print,
    shape: Callable[[list[build.Step]], list[build.Step]] = list,
) -> int:
    """`shape` turns the node's plan into what runs: as it is on a node, `for_stick` on a stick
    at rest (IMG-47)."""
    base, new, sources, packages, held = parse(request)
    try:
        given = reconfigure.Given.of(held)
        if found := reconfigure.problems(base, new, given):
            for p in found:
                log(f"refused: {p.field}: {p.message}")
            return 2
        fstab = (root / "etc/fstab").read_text() if (root / "etc/fstab").exists() else ""
        plan = reconfigure.plan(base, new, given, fstab, sources=sources)
        plan.steps = shape(plan.steps)
        if plan.sources and sources == "sent" and not packages:
            log(f"refused: packages: {', '.join(plan.sources)} were to be sent, and none came")
            return 2
        if not plan.steps:
            record(root, new)
            log("nothing to change")
            return 0
        values = {"root": str(root)}
        if packages:  # built on the client: staged where the install step takes them from
            staged = root / reconfigure.STAGED.lstrip("/")
            shutil.rmtree(staged, ignore_errors=True)
            staged.mkdir(parents=True)
            for name, blob in packages.items():
                (staged / name).write_bytes(blob)
        if any(reconfigure.DISK in a for s in plan.steps for a in s.argv):
            from wraithdock.node import luks

            values["disk"] = (device or (lambda: luks.root_device(root)))()
        if any(reconfigure.OPTIONS in a for s in plan.steps for a in s.argv):
            values["options"] = boot_options(root)
        log(f"plan: {len(plan.steps)} steps")
        # the stick's helpers run as `python -m`: they find this package where it runs from
        package = str(Path(reconfigure.__file__).parents[2])
        os.environ["PYTHONPATH"] = package
        try:
            run(plan.steps, reconfigure.feeds(new, held), log, str(root), values)
        except RuntimeError as e:
            log(f"failed: {e}")
            return 1
        record(root, new)
        for note in plan.notes:
            log(f"note: {note}")
        return 0
    finally:
        held.wipe()


def main_apply() -> int:  # pragma: no cover - root and the live system; `apply` is tested
    if os.geteuid() != 0:
        print("changing the node needs root: the client runs it under sudo", file=sys.stderr)
        return 4
    data = sys.stdin.buffer.read()
    try:
        return apply(data, log=lambda line: print(line, flush=True))
    finally:
        data = b"\0" * len(data)
