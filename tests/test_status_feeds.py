"""The status widget on a client: this computer's status, the bound nodes' streamed (DESK-20)."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import time
import zlib
from pathlib import Path

import pytest

from wraithdock.client import registry, status
from wraithdock.node import desktop, panel


def _node(name: str, state: str = "online") -> registry.Node:
    return registry.Node(id=f"id-{name}", name=name, client_id="c", state=state)


class _Feeder:
    def __init__(self) -> None:
        self.steps = 0
        self.closed = False

    def step(self) -> str:
        self.steps += 1
        return f"wraithdock-status 2\nhead 1\ntitle sampled {self.steps}\n"

    def close(self) -> None:
        self.closed = True


def test_follow_relays_the_sessions_status_file_while_its_helper_writes_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "status"
    panel.publish(path, "wraithdock-status 2\nhead 1\ntitle from the session\n")
    out = io.BytesIO()

    def own() -> desktop.Feeder:
        raise AssertionError("the session's file is fresh: nothing to sample")

    assert desktop.follow(out, path, sleep=lambda _: None, own=own, ticks=2) == 0
    frames = list(status.frames(status.inflate([out.getvalue()])))
    assert frames == ["wraithdock-status 2\nhead 1\ntitle from the session\n"] * 2


def test_follow_samples_the_node_itself_when_nobody_is_logged_in_on_its_screen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "status"
    panel.publish(path, "wraithdock-status 2\nhead 1\ntitle old\n")
    old = time.time() - 60
    os.utime(path, (old, old))  # its helper stopped a minute ago
    made: list[_Feeder] = []

    def own() -> desktop.Feeder:
        made.append(_Feeder())
        return made[-1]  # type: ignore[return-value]

    out = io.BytesIO()
    desktop.follow(out, path, sleep=lambda _: None, own=own, ticks=3)
    frames = list(status.frames(status.inflate([out.getvalue()])))
    assert len(made) == 1 and [f.splitlines()[2] for f in frames] == [
        "title sampled 1", "title sampled 2", "title sampled 3"]  # fmt: skip


def test_follow_ends_quietly_when_the_client_goes_away(tmp_path: Path) -> None:
    class Gone(io.BytesIO):
        def write(self, data: object) -> int:
            raise BrokenPipeError

    panel.publish(tmp_path / "status", "wraithdock-status 2\n")
    assert desktop.follow(Gone(), tmp_path / "status", sleep=lambda _: None) == 0


def test_a_stream_is_cut_into_statuses_and_an_overlong_one_is_dropped_whole() -> None:
    lines = ["wraithdock-status 2\n", "head 1\n", "end\n", "x" * 100 + "\n", "end\n"]
    lines += ["a\n", "end\n"]
    assert list(status.frames(lines, limit=50)) == ["wraithdock-status 2\nhead 1\n", "a\n"]


def test_each_second_of_the_stream_costs_a_fraction_of_a_status(tmp_path: Path) -> None:
    """A status is mostly the one before; the stream sends little more than what changed."""
    sampler = panel.Sampler(Path("/nonexistent"), disk="sda")
    for t in range(4000):  # an hour and more of history in every row
        for row in sampler.rows:
            row.series.add(float(t % 97), float(t % 13))
    head = panel.Header(True, "anvil is online", ("Find it: anvil.local",), "anvil")
    path = tmp_path / "status"
    panel.publish(path, panel.snapshot(head, sampler.rows))

    def second(_: float) -> None:  # a second passes: new values, the file written again
        for row in sampler.rows:
            row.series.add(61.0, 7.0)
        panel.publish(path, panel.snapshot(head, sampler.rows))

    class Sizes(io.BytesIO):
        def __init__(self) -> None:
            super().__init__()
            self.sizes: list[int] = []
            self.mark = 0

        def flush(self) -> None:
            self.sizes.append(self.tell() - self.mark)
            self.mark = self.tell()

    out = Sizes()
    desktop.follow(out, path, sleep=second, ticks=6)
    size = len(path.read_text())
    assert size > 10_000 and max(out.sizes[1:]) < size / 4, (size, out.sizes)
    chunks = [out.getvalue()[i : i + 7] for i in range(0, out.tell(), 7)]  # any cut will do
    assert len(list(status.frames(status.inflate(chunks)))) == 6


def test_a_corrupt_or_endless_stream_inflates_no_further_than_the_limit() -> None:
    z = zlib.compressobj()
    bomb = z.compress(b"x" * 10_000_000) + z.flush()
    assert list(status.inflate([bomb], limit=1000)) == []
    with pytest.raises(zlib.error):
        list(status.inflate([b"not deflate"]))


def test_a_widgets_wish_lasts_fifteen_seconds(tmp_path: Path) -> None:
    want = tmp_path / "want"
    want.mkdir()
    (want / "anvil").touch()
    (want / "all").touch()
    old = time.time() - 60
    os.utime(want / "all", (old, old))
    assert status.wanted(tmp_path, time.time()) == {"anvil"}
    assert status.wanted(tmp_path / "nowhere", time.time()) == set()


def test_a_node_nothing_streams_says_its_state() -> None:
    online = status.placeholder(_node("anvil"))
    assert online.startswith("wraithdock-status 2\nhead 1\n") and "name anvil\n" in online
    locked = status.placeholder(_node("anvil", "locked"))
    assert "head 0\n" in locked and "line Locked: waiting for its disk passphrase" in locked
    gone = registry.Node(id="x", name="gone", client_id="c", state="offline",
                         last_error="no route\tto host")  # fmt: skip
    assert "line Not reachable: no route to host\n" in status.placeholder(gone)


STREAM = """
import sys, time, zlib
z = zlib.compressobj()
for n in range(3):
    text = "wraithdock-status 2\\nhead 1\\ntitle streamed %d\\nend\\n" % n
    sys.stdout.buffer.write(z.compress(text.encode()) + z.flush(zlib.Z_SYNC_FLUSH))
    sys.stdout.buffer.flush()
