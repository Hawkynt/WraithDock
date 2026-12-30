"""Client registry, state machine, discovery parsing and binding helpers (PRD-05)."""

from __future__ import annotations

import base64
import contextlib
import getpass
import json
import random
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from wraithdock.client import (
    attachments,
    cli,
    discovery,
    machine,
    registry,
    service,
    ssh,
    status,
)
from wraithdock.common.records import RecordError


@pytest.fixture(autouse=True)
def private_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads or writes the developer's own registry, settings or launchers."""
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))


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
        ("probing", "locked", "locked"),
        ("locked", "probe", "probing"),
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

    def expiring_in(days: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + days * 86400))

    assert not ssh.renewal_due(expiring_in(50))  # TRUST-11: 90 days, renewed after 45
    assert ssh.renewal_due(expiring_in(40)) and ssh.renewal_due("")
    assert ssh.renewal_due(expiring_in(0.8))  # a 24-hour certificate of before: renewed at once


def test_client_and_node_agree_on_the_validity() -> None:
    from wraithdock.node import trust

    assert ssh.VALIDITY_DAYS == 90
    assert trust.VALIDITY.endswith(f"+{ssh.VALIDITY_DAYS}d")


def test_launchers_carry_only_the_uuid_and_follow_state(tmp_path: Path) -> None:
    from wraithdock.client import service

    node = registry.Node(id="0b6f", name="hawk", client_id="c", state="online")
    favs = [{"id": "org.gnome.gedit.desktop", "name": "Text Editor"},
            {"id": "x;rm -rf ~ %f", "name": "Evil\nExec=boom %f"}]  # fmt: skip
    (tmp_path / "wraithdock-node-0b6f-mine.desktop").write_text("[Desktop Entry]\nName=mine\n")
    assert service.write_launchers(node, favs, tmp_path) == 3
    main = (tmp_path / "wraithdock-node-0b6f.desktop").read_text().splitlines()
    assert "Exec=wraithdock-ui --apps 0b6f" in main and service.MANAGED in main  # the app picker
    assert "Comment=Apps on hawk" in main
    evil = (tmp_path / "wraithdock-node-0b6f-xrm-rff.desktop").read_text().splitlines()
    assert [x for x in evil if x.startswith("Exec=")] == [
        "Exec=wraithdock run --node-id 0b6f --app xrm-rff"
    ]
    assert "Name=EvilExec=boom %%f on hawk" in evil
    node.state = "offline"
    service.write_launchers(node, favs[:1], tmp_path)
    assert "Icon=network-offline" in (tmp_path / "wraithdock-node-0b6f.desktop").read_text()
    assert not (tmp_path / "wraithdock-node-0b6f-xrm-rff.desktop").exists()
    node.state = "auth-failed"
    service.write_launchers(node, [], tmp_path)
    assert "Icon=dialog-warning" in (tmp_path / "wraithdock-node-0b6f.desktop").read_text()
    service.remove_launchers(node, tmp_path)
    left = [p.name for p in tmp_path.glob("wraithdock-*")]
    assert left == ["wraithdock-node-0b6f-mine.desktop"]  # DESK-11: only files we manage


def test_registry_migrates_to_favourites(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "registry.db")
    db.execute(registry.MIGRATIONS[0])
    db.execute("INSERT INTO nodes (id, name) VALUES ('n', 'old')")
    db.execute("PRAGMA user_version = 1")
    db.commit()
    reg = registry.Registry(tmp_path)
    assert reg.get("old").favourites == []
    assert int(reg.db.execute("PRAGMA user_version").fetchone()[0]) == len(registry.MIGRATIONS)


def test_service_answers_cli_verbs_as_json_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import socket
    import threading

    from wraithdock.client import service

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    registry.Registry().save(registry.Node(id="n1", name="hawk"))
    ours, theirs = socket.socketpair()
    threading.Thread(target=service.Service().handle, args=(theirs,), daemon=True).start()
    ours.sendall(b'{"verb": ["nodes"]}\n')
    reply = json.loads(ours.makefile().readline())
    assert reply["code"] == 0 and json.loads(reply["output"])[0]["name"] == "hawk"
    ours.close()


