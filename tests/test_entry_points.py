"""Every executable answers --version and --help without touching the system."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from wraithdock import __version__
from wraithdock.client.cli import main as client_main
from wraithdock.node.cli import main as node_main
from wraithdock.stick.cli import main as stick_main

Main = Callable[[Sequence[str] | None], int]

ENTRY_POINTS: list[tuple[str, Main]] = [
    ("wraithdock", client_main),
    ("wraithdock-node", node_main),
    ("wraithdock-stick", stick_main),
]


@pytest.mark.parametrize(("prog", "main"), ENTRY_POINTS)
def test_version(prog: str, main: Main, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out.strip() == f"{prog} {__version__}"


@pytest.mark.parametrize(("prog", "main"), ENTRY_POINTS)
def test_help(prog: str, main: Main, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["--help"])
    assert exited.value.code == 0
    assert capsys.readouterr().out.startswith(f"usage: {prog}")
