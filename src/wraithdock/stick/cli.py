"""`wraithdock-stick`: create an encrypted node stick from a profile (PRD-02 IMG-23).

    wraithdock-stick profile new --hostname wd-forge --user dev -o forge.wdstick.toml
    wraithdock-stick create --profile forge.wdstick.toml --image-file forge.img --size 16G --dry-run
    wraithdock-stick create --profile forge.wdstick.toml --device /dev/sdX

Secrets are prompted on the TTY or read from inherited file descriptors (`--passphrase-fd 3`,
`--password-fd dev=4`), never from arguments (IMG-14).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from wraithdock import __version__
from wraithdock.stick import build, devices, model, secrets, workloads

ADJECTIVES = "amber brisk calm deft eager feral gentle hidden ivory jolly keen lucid misty"
NOUNS = "anvil badger comet delta ember forge grove harbor island kettle lantern meadow"


def size(text: str) -> int:
    m = re.fullmatch(r"(\d+)\s*([MGT])(?:i?B)?", text.strip(), re.I)
    if not m:
        raise argparse.ArgumentTypeError(f"size like 16G, not {text!r}")
    return int(m[1]) * {"M": 2**20, "G": 2**30, "T": 2**40}[m[2].upper()]


def suggest_hostname() -> str:
    pick = random.SystemRandom().choice  # IMG-28 default suggestion
    return f"wd-{pick(ADJECTIVES.split())}-{pick(NOUNS.split())}"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wraithdock-stick", description=__doc__.split("\n")[0])
    p.add_argument("--version", action="version", version=f"wraithdock-stick {__version__}")
    sub = p.add_subparsers(dest="command")
    w = sub.add_parser("wizard", help="the GTK wizard (also what no command opens)")
    w.add_argument("--profile", type=Path)
    w.add_argument("--screenshot-demo", metavar="PAGE:FILE.png")
    w.add_argument("--node", help="change this bound node instead (IMG-45)")
    w.add_argument("--stick", help="change the WraithDock stick in this drive instead (IMG-47)")
    sub.add_parser("workloads", help="list the workload catalog")
    d = sub.add_parser("devices", help="list target sticks and why any are refused")
    d.add_argument("--allow-fixed", action="store_true")
    pr = sub.add_parser("profile", help="write a new profile")
    pr.add_argument("action", choices=["new"])
    pr.add_argument("--hostname", default="")
    pr.add_argument("--user", default="dev")
    pr.add_argument("--workload", action="append", default=[])
    pr.add_argument("--preset", choices=sorted(model.PRESETS), default="balanced")
    pr.add_argument("--recovery-key", action="store_true", help="a printable second LUKS key")
    pr.add_argument(
        "--docker-rootless",
        action="store_true",
        help="Docker per user instead of the root-equivalent docker group (PROF-07)",
    )
    pr.add_argument(
        "--no-remote-unlock", dest="remote_unlock", action="store_false",
        help="no SSH unlock from the initramfs (on by default: bound managers may unlock)",
    )  # fmt: skip
    pr.add_argument("-o", "--output", type=Path, required=True)
    c = sub.add_parser("create", help="create a stick or an image file")
    c.add_argument("--profile", type=Path, required=True)
    target = c.add_mutually_exclusive_group(required=True)
    target.add_argument("--device")
    target.add_argument("--image-file", type=Path)
    c.add_argument("--size", type=size, default=size("16G"), help="image file size (16G)")
    c.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    c.add_argument("--allow-fixed", action="store_true")
    c.add_argument("--yes", action="store_true", help="skip the wipe confirmation")
    c.add_argument(
        "--secrets-fd",
        type=int,
        help="every secret on one descriptor (0 for stdin), as the wizard sends them",
    )
    c.add_argument("--passphrase-fd", type=int)
    c.add_argument("--password-fd", action="append", default=[], metavar="USER=FD")
    c.add_argument("--wifi-fd", action="append", default=[], metavar="SSID=FD")
    c.add_argument("--generate-passphrase", action="store_true", help="diceware, shown once")
    c.add_argument("--serial-console", action="store_true", help="kernel console on ttyS0")
    c.add_argument(
        "--prebind",
        type=Path,
        help="a client's request (wraithdock prebind-request); the reply lands beside it",
    )
    c.add_argument("--skip-size-check", action="store_true", help="dry runs without pacman")
    a = sub.add_parser("install-asset", help=argparse.SUPPRESS)
    for name in ("repo", "pattern", "name", "root"):
        a.add_argument(name)
    a.add_argument("source", nargs="?", default="")
    a.add_argument("--project", default="")
    a.add_argument("--entry", default="")
    bs = sub.add_parser("build-source", help=argparse.SUPPRESS)
    bs.add_argument("spec")
    bs.add_argument("root", type=Path)
    bs.add_argument("pacman_conf", type=Path)
    sc = sub.add_parser("scan", help="secret scan of packages or an ESP (IMG-22)")
    sc.add_argument("paths", type=Path, nargs="+")
    lo = sub.add_parser("localhost-only", help=argparse.SUPPRESS)
    lo.add_argument("root", type=Path)
    cd = sub.add_parser("check-dkms", help=argparse.SUPPRESS)
    cd.add_argument("root", type=Path)
    s = sub.add_parser("install-self", help=argparse.SUPPRESS)
    s.add_argument("root", type=Path)
    bt = sub.add_parser("boot-theme", help=argparse.SUPPRESS)
    bt.add_argument("root", type=Path)
    bt.add_argument("--hostname", required=True)
    bt.add_argument("--kernel", required=True)
    bt.add_argument("--options", required=True)
    bt.add_argument("--hibernate", action="store_true")
    pcb = sub.add_parser("boot-screens", help="the stick's boot menu and prompt on this PC")
    pcb.add_argument("--esp", type=Path, default=Path("/boot"), help="the EFI system partition")
    pcb.add_argument("--remove", action="store_true", help="take them back")
    bb = sub.add_parser("build-sources", help="build source components for a node (#208)")
    bb.add_argument("--stage", type=Path, required=True)
    bb.add_argument("--repositories", default="")
    bb.add_argument("specs", nargs="+")
    rp = sub.add_parser("read-profile", help="print an existing stick's profile (IMG-47)")
    rp.add_argument("--device", required=True)
    ch = sub.add_parser("change", help="apply the wizard's change to an existing stick (IMG-47)")
    ch.add_argument("--device", required=True)
    m = sub.add_parser("manifest", help=argparse.SUPPRESS)
    m.add_argument("root", type=Path)
    m.add_argument("--workloads", default="")
    return p


def build_sources(args: argparse.Namespace) -> int:  # pragma: no cover - root, clean chroot
    """#208: what a node change needs from source, built here in a clean chroot as for a stick;
    the stage is handed back to the user who asked, who sends the packages."""
    from wraithdock.stick import sources

    if os.geteuid() != 0:
        print("building in a clean chroot needs root: run it through pkexec", file=sys.stderr)
        return 4
    stage: Path = args.stage
    conf = stage / "pacman.conf"
    repositories = tuple(r for r in args.repositories.split(",") if r)
    conf.write_text(build.pacman_conf("", repositories))
    code = 0
    try:
        for spec in args.specs:
            print(f"==> build {spec} from source", flush=True)
            record = sources.build(sources.parse(spec), stage, sources.CACHE, conf)
            print(f"{spec}: {record['commit']} {', '.join(record['packages'])}", flush=True)
    except (sources.BuildError, ValueError, subprocess.CalledProcessError) as e:
        print(f"failed: {e}", flush=True)
        code = 1
    finally:
        if user := secrets.invoker():
            subprocess.run(["chown", "-R", f"{user}:", str(stage)], check=False)
    return code


def existing(args: argparse.Namespace) -> int:  # pragma: no cover - root and a stick
    """IMG-47: stdin carries the secrets (read-profile) or the wizard's change request."""
    from wraithdock.stick import change, devices

    if os.geteuid() != 0:
        print("an existing stick is opened as root: run it through pkexec or sudo", file=sys.stderr)
        return 4
    found = devices.find(args.device)
    if not found.stick or found.refusals:
        why = "; ".join(found.refusals) or "no WraithDock stick on it"
        print(f"refusing {args.device}: {why}", file=sys.stderr)
        return 2
    data = sys.stdin.buffer.read()
    try:
        if args.command == "change":
            return change.change(args.device, data, lambda line: print(line, flush=True))
        held = secrets.from_stream_bytes(data)
        try:
            if held.passphrase is None or not change.unlocks(args.device, held.passphrase):
                print("the passphrase does not open this stick", file=sys.stderr)
                return 5
            print(change.show(args.device, held.passphrase, lambda _: None), end="")
            return 0
        finally:
            held.wipe()
    finally:
        data = b"\0" * len(data)


