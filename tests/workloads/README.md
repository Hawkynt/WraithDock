# Workload smoke projects (PRD-08 AC-1)

Each directory is one small project. Its `run.sh` builds the project with the workload's own
toolchain and prints `SMOKE-OK <name>` on success. `run.sh` at this level runs the projects
named as arguments, or all of them, and exits non-zero if any fail.
`tests/test_workloads_e2e.py` copies this tree onto a stick that has every language workload and
runs it there. The `compose` project is run once more after a reboot, to check that its named
volume survived.
