"""The success-metrics report over an integration run's results (CHECKLIST 8.10)."""

from __future__ import annotations

import json
from pathlib import Path

from harness.metrics import p95, report

JUNIT = """<testsuites><testsuite>
<testcase name="test_remote_work_survives[link_drop]"/>
<testcase name="test_remote_work_survives[long_gap]"><failure/></testcase>
<testcase name="test_a_crashed_display_is_reported_lost_not_recovered"/>
<testcase name="test_codes_are_single_use_and_throttled"><skipped/></testcase>
</testsuite></testsuites>"""


def test_nearest_rank_percentile() -> None:
    assert p95([1.0]) == 1.0
    assert p95([float(i) for i in range(1, 21)]) == 19.0
    assert p95([float(i) for i in range(1, 101)]) == 95.0


def test_the_report_tallies_cases_and_spike_times(tmp_path: Path) -> None:
    (tmp_path / "lab.xml").write_text(JUNIT, encoding="utf-8")
    for name, seconds in (("link_drop", 3.2), ("long_gap", 12.5)):
        (tmp_path / f"spike-{name}.json").write_text(
            json.dumps({"seconds_to_interactive": seconds}), encoding="utf-8"
        )
    text = report([tmp_path])
    assert "p95 12.5 s over 2 scenarios" in text and "| MISSED |" in text
    assert "1/2 cases" in text
    assert '| False "online" after node loss | 0 | 0 of 1 cases | met |' in text
    assert "| Secrets in logs, mDNS or images | 0 | 0 of 0 scans | not measured |" in text
