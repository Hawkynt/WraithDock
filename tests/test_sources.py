"""Components built from source at creation (PRD-08 PROF-16, PROF-24): AUR, Git, PKGBUILD dirs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from wraithdock.stick import sources
from wraithdock.stick.sources import Source


def test_a_component_names_its_source() -> None:
    assert sources.parse("zfs-dkms") == Source(
        "zfs-dkms", "aur", "https://aur.archlinux.org/zfs-dkms.git"
    )
    assert sources.parse("aur:tilewin") == Source(
        "tilewin", "aur", "https://aur.archlinux.org/tilewin.git"
    )
    git = sources.parse("git+https://github.com/Hawkynt/failBrauwser.git")
    assert git == Source("failBrauwser", "git", "https://github.com/Hawkynt/failBrauwser.git")
    assert sources.parse("/srv/pkgbuilds/mytool/") == Source(
        "mytool", "dir", "/srv/pkgbuilds/mytool"
    )


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "aur:",
        "aur:../x",
        "git+file:///etc",
        "git+ssh://host/x",
        "git+https://",
        "relative/dir",
        "aur:a b",
        "-rf",
    ],
)
def test_hostile_or_unclear_names_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        sources.parse(bad)


def test_additions_split_into_repository_and_source_packages() -> None:
    repo, built = sources.split(("htop", "aur:yay-bin", "git+https://x.org/a/tool.git", "/p/d"))
    assert repo == ["htop"] and [s.kind for s in built] == ["aur", "git", "dir"]


def test_the_build_user_is_never_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUDO_USER", "hawk")
    assert sources.build_user() == "hawk"
    monkeypatch.setenv("SUDO_USER", "root")
    assert sources.build_user() == "wraithdock-build"
    monkeypatch.delenv("SUDO_USER")
    assert sources.build_user() == "wraithdock-build"  # never nobody: uid 65534 is taken


class Recorder:
    """Stands in for the upstream tools; makechrootpkg drops one package into PKGDEST."""

    def __init__(self, commit: str = "c0ffee") -> None:
        self.calls: list[list[str]] = []
        self.commit = commit

    def __call__(
        self,
        argv: list[str],
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        log: Path | None = None,
    ) -> str:
        self.calls.append(argv)
        if argv[0] == "git" and "rev-parse" in argv:
            return self.commit + "\n"
        if argv[0] == "makechrootpkg":
            assert env is not None
            Path(env["PKGDEST"], "tool-1.0-1-x86_64.pkg.tar.zst").write_bytes(b"pkg")
        return ""


def test_a_build_runs_in_a_clean_chroot_as_an_unprivileged_user(tmp_path: Path) -> None:
    run = Recorder()
    root = tmp_path / "stick"
    record = sources.build(
        Source("tool", "aur", "https://aur.archlinux.org/tool.git"),
        root,
        tmp_path / "cache",
        tmp_path / "pacman.conf",
        run,
        user="nobody",
    )
    tools = [c[0] for c in run.calls]
    assert "mkarchroot" in tools and "makechrootpkg" in tools
    make = next(c for c in run.calls if c[0] == "makechrootpkg")
    assert "-c" in make and make[make.index("-U") : make.index("-U") + 2] == ["-U", "nobody"]
    assert record["source"] == "https://aur.archlinux.org/tool.git" and record["commit"] == "c0ffee"
    assert record["packages"] == {"tool-1.0-1-x86_64.pkg.tar.zst": sources.digest(b"pkg")}
    assert (root / "var/cache/wd-built/tool-1.0-1-x86_64.pkg.tar.zst").read_bytes() == b"pkg"
    assert (root / "var/lib/wraithdock/build-logs/tool.log").exists()  # PROF-24
    built = json.loads((root / "var/lib/wraithdock/built.json").read_text())
    assert built["tool"]["commit"] == "c0ffee"


def test_the_same_commit_comes_from_the_cache(tmp_path: Path) -> None:
    first, second = Recorder(), Recorder()
    for run, stick in ((first, "a"), (second, "b")):
        sources.build(
            Source("tool", "aur", "https://aur.archlinux.org/tool.git"),
            tmp_path / stick,
            tmp_path / "cache",
            tmp_path / "p.conf",
            run,
            user="u",
        )
    assert any(c[0] == "makechrootpkg" for c in first.calls)
    assert not any(c[0] == "makechrootpkg" for c in second.calls)
    assert (tmp_path / "b/var/cache/wd-built/tool-1.0-1-x86_64.pkg.tar.zst").exists()


def test_a_build_that_produces_nothing_fails_visibly(tmp_path: Path) -> None:
    def run(argv: list[str], **_: object) -> str:
        return "c0ffee\n" if "rev-parse" in argv else ""

    with pytest.raises(sources.BuildError, match="tool"):
        sources.build(
            Source("tool", "aur", "https://aur.archlinux.org/tool.git"),
            tmp_path / "s",
            tmp_path / "cache",
            tmp_path / "p.conf",
            run,
            user="u",
        )


def test_dkms_modules_must_be_built_for_every_kernel() -> None:
    """PROF-16: a DKMS module that failed is a failed component, never a silent one."""
    ok = "zfs/2.2.6, 6.12.1-arch1-1, x86_64: installed\n"
    assert sources.dkms_failures(ok, ["6.12.1-arch1-1"]) == []
    assert sources.dkms_failures("zfs/2.2.6: added\n", ["6.12.1-arch1-1"]) == ["zfs/2.2.6"]
    two = ok + "zfs/2.2.6, 6.12.1-lts, x86_64: built\n"
    assert sources.dkms_failures(two, ["6.12.1-arch1-1", "6.12.1-lts"]) == ["zfs/2.2.6"]
    assert sources.dkms_failures("", ["6.12.1-arch1-1"]) == []


def test_a_pkgbuild_may_live_in_a_subdirectory_or_ship_with_the_stick_tool() -> None:
    tile = sources.parse("git+https://github.com/KsmBl/tileWin.git#subdir=packaging/aur")
    assert tile == Source("tileWin", "git", "https://github.com/KsmBl/tileWin.git", "packaging/aur")
    bundled = sources.parse("wd:failbrauwser")
    assert bundled.kind == "dir" and Path(bundled.location, "PKGBUILD").is_file()
    assert sources.is_source("wd:failbrauwser")
    for bad in (
        "git+https://x.org/a.git#subdir=../etc",
        "git+https://x.org/a.git#ref=x",
        "wd:nope",
    ):
        with pytest.raises(ValueError):
            sources.parse(bad)


def test_a_subdirectory_build_runs_there(tmp_path: Path) -> None:
    seen: list[Path | None] = []

    def run(argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None,
            log: Path | None = None) -> str:  # fmt: skip
        if argv[0] == "makechrootpkg":
            seen.append(cwd)
            assert env is not None
            Path(env["PKGDEST"], "tilewin-1-1-x86_64.pkg.tar.zst").write_bytes(b"p")
        return "c0ffee\n" if "rev-parse" in argv else ""

    source = Source("tileWin", "git", "https://github.com/KsmBl/tileWin.git", "packaging/aur")
    sources.build(source, tmp_path / "s", tmp_path / "c", tmp_path / "p.conf", run, user="u")
    assert seen == [tmp_path / "c/src/tileWin/packaging/aur"]


def test_a_failed_tool_names_its_log_and_shows_its_end(tmp_path: Path) -> None:
    log = tmp_path / "x.log"
    with pytest.raises(sources.BuildError) as failure:
        sources.run(["sh", "-c", "for i in $(seq 100); do echo line$i; done; exit 3"], log=log)
    text = str(failure.value)
    assert str(log) in text and "line100" in text and "line1\n" not in text


def test_the_chroot_tools_always_see_a_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """arch-nspawn builds its slice name from $SUDO_USER or $USER (PROF-16)."""
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)
    seen: dict[str, str] = {}

    def run(argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None,
            log: Path | None = None) -> str:  # fmt: skip
        if argv[0] in ("mkarchroot", "makechrootpkg"):
            assert env is not None
            seen[argv[0]] = env.get("USER", "")
            if argv[0] == "makechrootpkg":
                Path(env["PKGDEST"], "t-1-1-any.pkg.tar.zst").write_bytes(b"p")
        return "c0ffee\n" if "rev-parse" in argv else ""

    sources.build(Source("t", "aur", "https://aur.archlinux.org/t.git"), tmp_path / "s",
                  tmp_path / "c", tmp_path / "p.conf", run, user="u")  # fmt: skip
    assert seen == {"mkarchroot": "root", "makechrootpkg": "root"}
