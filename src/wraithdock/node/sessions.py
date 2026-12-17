"""What runs on the node, and starting or stopping it (PRD-03 NODE-08..13).

Everything is read from or handed to upstream tools: tmux, Xpra, systemd user units, desktop
entries. Launch requests carry argv lists or desktop-entry IDs; a desktop entry's Exec line is
split with shlex and its field codes dropped, and it never reaches a shell (NODE-11, X-05).
"""

from __future__ import annotations

import base64
import configparser
import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from wraithdock import __version__

DISPLAY = 100
REMOTE_ARGS = Path("/usr/share/wraithdock/remote-args.json")  # from the workloads (NODE-11)
FIELD_CODE = re.compile(r"^%[fFuUdDnNickvm]$")


TOOL_WAIT = 10.0  # s: what one tool may take before its part of the answer stays empty


# `xpra list` asks every socket twice when a display has died, about 10 s in all; the client
# gives a whole request 20 s
LIST_WAIT = 15.0


def _run(*argv: str, timeout: float = TOOL_WAIT) -> str:
    """The tool's output, or "" when it is missing or hangs. A tool can block in the kernel where
    not even SIGKILL ends it (`lspci` on a device that does not wake up), so it is left behind
    rather than waited for, and holds none of this process's descriptors: sshd keeps a session
    open until they are closed, and refuses new ones after ten."""
    try:
        tool = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, errors="replace",
        )  # fmt: skip
    except OSError:
        return ""
    try:
        return tool.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        tool.kill()
        return ""


def inventory() -> dict[str, Any]:
    def jsonish(text: str) -> Any:
        try:
            return json.loads(text)
        except ValueError:
            return None

    os_release = dict(re.findall(r'^(\w+)="?(.*?)"?$', Path("/etc/os-release").read_text(), re.M))
    return {
        "os": {k: os_release.get(k, "") for k in ("ID", "NAME", "VERSION_ID", "BUILD_ID")},
        "cpu": jsonish(_run("lscpu", "-J")),
        "memory_kib": int(re.findall(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())[0]),
        "disks": jsonish(_run("lsblk", "-J", "-b", "-o", "NAME,SIZE,TYPE,MODEL,TRAN,FSTYPE")),
        "pci": [
            line for line in _run("lspci", "-mm").splitlines() if "VGA" in line or "3D" in line
        ],
        "gpu": _run(
            "sh", "-c", "glxinfo -B 2>/dev/null | grep -E 'renderer string|version string'"
        ),
        "version": __version__,
    }


def sessions(runtime: Path) -> dict[str, Any]:
    fields = ("name", "created", "attached", "activity", "command")
    fmt = "\t".join(f"#{{{f}}}" for f in (*(f"session_{f}" for f in fields[:4]),
                                          "pane_current_command"))  # fmt: skip
    tmux = [
        dict(zip(fields, line.split("\t"), strict=True))
        for line in _run("tmux", "list-sessions", "-F", fmt).splitlines()
        if line.count("\t") == len(fields) - 1
    ]
    # `xpra list` names a display once per socket directory and keeps the sockets of earlier
    # boots: one entry per display, live wins, and one that is not live and has no instance file
    # (the runtime directory starts empty on every boot) belongs to no display of this boot (AC-5)
    found: dict[int, dict[str, Any]] = {}
    for line in _run("xpra", "list", timeout=LIST_WAIT).splitlines():
        if m := re.search(r"(LIVE|DEAD|UNKNOWN) session at :(\d+)", line):
            ident = runtime / f"wd-display-{m[2]}.id"
            entry = {
                "display": int(m[2]),
                "state": m[1].lower(),
                "instance": ident.read_text().strip() if ident.exists() else "",
            }
            if entry["state"] != "live" and not entry["instance"]:
                continue
            if found.get(int(m[2]), {}).get("state") != "live":
                found[int(m[2])] = entry
    displays = [found[n] for n in sorted(found)]
    props = "Id,ActiveState,Result,ExecMainStatus,ExecMainStartTimestamp,ExecMainExitTimestamp"
    jobs = []
    units = _run("systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", "wd-job-*")
    for unit in (line.split()[0] for line in units.splitlines() if line.strip()):
        shown = _run("systemctl", "--user", "show", "-p", props, unit)
        jobs.append(dict(line.split("=", 1) for line in shown.splitlines() if "=" in line))
    apps = [a for d in displays if d["state"] == "live" for a in display_apps(d["display"])]
    return {"tmux": tmux, "displays": displays, "apps": apps, "jobs": jobs}


