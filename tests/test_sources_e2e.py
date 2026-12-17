"""A component built from source on the builder, for real (PRD-08 PROF-16, PROF-24).

The builder container runs `wraithdock-stick build-source` on a local PKGBUILD directory:
mkarchroot makes the clean chroot from the builder's dated archive, makechrootpkg builds as an
unprivileged user, the package lands in the new root with its record and build log, and a second
stick from the same sources takes the package from the cache without building.
"""

from __future__ import annotations

import json

import pytest

from harness.qemu import Builder

pytestmark = pytest.mark.end_to_end

PKGBUILD = """pkgname=wd-hello
pkgver=1
pkgrel=1
pkgdesc='marker package for the source-build test'
arch=(any)
license=(LGPL-3.0-or-later)
package() { install -Dm644 /dev/null "$pkgdir/usr/share/wd-hello/marker"; }
"""


def test_a_pkgbuild_builds_in_a_clean_chroot_then_comes_from_the_cache(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    work = tmp_path_factory.mktemp("sources")
    (work / "wd-hello").mkdir()
    (work / "wd-hello/PKGBUILD").write_text(PKGBUILD)
    with Builder(work) as builder:
        for root in ("root1", "root2"):
            builder.sh(
                f"wraithdock-stick build-source /work/wd-hello /work/{root} /etc/pacman.conf"
            )
        built = json.loads((work / "root1/var/lib/wraithdock/built.json").read_text())
        assert built["wd-hello"]["kind"] == "dir"
        assert list(built["wd-hello"]["packages"]) == ["wd-hello-1-1-any.pkg.tar.zst"]
        assert (work / "root2/var/cache/wd-built/wd-hello-1-1-any.pkg.tar.zst").exists()
        logs = [
            (work / root / "var/lib/wraithdock/build-logs/wd-hello.log").read_text()
            for root in ("root1", "root2")
        ]
        # the second log holds the clean chroot's update and no build
        assert ["Making package: wd-hello" in log for log in logs] == [True, False]
