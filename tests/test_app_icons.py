"""App icons and order in the node manager (NODE-10): what the node finds, what the list shows."""

from __future__ import annotations

import base64
from pathlib import Path

from wraithdock.client import ui
from wraithdock.node import sessions

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"/>'


def put(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_the_node_finds_icons_as_a_desktop_would(tmp_path: Path) -> None:
    icons, pixmaps = tmp_path / "icons", tmp_path / "pixmaps"
    put(icons, "hicolor/128x128/apps/designer.png", PNG)  # only large: still found
    put(icons, "hicolor/scalable/apps/blender.svg", SVG)  # only scalable: sent as SVG
    put(icons, "hicolor/16x16/apps/both.png", PNG)
    put(icons, "hicolor/48x48/apps/both.png", PNG + b"48")  # the size nearest 64 wins
    put(icons, "AdwaitaLegacy/24x24/legacy/utilities-terminal.png", PNG)  # another theme
    put(pixmaps, "xpra.png", PNG)
    find = {"icons": icons, "pixmaps": pixmaps}
    assert sessions.icon_data("designer", **find) == ("png", base64.b64encode(PNG).decode())
    assert sessions.icon_data("blender", **find) == ("svg", base64.b64encode(SVG).decode())
    assert sessions.icon_data("both", **find)[1] == base64.b64encode(PNG + b"48").decode()
    assert sessions.icon_data("utilities-terminal", **find)[0] == "png"
    assert sessions.icon_data("xpra", **find)[0] == "png"
    assert sessions.icon_data("nowhere", **find) == ("", "")
    assert sessions.icon_data("../../etc/passwd", **find) == ("", "")  # a name, not a path
    big = put(icons, "hicolor/64x64/apps/huge.png", PNG + b"\0" * 300 * 1024)
    assert sessions.icon_data("huge", **find) == ("", "") and big.is_file()


def test_an_absolute_icon_path_is_read_when_it_is_an_image(tmp_path: Path) -> None:
    icon = put(tmp_path, "opt/app/icon.svg", SVG)
    assert sessions.icon_data(str(icon))[0] == "svg"
    assert sessions.icon_data(str(put(tmp_path, "secret.txt", b"key")))[0] == ""


def test_the_app_list_is_alphabetical_and_filtered() -> None:
    apps = [
        {"id": "z.desktop", "name": "zathura"},
        {"id": "b.desktop", "name": "Blender"},
        {"id": "a.desktop", "name": "audacity"},
        {"id": "c.desktop", "name": "Codex"},
    ]
    assert [a["name"] for a in ui.ordered(apps, "")] == ["audacity", "Blender", "Codex", "zathura"]
    assert [a["name"] for a in ui.ordered(apps, "B")] == ["Blender"]
    assert [a["name"] for a in ui.ordered(apps, "z.desk")] == ["zathura"]  # the id counts too


def test_the_starting_window_closes_once_the_app_shows_one() -> None:
    shown = '{"v": 1, "session": "gui:100:blender", "window": "shown"}'
    assert ui.start_outcome("Blender", 0, shown) is None
    unknown = '{"v": 1, "session": "tui:wd:@3", "window": "unknown"}'  # nothing to wait for
    assert ui.start_outcome("btop++", 0, unknown) is None
    late = '{"v": 1, "session": "gui:100:blender", "window": "late"}'
    head, note = ui.start_outcome("Blender", 0, late) or ("", "")
    assert "Blender" in head and "no window" in head and "Sessions" in note
    died = '{"v": 1, "session": "gui:100:blender", "window": "exited", "returncode": 134}'
    head, note = ui.start_outcome("Blender", 0, died) or ("", "")
    assert "Blender" in head and "quit while starting" in head and "exit code 134" in note
    head, note = ui.start_outcome("Blender", 6, "remote error: no application 'b.desktop'") or (
        "",
        "",
    )
    assert "Could not start" in head and note == "remote error: no application 'b.desktop'"
    head, note = ui.start_outcome("Blender", 3, "") or ("", "")
    assert note == "the node did not answer (exit 3)"


def test_the_picker_says_why_an_offline_node_shows_no_apps() -> None:
    """DESK-10: a launcher stays clickable; for a node that is not online it says why, and
    starts nothing there."""
    online = {"id": "n", "name": "forge", "state": "online"}
    assert ui.offline_note(online) is None
    down = {"name": "forge", "state": "offline", "last_error": "no route to host",
            "last_seen": "2026-12-13T19:04:51"}  # fmt: skip
    assert ui.offline_note(down) == (
        "forge is offline: no route to host. Last seen 2026-12-13 19:04."
    )
    assert ui.offline_note({"name": "forge", "state": "locked"}) == (
        "forge is locked: it waits for its disk passphrase."
    )
    assert ui.offline_note(None) == "This node is not bound on this computer."


def test_typing_finds_apps_by_name_with_the_best_matches_first() -> None:
    names = ["Antigravity CLI", "btop++", "Claude Code", "Codex", "Code - OSS", "opencode"]
    found = sorted((n for n in names if ui.match_rank(n, "co") is not None),
                   key=lambda n: (ui.match_rank(n, "co"), n.casefold()))  # fmt: skip
    assert found == ["Code - OSS", "Codex", "Claude Code", "opencode"]  # start, word, inside
    assert ui.match_rank("Blender", "") == (0,)  # nothing typed: everything, in name order
    assert ui.category_text("Development;ConsoleOnly;X-XFCE;Utility;") == "Development · Utility"
