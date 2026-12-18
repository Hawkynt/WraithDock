"""`wraithdock`: discover, bind and use nodes (PRD-05 CLI-14..17, PRD-06).

Exit codes: 0 ok, 2 usage, 3 node offline, 4 auth, 5 host key, 6 remote error (CLI-17).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import getpass
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path

from wraithdock import __version__
from wraithdock.client import attachments, discovery, machine, registry, ssh
from wraithdock.common.records import RecordError, parse

CODES = {
    "unreachable": ssh.EXIT_OFFLINE,
    "auth": ssh.EXIT_AUTH,
    "skew": ssh.EXIT_AUTH,
    "host-key": ssh.EXIT_HOSTKEY,
    "locked": ssh.EXIT_OFFLINE,
}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wraithdock", description=__doc__.split("\n")[0])
    p.add_argument("--version", action="version", version=f"wraithdock {__version__}")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("discover", help="nodes announcing themselves on the local network")
    a = sub.add_parser("add", help="a node by address (no scanning)")
    a.add_argument("address", help="host[:port]")
    a.add_argument(
        "--node", dest="into", help="a known node mDNS does not reach: the address goes first on it"
    )
    b = sub.add_parser("bind", help="pair with a node whose pairing window is open")
    b.add_argument("node", nargs="?", help="discovered name, address, or wraithdock:// link")
    b.add_argument("--qr-image", type=Path)
    b.add_argument("--fingerprint", help="the host key fingerprint shown on the node's console")
    b.add_argument("--yes", action="store_true", help="the fingerprint was compared already")
    b.add_argument("--code-fd", type=int, help="read the pairing code from this descriptor")
    sub.add_parser("nodes", help="known nodes and their state")
    for verb in (
        "apps",
        "sessions",
        "disconnect",
        "reconnect",
        "unbind",
        "doctor-node",
        "diagnose",
    ):
        node_arg(sub.add_parser(verb))
    node_arg(sub.add_parser("files", help="the node's home folder in the file manager (DESK-21)"))
    t = node_arg(sub.add_parser("terminal", help="a terminal window on the node (DESK-13)"))
    t.add_argument("--session", default="main")
    at = node_arg(
        sub.add_parser("attach", help="attach to a node's tmux session or shared Xpra display")
    )
    at.add_argument("--session", default="main")
    at.add_argument(
        "--display", nargs="?", const=attachments.DISPLAY, type=int, default=None,
        help="attach to this Xpra display instead of tmux (default: 100)",
    )  # fmt: skip
    fav = node_arg(sub.add_parser("favourite", help="a launcher for one remote app (DESK-12)"))
    fav.add_argument("app")
    fav.add_argument("--remove", action="store_true")
    r = node_arg(sub.add_parser("run", help="start a program on a node"))
    kind = r.add_mutually_exclusive_group()
    kind.add_argument("--gui", dest="kind", action="store_const", const="gui")
    kind.add_argument("--tui", dest="kind", action="store_const", const="tui")
    kind.add_argument("--job", dest="kind", action="store_const", const="job")
    kind.add_argument(
        "--desktop", dest="kind", action="store_const", const="desktop",
        help="a whole remote desktop, for programs that do not work as single windows",
    )  # fmt: skip
    r.add_argument("--app", default="", help="desktop entry id instead of a command")
    r.add_argument(
        "--wait", type=float, default=0, metavar="SECONDS",
        help="return once the app shows its first window, or after this long",
    )  # fmt: skip
    r.add_argument("argv", nargs="*")
    st = node_arg(sub.add_parser("stop", help="end one session on a node"))
    st.add_argument("session")
    s = node_arg(sub.add_parser("ssh", help="plain ssh to a node, renewing the certificate first"))
    s.add_argument("argv", nargs="*")
    u = node_arg(sub.add_parser("update", help="update a node (PRD-08)"))
    what = u.add_mutually_exclusive_group()
    what.add_argument("--agents", dest="what", action="store_const", const="agents")
    what.add_argument("--system", dest="what", action="store_const", const="system")
    what.add_argument("--all", dest="what", action="store_const", const="all")
    u.set_defaults(what="all")
    node_arg(sub.add_parser("configure", help="change a node with the stick wizard (IMG-45)"))
    w = node_arg(sub.add_parser("workloads", help="list, add or remove a node's workloads"))
    w.add_argument("action", choices=("list", "add", "remove"), nargs="?", default="list")
    w.add_argument("names", nargs="*")
    sub.add_parser("doctor", help="versions, registry and per-node state")
    pv = sub.add_parser("previews", help="the protected window preview cache (RLY-10)")
    pv.add_argument("--clear", action="store_true", help="delete every stored preview")
    c = sub.add_parser("config", help="write ssh_config; --include adds it to ~/.ssh/config")
    c.add_argument("--include", action="store_true")
    sub.add_parser("probe", help="probe every node once (the client service does this in a loop)")
    sub.add_parser("serve", help="the client user service: probes, launchers, local socket")
    sub.add_parser("widget", help="install the node status widget for tileWin (DESK-20)")
    pq = sub.add_parser("prebind-request", help="keys and a request for wraithdock-stick --prebind")
    pq.add_argument("output", type=Path)
    pi = sub.add_parser("prebind-import", help="register the node a pre-bound stick created")
    pi.add_argument("reply", type=Path)
    un = node_arg(sub.add_parser("unlock", help="type the stick passphrase from here (IMG-32)"))
    un.add_argument("--address", help="the node's address while it waits in the initramfs")
    un.add_argument("--port", type=int, default=22)
    un.add_argument("--passphrase-fd", type=int, help="read the passphrase from this descriptor")
    un.add_argument("--ask", action="store_true", help="type the passphrase, not the disk key")
    un.add_argument(
        "--remember", action="store_true",
        help="afterwards, let the node give this computer a disk key of its own (TRUST-23)",
    )  # fmt: skip
    return p


def node_arg(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """A node by name, alias or UUID; launchers use `--node-id <uuid>` only (DESK-08)."""
    p.add_argument("node", nargs="?")
    p.add_argument("--node-id", dest="node_id")
    return p


def emit(args: argparse.Namespace, data: object, text: str) -> None:
    print(json.dumps(data) if args.json else text)


def node_state(reg: registry.Registry, node: registry.Node, event: str, error: str = "") -> None:
    try:
        node.state = machine.step(node.state, event)
    except machine.IllegalTransition:
        return
    node.last_error = error
    reg.save(node)


def probe(reg: registry.Registry, node: registry.Node) -> int:
    """One probe at a time per node, held by a lock the kernel drops with its process: a
    `probing` state nobody holds the lock for was left by a prober that died, so it starts over."""
    with (reg.keys(node.id) / "probe.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # another process is probing this node right now
        if node.state == "probing":
            node.state = "unknown"
        return _probe(reg, node)


def _probe(reg: registry.Registry, node: registry.Node) -> int:
    if not machine.wants_probe(node.state):
        return CODES.get(node.state, 0)
    node_state(reg, node, "probe")
    try:
        if ssh.renewal_due(node.cert_expiry):
            ssh.renew(reg, node)
            registry.write_config(reg, ssh.runtime_dir())
        gen = ssh.rpc(node, "generation")
        ended = machine.ended_sessions(node.generation, gen)
        if ended:
            node.attachments = {k: v for k, v in node.attachments.items() if k not in ended}
        if gen.get("boot") != node.generation.get("boot") or not node.inventory:
            node.inventory = {k: v for k, v in ssh.rpc(node, "inventory").items() if k != "v"}
        node.generation = {k: v for k, v in gen.items() if k != "v"}
        node.last_seen = time.time()
        node_state(reg, node, "ok")
        return 0
    except ConnectionError as e:
        if e.args[0] == "host-key" and ssh.waits_for_unlock(reg, node):  # not a swapped key
            node_state(reg, node, "locked", "waiting for its disk passphrase")
            return ssh.EXIT_OFFLINE
        node_state(reg, node, e.args[0], e.args[1] if len(e.args) > 1 else "")
        return CODES.get(e.args[0], ssh.EXIT_OFFLINE)


class Refused(Exception):
    """An enrollment answer that must not be stored (TRUST-19)."""


def bind(args: argparse.Namespace, reg: registry.Registry) -> int:
    typed = ""  # the node's name as given, when discovery supplied its address
    if args.qr_image:
        invite = ssh.qr_image(args.qr_image)
    elif args.node and args.node.startswith("wraithdock://"):
        invite = ssh.parse_uri(args.node)
    else:
        seen = {s.name.lower(): s for s in discovery.browse()}
        host, _, port = (args.node or "").partition(":")
        # a discovered node binds through the address Avahi reported, not the system's .local
        # lookup: that can be refused to ssh-keyscan (Ubuntu's AppArmor profile denies it the
        # Avahi socket), and the host key is compared either way (TRUST-06)
        target = None if port else seen.get(host.lower().removesuffix(".local"))
        typed = host if target and not host[:1].isdigit() else ""
        invite = ssh.Invite(
            target.id if target else "",
            target.address if target else host,
            target.port if target else int(port or 22),
            "",
            "",
        )
        if not invite.host:
            print("bind needs a node name, address or wraithdock:// link", file=sys.stderr)
            return ssh.EXIT_USAGE
    if args.yes and not args.fingerprint and not invite.host_key:
        print("--yes needs --fingerprint or a QR code: nothing to compare with", file=sys.stderr)
        return ssh.EXIT_USAGE
    seen_key = ssh.scan(invite.host, invite.port)
    if invite.host_key and seen_key != invite.host_key:
        print("host key differs from the QR code: refusing (TRUST-06)", file=sys.stderr)
        return ssh.EXIT_HOSTKEY
    fp = ssh.fingerprint(seen_key)
    if args.fingerprint and args.fingerprint != fp:  # compared whatever --yes says (TRUST-06)
        print(f"host key {fp} does not match {args.fingerprint}", file=sys.stderr)
        return ssh.EXIT_HOSTKEY
    if (
        not invite.host_key
        and not args.fingerprint
        and input(f"Node host key {fp}\nSame as on its console? [y/N] ").lower() != "y"
    ):
        return ssh.EXIT_HOSTKEY
    invite = replace(invite, host_key=seen_key)  # confirmed above: pin exactly this key
    if invite.token:  # the QR code carries its own secret (TRUST-02)
        code = invite.token
    elif args.code_fd is not None:  # TRUST-09: never argv, environment or a file
        with os.fdopen(args.code_fd) as source:
            code = source.readline().strip()
    else:
        code = getpass.getpass("Pairing code from the node's console: ")
    client_id = ssh.new_client_id()
    node = registry.Node(id=invite.node_id or client_id, name="pending")
    for known in reg.nodes():
        if known.id == invite.node_id and known.host_key and known.host_key.split()[1] != seen_key:
            print("known node with a different host key: refusing (TRUST-19)", file=sys.stderr)
            return ssh.EXIT_HOSTKEY
    tmp_keys = reg.keys(f"pending-{client_id}")
    enrollment = ssh.keygen(tmp_keys / "enrollment", f"wraithdock enrollment {client_id}")
    login = ssh.keygen(tmp_keys / "login", f"wraithdock login {client_id}")
    reply = ssh.enroll(
        invite,
        code,
        {
            "client_id": client_id,
            "client_name": getpass.getuser()[:64] or "client",
            "enrollment_pubkey": enrollment,
            "login_pubkey": login,
        },
    )
    if str(reply["host_pubkey"]).split()[1] != seen_key:
        print("enrollment answer names another host key: refusing", file=sys.stderr)
        return ssh.EXIT_HOSTKEY
    # the client follows the node by the name it was bound by (PRD-05), even when the bind
    # itself went through the address discovery reported
    host = typed if "." in typed else f"{typed}.local" if typed else invite.host
    name = host.split(".")[0].lower() if not host[0].isdigit() else ""
    try:
        node = register(reg, client_id, tmp_keys, reply, host, name, invite.node_id)
    except Refused as e:
        shutil.rmtree(tmp_keys, ignore_errors=True)
        print(f"{e}: refusing", file=sys.stderr)
        return ssh.EXIT_HOSTKEY
    emit(
        args,
        asdict(node),
        f"bound {node.alias} ({fp}); try: wraithdock terminal {node.name}",
    )
    return 0


def register(
    reg: registry.Registry,
    client_id: str,
    tmp_keys: Path,
    reply: dict[str, object],
    host: str,
    name: str,
    expected: str = "",
) -> registry.Node:
    """The node as the enrollment reply describes it, keys moved under its id (bind, TRUST-20).

    The reply comes from the node being bound, so nothing in it is stored before it is checked:
    its id must be a UUID, the one the invitation named, and not a node already bound under
    another host key (TRUST-19)."""
    node_id, host_key = str(reply.get("node_id", "")), str(reply.get("host_pubkey", ""))
    if not discovery.UUID.match(node_id):
        raise Refused(f"the node answered with an id that is not a UUID: {node_id[:80]!r}")
    if expected and node_id != expected:
        raise Refused(f"the node answered as {node_id}, not as the invited {expected}")
    for known in reg.nodes():
        if known.id == node_id and known.host_key.split()[1:2] != host_key.split()[1:2]:
            raise Refused(f"{known.alias} is already bound with another host key (TRUST-19)")
    node = registry.Node(
        id=node_id,
        name="node",
        host_key=host_key,
        addresses=[host],
        port=int(str(reply["ssh_port"])),
        client_id=client_id,
    )
    keys = reg.keys(node.id)
    for f in tmp_keys.iterdir():
        f.replace(keys / f.name)
    tmp_keys.rmdir()
    ssh.store_cert(reg, node, reply)
    node.name = name or node.id[:8]
    node.state = "unknown"
    reg.save(node)
    registry.write_config(reg, ssh.runtime_dir())
    return node


def prebind_request(reg: registry.Registry, out: Path) -> None:
    """TRUST-20, client half: fresh keys and the request the stick build signs."""
    client_id = ssh.new_client_id()
    tmp_keys = reg.keys(f"pending-{client_id}")
    request = {
        "client_id": client_id,
        "client_name": getpass.getuser()[:64] or "client",
        "enrollment_pubkey": ssh.keygen(
            tmp_keys / "enrollment", f"wraithdock enrollment {client_id}"
        ),
        "login_pubkey": ssh.keygen(tmp_keys / "login", f"wraithdock login {client_id}"),
    }
    out.write_text(json.dumps(request))


def prebind_import(reg: registry.Registry, reply_file: Path) -> registry.Node:
    reply = parse(reply_file.read_text())
    client_id, hostname = str(reply["client_id"]), str(reply["hostname"])
    tmp_keys = reg.base / "keys" / f"pending-{client_id}"
    if not re.fullmatch(r"[0-9a-f]{32}", client_id) or not tmp_keys.is_dir():
        raise LookupError("no pending pre-binding for this reply")
    node = register(reg, client_id, tmp_keys, reply, f"{hostname}.local", hostname)
    reply_file.unlink()
    return node


def unlock_argv(
    reg: registry.Registry, node: registry.Node, host: str, port: int = 22
) -> list[str]:
    """ssh to the initramfs: its own pinned host key, the client's login key, nothing else."""
    keys = reg.keys(node.id)
    pin = keys / ssh.UNLOCK_PIN
    if not pin.exists():
        raise LookupError(f"{node.alias} has no remote unlock (a stick created with it)")
    alias = f"wd-unlock-{node.id}"
    known = keys / "unlock_known_hosts"
    known.write_text(f"{alias} {pin.read_text().strip()}\n")
    return [
        "ssh", "-tt", "-F", "none", "-i", str(keys / "login"),
        "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        "-o", f"HostKeyAlias={alias}", "-o", f"UserKnownHostsFile={known}",
        "-o", "StrictHostKeyChecking=yes", "-p", str(port), f"root@{host}",
    ]  # fmt: skip


