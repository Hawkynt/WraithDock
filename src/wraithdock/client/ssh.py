"""Everything the client does on a node goes through OpenSSH (PRD-05 CLI-07, 08, 13..17).

Bound nodes are reached by their alias in the rendered `ssh_config`, sharing one ControlMaster
per node. Binding talks to the pairing account with a throwaway known_hosts holding only the host
key the QR code or the user confirmed (TRUST-06); the code reaches ssh through a one-shot FIFO
read by our askpass, never through argv, the environment or a file (TRUST-09).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from wraithdock.client import registry
from wraithdock.common.records import LIMIT, parse

EXIT_OK, EXIT_USAGE, EXIT_OFFLINE, EXIT_AUTH, EXIT_HOSTKEY, EXIT_REMOTE = 0, 2, 3, 4, 5, 6


def runtime_dir() -> Path:
    """Sockets live here. Without XDG_RUNTIME_DIR the fallback is in a shared temp dir, where
    another account could have made it first: it must be ours and private."""
    if runtime := os.environ.get("XDG_RUNTIME_DIR"):
        path = Path(runtime) / "wraithdock"
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path
    path = Path(tempfile.gettempdir()) / f"wraithdock-{os.getuid()}"
    path.mkdir(exist_ok=True, mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"{path} is not a private directory of this user")
    return path


def ssh_argv(node: registry.Node, *remote: str, tty: bool = False, batch: bool = True) -> list[str]:
    conf = registry.config_home() / "ssh_config"
    mode = ["-o", "BatchMode=yes"] if batch else []
    return ["ssh", "-F", str(conf), "-t" if tty else "-T", *mode, node.alias, *remote]


def node_argv(node: registry.Node, *command: str, tty: bool = False) -> list[str]:
    """One of the client's own commands on the node. sshd runs it under the login shell; `exec`
    puts the command in the shell's place, so no shell is left waiting for it on the node once
    the SSH session is gone (NODE-22)."""
    return ssh_argv(node, "exec", *command, tty=tty)


def classify(stderr: str) -> str:
    """Maps ssh's complaint to a state-machine event (CLI-17 exit codes follow)."""
    s = stderr.lower()
    if "host key verification failed" in s or "remote host identification has changed" in s:
        return "host-key"
    if "certificate invalid: expired" in s or "not yet valid" in s:
        return "skew" if "not yet valid" in s else "auth"
    if "permission denied" in s:
        return "auth"
    return "unreachable"


APPS_LIMIT = 4 * 1024 * 1024  # every app of a full stick with its icon (NODE-10)


def _run(argv: list[str], text_in: str | None, timeout: float) -> subprocess.CompletedProcess[str]:
    """ssh, where running out of time means an unreachable node (a reboot mid-call), never an
    exception that ends the client service (#199)."""
    try:
        return subprocess.run(argv, input=text_in, capture_output=True, text=True,
                              timeout=timeout, check=False)  # fmt: skip
    except subprocess.TimeoutExpired:
        raise ConnectionError(
            "unreachable", f"no answer: timed out after {timeout:.0f} s"
        ) from None


def rpc(
    node: registry.Node,
    op: str,
    body: dict[str, object] | None = None,
    timeout: float = 20,
    limit: int = LIMIT,
) -> dict[str, object]:
    """One request to the node's RPC; replies past `limit` bytes are refused, control replies
    are small, the app list (`APPS_LIMIT`) is not."""
    request = json.dumps({"op": op} | (body or {}))
    done = _run(node_argv(node, "wraithdock-node", "rpc"), request, timeout)
    if done.returncode == 255:
        raise ConnectionError(classify(done.stderr), done.stderr.strip())
    reply = parse(done.stdout, limit)
    if "error" in reply:
        raise RuntimeError(str(reply["error"]))
    return reply


# -- the stick wizard on a bound node (IMG-45, 46) ------------------------------------------------

SUDO = ("sudo", "-k", "-S", "--prompt=")  # stdin, never a cached one; ssh drops a "" argument


def profile(node: registry.Node, timeout: float = 30) -> str:
    """The node's profile as the wizard starts from it (no secrets in it)."""
    done = _run(node_argv(node, "wraithdock-node", "config", "show"), None, timeout)
    if done.returncode == 255:
        raise ConnectionError(classify(done.stderr), done.stderr.strip())
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or f"config show failed ({done.returncode})")
    return done.stdout


