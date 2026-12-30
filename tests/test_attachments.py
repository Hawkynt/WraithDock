"""Desired attachments, manual detach and the window placeholders (PRD-07 RLY-07, 08, 12)."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from wraithdock.client import attachments, registry, service
from wraithdock.client.attachments import Window


@pytest.fixture(autouse=True)
def private_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))


def node(name: str = "alpha", id: str = "n1") -> registry.Node:
    return registry.Node(id=id, name=name, addresses=[f"{name}.local"], client_id="c1")


def test_an_attachment_is_wanted_until_disconnected_and_again_after_reconnect() -> None:
    attachments.want("n1")
    assert attachments.restorable(["n1", "n2"]) == ["n1"]
    attachments.suspend("n1")  # RLY-12: manual detach
    assert attachments.restorable(["n1"]) == []
    attachments.resume("n1")
    assert attachments.restorable(["n1"]) == ["n1"]
    attachments.forget("n1")  # unbind
    assert attachments.restorable(["n1"]) == []


def test_suspending_a_node_never_touches_another() -> None:
    """RLY-07: each node's attachment is its own record and its own process."""
    attachments.want("n1")
    attachments.want("n2")
    attachments.suspend("n1")
    assert attachments.restorable(["n1", "n2"]) == ["n2"]
    assert attachments.path("n1") != attachments.path("n2")


def test_the_record_is_versioned_and_a_foreign_one_is_ignored() -> None:
    attachments.want("n1")
    data = json.loads(attachments.path("n1").read_text())
    assert data["v"] == attachments.VERSION
    attachments.path("n1").write_text(json.dumps({"v": 99, "wanted": True}))
    assert attachments.restorable(["n1"]) == []
    attachments.path("n1").write_text("not json")
    assert attachments.restorable(["n1"]) == []


def test_windows_round_trip_with_their_geometry() -> None:
    shown = [Window(3, "editor", 10, 20, 640, 480), Window(7, "term", -5, 0, 80, 24)]
    attachments.save_windows("n1", shown)
    assert attachments.load_windows("n1") == shown
    assert attachments.load_windows("n2") == []


def test_stored_windows_reject_hostile_values() -> None:
    attachments.windows_path("n1").parent.mkdir(parents=True, exist_ok=True)
    attachments.windows_path("n1").write_text(
        json.dumps(
            {
                "v": 1,
                "windows": [
                    {"wid": "x"},
                    [1],
                    {"wid": 1, "title": "t" * 5000, "x": 0, "y": 0, "w": 10**9, "h": 5},
                ],
            }
        )  # fmt: skip
    )
    got = attachments.load_windows("n1")
    assert len(got) == 1
    assert len(got[0].title) <= attachments.TITLE_MAX
    assert got[0].w <= attachments.SIZE_MAX


def test_files_are_private() -> None:
    attachments.want("n1")
    attachments.save_windows("n1", [Window(1, "secret title", 0, 0, 10, 10)])
    for file in (attachments.path("n1"), attachments.windows_path("n1")):
        assert file.stat().st_mode & 0o077 == 0


def test_a_node_id_cannot_escape_the_directory() -> None:
    with pytest.raises(ValueError):
        attachments.path("../x")


def test_relay_argv_names_the_node_and_its_alias() -> None:
    argv, env = attachments.relay_argv(node(), Path("/c/ssh_config"))
    assert argv[:3] == [sys.executable, "-m", "wraithdock.relay.xpra_6"]
    assert "ssh://wd-alpha/100" in argv
    assert "--ssh=ssh -F /c/ssh_config" in argv
    assert env["WRAITHDOCK_NODE"] == "alpha" and env["WRAITHDOCK_NODE_ID"] == "n1"


def test_the_relay_runs_under_xwayland_on_a_wayland_desktop() -> None:
    """README support matrix: Wayland desktops are served through XWayland. GNOME and KWin put
    WAYLAND_DISPLAY in the session's environment, and GTK would pick it up."""
    _, env = attachments.relay_argv(node(), Path("/c/ssh_config"))
    assert env["GDK_BACKEND"] == "x11"


def test_a_stale_pidfile_is_not_a_running_relay(tmp_path: Path) -> None:
    attachments.pidfile("n1").parent.mkdir(parents=True, exist_ok=True)
    attachments.pidfile("n1").write_text(str(os.getpid()))  # alive, but not a relay
    assert attachments.running("n1") is None
    attachments.pidfile("n1").write_text("2147483646")
    assert attachments.running("n1") is None


