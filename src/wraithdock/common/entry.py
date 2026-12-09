"""The command-line frame every WraithDock executable shares."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from wraithdock import __version__


def run(prog: str, description: str, argv: Sequence[str] | None) -> int:
    """Parse the options every executable has; the verbs arrive with their PRDs."""
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--version", action="version", version=f"{prog} {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 0
