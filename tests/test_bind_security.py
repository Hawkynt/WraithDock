"""The client's bind and unbind paths against a hostile network or node (PRD-04 TRUST-06,
TRUST-17, TRUST-19; docs/security-review.md findings 1 to 4)."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from wraithdock.client import cli, discovery, registry, ssh

KEY = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + bytes(32)).decode()
OTHER = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + bytes([1]) * 32).decode()
NODE_ID = "0b1c0b1c-0b1c-4b1c-8b1c-0b1c0b1c0b1c"


@pytest.fixture(autouse=True)
def private_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))


@pytest.fixture
def spoofed(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The network answers with OTHER's key; enrolling would be the failure."""
    enrolled: list[object] = []
    monkeypatch.setattr(discovery, "browse", lambda: [])
    monkeypatch.setattr(ssh, "scan", lambda host, port: OTHER)

    def enroll(*args: object) -> dict[str, object]:
        enrolled.append(args)
        return {}

    monkeypatch.setattr(ssh, "enroll", enroll)
    return enrolled


def test_a_given_fingerprint_is_compared_even_with_yes(spoofed: list[object]) -> None:
    real = ssh.fingerprint(KEY)
    assert cli.main(["bind", "192.0.2.7", "--yes", "--fingerprint", real]) == ssh.EXIT_HOSTKEY
    assert cli.main(["bind", "192.0.2.7", "--fingerprint", real]) == ssh.EXIT_HOSTKEY
    assert spoofed == []


def test_yes_alone_never_pins_an_unseen_key(spoofed: list[object]) -> None:
    assert cli.main(["bind", "192.0.2.7", "--yes"]) == ssh.EXIT_USAGE
    assert spoofed == []


def reply(node_id: str, key: str = KEY) -> dict[str, object]:
    return {"node_id": node_id, "host_pubkey": f"ssh-ed25519 {key}", "ssh_port": 22}


def pending(reg: registry.Registry, client_id: str) -> Path:
    keys = reg.keys(f"pending-{client_id}")
    (keys / "login").write_text("new login key")
    return keys


@pytest.mark.parametrize(
    "hostile", ["x\nExec=sh -c id\nX-a=", "../../../..", "/etc", "", "not-a-uuid"]
)
def test_a_node_id_that_is_not_a_uuid_is_refused_before_any_file_moves(
    hostile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ssh, "store_cert", lambda *a: None)
    reg, client_id = registry.Registry(), "ab" * 16
    keys = pending(reg, client_id)
    with pytest.raises(cli.Refused):
        cli.register(reg, client_id, keys, reply(hostile), "192.0.2.7", "forge")
    assert list(reg.nodes()) == [] and (keys / "login").exists()


def test_a_node_cannot_take_over_another_nodes_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ssh, "store_cert", lambda *a: None)
    reg = registry.Registry()
    reg.save(registry.Node(id=NODE_ID, name="forge", host_key=f"ssh-ed25519 {KEY}",
                           addresses=["192.0.2.7"], client_id="cd" * 16))  # fmt: skip
    (reg.keys(NODE_ID) / "login").write_text("the real node's login key")
    client_id = "ab" * 16
    keys = pending(reg, client_id)
    with pytest.raises(cli.Refused):  # same id, another host key (TRUST-19)
        cli.register(reg, client_id, keys, reply(NODE_ID, OTHER), "192.0.2.66", "evil")
    with pytest.raises(cli.Refused):  # not the node the invitation named
        cli.register(reg, client_id, keys, reply(NODE_ID), "192.0.2.66", "evil",
                     expected="11111111-2222-4333-8444-555555555555")  # fmt: skip
    assert (reg.keys(NODE_ID) / "login").read_text() == "the real node's login key"
    assert reg.get(NODE_ID).addresses == ["192.0.2.7"]


def test_the_registry_refuses_ids_that_are_not_plain_names() -> None:
    reg = registry.Registry()
    for hostile in ("../..", "/etc", "a/b", "x\ny", ".hidden", ""):
        with pytest.raises(ValueError):
            reg.keys(hostile)
        with pytest.raises(ValueError):
            reg.save(registry.Node(id=hostile, name="forge"))