def test_a_relay_is_known_by_pid_and_start_time_whatever_its_title(tmp_path: Path) -> None:
    """Xpra retitles its process (`xpra attach …`): the module name leaves /proc/<pid>/cmdline,
    and a relay judged by it was started again after every probe, the new one making the node
    drop the old as "new client" (#205)."""
    retitled = subprocess.Popen(["sleep", "30"])  # a live process without the module name
    try:
        attachments.record_pid("n1", retitled.pid)
        assert attachments.running("n1") == retitled.pid
        pid, start = attachments.pidfile("n1").read_text().split()
        attachments.pidfile("n1").write_text(f"{pid} {int(start) + 1}\n")  # the pid reused
        assert attachments.running("n1") is None
    finally:
        retitled.kill()
        retitled.wait()
    assert attachments.running("n1") is None


def test_stop_ends_only_that_nodes_relay(tmp_path: Path) -> None:
    """A real process standing in for the relay: its command line carries the module name."""
    script = tmp_path / "wraithdock.relay.xpra_6"
    script.write_text("import time\nwhile True: time.sleep(1)\n")
    relays = {}
    for nid in ("n1", "n2"):
        relays[nid] = subprocess.Popen([sys.executable, str(script)])
        attachments.pidfile(nid).parent.mkdir(parents=True, exist_ok=True)
        attachments.pidfile(nid).write_text(str(relays[nid].pid))
    try:
        assert attachments.running("n1") == relays["n1"].pid
        assert attachments.stop("n1")
        assert relays["n1"].wait(5) is not None
        assert relays["n2"].poll() is None
        assert attachments.running("n1") is None
    finally:
        for p in relays.values():
            p.kill()
            p.wait()


def test_placeholder_lines_say_what_is_known() -> None:
    lines = attachments.placeholder_lines("alpha", "Editor", time.time() - 60)
    assert lines[:2] == ["Editor", "from alpha"]
    assert any("not reachable" in line.lower() for line in lines)
    assert "Reconnects by itself when the connection is back" in lines


