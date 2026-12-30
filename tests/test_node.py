"""Node state, discovery, pairing and certificates (PRD-03, PRD-04) against a temporary root."""

from __future__ import annotations

import contextlib
import json
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from wraithdock.common import records
from wraithdock.node import cli, discovery, luks, sessions, state, tools, trust, unlock


@pytest.fixture
def node(tmp_path: Path) -> state.State:
    st = state.State(tmp_path)
    (tmp_path / "etc/ssh").mkdir(parents=True)
    subprocess.run(
        [
            "ssh-keygen",
            "-q",
            "-t",
            "ed25519",
            "-N",
            "",
            "-f",
            str(tmp_path / "etc/ssh/ssh_host_ed25519_key"),
        ],
        check=True,
    )
    st.ensure_identity("wd-forge")
    return st


def keypair(tmp: Path, name: str) -> str:
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp / name)], check=True
    )
    return (tmp / f"{name}.pub").read_text().strip()


# -- records (X-06) ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Ping:
    name: str
    tags: tuple[str, ...] = ()


def test_records_are_versioned_and_bounded() -> None:
    text = records.dumps(Ping("a", ("x",)))
    assert json.loads(text)["v"] == 1
    assert records.loads(Ping, text) == Ping("a", ("x",))
    for bad in ('{"v":2,"name":"a"}', '{"v":1,"name":"a","evil":1}', "[]", "nope", "{" * 70000):
        with pytest.raises(records.RecordError):
            records.loads(Ping, bad)


def test_rpc_input_fuzz_never_crashes_the_parser() -> None:
    """NODE AC-3: random bytes either parse as an object or raise RecordError, nothing else."""
    rng = secrets.SystemRandom()
    for _ in range(500):
        blob = bytes(rng.randrange(256) for _ in range(rng.randrange(64)))
        with contextlib.suppress(records.RecordError):
            records.parse(blob)


# -- state (NODE-01..03, IMG-21) -----------------------------------------------------------------


def test_identity_is_created_once_and_root_only(node: state.State) -> None:
    first = node.node()
    node.ensure_identity("other")
    assert node.node() == first
    assert oct(node.base.stat().st_mode & 0o777) == "0o711"  # sshd reads as the user
    assert oct(node.path("principals").stat().st_mode & 0o777) == "0o711"
    assert oct(node.path("ca").stat().st_mode & 0o777) == "0o700"
    assert (node.path("ca", "user_ca")).stat().st_mode & 0o077 == 0
    assert node.path("krl").exists()


def test_clone_detection(node: state.State) -> None:
    assert node.boot_identity("SERIAL-A") == ""  # first boot of an image-built stick adopts it
    assert node.boot_identity("SERIAL-A") == ""
    assert "moved or cloned" in node.boot_identity("SERIAL-B")
    node.confirm_move("SERIAL-B")
    assert node.boot_identity("SERIAL-B") == ""


def test_reinitialized_clone_shares_nothing_with_the_original(node: state.State) -> None:
    ssh = node.root / "etc/ssh"
    ssh.mkdir(parents=True, exist_ok=True)
    (ssh / "ssh_host_ed25519_key").write_text("original")
    node.path("bindings", "c1.json").write_text("{}")
    before, ca = node.node(), node.path("ca", "user_ca.pub").read_text()
    node.boot_identity("SERIAL-A")
    after = node.reinitialize("SERIAL-C")
    assert after["id"] != before["id"] and after["hostname"] == before["hostname"]
    assert node.path("ca", "user_ca.pub").read_text() != ca
    assert not list(node.path("bindings").iterdir())
    assert (ssh / "ssh_host_ed25519_key").read_text() != "original"
    assert node.boot_identity("SERIAL-C") == ""


# -- discovery (NODE-04..07, AC-1, AC-2) ---------------------------------------------------------


def test_txt_record_privacy_and_size(node: state.State) -> None:
    facts = {
        "os": "arch",
        "arch": "x86_64",
        "cores": "8",
        "mem": "16G",
        "gpu": "amd",
        "disk": "512G",
    }
    full = discovery.txt(node.node(), False, True, facts)
    assert full["name"] == "wd-forge" and full["enroll"] == "0"
    assert set(discovery.txt(node.node(), True, False, facts)) == {"v", "id", "enroll"}
    xeon = {"cpu": "Intel(R) Xeon(R) Platinum 8370C CPU @ 2.80GHz"}  # an "@" is not an address
    assert discovery.txt(node.node(), False, True, facts | xeon)["cpu"] == xeon["cpu"]
    leaks = ({"cpu": "aa:bb:cc:dd:ee:ff"}, {"cpu": "serial S33E"}, {"cpu": "dev@laptop"})
    for leak in (*leaks, {"cpu": "x" * 300}):
        with pytest.raises(ValueError):
            discovery.txt(node.node(), False, True, facts | leak)
    assert discovery.coarse_gib(15 * 2**30) == "8G"


def test_service_file_is_written_atomically_and_only_on_change(node: state.State) -> None:
    xml = discovery.service_xml("wd-<forge>", 22, {"v": "1"})
    assert "<type>_wraithdock._tcp</type>" in xml and "wd-&lt;forge&gt;" in xml
    discovery.publish(node.root, xml)
    path = node.root / discovery.SERVICE_FILE
    mtime = path.stat().st_mtime_ns
    time.sleep(0.01)
    discovery.publish(node.root, xml)
    assert path.stat().st_mtime_ns == mtime
    discovery.publish(node.root, None)
    assert not path.exists()


# -- pairing window (TRUST-01..05) ---------------------------------------------------------------


def test_pairing_window_code_single_use_and_throttle(node: state.State, tmp_path: Path) -> None:
    runtime = tmp_path / "run"
    w = trust.open_window(node, runtime, reload=False)
    assert len(w.code) == 12 and set(w.code) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    assert (node.root / trust.SSHD_ENROLL).exists()
    assert "ForceCommand /usr/bin/wraithdock-node enroll" in trust.sshd_enroll()
    assert not trust.pam_verify(node, runtime, b"WRONGWRONGWR\0")
    assert trust.pam_verify(node, runtime, w.code.lower().encode() + b"\0")
    assert not trust.pam_verify(node, runtime, w.code.encode())  # consumed
    trust.close_window(node, runtime, reload=False)
    assert not (node.root / trust.SSHD_ENROLL).exists()
    assert not trust.pam_verify(node, runtime, w.code.encode())

    w = trust.open_window(node, runtime, reload=False)
    for _ in range(trust.MAX_ATTEMPTS):
        assert not trust.pam_verify(node, runtime, b"AAAAAAAAAAAA")
    assert not trust.window_path(runtime).exists()  # fifth failure closed it
    assert not trust.pam_verify(node, runtime, w.code.encode())

    w = trust.open_window(node, runtime, reload=False)  # the QR's token works instead, once
    assert trust.pam_verify(node, runtime, w.token.encode() + b"\n")
    assert not trust.pam_verify(node, runtime, w.code.encode())
    assert not trust.pam_verify(node, runtime, w.token.encode())


def test_pair_uri_carries_the_host_key_and_token() -> None:
    uri = trust.pair_uri("id-1", "wd-forge", 22, "ssh-ed25519 AAAAKEY host", "t" * 32)
    assert uri == f"wraithdock://pair?v=1&id=id-1&h=wd-forge&p=22&hk=AAAAKEY&t={'t' * 32}"


# -- certificates (TRUST-07, 08, 11..17) ---------------------------------------------------------


