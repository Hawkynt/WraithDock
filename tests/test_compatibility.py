"""The README support matrix and docs/compatibility agree (PRD-11 CMP-06, AC-1..3)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATUSES = {"Works", "Partial", "Experimental", "Broken", "Untested"}
DESKTOPS = {"GNOME (Wayland)", "KDE Plasma (Wayland)", "KDE Plasma (X11)", "Sway", "Xfce (X11)"}


def table(text: str, header: str) -> list[list[str]]:
    """The rows of the Markdown table whose header row starts with `| header |`."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"| {header} |"))
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def readme() -> dict[str, str]:
    rows = table((ROOT / "README.md").read_text(), "Workload / environment")
    return {r[0]: r[1] for r in rows}


def compat() -> str:
    return (ROOT / "docs/compatibility/README.md").read_text()


def test_every_readme_row_has_a_compatibility_row() -> None:
    rows = {r[0]: r for r in table(compat(), "Workload / environment")}
    assert set(rows) == set(readme())
    assert {r[1] for r in rows.values()} <= STATUSES


def test_experimental_or_broken_rows_are_labelled_in_the_readme() -> None:
    target = readme()
    for name, status, *_ in table(compat(), "Workload / environment"):
        if status in ("Experimental", "Broken"):
            assert status in target[name], name
        if "Experimental" in target[name] or "Broken" in target[name]:
            assert status in ("Experimental", "Broken"), name


def test_works_is_backed_by_evidence() -> None:
    text = compat()
    for header in ("Workload / environment", "Desktop", "Configuration"):
        for row in table(text, header):
            if row[1] == "Works":
                assert re.search(r"\]\(https?://", row[4]) and row[3], row[0]


def test_every_cmp_01_desktop_is_covered() -> None:
    assert {r[0] for r in table(compat(), "Desktop")} >= DESKTOPS
