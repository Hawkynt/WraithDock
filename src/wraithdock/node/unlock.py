"""Remote unlock from the initramfs (PRD-02 IMG-32, AC-9).

mkinitcpio-systemd-tool provisions `wraithdock-unlock.service` into the initramfs: dropbear with a
host key of its own, root's only login being the pre-bound client keys, and each key forced to
`systemd-tty-ask-password-agent --query`, which answers the same password request the console
shows. The initramfs lies unencrypted on the ESP, so nothing of the node's identity goes in: not
the OpenSSH host keys (a separate unlock key instead, pinned by the client on its own), and no
password hash (root's is replaced by `*`, which dropbear accepts for key logins and nothing else).
"""

from __future__ import annotations

import configparser
import hashlib
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

BASE = Path("etc/wraithdock/unlock")
TICKED = Path("etc/wraithdock/boot-unlock-wifi")  # IMG-50: the networks ticked for it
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
PathChanged=/etc/NetworkManager/system-connections
PathChanged=/{TICKED}

[Install]
WantedBy=paths.target
"""
REBUILD_SERVICE = """[Unit]
Description=Rebuild the initramfs with the current remote unlock keys (TRUST-21)

[Service]
Type=oneshot
ExecStartPre=/usr/bin/wraithdock-node unlock-wifi
ExecStart=/usr/bin/mkinitcpio -P
"""

# Upstream's default matches eth* only; the initramfs names interfaces predictably (enp…).
# networkd would ask with its DUID and get another lease than NetworkManager, which asks by MAC,
# holds for the running node; by MAC both get the address the managers know (#197).
NETWORK = (
    "[Match]\nType=ether\n\n[Network]\nDHCP=yes\n\n"
    "[DHCPv4]\nSendHostname=yes\nClientIdentifier=mac\n"
)


# -- Wi-Fi (IMG-50) --------------------------------------------------------------------------
# NetworkManager knows the networks; the initramfs has no NetworkManager, so wpa_supplicant joins
# them there and networkd asks for an address by MAC, as on cable.

WIFI_UNIT = "wraithdock-unlock-wifi.service"
NM_CONNECTIONS = Path("etc/NetworkManager/system-connections")
WIFI_SCRIPT = """#!/bin/sh
# The initramfs names interfaces its own way: join with the first radio that shows up.
grep -q 'network={' /etc/wpa_supplicant/unlock.conf || exit 0
while :; do
    for radio in /sys/class/net/*/wireless; do
        [ -d "$radio" ] || continue
        name=${radio%/wireless}
        exec /usr/bin/wpa_supplicant -i "${name##*/}" -c /etc/wpa_supplicant/unlock.conf
    done
    sleep 1
done
"""
WIFI_NETWORK = "[Match]\nType=wlan\n\n" + NETWORK.split("\n\n", 1)[1]
WIFI_SERVICE = f"""[Unit]
Description=WraithDock remote unlock over Wi-Fi (initramfs, IMG-50)
ConditionPathExists=/etc/initrd-release
DefaultDependencies=no
After=initrd-network.service
Before=cryptsetup-pre.target

[Service]
ExecStart=/bin/sh /usr/local/lib/wraithdock/unlock-wifi
Restart=always
RestartSec=3s

[Install]
WantedBy=sysinit.target

[X-SystemdTool]
InitrdBinary=/usr/bin/wpa_supplicant
InitrdPath=/usr/local/lib/wraithdock/unlock-wifi source=/{BASE}/wifi.sh mode=755
InitrdPath=/etc/wpa_supplicant/unlock.conf source=/{BASE}/wifi.conf mode=600
InitrdPath=/etc/systemd/network/initrd-wifi.network source=/{BASE}/wifi.network
InitrdPath=/usr/lib/firmware/regulatory.db optional=yes
InitrdPath=/usr/lib/firmware/regulatory.db.p7s optional=yes
InitrdCall=add_checked_modules /drivers/net/wireless/
InitrdCall=add_module ccm?
InitrdCall=add_module ctr?
InitrdCall=add_module gcm?
InitrdCall=add_module cmac?
"""
PRINTABLE = re.compile(r"^[\x20-\x7e]{8,63}$")  # a WPA passphrase (IEEE 802.11i H.4)
SAE_PASSWORD = re.compile(r"^[\x20-\x21\x23-\x5b\x5d-\x7e]{1,128}$")  # no quote, no backslash


def _ssid(value: str) -> bytes:
    """NetworkManager's keyfile: a string with GKeyFile escapes, or a list of bytes `73;10;`."""
    if re.fullmatch(r"(\d{1,3};)+\d{0,3}", value):
        return bytes(int(x) for x in value.split(";") if x)
    escapes = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}
    return re.sub(r"\\(.)", lambda m: escapes.get(m[1], m[1]), value).encode()


