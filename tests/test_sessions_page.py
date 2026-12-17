"""The manager's Sessions page (DESK-04): what it lists, what Stop names, what a failure says."""

from __future__ import annotations

import pytest

from wraithdock.client import ui

REPLY = {
    "tmux": [{"name": "btop-36a8", "attached": "0", "command": "btop"}],
    "displays": [{"display": 100, "state": "live"}],
    "apps": [
        {"id": "app:100:42:7", "display": 100, "pid": 42, "command": "NotepadNext",
         "windows": ["Neu 1"]},
        {"id": "app:100:43:8", "display": 100, "pid": 43, "command": "hung", "windows": []},
    ],
    "jobs": [{"Id": "wd-job-x.service", "ActiveState": "active", "Result": "success"}],
}  # fmt: skip


def test_stop_names_the_session_the_way_the_node_takes_it() -> None:
    """The bare name shown in the list was refused: "cannot stop 'btop-36a8'"."""
    groups = dict(ui.session_groups(REPLY))
    assert [[r.stop for r in rows] for rows in groups.values()] == [
        ["app:100:42:7", "app:100:43:8"],
        ["tui:btop-36a8"],
        ["display:100"],
        ["job:wd-job-x.service"],
    ]


def test_a_row_says_what_runs_in_it() -> None:
    groups = dict(ui.session_groups(REPLY))
    apps, terminals = groups["Apps"], groups["Terminals (tmux)"]
    assert [r.name for r in apps] == ["Neu 1", "hung"]
    assert "NotepadNext" in apps[0].state and "no window" in apps[1].state
    assert terminals[0].state == "detached  ·  runs btop"
    assert terminals[0].reattach == "btop-36a8" and not apps[0].reattach


def test_a_node_with_older_software_still_lists_its_sessions() -> None:
    old = {"tmux": [{"name": "main", "attached": "2"}], "displays": [], "jobs": []}
    groups = dict(ui.session_groups(old))
    assert groups["Terminals (tmux)"][0].state == "attached" and groups["Apps"] == []


def test_a_node_that_does_not_answer_is_not_an_empty_list(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = ui.Backend()
    monkeypatch.setattr(backend, "verb", lambda *_a: (2, "unreachable: no answer"))
    with pytest.raises(RuntimeError, match="no answer"):
        backend.sessions("id")


def test_the_page_opens_on_a_node_that_is_online() -> None:
    nodes = [{"id": "a", "state": "offline"}, {"id": "b", "state": "online"}]
    assert ui.first_node(nodes) == "b"
    assert ui.first_node(nodes[:1]) == "a" and ui.first_node([]) == ""