def test_the_service_restores_only_wanted_unsuspended_bound_nodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RLY-08 after a client reboot, RLY-12 for the detached node."""
    from wraithdock.client import cli, service

    reg = registry.Registry()
    nodes = [node("alpha", "n1"), node("beta", "n2"), node("gamma", "n3"),
             registry.Node(id="n4", name="delta")]  # fmt: skip
    attachments.want("n1")
    attachments.want("n2")
    attachments.suspend("n2")
    attachments.want("n4")  # not bound (any more)
    started: list[str] = []
    monkeypatch.setattr(cli, "attach", lambda n: started.append(n.id))
    assert service.restore(reg, nodes) == ["n1"]
    assert started == ["n1"]


def test_disconnect_suspends_and_stops_reconnect_resumes(monkeypatch: pytest.MonkeyPatch) -> None:
    from wraithdock.client import cli

    reg = registry.Registry()
    reg.save(node())
    attachments.want("n1")
    stopped: list[str] = []
    started: list[str] = []

    def stop(node_id: str) -> bool:
        stopped.append(node_id)
        return True

    monkeypatch.setattr(attachments, "stop", stop)
    monkeypatch.setattr(cli, "attach", lambda n: started.append(n.id))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    assert cli.main(["disconnect", "alpha"]) == 0
    assert stopped == ["n1"] and attachments.restorable(["n1"]) == []
    assert cli.main(["reconnect", "alpha"]) == 0
    assert started == ["n1"] and attachments.restorable(["n1"]) == ["n1"]


MIB = 1024 * 1024


def test_eviction_takes_the_oldest_frames_until_the_node_fits() -> None:
    """RLY-09: (wid, bytes, last frame time); per-node cap first."""
    frames = [(1, 100 * MIB, 30.0), (2, 100 * MIB, 10.0), (3, 100 * MIB, 20.0)]
    assert attachments.evictions(frames, 256 * MIB, 0, 1024 * MIB) == [2]
    assert attachments.evictions(frames, 300 * MIB, 0, 1024 * MIB) == []
    assert attachments.evictions(frames, 50 * MIB, 0, 1024 * MIB) == [2, 3, 1]


def test_eviction_respects_the_global_cap_given_the_other_relays() -> None:
    frames = [(1, 100 * MIB, 30.0), (2, 100 * MIB, 10.0)]
    assert attachments.evictions(frames, 256 * MIB, 900 * MIB, 1024 * MIB) == [2]
    assert attachments.evictions(frames, 256 * MIB, 1024 * MIB, 1024 * MIB) == [2, 1]


def test_memory_reports_of_dead_relays_do_not_count(tmp_path: Path) -> None:
    script = tmp_path / "wraithdock.relay.xpra_6"
    script.write_text("import time\nwhile True: time.sleep(1)\n")
    other = subprocess.Popen([sys.executable, str(script)])
    try:
        attachments.record_pid("n2", other.pid)
        attachments.report_memory("n2", 300 * MIB)
        attachments.report_memory("n3", 500 * MIB)  # no relay runs for n3 any more
        attachments.report_memory("n1", 7)
        assert attachments.others_memory("n1") == 300 * MIB
    finally:
        other.kill()
        other.wait()
    assert attachments.others_memory("n1") == 0


def test_previews_are_private_bounded_and_cleared(tmp_path: Path) -> None:
    """RLY-10: 0600, size-bounded (oldest go first), cleared per node and on demand."""
    for wid in range(5):
        attachments.save_preview("n1", wid, b"x" * 1000, limit=3500)
        time.sleep(0.01)
    kept = sorted(p.name for p in attachments.preview_dir("n1").iterdir())
    assert kept == ["2.png", "3.png", "4.png"]
    assert all(p.stat().st_mode & 0o077 == 0 for p in attachments.preview_dir("n1").iterdir())
    assert attachments.preview_dir("n1").stat().st_mode & 0o077 == 0
    assert attachments.preview("n1", 4) == attachments.preview_dir("n1") / "4.png"
    assert attachments.preview("n1", 0) is None
    attachments.save_preview("n2", 1, b"y")
    attachments.clear_previews("n1")
    assert attachments.preview("n1", 4) is None and attachments.preview("n2", 1) is not None
    attachments.clear_previews()
    assert attachments.preview("n2", 1) is None


def test_unbind_clears_the_previews(monkeypatch: pytest.MonkeyPatch) -> None:
    from wraithdock.client import cli, ssh

    reg = registry.Registry()
    reg.save(node())
    reg.keys("n1").mkdir(parents=True, exist_ok=True)
    attachments.save_preview("n1", 1, b"x")
    monkeypatch.setattr(ssh, "revoke_self", lambda reg, node: True)
    monkeypatch.setattr(registry, "write_config", lambda *a: None)
    assert cli.main(["unbind", "alpha"]) == 0
    assert attachments.preview("n1", 1) is None


def test_previews_clear_on_demand() -> None:
    from wraithdock.client import cli

    attachments.save_preview("n1", 1, b"x")
    assert cli.main(["previews", "--clear"]) == 0
    assert attachments.preview("n1", 1) is None


def test_terminal_attachments_follow_want_drop_suspend_resume_and_forget() -> None:
    """CLI-02, RLY-12: desired terminal sessions survive reboot until detached or forgotten."""
    attachments.want_terminal("n1", "main")
    attachments.want_terminal("n1", "build")
    attachments.want_terminal("n1", "main")  # idempotent, no duplicates
    assert attachments.restorable_terminals("n1") == ["main", "build"]
    assert attachments.terminals_path("n1").stat().st_mode & 0o077 == 0
    attachments.suspend("n1")
    assert attachments.restorable_terminals("n1") == []
    attachments.resume("n1")
    assert attachments.restorable_terminals("n1") == ["main", "build"]
    attachments.drop_terminal("n1", "build")
    assert attachments.restorable_terminals("n1") == ["main"]
    attachments.forget("n1")
    assert attachments.restorable_terminals("n1") == []


def test_terminal_pid_tracking_stops_only_that_nodes_terminals() -> None:
    p1 = subprocess.Popen(["sleep", "30"])
    p2 = subprocess.Popen(["sleep", "30"])
    try:
        attachments.record_terminal_pid("n1", "main", p1.pid)
        attachments.record_terminal_pid("n2", "main", p2.pid)
        assert attachments.terminal_running("n1", "main") == p1.pid
        assert attachments.stop_terminals("n1") == 1
        assert p1.wait(5) is not None
        assert p2.poll() is None
        assert attachments.terminal_running("n1", "main") is None
        assert attachments.terminal_running("n2", "main") == p2.pid
    finally:
        for p in (p1, p2):
            p.kill()
            p.wait()


def test_restore_terminals_opens_only_live_unattached_sessions_and_drops_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PRD-05 CLI-02/CLI-11: after reboot, reopen wanted tmux sessions still live on the node,
    skip any already open here, and drop sessions that ended remotely instead of relaunching."""
    from wraithdock.client import cli, service, ssh

    reg = registry.Registry()
    n1 = node("alpha", "n1")
    n1.state = "online"
    attachments.want_terminal("n1", "main")
    attachments.want_terminal("n1", "build")
    attachments.want_terminal("n1", "gone")
    monkeypatch.setattr(
        ssh,
        "rpc",
        lambda n, op, *a, **k: {"v": 1, "tmux": [{"name": "main"}, {"name": "build"}]},
    )
    monkeypatch.setattr(
        attachments,
        "terminal_running",
        lambda nid, sess: 999 if (nid, sess) == ("n1", "build") else None,
    )
    opened: list[tuple[str, str]] = []
    monkeypatch.setattr(cli, "open_terminal", lambda n, s: opened.append((n.id, s)))
    assert service.restore_terminals(reg, [n1]) == [("n1", "main")]
    assert opened == [("n1", "main")]
    assert attachments.restorable_terminals("n1") == ["main", "build"]

    attachments.suspend("n1")
    opened.clear()
    assert service.restore_terminals(reg, [n1]) == []
    assert opened == []