def test_settings_round_trip_and_switch_launchers_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wraithdock.client import service, settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert settings.load() == settings.Settings()
    settings.save(settings.Settings(menu_entries=False, retry_cap=30))
    assert settings.load().retry_cap == 30
    node = registry.Node(id="n9", name="hawk", client_id="c", state="online")
    assert service.write_launchers(node, [], tmp_path / "apps") == 0
    (tmp_path / "cfg/wraithdock/settings.json").write_text('{"v": 1, "retry_cap": "x"}')
    assert settings.load().retry_cap == 60  # a wrong type falls back, never crashes


def test_launchers_go_on_the_desktop_except_on_gnome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PRD-06 open question 2: menu-only is GNOME's default, it needs an extension for icons."""
    from wraithdock.client import settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    for desktop, icons in (("tileWin", True), ("KDE", True), ("XFCE", True),
                           ("ubuntu:GNOME", False), ("GNOME", False)):  # fmt: skip
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        assert settings.load().desktop_icons is icons, desktop
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "tileWin")
    settings.save(settings.Settings(desktop_icons=False))
    assert settings.load().desktop_icons is False  # what the user chose wins


def test_a_desktop_copy_is_executable_so_desktops_launch_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tileWin, KDE and Xfce start a .desktop file on the desktop only when it is executable."""
    from wraithdock.client import service

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "tileWin")
    apps, desk = tmp_path / "apps", tmp_path / "Desktop"
    desk.mkdir()
    monkeypatch.setattr(service, "APPS", apps)
    monkeypatch.setattr(service, "desktop_dir", lambda: desk)
    node = registry.Node(id="n7", name="anvil", client_id="c", state="online")
    assert service.write_launchers(node, [], apps) == 1
    copy = desk / "wraithdock-node-n7.desktop"
    assert copy.read_text() == (apps / copy.name).read_text()
    assert copy.stat().st_mode & 0o111 == 0o111


def test_a_long_app_list_arrives_and_other_replies_stay_small(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """43 apps with their icons were 470 KB on a real stick: more than a control reply may be."""
    icon = "A" * 11_000
    big = json.dumps({"v": 1, "apps": [{"id": f"a{i}.desktop", "name": f"App {i}",
                                         "icon_png": icon} for i in range(43)]})  # fmt: skip

    def fake(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, big, "")

    monkeypatch.setattr(subprocess, "run", fake)
    assert len(ssh.rpc(bound(), "apps", limit=ssh.APPS_LIMIT)["apps"]) == 43  # type: ignore[arg-type]
    with pytest.raises(RecordError):
        ssh.rpc(bound(), "sessions")


def test_alias_does_not_double_the_prefix() -> None:
    assert registry.Node(id="1", name="wd-hawk-test").alias == "wd-hawk-test"
    assert registry.Node(id="2", name="forge").alias == "wd-forge"


def test_embedded_terminal_greys_out_exactly_while_the_bridge_says_offline() -> None:
    from wraithdock.client import vte

    assert vte.offline("forge (offline)") and not vte.offline("forge")
    assert vte.grey(1.0, 0.0, 0.0) == pytest.approx((0.2126 * 0.6,) * 3)
    assert vte.grey(1.0, 1.0, 1.0)[0] < 1.0  # dimmed, not merely grey


def test_every_verb_with_a_node_parses_without_node_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """`bind <address>` has a node argument but no --node-id; main must not assume one."""
    seen: list[str] = []

    def bind(args: object, reg: object) -> int:
        seen.append(getattr(args, "node"))  # noqa: B009 - args is an argparse namespace
        return 0

    monkeypatch.setattr(cli, "bind", bind)
    assert cli.main(["bind", "wd-node.local", "--fingerprint", "SHA256:x"]) == 0
    assert seen == ["wd-node.local"]


def test_update_and_workloads_run_on_the_node_in_an_interactive_sudo() -> None:
    """PROF-09..11, PROF-15: `wraithdock update <node> --agents`, `wraithdock workloads <node>`."""
    p = cli.parser()
    assert p.parse_args(["update", "forge", "--agents"]).what == "agents"
    assert p.parse_args(["update", "forge"]).what == "all"
    with pytest.raises(SystemExit):
        p.parse_args(["update", "forge", "--agents", "--system"])
    assert cli.update_command("system") == ["sudo", "wraithdock-node", "update", "--system"]
    args = p.parse_args(["workloads", "forge", "add", "rust", "go"])
    assert cli.workloads_command(args.action, args.names) == [
        "sudo", "wraithdock-node", "workloads", "add", "--", "rust", "go"
    ]  # fmt: skip
    assert cli.workloads_command("list", []) == ["wraithdock-node", "workloads", "list"]
    for hostile in ("rust;reboot", "$(id)", "-rf", "a b"):
        with pytest.raises(ValueError):
            cli.workloads_command("add", [hostile])


def test_offline_unbind_removes_only_ours_and_reports_the_pending_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """README acceptance: unbind drops the alias and launchers, keeps unrelated user files, and
    an offline unbind says that the revocation is pending (TRUST-17, DESK-11)."""
    from wraithdock.client import service

    reg = registry.Registry()
    node = bound()
    reg.save(node)
    reg.keys(node.id).mkdir(parents=True, exist_ok=True)
    apps = tmp_path / "apps"
    service.write_launchers(registry.Node(**{**vars(node), "state": "online"}), [], apps)
    (apps / "wraithdock-node-0b1c-mine.desktop").write_text("[Desktop Entry]\nName=mine\n")
    (apps / "unrelated.desktop").write_text("[Desktop Entry]\nName=other\n")
    registry.write_config(reg, ssh.runtime_dir())
    assert "forge" in (registry.config_home() / "ssh_config").read_text()
    remove = service.remove_launchers
    monkeypatch.setattr(service, "remove_launchers", lambda n: remove(n, apps))
    monkeypatch.setattr(ssh, "revoke_self", lambda _reg, _node: False)  # the node is offline
    assert cli.main(["unbind", "forge"]) == 0
    assert "revocation pending" in capsys.readouterr().out
    assert sorted(p.name for p in apps.glob("*.desktop")) == [
        "unrelated.desktop", "wraithdock-node-0b1c-mine.desktop"
    ]  # fmt: skip
    assert list((reg.base / "keys" / node.id).iterdir()) == []  # only an enrollment key stays
    assert reg.get(node.id).pending_revocation == 1
    assert "forge" not in (registry.config_home() / "ssh_config").read_text()


def test_a_probe_left_behind_by_a_dead_process_is_taken_up_again(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client service killed mid-probe leaves `probing` in the registry; nobody holds the
    probe lock any more, so the next probe runs instead of waiting for one that never ends."""
    node = bound()
    node.state = "probing"
    reg.save(node)
    monkeypatch.setattr(ssh, "renewal_due", lambda _expiry: False)
    monkeypatch.setattr(ssh, "rpc", lambda _node, op: {"boot": "b1"} if op == "generation" else {})
    assert cli.probe(reg, node) == 0
    assert node.state == "online"


