"""GitHub release assets as workload components (PRD-08 PROF-26).

The newest stable release with a matching asset wins, else the newest prerelease (nightly). The
archive is checksummed, unpacked under /opt/<name> with path-safe filters, and its entry point is
linked into /usr/local/bin. Without a matching asset the tool is built from its Git source with
`dotnet publish`, the PROF-16 way. Release metadata and archives are untrusted input.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from wraithdock.stick.build import sha256

API = "https://api.github.com/repos/{repo}/releases?per_page=30"


def pick(releases: list[dict[str, Any]], pattern: str) -> tuple[str, str, str] | None:
    """(tag, asset name, download URL) of the best match: stable first, then prerelease."""
    for stable in (True, False):
        for release in releases:
            if bool(release.get("prerelease")) == (not stable) and not release.get("draft"):
                for asset in release.get("assets", []):
                    if fnmatch.fnmatch(asset["name"], pattern):
                        return release["tag_name"], asset["name"], asset["browser_download_url"]
    return None


def _runnable(path: Path) -> bool:
    """An ELF binary or a script with an interpreter line."""
    with path.open("rb") as f:
        head = f.read(4)
    return head == b"\x7fELF" or head.startswith(b"#!")


def unpack(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for member in z.namelist():
                target = (dest / member).resolve()
                if not target.is_relative_to(dest.resolve()):
                    raise ValueError(f"unsafe path in archive: {member}")
            z.extractall(dest)  # noqa: S202 - every member was checked above
            for info in z.infolist():  # zip keeps Unix modes in the high bits
                path = dest / info.filename
                if mode := info.external_attr >> 16:
                    path.chmod(mode & 0o755 | 0o600)
                elif not info.is_dir() and _runnable(path):  # zipped on Windows: no modes
                    path.chmod(0o755)
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="data")  # noqa: S202 - the data filter rejects unsafe members


def entry_point(root: Path, name: str) -> Path | None:
    """The executable called like the tool, else the only ELF executable."""
    candidates = [p for p in root.rglob("*") if p.is_file() and os.access(p, os.X_OK)]
    for p in candidates:
        if p.stem.lower() == name.lower():
            return p
    elves = [p for p in candidates if p.read_bytes()[:4] == b"\x7fELF"]
    return elves[0] if len(elves) == 1 else None


def publish_argv(checkout: Path, project: str, out: Path) -> list[str]:
    """`dotnet publish` of `project` inside the checkout, else of the whole repository."""
    if project and (project.startswith("/") or ".." in Path(project).parts):
        raise ValueError(f"not a project inside the repository: {project!r}")
    target = checkout / project if project else checkout
    return ["dotnet", "publish", str(target), "-c", "Release", "-r", "linux-x64",
            "--self-contained", "-o", str(out)]  # fmt: skip


def install(repo: str, pattern: str, name: str, root: Path, source: str = "", *,
            project: str = "", entry: str = "") -> dict[str, str]:  # fmt: skip
    opt = root / "opt" / name
    with urllib.request.urlopen(API.format(repo=repo), timeout=30) as response:  # noqa: S310
        releases = json.load(response)
    chosen = pick(releases, pattern)
    with tempfile.TemporaryDirectory(dir=root / "var/cache") as tmp:
        if chosen:
            tag, asset, url = chosen
            archive = Path(tmp) / asset
            with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310
                archive.write_bytes(response.read())
            record = {"repo": repo, "tag": tag, "asset": asset, "sha256": sha256(archive)}
            unpack(archive, opt)
        elif source:
            checkout = Path(tmp) / "src"
            subprocess.run(["git", "clone", "--depth", "1", source, str(checkout)], check=True)
            git = ["git", "-C", str(checkout), "rev-parse", "HEAD"]
            head = subprocess.run(git, capture_output=True, text=True, check=True).stdout.strip()
            subprocess.run(publish_argv(checkout, project, opt), check=True)
            record = {"repo": repo, "source": source, "commit": head, "built": "dotnet publish"}
        else:
            raise LookupError(f"{repo}: no release asset matches {pattern!r} and no source given")
    exe = entry_point(opt, entry or name)
    if exe is None:
        raise LookupError(f"{repo}: no entry point called {entry or name!r} in the installed files")
    link = root / "usr/local/bin" / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.unlink(missing_ok=True)
    link.symlink_to("/" + str(exe.relative_to(root)))
    record["entry"] = link.readlink().as_posix()
    registry = root / "var/lib/wraithdock/assets.json"
    known = json.loads(registry.read_text()) if registry.exists() else {}
    registry.write_text(json.dumps(known | {name: record}, indent=2) + "\n")
    return record
