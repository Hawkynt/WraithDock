"""`wraithdock-node`: the node command line (specs/PRD-03-node-service.md)."""

from __future__ import annotations

from collections.abc import Sequence

from wraithdock.common.entry import run


def main(argv: Sequence[str] | None = None) -> int:
    return run("wraithdock-node", "Manage this WraithDock node.", argv)
