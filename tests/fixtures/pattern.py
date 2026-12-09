"""TUI fixture (PRD-10 TEST-03): prints numbered lines, so lost or reordered scrollback shows.

    python pattern.py [--count N] [--interval SECONDS]

Each line is `wd-pattern NNNNNN`. `verify` takes captured terminal text and returns the first and
last number, provided the numbers it contains run without a gap.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from itertools import count

LINE = re.compile(r"wd-pattern (\d{6})")


def verify(text: str) -> tuple[int, int]:
    numbers = [int(n) for n in LINE.findall(text)]
    if not numbers:
        raise ValueError("no pattern lines")
    expected = list(range(numbers[0], numbers[0] + len(numbers)))
    if numbers != expected:
        raise ValueError(f"pattern broken: {numbers[:3]}...{numbers[-3:]}")
    return numbers[0], numbers[-1]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=0, help="lines to print; 0 = forever")
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args(argv)
    for n in count(1) if args.count == 0 else range(1, args.count + 1):
        print(f"wd-pattern {n:06d}", flush=True)
        time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
