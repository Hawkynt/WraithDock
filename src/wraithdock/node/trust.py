"""Pairing, certificates, renewal and revocation on the node (PRD-04 TRUST-01..19).

OpenSSH does all the cryptography and transport (X-01, X-02): sshd authenticates, `ssh-keygen -s`
signs, a KRL revokes. This module only decides *when*:

- `open_window` writes the one-time code and token (root-only, tmpfs), the `wd-enroll` sshd
  drop-in, and unlocks that account; `close_window` undoes all three (TRUST-05).
- `pam_verify` is the PAM `pam_exec expose_authtok` program for `wd-enroll`: constant-time
  compare, consumed on success, window closed after five failures (TRUST-04).
- `sign_request` runs in the socket-activated root helper and is the only code that touches the
  CA key; the forced commands of `wd-enroll` and `wd-renew` reach it through the socket.
"""

from __future__ import annotations

import base64
import fcntl
import hmac
import json
import re
import secrets
import socket
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from wraithdock.node import luks, unlock
from wraithdock.node.state import State, write

ENROLL_USER, RENEW_USER = "wd-enroll", "wd-renew"
WINDOW_SECONDS, MAX_WINDOW, MAX_ATTEMPTS = 300, 900, 5
VALIDITY = "-5m:+90d"  # TRUST-11: a node can be away for weeks
ED25519 = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/]{68}(?:==|=)?(?: [\x20-\x7e]{0,64})?$")
CLIENT_ID = re.compile(r"^[0-9a-f]{32}$")
SSHD_ENROLL = "etc/ssh/sshd_config.d/50-wraithdock-enroll.conf"
SSHD_BASE = "etc/ssh/sshd_config.d/40-wraithdock.conf"
RESTRICT = """    PermitTTY no
    AllowTcpForwarding no
    X11Forwarding no
    AllowAgentForwarding no
    PermitTunnel no
    AllowStreamLocalForwarding no
    PermitUserRC no
"""


def sshd_base(state: State) -> str:
    """Always present: user CA, principals, KRL and the renewal account (TRUST-12, 13)."""
    b = "/var/lib/wraithdock"
    return (
        f"TrustedUserCAKeys {b}/ca/user_ca.pub\nAuthorizedPrincipalsFile {b}/principals/%u\n"
        f"RevokedKeys {b}/krl\n\nMatch User {RENEW_USER}\n    AuthenticationMethods publickey\n"
        f"    AuthorizedKeysFile {b}/renew_keys\n    AuthorizedPrincipalsFile none\n{RESTRICT}"
    )


def sshd_enroll() -> str:
    return (
        f"Match User {ENROLL_USER}\n    AuthenticationMethods keyboard-interactive\n"
        "    KbdInteractiveAuthentication yes\n    PubkeyAuthentication no\n"
        f"    ForceCommand /usr/bin/wraithdock-node enroll\n{RESTRICT}"
    )


# sshd authenticates in a child process and calls pam_setcred from another, so setcred walks the
# stack afresh: pam_succeed_if and pam_exec answer it with PAM_IGNORE, and without ignore=ignore
# that turned into a jump or a die, leaving setcred PAM_IGNORE, which sshd treats as fatal for
# every user. type=auth keeps pam_exec out of every call but pam_authenticate. Checked against
# libpam itself in tests/test_pam.py.
PAM_LINES = (
    f"auth [success=ignore ignore=ignore default=1] pam_succeed_if.so quiet user = {ENROLL_USER}\n"
    "auth [success=done ignore=ignore default=die] pam_exec.so quiet type=auth expose_authtok "
    "/usr/bin/wraithdock-node pam-verify\n"
)
OLD_PAM_LINES = (
    f"auth [success=ignore default=1] pam_succeed_if.so quiet user = {ENROLL_USER}\n"
    "auth [success=done default=die] pam_exec.so quiet expose_authtok "
    "/usr/bin/wraithdock-node pam-verify\n",
    f"auth [success=ignore default=2] pam_succeed_if.so quiet user = {ENROLL_USER}\n"
    "auth [success=ok default=die] pam_exec.so quiet expose_authtok "
    "/usr/bin/wraithdock-node pam-verify\n"
    "auth [success=done default=die] pam_permit.so\n",
)


