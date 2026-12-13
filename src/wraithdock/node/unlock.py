"""Remote unlock from the initramfs (PRD-02 IMG-32, AC-9).

mkinitcpio-systemd-tool provisions `wraithdock-unlock.service` into the initramfs: dropbear with a
host key of its own, root's only login being the pre-bound client keys, and each key forced to
`systemd-tty-ask-password-agent --query`, which answers the same password request the console
shows. The initramfs lies unencrypted on the ESP, so nothing of the node's identity goes in: not
the OpenSSH host keys (a separate unlock key instead, pinned by the client on its own), and no
password hash (root's is replaced by `*`, which dropbear accepts for key logins and nothing else).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

BASE = Path("etc/wraithdock/unlock")
AGENT = "/usr/bin/systemd-tty-ask-password-agent"
UNIT = "wraithdock-unlock.service"
# The client may arrive before sd-encrypt asks: wait for the request, then answer it once.
WAIT = "until ls /run/systemd/ask-password/ask.* >/dev/null 2>&1; do sleep 1; done"
OPTIONS = (
    f'command="{WAIT}; exec {AGENT} --query",'
    "no-port-forwarding,no-agent-forwarding,no-X11-forwarding"
)

SERVICE = f"""[Unit]
Description=WraithDock remote unlock (initramfs SSH, IMG-32)
ConditionPathExists=/etc/initrd-release
DefaultDependencies=no
Requires=initrd-network.service
After=initrd-network.service
Before=cryptsetup-pre.target

[Service]
ExecStart=/usr/bin/dropbear -F -E -s -j -k -p 22 -r /etc/dropbear/dropbear_ed25519_host_key
Restart=always
RestartSec=3s

[Install]
WantedBy=sysinit.target

[X-SystemdTool]
InitrdPath=/etc/dropbear/dropbear_ed25519_host_key mode=600
InitrdPath=/root/.ssh/authorized_keys source=/{BASE}/authorized_keys mode=600
InitrdPath=/etc/passwd source=/{BASE}/passwd replace=yes
InitrdPath=/etc/group source=/{BASE}/group replace=yes
InitrdPath=/etc/shadow source=/{BASE}/shadow replace=yes mode=600
InitrdBinary={AGENT}
InitrdPath=/var/run/ create=yes
InitrdPath=/var/run/utmp create=yes
InitrdPath=/var/log/ create=yes
InitrdPath=/var/log/lastlog create=yes
InitrdPath=/var/log/wtmp create=yes
InitrdPath=/var/log/btmp create=yes
"""

REBUILD = "wraithdock-unlock-keys"
# A binding added or revoked changes the keys; the initramfs on the ESP must follow (TRUST-21).
REBUILD_PATH = f"""[Unit]
Description=WraithDock remote unlock keys changed

[Path]
PathChanged=/{BASE}/authorized_keys

[Install]
WantedBy=paths.target
"""
REBUILD_SERVICE = """[Unit]
Description=Rebuild the initramfs with the current remote unlock keys (TRUST-21)

[Service]
Type=oneshot
ExecStart=/usr/bin/mkinitcpio -P
"""

# Upstream's default matches eth* only; the initramfs names interfaces predictably (enp…).
# networkd would ask with its DUID and get another lease than NetworkManager, which asks by MAC,
# holds for the running node; by MAC both get the address the managers know (#197).
NETWORK = (
    "[Match]\nType=ether\n\n[Network]\nDHCP=yes\n\n"
    "[DHCPv4]\nSendHostname=yes\nClientIdentifier=mac\n"
)


def accounts(root: Path) -> dict[str, str]:
    """root (with the initramfs's /bin/sh) and the systemd-* accounts networkd and resolved run
    as; no password hashes."""

    def keep(line: str) -> bool:
        name = line.split(":", 1)[0]
        return name == "root" or name.startswith("systemd-")

    out = {}
    for name in ("passwd", "group", "shadow"):
        lines = [x for x in (root / "etc" / name).read_text().splitlines() if keep(x)]
        if name == "shadow":
            lines = [":".join([x.split(":")[0], "*", *x.split(":")[2:]]) for x in lines]
        if name == "passwd":  # dropbear refuses a login whose shell the initramfs lacks
            lines = [":".join([*x.split(":")[:6], "/bin/sh"]) if x.startswith("root:") else x
                     for x in lines]  # fmt: skip
        out[name] = "\n".join(lines) + "\n"
    return out


def setup(root: Path, chroot: tuple[str, ...] = ("arch-chroot",)) -> None:
    base = root / BASE
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, text in accounts(root).items():
        (base / name).write_text(text)
        (base / name).chmod(0o600 if name == "shadow" else 0o644)
    keys = base / "authorized_keys"
    if not keys.exists():
        keys.write_text("")
    keys.chmod(0o600)
    key = base / "host_key"
    if not key.exists():
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "wraithdock unlock", "-f", key],
            check=True,
        )
    (root / "etc/dropbear").mkdir(parents=True, exist_ok=True)
    inside = f"/{BASE}/host_key"
    target = "/etc/dropbear/dropbear_ed25519_host_key"
    (root / target.lstrip("/")).unlink(missing_ok=True)
    jail = [*chroot, str(root)] if root != Path("/") else []  # a running node converts in place
    subprocess.run(
        [*jail, "dropbearconvert", "openssh", "dropbear", inside, target],
        check=True,
        capture_output=True,
    )
    network = root / "etc/mkinitcpio-systemd-tool/network/initrd-network.network"
    network.parent.mkdir(parents=True, exist_ok=True)
    network.write_text(NETWORK)
    units = root / "etc/systemd/system"
    units.mkdir(parents=True, exist_ok=True)
    (units / UNIT).write_text(SERVICE)
    (units / f"{REBUILD}.path").write_text(REBUILD_PATH)
    (units / f"{REBUILD}.service").write_text(REBUILD_SERVICE)
    subprocess.run(
        ["systemctl", "--root", str(root), "enable", UNIT, f"{REBUILD}.path"], check=True
    )


def sync(root: Path, login_pubkeys: list[str]) -> bool:
    """The initramfs's authorized keys: every bound manager's login key, forced to the password
    agent (TRUST-21). Rewritten only on a change, which the path unit turns into a new initramfs."""
    keys = root / BASE / "authorized_keys"
    text = "".join(f"{OPTIONS} {' '.join(k.split()[:2])}\n" for k in sorted(set(login_pubkeys)))
    if keys.exists() and keys.read_text() == text:
        return False
    tmp = keys.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.chmod(0o600)
    tmp.replace(keys)
    return True


def pin(root: Path) -> str:
    """The unlock host key the managers pin, apart from the node's own."""
    return " ".join((root / BASE / "host_key.pub").read_text().split()[:2])


def enabled(root: Path) -> bool:
    return (root / BASE / "host_key.pub").exists()