UNLOCK_REJECTED = 2  # the node asked again: the passphrase or disk key did not open it
# the agent's question; not ssh's own warnings ("Password authentication is disabled ...")
PROMPT = re.compile(rb"[Pp]assphrase for|[Pp]assword:")


def _ask(argv: list[str], deadline: float, phrase: bytes | None) -> int | None:
    """Waits for the node's prompt. Answers it with `phrase` and returns the agent's exit
    code, or, without a phrase, only reports that one came (0). None: it ended or the deadline
    passed with no prompt."""
    import select

    with subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    ) as proc:
        assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPEs
        seen = b""
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 1)
            chunk = os.read(proc.stdout.fileno(), 4096) if ready else b""
            seen += chunk
            if PROMPT.search(seen):
                break
            if ready and not chunk:
                proc.wait()
                return None  # the connection ended: refused, unreachable, or no initramfs
        else:
            proc.kill()
            return None
        if phrase is None:
            proc.kill()
            return 0
        proc.stdin.write(phrase + b"\n")
        proc.stdin.close()
        try:
            return proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            return None


def unlock(
    reg: registry.Registry,
    node: registry.Node,
    hosts: list[str],
    phrase: bytes,
    port: int = 22,
    *,
    settle: float = 2.0,
    confirm: float = 150.0,
) -> int:
    """Waits for the agent's prompt and answers it once. The agent exits 0 whether the disk
    took the answer or not, so it then looks again (IMG-48): the initramfs going away is the
    unlock, a new prompt the refusal (the node pauses up to a minute before it asks again)."""
    for host in hosts:
        argv = unlock_argv(reg, node, host, port)
        if _ask(argv, time.monotonic() + 120, phrase) != 0:
            continue
        time.sleep(settle)  # the disk takes a moment to try it
        again = _ask(argv, time.monotonic() + confirm, None)
        return UNLOCK_REJECTED if again == 0 else 0
    return 1