time.sleep(30)
"""


def _wait(predicate: object, limit: float = 5.0) -> None:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if predicate():  # type: ignore[operator]
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def test_a_wanted_online_node_is_streamed_and_its_stream_ends_with_the_wish(
    tmp_path: Path,
) -> None:
    started: list[subprocess.Popen[bytes]] = []

    def start(node: registry.Node) -> subprocess.Popen[bytes]:
        started.append(subprocess.Popen([sys.executable, "-c", STREAM], stdout=subprocess.PIPE,
                                        stdin=subprocess.DEVNULL))  # fmt: skip
        return started[-1]

    feeds = status.Feeds(tmp_path, start=start)
    (tmp_path / "want").mkdir()
    (tmp_path / "want" / "anvil").touch()
    nodes = [_node("anvil"), _node("forge")]
    try:
        now = time.time()
        feeds.sync(nodes, now)
        file = tmp_path / "status.d/anvil"
        _wait(lambda: "title streamed 2" in file.read_text())
        assert len(started) == 1  # forge: nobody asked
        assert "name forge" in (tmp_path / "status.d/forge").read_text()  # its state only
        feeds.sync(nodes, now + 1)
        assert len(started) == 1  # still the one stream
        feeds.sync(nodes, now + status.WANTED + 1)  # the widget went away
        assert started[0].poll() is not None and not feeds.streams
        assert "name anvil" in file.read_text()  # its state again, kept current
    finally:
        feeds.close()
        for p in started:
            if p.poll() is None:
                p.kill()


def test_no_stream_to_a_node_that_is_not_online_and_no_file_for_one_no_longer_bound(
    tmp_path: Path,
) -> None:
    def start(node: registry.Node) -> subprocess.Popen[bytes]:
        raise AssertionError("not online: nothing to stream")

    feeds = status.Feeds(tmp_path, start=start)
    (tmp_path / "want").mkdir()
    (tmp_path / "want" / "all").touch()
    panel.publish(tmp_path / "status.d/old", "wraithdock-status 2\n")
    unbound = registry.Node(id="u", name="spare", state="online")  # no binding
    feeds.sync([_node("anvil", "locked"), unbound], time.time())
    assert sorted(p.name for p in (tmp_path / "status.d").iterdir()) == ["anvil"]


def test_this_computer_is_sampled_once_a_widget_asks_unless_another_helper_writes_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "status"
    panel.publish(path, "wraithdock-status 2\n")  # this computer is a node: its session writes it
    feeder = _Feeder()
    local = status.Local(path=path, make=lambda: feeder, sleep=lambda _: None)  # type: ignore[arg-type,return-value]
    local()
    assert local.thread is None
    old = time.time() - 60
    os.utime(path, (old, old))
    local()
    try:
        _wait(lambda: "title sampled" in path.read_text())
    finally:
        local.close()
    assert feeder.closed


def test_feeds_sample_this_computer_only_when_asked(tmp_path: Path) -> None:
    asked: list[int] = []

    def start(node: registry.Node) -> subprocess.Popen[bytes]:
        raise AssertionError("no node")

    def local() -> None:
        asked.append(1)

    feeds = status.Feeds(tmp_path, start=start, local=local)
    feeds.sync([], time.time())
    assert asked == []
    (tmp_path / "want").mkdir()
    (tmp_path / "want" / "local").touch()
    feeds.sync([], time.time())
    assert asked == [1]


def test_the_manager_installs_the_widget_and_places_a_compact_card_once(tmp_path: Path) -> None:
    home, state = tmp_path / "home", tmp_path / "state/status-card"
    assert not status.setup(home, state)  # no tileWin here: nothing to do
    conf = home / ".config/tileWin/taskbar.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("layout window {\n\tright clock\n}\n")
    assert status.setup(home, state)
    text = conf.read_text()
    assert "code:wraithdock-status { column -3; row 0; size 3x4; background no; mode compact;" \
        " source all }" in text and text.count("desktop_widgets {") == 1  # fmt: skip
    assert (home / ".config/tileWin/widgets/wraithdock-status.c").exists()
    conf.write_text("layout window {\n\tright clock\n}\n")  # the user removed it
    assert not status.setup(home, state) and "wraithdock-status" not in conf.read_text()


def test_the_manager_leaves_a_desktop_with_the_users_own_cards_alone(tmp_path: Path) -> None:
    home, state = tmp_path / "home", tmp_path / "state/status-card"
    conf = home / ".config/tileWin/taskbar.conf"
    conf.parent.mkdir(parents=True)
    own = "desktop_widgets {\n\tagents {\n\t\tsize 6x4\n\t}\n}\n"
    conf.write_text(own)
    assert not status.setup(home, state)
    assert conf.read_text() == own  # an unplaced card of theirs would lose its cells to ours
    assert (home / ".config/tileWin/widgets/wraithdock-status.c").exists()  # theirs to add


def test_the_card_joins_the_users_own_desktop_widgets(tmp_path: Path) -> None:
    conf = tmp_path / "taskbar.conf"
    conf.write_text("desktop_widgets {\n\tagents {\n\t\tsize 6x4\n\t}\n}\n")
    assert desktop.place_card(conf, (3, 4), "mode compact")
    text = conf.read_text()
    assert text.count("desktop_widgets {") == 1 and "agents {" in text
    assert text.index("code:wraithdock-status") < text.index("agents {")
    assert not desktop.place_card(conf, (3, 4))  # one is there: theirs to keep


def test_this_computers_head_names_no_stick() -> None:
    net = desktop.Net(True, ("192.168.0.10",))
    head = desktop.header("desk", net, ["OS: Arch Linux"], (), node=False)
    assert head.title == "desk is online" and head.name == "desk"
    assert head.lines == ("This computer · 192.168.0.10", "Arch Linux")
    off = desktop.header("desk", desktop.Net(False, ()), [], ("Home",), node=False)
    assert "stick" not in " ".join(off.lines) and not off.online
    assert "name desk\n" in panel.snapshot(head, [])


def test_the_widget_verb_installs_it_and_says_how_to_place_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from wraithdock.client import cli

    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main(["widget"]) == 0  # no tileWin: nothing to do, and it says so
    assert "tileWin" in capsys.readouterr().out
    conf = tmp_path / ".config/tileWin/taskbar.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("desktop_widgets {\n\tagents {\n\t\tsize 6x4\n\t}\n}\n")
    assert cli.main(["widget"]) == 0
    out = capsys.readouterr().out
    assert (tmp_path / ".config/tileWin/widgets/wraithdock-status.c").exists()
    assert "code:wraithdock-status" in out and "mode compact" in out  # theirs to place
    assert "wraithdock-status" not in conf.read_text()