# -- the apps on a display (NODE-09, NODE-12) ------------------------------------------------------

APP_ID = re.compile(r"^app:(\d{1,5}):(\d{1,10}):(\d{1,20})$")
XPRA_CHILD = re.compile(r"^child\.(\d+)\.(name|pid|dead)=(.*)$", re.M)


def _stat(pid: int) -> tuple[str, int, int] | None:
    """(command, parent, start time) of a running process, from /proc/<pid>/stat."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(errors="replace")
    except OSError:
        return None
    head, _, rest = text.rpartition(")")
    fields = rest.split()
    if fields[0] in ("Z", "X"):
        return None
    return head.partition("(")[2], int(fields[1]), int(fields[19])


def _running(pid: int) -> bool:
    return _stat(pid) is not None


def _on_display(pid: int, display: int) -> bool:
    """Whether the process belongs to the display's own unit. A window names any pid it likes."""
    try:
        group = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return False
    names = {f"wraithdock-display@{display}.service", f"wd-desktop-{display}.service"}
    return any(part in names for part in group.strip().split("/"))


def _window(display: int, window: str) -> tuple[int, str]:
    """(pid, title) of a window; pid 0 when it names none."""
    said = _run(
        "xprop", "-display", f":{display}", "-id", window, "_NET_WM_PID", "_NET_WM_NAME", "WM_NAME"
    )
    pid = re.search(r"^_NET_WM_PID\(CARDINAL\) = (\d+)$", said, re.M)
    title = re.search(r'^_?(?:NET_)?WM_NAME\(\w+\) = "(.*)"$', said, re.M)
    text = re.sub(r"\\(.)", r"\1", title[1]) if title else ""
    return int(pid[1]) if pid else 0, text[:200]


def display_apps(display: int) -> list[dict[str, Any]]:
    """The apps on a display: every process with a window there, and what Xpra started that shows
    none (it may hang before its first one). The id carries the start time: pids come again."""
    titles: dict[int, list[str]] = {}
    children: dict[str, dict[str, str]] = {}
    for index, key, value in XPRA_CHILD.findall(_run("xpra", "info", f":{display}")):
        children.setdefault(index, {})[key] = value
    for child in children.values():
        alive = child.get("dead") == "False" and child.get("pid", "").isdigit()
        if alive and child.get("name") != "xvfb":  # the display's own X server is no app
            titles[int(child["pid"])] = []
    for window in sorted(windows(display) or ()):
        pid, title = _window(display, window)
        if pid:
            titles.setdefault(pid, []).append(title)
    out = []
    for pid, shown in sorted(titles.items()):
        stat = _stat(pid)
        if stat is None or not _on_display(pid, display):
            continue
        out.append({
            "id": f"app:{display}:{pid}:{stat[2]}", "display": display, "pid": pid,
            "command": stat[0], "windows": shown,
        })  # fmt: skip
    return out


def _family(pid: int) -> list[int]:
    """The process and everything it started that still hangs below it."""
    parents: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and (stat := _stat(int(entry.name))):
            parents.setdefault(stat[1], []).append(int(entry.name))
    found = [pid]
    for one in found:
        found += parents.get(one, [])
    return found


def _signal(pids: dict[int, int], number: signal.Signals) -> None:
    for pid, started in pids.items():
        if (stat := _stat(pid)) and stat[2] == started:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, number)


def _gone(pids: dict[int, int], wait: float) -> bool:
    deadline = time.monotonic() + wait
    while any((stat := _stat(p)) and stat[2] == started for p, started in pids.items()):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


STOP_GRACE = 5.0  # s between asking an app to end and ending it