# -- the pairing window (TRUST-01, 02, 04, 05) ---------------------------------------------------


def code() -> str:
    """12 base32 characters = 60 bits from the CSPRNG (TRUST-02)."""
    return base64.b32encode(secrets.token_bytes(8)).decode()[:12]


@dataclass(frozen=True)
class Window:
    code: str
    token: str
    expires: float


def window_path(runtime: Path) -> Path:
    return runtime / "pairing.json"


def open_window(
    state: State, runtime: Path, seconds: int = WINDOW_SECONDS, reload: bool = True
) -> Window:
    seconds = max(60, min(seconds, MAX_WINDOW))
    w = Window(code(), secrets.token_hex(16), time.time() + seconds)
    runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
    write(
        window_path(runtime),
        json.dumps({"code": w.code, "token": w.token, "expires": w.expires, "attempts": 0}),
    )
    write(state.root / SSHD_ENROLL, sshd_enroll(), 0o644)
    _account(state, unlocked=True)
    if reload and state.root == Path("/"):
        _reload_sshd()
    return w


def close_window(state: State, runtime: Path, reload: bool = True) -> None:
    window_path(runtime).unlink(missing_ok=True)
    (state.root / SSHD_ENROLL).unlink(missing_ok=True)
    _account(state, unlocked=False)
    if reload and state.root == Path("/"):
        _reload_sshd()


def window_open(runtime: Path) -> bool:
    path = window_path(runtime)
    return path.exists() and json.loads(path.read_text())["expires"] > time.time()


