"""Components built from source at creation (PRD-08 PROF-16, PROF-24): AUR, Git, PKGBUILD dirs."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from wraithdock.stick import sources, workloads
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


def test_bundled_git_sources_come_from_the_project_they_name() -> None:
    """PROF-31: a bundled PKGBUILD downloads from its `url`, never from somebody's fork."""
    pkgbuilds = Path(sources.__file__).parent / "pkgbuilds"
    checked = []
    for pkgbuild in sorted(pkgbuilds.glob("*/PKGBUILD")):
        text = pkgbuild.read_text()
        url = re.search(r"^url='([^']+)'", text, re.MULTILINE)
        assert url is not None, pkgbuild
        for repository in re.findall(r"git\+(https://[^\"'#]+)", text):
            assert repository.removesuffix(".git") == url[1], pkgbuild
            checked.append(pkgbuild.parent.name)
    assert {"failbrauwser", "tanksmanager"} <= set(checked)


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


SRCINFO = """\
pkgbase = ilspycmd-git
\tpkgver = 10.0
\tmakedepends = git
\tmakedepends = dotnet-sdk>=8
\tdepends = dotnet-runtime
\tdepends = powershell
\tdepends_x86_64 = glibc

pkgname = ilspycmd-git
"""


def test_srcinfo_lists_every_dependency_without_its_version() -> None:
    assert sources.dependencies(SRCINFO) == [
        "git",
        "dotnet-sdk",
        "dotnet-runtime",
        "powershell",
        "glibc",
    ]


class AurRecorder(Recorder):
    """The repositories have everything but `powershell`; the AUR has it prebuilt."""

    def __call__(
        self,
        argv: list[str],
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        log: Path | None = None,
    ) -> str:
        if argv[0] == "git" and "clone" in argv:
            Path(argv[-1]).mkdir(parents=True)
            if argv[-1].endswith("ilspycmd-git"):
                Path(argv[-1], ".SRCINFO").write_text(SRCINFO)
        if argv[0] == "pacman" and "-Sp" in argv:
            self.calls.append(argv)
            if argv[-1] == "powershell":
                raise subprocess.CalledProcessError(1, argv)
            return argv[-1] + "\n"
        if argv[0] == "curl":
            self.calls.append(argv)
            url = argv[-1]
            if "info" in url:
                found = [{"Name": "powershell-bin", "Provides": ["powershell=7.7.1"]}]
                return json.dumps({"results": found if "powershell-bin" in url else []})
            return json.dumps({"results": []})
        if argv[0] == "makechrootpkg":
            assert env is not None
            self.calls.append(argv)
            name = "powershell-bin" if "powershell-bin" in str(cwd) else "ilspycmd-git"
            Path(env["PKGDEST"], f"{name}-1-1-x86_64.pkg.tar.zst").write_bytes(name.encode())
            return ""
        return super().__call__(argv, env, cwd, log)


def test_a_dependency_only_the_aur_has_is_built_first_and_handed_to_the_build(
    tmp_path: Path,
) -> None:
    """ilspycmd-git needs powershell, which no repository carries (PROF-16)."""
    run = AurRecorder()
    root = tmp_path / "stick"
    record = sources.build(
        sources.parse("ilspycmd-git"), root, tmp_path / "c", tmp_path / "p.conf", run, user="u"
    )
    makes = [c for c in run.calls if c[0] == "makechrootpkg"]
    assert len(makes) == 2  # powershell-bin, then ilspycmd-git
    staged = root / sources.BUILT / "powershell-bin-1-1-x86_64.pkg.tar.zst"
    assert makes[1][makes[1].index("-I") + 1] == str(staged)  # installed into the chroot
    assert staged.exists()  # and onto the stick: it is a runtime dependency
    assert record["requires"] == ["powershell-bin"]
    built = json.loads((root / sources.RECORD).read_text())
    assert set(built) == {"ilspycmd-git", "powershell-bin"}


