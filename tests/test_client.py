"""Client registry, state machine, discovery parsing and binding helpers (PRD-05)."""

from __future__ import annotations

import base64
import contextlib
import random
import sqlite3
from pathlib import Path

import pytest

from wraithdock.client import discovery, machine, registry, ssh

KEY = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + bytes(32)).decode()


@pytest.fixture
def reg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> registry.Registry:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return registry.Registry(tmp_path / "data")


def bound(name: str = "forge") -> registry.Node:
    return registry.Node(
        id="0b1c" * 8,
        name=name,
        host_key=f"ssh-ed25519 {KEY}",
        addresses=["192.0.2.7"],
        user="dev",
        client_id="ab" * 16,
    )


# -- registry (CLI-01..04, AC-6, AC-7) -----------------------------------------------------------


def test_registry_round_trip_and_migrations(reg: registry.Registry, tmp_path: Path) -> None:
    node = bound()
    node.inventory = {"cores": 8}
    reg.save(node)
    assert reg.get("wd-forge") == node
    assert reg.migrate() == len(registry.MIGRATIONS)
    db = sqlite3.connect(tmp_path / "data/registry.db")
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(registry.MIGRATIONS)
    assert oct(reg.keys(node.id).stat().st_mode & 0o777) == "0o700"
    with pytest.raises(ValueError, match="unsafe node name"):
        reg.save(registry.Node(id="x", name="evil; rm -rf"))


def test_ssh_config_is_escaped_and_pins_by_uuid(reg: registry.Registry, tmp_path: Path) -> None:
    reg.save(bound())
    conf, known = registry.render(reg, tmp_path / "run")
    assert "Host wd-forge\n" in conf and f"HostKeyAlias {'0b1c' * 8}" in conf
    assert "StrictHostKeyChecking yes" in conf and "ControlMaster auto" in conf
    assert known == f"{'0b1c' * 8} ssh-ed25519 {KEY}\n"
    evil = bound("evil")
    evil.addresses = ["host\n    ProxyCommand sh"]
    reg.save(evil)
    with pytest.raises(ValueError, match="refusing"):
        registry.render(reg, tmp_path / "run")


def test_include_is_added_once_and_keeps_other_entries(tmp_path: Path) -> None:
    cfg = tmp_path / ".ssh/config"
    cfg.parent.mkdir()
    cfg.write_text("Host other\n  User me\n")
    assert registry.add_include(cfg)
    assert not registry.add_include(cfg)
    text = cfg.read_text()
    assert text.count("Include") == 1 and text.endswith("Host other\n  User me\n")


# -- state machine (CLI-07, 09..12) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "event", "after"),
    [
        ("unknown", "probe", "probing"),
        ("probing", "ok", "online"),
        ("probing", "unreachable", "offline"),
        ("probing", "auth", "auth-failed"),
        ("probing", "host-key", "host-key-mismatch"),
        ("probing", "skew", "clock-skew"),
        ("online", "disconnect", "disconnected"),
        ("disconnected", "reconnect", "unknown"),
        ("offline", "probe", "probing"),
        ("host-key-mismatch", "reconnect", "host-key-mismatch"),
    ],
)
def test_legal_transitions(state: str, event: str, after: str) -> None:
    assert machine.step(state, event) == after


@pytest.mark.parametrize(
    ("state", "event"),
    [
        ("disconnected", "probe"),
        ("online", "ok"),
        ("host-key-mismatch", "probe"),
        ("probing", "probe"),
        ("disconnected", "disconnect"),
        ("unknown", "ok"),
    ],
)
def test_illegal_transitions(state: str, event: str) -> None:
    with pytest.raises(machine.IllegalTransition):
        machine.step(state, event)


def test_every_state_and_event_pair_is_decided() -> None:
    for state in machine.STATES:
        for event in machine.EVENTS:
            with contextlib.suppress(machine.IllegalTransition):
                assert machine.step(state, event) in machine.STATES
    assert not machine.wants_probe("disconnected") and machine.wants_probe("offline")


