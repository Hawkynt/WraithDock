"""An existing stick changed on the builder (PRD-02 IMG-47): unlocked with its passphrase, its
system mounted as the creation mounts it, and the node's own change (`node.configure.apply`) run
in a chroot by `reconfigure.for_stick`, without what needs a running system.

Runs as root (pkexec, like `create`); every secret arrives on stdin.
"""

from __future__ import annotations

import json
import re
import secrets as random
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from wraithdock.stick import build, model, reconfigure
from wraithdock.stick.build import MNT, Step
from wraithdock.stick.secrets import Secret

Log = Callable[[str], None]


def partitions(device: str) -> tuple[str, str]:
    """The ESP and the LUKS root of a stick the creation partitioned (IMG-01)."""
    target = build.Target(device, 0, False)
    return target.partition(1), target.partition(2)


def subvolume_mounts(fstab: str, mapper: str) -> list[Step]:
    """Every Btrfs subvolume the stick's fstab mounts below /, on the mapper this run opened."""
    steps = []
    for line in fstab.splitlines():
        fields = line.split()
        if len(fields) < 4 or fields[2] != "btrfs" or fields[1] == "/":
            continue
        if not re.search(r"(^|,)subvol=@\w", fields[3]):
            continue
        steps.append(
            Step(
                f"mount {fields[1]}", ("mount", "--mkdir", "-o", fields[3], mapper, MNT + fields[1])
            )  # fmt: skip
        )
    return steps


@contextmanager
def opened(device: str, passphrase: Secret, log: Log) -> Iterator[str]:
    """The stick's system at MNT for the duration; unmounted and closed whatever happens."""
    esp, root = partitions(device)
    name = f"wd-change-{random.token_hex(4)}"
    mapper = f"/dev/mapper/{name}"
    close = [
        Step("unmount", ("umount", "--recursive", MNT), teardown=True),
        Step("close the root", ("cryptsetup", "close", name), teardown=True),
    ]
    first = [
        Step(
            "open the root",
            ("cryptsetup", "open", "--key-file", "-", root, name),
            stdin="passphrase",
        ),  # fmt: skip
        Step("mount @", ("mount", "--mkdir", "-o", f"{build.MOUNT_OPTIONS},subvol=@", mapper, MNT)),
    ]
    try:  # a failed step stops the run; `finally` closes what got that far
        build.run(first, {"passphrase": passphrase.reveal}, log)
        fstab = (Path(MNT) / "etc/fstab").read_text()
        esp_mount = Step("mount the ESP", ("mount", "--mkdir", "-o", "umask=0077", esp,
                                           f"{MNT}/boot"))  # fmt: skip
        build.run([*subvolume_mounts(fstab, mapper), esp_mount], {}, log)
        yield root
    finally:
        build.teardown(close, {}, log)


def read(root: Path = Path(MNT)) -> model.StickConfig:
    """The stick's profile: kept since its creation, else read back from its files."""
    kept = reconfigure.current(root)
    if kept is not None:
        return kept
    node = json.loads((root / "var/lib/wraithdock/node.json").read_text())
    return reconfigure.derive(root, str(node.get("user", "dev")), str(node["hostname"]))


def change(device: str, request: bytes, log: Log) -> int:
    """Applies a wizard's change request (the node's own format) to the stick in `device`."""
    from wraithdock.node import configure

    _, _, sources, _, held = configure.parse(request)
    if sources != "here":  # a stick at rest is built for on this machine, which runs this (#208)
        held.wipe()
        log("refused: sources: a stick's components are built on the machine that changes it")
        return 2
    if held.passphrase is None:
        log("refused: passphrase: the stick's passphrase is needed to open it")
        return 2
    try:
        with opened(device, held.passphrase, log) as root:
            return configure.apply(
                request, Path(MNT), device=lambda: root, log=log, shape=reconfigure.for_stick
            )
    except RuntimeError as e:
        log(f"failed: {e}")
        return 1
    finally:
        held.wipe()


def show(device: str, passphrase: Secret, log: Log) -> str:
    with opened(device, passphrase, log):
        return model.dumps(read())


def unlocks(device: str, passphrase: Secret) -> bool:
    """Whether the passphrase opens the stick's root, without opening it."""
    _, root = partitions(device)
    done = subprocess.run(
        ["cryptsetup", "open", "--test-passphrase", "--key-file", "-", root],
        input=passphrase.reveal(), capture_output=True, check=False,
    )  # fmt: skip
    return done.returncode == 0