def wifi_network(keyfile: str) -> str | None:
    """One NetworkManager connection as a wpa_supplicant network block, or None when it cannot
    or must not go into the initramfs."""
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        ini.read_string(keyfile)
    except configparser.Error:
        return None
    conn = ini["connection"] if ini.has_section("connection") else {}
    wifi = ini["wifi"] if ini.has_section("wifi") else {}
    sec = ini["wifi-security"] if ini.has_section("wifi-security") else {}
    if conn.get("type") not in ("wifi", "802-11-wireless") or not wifi.get("ssid"):
        return None
    if conn.get("autoconnect", "true") == "false" or wifi.get("mode", "infrastructure") != (
        "infrastructure"
    ):
        return None
    ssid = _ssid(wifi["ssid"])
    if not 1 <= len(ssid) <= 32:
        return None
    lines = [f"ssid={ssid.hex()}"]
    if wifi.get("hidden") == "true":
        lines.append("scan_ssid=1")
    mgmt, secret = sec.get("key-mgmt", ""), sec.get("psk", "")
    if sec.get("psk-flags", "0") != "0" or any(k.startswith("wep-key") for k in sec):
        return None
    if mgmt == "wpa-psk":
        if re.fullmatch(r"[0-9a-fA-F]{64}", secret):
            key = secret.lower()
        elif PRINTABLE.match(secret):
            key = hashlib.pbkdf2_hmac("sha1", secret.encode(), ssid, 4096, 32).hex()
        else:
            return None
        lines += ["key_mgmt=WPA-PSK", f"psk={key}"]
    elif mgmt == "sae":
        if not SAE_PASSWORD.match(secret):
            return None
        lines += ["key_mgmt=SAE", "ieee80211w=2", f'sae_password="{secret}"']
    elif mgmt in ("", "none") and not sec:
        lines.append("key_mgmt=NONE")
    else:  # enterprise, OWE, WEP: not for an unencrypted initramfs
        return None
    priority = conn.get("autoconnect-priority", "0")
    if re.fullmatch(r"-?\d{1,4}", priority) and int(priority) > 0:
        lines.append(f"priority={int(priority)}")
    return "network={\n" + "".join(f"\t{x}\n" for x in lines) + "}\n"


def allowed(root: Path) -> set[bytes]:
    """The networks the owner ticked for boot unlock (one SSID in hex a line); none when nothing
    was ticked. Readable by everyone, as nmcli shows network names to everyone: the wizard on a
    node reads it as its user."""
    path = root / TICKED
    lines = path.read_text().split() if path.exists() else []
    return {bytes.fromhex(x) for x in lines if re.fullmatch(r"(?:[0-9a-f]{2}){1,32}", x)}


def allow(root: Path, ssids: Iterable[bytes]) -> bool:
    """Records the ticked networks; True when the choice changed."""
    path = root / TICKED
    text = "".join(f"{s.hex()}\n" for s in sorted(set(ssids)))
    if path.exists() and path.read_text() == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.chmod(0o644)
    tmp.replace(path)
    return True


def wifi(root: Path) -> int:
    """The initramfs's wpa_supplicant.conf from the connections NetworkManager may join by itself
    and the owner ticked for boot unlock; the number of networks in it."""
    found = sorted((root / NM_CONNECTIONS).glob("*.nmconnection"))
    ticked = {f"\tssid={s.hex()}\n" for s in allowed(root)}
    blocks = [
        b
        for b in (wifi_network(p.read_text(errors="replace")) for p in found)
        if b and any(t in b for t in ticked)
    ]
    base = root / BASE
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    conf = base / "wifi.conf"
    # no ctrl_interface line: nothing talks to it here, and an empty one makes it exit
    text = "update_config=0\n\n" + "\n".join(blocks)
    if not conf.exists() or conf.read_text() != text:
        tmp = conf.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.chmod(0o600)
        tmp.replace(conf)
    conf.chmod(0o600)
    return len(blocks)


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
    (base / "wifi.network").write_text(WIFI_NETWORK)
    (base / "wifi.sh").write_text(WIFI_SCRIPT)
    wifi(root)
    units = root / "etc/systemd/system"
    units.mkdir(parents=True, exist_ok=True)
    (units / UNIT).write_text(SERVICE)
    (units / WIFI_UNIT).write_text(WIFI_SERVICE)
    (units / f"{REBUILD}.path").write_text(REBUILD_PATH)
    (units / f"{REBUILD}.service").write_text(REBUILD_SERVICE)
    subprocess.run(
        ["systemctl", "--root", str(root), "enable", UNIT, WIFI_UNIT, f"{REBUILD}.path"],
        check=True,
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
