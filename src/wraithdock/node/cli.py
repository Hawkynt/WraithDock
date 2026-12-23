"""`wraithdock-node`: the node side (PRD-03, PRD-04).

Operator commands: init, status, publish, pair, revoke, bindings. The rest are entry points for
upstream components and are not meant to be typed: `pam-verify` (PAM), `enroll` and `renew`
(sshd forced commands), `sign-helper` (systemd socket activation), `rpc` (over SSH, JSON).
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import signal
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from importlib.resources import files
from pathlib import Path

from wraithdock import __version__
from wraithdock.common.records import RecordError, parse
from wraithdock.node import discovery, hardware, sessions, state, trust, unlock, updates

SOCKET = "/run/wraithdock-sign.sock"
RUNTIME = Path("/run/wraithdock")
LIMIT = 8 * 1024


def _out(data: object) -> int:
    print(json.dumps(data, separators=(",", ":")))
    return 0


def _ask_helper(request: dict[str, object]) -> dict[str, object]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(SOCKET)
        s.sendall(json.dumps(request).encode())
        s.shutdown(socket.SHUT_WR)
        data = b"".join(iter(lambda: s.recv(65536), b""))
    reply = parse(data)
    if "error" in reply:
        raise SystemExit(f"refused: {reply['error']}")
    return reply


def _peer(sock: socket.socket) -> str:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return pwd.getpwuid(struct.unpack("3i", creds)[1]).pw_name


def _dev_user(st: state.State) -> str:
    return str(st.node().get("user", "dev"))


def _port() -> int:
    out = subprocess.run(["sshd", "-T"], capture_output=True, text=True, check=False).stdout
    ports = [int(line.split()[1]) for line in out.splitlines() if line.startswith("port ")]
    return ports[0] if ports else 22


def host_fingerprint(root: Path = Path("/")) -> str:
    key = root / "etc/ssh/ssh_host_ed25519_key.pub"
    out = subprocess.run(
        ["ssh-keygen", "-l", "-E", "sha256", "-f", str(key)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    return out[1] if len(out) > 1 else "unknown"


def status_text(st: state.State, for_agetty: bool = False) -> str:
    """The console screen (NODE-15), also written to /etc/issue.d for the login prompt. There the
    addresses are agetty's own `\\4`/`\\6` escapes, so a later DHCP lease shows up live."""
    node = st.node()
    addresses = subprocess.run(
        ["ip", "-brief", "address"], capture_output=True, text=True, check=False
    ).stdout
    ips = [
        a.split("/")[0]
        for line in addresses.splitlines()
        if not line.startswith("lo ")
        for a in line.split()[2:]
        if not a.startswith("fe80")
    ]
    warning = st.boot_identity(state.root_disk_serial()) if st.root == Path("/") else ""
    return (
        f"WraithDock node {node['hostname']}  ({node['id']})\n"
        f"  addresses   {'\\4  \\6' if for_agetty else ' '.join(ips) or 'none yet'}\n"
        f"  host key    {host_fingerprint(st.root)}\n"
        f"  bindings    {len(trust.bindings(st))}\n"
        f"  pairing     {'OPEN' if trust.window_open(RUNTIME) else 'closed'}"
        "  (open with: sudo wraithdock-node pair)\n"
        + (f"  WARNING     {warning}\n" if warning else "")
        + "".join(f"  missing     {m}\n" for m in hardware.missing(st.root))  # PROF-20
    )


def publish(st: state.State, details: bool = True, advertise: bool = True) -> None:
    node = st.node()
    record = discovery.txt(
        node, trust.window_open(RUNTIME), details, discovery.facts() if details else {}
    )
    xml = discovery.service_xml(str(node["hostname"]), _port(), record) if advertise else None
    discovery.publish(st.root, xml)
    issue = st.root / "etc/issue.d/50-wraithdock.issue"
    issue.parent.mkdir(parents=True, exist_ok=True)
    state.write(issue, status_text(st, for_agetty=True), 0o644)


# -- init (NODE-02; run by the stick builder in the new root, or by hand on an existing host) ----