def remember_after_boot(
    reg: registry.Registry, node: registry.Node, phrase: bytes, wait: float = 300
) -> int:
    """Once the node is up, trade the passphrase just typed for a disk key (TRUST-23)."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            ssh.remember_unlock(reg, node, phrase)
            print(f"{node.alias}: this computer unlocks it from now on", file=sys.stderr)
            return 0
        except PermissionError as e:
            print(f"{node.alias}: no disk key: {e}", file=sys.stderr)
            return 1
        except (ConnectionError, OSError, subprocess.TimeoutExpired, RecordError):
            time.sleep(5)  # still booting
    print(f"{node.alias}: did not come up to give a disk key", file=sys.stderr)
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    node_id = getattr(args, "node_id", None)  # only the verbs that take a node by id have it
    if "node" in args and not (args.node or node_id):
        p.error(f"{args.command} needs a node (name, alias or --node-id)")
    if "node" in args and node_id:
        args.node = args.node_id
    reg = registry.Registry()
    cmd = args.command
    try:
        if cmd == "discover":
            seen = discovery.browse()
            emit(
                args,
                [asdict(s) for s in seen],
                "\n".join(
                    f"{s.name:20} {s.address}:{s.port}  enroll={s.txt.get('enroll', '?')}  {s.id}"
                    for s in seen
                )
                or "no nodes seen",
            )
        elif cmd == "add" and args.into:
            host, _, port = args.address.partition(":")
            into = reg.get(args.into)
            into.addresses = [host, *(a for a in into.addresses if a != host)]
            into.port = int(port or into.port)
            reg.save(into)
            registry.write_config(reg, ssh.runtime_dir())  # ssh reads the address from there
            emit(args, asdict(into), f"{into.alias} is reached at {args.address} first")
        elif cmd == "add":
            node, known = add(reg, args.address)
            hint = "" if known else f"; bind it with: wraithdock bind {node.addresses[0]}"
            what = "is reached at" if known else "added at"
            emit(args, asdict(node), f"{node.alias} {what} {node.addresses[0]}{hint}")
        elif cmd == "bind":
            return bind(args, reg)
        elif cmd == "nodes":
            nodes = list(reg.nodes())
            emit(
                args,
                [asdict(n) for n in nodes],
                "\n".join(
                    f"{n.alias:22} {n.state:18} {n.addresses[0] if n.addresses else '-':16} "
                    f"cert until {n.cert_expiry or '-'}  {n.last_error[:40]}"
                    for n in nodes
                )
                or "no nodes; try: wraithdock discover",
            )
        elif cmd == "probe":
            worst = 0
            for node in reg.nodes():
                if node.bound:
                    worst = max(worst, probe(reg, node))
            return worst
        elif cmd == "prebind-request":
            prebind_request(reg, args.output)
            emit(args, {"request": str(args.output)}, f"wrote {args.output}")
        elif cmd == "prebind-import":
            node = prebind_import(reg, args.reply)
            emit(args, asdict(node), f"bound {node.alias}; it is reachable once the stick boots")
        elif cmd == "serve":
            from wraithdock.client import service

            service.Service().serve()
        elif cmd == "widget":
            from wraithdock.client import status

            print(status.install(Path.home()))
        elif cmd == "files":
            from wraithdock.client import files

            node = reg.get(args.node)
            if probe(reg, node) != ssh.EXIT_OK:  # DESK-10: a diagnostic instead
                return diagnose(reg, node)
            if error := files.open_files(node):
                print(f"{node.alias}: {error}", file=sys.stderr)
                return 1
        elif cmd == "terminal":
            node = reg.get(args.node)
            if probe(reg, node) != ssh.EXIT_OK:  # DESK-10: a diagnostic, no remote workload
                return diagnose(reg, node)
            open_terminal(node, args.session)
        elif cmd == "attach":
            if args.display is not None:
                if args.display < 0:
                    raise ValueError(f"invalid display: {args.display}")
                node = reg.get(args.node)
                if args.display == attachments.DISPLAY:
                    if attachments.running(node.id) is None:
                        with contextlib.suppress(RuntimeError):
                            ssh.rpc(node, "display")
                    attach(node)
                else:
                    subprocess.Popen(
                        desktop_attach_argv(node, args.display),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                emit(
                    args,
                    {"node": node.alias, "display": args.display},
                    f"attached {node.alias}:{args.display}",
                )
                return 0
            from wraithdock.client import service

            return service.terminal(reg, reg.get(args.node), args.session)
        elif cmd == "unlock":
            node = reg.get(args.node)
            key = reg.keys(node.id) / ssh.UNLOCK_KEY
            remembered = args.passphrase_fd is None and not args.ask and key.exists()
            if args.passphrase_fd is not None:
                with os.fdopen(args.passphrase_fd, "rb") as source:
                    phrase = source.read().rstrip(b"\n")
            elif remembered:
                phrase = key.read_bytes().strip()
            else:
                phrase = getpass.getpass(f"Passphrase for {node.name}: ").encode()
            hosts = [args.address] if args.address else [*node.addresses, node.name]
            code = unlock(reg, node, hosts, phrase, args.port)
            said = {0: "unlocked", UNLOCK_REJECTED: "rejected: the node asks again"}
            print(f"{node.alias}: {said.get(code, 'not unlocked')}", file=sys.stderr)
            if code == 0 and args.remember and not remembered:
                return remember_after_boot(reg, node, phrase)
            return code
        elif cmd == "diagnose":
            return diagnose(reg, reg.get(args.node))
        elif cmd == "favourite":
            from wraithdock.client import service

            node = reg.get(args.node)
            node.favourites = [f for f in node.favourites if f.get("id") != args.app]
            if not args.remove:
                node.favourites.append({"id": args.app, "name": args.app.removesuffix(".desktop")})
            reg.save(node)
            emit(
                args, node.favourites, f"{service.write_launchers(node, node.favourites)} launchers"
            )
        elif cmd == "ssh":
            node = reg.get(args.node)
            if (code := probe(reg, node)) and code != ssh.EXIT_OK:
                print(f"{node.alias}: {node.state} {node.last_error}", file=sys.stderr)
                return code
            return ssh.run_interactive(ssh_argv_tty(node, args.argv, not args.argv))
        elif cmd == "run":
            node = reg.get(args.node)
            if (args.kind or "gui") == "gui":
                if attachments.running(node.id) is None:
                    with contextlib.suppress(RuntimeError):  # a node from before the request
                        ssh.rpc(node, "display")  # the relay needs the display to exist
                attach(node)  # the relay connects while the app starts
            body = {"kind": args.kind or "gui", "app_id": args.app, "argv": args.argv}
            reply = ssh.rpc(node, "launch", body | {"wait": args.wait}, timeout=20 + args.wait)
            if (args.kind or "gui") == "gui":
                attach(node)  # nothing when the relay runs; else the display exists by now
            session = str(reply.get("session", ""))
            if session.startswith("tui:") and ":" not in session[4:]:  # its own tmux session
                open_terminal(node, session[4:])  # shown here; it closes when the app quits
            if args.kind == "desktop":  # CMP-04: stock Xpra shows the one desktop window
                display = str(reply["session"]).split(":")[1]
                subprocess.Popen(
                    desktop_attach_argv(node, int(display)),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            emit(args, reply, f"started {reply['session']}")
        elif cmd == "apps":
            found = ssh.rpc(reg.get(args.node), "apps", limit=ssh.APPS_LIMIT).get("apps")
            apps = [a for a in found if isinstance(a, dict)] if isinstance(found, list) else []
            emit(args, apps, "\n".join(f"{a.get('id', ''):40} {a.get('name', '')}" for a in apps))
        elif cmd == "sessions":
            node = reg.get(args.node)
            reply = ssh.rpc(node, "sessions")
            emit(args, reply, json.dumps(reply, indent=2))
        elif cmd == "stop":
            emit(args, ssh.rpc(reg.get(args.node), "stop", {"session": args.session}), "stopped")
        elif cmd in ("disconnect", "reconnect"):
            node = reg.get(args.node)
            node_state(reg, node, cmd)
            if cmd == "reconnect":  # CLI-12: a user action ends the suspension
                attachments.resume(node.id)
                if attachments.restorable([node.id]):
                    attach(node)
            if cmd == "disconnect":  # RLY-12: the windows go and stay gone until reconnect
                attachments.suspend(node.id)
                attachments.stop(node.id)
                attachments.stop_terminals(node.id)
                subprocess.run(
                    [
                        "ssh",
                        "-F",
                        str(registry.config_home() / "ssh_config"),
                        "-O",
                        "exit",
                        node.alias,
                    ],
                    capture_output=True,
                    check=False,
                )
            emit(args, {"node": node.alias, "state": node.state}, f"{node.alias}: {node.state}")
        elif cmd == "previews":
            if args.clear:
                attachments.clear_previews()
            emit(args, {"cleared": bool(args.clear)}, "previews cleared" if args.clear else "")
        elif cmd == "unbind":
            node = reg.get(args.node)
            revoked = ssh.revoke_self(reg, node)
            attachments.stop(node.id)
            attachments.stop_terminals(node.id)
            attachments.forget(node.id)
            attachments.clear_previews(node.id)  # RLY-10
            from wraithdock.client import service

            service.remove_launchers(node)
            if revoked:
                shutil.rmtree(reg.keys(node.id))
                reg.delete(node)
            else:  # TRUST-17: local data goes now; the enrollment key stays, because it is the
                # only credential revoke-self accepts, and the client service retries with it
                keys = reg.keys(node.id)
                for f in keys.iterdir():
                    if f.name not in ("enrollment", "enrollment.pub"):
                        shutil.rmtree(f) if f.is_dir() else f.unlink()
                node.pending_revocation, node.state = 1, "disconnected"
                reg.save(node)
            registry.write_config(reg, ssh.runtime_dir())
            from wraithdock.client import files

            files.sync(reg.nodes())  # DESK-21: its sidebar entry goes with it
            emit(
                args,
                {"revoked": revoked},
                "unbound"
                + ("" if revoked else "; node offline, revocation pending")
                + "\nexisting SSH sessions keep running until ended (TRUST-18)",
            )
        elif cmd == "update":
            node = reg.get(args.node)
            return ssh.run_interactive(ssh_argv_tty(node, update_command(args.what), True))
        elif cmd == "configure":
            node = reg.get(args.node)
            if (code := probe(reg, node)) and code != ssh.EXIT_OK:
                print(f"{node.alias}: {node.state} {node.last_error}", file=sys.stderr)
                return code
            return subprocess.call(configure_argv(node.id))
        elif cmd == "workloads":
            node = reg.get(args.node)
            remote = workloads_command(args.action, args.names)
            return ssh.run_interactive(ssh_argv_tty(node, remote, True))
        elif cmd == "doctor":
            return doctor(args, reg)
        elif cmd == "doctor-node":
            emit(args, asdict(reg.get(args.node)), json.dumps(asdict(reg.get(args.node)), indent=2))
        elif cmd == "config":
            path = registry.write_config(reg, ssh.runtime_dir())
            if args.include and registry.add_include(Path.home() / ".ssh/config"):
                print(f"added `{registry.include_line()}` to ~/.ssh/config")
            print(path)
    except (LookupError, ValueError) as e:
        print(e, file=sys.stderr)
        return ssh.EXIT_USAGE
    except ConnectionError as e:
        print(f"{e.args[-1]}", file=sys.stderr)
        return CODES.get(e.args[0], ssh.EXIT_OFFLINE)
    except RuntimeError as e:
        print(f"remote error: {e}", file=sys.stderr)
        return ssh.EXIT_REMOTE
    return 0


def terminal_emulator() -> list[str]:
    """`$WRAITHDOCK_TERMINAL`, else the first emulator found; each takes `-e argv…`."""
    import shlex

    from wraithdock.client import settings

    if configured := os.environ.get("WRAITHDOCK_TERMINAL") or settings.load().terminal:
        return shlex.split(configured)
    for name, flag in (
        ("kgx", "--"),
        ("gnome-terminal", "--"),
        ("konsole", "-e"),
        ("xfce4-terminal", "-x"),
        ("foot", ""),
        ("kitty", ""),
        ("alacritty", "-e"),
        ("xterm", "-e"),
    ):
        if shutil.which(name):
            return [name, *([flag] if flag else [])]
    raise LookupError("no terminal emulator found; set WRAITHDOCK_TERMINAL")


def diagnose(reg: registry.Registry, node: registry.Node) -> int:
    """What a click on an offline launcher shows: last error, last seen, Retry (DESK-10)."""
    seen = (
        time.strftime("%Y-%m-%d %H:%M", time.localtime(node.last_seen))
        if node.last_seen
        else "never"
    )
    text = f"{node.name} is {node.state}\nlast seen: {seen}\nlast error: {node.last_error or '-'}"
    if shutil.which("zenity") and not sys.stdout.isatty():
        retry = (
            subprocess.run(
                [
                    "zenity",
                    "--question",
                    "--title",
                    "WraithDock",
                    "--text",
                    text,
                    "--ok-label",
                    "Retry",
                    "--cancel-label",
                    "Close",
                ],
                check=False,
            ).returncode
            == 0
        )
        if retry:
            node_state(reg, node, "reconnect")
            return probe(reg, node)
    else:
        print(text, file=sys.stderr)
    return CODES.get(node.state, ssh.EXIT_OFFLINE)


WORKLOAD_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def update_command(what: str) -> list[str]:
    """PROF-10: an interactive sudo on the node, never a stored password."""
    return ["sudo", "wraithdock-node", "update", f"--{what}"]


def workloads_command(action: str, names: list[str]) -> list[str]:
    """PROF-15: the node's own `workloads` verb; the names are data after `--`."""
    if action == "list":
        return ["wraithdock-node", "workloads", "list"]
    if bad := [n for n in names if not WORKLOAD_ID.match(n)]:  # ssh joins argv into a shell line
        raise ValueError(f"not a workload name: {', '.join(map(repr, bad))}")
    return ["sudo", "wraithdock-node", "workloads", action, "--", *names]


