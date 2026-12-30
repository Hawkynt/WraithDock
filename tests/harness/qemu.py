"""Stick images built and booted in a container (PRD-10 TEST-04).

`Builder` runs `wraithdock-stick create --image-file` as root in a privileged Arch container,
with secrets on file descriptors exactly as a user would pass them. `Machine` boots the image in
QEMU with OVMF from the same container: the stick on USB, a sentinel disk beside it, the serial
console on a pipe, where the LUKS prompt is answered and commands run after a login.
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from harness.lab import claim, docker

IMAGE = "wraithdock-builder"
REPO = Path(__file__).resolve().parents[2]
PASSPHRASE = "correct horse battery staple"  # noqa: S105 - the throwaway test stick's own
OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")  # terminal escapes, not output
PASSWORD = "dev-password-for-tests"  # noqa: S105 - test stick only
OVMF = "/usr/share/edk2/x64/OVMF_CODE.4m.fd"
OVMF_VARS = "/usr/share/edk2/x64/OVMF_VARS.4m.fd"


class Builder:
    def __init__(self, work: Path) -> None:
        self.work = work
        self.name = f"wd-builder-{secrets.token_hex(3)}"

    def __enter__(self) -> Builder:
        docker("build", "-q", "-t", IMAGE, "-f", str(REPO / "tests/harness/Builder.Containerfile"),
               str(REPO))  # fmt: skip
        kvm = ["--device", "/dev/kvm"] if Path("/dev/kvm").exists() else []
        docker("run", "-d", *claim(), "--privileged", "--name", self.name, "-v", "/dev:/dev",
               "--tmpfs", "/run", "-v", f"{self.work}:/work", *kvm, IMAGE)  # fmt: skip
        try:  # systemd is PID 1 (Builder.Containerfile); the tools need it running
            docker("exec", self.name, "timeout", "120", "systemctl", "is-system-running", "--wait",
                   check=False)  # fmt: skip
            # arch-nspawn asks for its scope over the system bus; without one every chroot build
            # fails later with a far less telling message
            docker("exec", self.name, "sh", "-c",
                   "for i in $(seq 30); do [ -S /run/dbus/system_bus_socket ] && exit 0;"
                   " sleep 1; done", check=False)  # fmt: skip
            if not self._has_bus():
                state = docker("exec", self.name, "sh", "-c",
                               "systemctl is-system-running; systemctl list-jobs --no-pager;"
                               " systemctl --failed --no-pager;"
                               " systemctl status --no-pager dbus.socket dbus.service;"
                               " journalctl -b --no-pager -n 60", check=False)  # fmt: skip
                raise RuntimeError(f"the builder has no system bus:\n{state}")
        except BaseException:
            self.__exit__()
            raise
        return self

    def _has_bus(self) -> bool:
        done = subprocess.run(["docker", "exec", self.name, "test", "-S",
                               "/run/dbus/system_bus_socket"], check=False)  # fmt: skip
        return done.returncode == 0

    def __exit__(self, *_: object) -> None:
        docker("rm", "-f", self.name, check=False)

    def sh(self, script: str, stdin: str | None = None) -> str:
        return docker("exec", "-i", self.name, "bash", "-c", script, stdin=stdin)

    def create(
        self, profile: str, image: str = "stick.img", size: str = "8G", extra: str = ""
    ) -> None:
        (self.work / "profile.wdstick.toml").write_text(profile)
        self.sh(
            f"wraithdock-stick create --profile /work/profile.wdstick.toml --image-file "
            f"/work/{image} --size {size} --serial-console {extra} "
            "--passphrase-fd 3 --password-fd dev=4 "
            f"3< <(printf %s '{PASSPHRASE}') 4< <(printf %s '{PASSWORD}') > /work/create.log 2>&1"
            " || { tail -50 /work/create.log; exit 1; }"
        )


class Machine:
    """One boot of a stick image; `run()` executes a command on its serial console."""

    def __init__(
        self,
        builder: Builder,
        image: str,
        ram_mib: int = 2048,
        serial: str = "STICK1",
        nic: str = "virtio-net-pci",
        cpus: int = 2,
        forward: str = "",
    ):
        self.builder = builder
        self.log = ""
        vars_copy = f"/work/vars-{secrets.token_hex(2)}.fd"
        builder.sh(f"cp {OVMF_VARS} {vars_copy}")
        # every boot has a disk beside the stick; the stick test brings its own patterned one
        builder.sh("[ -e /work/sentinel.img ] || truncate -s 1M /work/sentinel.img")
        accel = "-accel kvm -cpu host" if Path("/dev/kvm").exists() else "-accel tcg"
        argv = (
            f"exec qemu-system-x86_64 -machine q35 {accel} -m {ram_mib} -smp {cpus} -nographic "
            f"-drive if=pflash,format=raw,readonly=on,file={OVMF} "
            f"-drive if=pflash,format=raw,file={vars_copy} "
            f"-drive file=/work/{image},if=none,id=stick,format=raw "
            f"-device qemu-xhci -device usb-storage,drive=stick,serial={serial},removable=on "
            "-drive file=/work/sentinel.img,if=virtio,format=raw "
            f"-nic user,model={nic}{forward} -serial mon:stdio"
        )
        self.proc = subprocess.Popen(
            ["docker", "exec", "-i", builder.name, "bash", "-c", argv],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )  # fmt: skip
        assert self.proc.stdout is not None
        os.set_blocking(self.proc.stdout.fileno(), False)

    def expect(self, pattern: str, timeout: float = 300) -> re.Match[str]:
        assert self.proc.stdout is not None
        start, seen = time.monotonic(), len(self.log)
        while time.monotonic() - start < timeout:
            chunk = self.proc.stdout.read()
            if chunk:
                self.log += chunk.decode(errors="replace")
            if m := re.search(pattern, self.log[seen:]):
                return m
            if self.proc.poll() is not None:
                break
            time.sleep(0.2)
        raise TimeoutError(f"no {pattern!r} on the console; last output:\n{self.log[-3000:]}")

    def send(self, text: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(text.encode())
        self.proc.stdin.flush()

    def unlock_and_login(self, hostname: str, wrong: int = 0) -> None:
        """`wrong` passphrases first: the prompt must come back after each (IMG-48)."""
        for _ in range(wrong):
            self.expect(rf"[Pp]assphrase for .*{re.escape(hostname)}")
            self.send("not-the-passphrase\n")
        self.expect(rf"[Pp]assphrase for .*{re.escape(hostname)}")  # IMG-33
        self.send(PASSPHRASE + "\n")
        self.expect(rf"{re.escape(hostname)} login:", 600)
        self.send("dev\n")
        self.expect("Password:")
        self.send(PASSWORD + "\n")
        # fish is the login shell (IMG-27); the tests' commands are written for bash
        self.expect(r"\x1b\[m> |\$ $", 120)
        self.send("exec bash --login\n")
        self.expect(r"\$ $", 60)
        self.run(f"printf '%s\\n' '{PASSWORD}' | sudo -S -p '' true 2>/dev/null")  # the lecture
        self.run("unalias -a")  # grep --color=auto and friends write escapes into the results

    def run(self, command: str, timeout: float = 120) -> str:
        marker = secrets.token_hex(4)
        self.send(f"echo B{marker}; {command}; echo E{marker}\n")
        # Not anchored at a line start: systemd's shell integration prefixes OSC 3008 escapes.
        # The echoed command cannot match, there B<marker> is followed by ';', not a newline.
        # A command with no output puts E<marker> on the line right after B<marker>, behind
        # those escapes, so the body may be empty: everything up to E, minus one line end.
        m = self.expect(rf"(?s)B{marker}\r?\n(.*?)E{marker}", timeout)
        body = OSC.sub("", m[1]).replace("\r", "")
        return body[:-1] if body.endswith("\n") else body

    def put(self, path: str, data: bytes) -> None:
        """A file onto the booted stick over the serial console: base64 lines in a heredoc,
        then its checksum compared, so a dropped character fails here and not later."""
        import base64
        import hashlib

        body = base64.encodebytes(data).decode()
        self.send(f"base64 -d > {path} <<'WD_PUT_EOF'\n{body}WD_PUT_EOF\n")
        got = self.run(f"sha256sum {path} | cut -d' ' -f1", 300)
        assert got == hashlib.sha256(data).hexdigest(), f"{path} arrived damaged"

    def sudo(self, command: str) -> str:
        return self.run(f"printf '%s\\n' '{PASSWORD}' | sudo -S -p '' {command}")

    def poweroff(self) -> None:
        # piped, so it works whether or not sudo still has the password cached
        self.send(f"printf '%s\\n' '{PASSWORD}' | sudo -S -p '' systemctl poweroff\n")
        self.proc.wait(timeout=180)

    def kill(self) -> None:
        self.proc.kill()
        self.builder.sh("pkill -f '[q]emu-system' || true")  # [q]: not this shell's own argv