def test_a_dependency_nobody_has_fails_with_its_name(tmp_path: Path) -> None:
    class Nowhere(AurRecorder):
        def __call__(
            self,
            argv: list[str],
            env: dict[str, str] | None = None,
            cwd: Path | None = None,
            log: Path | None = None,
        ) -> str:
            if argv[0] == "curl":
                return json.dumps({"results": []})
            return super().__call__(argv, env, cwd, log)

    with pytest.raises(sources.BuildError, match="powershell"):
        sources.build(
            sources.parse("ilspycmd-git"),
            tmp_path / "s",
            tmp_path / "c",
            tmp_path / "p.conf",
            Nowhere(),
            user="u",
        )


def test_the_aur_provider_prefers_the_prebuilt_package() -> None:
    def fetch(url: str) -> dict[str, Any]:
        if "powershell-bin" in url:
            return {"results": [
                {"Name": "powershell", "Provides": []},
                {"Name": "powershell-bin", "Provides": ["powershell=7.7.1"]},
            ]}  # fmt: skip
        return {"results": [{"Name": "x-git", "Provides": ["x"], "NumVotes": 3},
                            {"Name": "x-fork", "Provides": ["x"], "NumVotes": 9}]}  # fmt: skip

    assert sources.aur_provider("powershell", fetch) == "powershell-bin"
    assert sources.aur_provider("x", fetch) == "x-fork"  # no exact name: the most voted


def test_a_source_may_ask_for_the_newest_release() -> None:
    tile = sources.parse(
        "git+https://github.com/KsmBl/tileWin.git#subdir=packaging/aur&release=latest"
    )
    assert tile.subdir == "packaging/aur" and tile.release == "latest"
    with pytest.raises(ValueError):
        sources.parse("git+https://x.org/a.git#subdir=p&release=v1.2")  # newest, or none at all
    assert workloads.TILEWIN.endswith("&release=latest")


def test_the_newest_release_is_built_and_cached_per_release(tmp_path: Path) -> None:
    """A PKGBUILD that pins an old `pkgver` is built at the repository's newest version tag."""
    pkgbuild = tmp_path / "c/src/tileWin/packaging/aur/PKGBUILD"
    pkgbuild.parent.mkdir(parents=True)
    pinned = 'pkgname=tilewin\npkgver=1.11\nsource=("tileWin::git+https://x#tag=v$pkgver")\n'
    built: list[str] = []

    def runner(tags: str) -> Callable[..., str]:
        def run(argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None,
                log: Path | None = None) -> str:  # fmt: skip
            if argv[0] == "git" and "clone" in argv:
                pkgbuild.write_text(pinned)
            if argv[0] == "git" and "checkout" in argv:
                pkgbuild.write_text(pinned)  # local edits are dropped before the pull
            if argv[0] == "git" and "tag" in argv:
                return tags
            if argv[0] == "makechrootpkg":
                assert env is not None and cwd is not None
                built.append((cwd / "PKGBUILD").read_text().splitlines()[1])
                Path(env["PKGDEST"], "tilewin-1-1-x86_64.pkg.tar.zst").write_bytes(b"p")
            return "c0ffee\n" if "rev-parse" in argv else ""

        return run

    source = sources.parse(
        "git+https://github.com/KsmBl/tileWin.git#subdir=packaging/aur&release=latest"
    )
    for stick, tags in (("a", "v1.14\nv1.13\nv1.9\n"), ("b", "v1.14\nv1.13\n"),
                        ("c", "v1.15\nv1.14\n")):  # fmt: skip
        record = sources.build(source, tmp_path / stick, tmp_path / "c", tmp_path / "p.conf",
                               runner(tags), user="u")  # fmt: skip
    assert built == ["pkgver=1.14", "pkgver=1.15"]  # the second stick came from the cache
    assert record["commit"].startswith("v1.15-")
    with pytest.raises(sources.BuildError, match="no release"):
        sources.build(source, tmp_path / "d", tmp_path / "c", tmp_path / "p.conf", runner(""),
                      user="u")  # fmt: skip
