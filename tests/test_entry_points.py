"""Every executable answers --version and --help without touching the system."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from wraithdock import __version__
from wraithdock.client.cli import main as client_main
from wraithdock.node.cli import desktop as desktop_main
from wraithdock.node.cli import main as node_main
from wraithdock.stick.cli import main as stick_main

Main = Callable[[Sequence[str] | None], int]

ENTRY_POINTS: list[tuple[str, Main]] = [
    ("wraithdock", client_main),
    ("wraithdock-node", node_main),
    ("wraithdock-desktop", desktop_main),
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


@pytest.mark.parametrize(
    "module",
    [
        "wraithdock.client.cli",
        "wraithdock.node.cli",
        "wraithdock.stick.cli",
        "wraithdock.client.ui",
        "wraithdock.stick.wizard",
    ],
)
def test_runs_as_a_module(module: str) -> None:
    """The stick build runs `python -m wraithdock.<x>.cli`; without a __main__ guard that imports
    the module and exits 0 having done nothing, which once left a stick with no node at all."""
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, "-m", module, "--help"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0 and done.stdout.startswith("usage: "), done.stdout + done.stderr