def configure_argv(node_id: str) -> list[str]:
    """IMG-45: the stick wizard on a bound node, as this user: its SSH keys are this user's."""
    exe = shutil.which("wraithdock-stick")
    head = [exe] if exe else [sys.executable, "-m", "wraithdock.stick.cli"]
    return [*head, "wizard", "--node", node_id]


def ssh_argv_tty(
    node: registry.Node, remote: list[str], tty: bool, batch: bool = False
) -> list[str]:
    argv = ssh.ssh_argv(node, *remote, tty=tty, batch=batch)
    # on another network nothing answers at all, and ssh's own patience is over two minutes
    return [argv[0], "-o", "ConnectTimeout=10", *argv[1:]]


def desktop_attach_argv(node: registry.Node, display: int) -> list[str]:
    conf = registry.config_home() / "ssh_config"
    return ["xpra", "attach", f"ssh://{node.alias}/{display}", f"--ssh=ssh -F {conf}",
            "--splash=no", "--sharing=yes"]  # fmt: skip


def resolve_host(host: str) -> str:
    """The address a name or address reaches: as given, else a bare name as `<name>.local`."""
    tries = [host] + ([f"{host}.local"] if "." not in host and ":" not in host else [])
    for name in tries:
        try:
            found = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
        except (socket.gaierror, UnicodeError):
            continue
        if found:
            return str(found[0][4][0])
    raise LookupError(f"cannot find {host}: no address answers to that name")


