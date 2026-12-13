"""Components built from source at creation (PRD-08 PROF-16, PROF-24).

A component that Arch does not package comes from the AUR (`zfs-dkms`, `aur:tilewin`), a Git
repository with a PKGBUILD (`git+https://…`) or a local PKGBUILD directory (`/path/to/dir`). The
stick tool builds it on the builder with devtools' `makechrootpkg` in a clean chroot
(`<cache>/chroot`, made by `mkarchroot` from the stick's own pacman configuration). Packages are
cached per source commit, so the next stick from the same commit skips the build. The packages
are then copied into the new root for `pacman -U`, and the source URL, commit, package checksums
and build log are recorded with the creation record. A build that fails or produces nothing fails
its step, and with it the creation. A dependency no repository carries comes from the AUR the
same way, built first and installed into the build chroot with `makechrootpkg -I`; a prebuilt
`-bin` provider is taken over a source build, as it builds in seconds instead of hours. A DKMS
module that did not build for every installed kernel does the same (`dkms_failures`).

Sourcing: rung 0. makechrootpkg, mkarchroot, git and dkms do the work; this module only
orders them and keeps the record.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

CACHE = Path("/var/cache/wraithdock/build")
BUILT = "var/cache/wd-built"  # inside the new root: the packages for `pacman -U`
RECORD = "var/lib/wraithdock/built.json"
LOGS = "var/lib/wraithdock/build-logs"
NAME = re.compile(r"^[A-Za-z0-9@_+][A-Za-z0-9@._+-]{0,127}$")
SUBDIR = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")
AUR_RPC = "https://aur.archlinux.org/rpc/v5"
VERSION = re.compile(r"[<>=].*$")
HTTPS = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._~%/+-]+$")

Run = Callable[..., str]


class BuildError(RuntimeError):
    pass


@dataclass(frozen=True)
class Source:
    name: str
    kind: str  # aur | git | dir
    location: str  # clone URL, or the PKGBUILD directory on the builder
    subdir: str = ""  # where the PKGBUILD is inside the repository (`#subdir=`)
    # `latest`: built at the repository's newest release tag, whatever version the PKGBUILD pins
    release: str = ""


def _name(name: str) -> str:
    if not NAME.match(name) or ".." in name:
        raise ValueError(f"not a package name: {name!r}")
    return name


def bundled(name: str) -> Path:
    """A PKGBUILD that ships with the stick tool, for upstreams that have none."""
    return Path(str(files("wraithdock.stick") / "pkgbuilds" / _name(name)))


def parse(spec: str) -> Source:
    """`name` or `aur:name` (AUR), `git+https://…[#subdir=path][&release=latest]` (a repository
    with a PKGBUILD, optionally built at its newest release tag),
    `/abs/dir`, or `wd:name` (a PKGBUILD bundled with the stick tool)."""
    if spec.startswith("wd:"):
        here = bundled(spec.removeprefix("wd:"))
        if not (here / "PKGBUILD").is_file():
            raise ValueError(f"no bundled PKGBUILD: {spec!r}")
        return Source(here.name, "dir", str(here))
    if spec.startswith("git+"):
        url, _, fragment = spec.removeprefix("git+").partition("#")
        fields = dict(part.partition("=")[::2] for part in fragment.split("&")) if fragment else {}
        subdir, release = fields.pop("subdir", ""), fields.pop("release", "")
        if (
            fields
            or (fragment and not subdir)
            or (subdir and not SUBDIR.match(subdir))
            or (".." in subdir)
        ):
            raise ValueError(f"only #subdir=relative/path follows a Git URL: {spec!r}")
        if release not in ("", "latest"):
            raise ValueError(f"release=latest is the only release a source names: {spec!r}")
        if not HTTPS.match(url):
            raise ValueError(f"only https:// Git URLs are built: {spec!r}")
        name = _name(url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"))
        return Source(name, "git", url, subdir, release)
    if spec.startswith("/"):
        path = spec.rstrip("/")
        return Source(_name(path.rsplit("/", 1)[-1]), "dir", path)
    name = _name(spec.removeprefix("aur:"))
    return Source(name, "aur", f"https://aur.archlinux.org/{name}.git")


def is_source(spec: str) -> bool:
    return spec.startswith(("aur:", "git+", "/", "wd:"))


def split(additions: Iterable[str]) -> tuple[list[str], list[Source]]:
    """The profile's additions: repository packages, and what has to be built (PROF-24)."""
    repo, built = [], []
    for spec in additions:
        if is_source(spec):
            built.append(parse(spec))
        else:
            repo.append(spec)
    return repo, built


