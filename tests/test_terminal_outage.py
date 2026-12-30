"""A terminal whose node is out of reach (DESK-14): the last picture turns grey under one still box,
attempts to reconnect stay invisible, and no key typed meanwhile reaches the session."""

from __future__ import annotations

import os
import pty
import re
import sqlite3
import threading
import time
from collections.abc import Callable

import pytest

from wraithdock.client import cli, clipboard, machine, outage, registry, service


def placed(drawn: bytes) -> dict[int, tuple[int, str]]:
    """row -> (column, text) of what a drawing puts on the screen."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", drawn.decode())
    found = re.findall(r"\x1b\[(\d+);(\d+)H([^\x1b]+)", text)
    return {int(row): (int(column), said) for row, column, said in found}


def test_the_box_is_in_the_middle_and_fits() -> None:
    rows = placed(outage.box(["main on forge", "Connection lost at 14:02"], 80, 24))
    texts = [said for _, said in rows.values()]
    assert any("main on forge" in t for t in texts) and any("14:02" in t for t in texts)
    assert len({len(t) for t in texts}) == 1  # a rectangle
    column, width = next(iter(rows.values()))[0], len(texts[0])
    assert abs((column - 1) - (80 - (column - 1) - width)) <= 1
    assert abs((min(rows) - 1) - (24 - max(rows))) <= 1


@pytest.mark.parametrize(("columns", "lines"), [(20, 5), (8, 2), (1, 1), (300, 90)])
def test_the_box_never_leaves_a_small_window(columns: int, lines: int) -> None:
    said = ["main on forge", "Connection lost at 14:02: " + "no route to host " * 20, "x"]
    for row, (column, text) in placed(outage.box(said, columns, lines)).items():
        assert 1 <= row <= lines and column >= 1 and column - 1 + len(text) <= columns


def test_a_new_box_leaves_nothing_of_the_one_before() -> None:
    old = outage.box(["main on forge", "Connection lost at 14:02: No route to host"], 80, 24)
    gone = placed(outage.wipe(old))
    assert {r: (c, len(t)) for r, (c, t) in gone.items()} == {
        r: (c, len(t)) for r, (c, t) in placed(old).items()
    }
    assert not "".join(t for _, t in gone.values()).strip()
    assert outage.wipe(b"").count(b"H") == 0


def test_the_reason_is_ssh_s_last_line_without_control_characters() -> None:
    said = b"ssh: connect to host 192.0.2.7 port 22: No route to host\r\n"
    assert outage.reason(said) == "No route to host"
    assert outage.reason(b"") == ""
    assert "\x1b" not in outage.reason(b"Connection \x1b]2;evil\x07closed\r\n")
    assert outage.reason(b"dev@192.0.2.7: Permission denied (publickey).\r\n").startswith(
        "Permission denied"
    )


def test_grey_is_undone_completely() -> None:
    on, off = outage.GREY_ON, outage.GREY_OFF
    assert on.count(b"rgb:") >= 258  # 256 palette entries, foreground, background
    assert b"\x1b]104\x1b\\" in off and b"\x1b]110\x1b\\" in off and b"\x1b]111\x1b\\" in off
    for _, red, green, blue in re.findall(rb"(\d+);rgb:(\w\w)/(\w\w)/(\w\w)", on):
        assert red == green == blue


class Bridge:
    """`service.terminal` on a pseudo-terminal of its own, with scripts in ssh's place."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, scripts: list[str], busy: int = 0) -> None:
        self.master, self.slave = pty.openpty()
        self.busy = busy  # how many reads of the registry fail as "database is locked"
        self.shown, self.code, self.started = b"", -1, 0
        node = registry.Node(id="n", name="forge", addresses=["192.0.2.7"], client_id="c")

        class Reg:
            def get(_reg, _id: str) -> registry.Node:  # noqa: N805 - the bridge is `self`
                if self.busy > 0:
                    self.busy -= 1
                    raise sqlite3.OperationalError("database is locked")
                return node

        def argv(_node: object, _remote: object, _tty: bool, batch: bool = False) -> list[str]:
            script = scripts[min(self.started, len(scripts) - 1)]
            self.started += 1
            self.batch = batch
            return ["sh", "-c", script]

        monkeypatch.setattr("wraithdock.client.cli.ssh_argv_tty", argv)
        monkeypatch.setattr(machine, "backoff", lambda *_: 0.3)
        monkeypatch.setattr(clipboard, "copy", lambda *_: None)

        def run() -> None:
            self.code = service.terminal(Reg(), node, "main", self.slave, self.slave)  # type: ignore[arg-type]

        self.thread = threading.Thread(target=run, daemon=True)
        threading.Thread(target=self.read, daemon=True).start()
        self.thread.start()

    def read(self) -> None:
        while True:
            try:
                self.shown += os.read(self.master, 65536)
            except OSError:
                return

    def until(self, what: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 8
        while not what():
            assert time.monotonic() < deadline, self.shown[-600:]
            time.sleep(0.01)


LOST = r"printf '\033[?1049hlast picture'; exit 255"
REFUSED = "echo 'ssh: connect to host 192.0.2.7 port 22: No route to host'; exit 255"


def test_attempts_are_invisible_and_the_box_stays_still(monkeypatch: pytest.MonkeyPatch) -> None:
    b = Bridge(monkeypatch, [LOST, REFUSED])
    b.until(lambda: b.started >= 5)
    after = b.shown[b.shown.index(b"last picture") :]
    assert after.count(outage.GREY_ON) == 1 and outage.GREY_OFF not in after
    assert outage.plain(80, 24) in after  # RGB colours, which no palette holds
    assert b"ssh: connect" not in after and b"forge (offline)" in after
    assert "Connection lost" in after.decode() and "No route to host" in after.decode()
    assert after.count(b"\x1b]2;") == 1  # the title says offline once and stays
    drawn = after.count(b"Connection lost")
    assert drawn <= 2  # the loss, then once more with ssh's reason
    assert b.batch  # nobody sees a question ssh would ask now
    os.write(b.master, b"\x03")
    b.thread.join(5)
    assert not b.thread.is_alive()
    b.until(lambda: b.shown.endswith(outage.CLOSE))


def test_the_picture_gets_its_colours_back_and_lost_keys_stay_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    back = (
        r"sleep 0.3; printf '\033[?1049hback\n'; read -r line; "
        "printf 'got<%s>' \"$line\"; sleep 0.2"
    )
    b = Bridge(monkeypatch, [LOST, REFUSED, back])
    b.until(lambda: outage.GREY_ON in b.shown)
    while b.started < 3:
        os.write(b.master, b"rm -rf\n")
        time.sleep(0.02)
    os.write(b.master, b"rm -rf\n")  # during the attempt that succeeds
    b.until(lambda: b"back" in b.shown)
    assert b.shown.index(outage.GREY_OFF) < b.shown.index(b"back")
    os.write(b.master, b"ok\n")
    b.until(lambda: b"got<" in b.shown)
    b.thread.join(5)
    assert b"got<ok>" in b.shown and b"rm -rf" not in b.shown and b.code == 0


def test_a_node_out_of_reach_from_the_start_shows_the_box_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = Bridge(monkeypatch, [REFUSED])
    b.until(lambda: b.started >= 3)
    assert "Cannot reach it" in b.shown.decode() and "Connection lost" not in b.shown.decode()
    os.write(b.master, b"\x03")
    b.thread.join(5)
    assert not b.thread.is_alive()


def test_an_attempt_gives_up_soon_where_nothing_answers() -> None:
    """Another network drops the packets: ssh then waits over two minutes, the window shows no
    box that long, and a node that is back is tried that much later."""
    node = registry.Node(id="n", name="forge", addresses=["192.0.2.7"], client_id="c")
    argv = cli.ssh_argv_tty(node, ["tmux"], True)
    assert "ConnectTimeout=10" in argv[: argv.index(node.alias)]


def test_a_busy_registry_while_reconnecting_keeps_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DESK-14, CLI-19: reading the node again fails while another process writes the registry;
    that is one more failed attempt, and the window reattaches once the node answers."""
    back = r"printf '\033[?1049hback\n'; sleep 0.2"
    b = Bridge(monkeypatch, [LOST, REFUSED, back], busy=2)
    b.until(lambda: b"back" in b.shown)
    b.thread.join(5)
    assert not b.thread.is_alive() and b.code == 0 and b.busy == 0