def test_backoff_is_jittered_and_capped() -> None:
    rng = random.Random(7)  # noqa: S311 - a seeded fake, not a secret
    delays = [machine.backoff(n, rng) for n in range(12)]
    assert all(0 <= d <= 60 for d in delays) and max(delays[:2]) <= 2


def test_generation_change_ends_sessions() -> None:
    old = {"boot": "b1", "displays": {"100": "i1", "101": "i2"}}
    assert machine.ended_sessions(old, {"boot": "b1", "displays": {"100": "i1", "101": "i3"}}) == [
        "101"
    ]
    assert machine.ended_sessions(old, {"boot": "b2", "displays": {}}) == ["100", "101"]
    assert machine.ended_sessions({}, old) == []


# -- discovery (CLI-05) --------------------------------------------------------------------------


def test_avahi_output_is_untrusted() -> None:
    uid = "123e4567-e89b-12d3-a456-426614174000"
    good = (
        f"=;eth0;IPv4;wd-forge;_wraithdock._tcp;local;wd-forge.local;192.0.2.7;22;"
        f'"id={uid}" "name=WD-Forge;x" "enroll=1" "evil=1" "cpu=\\101"'
    )
    bad = '=;eth0;IPv4;x;_wraithdock._tcp;local;x.local;192.0.2.8;22;"id=../../etc"'
    found = discovery.parse("\n".join([good, bad, "garbage", good]))
    assert len(found) == 1
    s = found[0]
    assert (s.id, s.name, s.address, s.port) == (uid, "wd-forgex", "192.0.2.7", 22)
    assert "evil" not in s.txt and s.txt["enroll"] == "1" and s.txt["cpu"] == "e"


# -- binding helpers (TRUST-06, 14; CLI-15, 17) --------------------------------------------------


def test_pair_uri_and_fingerprint() -> None:
    invite = ssh.parse_uri(f"wraithdock://pair?v=1&id=u1&h=wd-forge&p=2222&hk={KEY}&t=tok")
    assert (invite.node_id, invite.host, invite.port, invite.host_key) == (
        "u1",
        "wd-forge",
        2222,
        KEY,
    )
    assert ssh.fingerprint(KEY).startswith("SHA256:") and "=" not in ssh.fingerprint(KEY)
    with pytest.raises(ValueError):
        ssh.parse_uri("https://pair?v=1")


def test_ssh_errors_map_to_states() -> None:
    assert ssh.classify("Host key verification failed.") == "host-key"
    assert ssh.classify("Permission denied (publickey).") == "auth"
    assert ssh.classify("ssh: connect to host x port 22: No route to host") == "unreachable"


def test_renewal_after_half_the_validity() -> None:
    import time

    expiry = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 20 * 3600))
    assert not ssh.renewal_due(expiry)
    soon = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 3 * 3600))
    assert ssh.renewal_due(soon) and ssh.renewal_due("")


def test_launchers_follow_apps_and_state(tmp_path: Path) -> None:
    from wraithdock.client import service

    node = registry.Node(id="n1", name="hawk", client_id="c", state="online")
    apps = [
        {"id": "org.gnome.gedit.desktop", "name": "Text Editor"},
        {"id": "x;rm -rf ~", "name": "Evil\nExec=boom"},
    ]
    assert service.write_launchers(node, apps, tmp_path) == 2
    texts = {p.name: p.read_text() for p in tmp_path.iterdir()}
    assert "wraithdock-hawk-org.gnome.gedit.desktop" in texts and len(texts) == 2
    evil = texts["wraithdock-hawk-xrm-rf.desktop"].splitlines()
    assert [line for line in evil if line.startswith("Exec=")] == [
        "Exec=wraithdock run hawk --gui --app xrm-rf"
    ]
    node.state = "offline"
    service.write_launchers(node, apps[:1], tmp_path)
    (only,) = tmp_path.iterdir()
    assert "(offline)" in only.read_text() and "network-offline" in only.read_text()
