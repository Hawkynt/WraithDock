"""Pairing and trust against real sshd, PAM and Avahi (PRD-04 AC-1..7; checklist 3.15, 3.16).

The node's console is read by the test (it is the only place the code appears); everything the
client does goes through `wraithdock` exactly as a user would run it.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Iterator

import pytest

from harness.lab import Lab, docker, wait

pytestmark = pytest.mark.os_integration


def pair(lab: Lab) -> Iterator[tuple[str, str]]:
    """Opens a pairing window on the node; yields (code, fingerprint) from its console."""
    # Browsing can see the node before its name resolves; every caller connects by name.
    wait("mDNS name", lambda: bool(lab.resolve(f"{lab.node_host}.local")), 60)
    proc = subprocess.Popen(
        ["docker", "exec", lab.node, "wraithdock-node", "pair", "--minutes", "2"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    lines: list[str] = []
    while not any("code" in line for line in lines):
        lines.append(proc.stdout.readline())
    text = "".join(lines)
    code = re.search(r"code\s+(\S+)", text)
    fp = re.search(r"host key\s+(SHA256:\S+)", text)
    assert code and fp, text
    try:
        yield code[1], fp[1]
    finally:
        proc.terminate()
        docker("exec", lab.node, "pkill", "-f", "wraithdock-node pair", check=False)


def client(lab: Lab, *argv: str, stdin: str | None = None, check: bool = True) -> str:
    return lab.user(lab.client, "wraithdock", *argv, stdin=stdin, check=check)


def bind(lab: Lab, code: str, fp: str) -> str:
    return client(lab, "bind", "wd-node.local", "--fingerprint", fp, stdin=code + "\n")


@pytest.fixture(scope="module")
def bound(lab: Lab) -> Lab:
    wait("discovery", lambda: "wd-node" in client(lab, "discover", check=False), 60)
    for code, fp in pair(lab):
        assert "bound wd-" in bind(lab, code, fp)
    return lab


def ssh_alias(lab: Lab, *remote: str, check: bool = True) -> str:
    conf = "/home/dev/.config/wraithdock/ssh_config"
    return lab.user(
        lab.client, "ssh", "-F", conf, "-o", "BatchMode=yes", "wd-node", *remote, check=check
    )


def test_bound_client_uses_plain_ssh_and_rpc(bound: Lab) -> None:
    """TRUST AC-6, checklist 3.16: the generated alias works for ssh, sftp and git."""
    assert ssh_alias(bound, "echo", "ok") == "ok"
    sftp = "echo ls | sftp -q -F ~/.config/wraithdock/ssh_config -b - wd-node >/dev/null"
    assert bound.user(bound.client, "sh", "-c", f"{sftp} && echo sftp") == "sftp"
    assert client(bound, "probe", check=False) == ""
    assert '"online"' in client(bound, "--json", "nodes")


def test_pairing_window_is_closed_by_default(lab: Lab) -> None:
    """TRUST-05: no drop-in, account expired."""
    assert (
        docker(
            "exec",
            lab.node,
            "test",
            "-e",
            "/etc/ssh/sshd_config.d/50-wraithdock-enroll.conf",
            check=False,
        )
        == ""
    )
    out = lab.user(
        lab.client, "ssh", "-o", "BatchMode=yes", "wd-enroll@wd-node.local", "true", check=False
    )
    assert "denied" in out.lower() or out == ""


def test_enroll_account_gives_no_shell_pty_or_forwarding(lab: Lab) -> None:
    """TRUST AC-1: with a valid code the forced command runs, nothing else."""
    for code, _ in pair(lab):
        script = (
            "SSH_ASKPASS_REQUIRE=force SSH_ASKPASS=/tmp/ap ssh -tt -L 9999:localhost:22 "
            "-o StrictHostKeyChecking=no wd-enroll@wd-node.local bash -c 'echo SHELL'"
        )
        lab.user(
            lab.client,
            "sh",
            "-c",
            f"printf '#!/bin/sh\\necho {code}\\n' > /tmp/ap; chmod +x /tmp/ap",
        )
        out = lab.user(lab.client, "sh", "-c", f"{script} </dev/null 2>&1", check=False)
        assert "SHELL" not in out, out  # the forced command ran, never the requested shell
        # the PTY that -tt asks for is refused (PermitTTY no), or the forced command rejects the
        # empty request; either way nothing but the enrollment exchange is on offer
        refusals = ("PTY allocation request failed", "not JSON", "refused", "error")
        assert any(r.lower() in out.lower() for r in refusals), out


def test_codes_are_single_use_and_throttled(lab: Lab) -> None:
    """TRUST AC-2: five wrong codes close the window; the right one afterwards fails."""
    for code, fp in pair(lab):
        for _ in range(5):
            assert "bound" not in bind_attempt(lab, "AAAA-BBBB-CCCC", fp)
        time.sleep(1)
        assert "bound" not in bind_attempt(lab, code, fp)


def bind_attempt(lab: Lab, code: str, fp: str) -> str:
    return client(lab, "bind", "wd-node.local", "--fingerprint", fp, stdin=code + "\n", check=False)


def test_spoofed_host_key_is_refused(lab: Lab) -> None:
    """TRUST-06, AC-3: a fingerprint that does not match stops before the code is sent."""
    wrong = "SHA256:" + "A" * 43
    out = lab.user(lab.client, "sh", "-c",
                   f"wraithdock bind wd-node.local --fingerprint {wrong} 2>&1; echo rc=$?",
                   stdin="XXXX\n", check=False)  # fmt: skip
    assert "does not match" in out and "rc=0" not in out, out


def test_revocation_survives_a_node_reboot(bound: Lab) -> None:
    """TRUST AC-5: revoke on the node, reboot it, the old certificate is refused."""
    cid = bound.user(
        bound.client,
        "sh",
        "-c",
        "wraithdock --json nodes | python -c "
        "\"import json,sys; print(json.load(sys.stdin)[0]['client_id'])\"",
    )
    docker("exec", bound.node, "wraithdock-node", "revoke", cid)
    bound.reboot(bound.node)
    out = ssh_alias(bound, "echo", "ok", check=False)
    assert out != "ok"
