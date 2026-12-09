"""`wraithdock-stick`: create one encrypted node stick (specs/PRD-02-node-image.md, IMG-23)."""

from __future__ import annotations

from collections.abc import Sequence

from wraithdock.common.entry import run


def main(argv: Sequence[str] | None = None) -> int:
    return run("wraithdock-stick", "Configure and create one encrypted WraithDock stick.", argv)