def init(root: Path, user: str, hostname: str) -> None:
    st = state.State(root)
    node = st.ensure_identity(hostname or (root / "etc/hostname").read_text().strip())
    state.write(st.path("node.json"), json.dumps(node | {"user": user}) + "\n")
    state.write(root / trust.SSHD_BASE, trust.sshd_base(st), 0o644)
    pub = st.path("ca", "user_ca.pub")
    pub.chmod(0o644)
    for account in (trust.ENROLL_USER, trust.RENEW_USER):
        subprocess.run(
            [
                "useradd",
                "--root",
                str(root),
                "--system",
                "--no-create-home",
                "--shell",
                "/bin/sh",
                account,
            ],
            check=False,
            capture_output=True,
        )
    subprocess.run(
        ["usermod", "--root", str(root), "--expiredate", "1", trust.ENROLL_USER],
        check=False,
        capture_output=True,
    )
    pam = root / "etc/pam.d/sshd"
    for old in trust.OLD_PAM_LINES:
        if pam.exists() and old in pam.read_text():
            pam.write_text(pam.read_text().replace(old, trust.PAM_LINES))
    if pam.exists() and "wraithdock-node pam-verify" not in pam.read_text():
        lines = pam.read_text().splitlines(keepends=True)
        at = 1 if lines and lines[0].startswith("#%PAM") else 0
        pam.write_text("".join(lines[:at]) + trust.PAM_LINES + "".join(lines[at:]))
    units = files("wraithdock.node") / "units"
    for unit in units.iterdir():
        scope = "user" if unit.name.startswith(USER_UNITS) else "system"
        dest = root / f"etc/systemd/{scope}" / unit.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        state.write(dest, unit.read_text(), 0o644)
    subprocess.run(
        [
            "systemctl",
            f"--root={root}",
            "enable",
            "wraithdock-node.service",
            "wraithdock-sign.socket",
            "sshd.service",
            "avahi-daemon.service",
        ],
        check=False,
        capture_output=True,
    )
    subprocess.run(
        ["systemctl", f"--root={root}", "--global", "enable", "wraithdock-first-boot.service"],
        check=False,
        capture_output=True,
    )
    linger = root / "var/lib/systemd/linger"
    linger.mkdir(parents=True, exist_ok=True)
    (linger / user).touch()
    start_now(root)


LIVE_UNITS = ("wraithdock-sign.socket", "wraithdock-node.service")


def start_now(root: Path, run: Callable[..., object] = subprocess.run) -> None:
    """On the running system (root /) the enabled units start now: a stick's start at its first
    boot, but init on a live node would otherwise leave the enrollment helper's socket absent
    until a reboot, and every enrollment failing with it. sshd re-reads the config on reload."""
    if root.resolve() != Path("/"):
        return
    run(["systemctl", "daemon-reload"], check=False, capture_output=True)
    run(["systemctl", "start", *LIVE_UNITS], check=False, capture_output=True)
    run(["systemctl", "try-reload-or-restart", "sshd.service"], check=False, capture_output=True)


# -- commands ------------------------------------------------------------------------------------


USER_UNITS = ("wraithdock-display", "wraithdock-tmux", "wraithdock-first-boot")