def test_enroll_renew_revoke(node: state.State, tmp_path: Path) -> None:
    cid = secrets.token_hex(16)
    request = {
        "client_id": cid,
        "client_name": "laptop",
        "enrollment_pubkey": keypair(tmp_path, "e"),
        "login_pubkey": keypair(tmp_path, "l"),
    }
    out = trust.handle(node, trust.ENROLL_USER, request | {"op": "enroll"}, "dev")
    assert out["principal"] == f"wd-{cid[:8]}" and out["user"] == "dev"
    cert = subprocess.run(
        ["ssh-keygen", "-L", "-f", "-"],
        input=str(out["login_cert"]),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert f"wd-{cid[:8]}" in cert and "permit-pty" in cert and "port-forwarding" not in cert
    assert (node.path("principals", "dev")).read_text() == f"wd-{cid[:8]}\n"
    assert f'command="/usr/bin/wraithdock-node renew {cid}"' in node.path("renew_keys").read_text()

    renewed = trust.handle(node, trust.RENEW_USER, {"op": "renew", "client_id": cid}, "dev")
    assert renewed["login_cert"] != out["login_cert"]
    with pytest.raises(PermissionError):
        trust.handle(node, trust.ENROLL_USER, {"op": "renew", "client_id": cid}, "dev")
    with pytest.raises(PermissionError):
        trust.handle(node, "dev", request | {"op": "enroll"}, "dev")
    with pytest.raises(ValueError, match="another login key"):
        trust.enroll(node, request | {"login_pubkey": keypair(tmp_path, "l2")}, "dev")

    trust.handle(node, trust.RENEW_USER, {"op": "revoke-self", "client_id": cid}, "dev")
    assert trust.bindings(node) == {}
    assert node.path("renew_keys").read_text() == ""
    assert not node.path("principals", "dev").exists()
    krl = subprocess.run(
        ["ssh-keygen", "-Q", "-f", str(node.path("krl")), str(tmp_path / "l.pub")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert "REVOKED" in krl.stdout
    with pytest.raises(LookupError):
        trust.renew(node, cid)


@pytest.mark.parametrize(
    "change",
    [{"client_id": "x"}, {"client_name": "a\nb"}, {"login_pubkey": "ssh-rsa AAAA"}, {"extra": 1}],
)
def test_enrollment_requests_are_strict(tmp_path: Path, change: dict[str, object]) -> None:
    good = {
        "client_id": "a" * 32,
        "client_name": "x",
        "enrollment_pubkey": keypair(tmp_path, "e"),
        "login_pubkey": keypair(tmp_path, "l"),
    }
    trust.validate_request(good)
    with pytest.raises(ValueError):
        trust.validate_request(good | change)


# -- sessions (NODE-10, 11) and rpc ---------------------------------------------------------------


def test_desktop_entries_and_exec_never_reach_a_shell(tmp_path: Path) -> None:
    apps = tmp_path / "applications"
    apps.mkdir()
    (apps / "ed.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Ed\nExec=ed --x 'two words' %F ; rm -rf ~\n"
    )
    (apps / "hidden.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=H\nNoDisplay=true\n"
    )
    found = sessions.desktop_entries([apps])
    assert list(found) == ["ed.desktop"]
    assert sessions.exec_argv(found["ed.desktop"]["exec"]) == [
        "ed",
        "--x",
        "two words",
        ";",
        "rm",
        "-rf",
        "~",
    ]


def test_rpc_ping_and_unknown() -> None:
    assert cli.rpc("ping", {})["pong"] is True  # type: ignore[index]
    with pytest.raises(ValueError):
        cli.rpc("format-disk", {})


def test_init_is_idempotent(node: state.State) -> None:
    (node.root / "etc/hostname").write_text("wd-forge\n")
    (node.root / "etc/pam.d").mkdir(parents=True)
    (node.root / "etc/pam.d/sshd").write_text("#%PAM-1.0\nauth include system-remote-login\n")
    for _ in range(2):
        cli.init(node.root, "dev", "")
    pam = (node.root / "etc/pam.d/sshd").read_text()
    assert pam.count("pam-verify") == 1 and pam.startswith("#%PAM-1.0\nauth [success=ignore")
    assert (node.root / "etc/systemd/user/wraithdock-display@.service").exists()
    assert (node.root / "var/lib/systemd/linger/dev").exists()
    assert "TrustedUserCAKeys" in (node.root / trust.SSHD_BASE).read_text()


def test_init_replaces_the_enrollment_pam_lines_of_older_nodes(node: state.State) -> None:
    (node.root / "etc/pam.d").mkdir(parents=True)
    (node.root / "etc/hostname").write_text("wd-forge\n")
    sshd = node.root / "etc/pam.d/sshd"
    for old in trust.OLD_PAM_LINES:
        sshd.write_text("#%PAM-1.0\n" + old + "auth include system-remote-login\n")
        cli.init(node.root, "dev", "")
        text = sshd.read_text()
        assert trust.PAM_LINES in text and old not in text and text.count("pam-verify") == 1


def test_console_screen_lets_agetty_fill_in_live_addresses(node: state.State) -> None:
    from wraithdock.node import cli

    text = cli.status_text(node, for_agetty=True)
    assert "addresses   \\4  \\6" in text and "sudo wraithdock-node pair" in text
    assert "\\4" not in cli.status_text(node)


def test_prebinding_at_creation_registers_a_bound_node(
    node: state.State, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TRUST-20 end to end without a stick: client request, build-time signing, client import."""
    from wraithdock.client import cli as client
    from wraithdock.client import registry
    from wraithdock.node import cli

    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    work = tmp_path / "work"
    work.mkdir()
    request = work / "req.json"
    assert client.main(["prebind-request", str(request)]) == 0
    reply = work / "req.reply.json"
    cli.prebind(node.root, "dev", request.read_bytes(), reply)
    assert reply.stat().st_mode & 0o777 == 0o600
    assert client.main(["prebind-import", str(reply)]) == 0
    bound = registry.Registry().get(str(node.node()["hostname"]))
    assert bound.bound and bound.addresses == [f"{node.node()['hostname']}.local"]
    assert bound.id == node.node()["id"] and "ssh-ed25519" in bound.host_key
    assert len(trust.bindings(node)) == 1 and not reply.exists()


class FakeRun:
    """Records argv; answers npm/pacman queries from a script (clocks and inputs only, PRD-10)."""

    def __init__(self, answers: dict[str, list[str]]) -> None:
        self.answers, self.calls = answers, []  # type: ignore[var-annotated]

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        key = " ".join(argv[:2])
        out = self.answers.get(key, [""])
        text = out.pop(0) if len(out) > 1 else out[0]
        return subprocess.CompletedProcess(argv, 0, text, "")


AGENTS = {
    "npm": ["@openai/codex"],
    "installer": [
        "claude=https://claude.ai/install.sh",
        "agy=https://antigravity.google/cli/install.sh",
    ],
}


def test_first_boot_installs_each_agent_its_vendors_way_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PROF-08: Codex from npm into the user prefix, Claude Code and agy from their official
    installers, as the development user; nothing is reinstalled once present."""
    from wraithdock.node import updates

    monkeypatch.setattr(updates, "log", lambda message, run=None: None)
    monkeypatch.setattr(updates, "resolves", lambda host: True)
    manifest = tmp_path / "first-boot.json"
    manifest.write_text(json.dumps(AGENTS))
    bin_ = tmp_path / ".local/bin"
    run = FakeRun({f"{bin_}/{t} --version": [""] for t in ("codex", "claude", "agy")})
    assert updates.first_boot(tmp_path, manifest, run) == 0
    installs = [c for c in run.calls if "--version" not in c]
    assert installs[0][:3] == ["npm", "install", "-g"] and installs[0][-1] == "@openai/codex"
    assert installs[1][:2] == ["bash", "-c"] and installs[1][-1] == "https://claude.ai/install.sh"
    assert installs[2][-1] == "https://antigravity.google/cli/install.sh"
    assert "curl -fsSL" in installs[1][2] and "$1" in installs[1][2]  # the URL is never spliced
    calls = len(run.calls)
    assert updates.first_boot(tmp_path, manifest, run) == 0 and len(run.calls) == calls


def test_first_boot_waits_for_the_network_before_it_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An automatic login starts the session before DHCP and DNS: wait for the names the installs
    need, and give up (to be retried) without installing anything when they never resolve."""
    from wraithdock.node import updates

    monkeypatch.setattr(updates, "log", lambda message, run=None: None)
    manifest = tmp_path / "first-boot.json"
    manifest.write_text(json.dumps(AGENTS))
    asked: list[str] = []
    answers = iter([False, False, True, True, True])

    def resolves(host: str) -> bool:
        asked.append(host)
        return next(answers)

    monkeypatch.setattr(updates, "resolves", resolves)
    slept: list[float] = []
    monkeypatch.setattr("wraithdock.node.updates.time.sleep", slept.append)
    run = FakeRun({})
    assert updates.first_boot(tmp_path, manifest, run) == 0
    assert set(asked) == {"registry.npmjs.org", "claude.ai", "antigravity.google"}
    assert len(slept) == 2 and run.calls  # waited twice, then installed
    monkeypatch.setattr(updates, "resolves", lambda host: False)
    monkeypatch.setattr(
        "wraithdock.node.updates.time.monotonic", iter(range(0, 10_000, 100)).__next__
    )
    (tmp_path / ".local/state/wraithdock/first-boot.done").unlink()
    run = FakeRun({})
    assert updates.first_boot(tmp_path, manifest, run) == 1 and not run.calls


def test_first_boot_gives_every_agent_the_workloads_mcp_servers_and_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PROF-27: each installed MCP server is registered with each agent CLI present, through
    the agent's own `mcp add` where it has one, else merged into its configuration; the
    workloads' skills are linked where each agent looks. What the user set stays."""
    from wraithdock.node import updates

    monkeypatch.setattr(updates, "log", lambda message, run=None: None)
    root = tmp_path / "share"
    skill = root / "skills/wraithdock-3d"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: wraithdock-3d\n---\n")
    (root / "mcp.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "servers": {"ghidra": ["bridge-mcp-ghidra"], "git": ["uvx", "mcp-server-git"]},
            }
        )
    )
    home = tmp_path / "home"
    own = home / ".config/opencode/opencode.json"
    own.parent.mkdir(parents=True)
    own.write_text(json.dumps({"mcp": {"ghidra": {"type": "local", "command": ["mine"]}}}))
    present = {"claude", "codex", "copilot", "opencode", "bridge-mcp-ghidra"}  # no uvx
    run = FakeRun({})
    updates.agent_context(
        home, root, run, which=lambda c: f"/usr/bin/{c}" if c in present else None
    )
    assert [
        "/usr/bin/claude",
        "mcp",
        "add",
        "--scope",
        "user",
        "ghidra",
        "--",
        "bridge-mcp-ghidra",
    ] in (run.calls)
    assert ["/usr/bin/codex", "mcp", "add", "ghidra", "--", "bridge-mcp-ghidra"] in run.calls
    assert not [c for c in run.calls if "mcp-server-git" in c]  # its runner is not installed
    copilot = json.loads((home / ".copilot/mcp-config.json").read_text())["mcpServers"]
    assert copilot["ghidra"] == {
        "type": "local", "command": "bridge-mcp-ghidra", "args": [], "tools": ["*"]
    }  # fmt: skip
    assert json.loads(own.read_text())["mcp"]["ghidra"]["command"] == ["mine"]  # the user's own
    for where in (".claude/skills", ".codex/skills", ".copilot/skills", ".config/opencode/skills"):
        assert (home / where / "wraithdock-3d" / "SKILL.md").exists()
    updates.agent_context(
        home, root, run, which=lambda c: f"/usr/bin/{c}" if c in present else None
    )
    assert len(json.loads((home / ".copilot/mcp-config.json").read_text())["mcpServers"]) == 1


def test_an_unattended_system_update_needs_no_answer_and_never_reboots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PROF-28: the nightly run was approved at creation, so the kernel warning is logged, not
    asked; pacman runs without prompts; a reboot is never started."""
    from wraithdock.node import updates

    logged: list[str] = []
    monkeypatch.setattr(updates, "log", lambda message, run=None: logged.append(message))
    monkeypatch.setattr(updates, "pre_update_snapshot", lambda run: "/.snapshots/@-pre-update-1")
    ran: list[list[str]] = []

    def fake(argv: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake)
    run = FakeRun({"pacman -Qu": ["linux 7.3.8-1 -> 7.3.9-1\n"]})
    asked: list[str] = []

    def confirm(message: str) -> bool:
        asked.append(message)
        return False

    assert updates.system(confirm, run, unattended=True) == 0
    assert not asked and any("linux" in m for m in logged)
    assert ["pacman", "-Su", "--noconfirm"] in ran
    assert not [a for a in ran if "reboot" in a or "systemctl" in a]


def test_agents_update_with_each_vendors_command_and_report_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PROF-09: before/after per tool; AC-3: a vendor error is reported verbatim."""
    from wraithdock.node import updates

    logged: list[str] = []
    monkeypatch.setattr(updates, "log", lambda message, run=None: logged.append(message))
    manifest = tmp_path / "first-boot.json"
    manifest.write_text(json.dumps(AGENTS))
    bin_ = tmp_path / ".local/bin"
    run = FakeRun(
        {
            f"{bin_}/codex --version": ["codex-cli 1.0", "codex-cli 1.2"],
            f"{bin_}/claude --version": ["2.1.89 (Claude Code)", "2.1.90 (Claude Code)"],
            f"{bin_}/agy --version": ["agy 0.9"],
        }
    )
    rows = updates.agents(tmp_path, manifest, run)
    assert rows == [
        ("codex", "codex-cli 1.0", "codex-cli 1.2"),
        ("claude", "2.1.89 (Claude Code)", "2.1.90 (Claude Code)"),
        ("agy", "agy 0.9", "agy 0.9"),
    ]
    updated = [c for c in run.calls if "--version" not in c]
    assert updated[0][-1] == "@openai/codex@latest"
    assert updated[1] == [f"{bin_}/claude", "update"] and updated[2] == [f"{bin_}/agy", "update"]


def test_a_vendor_error_is_passed_on_verbatim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wraithdock.node import updates

    logged: list[str] = []
    monkeypatch.setattr(updates, "log", lambda message, run=None: logged.append(message))
    manifest = tmp_path / "first-boot.json"
    manifest.write_text(
        json.dumps({"installer": ["agy=https://antigravity.google/cli/install.sh"]})
    )

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        failed = argv[-1] == "update"
        return subprocess.CompletedProcess(argv, int(failed), "agy 0.9", "E: quota exceeded")

    updates.agents(tmp_path, manifest, run)
    assert any("E: quota exceeded" in line for line in logged)


def test_system_update_warns_about_kernel_xpra_and_systemd() -> None:
    from wraithdock.node import updates

    assert updates.watched(["linux", "vim", "xpra", "systemd-libs", "systemd"]) == [
        "linux",
        "xpra",
        "systemd",
    ]


def test_workload_changes_are_recorded_in_the_manifest(tmp_path: Path) -> None:
    from wraithdock.node import updates

    path = tmp_path / "manifest.json"
    path.write_text('{"schema": 1, "selected_workloads": ["core"]}')
    updates.record("add", ["python", "rust"], path)
    updates.record("remove", ["rust"], path)
    assert json.loads(path.read_text())["selected_workloads"] == ["core", "python"]


def _unlock_root(node: state.State) -> Path:
    root = node.root
    (root / "etc/passwd").write_text(
        "root:x:0:0::/root:/bin/bash\ndev:x:1000:1000::/home/dev:/bin/bash\n"
        "systemd-network:x:192:192::/:/usr/bin/nologin\n"
    )
    (root / "etc/group").write_text("root:x:0:\ndev:x:1000:\nsystemd-network:x:192:\n")
    (root / "etc/shadow").write_text("root:$y$secret:20000::::::\ndev:$y$devsecret:20000::::::\n")
    unlock.setup(root, chroot=("true",))
    return root


def test_remote_unlock_carries_no_node_secret_and_forces_the_agent(node: state.State) -> None:
    """IMG-32: own host key, hash-free accounts, each key forced to the password agent."""
    root = _unlock_root(node)
    base = root / unlock.BASE
    assert "dev" not in (base / "passwd").read_text() + (base / "shadow").read_text()
    assert (base / "shadow").read_text().startswith("root:*:20000:")
    assert (base / "passwd").read_text().startswith("root:x:0:0::/root:/bin/sh\n")
    assert "$y$" not in (base / "shadow").read_text()
    assert unlock.pin(root) != (root / "etc/ssh/ssh_host_ed25519_key.pub").read_text().strip()
    assert unlock.sync(root, ["ssh-ed25519 AAAAC3client client@laptop"] * 2)
    assert not unlock.sync(root, ["ssh-ed25519 AAAAC3client other comment"])  # nothing changed
    (line,) = (base / "authorized_keys").read_text().splitlines()
    assert line.startswith('command="') and "--query" in line and "no-port-forwarding" in line
    wants = root / "etc/systemd/system/sysinit.target.wants" / unlock.UNIT
    assert wants.is_symlink() and "/etc/ssh/" not in unlock.SERVICE
    rebuild = root / "etc/systemd/system/paths.target.wants" / f"{unlock.REBUILD}.path"
    assert rebuild.is_symlink() and f"/{unlock.BASE}/authorized_keys" in unlock.REBUILD_PATH
    network = root / "etc/mkinitcpio-systemd-tool/network/initrd-network.network"
    assert "ClientIdentifier=mac" in network.read_text()  # the running node's lease (#197)


def test_every_bound_manager_may_unlock_and_a_revoked_one_no_more(
    node: state.State, tmp_path: Path
) -> None:
    """TRUST-21: the initramfs keys follow the bindings; each reply carries the unlock pin."""
    root = _unlock_root(node)
    keys = root / unlock.BASE / "authorized_keys"
    ids = []
    for name in ("a", "b"):
        cid = secrets.token_hex(16)
        request = {
            "client_id": cid,
            "client_name": name,
            "enrollment_pubkey": keypair(tmp_path, f"e{name}"),
            "login_pubkey": keypair(tmp_path, f"l{name}"),
        }
        reply = trust.handle(node, trust.ENROLL_USER, request | {"op": "enroll"}, "dev")
        assert reply["unlock_host_key"] == unlock.pin(root)
        ids.append((cid, request["login_pubkey"].split()[1]))
    assert all(key in keys.read_text() for _, key in ids)
    renewed = trust.handle(node, trust.RENEW_USER, {"op": "renew", "client_id": ids[0][0]}, "dev")
    assert renewed["unlock_host_key"] == unlock.pin(root)  # managers bound before learn it here
    trust.revoke(node, ids[0][0])
    assert ids[0][1] not in keys.read_text() and ids[1][1] in keys.read_text()


def _luks_image(path: Path, passphrase: bytes) -> str:
    if not shutil.which("cryptsetup"):
        pytest.skip("needs cryptsetup")
    with path.open("wb") as f:
        f.truncate(20 * 1024 * 1024)
    subprocess.run(
        ["cryptsetup", "luksFormat", "--batch-mode", "--type", "luks2", *luks.PBKDF,
         "--key-file", "-", str(path)],
        input=passphrase, check=True, capture_output=True,
    )  # fmt: skip
    return str(path)


def _opens(device: str, secret: bytes) -> bool:
    return (
        subprocess.run(
            ["cryptsetup", "open", "--test-passphrase", "--key-file", "-", device],
            input=secret, capture_output=True, check=False,
        ).returncode
        == 0
    )  # fmt: skip


def test_a_manager_remembers_its_own_disk_key_and_loses_it_when_revoked(
    node: state.State, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TRUST-23: a keyslot per manager, authorised by the passphrase, wiped on revocation."""
    device = _luks_image(tmp_path / "disk.img", b"correct horse")
    monkeypatch.setattr(luks, "root_device", lambda root=Path("/"): device)
    cid = secrets.token_hex(16)
    request = {
        "client_id": cid,
        "client_name": "laptop",
        "enrollment_pubkey": keypair(tmp_path, "e"),
        "login_pubkey": keypair(tmp_path, "l"),
    }
    trust.handle(node, trust.ENROLL_USER, request | {"op": "enroll"}, "dev")
    ask = {"op": "remember-unlock", "client_id": cid, "passphrase": "wrong"}
    with pytest.raises(PermissionError, match="not accepted"):
        trust.handle(node, trust.RENEW_USER, ask, "dev")
    with pytest.raises(PermissionError):  # only over the manager's own renewal key
        trust.handle(node, trust.ENROLL_USER, ask | {"passphrase": "correct horse"}, "dev")
    first = trust.handle(node, trust.RENEW_USER, ask | {"passphrase": "correct horse"}, "dev")
    key = str(first["unlock_key"]).encode()
    assert len(key) >= 64 and _opens(device, key) and luks.used(device) == {0, 1}
    again = trust.handle(node, trust.RENEW_USER, ask | {"passphrase": "correct horse"}, "dev")
    assert not _opens(device, key) and _opens(device, str(again["unlock_key"]).encode())
    assert len(luks.used(device)) == 2  # replaced, not piled up
    trust.revoke(node, cid)
    assert luks.used(device) == {0} and _opens(device, b"correct horse")
    with pytest.raises(PermissionError, match="last keyslot"):
        luks.kill(device, 0)
    with pytest.raises(LookupError):
        trust.remember(node, cid, "correct horse")


# -- hardware prerequisites (PRD-08 PROF-20) -----------------------------------------------------


def fake_root(tmp_path: Path, flags: str, workloads: list[str], kvm: bool = False) -> Path:
    (tmp_path / "proc").mkdir(parents=True)
    (tmp_path / "proc/cpuinfo").write_text(f"processor\t: 0\nflags\t\t: fpu {flags} sse2\n")
    lib = tmp_path / "var/lib/wraithdock"
    lib.mkdir(parents=True)
    (lib / "manifest.json").write_text(json.dumps({"selected_workloads": workloads}))
    if kvm:
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev/kvm").touch()
    return tmp_path


def test_a_vm_workload_without_vtx_is_reported_not_fatal(tmp_path: Path) -> None:
    from wraithdock.node import hardware

    root = fake_root(tmp_path, "lm", ["core", "vms"])
    missing = hardware.missing(root)
    assert len(missing) == 1 and "VT-x/AMD-V" in missing[0] and "Virtual machines" in missing[0]


def test_vtx_present_or_no_vm_workload_reports_nothing(tmp_path: Path) -> None:
    from wraithdock.node import hardware

    assert hardware.missing(fake_root(tmp_path / "a", "vmx lm", ["core", "vms"], kvm=True)) == []
    assert hardware.missing(fake_root(tmp_path / "b", "lm", ["core", "python"])) == []


def test_proton_wants_a_vulkan_driver(tmp_path: Path) -> None:
    from wraithdock.node import hardware

    root = fake_root(tmp_path, "lm", ["core", "windows"])
    assert any("Vulkan" in m for m in hardware.missing(root))
    (root / "usr/share/vulkan/icd.d").mkdir(parents=True)
    (root / "usr/share/vulkan/icd.d/radeon_icd.x86_64.json").write_text("{}")
    (root / "dev/dri").mkdir(parents=True)
    (root / "dev/dri/renderD128").touch()
    assert hardware.missing(root) == []


def test_a_system_update_snapshots_the_root_first_when_snapshots_are_on() -> None:
    """PROF-12: `@-pre-update-<ts>` on the @snapshots subvolume, before pacman -Su."""
    from wraithdock.node import updates

    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        out = "btrfs\n" if argv[0] == "findmnt" else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    name = updates.pre_update_snapshot(run, now=lambda: 1_765_000_000.0)
    assert name == "/.snapshots/@-pre-update-20251206T054640Z"
    assert calls[-1] == ["btrfs", "subvolume", "snapshot", "-r", "/", name]

    def plain(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "ext4\n" if argv[0] == "findmnt" else "", "")

    assert updates.pre_update_snapshot(plain) == ""  # an Arch host without the subvolume

    def broken(argv: list[str]) -> subprocess.CompletedProcess[str]:
        failed = argv[0] == "btrfs"
        return subprocess.CompletedProcess(argv, int(failed), "btrfs\n", "no space")

    with pytest.raises(RuntimeError, match="no space"):
        updates.pre_update_snapshot(broken)


def test_a_desktop_session_is_its_own_display_with_a_quoted_child() -> None:
    """CMP-04: the fallback for apps that do not work seamlessly; argv stays one argv."""
    argv = sessions.desktop_argv(201, ["xsetroot", "-solid", "red; rm -rf ~"])
    assert argv[:4] == ["systemd-run", "--user", "--collect", "--unit=wd-desktop-201"]
    at = argv.index("--")
    assert argv[at + 1 : at + 3] == ["xpra", "start-desktop"] and ":201" in argv
    assert "--sharing=yes" in argv
    assert "--start-child=xsetroot -solid 'red; rm -rf ~'" in argv
    assert "--exit-with-children=yes" in argv
    assert sessions.free_display({200, 201, 203}) == 202


def test_the_seamless_display_unit_allows_shared_clients() -> None:
    unit = (Path(sessions.__file__).parent / "units/wraithdock-display@.service").read_text()
    assert "--sharing=yes" in unit


def test_the_pairing_screen_shows_at_once_and_sigterm_closes_the_window(
    node: state.State, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Read through a pipe (ssh, a script) the code must not wait for the window to end, and a
    closed session must not leave the window open (TRUST-03)."""
    import io
    import os
    import signal
    import sys

    events: list[str] = []

    class Console(io.StringIO):
        def flush(self) -> None:
            events.append("flush")

    window = trust.Window(code="ABCDEFGHJKLM", token="t" * 32, expires=0.0)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(state.State, "boot_identity", lambda self, serial: "")
    monkeypatch.setattr(state, "root_disk_serial", lambda: "")
    monkeypatch.setattr(trust, "open_window", lambda st, run, seconds: window)
    monkeypatch.setattr(trust, "window_open", lambda run: True)
    (tmp_path / "pairing.json").write_text("{}")
    monkeypatch.setattr(trust, "window_path", lambda run: tmp_path / "pairing.json")
    monkeypatch.setattr(trust, "close_window", lambda st, run: events.append("closed"))
    monkeypatch.setattr(trust, "pair_uri", lambda *a: "wraithdock://x")
    monkeypatch.setattr(trust, "qr", lambda uri: "")
    monkeypatch.setattr(cli, "publish", lambda st: None)
    monkeypatch.setattr(cli, "host_fingerprint", lambda: "SHA256:x")
    monkeypatch.setattr(cli, "Path", lambda p: mock_key(p))
    monkeypatch.setattr(time, "sleep", lambda s: os.kill(os.getpid(), signal.SIGTERM))
    monkeypatch.setattr(sys, "stdout", Console())
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert cli.pair(node, 2) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert events[:2] == ["flush", "closed"]


def mock_key(path: str) -> Path:
    class Key:
        def read_text(self) -> str:
            return "ssh-ed25519 AAAA host"

    return Key()  # type: ignore[return-value]


def test_init_on_the_running_system_starts_what_it_enabled(tmp_path: Path) -> None:
    """The enrollment helper's socket must exist right after init on a live node (TRUST-03);
    for a stick being built the units start at its first boot instead."""
    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> None:
        calls.append(argv)

    cli.start_now(tmp_path, run)
    assert calls == []
    cli.start_now(Path("/"), run)
    assert ["systemctl", "start", "wraithdock-sign.socket", "wraithdock-node.service"] in calls
    assert calls[0] == ["systemctl", "daemon-reload"]


def test_the_code_works_as_the_console_shows_it(node: state.State, tmp_path: Path) -> None:
    """TRUST-03: the console groups the code as XXXX-XXXX-XXXX; typed that way at a plain ssh
    prompt (the client strips the dashes itself) it is the same code."""
    runtime = tmp_path / "run"
    w = trust.open_window(node, runtime, reload=False)
    shown = f"{w.code[:4]}-{w.code[4:8]}-{w.code[8:]}"
    assert trust.pam_verify(node, runtime, shown.encode() + b"\0")


def test_a_restarted_container_is_a_new_boot(tmp_path: Path) -> None:
    """NODE-03: a node in a container keeps the host kernel's boot_id across its own restart, but
    every session ended all the same. The start of its init joins the kernel's boot ID."""
    (tmp_path / "proc/sys/kernel/random").mkdir(parents=True)
    (tmp_path / "proc/sys/kernel/random/boot_id").write_text("b0b0\n")
    (tmp_path / "proc/1").mkdir(parents=True)
    stat = "1 (systemd) S 0 1 1 0 -1 4194560 " + " ".join(["0"] * 12) + " 4242 0 0\n"
    (tmp_path / "proc/1/stat").write_text(stat)
    first = state.boot_id(tmp_path)
    (tmp_path / "proc/1/stat").write_text(stat.replace(" 4242 ", " 9999 "))
    assert first != state.boot_id(tmp_path) and first.startswith("b0b0")


def test_the_node_service_never_holds_the_boot_for_a_network() -> None:
    """A stick boots on PCs without network; network-online would stall the boot for minutes."""
    from importlib.resources import files

    unit = (files("wraithdock.node") / "units" / "wraithdock-node.service").read_text()
    settings = [line for line in unit.splitlines() if not line.startswith("#")]
    assert not [line for line in settings if "network-online" in line]


XPRA_LIST = """Found the following xpra sessions:
/run/user/1000/xpra/200:
\tUNKNOWN session at :200
/run/user/1000/xpra/100:
\tLIVE session at :100
/run/user/1000/xpra:
\tLIVE session at :100
\tUNKNOWN session at :200
/home/dev/.xpra:
\tLIVE session at :100
\tDEAD session at :101
"""


def test_sessions_list_each_display_once_and_only_this_boots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-5: after a reboot the old display is not listed. `xpra list` names a display once per
    socket directory and keeps sockets of earlier boots, whose instance file (in the runtime
    directory) is gone; a display that is not live and has none is no display of this boot."""
    (tmp_path / "wd-display-100.id").write_text("i-100\n")
    monkeypatch.setattr(sessions, "_run", lambda *argv, **_: XPRA_LIST if argv[0] == "xpra" else "")
    displays = sessions.sessions(tmp_path)["displays"]
    assert displays == [{"display": 100, "state": "live", "instance": "i-100"}]


def test_a_tmux_listing_that_hangs_is_no_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-18: a tmux that does not answer in time is reported as unknown (`None`), never as
    "no sessions", so the client forgets none of its terminals; a tmux without a server
    (it exits non-zero) has no sessions."""
    from wraithdock.node import tools

    monkeypatch.setattr(sessions, "_run", lambda *argv, **_: "")
    monkeypatch.setattr(tools, "complete", lambda argv, timeout=0.0: None)
    assert sessions.sessions(tmp_path)["tmux"] is None
    monkeypatch.setattr(tools, "complete", lambda argv, timeout=0.0: (1, ""))
    assert sessions.sessions(tmp_path)["tmux"] == []
    monkeypatch.setattr(tools, "complete", lambda argv, timeout=0.0: (0, "main\t1\t1\t2\tfish\n"))
    assert sessions.sessions(tmp_path)["tmux"] == [
        {"name": "main", "created": "1", "attached": "1", "activity": "2", "command": "fish"}
    ]


def test_complete_tells_a_hung_tool_from_one_that_failed() -> None:
    """CLI-18: `tools.complete` gives the exit code and output, or None when the tool is missing
    or did not finish in time."""
    from wraithdock.node import tools

    assert tools.complete(["sh", "-c", "echo hi; exit 3"], 5) == (3, "hi\n")
    assert tools.complete(["sleep", "5"], 0.2) is None
    assert tools.complete(["/nonexistent/tool"], 1) is None


def test_a_gui_app_keeps_its_own_options() -> None:
    """NODE-11: the app's argv goes after `--`, so `xpra control` takes none of it as its own."""
    argv = sessions.gui_argv(100, ["xfce4-terminal", "--title=wd", "-x", "sh", "-c", "a; b"])
    assert argv == [
        "xpra", "control", ":100", "start", "--",
        "xfce4-terminal", "--title=wd", "-x", "sh", "-c", "a; b",
    ]  # fmt: skip


def test_a_failed_start_is_an_error_reply_naming_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NODE-11: what xpra said goes back to the client instead of a traceback."""
    for tool, script in (
        ("systemctl", "exit 0"),
        ("xpra", "echo 'xpra: error: no such option: -x' >&2; exit 2"),
    ):
        exe = tmp_path / tool
        exe.write_text(f"#!/bin/sh\n{script}\n")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    with pytest.raises(ValueError, match="no such option: -x"):
        sessions.launch("gui", argv=["xfce4-terminal", "-x", "fastfetch"])


def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, xprop: str) -> None:
    for tool, script in (("systemctl", "exit 0"), ("xpra", "exit 0"), ("xprop", xprop)):
        exe = tmp_path / tool
        exe.write_text(f"#!/bin/sh\n{script}\n")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")


def test_a_gui_start_waits_for_the_app_s_first_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client's "starting" window stays until the app shows one: the display's window list
    (EWMH _NET_CLIENT_LIST, which Xpra keeps) gains an id. Already open windows do not count."""
    calls = tmp_path / "calls"
    fake_tools(tmp_path, monkeypatch, (
        f'echo x >> {calls}; n=$(wc -l < {calls})\n'
        'if [ "$n" -ge 3 ]; then echo "_NET_CLIENT_LIST(WINDOW): window id # 0x400005, 0x600001"\n'
        'else echo "_NET_CLIENT_LIST(WINDOW): window id # 0x400005"; fi'
    ))  # fmt: skip
    session, shown, code = sessions.launch_waiting("gui", argv=["blender"], wait=5)
    assert (session, shown, code) == ("gui:100:blender", "shown", None)
    assert len(calls.read_text().splitlines()) == 3  # before, then until the new one


def test_an_app_without_a_window_is_reported_after_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_tools(tmp_path, monkeypatch, 'echo "_NET_CLIENT_LIST(WINDOW): window id #"')
    clock = iter(float(t) for t in range(100))
    _, shown, _ = sessions.launch_waiting(
        "gui", argv=["daemon"], wait=3, now=lambda: next(clock), sleep=lambda _: None
    )
    assert shown == "late"


def test_without_xprop_the_start_does_not_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_tools(tmp_path, monkeypatch, "exit 1")
    assert sessions.launch_waiting("gui", argv=["app"], wait=60) == ("gui:100:app", "unknown", None)
    assert sessions.client_list("_NET_CLIENT_LIST(WINDOW): window id # 0x1, 0x2a") == {
        "0x1",
        "0x2a",
    }


def test_the_display_request_starts_the_seamless_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = tmp_path / "started"
    fake_tools(tmp_path, monkeypatch, "exit 0")
    (tmp_path / "systemctl").write_text(f'#!/bin/sh\necho "$@" > {started}\n')
    from wraithdock.node import cli as node_cli

    assert node_cli.rpc("display", {}) == {"v": 1, "display": sessions.DISPLAY}
    assert started.read_text().split() == ["--user", "start", "wraithdock-display@100"]


def test_an_app_that_dies_while_starting_is_reported_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Xpra writes the pid of what it starts and keeps its exit code: a crash at start is said
    now, with the code, instead of after the whole wait."""
    gone = subprocess.Popen(["true"])
    gone.wait()
    runtime = tmp_path / "run"
    (runtime / "xpra/100").mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    fake_tools(tmp_path, monkeypatch, 'echo "_NET_CLIENT_LIST(WINDOW): window id #"')
    (tmp_path / "xpra").write_text(
        "#!/bin/sh\n"
        f'if [ "$2" = ":100" ] && [ "$3" = "start" ]; then echo {gone.pid} > '
        f"{runtime}/xpra/100/blender.pid; fi\n"
        'if [ "$1" = "info" ]; then\n'
        "  echo \"child.7.command='blender'\"; echo child.7.pid=" + str(gone.pid) + "\n"
        "  echo child.7.dead=True; echo child.7.returncode=134\n"
        "fi\n"
    )
    clock = iter(float(t) for t in range(100))
    result = sessions.launch_waiting(
        "gui", argv=["blender"], wait=60, now=lambda: next(clock), sleep=lambda _: None
    )
    assert result == ("gui:100:blender", "exited", 134)
    assert next(clock) < 5  # said at once, not after the wait


def test_a_launcher_that_hands_off_and_exits_cleanly_is_still_waited_for() -> None:
    info = (
        "child.3.command='code'\nchild.3.pid=111\nchild.3.dead=True\nchild.3.returncode=0\n"
        "child.9.command='blender'\nchild.9.pid=222\nchild.9.dead=True\nchild.9.returncode=134\n"
    )
    assert sessions.child_exit(info, 111) == 0
    assert sessions.child_exit(info, 222) == 134
    assert sessions.child_exit(info, 333) is None


def test_an_app_gets_its_remote_display_arguments_only_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blender's Vulkan backend cannot present on Xpra's virtual display: started there it
    takes OpenGL, as the 3D workload says; the node's own screen keeps its default."""
    apps = tmp_path / "applications"
    apps.mkdir()
    (apps / "blender.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Blender\nExec=blender %F\n"
    )
    args = tmp_path / "remote-args.json"
    args.write_text(
        json.dumps({"schema": 1, "apps": {"blender.desktop": ["--gpu-backend", "opengl"]}})
    )
    read = sessions.desktop_entries
    monkeypatch.setattr(sessions, "desktop_entries", lambda: read([apps]))
    started: list[list[str]] = []
    monkeypatch.setattr(sessions, "ensure_display", lambda _d: None)
    monkeypatch.setattr(sessions, "_start", started.append)
    monkeypatch.setattr(sessions, "REMOTE_ARGS", args)
    sessions.launch("gui", "blender.desktop")
    assert started[-1][-3:] == ["blender", "--gpu-backend", "opengl"]
    args.write_text("not json")  # a broken file never stops a start
    sessions.launch("gui", "blender.desktop")
    assert started[-1][-1] == "blender"


def test_a_terminal_app_gets_its_own_tmux_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """The client opens a terminal on exactly that session; it ends, and the terminal closes,
    when the app quits. A window in the shared session had no terminal to show it."""
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(sessions, "_ensure_tmux", lambda: None)

    def tmux(*argv: str) -> str:
        ran.append(argv)
        return argv[argv.index("-s") + 1] + "\n"

    monkeypatch.setattr(sessions, "_run", tmux)
    session = sessions.launch("tui", argv=["/usr/bin/btop", "--utf-force"])
    name = session.removeprefix("tui:")
    assert re.fullmatch(r"btop-[0-9a-f]{4}", name)
    assert ran[-1][:4] == ("tmux", "new-session", "-d", "-P")
    assert ran[-1][-3:] == ("--", "/usr/bin/btop", "--utf-force")
    stopped: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **_: stopped.append(argv))
    sessions.stop(session)
    sessions.stop("tui:wd:@6")  # a window from before: only that window
    assert stopped == [
        ["tmux", "kill-session", "-t", f"={name}"],
        ["tmux", "kill-window", "-t", "wd:@6"],
    ]


# -- apps on the remote display, and ending them (NODE-09, NODE-12) --------------------------------


@contextlib.contextmanager
def a_process(*argv: str) -> Iterator[subprocess.Popen[str]]:
    """Killed on the way out, so a failed assertion does not wait for it to end by itself."""
    with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True) as process:
        try:
            yield process
        finally:
            process.kill()


def a_display_with_an_app(monkeypatch: pytest.MonkeyPatch, pid: int) -> None:
    """One window of `pid` on :100, as the window list, its properties and Xpra report it."""
    answers = {
        "_NET_CLIENT_LIST": "_NET_CLIENT_LIST(WINDOW): window id # 0x400007\n",
        "_NET_WM_PID": f"_NET_WM_PID(CARDINAL) = {pid}\n"
        '_NET_WM_NAME(UTF8_STRING) = "Neu \\"1\\""\n',
    }

    def run(*argv: str, **_: object) -> str:
        if argv[0] == "xprop":
            return next((text for key, text in answers.items() if key in argv), "")
        return ""

    monkeypatch.setattr(sessions, "_run", run)
    monkeypatch.setattr(sessions, "windows", lambda _d: {"0x400007"})
    monkeypatch.setattr(sessions, "_on_display", lambda p, _d: p == pid)


def test_the_apps_on_a_display_are_listed_with_their_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with a_process("sleep", "60") as app:
        a_display_with_an_app(monkeypatch, app.pid)
        [found] = sessions.display_apps(100)
    assert found["command"] == "sleep" and found["windows"] == ['Neu "1"']
    assert re.fullmatch(rf"app:100:{app.pid}:\d+", found["id"])


def test_an_app_xpra_started_is_listed_without_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    with a_process("sleep", "60") as app:
        info = (
            f"child.2.name=xvfb\nchild.2.pid=1\nchild.2.dead=False\n"
            f"child.5.name=sleep\nchild.5.pid={app.pid}\nchild.5.dead=False\n"
            "child.6.name=gone\nchild.6.pid=4194000\nchild.6.dead=True\n"
        )
        monkeypatch.setattr(sessions, "_run", lambda *a, **_: info if a[0] == "xpra" else "")
        monkeypatch.setattr(sessions, "windows", lambda _d: set())
        monkeypatch.setattr(sessions, "_on_display", lambda _p, _d: True)
        found = sessions.display_apps(100)
    assert [(a["pid"], a["windows"]) for a in found] == [(app.pid, [])]


def test_ending_an_app_ends_one_that_ignores_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hung app does not react to SIGTERM, and what it started must not stay behind."""
    script = "trap '' TERM; sleep 60 & echo $!; wait; sleep 60"
    with a_process("sh", "-c", script) as app:
        assert app.stdout is not None
        child = int(app.stdout.readline())
        a_display_with_an_app(monkeypatch, app.pid)
        [found] = sessions.display_apps(100)
        sessions.stop(found["id"], grace=0.2)
        assert app.wait(5) == -9
    assert not sessions._running(child)


def test_only_an_app_of_that_display_is_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pids are used again and a window names any pid it likes: the id carries the start time,
    and only a process in the display's own unit is an app of it."""
    with a_process("sleep", "60") as other:
        a_display_with_an_app(monkeypatch, other.pid)
        [found] = sessions.display_apps(100)
        for wrong in (f"app:100:{other.pid}:1", "app:100:1:1", "app:100:x:y"):
            with pytest.raises((LookupError, ValueError)):
                sessions.stop(wrong)
        monkeypatch.setattr(sessions, "_on_display", lambda _p, _d: False)
        assert sessions.display_apps(100) == []
        with pytest.raises(LookupError):
            sessions.stop(found["id"])
        assert other.poll() is None


def test_a_tool_that_hangs_in_the_kernel_never_holds_the_answer(tmp_path: Path) -> None:
    """`lspci` can block for good in the kernel (a device that does not wake up): the request
    then lived on and kept its SSH session, ten of them all sshd allows per connection."""
    started = time.monotonic()
    assert sessions._run("sh", "-c", "echo partial; exec sleep 30", timeout=0.2) == ""
    assert time.monotonic() - started < 5
    assert sessions._run(str(tmp_path / "missing")) == ""


def test_the_display_keeps_remote_apps_off_the_node_s_own_desktop() -> None:
    """Xpra's OpenGL probe restores an old environment over the private session bus: apps then
    used the node's desktop portal, and their file dialogs opened on the node's own screen."""
    unit = Path("src/wraithdock/node/units/wraithdock-display@.service").read_text()
    assert "--opengl=no" in unit
    for leak in ("SWAYSOCK", "I3SOCK", "TILEWINSOCK", "WAYLAND_DISPLAY"):
        assert leak in unit
    argv = sessions.desktop_argv(201, ["app"])
    assert "--opengl=no" in argv
    assert any(a.startswith("--property=UnsetEnvironment=") and "SWAYSOCK" in a for a in argv)


def test_a_dead_display_does_not_empty_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`xpra list` asks the socket of a dead display again and takes about 10 s for it."""
    waits: dict[str, float] = {}

    def run(*argv: str, timeout: float = tools.TOOL_WAIT) -> str:
        waits[" ".join(argv[:2])] = timeout
        return "\tLIVE session at :100\n" if argv == ("xpra", "list") else ""

    monkeypatch.setattr(sessions, "_run", run)
    monkeypatch.setattr(sessions, "windows", lambda _d: set())
    assert [d["display"] for d in sessions.sessions(tmp_path)["displays"]] == [100]
    assert 12 <= waits["xpra list"] < 20  # the client gives the whole request 20 s


def test_a_workload_is_added_with_a_full_upgrade_never_from_stale_package_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PROF-15: the mirror keeps only the newest versions, so the lists of the day the stick was
    built lead to 404s; fresh lists without the upgrade would be a partial one (PROF-10)."""
    from wraithdock.node import updates

    logged: list[str] = []
    ran: list[list[str]] = []
    monkeypatch.setattr(updates, "log", lambda message, run=None: logged.append(message))
    monkeypatch.setattr(updates, "record", lambda action, names: None)

    def fake(argv: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def snapshot(run: object) -> str:
        ran.append(["snapshot"])
        return "/.snapshots/@-pre-update-1"

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(updates, "pre_update_snapshot", snapshot)
    run = FakeRun({"pacman -Qu": ["linux 7.3.8-1 -> 7.3.9-1\n"]})
    assert updates.workloads_change("add", ["go"], run) == 0
    assert ran[:2] == [["pacman", "-Sy"], ["snapshot"]]
    assert ran[2][:3] == ["pacman", "-Su", "--needed"] and "go" in ran[2]
    assert any("this update changes linux" in m for m in logged)  # PROF-11

    ran.clear()

    def broken(run: object) -> str:
        raise RuntimeError("pre-update snapshot failed: no space")

    monkeypatch.setattr(updates, "pre_update_snapshot", broken)
    assert updates.workloads_change("add", ["go"], run) == 1
    assert ran == [["pacman", "-Sy"]]  # without the way back nothing is upgraded


# -- remote unlock over Wi-Fi (IMG-50, AC-9b) ----------------------------------------------------

HOME_WIFI = """[connection]
id=Home
type=wifi
autoconnect-priority=5

[wifi]
mode=infrastructure
ssid=IEEE

[wifi-security]
key-mgmt=wpa-psk
psk=password

[ipv4]
method=auto
"""


def test_a_wpa_network_goes_in_as_its_derived_key_never_as_the_passphrase() -> None:
    block = unlock.wifi_network(HOME_WIFI)
    assert block is not None
    assert "password" not in block
    assert "ssid=49454545" in block  # "IEEE", hex: any byte of a name is safe
    # IEEE 802.11i-2004 H.4.1, test vector 1
    assert "psk=f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e" in block
    assert "key_mgmt=WPA-PSK" in block and "priority=5" in block


@pytest.mark.skipif(shutil.which("wpa_passphrase") is None, reason="needs wpa_supplicant")
def test_the_derived_key_is_the_one_wpa_passphrase_derives() -> None:
    """The oracle: wpa_supplicant's own tool, the passphrase on its stdin."""
    for ssid, phrase in (("HomeNet", "correct horse battery"), ("Café 5G", "x-y-z 12345 ~!")):
        done = subprocess.run(
            ["wpa_passphrase", ssid], input=phrase, capture_output=True, text=True, check=True
        )
        want = next(x.strip() for x in done.stdout.splitlines() if x.strip().startswith("psk="))
        text = HOME_WIFI.replace("ssid=IEEE", f"ssid={ssid}").replace(
            "psk=password", f"psk={phrase}"
        )
        block = unlock.wifi_network(text)
        assert block is not None and want in block


def test_sae_open_hidden_and_byte_names_and_what_stays_out() -> None:
    sae = unlock.wifi_network(HOME_WIFI.replace("key-mgmt=wpa-psk", "key-mgmt=sae"))
    assert sae is not None and 'sae_password="password"' in sae and "ieee80211w=2" in sae
    opened = HOME_WIFI.split("[wifi-security]")[0].replace("mode=infrastructure", "hidden=true")
    block = unlock.wifi_network(opened)
    assert block is not None and "key_mgmt=NONE" in block and "scan_ssid=1" in block
    raw = unlock.wifi_network(HOME_WIFI.replace("ssid=IEEE", "ssid=73;10;34;125;"))
    assert raw is not None and "ssid=490a227d" in raw  # NetworkManager's list of bytes
    escaped = unlock.wifi_network(HOME_WIFI.replace("ssid=IEEE", r"ssid=My\sNet"))
    assert escaped is not None and f"ssid={b'My Net'.hex()}" in escaped
    for out in (
        HOME_WIFI.replace("key-mgmt=wpa-psk", "key-mgmt=wpa-eap"),  # enterprise
        HOME_WIFI.replace("psk=password", "psk-flags=1"),  # the secret lives in an agent
        HOME_WIFI.replace("key-mgmt=wpa-psk", "key-mgmt=none\nwep-key0=abcde"),  # WEP
        HOME_WIFI.replace("type=wifi", "type=ethernet"),
        HOME_WIFI.replace("[connection]\n", "[connection]\nautoconnect=false\n"),
        HOME_WIFI.replace("mode=infrastructure", "mode=ap"),
        HOME_WIFI.replace("psk=password", "psk=short"),  # no valid WPA passphrase
        HOME_WIFI.replace("key-mgmt=wpa-psk", "key-mgmt=sae").replace("psk=password", 'psk=a"b\\c'),
        "not a keyfile",
    ):
        assert unlock.wifi_network(out) is None, out


def test_the_initramfs_gets_the_ticked_networks_and_follows_their_changes(
    node: state.State,
) -> None:
    root = _unlock_root(node)
    conf = root / unlock.BASE / "wifi.conf"
    assert conf.exists() and conf.stat().st_mode & 0o777 == 0o600
    assert "network={" not in conf.read_text()  # no Wi-Fi known: nothing to join
    nm = root / "etc/NetworkManager/system-connections"
    nm.mkdir(parents=True)
    (nm / "home.nmconnection").write_text(HOME_WIFI)
    (nm / "work.nmconnection").write_text(HOME_WIFI.replace("key-mgmt=wpa-psk", "key-mgmt=wpa-eap"))
    unlock.allow(root, [b"IEEE"])
    assert unlock.wifi(root) == 1
    assert conf.read_text().count("network={") == 1 and "password" not in conf.read_text()
    units = root / "etc/systemd/system"
    assert (units / "sysinit.target.wants" / unlock.WIFI_UNIT).is_symlink()
    service = (units / unlock.WIFI_UNIT).read_text()
    assert "InitrdBinary=/usr/bin/wpa_supplicant" in service
    assert f"source=/{unlock.BASE}/wifi.conf mode=600" in service
    for crypto in ("ccm", "ctr", "gcm", "cmac"):  # mac80211 asks for these by name, at run time
        assert f"add_module {crypto}?\n" in service  # mkinitcpio keeps quotes literally
    network = root / unlock.BASE / "wifi.network"
    assert "Type=wlan" in network.read_text() and "ClientIdentifier=mac" in network.read_text()
    assert "/etc/NetworkManager/system-connections" in unlock.REBUILD_PATH
    assert "unlock-wifi" in unlock.REBUILD_SERVICE
    script = (root / unlock.BASE / "wifi.sh").read_text()
    assert script.startswith("#!/bin/sh\n") and "wireless" in script


@pytest.mark.os_integration
@pytest.mark.skipif(
    not (shutil.which("wpa_supplicant") and shutil.which("unshare")), reason="needs wpa_supplicant"
)
def test_wpa_supplicant_itself_takes_the_initramfs_networks(node: state.State) -> None:
    """IMG-50 with the real wpa_supplicant as the oracle: it reads the file the initramfs gets
    and keeps running (an empty ctrl_interface= made it exit at once, every 3 s, at boot)."""
    root = _unlock_root(node)
    nm = root / "etc/NetworkManager/system-connections"
    nm.mkdir(parents=True)
    (nm / "home.nmconnection").write_text(HOME_WIFI)
    unlock.allow(root, [b"IEEE"])
    assert unlock.wifi(root) == 1
    conf = root / unlock.BASE / "wifi.conf"
    argv = ["unshare", "-rn", "wpa_supplicant", "-D", "none", "-i", "lo", "-c", str(conf)]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as run:
        try:
            out, _ = run.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            run.kill()
            out, _ = run.communicate()
            return  # still running with the network: what the initramfs needs
    raise AssertionError(f"wpa_supplicant exited {run.returncode}: {out.decode(errors='replace')}")


def test_the_wifi_script_joins_the_first_wireless_interface(tmp_path: Path) -> None:
    """The initramfs names interfaces its own way: the script finds the radio itself."""
    net = tmp_path / "sys/class/net"
    (net / "enp3s0").mkdir(parents=True)
    (net / "wlp2s0/wireless").mkdir(parents=True)
    conf = tmp_path / "unlock.conf"
    conf.write_text("network={\n}\n")
    fake = tmp_path / "wpa_supplicant"
    fake.write_text('#!/bin/sh\necho "$@"\n')
    fake.chmod(0o755)
    script = unlock.WIFI_SCRIPT.replace("/sys/class/net", str(net))
    script = script.replace("/usr/bin/wpa_supplicant", str(fake))
    script = script.replace("/etc/wpa_supplicant/unlock.conf", str(conf))
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=10)
    assert done.stdout.split() == ["-i", "wlp2s0", "-c", str(conf)]
    conf.write_text("update_config=0\n")  # no network known
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=10)
    assert done.returncode == 0 and done.stdout == ""


