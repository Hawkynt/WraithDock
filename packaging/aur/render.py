"""The AUR PKGBUILD of one release, made from packaging/arch/PKGBUILD (PRD-09 REL-16).

The Arch PKGBUILD builds the checkout it lives in. For the AUR the same split packages are built
from the release's tag archive on GitHub instead, pinned by its SHA-256, and the dated release
marker joins the version so every release is an update for AUR helpers: VERSION 0.1.0 released as
v20261210 becomes pkgver 0.1.0.20261210.

    python3 packaging/aur/render.py v20261210 <sha256 of the tag archive> > PKGBUILD
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
URL = "https://github.com/Hawkynt/WraithDock/archive/refs/tags"


def render(pkgbuild: str, version: str, tag: str, sha256: str) -> str:
    if not re.fullmatch(r"v\d{8}", tag) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError(f"not a release tag and checksum: {tag!r} {sha256!r}")
    body = pkgbuild.split("pkgbase=", 1)[1]
    body = re.sub(r"\npkgver\(\) \{\n.*?\n\}\n", "\n", body, flags=re.S)
    body = re.sub(r"^pkgver=.*$", f"pkgver={version}.{tag[1:]}", body, flags=re.M)
    body = re.sub(r"^source=.*$", f'source=("$_src.tar.gz::{URL}/$_tag.tar.gz")', body, flags=re.M)
    body = re.sub(r"^sha256sums=.*$", f"sha256sums=('{sha256}')", body, flags=re.M)
    body = body.replace("makedepends=(git ", "makedepends=(")
    for name in (
        "wraithdock-ui.desktop",
        "wraithdock-tray.desktop",
        "wraithdock-stick.desktop",
        "wraithdock-mirror.desktop",
    ):
        body = body.replace(f'"$srcdir/{name}"', f'"$srcdir/$_src/packaging/arch/{name}"')
    body = body.replace('"$srcdir/wraithdock/', '"$srcdir/$_src/')
    body = body.replace('"$srcdir/wraithdock"', '"$srcdir/$_src"')
    head = (
        "# Maintainer: Hawkynt <github@synthelicz.de>\n"
        f"# Release {tag} of https://github.com/Hawkynt/WraithDock, made from\n"
        "# packaging/arch/PKGBUILD by packaging/aur/render.py.\n"
        f"_tag={tag}\n_src=WraithDock-{tag[1:]}\n"
    )
    return f"{head}pkgbase={body}"


def main(argv: list[str]) -> int:
    tag, sha256 = argv
    version = (ROOT / "VERSION").read_text().strip()
    pkgbuild = (ROOT / "packaging/arch/PKGBUILD").read_text()
    sys.stdout.write(render(pkgbuild, version, tag, sha256))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