def gather(
    config: model.StickConfig,
    args: argparse.Namespace,
    prompt: Callable[..., secrets.Secret] = secrets.prompt,
) -> secrets.Secrets:
    s = secrets.from_stream(args.secrets_fd) if args.secrets_fd is not None else secrets.Secrets()
    if s.passphrase is None and args.generate_passphrase:
        s.passphrase = secrets.diceware()
        print(f"FDE passphrase (write it down, shown once): {s.passphrase.reveal().decode()}")
    elif s.passphrase is None and args.passphrase_fd is not None:
        s.passphrase = secrets.from_fd(args.passphrase_fd)
    elif s.passphrase is None and not args.dry_run:
        s.passphrase = prompt(f"FDE passphrase for {config.hostname}")
    if s.passphrase is not None and not len(s.passphrase):
        raise SystemExit("passphrase rejected: it is empty")
    if s.passphrase is not None and not (verdict := secrets.strength(s.passphrase))[0]:
        print(f"weak passphrase ({verdict[1]}); creating it as asked (IMG-25)", file=sys.stderr)
    for item in args.password_fd:
        user, _, fd = item.partition("=")
        s.passwords[user] = secrets.from_fd(int(fd))
    for item in args.wifi_fd:
        ssid, _, fd = item.rpartition("=")
        s.wifi[ssid] = secrets.from_fd(int(fd))
    for ssid in config.wifi:
        if ssid not in s.wifi and not args.dry_run:
            s.wifi[ssid] = prompt(f"Wi-Fi key for {ssid}", check=False)
    wanted = [u.name for u in config.users if not u.passwordless]
    wanted += ["root"] if config.root == "password" else []
    for user in wanted:
        if user not in s.passwords and not args.dry_run:
            s.passwords[user] = prompt(f"password for {user}", check=False)
    return s


