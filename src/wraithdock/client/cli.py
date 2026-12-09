"""`wraithdock`: the client command line (specs/PRD-05-client-core.md, CLI-14)."""

from __future__ import annotations

from collections.abc import Sequence

from wraithdock.common.entry import run


def main(argv: Sequence[str] | None = None) -> int:
    return run("wraithdock", "Discover, bind and use WraithDock nodes.", argv)
