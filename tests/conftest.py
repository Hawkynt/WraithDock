from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from harness.lab import Lab


@pytest.fixture(scope="session")
def lab() -> Iterator[Lab]:
    """One node and one client for every os_integration test of the run (PRD-10 TEST-01)."""
    with Lab() as running:
        yield running


@pytest.fixture(scope="session")
def results() -> Path:
    """Where measurements go: the CI's TEST_RESULTS_DIR, else ./test-results."""
    path = Path(os.environ.get("TEST_RESULTS_DIR", "test-results"))
    path.mkdir(parents=True, exist_ok=True)
    return path