def create(args: argparse.Namespace) -> int:
    config = model.load(args.profile)
    if problems := model.validate(config):
        for problem in problems:
            print(f"{args.profile}: {problem.field}: {problem.message}", file=sys.stderr)
        return 2
    selection = workloads.resolve(config, workloads.catalog())
    if pending := workloads.unaccepted(config, workloads.catalog()):  # PROF-21
        for name, terms in pending.items():
            print(f"{name}: not accepted: {terms}", file=sys.stderr)
        print("accept them in the wizard or list them in accepted_licences", file=sys.stderr)
        return 2
    if not args.skip_size_check:
        query: workloads.Pacman = workloads.pacman
        if selection.repositories and os.geteuid() == 0:  # e.g. multilib, which the host may lack
            query = workloads.sync_view(build.pacman_conf(config.archive_date,
                                                          selection.repositories))  # fmt: skip
        if unknown := workloads.missing([*selection.packages], query):
            print(f"unknown packages: {', '.join(unknown)}", file=sys.stderr)
            return 2
        needed = workloads.required_bytes(workloads.installed_mib(selection.packages, query))
    else:
        needed = 0
    if args.device:
        device = devices.find(args.device, args.allow_fixed)
        if device.refusals:
            print(f"refusing {device.path}: {'; '.join(device.refusals)}", file=sys.stderr)
            return 3
        target = build.Target(device.path, device.size, image=False, serial=device.serial)
    else:
        target = build.Target(str(args.image_file), args.size, image=True)
    if target.size < needed:
        print(
            f"too small: {target.size / 2**30:.1f} GiB, need {needed / 2**30:.1f} GiB "
            "(estimate + 20 %)",
            file=sys.stderr,
        )
        return 3
    for name, terms in selection.licences.items():
        print(f"licence accepted for {name}: {terms}")
    reply = ""
    feed_extra: dict[str, Callable[[], bytes]] = {}
    if args.prebind:
        request = args.prebind.read_bytes()
        reply = str(args.prebind.with_suffix(".reply.json"))
        if Path(reply).exists() or Path(reply).is_symlink():  # the reply is never overwritten
            print(f"{reply} exists: import or remove it first", file=sys.stderr)
            return 2
        feed_extra["prebind"] = lambda: request
    steps = build.plan(config, selection, target, build.Ids(), args.serial_console, reply)
    missing = build.missing_tools(build.host_commands(steps))
    if args.dry_run:
        print(f"plan for {config.hostname} on {target.path} ({len(steps)} steps, nothing runs):")
        print("\n".join(build.describe(steps)))
        if missing:
            print("this builder lacks: " + ", ".join(missing))
        return 0
    if missing:  # before anything is written: a source build late in the plan needs them too
        print("install first, nothing was written: " + ", ".join(missing), file=sys.stderr)
        if packages := build.missing_packages(build.host_commands(steps)):
            print("  sudo " + " ".join(build.install_argv(packages)), file=sys.stderr)
        return 3
    if os.geteuid() != 0:
        print("creating a stick needs root (partitioning, LUKS, pacstrap)", file=sys.stderr)
        return 4
    if args.device and not args.yes:
        answer = input(f"WIPE {device.label}? type the serial to confirm: ")
        if answer.strip() != device.serial:
            print("not confirmed, nothing written")
            return 1
    secret = gather(config, args)
    try:
        if args.device:
            devices.recheck(device, args.allow_fixed)
        else:
            with args.image_file.open("wb") as f:
                f.truncate(args.size)
        feeds = build.feeds(config, secret) | feed_extra
        print(f"plan: {len(steps)} steps", flush=True)  # the wizard's progress bar counts on it
        build.run(steps, feeds, lambda line: print(line, flush=True))
    finally:
        secret.wipe()
    if args.device:
        os.sync()
        subprocess.run(["eject", args.device], check=False)  # best effort (checklist 2.15)
    print(f"created {config.hostname} on {target.path}")
    return 0