def test_a_running_probe_is_not_doubled(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = bound()
    reg.save(node)
    calls: list[str] = []

    def rpc(_node: registry.Node, op: str) -> dict[str, object]:
        calls.append(op)
        if op == "generation":
            assert cli.probe(reg, registry.Node(**{**node.__dict__})) == 0  # a second prober
        return {"boot": "b1"} if op == "generation" else {}

    monkeypatch.setattr(ssh, "renewal_due", lambda _expiry: False)
    monkeypatch.setattr(ssh, "rpc", rpc)
    assert cli.probe(reg, node) == 0
    assert calls.count("generation") == 1


def test_add_gives_a_known_node_an_address_mdns_does_not_reach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-14: a pre-bound node on another subnet keeps its binding and gains the address."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    node = registry.Node(id="n1", name="wd-anvil", addresses=["wd-anvil.local"], client_id="c1",
                         user="dev", host_key="ssh-ed25519 AAAAC3Nza")  # fmt: skip
    registry.Registry().save(node)
    assert cli.main(["add", "192.168.0.131:2222", "--node", "wd-anvil"]) == 0
    conf = (tmp_path / "config/wraithdock/ssh_config").read_text()  # what ssh connects with
    assert "HostName 192.168.0.131\n    Port 2222\n" in conf
    nodes = list(registry.Registry().nodes())
    assert len(nodes) == 1 and nodes[0].bound
    assert nodes[0].addresses == ["192.168.0.131", "wd-anvil.local"] and nodes[0].port == 2222
    assert cli.main(["add", "192.168.0.131", "--node", "wd-anvil"]) == 0  # no duplicate
    assert registry.Registry().get("wd-anvil").addresses == ["192.168.0.131", "wd-anvil.local"]
    assert cli.main(["add", "10.0.0.9", "--node", "nobody"]) == 2