def end_app(session: str, grace: float = STOP_GRACE) -> None:
    """Asks the app to end (SIGTERM), then ends what is left of it and of what it started: an
    app that hangs does not react to the request."""
    found = APP_ID.match(session)
    if not found:
        raise ValueError(f"cannot stop {session!r}")
    display, pid = int(found[1]), int(found[2])
    if session not in {a["id"] for a in display_apps(display)}:
        raise LookupError("this app has already ended")
    family = {p: stat[2] for p in _family(pid) if (stat := _stat(p))}
    for number, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 2.0)):
        _signal(family, number)
        if _gone(family, wait):
            return
    raise ValueError("the app hangs in the kernel: only a restart of the node ends it")


def desktop_entries(dirs: list[Path] | None = None) -> dict[str, dict[str, str]]:
    """Applications by desktop-file ID, earlier XDG data dirs winning (NODE-10)."""
    if dirs is None:
        data = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
        home = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))
        dirs = [Path(d) / "applications" for d in [home, *data]]
    apps: dict[str, dict[str, str]] = {}
    for base in dirs:
        for path in sorted(base.rglob("*.desktop")) if base.is_dir() else []:
            app_id = str(path.relative_to(base)).replace("/", "-")
            if app_id in apps:
                continue
            ini = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                ini.read(path, encoding="utf-8")
                e = ini["Desktop Entry"]
            except (configparser.Error, KeyError, UnicodeDecodeError):
                continue
            if (
                e.get("Type") != "Application"
                or e.getboolean("NoDisplay", False)
                or e.getboolean("Hidden", False)
            ):
                continue
            apps[app_id] = {
                "id": app_id,
                "name": e.get("Name", app_id),
                "icon": e.get("Icon", ""),
                "categories": e.get("Categories", ""),
                "terminal": e.get("Terminal", "false"),
                "exec": e.get("Exec", ""),
            }
    return apps


ICON_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
ICON_LIMIT = 256 * 1024
# the size a list row shows best first, then larger (scaled down), then smaller
ICON_SIZES = ("64x64", "48x48", "96x96", "128x128", "256x256", "32x32", "24x24", "22x22", "16x16")


def _icon_file(name: str, icons: Path, pixmaps: Path) -> Path | None:
    """A simplified freedesktop icon theme lookup (Icon Theme Specification): hicolor first,
    then every other installed theme, by size, then scalable; /usr/share/pixmaps last."""
    if name.startswith("/"):
        path = Path(name)
        return path if path.suffix in (".png", ".svg") and path.is_file() else None
    if not ICON_NAME.fullmatch(name):
        return None
    themes = [icons / "hicolor"] + sorted(
        t for t in icons.iterdir() if t.is_dir() and t.name != "hicolor"
    ) if icons.is_dir() else []  # fmt: skip
    for theme in themes:
        for size in (*ICON_SIZES, "scalable"):
            for found in sorted((theme / size).glob(f"*/{name}.*")):
                if found.suffix in (".png", ".svg"):
                    return found
    for ext in (".png", ".svg"):
        if (pixmaps / f"{name}{ext}").is_file():
            return pixmaps / f"{name}{ext}"
    return None


def icon_data(
    name: str, icons: Path = Path("/usr/share/icons"), pixmaps: Path = Path("/usr/share/pixmaps")
) -> tuple[str, str]:
    """The app's icon as ("png" or "svg", base64) of at most 256 KiB, or ("", "") (NODE-10)."""
    path = _icon_file(name, icons, pixmaps) if name else None
    if path is None or path.stat().st_size > ICON_LIMIT:
        return "", ""
    return path.suffix[1:], base64.b64encode(path.read_bytes()).decode()


def apps() -> list[dict[str, str]]:
    out = []
    for a in desktop_entries().values():
        kind, data = icon_data(a["icon"])
        out.append(
            {k: v for k, v in a.items() if k != "exec"}
            | {"icon_png": data if kind == "png" else "", "icon_svg": data if kind == "svg" else ""}
        )
    return out


def exec_argv(exec_line: str) -> list[str]:
    """Desktop Exec to argv: shlex-split, field codes dropped, `%%` unescaped (NODE-11)."""
    return [a.replace("%%", "%") for a in shlex.split(exec_line) if not FIELD_CODE.match(a)]