def may_change(node: registry.Node, password: bytes, timeout: float = 30) -> bool:
    """Whether `password` opens sudo on the node: asked before the change, so a wrong one never
    has sudo read the change itself as further attempts."""
    try:
        done = subprocess.run(
            node_argv(node, *SUDO, "true"), input=password + b"\n",
            capture_output=True, timeout=timeout, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        raise ConnectionError(
            "unreachable", f"no answer: timed out after {timeout:.0f} s"
        ) from None
    if done.returncode == 255:
        raise ConnectionError(classify(done.stderr.decode(errors="replace")), "")
    return done.returncode == 0


def change(
    node: registry.Node, password: bytes, request: bytes, line: Callable[[str], None]
) -> int:
    """Runs `wraithdock-node config apply` under sudo: the password line, then the request, on
    ssh's stdin (TRUST-09); its output comes back line by line."""
    with subprocess.Popen(
        node_argv(node, *SUDO, "wraithdock-node", "config", "apply"),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    ) as proc:  # fmt: skip
        assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE
        try:
            proc.stdin.write(password + b"\n" + request)
            proc.stdin.close()
        except BrokenPipeError:
            pass  # refused before reading; the exit code says so
        for raw in proc.stdout:
            line(raw.decode(errors="replace").rstrip())
        return proc.wait()


# -- binding (TRUST-06, 07, 14, 17; CLI-15) ------------------------------------------------------


@dataclass(frozen=True)
class Invite:
    node_id: str
    host: str
    port: int
    host_key: str  # base64 of the Ed25519 public key
    token: str


def parse_uri(uri: str) -> Invite:
    u = urlparse(uri)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if u.scheme != "wraithdock" or u.netloc != "pair" or q.get("v") != "1":
        raise ValueError("not a wraithdock://pair?v=1 link")
    return Invite(q["id"], q["h"], int(q.get("p", "22")), q["hk"], q.get("t", ""))


def qr_image(path: Path) -> Invite:
    """Decodes a photographed QR code locally with zbar (CLI-15)."""
    out = subprocess.run(
        ["zbarimg", "--quiet", "--raw", str(path)], capture_output=True, text=True, check=True
    ).stdout
    return parse_uri(out.strip())


def fingerprint(key_b64: str) -> str:
    digest = hashlib.sha256(base64.b64decode(key_b64)).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def scan(host: str, port: int, attempts: int = 3, pause: float = 1.0) -> str:
    """The node's Ed25519 host key as seen on the network (compared, never trusted by itself).
    A few tries: opening the pairing window reloads sshd, which stops listening for a moment."""
    why = ""
    for attempt in range(attempts):
        # -T 15: with nss-mdns's mdns_minimal on a network without IPv6 the name alone takes
        # 5 s (it waits out the AAAA query), so 5 s would leave the key exchange no time at all
        done = subprocess.run(
            ["ssh-keyscan", "-T", "15", "-p", str(port), "-t", "ed25519", host],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in done.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "ssh-ed25519":
                return parts[2]
        lines = [x for x in done.stderr.splitlines() if x.strip() and not x.startswith("#")]
        why = lines[-1].strip() if lines else why
        if attempt + 1 < attempts:
            time.sleep(pause)
    reason = f" ({why})" if why else ""
    raise ConnectionError("unreachable", f"no Ed25519 host key from {host}:{port}{reason}")


def keygen(path: Path, comment: str) -> str:
    if not path.exists():
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)],
            check=True,
        )
    return path.with_name(path.name + ".pub").read_text().strip()


