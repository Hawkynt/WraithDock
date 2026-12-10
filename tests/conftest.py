from __future__ import annotations

import os
from collections.abc import Generator, Iterator
from pathlib import Path

import pytest

from harness.lab import Lab


@pytest.fixture(scope="session")
def lab() -> Iterator[Lab]:
    """One node and one client for every os_integration test of the run (PRD-10 TEST-01)."""
    with Lab() as running:
        yield running


@pytest.fixture(autouse=True)
def links_restored(request: pytest.FixtureRequest) -> Iterator[None]:
    """After every lab test, whatever its outcome, both guests are on the lab network again."""
    yield
    if "lab" in request.fixturenames:
        lab: Lab = request.getfixturevalue("lab")
        lab.heal()


@pytest.fixture(scope="session")
def results() -> Path:
    """Where measurements go: the CI's TEST_RESULTS_DIR, else ./test-results."""
    path = Path(os.environ.get("TEST_RESULTS_DIR", "test-results"))
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """A failed lab test carries the lab's state with it: CI keeps no container to look into."""
    report = yield
    running = getattr(item, "funcargs", {}).get("lab") or getattr(item, "funcargs", {}).get(
        "attached"
    )
    if report.failed and isinstance(running, Lab):
        try:
            report.sections.append(("lab state", running.diagnose()))
        except Exception as e:  # noqa: BLE001 - diagnostics must never mask the failure
            report.sections.append(("lab state", f"unavailable: {e}"))
    return report