BUILD_ACCOUNT = "wraithdock-build"


def build_user() -> str:
    """makechrootpkg refuses to build as root: the user who ran sudo or pkexec, else a system
    account of our own. Not `nobody`: makechrootpkg's builduser takes the account's uid, and
    the chroot already names uid 65534 `nobody`, so sudo would not match builduser's pacman
    rule."""
    from wraithdock.stick.secrets import invoker

    return invoker() or BUILD_ACCOUNT


def ensure_account(user: str, run: Run) -> None:
    if user != BUILD_ACCOUNT:
        return
    if subprocess.run(["id", "-u", user], capture_output=True, check=False).returncode:
        run(["useradd", "--system", "--no-create-home", "--shell", "/usr/bin/nologin", user])


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None,
        log: Path | None = None) -> str:  # fmt: skip
    """Runs one tool; with `log` its output goes there and a failure names the log."""
    if log is None:
        return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True,
                              check=True).stdout  # fmt: skip
    with log.open("a") as out:
        done = subprocess.run(argv, env=env, cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                              check=False)  # fmt: skip
    if done.returncode:
        tail = "\n".join(log.read_text(errors="replace").splitlines()[-40:])
        raise BuildError(f"{argv[0]} failed ({done.returncode}); log: {log}\n{tail}")
    return ""


def dependencies(srcinfo: str) -> list[str]:
    """Every depends, makedepends and checkdepends of a `.SRCINFO`, any architecture, versions
    dropped, in order of appearance."""
    found: list[str] = []
    for line in srcinfo.splitlines():
        key, _, value = line.strip().partition(" = ")
        if key.split("_")[0] in ("depends", "makedepends", "checkdepends") and value:
            name = VERSION.sub("", value.strip())
            if name not in found:
                found.append(name)
    return found


def aur_provider(dep: str, fetch: Callable[[str], dict[str, Any]]) -> str | None:
    """The AUR package that satisfies `dep`: its prebuilt `-bin` variant, the package of that
    name, else the most voted package that provides it."""

    def provides(entry: dict[str, Any]) -> bool:
        return dep in {VERSION.sub("", p) for p in entry.get("Provides") or ()}

    named = {r["Name"]: r for r in fetch(f"{AUR_RPC}/info?arg[]={dep}&arg[]={dep}-bin")["results"]}
    if f"{dep}-bin" in named and provides(named[f"{dep}-bin"]):
        return f"{dep}-bin"
    if dep in named:
        return dep
    found = [r for r in fetch(f"{AUR_RPC}/search/{dep}?by=provides")["results"] if provides(r)]
    return max(found, key=lambda r: r.get("NumVotes", 0))["Name"] if found else None


def _in_repositories(dep: str, chroot: Path, pacman_conf: Path, run: Run) -> bool:
    db = chroot / "root/var/lib/pacman"
    argv = ["pacman", "--config", str(pacman_conf), "--dbpath", str(db), "-Sp", "--print-format",
            "%n", dep]  # fmt: skip
    try:
        run(argv)
    except (subprocess.CalledProcessError, BuildError):
        return False
    return True


def _checkout(source: Source, src: Path, run: Run) -> str:
    """The sources in `src`; returns the commit (Git) or a digest of the directory (PKGBUILD)."""
    if source.kind == "dir":
        shutil.rmtree(src, ignore_errors=True)
        shutil.copytree(source.location, src, symlinks=True)
        files = sorted(p for p in src.rglob("*") if p.is_file())
        return digest(b"".join(p.name.encode() + p.read_bytes() for p in files))[:40]
    git = ["git", "-c", "safe.directory=*"]
    if (src / ".git").exists():
        run([*git, "-C", str(src), "checkout", "--quiet", "--", "."])  # a release's rewrite
        run([*git, "-C", str(src), "pull", "--ff-only", "--quiet"])
    else:
        src.parent.mkdir(parents=True, exist_ok=True)
        run([*git, "clone", "--quiet", "--", source.location, str(src)])
    if source.release:
        return _release(source, src, git, run)
    return run([*git, "-C", str(src), "rev-parse", "HEAD"]).strip()


def _release(source: Source, src: Path, git: list[str], run: Run) -> str:
    """Upstream PKGBUILDs often pin an older `pkgver` than the newest tag: it is set to the
    newest `v<version>` tag, and the cache keyed by that tag and the PKGBUILD as built."""
    tags = run([*git, "-C", str(src), "tag", "--list", "v[0-9]*", "--sort=-v:refname"]).split()
    if not tags:
        raise BuildError(f"{source.name}: no release tag (v<version>) in {source.location}")
    pkgbuild = src / source.subdir / "PKGBUILD"
    text = re.sub(r"^pkgver=.*$", f"pkgver={tags[0][1:]}", pkgbuild.read_text(), flags=re.M)
    pkgbuild.write_text(text)
    return f"{tags[0]}-{digest(text.encode())[:12]}"


