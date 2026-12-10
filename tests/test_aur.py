"""The AUR PKGBUILD rendered for a release (PRD-09 REL-16)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUM = "ab" * 32


def render(tag: str = "v20261210", sha256: str = SUM) -> str:
    spec = importlib.util.spec_from_file_location("render", ROOT / "packaging/aur/render.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text: str = module.render((ROOT / "packaging/arch/PKGBUILD").read_text(), "0.1.0", tag, sha256)
    return text


def test_the_release_archive_is_built_pinned_by_its_checksum() -> None:
    text = render()
    assert "pkgver=0.1.0.20261210\n" in text
    assert "_src=WraithDock-20261210\n" in text
    assert (
        'source=("$_src.tar.gz::https://github.com/Hawkynt/WraithDock/archive/refs/tags/$_tag'
        in text
    )
    assert f"sha256sums=('{SUM}')" in text
    assert "git+file" not in text and "pkgver()" not in text and "SKIP" not in text
    assert "$srcdir/wraithdock/" not in text and "$srcdir/wraithdock-" not in text
    assert "package_wraithdock-node()" in text and "package_wraithdock-client()" in text


def test_only_a_release_tag_and_a_checksum_are_taken() -> None:
    for tag, sha in (("main", SUM), ("v2026121", SUM), ("v20261210", "x" * 64), ("v20261210", "")):
        with pytest.raises(ValueError):
            render(tag, sha)


def test_the_rendered_file_is_one_makepkg_reads(tmp_path: Path) -> None:
    (tmp_path / "PKGBUILD").write_text(render())
    assert subprocess.run(["bash", "-n", "PKGBUILD"], cwd=tmp_path, check=False).returncode == 0
    if not shutil.which("makepkg"):
        pytest.skip("makepkg is Arch's; the release job runs this in an Arch container")
    info = subprocess.run(["makepkg", "--printsrcinfo"], cwd=tmp_path, capture_output=True,
                          text=True, check=True).stdout  # fmt: skip
    assert "pkgbase = wraithdock" in info and "pkgver = 0.1.0.20261210" in info
    assert "pkgname = wraithdock-client" in info