def add(reg: registry.Registry, target: str) -> tuple[registry.Node, bool]:
    """A node from what the user knows, an address or a name (CLI-14). Its host key tells whether
    it is a node met before (a pre-bound stick, another network): then the address goes first on
    that node. Otherwise it is a new node, ready to bind."""
    host, _, port_text = target.partition(":")
    address = resolve_host(host)
    port = int(port_text or 22)
    key = ssh.scan(address, port, attempts=1)
    named = [host] if host != address else []
    for node in reg.nodes():
        if node.host_key and node.host_key.split()[1:2] == [key]:
            first = [address, *named]
            node.addresses = first + [a for a in node.addresses if a not in first]
            node.port = int(port_text) if port_text else node.port
            reg.save(node)
            return node, True
    if named:
        name = host.split(".")[0].lower()
    else:
        try:
            name = socket.gethostbyaddr(address)[0].split(".")[0].lower()
        except OSError:
            name = "node-" + re.sub(r"[^0-9a-f]+", "-", address.lower())
    node = registry.Node(id=ssh.new_client_id(), name=name, addresses=[address, *named], port=port)
    reg.save(node)
    return node, False


def open_terminal(node: registry.Node, session: str) -> None:
    """A terminal window here on one tmux session of the node (DESK-13, 15)."""
    attachments.want_terminal(node.id, session)
    bridge = ["wraithdock", "attach", "--node-id", node.id, "--session", session]
    if terminal_emulator() == ["vte"]:  # DESK-15: the embedded terminal
        bridge = [sys.executable, "-m", "wraithdock.client.vte", node.id, session]
        subprocess.Popen(bridge, start_new_session=True)
    else:
        subprocess.Popen([*terminal_emulator(), *bridge], start_new_session=True)


def attach(node: registry.Node) -> None:
    """The node's display through its own relay process, unless one runs already (RLY-07)."""
    attachments.want(node.id)
    if attachments.running(node.id) is not None:
        return
    argv, env = attachments.relay_argv(node, registry.config_home() / "ssh_config")
    relay = subprocess.Popen(
        argv,
        env={**os.environ, **env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    attachments.record_pid(node.id, relay.pid)  # a second attach right now finds this one


def doctor(args: argparse.Namespace, reg: registry.Registry) -> int:
    def version(*argv: str) -> str:
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=5, check=False)
        except FileNotFoundError:
            return "missing"
        return (
            (done.stdout or done.stderr).strip().splitlines()[0]
            if (done.stdout or done.stderr)
            else "?"
        )

    report = {
        "wraithdock": __version__,
        "ssh": version("ssh", "-V"),
        "xpra": version("xpra", "--version"),
        "tmux": version("tmux", "-V"),
        "avahi": version("avahi-browse", "--version"),
        "registry_schema": reg.migrate(),
        "nodes": [
            {
                "alias": n.alias,
                "state": n.state,
                "last_error": n.last_error,
                "cert_expiry": n.cert_expiry,
            }
            for n in reg.nodes()
        ],
    }
    emit(args, report, json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