def test_add_finds_a_known_node_by_its_host_key_from_an_ip_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-14: the user knows an address or a name; the host key tells which node it is."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    key = "AAAAC3NzaC1lZDI1NTE5AAAAIOnode"
    known = registry.Node(
        id="n1", name="wd-anvil", addresses=["wd-anvil.local"], client_id="c1",
        host_key=f"ssh-ed25519 {key}",
    )  # fmt: skip
    registry.Registry().save(known)
    monkeypatch.setattr(cli, "resolve_host", lambda host: "192.168.0.131")
    monkeypatch.setattr(ssh, "scan", lambda host, port, attempts=3: key)
    assert cli.main(["add", "192.168.0.131"]) == 0
    nodes = list(registry.Registry().nodes())
    assert len(nodes) == 1 and nodes[0].bound
    assert nodes[0].addresses == ["192.168.0.131", "wd-anvil.local"]
    assert cli.main(["add", "wd-anvil"]) == 0  # the name alone: resolved, same node
    assert registry.Registry().get("wd-anvil").addresses == [
        "192.168.0.131", "wd-anvil", "wd-anvil.local"
    ]  # fmt: skip
    monkeypatch.setattr(ssh, "scan", lambda host, port, attempts=3: "AAAAother")
    assert cli.main(["add", "forge"]) == 0  # a node not met before: ready to bind
    fresh = registry.Registry().get("forge")
    assert not fresh.bound and fresh.addresses == ["192.168.0.131", "forge"]