def build(source: Source, root: Path, cache: Path, pacman_conf: Path, run: Run = run,
          user: str = "", _seen: frozenset[str] = frozenset()) -> dict[str, Any]:  # fmt: skip
    """Builds (or takes from the cache) one component and stages it in `root`, with the AUR
    components it depends on."""
    user = user or build_user()
    if source.name in _seen:
        raise BuildError(f"{source.name}: a dependency cycle through {', '.join(sorted(_seen))}")
    src = cache / "src" / source.name
    commit = _checkout(source, src, run)
    pkgdest = cache / "pkgs" / source.name / commit
    log = root / LOGS / f"{source.name}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.touch()
    # arch-nspawn names its slice after $SUDO_USER or $USER; with neither set (a root shell
    # from a service or a container) the name is empty and systemd refuses the scope
    tools = {**os.environ, "USER": os.environ.get("USER") or "root"}
    chroot = cache / "chroot"
    if (chroot / "root").exists():  # clean and current: the same snapshot as the stick
        run(["arch-nspawn", "-C", str(pacman_conf), str(chroot / "root"),
             "pacman", "-Syu", "--noconfirm"], env=tools, log=log)  # fmt: skip
    else:
        chroot.mkdir(parents=True, exist_ok=True)
        run(["mkarchroot", "-C", str(pacman_conf), str(chroot / "root"), "base-devel"],
            env=tools, log=log)  # fmt: skip
    # needed at run time too, so resolved on a cache hit as well
    info = src / source.subdir / ".SRCINFO"
    wanted = dependencies(info.read_text()) if info.is_file() else []
    requires, extra = [], []
    for dep in wanted:
        if _in_repositories(dep, chroot, pacman_conf, run):
            continue
        name = aur_provider(dep, lambda url: json.loads(run(["curl", "-fsSL", "--", url])))
        if name is None:
            raise BuildError(f"{source.name}: needs {dep}, which neither the repositories "
                             "nor the AUR have")  # fmt: skip
        built = build(parse(name), root, cache, pacman_conf, run, user, _seen | {source.name})
        requires.append(name)
        extra += [str(root / BUILT / p) for p in built["packages"]]
    if not list(pkgdest.glob("*.pkg.tar.*")):
        pkgdest.mkdir(parents=True, exist_ok=True)
        ensure_account(user, run)
        run(["chown", "-R", f"{user}:", str(src), str(pkgdest)])
        env = {**tools, "PKGDEST": str(pkgdest), "LOGDEST": str(pkgdest)}
        installs = [arg for package in extra for arg in ("-I", package)]
        run(["makechrootpkg", "-c", "-r", str(chroot), "-U", user, *installs, "--",
             "--noconfirm"], env=env, cwd=src / source.subdir, log=log)  # fmt: skip
    packages = sorted(p for p in pkgdest.glob("*.pkg.tar.*") if not p.name.endswith(".sig"))
    if not packages:
        raise BuildError(f"{source.name}: the build produced no package; log: {log}")
    staged = root / BUILT
    staged.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"kind": source.kind, "source": source.location, "commit": commit,
                              "packages": {}, "requires": requires}  # fmt: skip
    for package in packages:
        shutil.copy2(package, staged / package.name)
        record["packages"][package.name] = digest(package.read_bytes())
    file = root / RECORD
    built = json.loads(file.read_text()) if file.exists() else {}
    built[source.name] = record
    file.write_text(json.dumps(built, indent=2, sort_keys=True) + "\n")
    return record


def dkms_failures(status: str, kernels: Iterable[str]) -> list[str]:
    """`dkms status` output: the modules not installed for every kernel on the stick."""
    wanted = set(kernels)
    installed: dict[str, set[str]] = {}
    for line in status.splitlines():
        head, _, state = line.rpartition(": ")
        if not head:
            continue
        parts = [p.strip() for p in head.split(",")]
        ok = installed.setdefault(parts[0], set())
        if len(parts) >= 2 and state.strip().startswith("installed"):
            ok.add(parts[1])
    return sorted(m for m, ok in installed.items() if not wanted <= ok)


def kernels(root: Path) -> list[str]:
    """The kernels installed in `root`: module directories that belong to a package."""
    base = root / "usr/lib/modules"
    return (
        sorted(d.name for d in base.iterdir() if (d / "pkgbase").exists()) if base.exists() else []
    )