def pam_verify(state: State, runtime: Path, offered: bytes) -> bool:
    """One attempt. Success consumes the code; the fifth failure closes the window. Attempts
    from parallel connections take turns, so none is lost and a code works once (TRUST-04)."""
    path = window_path(runtime)
    if not path.exists():
        return False
    with (runtime / "pairing.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _verify(state, runtime, path, offered)


def _verify(state: State, runtime: Path, path: Path, offered: bytes) -> bool:
    if not path.exists():  # closed while this attempt waited for its turn
        return False
    w = json.loads(path.read_text())
    # the code as the console groups it (XXXX-XXXX-XXXX) is the same code; the token is hex
    given = offered.rstrip(b"\0\n").upper().replace(b"-", b"").replace(b" ", b"")
    matches = [hmac.compare_digest(given, w[k].upper().encode()) for k in ("code", "token")]
    ok = time.time() < w["expires"] and any(matches)  # the typed code or the QR's token
    if ok:
        # consumed: nothing offered can match either secret again
        w["code"], w["token"] = secrets.token_hex(32), secrets.token_hex(32)
        w["consumed"] = True
    else:
        w["attempts"] += 1
    write(path, json.dumps(w))
    if not ok and (w["attempts"] >= MAX_ATTEMPTS or time.time() >= w["expires"]):
        close_window(state, runtime)
    return ok


def pair_uri(node_id: str, host: str, port: int, host_pubkey: str, token: str) -> str:
    key = host_pubkey.split()[1]
    return f"wraithdock://pair?v=1&id={node_id}&h={host}&p={port}&hk={key}&t={token}"


def qr(text: str) -> str:
    """UTF-8 block QR for the console, by `qrencode` (rung 0)."""
    done = subprocess.run(
        ["qrencode", "-t", "UTF8", "-m", "1", text], capture_output=True, text=True, check=False
    )
    return done.stdout if done.returncode == 0 else "(install qrencode for a QR code)\n"


def _account(state: State, unlocked: bool) -> None:
    if state.root != Path("/"):
        return
    subprocess.run(
        ["usermod", "--expiredate", "" if unlocked else "1", ENROLL_USER],
        check=False,
        capture_output=True,
    )


def _reload_sshd(port: int = 22, timeout: float = 10.0) -> None:
    """sshd re-executes itself on reload and does not listen meanwhile: return once it does
    again, so a client told the window is open can connect at once."""
    subprocess.run(["systemctl", "reload-or-restart", "sshd"], check=False, capture_output=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.2)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
                if s.recv(4).startswith(b"SSH-"):
                    return
        except OSError:
            continue


# -- certificates (TRUST-07, 08, 11..17) ---------------------------------------------------------


@dataclass(frozen=True)
class Binding:
    client_id: str
    client_name: str
    principal: str
    login_pubkey: str
    enrollment_pubkey: str
    user: str
    serial: int = 0


def validate_request(request: Mapping[str, object]) -> tuple[str, str, str, str]:
    """TRUST-07: exactly these fields, Ed25519 keys only."""
    if set(request) != {"client_id", "client_name", "enrollment_pubkey", "login_pubkey"}:
        raise ValueError("bad enrollment request fields")
    cid, name = str(request["client_id"]), str(request["client_name"])
    enroll, login = str(request["enrollment_pubkey"]), str(request["login_pubkey"])
    if not CLIENT_ID.match(cid):
        raise ValueError("client_id must be 32 hex characters")
    if not re.fullmatch(r"[\w .@-]{1,64}", name):
        raise ValueError("client_name must be 1-64 plain characters")
    for key in (enroll, login):
        if not ED25519.match(key):
            raise ValueError("keys must be single-line ssh-ed25519 public keys")
    if enroll.split()[1] == login.split()[1]:
        raise ValueError("enrollment and login keys must differ")
    return cid, name, enroll, login


def bindings(state: State) -> dict[str, Binding]:
    return {
        p.stem: Binding(**json.loads(p.read_text()))
        for p in sorted(state.path("bindings").glob("*.json"))
    }


def _save(state: State, b: Binding) -> None:
    write(state.path("bindings", f"{b.client_id}.json"), json.dumps(b.__dict__))
    _sync(state)


def _sync(state: State) -> None:
    """Principals per account and renewal keys, derived from the bindings alone."""
    current = bindings(state).values()
    principals: dict[str, list[str]] = {}
    for x in current:
        principals.setdefault(x.user, []).append(x.principal)
    for p in state.path("principals").glob("*"):
        if p.name not in principals:
            p.unlink()
    for user, names in principals.items():
        write(state.path("principals", user), "\n".join(sorted(names)) + "\n", 0o644)
    renew = [
        f'restrict,command="/usr/bin/wraithdock-node renew {x.client_id}" {x.enrollment_pubkey}'
        for x in current
    ]
    write(state.path("renew_keys"), "\n".join(renew) + ("\n" if renew else ""), 0o644)
    if unlock.enabled(state.root):  # TRUST-21: every bound manager may unlock the initramfs
        unlock.sync(state.root, [x.login_pubkey for x in current])


def sync(state: State) -> None:
    """The files the bindings imply, rewritten now (remote unlock just turned on, IMG-46)."""
    _sync(state)


def sign(state: State, b: Binding) -> str:
    """TRUST-11: one login certificate for the registered key, by `ssh-keygen -s`."""
    work = state.path("ca", "work")
    work.mkdir(exist_ok=True, mode=0o700)
    pub = work / f"{b.client_id}.pub"
    pub.write_text(b.login_pubkey + "\n")
    subprocess.run(
        [
            "ssh-keygen",
            "-q",
            "-s",
            str(state.path("ca", "user_ca")),
            "-I",
            f"{b.client_id}:{b.serial}",
            "-n",
            b.principal,
            "-V",
            VALIDITY,
            "-z",
            str(b.serial),
            "-O",
            "no-agent-forwarding",
            "-O",
            "no-x11-forwarding",
            "-O",
            "no-port-forwarding",
            str(pub),
        ],
        check=True,
        capture_output=True,
    )
    cert = work / f"{b.client_id}-cert.pub"
    text = cert.read_text().strip()
    pub.unlink()
    cert.unlink()
    return text


def valid_before(cert: str) -> str:
    out = subprocess.run(
        ["ssh-keygen", "-L", "-f", "-"], input=cert, capture_output=True, text=True, check=True
    ).stdout
    m = re.search(r"Valid: from \S+ to (\S+)", out)
    return m[1] if m else ""


def reply(state: State, b: Binding, cert: str, port: int) -> dict[str, object]:
    node = state.node()
    host_key = (state.root / "etc/ssh/ssh_host_ed25519_key.pub").read_text().split()
    return {
        "v": 1,
        "node_id": node["id"],
        "host_pubkey": " ".join(host_key[:2]),
        "principal": b.principal,
        "login_cert": cert,
        "cert_valid_before": valid_before(cert),
        "ssh_port": port,
        "user": b.user,
    } | ({"unlock_host_key": unlock.pin(state.root)} if unlock.enabled(state.root) else {})


def enroll(
    state: State, request: Mapping[str, object], user: str, port: int = 22
) -> dict[str, object]:
    cid, name, enrollment, login = validate_request(request)
    known = bindings(state).get(cid)
    if known and known.login_pubkey != login:
        raise ValueError("this client is bound with another login key; unbind it first")
    b = Binding(
        cid, name, f"wd-{cid[:8]}", login, enrollment, user, (known.serial + 1) if known else 1
    )
    cert = sign(state, b)
    _save(state, b)
    return reply(state, b, cert, port)


def renew(state: State, client_id: str, port: int = 22) -> dict[str, object]:
    """TRUST-13: only for the registered login key, even after the old certificate expired."""
    b = bindings(state).get(client_id)
    if b is None:
        raise LookupError("unknown or revoked binding")
    b = replace(b, serial=b.serial + 1)
    cert = sign(state, b)
    _save(state, b)
    return reply(state, b, cert, port)


def revoke(state: State, client_id: str) -> None:
    """TRUST-16: renewal key and principal gone, login key in the KRL; persists across reboot."""
    b = bindings(state).get(client_id)
    if b is None:
        raise LookupError("unknown binding")
    pub = state.path("ca", "revoked.pub")
    pub.write_text(b.login_pubkey + "\n")
    subprocess.run(
        ["ssh-keygen", "-q", "-k", "-u", "-f", str(state.path("krl")), str(pub)],
        check=True,
        capture_output=True,
    )
    pub.unlink()
    slot = state.path("unlock-slots", client_id)
    if slot.exists():  # TRUST-23: its disk key goes with it
        luks.kill(luks.root_device(state.root), int(slot.read_text()))
        slot.unlink()
    state.path("bindings", f"{client_id}.json").unlink()
    _sync(state)


def remember(state: State, client_id: str, passphrase: str) -> dict[str, object]:
    """TRUST-23: a disk key of this manager's own, in a keyslot of its own, authorised by the
    passphrase the manager has just unlocked with; a key it held before is replaced."""
    if client_id not in bindings(state):
        raise LookupError("unknown or revoked binding")
    if not passphrase or len(passphrase) > 512:
        raise ValueError("no passphrase")
    device = luks.root_device(state.root)
    key = secrets.token_urlsafe(48)
    slot = luks.add(device, passphrase.encode(), key.encode())
    record = state.path("unlock-slots", client_id)
    record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if record.exists():
        luks.kill(device, int(record.read_text()))
    write(record, f"{slot}\n")
    return {"v": 1, "unlock_key": key}


# -- the signing helper's request handling -------------------------------------------------------

ALLOWED = {
    ENROLL_USER: {"enroll"},
    RENEW_USER: {"renew", "revoke-self", "remember-unlock"},
    "root": {"enroll", "renew", "revoke-self", "revoke", "remember-unlock"},
}


def handle(
    state: State, caller: str, request: Mapping[str, object], user: str, port: int = 22
) -> dict[str, object]:
    """Dispatch one helper request; `caller` is the peer's account from SO_PEERCRED."""
    request = dict(request)
    op = str(request.pop("op", ""))
    if op not in ALLOWED.get(caller, set()):
        raise PermissionError(f"{caller} may not {op or 'do that'}")
    if op == "enroll":
        return enroll(state, request, user, port)
    cid = str(request.get("client_id", ""))
    if op == "renew":
        return renew(state, cid, port)
    if op == "remember-unlock":
        return remember(state, cid, str(request.get("passphrase", "")))
    revoke(state, cid)
    return {"v": 1, "revoked": cid}