def test_a_bare_name_is_tried_as_local_when_it_does_not_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    asked: list[str] = []

    def lookup(host: str, *_: object, **__: object) -> list[tuple[object, ...]]:
        asked.append(host)
        if host != "wd-anvil.local":
            raise socket.gaierror("no")
        return [(socket.AF_INET, 0, 0, "", ("192.168.0.131", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    assert cli.resolve_host("wd-anvil") == "192.168.0.131" and asked == [
        "wd-anvil",
        "wd-anvil.local",
    ]
    with pytest.raises(LookupError, match="nobody"):
        cli.resolve_host("nobody")


# -- remote unlock (IMG-32, TRUST-21, TRUST-23) -------------------------------------------------

UNLOCK_KEY = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + bytes(range(32))).decode()


def test_the_unlock_pin_comes_with_every_certificate_and_only_a_real_key(
    reg: registry.Registry,
) -> None:
    node = bound()
    reply: dict[str, object] = {
        "login_cert": "cert",
        "unlock_host_key": f"ssh-ed25519 {UNLOCK_KEY}",
    }
    ssh.store_cert(reg, node, reply)
    pin = reg.keys(node.id) / ssh.UNLOCK_PIN
    assert pin.read_text() == f"ssh-ed25519 {UNLOCK_KEY}\n"
    ssh.store_cert(reg, node, {"login_cert": "cert", "unlock_host_key": "ssh-rsa AAAA\nevil"})
    assert pin.read_text() == f"ssh-ed25519 {UNLOCK_KEY}\n"  # kept, not overwritten


def test_a_node_in_its_initramfs_is_locked_not_a_host_key_mismatch(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropbear answers with the pinned unlock key: TRUST-19's alarm is for any other key."""
    node = bound()
    reg.save(node)
    (reg.keys(node.id) / ssh.UNLOCK_PIN).write_text(f"ssh-ed25519 {UNLOCK_KEY}\n")
    monkeypatch.setattr(ssh, "renewal_due", lambda _expiry: False)

    def refused(_node: registry.Node, _op: str) -> dict[str, object]:
        raise ConnectionError("host-key", "Host key verification failed.")

    monkeypatch.setattr(ssh, "rpc", refused)
    scans: list[list[str]] = []

    def keyscan(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        scans.append(argv)
        return subprocess.CompletedProcess(argv, 0, f"192.0.2.7 ssh-ed25519 {answer}\n", "")

    monkeypatch.setattr(subprocess, "run", keyscan)
    answer = UNLOCK_KEY
    cli.probe(reg, node)
    assert node.state == "locked" and scans[0][0] == "ssh-keyscan"
    node.state = "unknown"
    answer = KEY  # some other key: the alarm, as before
    cli.probe(reg, node)
    assert node.state == "host-key-mismatch"


def test_unlock_uses_the_remembered_disk_key_unless_asked_to_type(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = bound()
    reg.save(node)
    sent: list[bytes] = []

    def unlock(_r: registry.Registry, _n: registry.Node, _h: list[str], phrase: bytes,
               _p: int = 22) -> int:  # fmt: skip
        sent.append(phrase)
        return 0

    monkeypatch.setattr(cli, "unlock", unlock)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: "typed")
    (reg.keys(node.id) / ssh.UNLOCK_KEY).write_text("remembered-key")
    monkeypatch.setattr(registry, "Registry", lambda: reg)
    assert cli.main(["unlock", "forge"]) == 0
    assert cli.main(["unlock", "forge", "--ask"]) == 0
    assert sent == [b"remembered-key", b"typed"]


@pytest.mark.parametrize(("disk", "code"), [("accept", 0), ("reject", cli.UNLOCK_REJECTED)])
def test_unlock_says_unlocked_only_when_the_node_stops_asking(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, disk: str, code: int
) -> None:
    """IMG-48: the agent exits 0 once it passed the answer on, right or wrong. A node that took
    it leaves its initramfs and the next connection ends; one that refused it asks again."""
    node = bound()
    reg.save(node)
    calls, got = tmp_path / "calls", tmp_path / "got"
    fake = tmp_path / "ssh"
    fake.write_text(
        "#!/bin/sh\n"
        f"n=$(cat {calls} 2>/dev/null || echo 0); echo $((n + 1)) >{calls}\n"
        f'if [ "$n" -eq 0 ] || [ "{disk}" = reject ]; then\n'
        "  printf 'Please enter passphrase for disk forge: '\n"
        f'  read -r line; [ "$n" -eq 0 ] && printf %s "$line" >{got}\n'
        "  exit 0\n"
        "fi\n"
        "echo 'WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!'\n"  # the booted system's
        "echo 'Password authentication is disabled to avoid man-in-the-middle attacks.'\n"
        "exit 255\n"  # the initramfs and its SSH server are gone
    )
    fake.chmod(0o755)
    monkeypatch.setattr(cli, "unlock_argv", lambda *_a: [str(fake)])
    assert cli.unlock(reg, node, ["192.0.2.7"], b"xydox 1404", settle=0) == code
    assert got.read_bytes() == b"xydox 1404"
    assert calls.read_text().strip() == "2"  # answered once, then only looked


def test_a_node_that_does_not_answer_in_time_is_offline_not_a_crash(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A node rebooting mid-call: the ssh timeout is an unreachable node (#199)."""
    node = bound()
    reg.save(node)

    def hang(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, float(str(kw.get("timeout", 1))))

    monkeypatch.setattr(subprocess, "run", hang)
    node.cert_expiry = "2000-01-01T00:00:00"  # due: the renewal times out first
    assert cli.probe(reg, node) == ssh.EXIT_OFFLINE
    assert node.state == "offline" and "timed out" in node.last_error
    node.cert_expiry = ""
    monkeypatch.setattr(ssh, "renewal_due", lambda _expiry: False)
    node.state = "unknown"
    assert cli.probe(reg, node) == ssh.EXIT_OFFLINE and node.state == "offline"


def test_a_refused_disk_key_says_what_the_node_answered(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = bound()
    reg.save(node)

    def ssh_run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(argv, 1, b"", b"refused: no free LUKS keyslot\n")

    monkeypatch.setattr(subprocess, "run", ssh_run)
    with pytest.raises(ConnectionError) as caught:
        ssh.remember_unlock(reg, node, b"phrase")
    assert caught.value.args == ("unreachable", "refused: no free LUKS keyslot")


def test_the_service_unlocks_a_locked_node_with_its_key_once_at_a_time(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = bound()
    reg.save(node)
    svc = service.Service()
    assert not svc.auto_unlock(reg, node)  # no disk key remembered: nothing to send
    (reg.keys(node.id) / ssh.UNLOCK_KEY).write_text("k\n")
    gate, sent = threading.Event(), []

    def unlock(_r: registry.Registry, _n: registry.Node, hosts: list[str], phrase: bytes,
               _p: int = 22) -> int:  # fmt: skip
        gate.wait(5)
        sent.append((hosts, phrase))
        return 0

    monkeypatch.setattr(cli, "unlock", unlock)
    assert svc.auto_unlock(reg, node)
    assert not svc.auto_unlock(reg, node)  # one at a time
    gate.set()
    for _ in range(100):
        if not svc.unlocking:
            break
        time.sleep(0.01)
    assert sent == [(["192.0.2.7"], b"k")] and not svc.unlocking


def test_configure_opens_the_wizard_on_the_node_as_this_user() -> None:
    argv = cli.configure_argv("0b6f-node")
    assert argv[-3:] == ["wizard", "--node", "0b6f-node"]  # IMG-45: no pkexec, no root
    assert "pkexec" not in argv and "sudo" not in argv


def test_a_change_sends_the_sudo_password_then_the_request_on_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, argv = tmp_path / "stdin", tmp_path / "argv"

    def fake(node: object, *remote: str, **_: object) -> list[str]:
        argv.write_text(" ".join(remote))
        return ["sh", "-c", f"cat > {seen}; echo '==> done'"]

    monkeypatch.setattr(ssh, "ssh_argv", fake)
    lines: list[str] = []
    node = registry.Node(id="n", name="forge")
    assert ssh.change(node, b"pw", b"REQUEST", lines.append) == 0
    assert seen.read_bytes() == b"pw\nREQUEST" and lines == ["==> done"]
    # IMG-46, TRUST-09: no cached sudo, and an empty prompt that survives ssh joining argv
    assert argv.read_text() == "exec sudo -k -S --prompt= wraithdock-node config apply"
    monkeypatch.setattr(ssh, "ssh_argv", lambda *_a, **_k: ["sh", "-c", "read p; test $p = ok"])
    assert ssh.may_change(node, b"ok") and not ssh.may_change(node, b"bad")


def test_the_client_s_own_node_commands_replace_the_login_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NODE-22: sshd starts a command under the user's login shell; with `exec` the command takes
    the shell's place, so no shell is left waiting on the node once the session is gone."""
    seen: list[str] = []

    def fake(node: object, *remote: str, **_: object) -> list[str]:
        seen.append(" ".join(remote))
        return ["sh", "-c", "echo '{}'"]

    monkeypatch.setattr(ssh, "ssh_argv", fake)
    node = registry.Node(id="n", name="forge")
    ssh.rpc(node, "sessions")
    ssh.profile(node)
    ssh.may_change(node, b"pw")
    status.spawn(node).wait(timeout=10)
    assert seen == [
        "exec wraithdock-node rpc",
        "exec wraithdock-node config show",
        "exec sudo -k -S --prompt= true",
        "exec wraithdock-node desktop --follow",
    ]


def test_exec_leaves_no_shell_behind() -> None:
    """NODE-22: what the login shell gets runs in the shell's own process."""
    argv = ssh.node_argv(registry.Node(id="n", name="forge"), "sleep", "30")
    shell = subprocess.Popen(["sh", "-c", " ".join(argv[argv.index("exec") :])])
    try:
        deadline = time.monotonic() + 5
        while Path(f"/proc/{shell.pid}/cmdline").read_bytes() != b"sleep\x0030\x00":
            assert time.monotonic() < deadline, "the shell stayed and waits for its command"
            time.sleep(0.02)
    finally:
        shell.kill()
        shell.wait()


def test_each_request_keeps_its_own_output_while_others_run() -> None:
    """The service answers requests on threads; a long one (an app start that waits for its
    window) must not take the output of the status requests running meanwhile."""
    import threading

    both = threading.Barrier(2)

    def request(tag: str) -> int:
        print(f"{tag} begins")
        both.wait(timeout=5)  # the two run at the same time
        print(f"{tag} ends")
        print(f"{tag} failed", file=sys.stderr)  # the UI shows why a request failed
        return 0

    got: dict[str, tuple[int, str, str]] = {}
    threads = [
        threading.Thread(target=lambda t=t: got.__setitem__(t, service.captured(request, t)))
        for t in ("long", "status")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert got == {
        "long": (0, "long begins\nlong ends", "long failed"),
        "status": (0, "status begins\nstatus ends", "status failed"),
    }


def test_run_attaches_first_and_waits_for_the_window_on_the_node(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The relay connects while the app starts, not after; the request waits as long as asked,
    and its timeout covers the wait."""
    node = bound()
    reg.save(node)
    order: list[str] = []
    monkeypatch.setattr(registry, "Registry", lambda: reg)
    monkeypatch.setattr(cli, "attach", lambda n: order.append("attach"))

    def rpc(
        n: registry.Node, op: str, body: dict[str, object] | None = None, timeout: float = 20
    ) -> object:
        order.append(f"{op} wait={(body or {}).get('wait')} timeout={timeout}")
        return {"v": 1, "session": "gui:100:blender", "window": "shown", "display": 100}

    monkeypatch.setattr(ssh, "rpc", rpc)
    relay: list[int | None] = [4242]
    monkeypatch.setattr(attachments, "running", lambda _id: relay[0])
    assert cli.main(["--json", "run", "forge", "--app", "blender.desktop", "--wait", "60"]) == 0
    assert order == ["attach", "launch wait=60.0 timeout=80.0", "attach"]
    assert json.loads(capsys.readouterr().out)["window"] == "shown"
    order.clear()
    relay[0] = None  # no relay yet: the display must exist before it attaches
    assert cli.main(["--json", "run", "forge", "--app", "blender.desktop", "--wait", "60"]) == 0
    assert order == [
        "display wait=None timeout=20", "attach", "launch wait=60.0 timeout=80.0", "attach"
    ]  # fmt: skip


def test_a_refused_command_line_is_an_answer_not_a_dropped_request() -> None:
    """argparse exits on an unknown option: the service must still reply, with why, or the UI
    waits for an answer that never comes."""
    assert service.captured(cli.main, ["--json", "run", "forge", "--no-such-option"])[0] == 2
    code, _, error = service.captured(cli.main, ["--json", "run", "forge", "--no-such-option"])
    assert code == 2 and "unrecognized arguments: --no-such-option" in error


def test_restarting_the_service_leaves_the_relays_running() -> None:
    """The relays are the service's children, but each is found again by pid and start time:
    a restart (an update) must not drop every remote window. systemd's default kills the
    whole control group; only the service itself is stopped."""
    unit = Path(service.__file__).parent / "units/wraithdock.service"
    lines = unit.read_text().splitlines()
    assert "KillMode=process" in lines


def test_a_terminal_app_opens_a_terminal_here_on_its_session(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """btop++ from the picker started on the node and nothing showed it here."""
    node = bound()
    reg.save(node)
    monkeypatch.setattr(registry, "Registry", lambda: reg)
    monkeypatch.setattr(cli, "attach", lambda n: None)
    monkeypatch.setattr(attachments, "running", lambda _id: 1)
    reply = {"v": 1, "session": "tui:btop-1a2b", "window": "unknown", "returncode": None}
    monkeypatch.setattr(ssh, "rpc", lambda *a, **k: reply)
    opened: list[tuple[str, str]] = []
    monkeypatch.setattr(cli, "open_terminal", lambda n, s: opened.append((n.id, s)))
    assert cli.main(["--json", "run", "forge", "--app", "btop.desktop"]) == 0  # asked as gui
    assert opened == [(node.id, "btop-1a2b")]
    reply["session"] = "gui:100:blender"
    assert cli.main(["--json", "run", "forge", "--app", "blender.desktop"]) == 0
    assert opened == [(node.id, "btop-1a2b")]  # a window app needs no terminal


def test_attach_display_shares_seamless_and_desktop_displays(
    reg: registry.Registry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second client attaches to an already-running display without launching another app, and
    both seamless and desktop attaches opt into Xpra sharing."""
    node = bound()
    reg.save(node)
    assert "--sharing=yes" in cli.desktop_attach_argv(node, 201)

    monkeypatch.setattr(registry, "Registry", lambda: reg)
    seen: list[str] = []
    monkeypatch.setattr(attachments, "running", lambda _id: None)

    def rpc(
        n: registry.Node, op: str, body: dict[str, object] | None = None, timeout: float = 20
    ) -> dict[str, object]:
        seen.append(op)
        return {"v": 1, "display": 100}

    monkeypatch.setattr(ssh, "rpc", rpc)
    monkeypatch.setattr(cli, "attach", lambda n: seen.append(f"relay:{n.id}"))
    spawned: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **k: spawned.append(argv))

    assert cli.main(["--json", "attach", "forge", "--display"]) == 0
    assert seen == ["display", f"relay:{node.id}"]
    assert json.loads(capsys.readouterr().out) == {"node": node.alias, "display": 100}

    assert cli.main(["--json", "attach", "forge", "--display", "201"]) == 0
    assert spawned == [cli.desktop_attach_argv(node, 201)]
    assert json.loads(capsys.readouterr().out) == {"node": node.alias, "display": 201}
    assert cli.main(["attach", "forge", "--display", "-1"]) == 2


def test_the_ui_starts_the_client_service_when_its_socket_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-18: a tileWin login never reaches graphical-session.target, so nothing started the
    service, nothing renewed, and the certificates ran out."""
    import socket as sockets

    from wraithdock.client import service

    ran: list[list[str]] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(shutil, "which", lambda tool: f"/usr/bin/{tool}")
    assert service.ensure_running(run)
    assert ran == [["systemctl", "--user", "start", "--no-block", "wraithdock.service"]]
    path = service.socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with sockets.socket(sockets.AF_UNIX, sockets.SOCK_STREAM) as listening:
        listening.bind(str(path))
        listening.listen(1)
        assert not service.ensure_running(run)  # it runs: nothing to start
    assert len(ran) == 1
    monkeypatch.setattr(shutil, "which", lambda tool: None)
    path.unlink()
    assert not service.ensure_running(run)  # no systemd user manager: the UI works in-process


def test_every_ui_entry_point_but_the_screenshot_demo_ensures_the_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wraithdock.client import service, ui

    ensured: list[bool] = []

    def ensure() -> bool:
        ensured.append(True)
        return True

    monkeypatch.setattr(service, "ensure_running", ensure)
    monkeypatch.setattr(ui, "tray", lambda backend: 0)
    assert ui.main(["--tray"]) == 0
    assert ensured == [True]
    monkeypatch.setattr(ui, "screenshot", lambda scenario, out: None)
    assert ui.main(["--screenshot-demo", "manager:x.png"]) == 0
    assert ensured == [True]  # a demo in CI has no service and wants none