def remote_args(app_id: str) -> list[str]:
    """What the workloads add to this app's command on the remote display; a missing or
    broken file adds nothing rather than stopping the start."""
    try:
        extra = json.loads(REMOTE_ARGS.read_text()).get("apps", {}).get(app_id, [])
    except (OSError, ValueError, AttributeError):
        return []
    return [a for a in extra if isinstance(a, str)] if isinstance(extra, list) else []


def gui_argv(display: int, argv: list[str]) -> list[str]:
    """`xpra control` would take the app's own options (`-x`, `--title`) as its own."""
    return ["xpra", "control", f":{display}", "start", "--", *argv]


def _start(argv: list[str]) -> None:
    """A failed start is the client's answer, with what the tool said, not a traceback."""
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip().splitlines()
        raise ValueError(f"could not start: {said[-1] if said else f'exit {done.returncode}'}")


def launch(
    kind: str, app_id: str = "", argv: list[str] | None = None, display: int = DISPLAY
) -> str:
    if app_id:
        entry = desktop_entries().get(app_id)
        if entry is None:
            raise LookupError(f"no application {app_id!r}")
        argv = exec_argv(entry["exec"])
        kind = "tui" if entry["terminal"] == "true" and kind == "gui" else kind
        if kind in ("gui", "desktop") and argv:  # the remote display, not the node's own screen
            argv = [argv[0], *remote_args(app_id), *argv[1:]]
    if not argv or not all(isinstance(a, str) for a in argv):
        raise ValueError("launch needs an argv list of strings")
    if kind == "gui":
        ensure_display(display)
        _start(gui_argv(display, argv))
        return f"gui:{display}:{argv[0]}"
    if kind == "desktop":  # CMP-04: a whole virtual desktop, for apps seamless mode cannot show
        used = {d["display"] for d in sessions(Path("/run/user") / str(os.getuid()))["displays"]}
        display = free_display(used)
        _start(desktop_argv(display, argv))
        return f"desktop:{display}:{argv[0]}"
    if kind == "tui":  # its own session: the client opens a terminal on it, it ends with the app
        _ensure_tmux()
        stem = re.sub(r"[^A-Za-z0-9_-]", "", Path(argv[0]).name)[:24] or "app"
        name = f"{stem}-{os.urandom(2).hex()}"
        out = _run(
            "tmux", "new-session", "-d", "-P", "-F", "#{session_name}", "-s", name, "--", *argv
        )
        return f"tui:{out.strip() or name}"
    if kind == "job":
        unit = f"wd-job-{os.urandom(4).hex()}"
        _start(["systemd-run", "--user", "--collect", f"--unit={unit}", "--", *argv])
        return f"job:{unit}"
    raise ValueError(f"unknown launch kind {kind!r}")


WINDOW_ID = re.compile(r"0x[0-9a-fA-F]+")
WAIT_LIMIT = 120.0  # s: the longest a client may wait for an app's first window


def client_list(text: str) -> set[str]:
    """Window ids from `xprop -root _NET_CLIENT_LIST`."""
    return set(WINDOW_ID.findall(text.partition("#")[2]))