def test_open_terminal_records_and_disconnect_stops_terminals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wraithdock.client import cli

    reg = registry.Registry()
    n1 = node()
    reg.save(n1)
    monkeypatch.setattr(cli, "terminal_emulator", lambda: ["xterm", "-e"])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: None)
    cli.open_terminal(n1, "main")
    assert attachments.restorable_terminals("n1") == ["main"]

    stopped: list[str] = []

    def stop_terms(nid: str) -> int:
        stopped.append(nid)
        return 1

    monkeypatch.setattr(attachments, "stop_terminals", stop_terms)
    monkeypatch.setattr(attachments, "stop", lambda nid: False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    assert cli.main(["disconnect", "alpha"]) == 0
    assert stopped == ["n1"] and attachments.restorable_terminals("n1") == []
    assert cli.main(["reconnect", "alpha"]) == 0
    assert attachments.restorable_terminals("n1") == ["main"]


def test_service_restores_terminals_once_when_online_not_every_probe_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closing a terminal window mid-session must not make the next 30s probe reopen it."""
    from wraithdock.client import cli, files, service

    reg = registry.Registry()
    n1 = node()
    reg.save(n1)
    monkeypatch.setattr(service, "restore", lambda r, ns: [])
    monkeypatch.setattr(service, "write_launchers", lambda n, f: 0)
    monkeypatch.setattr(files, "sync", lambda ns: None)

    def fake_probe(r: registry.Registry, n: registry.Node) -> int:
        n.state = "online"
        r.save(n)
        return 0

    monkeypatch.setattr(cli, "probe", fake_probe)
    restored: list[str] = []

    def fake_restore(r: registry.Registry, ns: list[registry.Node]) -> list[tuple[str, str]]:
        restored.extend(n.id for n in ns)
        return []

    monkeypatch.setattr(service, "restore_terminals", fake_restore)
    svc = service.Service()
    svc.tick(100.0)
    svc.tick(200.0)  # second online probe 100s later: must not pop closed terminals back up
    assert restored == ["n1"]


def test_saving_while_walking_the_nodes_survives_another_process_s_write(tmp_path: Path) -> None:
    """CLI-19: the service saves a node while it walks all of them. A write by another process
    (the tray, a terminal) in between must not end that save with "database is locked"."""
    service_side, other = registry.Registry(tmp_path), registry.Registry(tmp_path)
    for name, nid in (("alpha", "n1"), ("beta", "n2")):
        service_side.save(node(name, nid))
    for n in service_side.nodes():
        other.save(node("gamma", "n3"))  # committed meanwhile by somebody else
        n.state = "online"
        service_side.save(n)
    assert {n.id: n.state for n in registry.Registry(tmp_path).nodes()}["n2"] == "online"


def test_a_hung_session_listing_forgets_no_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI-19: a busy node whose tmux listing hung answers `"tmux": null`; the terminals
    remembered for it stay remembered and none is reopened on a guess."""
    from wraithdock.client import cli, service, ssh

    reg = registry.Registry()
    n1 = node("alpha", "n1")
    n1.state = "online"
    attachments.want_terminal("n1", "main")
    monkeypatch.setattr(ssh, "rpc", lambda n, op, *a, **k: {"v": 1, "tmux": None})
    opened: list[tuple[str, str]] = []
    monkeypatch.setattr(cli, "open_terminal", lambda n, s: opened.append((n.id, s)))
    assert service.restore_terminals(reg, [n1]) == []
    assert opened == []
    assert attachments.restorable_terminals("n1") == ["main"]


def test_a_busy_registry_does_not_end_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI-19: a probe round that fails on a busy registry is tried again on the next tick."""
    from wraithdock.client import service

    svc = service.Service()
    rounds: list[float] = []

    def tick(now: float) -> None:
        rounds.append(now)
        if len(rounds) == 1:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(svc, "tick", tick)
    svc.step(1.0)
    svc.step(2.0)
    assert rounds == [1.0, 2.0]


def test_the_login_watcher_ends_with_the_service(tmp_path: Path) -> None:
    """CLI-19: the service runs with KillMode=process so relays and ssh masters outlive a
    restart; its logind watcher must not, or every restart leaves one behind."""
    pid_file = tmp_path / "pid"
    code = (
        "import sys; from wraithdock.client import service; "
        "w = service.login_watcher(['sleep', '60']); "
        f"open({str(pid_file)!r}, 'w').write(str(w.pid)); sys.exit(0)"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(pid):
        assert time.monotonic() < deadline, "the watcher outlived its service"
        time.sleep(0.05)


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def _left_behind(new_session: bool, argv: list[str]) -> int:
    """A process whose starter has ended. new_session=False: it stayed in the starter's session,
    as a helper of an earlier service start does; True: it has a session of its own, as a relay,
    a terminal window or an ssh master has."""
    code = (
        "import os, subprocess, sys; os.setsid(); "
        f"p = subprocess.Popen({argv!r}, start_new_session={new_session}, "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          check=True, timeout=10)  # fmt: skip
    return int(done.stdout)


def _wait_for_child(parent: int) -> int:
    deadline = time.monotonic() + 5
    while True:
        kids = subprocess.run(["pgrep", "-P", str(parent)], capture_output=True, text=True)
        if kids.stdout.split():
            return int(kids.stdout.split()[0])
        assert time.monotonic() < deadline, "the launched program did not start its child"
        time.sleep(0.02)


def test_strays_are_the_helpers_an_earlier_start_left_behind() -> None:
    """CLI-20: what this start runs stays; so does what was launched for the user (a relay, a
    terminal, an ssh master: sessions of their own) with its children. A process of a session
    whose leader, an earlier service start, has ended is a leftover."""
    mine = subprocess.Popen(["sleep", "60"])
    leftover = _left_behind(False, ["sleep", "60"])
    launched = _left_behind(True, ["bash", "-c", "sleep 60; true"])
    launched_child = _wait_for_child(launched)
    group = [os.getpid(), mine.pid, leftover, launched, launched_child]
    try:
        assert service.strays(os.getpid(), group) == [leftover]
    finally:
        for pid in group[1:]:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        mine.wait()


def test_the_service_ends_the_strays_of_its_own_unit_only(tmp_path: Path) -> None:
    """CLI-20: under wraithdock.service the leftovers end at start; started from a terminal, the
    service shares its group with the terminal's programs and ends nothing."""
    leftover = _left_behind(False, ["sleep", "60"])
    group = tmp_path / "user.slice/app.slice/wraithdock.service"
    group.mkdir(parents=True)
    (group / "cgroup.procs").write_text(f"{os.getpid()}\n{leftover}\n")
    try:
        mine = tmp_path / "self-terminal"
        mine.write_text("0::/user.slice/app.slice/vte-spawn-1.scope\n")
        assert service.end_strays(cgroup=mine, root=tmp_path) == []
        assert _alive(leftover)
        unit = tmp_path / "self-unit"
        unit.write_text("0::/user.slice/app.slice/wraithdock.service\n")
        assert service.end_strays(cgroup=unit, root=tmp_path) == [leftover]
        deadline = time.monotonic() + 5
        while _alive(leftover):
            assert time.monotonic() < deadline, "the leftover outlived the service's start"
            time.sleep(0.02)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(leftover, signal.SIGKILL)
