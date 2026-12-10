# Success metrics

The PRD-00 success metrics, measured by the integration battery (CHECKLIST 8.10). This table is
the `metrics` artifact of [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171)
(2026-12-10, every part green); the release notes quote it.

| Metric | Target | Measured | Verdict |
| --- | --- | --- | --- |
| Reconnect after network return | p95 < 10 s | p95 3.4 s over 6 scenarios (max 3.4 s) | met |
| Workload survival | 100 % | 8/8 cases | met |
| False "online" after node loss | 0 | 0 of 3 cases | met |
| Secrets in logs, mDNS or images | 0 | 0 of 1 scans | met |