def _ssid_hex(text: str) -> bytes:
    """A network name as hex: any byte of it, never an option or a path on the command line."""
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}){1,32}", text):
        raise argparse.ArgumentTypeError(f"not a network name in hex: {text[:80]!r}")
    return bytes.fromhex(text)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wraithdock-node", description=__doc__.split("\n")[0])
    p.add_argument("--version", action="version", version=f"wraithdock-node {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    i = sub.add_parser("init", help="make this Arch host a node (idempotent)")
    i.add_argument("--user", default=os.environ.get("SUDO_USER", "dev"))
    i.add_argument("--hostname", default="")
    i.add_argument("--root", type=Path, default=Path("/"))
    sub.add_parser("status", help="the console status screen")
    pub = sub.add_parser("publish", help="refresh the DNS-SD record and the console screen")
    pub.add_argument("--no-details", action="store_true")
    pub.add_argument("--no-advertise", action="store_true")
    pr = sub.add_parser("pair", help="open the pairing window (local action only)")
    pr.add_argument("--minutes", type=int, default=5)
    rv = sub.add_parser("revoke", help="revoke one binding")
    rv.add_argument("client_id")
    sub.add_parser("bindings", help="list bindings")
    sub.add_parser("generation", help="boot ID and display instances")
    for hidden in ("pam-verify", "enroll", "sign-helper"):
        sub.add_parser(hidden, help=argparse.SUPPRESS)
    rn = sub.add_parser("renew", help=argparse.SUPPRESS)
    rn.add_argument("client_id")
    pb = sub.add_parser("prebind", help=argparse.SUPPRESS)  # the stick build's TRUST-20 step
    pb.add_argument("--root", type=Path, required=True)
    pb.add_argument("--user", required=True)
    pb.add_argument("--reply", type=Path, required=True)
    cf = sub.add_parser("config", help="the stick wizard's profile of this node (IMG-45)")
    cf.add_argument("action", choices=["show", "apply"])
    dp = sub.add_parser("disk-passphrase", help=argparse.SUPPRESS)  # a change's IMG-46 step
    dp.add_argument("device")
    us = sub.add_parser("unlock-setup", help=argparse.SUPPRESS)  # the stick build's IMG-32 step
    us.add_argument("--root", type=Path, required=True)
    uw = sub.add_parser("unlock-wifi", help=argparse.SUPPRESS)  # IMG-50, before each rebuild
    uw.add_argument("--root", type=Path, default=Path("/"))
    uw.add_argument("--allow-hex", nargs="*", type=_ssid_hex, metavar="SSID_HEX")
    up = sub.add_parser("update", help="agents, the system, or both (PRD-08)")
    what = up.add_mutually_exclusive_group()
    what.add_argument("--agents", dest="what", action="store_const", const="agents")
    what.add_argument("--system", dest="what", action="store_const", const="system")
    what.add_argument("--all", dest="what", action="store_const", const="all")
    up.add_argument("--unattended", action="store_true", help=argparse.SUPPRESS)  # PROF-28 timer
    sub.add_parser("first-boot", help=argparse.SUPPRESS)
    ident = sub.add_parser("identity", help="after a 'moved or cloned' warning (IMG-21)")
    ident.add_argument("action", choices=["confirm-move", "reinitialize"])
    wl = sub.add_parser("workloads", help="add or remove workloads on this node (PROF-15)")
    wl.add_argument("action", choices=["add", "remove", "list"])
    wl.add_argument("names", nargs="*")
    mo = sub.add_parser("models", help="local models for opencode (PROF-29)")
    mo.add_argument("action", choices=["list", "use", "tune", "stop", "status"])
    mo.add_argument("model", nargs="?", default="")
    mo.add_argument("--context", default="256k", help="256k, 512k or 1m")
    dk = sub.add_parser("desktop", help="status panel and hardware widgets (tileWin session)")
    dk.add_argument("--once", action="store_true", help="draw once and end")
    dk.add_argument("--follow", action="store_true", help="the status once a second, for a client")
    gu = sub.add_parser("gpu-usage", help=argparse.SUPPRESS)  # a taskbar widget's command
    gu.add_argument("card")
    gu.add_argument("what", choices=["vram"])
    rpc = sub.add_parser("rpc", help="one JSON request on stdin, one reply on stdout")
    rpc.add_argument("op", nargs="?", default="")
    return p


def models_command(
    action: str, model_id: str, ctx: str
) -> int:  # pragma: no cover - drives the engine; models.py's parts are tested
    """PROF-29: pick, fetch, serve and tune a local model for opencode, as the user."""
    from wraithdock.node import models

    home = Path.home()
    try:
        if action == "list":
            hw = models.detect()
            gpu = f"{hw.gpu.name} {hw.gpu.vram_mib // 1024} GB" if hw.gpu else "none"
            print(f"{hw.cores} cores, {hw.ram_gb:.0f} GB RAM, GPU: {gpu}")
            print("\n".join(models.listing(hw, models.context(ctx))))
            return 0
        if action == "use":
            return models.use(home, model_id, ctx)
        if action == "stop":
            return subprocess.run(
                ["systemctl", "--user", "disable", "--now", models.UNIT], check=False
            ).returncode
        st = models.state(home)
        if action == "status":
            print(f"model {st.get('model', '-')} at {st.get('context', '-')}; "
                  f"tuned: {', '.join(st.get('tuned', {})) or '-'}")  # fmt: skip
            return 0
        m, hw = models.find(model_id or str(st.get("model", ""))), models.detect()
        root = home / models.STATE
        server = models.install_runtime(models.runtime_for(m, hw.vendor), root)
        models.download_model(m, root)
        blocks = models.gguf_block_count(m.path(root)) or 48
        best = models.tune(m, hw, blocks, models.llama_bench(server.parent / "llama-bench", m,
                                                               root, hw))  # fmt: skip
        models.save_state(home, {**st, "tuned": {**st.get("tuned", {}), m.id: best}})
        print(f"{m.id}: {best}; `wraithdock-node models use {m.id}` applies it")
        return 0
    except (ValueError, RuntimeError) as e:
        print(e, file=sys.stderr)
        return 2


def update(what: str, unattended: bool = False) -> int:
    """`wraithdock update <node>` runs this in an interactive `sudo` (PROF-10): the system half
    as root, the agents half as the user who ran sudo."""
    code = 0
    if what in ("agents", "all"):
        user = os.environ.get("SUDO_USER", "")
        if os.geteuid() == 0 and user:
            code = subprocess.run(
                ["runuser", "-u", user, "--", "wraithdock-node", "update", "--agents"], check=False
            ).returncode
        else:
            for tool, old, new in updates.agents(Path.home()):
                print(f"{tool:32} {old:>12} -> {new}")
    if what in ("system", "all") and code == 0:
        if os.geteuid() != 0:
            print(
                "the system update needs root: sudo wraithdock-node update --system",
                file=sys.stderr,
            )
            return 4
        code = updates.system(updates.ask, unattended=unattended)
    return code


def prebind(root: Path, user: str, request: bytes, reply_path: Path) -> None:
    """TRUST-20: binds the creating client while the stick is still being built. The new CA signs
    here and never leaves the encrypted root; the reply goes to a file the client user owns."""
    st = state.State(root)
    body = parse(request, LIMIT)
    answer = trust.enroll(st, body, user) | {
        "client_id": body["client_id"],
        "hostname": st.node()["hostname"],
    }
    # A new file only, never through a link: this runs as root on a path the user chose
    fd = os.open(reply_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as out:
        owner = reply_path.parent.stat()
        os.fchown(out.fileno(), owner.st_uid, owner.st_gid)
        out.write(json.dumps(answer))


def rpc(op: str, body: dict[str, object]) -> object:
    """NODE-08..12: the operations a bound client calls over its normal SSH login."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    match op:
        case "ping":
            return {"v": 1, "pong": True, "version": __version__}
        case "generation":
            return {"v": 1} | state.generation(runtime)
        case "inventory":
            return {"v": 1} | sessions.inventory() | {"generation": state.generation(runtime)}
        case "sessions":
            return {"v": 1} | sessions.sessions(runtime)
        case "apps":
            return {"v": 1, "apps": sessions.apps()}
        case "display":  # the seamless display, before a client's relay attaches to it
            sessions.ensure_display(sessions.DISPLAY)
            return {"v": 1, "display": sessions.DISPLAY}
        case "launch":
            argv = body.get("argv")
            wait = body.get("wait", 0)
            session, shown, code = sessions.launch_waiting(
                str(body.get("kind", "gui")),
                str(body.get("app_id", "")),
                list(argv) if isinstance(argv, list) else None,
                float(wait) if isinstance(wait, int | float) else 0.0,
            )
            return {"v": 1, "session": session, "window": shown, "returncode": code}
        case "stop":
            try:
                sessions.stop(str(body.get("session", "")))
            except subprocess.CalledProcessError as e:  # tmux or systemd said so on stderr
                raise LookupError("it is not running any more") from e
            return {"v": 1, "stopped": body.get("session")}
    raise ValueError(f"unknown operation {op!r}")


def mirror(argv: Sequence[str] | None = None) -> int:
    """`wraithdock-mirror`: the remote apps and terminals on the node's own screen too (NODE-20).
    A program name of its own, as `wraithdock-desktop`: every manager keeps a `wraithdock-node`
    running on the node, and tileWin skips an autostart entry whose program already runs."""
    from wraithdock.common import terminal
    from wraithdock.node import mirror as view

    p = argparse.ArgumentParser(prog="wraithdock-mirror", description=view.__doc__)
    p.add_argument("--version", action="version", version=f"wraithdock-mirror {__version__}")
    p.parse_args(argv)
    try:
        term = terminal.emulator(os.environ.get("WRAITHDOCK_TERMINAL", ""))
    except LookupError as error:
        print(f"wraithdock-mirror: {error}", file=sys.stderr)
        return 1
    return view.run(term)


def desktop(argv: Sequence[str] | None = None) -> int:
    """`wraithdock-desktop`: `wraithdock-node desktop` under a program name of its own. tileWin
    skips an autostart entry whose program already runs, and `wraithdock-node first-boot` runs
    while the first session starts (NODE-17)."""
    p = argparse.ArgumentParser(
        prog="wraithdock-desktop", description="The node's status panel and hardware widgets."
    )
    p.add_argument("--version", action="version", version=f"wraithdock-desktop {__version__}")
    p.add_argument("--once", action="store_true", help="draw once and end")
    p.add_argument("--follow", action="store_true", help="the status once a second, for a client")
    p.add_argument("--seed-power", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    if args.seed_power:
        from wraithdock.node import desktop as status

        status.seed_power(Path.home())
        return 0
    return main(["desktop", *(["--once"] if args.once else []),
                 *(["--follow"] if args.follow else [])])  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command in ("desktop", "gpu-usage"):  # the user's session, no node state
        from wraithdock.node import desktop

        if args.command == "gpu-usage":
            try:
                print(desktop.vram_percent(args.card))
            except (OSError, ValueError) as e:  # a card that reports no video memory
                print(f"{args.card}: {e}", file=sys.stderr)
                return 1
            return 0
        if args.follow:
            return desktop.follow(sys.stdout.buffer)
        return desktop.run(once=args.once)
    st = state.State()
    match args.command:
        case "init":
            init(args.root, args.user, args.hostname)
            if args.root == Path("/"):
                subprocess.run(["systemctl", "daemon-reload"], check=False)
                subprocess.run(["systemctl", "reload-or-restart", "sshd"], check=False)
                publish(st)
            print(f"node initialised for user {args.user}")
        case "status":
            try:
                print(status_text(st), end="")
            except PermissionError:  # the state is root's: show the screen root last published
                issue = st.root / "etc/issue.d/50-wraithdock.issue"
                text = issue.read_text() if issue.exists() else "no status published yet\n"
                print(text.replace("\\4  \\6", "(see: ip -brief address)"), end="")
        case "publish":
            publish(st, not args.no_details, not args.no_advertise)
        case "generation":
            return _out(state.generation(Path(f"/run/user/{os.getuid()}")))
        case "bindings":
            for b in trust.bindings(st).values():
                print(f"{b.client_id}  {b.principal}  {b.client_name}  serial {b.serial}")
        case "revoke":
            trust.revoke(st, args.client_id)
            print("revoked; existing SSH sessions keep running until ended (TRUST-18)")
        case "pair":
            return pair(st, args.minutes)
        case "pam-verify":
            ok = trust.pam_verify(st, RUNTIME, sys.stdin.buffer.read(256))
            return 0 if ok else 1
        case "enroll":
            request = parse(sys.stdin.buffer.read(LIMIT + 1), LIMIT)
            return _out(_ask_helper(request | {"op": "enroll"}))
        case "renew":
            wanted = os.environ.get("SSH_ORIGINAL_COMMAND", "")
            ask: dict[str, object] = {"client_id": args.client_id}
            if wanted == "remember-unlock":  # TRUST-23: the passphrase arrives on stdin
                phrase = sys.stdin.buffer.read(513).decode(errors="replace").rstrip("\n")
                ask |= {"op": "remember-unlock", "passphrase": phrase}
            else:
                ask["op"] = "revoke-self" if wanted == "revoke-self" else "renew"
            return _out(_ask_helper(ask))
        case "sign-helper":
            return sign_helper(st)
        case "update":
            return update(args.what or "all", args.unattended)
        case "first-boot":
            return updates.first_boot(Path.home())
        case "models":
            return models_command(args.action, args.model, args.context)
        case "identity":
            if os.geteuid() != 0:
                print(
                    "identity changes need root: sudo wraithdock-node identity …", file=sys.stderr
                )
                return 4
            serial = state.root_disk_serial()
            if args.action == "confirm-move":
                st.confirm_move(serial)
                print(f"move confirmed: this stick is now recorded as serial {serial}")
            else:
                user = str(st.node().get("user", "dev"))
                node = st.reinitialize(serial)
                init(Path("/"), user, str(node["hostname"]))
                subprocess.run(["systemctl", "reload-or-restart", "sshd"], check=False)
                print(f"new identity {node['id']}; every client must bind again")
            publish(st)
            return 0
        case "workloads":
            if args.action == "list":
                from wraithdock.stick import workloads

                for w in workloads.catalog().values():
                    print(f"{w.id:14} {w.description}")
                return 0
            if os.geteuid() != 0:
                print(
                    "changing workloads needs root: sudo wraithdock-node workloads …",
                    file=sys.stderr,
                )
                return 4
            return updates.workloads_change(args.action, args.names)
        case "prebind":
            prebind(args.root, args.user, sys.stdin.buffer.read(LIMIT + 1), args.reply)
        case "unlock-wifi":
            if args.allow_hex is not None:  # the networks ticked for boot unlock
                unlock.allow(args.root, args.allow_hex)
            print(f"{unlock.wifi(args.root)} Wi-Fi networks for the initramfs")
        case "unlock-setup":
            unlock.setup(args.root)
            if args.root == Path("/"):  # a running node turning it on: its managers' keys now
                trust.sync(state.State())
        case "config":
            from wraithdock.node import configure

            if args.action == "apply":
                return configure.main_apply()
            # as the development user, who may not read node.json: the system names both
            user, host = pwd.getpwuid(os.getuid()).pw_name, socket.gethostname().split(".")[0]
            print(configure.show(Path("/"), user, host), end="")
        case "disk-passphrase":
            from wraithdock.node import luks

            parts = luks.framed(sys.stdin.buffer.read(4096))
            if len(parts) != 2:
                print("expected the current and the new passphrase", file=sys.stderr)
                return 2
            try:
                luks.change(args.device, parts[0], parts[1])
            except PermissionError as e:
                print(e, file=sys.stderr)
                return 1
            finally:
                parts = [b"\0" * len(p) for p in parts]
            print("disk passphrase changed")
        case "rpc":
            body = parse(sys.stdin.buffer.read(LIMIT + 1), LIMIT) if not args.op else {}
            op = args.op or str(body.get("op", ""))
            try:
                return _out(rpc(op, body))
            except (ValueError, LookupError, RecordError) as e:
                _out({"v": 1, "error": str(e)})
                return 2
    return 0


def read_request(conn: socket.socket, limit: int, timeout: float = 10.0) -> bytes:
    """One request from a local peer: at most `limit` bytes, within `timeout` seconds overall.
    The socket is open to every local account, so neither size nor time is the peer's choice."""
    deadline, data = time.monotonic() + timeout, b""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise ValueError("request timed out")
        conn.settimeout(left)
        try:
            chunk = conn.recv(min(65536, limit + 1 - len(data)))
        except TimeoutError as e:
            raise ValueError("request timed out") from e
        if not chunk:
            return data
        data += chunk
        if len(data) > limit:
            raise ValueError("request too large")


def sign_helper(st: state.State) -> int:
    """One request on the accepted socket (stdin), answered on the same socket."""
    conn = socket.socket(fileno=sys.stdin.fileno())
    caller = _peer(conn)
    try:
        data = read_request(conn, LIMIT)
        if st.boot_identity(state.root_disk_serial()):
            raise PermissionError("identity warning: moved or cloned stick, re-initialize first")
        reply = trust.handle(st, caller, parse(data, LIMIT), _dev_user(st), _port())
    except (ValueError, LookupError, PermissionError, RecordError) as e:
        reply = {"v": 1, "error": str(e)}
    conn.sendall(json.dumps(reply).encode())
    publish(st)
    return 0


def pair_screen(hostname: str, minutes: int, fingerprint: str, code: str, uri: str) -> str:
    """What `pair` shows on the VT; also the node-console screenshot (DESK-18)."""
    return (
        f"\nPairing {hostname} for {minutes} min\n  host key  {fingerprint}\n"
        f"  code      {code[:4]}-{code[4:8]}-{code[8:]}\n\n" + trust.qr(uri)
    )


def pair(st: state.State, minutes: int) -> int:
    if os.geteuid() != 0:
        print("pairing needs root: sudo wraithdock-node pair", file=sys.stderr)
        return 4
    if warning := st.boot_identity(state.root_disk_serial()):
        print(f"pairing blocked: {warning}", file=sys.stderr)
        return 3
    w = trust.open_window(st, RUNTIME, minutes * 60)
    publish(st)
    node = st.node()
    host_key = Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text()
    uri = trust.pair_uri(str(node["id"]), str(node["hostname"]), _port(), host_key, w.token)

    def stop(*_: object) -> None:
        raise KeyboardInterrupt  # SIGTERM (a closed ssh session, a service stop) closes it too

    signal.signal(signal.SIGTERM, stop)
    try:
        # The console is the only place the code appears (TRUST-09); flushed at once, because
        # read through a pipe (ssh, a script) it would otherwise show when the window has closed
        print(pair_screen(str(node["hostname"]), minutes, host_fingerprint(), w.code, uri),
              flush=True)  # fmt: skip
        while trust.window_open(RUNTIME) and not json.loads(
            trust.window_path(RUNTIME).read_text()
        ).get("consumed"):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        trust.close_window(st, RUNTIME)
        publish(st)
    print("pairing window closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
