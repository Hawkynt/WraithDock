"""Container lab (PRD-10 TEST-01, TEST-02): a node and a client on an isolated network.

Both guests boot systemd from one image (Containerfile). The node runs Xpra and tmux as lingering
user services; the client attaches with stock `xpra attach` over OpenSSH, found by its mDNS name.
Link faults act from outside the guests: Docker detaches or re-attaches the client's interface, and
`tc netem` adds loss or latency. Everything goes through the `docker` CLI as argv lists.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from fixtures.counter import CounterState

IMAGE = "wraithdock-lab"
DESKTOPS_IMAGE = "wraithdock-lab-desktops"  # the client with the CMP-01 desktops on top
CONTEXT = Path(__file__).resolve().parents[2]
USER = ["-u", "dev", "-e", "XDG_RUNTIME_DIR=/run/user/1000"]
DISPLAY = "100"


def docker(*argv: str, check: bool = True, stdin: str | None = None) -> str:
    done = subprocess.run(["docker", *argv], input=stdin, capture_output=True, text=True)
    if check and done.returncode != 0:
        output = (done.stdout + done.stderr).strip()[-4000:]
        raise RuntimeError(f"docker {' '.join(argv)[:200]}: {output}")
    return done.stdout.strip()


# TEST-09: every container and network carries the process id of the run that made it. A run
# killed before its teardown is cleaned up by its watcher, and by the next run if that failed too.
RUN_LABEL = "wraithdock.test.run"
REAPER = (
    'while kill -0 "$1" 2>/dev/null; do sleep 2; done; f="label=wraithdock.test.run=$1"; '
    'for c in $(docker ps -aq --filter "$f"); do docker rm -f "$c"; done >/dev/null 2>&1; '
    'for n in $(docker network ls -q --filter "$f"); do docker network rm "$n"; done '
    ">/dev/null 2>&1"
)
_reaper: list[subprocess.Popen[bytes]] = []


def owned() -> list[str]:
    """The `docker run` / `docker network create` arguments that tie it to this run."""
    return ["--label", f"{RUN_LABEL}={os.getpid()}"]


def stale(rows: str) -> list[str]:
    """Of `id pid` rows, the ids whose run no longer exists."""
    left = []
    for row in rows.splitlines():
        parts = row.split()
        if len(parts) == 2 and parts[1].isdigit() and not Path(f"/proc/{parts[1]}").exists():
            left.append(parts[0])
    return left


def start_reaper(run: int, env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
    """A watcher outside the run's process group: it outlives a killed run and then removes
    what that run made."""
    return subprocess.Popen(["sh", "-c", REAPER, "reaper", str(run)], env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)  # fmt: skip


def claim() -> list[str]:
    """Once per run: removes what dead runs left, starts this run's watcher; then `owned()`."""
    if not _reaper:
        fmt = '{{.ID}} {{.Label "' + RUN_LABEL + '"}}'
        for c in stale(docker("ps", "-a", "--filter", f"label={RUN_LABEL}", "--format", fmt)):
            docker("rm", "-f", c, check=False)
        for n in stale(docker("network", "ls", "--filter", f"label={RUN_LABEL}", "--format", fmt)):
            docker("network", "rm", n, check=False)
        _reaper.append(start_reaper(os.getpid()))
    return owned()


def wait(what: str, probe: Callable[[], bool], timeout: float = 60.0) -> float:
    """Polls `probe` until it holds and returns the seconds that took."""
    start = time.monotonic()
    while not probe():
        if time.monotonic() - start > timeout:
            raise TimeoutError(f"{what} not within {timeout:.0f} s")
        time.sleep(0.5)
    return time.monotonic() - start