def enroll(invite: Invite, code: str, request: dict[str, object]) -> dict[str, object]:
    """One keyboard-interactive login to `wd-enroll`; the forced command answers with the cert."""
    with tempfile.TemporaryDirectory(dir=runtime_dir()) as tmp:
        known = Path(tmp) / "known_hosts"
        known.write_text(
            f"[{invite.host}]:{invite.port} ssh-ed25519 {invite.host_key}\n"
            f"{invite.host} ssh-ed25519 {invite.host_key}\n"
        )
        fifo = Path(tmp) / "code"
        os.mkfifo(fifo, 0o600)
        feeder = threading.Thread(
            target=lambda: fifo.write_text(code.replace("-", "") + "\n"), daemon=True
        )
        feeder.start()
        env = os.environ | {
            "SSH_ASKPASS": str(askpass_script(Path(tmp))),
            "SSH_ASKPASS_REQUIRE": "force",
            "WRAITHDOCK_ASKPASS_FIFO": str(fifo),
        }
        argv = [
            "ssh",
            "-T",
            "-p",
            str(invite.port),
            "-o",
            f"UserKnownHostsFile={known}",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "PreferredAuthentications=keyboard-interactive",
            "-o",
            "NumberOfPasswordPrompts=1",
            "-o",
            "ConnectTimeout=10",
            f"wd-enroll@{invite.host}",
        ]
        done = subprocess.run(
            argv,
            input=json.dumps(request),
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
    if done.returncode != 0:
        raise ConnectionError(classify(done.stderr), done.stderr.strip() or done.stdout.strip())
    return parse(done.stdout)


def askpass_script(tmp: Path) -> Path:
    """ssh runs this for the keyboard-interactive prompt; it reads the code from the FIFO once."""
    script = tmp / "askpass"
    script.write_text(
        f"#!{sys.executable}\nimport os\n"
        "print(open(os.environ['WRAITHDOCK_ASKPASS_FIFO']).read().strip())\n"
    )
    script.chmod(0o700)
    return script


UNLOCK_PIN = "unlock_host_key.pub"
UNLOCK_KEY = "unlock_key"  # TRUST-23: this computer's own disk key for the node, 0600


def store_cert(reg: registry.Registry, node: registry.Node, reply: dict[str, object]) -> None:
    (reg.keys(node.id) / "login-cert.pub").write_text(str(reply["login_cert"]) + "\n")
    pin = str(reply.get("unlock_host_key", ""))
    if re.fullmatch(
        r"ssh-ed25519 [A-Za-z0-9+/]{68}(?:==|=)?", pin
    ):  # IMG-32, apart from the node's
        (reg.keys(node.id) / UNLOCK_PIN).write_text(pin + "\n")
    node.cert_expiry = str(reply.get("cert_valid_before", ""))
    node.principal = str(reply.get("principal", node.principal))
    node.user = str(reply.get("user", node.user))


def renew(reg: registry.Registry, node: registry.Node) -> None:
    """Over the renewal account with the enrollment key; works after the cert expired (TRUST-13)."""
    keys = reg.keys(node.id)
    argv = [
        "ssh",
        "-T",
        "-F",
        "none",
        "-p",
        str(node.port),
        "-i",
        str(keys / "enrollment"),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        f"UserKnownHostsFile={registry.config_home() / 'known_hosts'}",
        "-o",
        f"HostKeyAlias={node.id}",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        f"wd-renew@{node.addresses[0]}",
    ]
    done = _run(argv, None, 30)
    if done.returncode != 0:
        raise ConnectionError(classify(done.stderr), done.stderr.strip())
    store_cert(reg, node, parse(done.stdout))


def waits_for_unlock(reg: registry.Registry, node: registry.Node) -> bool:
    """The node's address answers with the pinned initramfs key: it waits for its passphrase.
    Only the host key is fetched (ssh-keyscan), so no login reaches the password agent."""
    pin = reg.keys(node.id) / UNLOCK_PIN
    if not pin.exists() or not node.addresses:
        return False
    want = pin.read_text().split()[:2]
    done = subprocess.run(
        ["ssh-keyscan", "-T", "5", "-t", "ed25519", "-p", str(node.port), node.addresses[0]],
        capture_output=True, text=True, timeout=15, check=False,
    )  # fmt: skip
    return any(line.split()[1:3] == want for line in done.stdout.splitlines())


def remember_unlock(reg: registry.Registry, node: registry.Node, passphrase: bytes) -> None:
    """TRUST-23: over the renewal account, the passphrase on stdin; the node answers with a disk
    key of this computer's own, kept like the login key."""
    keys = reg.keys(node.id)
    argv = [
        "ssh", "-T", "-F", "none", "-p", str(node.port), "-i", str(keys / "enrollment"),
        "-o", "IdentitiesOnly=yes",
        "-o", f"UserKnownHostsFile={registry.config_home() / 'known_hosts'}",
        "-o", f"HostKeyAlias={node.id}", "-o", "StrictHostKeyChecking=yes",
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
        f"wd-renew@{node.addresses[0]}", "remember-unlock",
    ]  # fmt: skip
    done = subprocess.run(argv, input=passphrase + b"\n", capture_output=True, timeout=60,
                          check=False)  # fmt: skip
    if done.returncode != 0:
        said = done.stderr.decode(errors="replace").strip().splitlines()
        raise ConnectionError(classify("\n".join(said)), said[-1] if said else "")
    reply = parse(done.stdout.decode(errors="replace"))
    if "error" in reply or not str(reply.get("unlock_key", "")):
        raise PermissionError(str(reply.get("error", "no disk key in the answer")))
    target = keys / UNLOCK_KEY
    fd = os.open(target.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(str(reply["unlock_key"]))
    target.with_suffix(".tmp").replace(target)


def revoke_self(reg: registry.Registry, node: registry.Node) -> bool:
    keys = reg.keys(node.id)
    argv = [
        "ssh",
        "-T",
        "-F",
        "none",
        "-p",
        str(node.port),
        "-i",
        str(keys / "enrollment"),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        f"UserKnownHostsFile={registry.config_home() / 'known_hosts'}",
        "-o",
        f"HostKeyAlias={node.id}",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        f"wd-renew@{node.addresses[0]}",
        "revoke-self",
    ]
    return subprocess.run(argv, capture_output=True, timeout=30, check=False).returncode == 0


VALIDITY_DAYS = 90  # what a node signs for (TRUST-11, node/trust.py VALIDITY)


def renewal_due(
    cert_expiry: str, issued_hours: float = VALIDITY_DAYS * 24.0, now: float | None = None
) -> bool:
    """Renew once half the validity has passed (TRUST-14)."""
    if not cert_expiry:
        return True
    try:
        expiry = time.mktime(time.strptime(cert_expiry[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:  # whatever a node sent, the answer is a fresh certificate
        return True
    return (now or time.time()) >= expiry - issued_hours * 3600 / 2


def new_client_id() -> str:
    return secrets.token_hex(16)


def run_interactive(argv: Sequence[str]) -> int:
    return subprocess.call(list(argv))