LAUNCHER = """#!/usr/bin/python3
import sys
sys.path.insert(0, "/usr/lib/wraithdock")
from wraithdock.{module}.cli import {entrypoint}
sys.exit({entrypoint}())
"""


def install_self(root: Path) -> None:
    """Copies this pure-Python package onto the stick with its launchers (no pip on the stick)."""
    import shutil

    import wraithdock

    lib = root / "usr/lib/wraithdock"
    shutil.rmtree(lib, ignore_errors=True)
    shutil.copytree(
        Path(wraithdock.__file__).parent,
        lib / "wraithdock",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (lib / "VERSION").write_text(__version__ + "\n")
    for name, module, entrypoint in (
        ("wraithdock-node", "node", "main"),
        ("wraithdock", "client", "main"),
        ("wraithdock-desktop", "node", "desktop"),
        ("wraithdock-mirror", "node", "mirror"),
    ):
        exe = root / "usr/bin" / name
        exe.write_text(LAUNCHER.format(module=module, entrypoint=entrypoint))
        exe.chmod(0o755)


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command in (None, "wizard"):
        from wraithdock.stick import wizard

        extra = [] if args.command is None else [
            *(["--profile", str(args.profile)] if args.profile else []),
            *(["--screenshot-demo", args.screenshot_demo] if args.screenshot_demo else []),
            *(["--node", args.node] if args.node else []),
            *(["--stick", args.stick] if args.stick else []),
        ]  # fmt: skip
        return wizard.main(extra)
    if args.command == "workloads":
        for w in workloads.catalog().values():
            print(f"{w.id:12} {w.name:22} {len(w.packages):3} packages  {w.description}")
    elif args.command == "devices":
        for device in devices.parse(devices.lsblk(), args.allow_fixed):
            print(
                device.label
                + ("" if not device.refusals else f"  REFUSED: {'; '.join(device.refusals)}")
            )
    elif args.command == "profile":
        config = model.StickConfig(
            hostname=args.hostname or suggest_hostname(),
            users=(model.User(args.user),),
            workloads=tuple(dict.fromkeys(["core", "repositories", "remote-gui", *args.workload])),
            recovery_key=args.recovery_key,
            remote_unlock=args.remote_unlock,
            docker_rootless=args.docker_rootless,
        )
        config = model.with_preset(config, args.preset)
        if problems := model.validate(config):
            raise SystemExit("; ".join(f"{p.field}: {p.message}" for p in problems))
        model.save(config, args.output)
        print(f"wrote {args.output}")
    elif args.command == "create":
        return create(args)
    elif args.command == "install-asset":
        from wraithdock.stick import assets

        print(
            json.dumps(
                assets.install(
                    args.repo,
                    args.pattern,
                    args.name,
                    Path(args.root),
                    args.source,
                    project=args.project,
                    entry=args.entry,
                )
            )
        )
    elif args.command == "build-source":
        from wraithdock.stick import sources

        record = sources.build(sources.parse(args.spec), args.root, sources.CACHE, args.pacman_conf)
        print(f"{args.spec}: {record['commit']} {', '.join(record['packages'])}")
    elif args.command == "check-dkms":
        from wraithdock.stick import sources

        probe = "command -v dkms >/dev/null && dkms status"
        status = subprocess.run(
            [*build.CHROOT[:-1], str(args.root), "sh", "-c", probe],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        if failed := sources.dkms_failures(status, sources.kernels(args.root)):
            raise SystemExit(f"DKMS modules not built for every kernel: {', '.join(failed)}")
    elif args.command == "scan":
        from wraithdock.stick import scan

        findings = scan.scan(args.paths)
        for f in findings:
            print(f"{f.rule}: {f.path}")
        return 1 if findings else 0
    elif args.command == "localhost-only":
        from wraithdock.stick import servers

        for name in servers.localhost_only(args.root):
            print(f"{name}: {servers.NOTE}")
    elif args.command == "boot-theme":
        from wraithdock.stick import bootart

        entries = build.boot_entries(args.hostname, args.kernel)
        offset = bootart.swap_offset(args.root) if args.hibernate else None
        options = bootart.resume_options(args.options, offset)
        bootart.install(args.root, args.hostname, entries, options)
    elif args.command == "boot-screens":  # IMG-51
        from wraithdock.stick import bootart

        if os.geteuid() != 0:
            print("boot-screens changes the boot loader: run it with sudo", file=sys.stderr)
            return 1
        try:
            (bootart.remove_pc if args.remove else bootart.install_pc)(args.esp)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
            print(f"boot-screens: {error}", file=sys.stderr)
            return 1
        print("boot screens removed" if args.remove else "boot screens installed")
    elif args.command == "install-self":
        install_self(args.root)
    elif args.command == "build-sources":
        return build_sources(args)
    elif args.command in ("read-profile", "change"):
        return existing(args)
    elif args.command == "manifest":
        path = args.root / "var/lib/wraithdock/manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        selected = tuple(w for w in args.workloads.split(",") if w)
        path.write_text(json.dumps(build.manifest(args.root, None, selected), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