class Lab:
    def __init__(self) -> None:
        tag = secrets.token_hex(3)
        self.net = f"wd-lab-{tag}"
        self.subnet = f"10.{200 + secrets.randbelow(50)}.{secrets.randbelow(250)}"
        self.node, self.client = f"wd-node-{tag}", f"wd-client-{tag}"
        self.node_host = "wd-node"
        self.down: set[str] = set()  # guests whose link a test cut and has not restored
        # the client's X display and what an X client there needs besides DISPLAY (XAUTHORITY):
        # Xvfb :0 unless a desktop session (test_desktops_lab) brought its own
        self.client_display = ":0"
        self.client_env: dict[str, str] = {}
        self.desktops = os.environ.get("WD_LAB_DESKTOPS") == "1"

    # -- lifecycle -------------------------------------------------------------------------------

    def __enter__(self) -> Lab:
        try:
            self.start()
        except BaseException:
            for name in (self.node, self.client):
                journal = docker("exec", name, "journalctl", "--no-pager", "-n", "300",
                                 "_TRANSPORT=stdout", "_TRANSPORT=journal", "_TRANSPORT=syslog",
                                 check=False)  # fmt: skip
                print(f"--- journal of {name} ---\n{journal}", file=sys.stderr)
            self.__exit__()
            raise
        return self

    def start(self) -> None:
        containerfile = str(CONTEXT / "tests/harness/Containerfile")
        builds = [(IMAGE, containerfile)]
        if self.desktops:
            builds.append((DESKTOPS_IMAGE, str(CONTEXT / "tests/harness/Containerfile.desktops")))
        for image, file in builds:
            for attempt in range(3):  # the Arch archive drops a download now and then
                try:
                    docker("build", "-q", "-t", image, "-f", file, str(CONTEXT))
                    break
                except RuntimeError:
                    if attempt == 2:
                        raise
                    time.sleep(20)
        docker("network", "create", *claim(), "--internal", "--subnet", f"{self.subnet}.0/24",
               self.net)  # fmt: skip
        for name, host, last in ((self.node, self.node_host, 10), (self.client, "wd-client", 20)):
            docker("run", "-d", *claim(), "--privileged", "--name", name, "--hostname", host,
                   "--network", self.net, "--ip", f"{self.subnet}.{last}", "--tmpfs", "/run",
                   DESKTOPS_IMAGE if self.desktops and name == self.client else IMAGE)  # fmt: skip
        for name in (self.node, self.client):
            self.booted(name)
        self.user(self.node, "systemctl", "--user", "enable", "--now", "wd-xpra", "wd-tmux")
        docker("exec", self.node, "wraithdock-node", "init", "--user", "dev")
        keygen = "mkdir -p ~/.ssh && ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519"
        key = self.user(self.client, "sh", "-c", f"{keygen} && cat ~/.ssh/id_ed25519.pub")
        authorize = "mkdir -p ~/.ssh && cat > ~/.ssh/authorized_keys"
        self.user(self.node, "sh", "-c", authorize, stdin=key)
        wait("fixture state", self.counter_running, 120)
        self.announced()

    def announced(self) -> None:
        """Avahi needs a few seconds after boot to claim the name; tests that bind or ssh by
        name start only once the client resolves it."""
        wait("the node's mDNS name", lambda: bool(self.resolve(f"{self.node_host}.local")), 120)
        try:
            wait("the node's sshd", self.sshd_answers, 60)
        except TimeoutError as e:
            raise RuntimeError(f"{e}:\n{self.sshd_state()}") from e

    def sshd_answers(self) -> bool:
        argv = ["ssh-keyscan", "-T", "5", "-t", "ed25519", f"{self.node_host}.local"]
        return "ssh-ed25519" in docker("exec", self.client, *argv, check=False)

    def sshd_state(self) -> str:
        probes = [
            (self.node, ["systemctl", "status", "--no-pager", "-n", "30", "sshd"]),
            (self.node, ["sshd", "-t"]),
            (self.node, ["ss", "-ltnp"]),
            (self.client, ["ssh-keyscan", "-v", "-T", "5", "-t", "ed25519",
                           f"{self.node_host}.local"]),
        ]  # fmt: skip
        out = []
        for name, argv in probes:
            done = subprocess.run(["docker", "exec", name, *argv], capture_output=True,
                                  text=True, check=False)  # fmt: skip
            out.append(f"$ [{name}] {' '.join(argv)}\n{done.stdout}{done.stderr}")
        return "\n".join(out)

    def __exit__(self, *_: object) -> None:
        docker("rm", "-f", self.node, self.client, check=False)
        docker("network", "rm", self.net, check=False)

    def booted(self, name: str) -> None:
        def up() -> bool:
            state = docker("exec", name, "systemctl", "is-system-running", check=False)
            return state in ("running", "degraded")

        try:
            wait(f"{name} boot", up, 180)
        except TimeoutError as e:
            jobs = docker("exec", name, "sh", "-c", "systemctl is-system-running; systemctl "
                          "list-jobs --no-pager | head -20", check=False)  # fmt: skip
            raise TimeoutError(f"{e}:\n{jobs}") from e

    def reboot(self, name: str) -> None:
        docker("restart", name)
        self.booted(name)
        if name == self.node:
            self.announced()

    # -- guests ------------------------------------------------------------------------------------

    def user(self, name: str, *argv: str, check: bool = True, stdin: str | None = None) -> str:
        return docker("exec", "-i", *USER, name, *argv, check=check, stdin=stdin)

    def counter(self) -> CounterState:
        raw = self.user(self.node, "cat", "/run/user/1000/wd-counter.json", check=False)
        if not raw:
            raise RuntimeError("the counter fixture has written no state")
        return CounterState(**json.loads(raw))

    def counter_running(self) -> bool:
        try:
            return self.counter().counter > 0
        except RuntimeError:
            return False

    def unit_pid(self, name: str, unit: str) -> int:
        return int(self.user(name, "systemctl", "--user", "show", "-P", "MainPID", unit))

    def scrollback(self) -> str:
        return self.user(self.node, "tmux", "capture-pane", "-p", "-S", "-", "-t", "wd")

    def resolve(self, host: str) -> str:
        """The address `host` resolves to on the client, via nss-mdns; empty if it does not.
        Asked the way ssh asks (either family, as the user), so "resolves" means ssh can."""
        entry = self.user(self.client, "getent", "ahosts", host, check=False)
        return entry.split()[0] if entry else ""

    def diagnose(self) -> str:
        """What the lab looks like right now, for a failed test's report: addresses, how the
        node's name resolves on the client (nss and Avahi), the Avahi and client-unit journals."""
        probes = [
            (self.client, ["ip", "-br", "addr"]),
            (self.node, ["ip", "-br", "addr"]),
            (self.client, ["getent", "ahostsv4", f"{self.node_host}.local"]),
            (self.client, ["runuser", "-u", "dev", "--", "getent", "ahosts",
                           f"{self.node_host}.local"]),  # fmt: skip
            (self.client, ["avahi-resolve-host-name", "-4", f"{self.node_host}.local"]),
            (self.client, ["journalctl", "-u", "avahi-daemon", "-n", "40", "--no-pager"]),
            (self.node, ["journalctl", "-u", "avahi-daemon", "-n", "40", "--no-pager"]),
            (self.client, ["runuser", "-u", "dev", "--", "env", "XDG_RUNTIME_DIR=/run/user/1000",
                           "journalctl", "--user", "-u", "wd-attach", "-n", "60", "--no-pager"]),
            (self.client, ["runuser", "-u", "dev", "--", "env", "XDG_RUNTIME_DIR=/run/user/1000",
                           "wraithdock", "--json", "nodes"]),
            (self.node, ["sh", "-c", "systemctl is-system-running; systemctl list-jobs "
                         "--no-pager | head -15; systemctl --failed --no-pager | head -10"]),
            (self.node, ["sh", "-c", "journalctl -u sshd --no-pager | "
                         "grep -iE 'refused|principal|owner|penalty' | tail -8"]),
            (self.client, ["runuser", "-u", "dev", "--", "sh", "-c",
                           "cat ~/.local/state/wraithdock/ssh_config "
                           "${XDG_RUNTIME_DIR:-/run/user/1000}/wraithdock/ssh_config 2>/dev/null"]),
        ]  # fmt: skip
        out = []
        for name, argv in probes:
            text = docker("exec", name, "timeout", "10", *argv, check=False)
            out.append(f"$ [{name}] {' '.join(argv)}\n{text}")
        display = ("systemctl --user status --no-pager -n 5 wd-xpra; xpra list; "
                   "journalctl --user -u wd-xpra -n 40 --no-pager") + " 2>&1"  # fmt: skip
        out.append(f"$ [{self.node}] {display}\n"
                   + self.user(self.node, "sh", "-c", f"timeout 20 sh -c '{display}'",
                               check=False))  # fmt: skip
        return "\n".join(out) + "\n" + self.sshd_state()

    # -- the client's Xpra session ----------------------------------------------------------------

    def attach(self, relay: bool = False) -> None:
        """Starts a virtual display and `xpra attach` as transient units on the client: stock, or
        through the Relay adapter (PRD-07)."""
        client = ["python3", "-m", "wraithdock.relay.xpra_6"] if relay else ["xpra", "attach"]
        env = [f"--setenv={k}={v}" for k, v in {"DISPLAY": self.client_display,
                                                  "GDK_BACKEND": "x11",  # as the client runs it
                                                  **self.client_env}.items()]  # fmt: skip
        target = f"ssh://dev@{self.node_host}.local/{DISPLAY}"
        units = [("wd-attach", [*env, f"--setenv=WRAITHDOCK_NODE={self.node_host}",
                               *client, "--ssh=ssh", target])]  # fmt: skip
        if self.client_display == ":0" and not self.client_env:
            units.insert(0, ("wd-xvfb", ["Xvfb", ":0", "-screen", "0", "1280x800x24"]))
        for unit, argv in units:
            self.user(self.client, "systemctl", "--user", "reset-failed", unit, check=False)
            if self.user(self.client, "systemctl", "--user", "is-active", unit, check=False) != (
                "active"
            ):
                self.user(self.client, "systemd-run", "--user", f"--unit={unit}", *argv)

    def x11(self) -> list[str]:
        """`env` argv that points an X client at the client's display."""
        pairs = {"DISPLAY": self.client_display, **self.client_env}
        return ["env", *(f"{k}={v}" for k, v in pairs.items())]

    def kill_client(self) -> None:
        self.user(self.client, "systemctl", "--user", "kill", "-s", "KILL", "wd-attach")

    def client_windows(self, name: str = "wd-fixture") -> list[str]:
        out = self.user(self.client, *self.x11(), "xdotool", "search", "--onlyvisible",
                        "--name", name, check=False)  # fmt: skip
        return out.split()

    def interactive(self, timeout: float = 120) -> None:
        """Waits until a click on the client display reaches the fixture on the node."""

        def clicked() -> bool:
            before = len(self.counter().inputs)
            if self.client_windows():
                self.client_input("click", "1")
                time.sleep(0.5)
            return len(self.counter().inputs) > before

        try:
            wait("client interactive", clicked, timeout)
        except TimeoutError as error:
            raise TimeoutError(f"{error}\n{self.windows_report()}") from None

    def windows_report(self) -> str:
        """Where each window is on both displays, top of the stack last, and what the fixture
        last received: where a click went when it did not reach the fixture."""
        stack = (
            "for w in $(xdotool search --onlyvisible --name . 2>/dev/null); do"
            ' printf "%s %s " $w "$(xdotool getwindowname $w)";'
            " xdotool getwindowgeometry --shell $w | tr '\\n' ' '; echo; done;"
            " echo focus $(xdotool getwindowfocus 2>/dev/null)"
        )
        client = self.user(self.client, *self.x11(), "sh", "-c", stack, check=False)
        node = self.user(self.node, "env", "DISPLAY=:100", "sh", "-c", stack, check=False)
        return f"client:\n{client}\nnode:\n{node}\ninputs: {self.counter().inputs[-5:]}"

    def live(self, timeout: float = 120) -> None:
        """Waits until a change on the node's display shows on the client: the fixture renamed
        there, through the server's metadata. The way back for desktops whose headless Xwayland
        takes no synthetic input (GNOME and KWin route XTEST through libei)."""
        count = 0

        def shown() -> bool:
            nonlocal count
            count += 1
            title = f"wd-fixture live-{count}"
            node = "env DISPLAY=:100 xdotool search --name wd-fixture set_window --name"
            self.user(self.node, "sh", "-c", f"{node} '{title}' %@", check=False)
            time.sleep(1)
            return bool(self.client_windows(title))

        wait("client live", shown, timeout)

    def client_input(self, *xdotool: str) -> None:
        """Real (XTEST) input on the client display, aimed at the fixture's window."""
        w = self.client_windows()[0]
        # a window opened later may cover it (the lab's display has no window manager to place it)
        self.user(self.client, *self.x11(), "xdotool", "windowraise", w, "windowfocus", "--sync", w,
                  "mousemove", "--window", w, "20", "20", *xdotool)  # fmt: skip

    # -- link faults (TEST-02) -------------------------------------------------------------------

    def link_down(self, name: str) -> None:
        docker("network", "disconnect", self.net, name)
        self.down.add(name)

    def heal(self) -> None:
        """Restores every link a test left cut: one that failed (or an expected failure) before
        its own link_up would otherwise hand the next tests a guest without a network."""
        for name in sorted(self.down):
            self.link_up(name)

    def link_up(self, name: str, last_octet: int | None = None) -> str:
        """Re-attaches `name`; a new last octet changes its address. Returns the address.
        A new interface makes Avahi probe the node's name afresh, and until the client resolves
        it to the new address an ssh by name finds nothing (or the old address) and gives up:
        the next test's attach did exactly that. So the node's link is up when its name is."""
        ip = f"{self.subnet}.{last_octet or (10 if name == self.node else 20)}"
        docker("network", "connect", "--ip", ip, self.net, name)
        self.down.discard(name)
        if name == self.node:
            wait(f"the node's name at {ip}", lambda: self.resolve(f"{self.node_host}.local") == ip,
                 120)  # fmt: skip
        return ip

    def netem(self, name: str, *params: str) -> None:
        """`tc netem` on the guest's link, e.g. ("delay", "200ms") or ("loss", "30%"); () clears."""
        tc = ["exec", name, "tc", "qdisc"]
        if params:
            docker(*tc, "replace", "dev", "eth0", "root", "netem", *params)
        else:
            docker(*tc, "del", "dev", "eth0", "root", check=False)

    def ping(self, address: str) -> bool:
        argv = ["docker", "exec", self.client, "ping", "-c1", "-W2", address]
        return subprocess.run(argv, capture_output=True).returncode == 0