def test_only_the_networks_ticked_for_boot_unlock_go_into_the_initramfs(node: state.State) -> None:
    """IMG-50: the owner ticks each network; none is ticked unless asked for."""
    root = _unlock_root(node)
    nm = root / "etc/NetworkManager/system-connections"
    nm.mkdir(parents=True)
    (nm / "home.nmconnection").write_text(HOME_WIFI)
    (nm / "cafe.nmconnection").write_text(HOME_WIFI.replace("ssid=IEEE", "ssid=Cafe"))
    conf = root / unlock.BASE / "wifi.conf"
    assert unlock.wifi(root) == 0 and "network={" not in conf.read_text()  # nothing ticked
    assert unlock.allow(root, [b"IEEE"])
    assert not unlock.allow(root, [b"IEEE"])  # the same choice: no new initramfs
    assert unlock.wifi(root) == 1 and "ssid=49454545" in conf.read_text()
    assert unlock.allowed(root) == {b"IEEE"}
    assert (root / unlock.TICKED).stat().st_mode & 0o777 == 0o644  # names only, as nmcli shows
    assert f"PathChanged=/{unlock.TICKED}" in unlock.REBUILD_PATH
    assert cli.main(["unlock-wifi", "--root", str(root), "--allow-hex", b"Cafe".hex()]) == 0
    assert unlock.allowed(root) == {b"Cafe"} and "ssid=43616665" in conf.read_text()
    assert cli.main(["unlock-wifi", "--root", str(root), "--allow-hex"]) == 0  # none any more
    assert "network={" not in conf.read_text()
    with pytest.raises(SystemExit):
        cli.main(["unlock-wifi", "--root", str(root), "--allow-hex", "zz"])
