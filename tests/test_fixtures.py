from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from fixtures.counter import CounterState
from fixtures.pattern import verify

FIXTURES = Path(__file__).parent / "fixtures"


def test_pattern_printer_output_verifies() -> None:
    out = subprocess.run(
        [sys.executable, FIXTURES / "pattern.py", "--count", "5", "--interval", "0"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert verify(out) == (1, 5)


def test_verify_accepts_a_scrolled_window_and_rejects_a_gap() -> None:
    assert verify("$ \nwd-pattern 000041\nwd-pattern 000042\n") == (41, 42)
    with pytest.raises(ValueError, match="broken"):
        verify("wd-pattern 000001\nwd-pattern 000003\n")
    with pytest.raises(ValueError, match="no pattern"):
        verify("")


def test_counter_state_round_trips_atomically(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = CounterState(counter=7, text="unsaved", inputs=["key:u"])
    state.save(path)
    assert CounterState.load(path) == state
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]