def windows(display: int) -> set[str] | None:
    """The display's top-level windows: Xpra keeps the EWMH client list as a window manager
    would. None when it cannot be read."""
    try:
        done = subprocess.run(
            ["xprop", "-display", f":{display}", "-root", "_NET_CLIENT_LIST"],
            capture_output=True, text=True, check=False, timeout=5,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    return client_list(done.stdout) if done.returncode == 0 else None


CHILD = re.compile(r"^child\.(\d+)\.(pid|returncode)=(-?\d+)$", re.M)


def child_exit(info: str, pid: int) -> int | None:
    """The exit code `xpra info` keeps for the child it started as `pid`, or None."""
    fields: dict[str, dict[str, int]] = {}
    for index, key, value in CHILD.findall(info):
        fields.setdefault(index, {})[key] = int(value)
    for child in fields.values():
        if child.get("pid") == pid:
            return child.get("returncode")
    return None


def _started_pid(display: int, command: str) -> int | None:
    """The pid Xpra wrote for the command it just started, while the command runs."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    try:
        return int((runtime / "xpra" / str(display) / f"{Path(command).name}.pid").read_text())
    except (OSError, ValueError):
        return None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def launch_waiting(
    kind: str,
    app_id: str = "",
    argv: list[str] | None = None,
    wait: float = 0,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[str, str, int | None]:
    """`launch`, and for an app on the seamless display, until it shows its first window. The
    answer: "shown"; "late" when `wait` ran out; "exited" with its exit code when it died
    while starting; "unknown" when there was nothing to wait for or no window list to read.
    The client shows "starting" meanwhile."""
    if kind != "gui" or wait <= 0:
        return launch(kind, app_id, argv), "unknown", None
    ensure_display(DISPLAY)
    before = windows(DISPLAY)
    session = launch(kind, app_id, argv)
    if before is None or not session.startswith("gui:"):
        return session, "unknown", None
    pid = _started_pid(DISPLAY, session.split(":", 2)[2])
    deadline = now() + min(wait, WAIT_LIMIT)
    while True:
        current = windows(DISPLAY)
        if current is None:
            return session, "unknown", None
        if current - before:
            return session, "shown", None
        if pid is not None and not _alive(pid):
            code = child_exit(_run("xpra", "info", f":{DISPLAY}"), pid)
            if code not in (None, 0):
                return session, "exited", code
            pid = None  # a launcher that handed off: its window may still come
        if now() >= deadline:
            return session, "late", None
        sleep(0.1)


def stop(session: str, grace: float = STOP_GRACE) -> None:
    """Terminates exactly the named workload (NODE-12)."""
    kind, _, rest = session.partition(":")
    if kind == "app":
        end_app(session, grace)
    elif kind == "tui" and ":" in rest:  # a window in a shared session, from before
        subprocess.run(["tmux", "kill-window", "-t", rest], check=True)
    elif kind == "tui":
        # "=": exactly this name; tmux otherwise takes another session that starts with it
        subprocess.run(["tmux", "kill-session", "-t", f"={rest}"], check=True)
    elif kind == "job" and rest.startswith("wd-job-"):
        subprocess.run(["systemctl", "--user", "stop", rest], check=True)
    elif kind == "desktop":
        display = int(rest.split(":")[0])
        subprocess.run(["systemctl", "--user", "stop", f"wd-desktop-{display}"], check=True)
    elif kind == "display":
        subprocess.run(
            ["systemctl", "--user", "stop", f"wraithdock-display@{int(rest)}"], check=True
        )
    else:
        raise ValueError(f"cannot stop {session!r}")


X11_SOCKETS = Path("/tmp/.X11-unix")  # noqa: S108 - the X11 socket directory, read only
DESKTOPS = range(200, 300)  # seamless displays stay below, from DISPLAY up


def free_display(used: set[int]) -> int:
    for display in DESKTOPS:
        socket = X11_SOCKETS / f"X{display}"  # a display some other X server holds
        if display not in used and not socket.exists():
            return display
    raise LookupError("no free desktop display")


# The node's own desktop session, which its user manager exports: a remote app that finds it talks
# to the node's screen (its windows, its file dialogs) instead of the remote display.
OWN_DESKTOP = ("WAYLAND_DISPLAY", "SWAYSOCK", "I3SOCK", "TILEWINSOCK")


def desktop_argv(display: int, argv: list[str]) -> list[str]:
    """`xpra start-desktop` as a transient user unit that ends with its program. Xpra takes the
    child as one command line, so the argv is quoted into it, never joined with spaces."""
    return [
        "systemd-run", "--user", "--collect", f"--unit=wd-desktop-{display}",
        f"--property=UnsetEnvironment={' '.join(OWN_DESKTOP)}", "--",
        "xpra", "start-desktop", f":{display}", "--daemon=no", "--systemd-run=no", "--mdns=no",
        "--opengl=no",  # as wraithdock-display@.service, which says why
        "--exit-with-children=yes", f"--start-child={shlex.join(argv)}",
    ]  # fmt: skip


def ensure_display(display: int) -> None:
    subprocess.run(["systemctl", "--user", "start", f"wraithdock-display@{display}"], check=True)


def _ensure_tmux() -> None:
    subprocess.run(["systemctl", "--user", "start", "wraithdock-tmux"], check=True)
