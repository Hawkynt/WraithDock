"""Remote unlock of a headless stick (PRD-02 IMG-32, AC-9; checklist 2.17).

A stick built with remote unlock and pre-bound to a client in the builder container boots with no
one at its console. The client types the passphrase over SSH into the initramfs; a key the stick
was never given is refused there.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from harness.qemu import PASSPHRASE, Builder, Machine
from wraithdock.stick import model

pytestmark = pytest.mark.end_to_end

CONFIG = model.StickConfig(
    hostname="wd-unlock", users=(model.User("dev"),), workloads=("core",), remote_unlock=True
)
SSH = "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes -p 2222"


@pytest.fixture(scope="module")
def stick(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Builder]:
    work = tmp_path_factory.mktemp("unlock")
    (work / "sentinel.img").write_bytes(b"\0" * 2**20)
    with Builder(work) as builder:
        builder.sh("wraithdock prebind-request /work/req.json")
        builder.create(model.dumps(CONFIG), extra="--prebind /work/req.json")
        builder.sh("wraithdock prebind-import /work/req.reply.json")
        yield builder


def test_pre_bound_client_unlocks_and_strangers_are_refused(stick: Builder) -> None:
    machine = Machine(stick, "stick.img", forward=",hostfwd=tcp::2222-:22")
    try:
        machine.expect(r"[Pp]assphrase for .*wd-unlock")  # nobody answers at the console
        stick.sh("ssh-keygen -q -t ed25519 -N '' -f /work/stranger")
        refused = stick.sh(f"ssh {SSH} -i /work/stranger root@127.0.0.1 true 2>&1 || true")
        assert "Permission denied" in refused or "publickey" in refused
        stick.sh(
            "wraithdock unlock wd-unlock --address 127.0.0.1 --port 2222 --passphrase-fd 3 "
            f"3< <(printf %s '{PASSPHRASE}')"
        )
        machine.expect(r"wd-unlock login:", 600)
    finally:
        machine.kill()