def test_a_pending_revocation_keeps_its_key_and_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TRUST-17: the enrollment key is the only credential `revoke-self` accepts, so it stays
    until the node has confirmed; the client service retries."""
    from wraithdock.client import service

    reg = registry.Registry()
    node = registry.Node(id=NODE_ID, name="forge", host_key=f"ssh-ed25519 {KEY}",
                         addresses=["192.0.2.7"], client_id="cd" * 16)  # fmt: skip
    reg.save(node)
    for name in ("enrollment", "enrollment.pub", "login", "login.pub", "login-cert.pub"):
        (reg.keys(NODE_ID) / name).write_text(name)
    monkeypatch.setattr(service, "remove_launchers", lambda n: None)
    online: list[bool] = [False]
    monkeypatch.setattr(ssh, "revoke_self", lambda _r, _n: online[0])
    assert cli.main(["unbind", "forge"]) == 0
    kept = sorted(p.name for p in (reg.base / "keys" / NODE_ID).iterdir())
    assert kept == ["enrollment", "enrollment.pub"]
    left = reg.get(NODE_ID)
    assert left.pending_revocation == 1 and not left.bound
    assert "forge" not in (registry.config_home() / "ssh_config").read_text()

    svc = service.Service.__new__(service.Service)
    svc.due, svc.attempts = {}, {}
    svc.revoke_pending(reg, now=0.0)  # still offline
    assert reg.get(NODE_ID).pending_revocation == 1
    online[0] = True
    svc.revoke_pending(reg, now=10_000.0)
    assert list(reg.nodes()) == [] and not (reg.base / "keys" / NODE_ID).exists()


def test_the_key_scan_rides_out_an_sshd_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opening the pairing window reloads sshd; a scan in that moment finds nobody listening."""
    import subprocess
    from unittest import mock

    answers = iter(["", f"node ssh-ed25519 {KEY}\n"])
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: mock.Mock(stdout=next(answers), stderr="")
    )
    assert ssh.scan("192.0.2.7", 22, pause=0) == KEY


def test_a_failed_key_scan_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    """The node's name not resolving and sshd not answering need different fixes."""
    import subprocess
    from unittest import mock

    err = "# wd-node.local:22 SSH-2.0\nwd-node.local: Name or service not known\n"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: mock.Mock(stdout="", stderr=err))
    with pytest.raises(ConnectionError, match="Name or service not known"):
        ssh.scan("wd-node.local", 22, attempts=2, pause=0)


def test_a_discovered_name_binds_through_the_address_avahi_reported(
    spoofed: list[object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`bind wd-node.local` uses the address discovery saw: the system's own .local lookup can be
    refused to ssh-keyscan (Ubuntu's AppArmor profile for it denies the Avahi socket)."""
    seen: list[str] = []
    found = discovery.Seen(NODE_ID, "wd-node", "192.0.2.9", 22)
    monkeypatch.setattr(discovery, "browse", lambda: [found])

    def scan(host: str, port: int) -> str:
        seen.append(host)
        return OTHER

    monkeypatch.setattr(ssh, "scan", scan)
    real = ssh.fingerprint(KEY)
    for name in ("wd-node", "wd-node.local", "WD-Node.local"):
        assert cli.main(["bind", name, "--fingerprint", real]) == ssh.EXIT_HOSTKEY
    assert seen == ["192.0.2.9"] * 3 and spoofed == []
    assert cli.main(["bind", "other.local", "--fingerprint", real]) == ssh.EXIT_HOSTKEY
    assert seen[-1] == "other.local"


def test_a_node_bound_through_discovery_is_followed_by_its_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The registry keeps the name the user bound by, not the address the bind went through,
    so the client follows the node when its address changes (PRD-05 AC-4)."""
    found = discovery.Seen(NODE_ID, "wd-node", "192.0.2.9", 22)
    monkeypatch.setattr(discovery, "browse", lambda: [found])
    monkeypatch.setattr(ssh, "scan", lambda host, port: KEY)
    stored: list[tuple[str, str]] = []

    def register(reg: object, cid: str, keys: object, reply: object, host: str, name: str,
                 expected: str = "") -> registry.Node:  # fmt: skip
        stored.append((host, name))
        raise cli.Refused("stop here")

    monkeypatch.setattr(cli, "register", register)
    monkeypatch.setattr(ssh, "enroll", lambda *a: {"host_pubkey": f"ssh-ed25519 {KEY}"})
    monkeypatch.setattr(ssh, "keygen", lambda path, comment: "ssh-ed25519 AAAA x")
    for typed in ("wd-node", "wd-node.local"):
        cli.main(["bind", typed, "--fingerprint", ssh.fingerprint(KEY), "--code-fd", "0"])
    assert stored == [("wd-node.local", "wd-node"), ("wd-node.local", "wd-node")]
