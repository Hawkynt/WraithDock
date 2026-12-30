# PRD-10 — Test infrastructure

**Status:** Draft · **Milestones:** M0 → 1.0 · **Source:** README "Testing"

## Purpose

Prove each README promise with real processes. Fakes are allowed only for clocks and inputs, never for process lifetimes.

## Tiers (pytest markers)

The markers are the house tiers that the shared `polyglot-ci.yml` filters on (CONTRIBUTING.md, "The two tiers").

| Marker | Runs in | Contents | Budget |
| --- | --- | --- | --- |
| *(none)* — fast | smoke + full | Pure units: state machine, TXT parsing, ssh_config rendering, desktop file generation, argv/Exec expansion, registry migrations, enrollment validation, wizard configuration model and validation | < 1 s each, < 2 min total |
| `os_integration` | full | Real sshd, Avahi, tmux, Xpra in an Arch container/VM network; enrollment adversarial suite; reconnect scenarios | < 30 min |
| `end_to_end` | full | Stick image built by `wraithdock-stick --image-file`, QEMU/OVMF boot with LUKS unlock over the serial console, sentinel disk, persistence, clone detection, tuning resolution; workload smoke projects | < 90 min |
| `slow` | full | Anything quick in kind but expensive in practice | — |
| `performance` | full, advisory | Reconnect latency, frame-cache memory bounds | — |
| *hardware* | manual | Physical boot/Wi-Fi/GPU/compositor matrix (not a pytest marker) | per release |

A test belongs to the fast tier unless it is marked. Opting out defers a test and never skips it (template rule).

## Requirements

| ID | Requirement |
| --- | --- |
| TEST-01 | **MUST** provide a test harness `tests/harness/` that starts N node containers/VMs and one client on an isolated network, with mDNS working between them, and tears everything down afterwards. |
| TEST-02 | **MUST** provide a link-fault injector: down/up, packet loss, latency and IP change, per node, scriptable from tests. |
| TEST-03 | **MUST** provide fixture apps: a GUI counter/editor with an input log and state query (shared with SPK-04), and a TUI that prints a known pattern. |
| TEST-04 | **MUST** provide a QEMU runner that boots a stick image created by `wraithdock-stick --image-file` from a test profile, with OVMF, a sentinel disk and a serial console, and enters the LUKS passphrase over the serial console. RAM size is a parameter, so tuning rules can be checked at several sizes (PRD-02 AC-11). |
| TEST-05 | **MUST** let the GUI tests run headless: a client under Xvfb (X11) and, for compatibility runs, a headless Wayland compositor (e.g. `weston --backend=headless` / `sway` headless). |
| TEST-06 | **MUST** ship a secret/leak scanner that checks the journal, process listings, TXT records and image contents for code/token/key patterns generated during the test. |
| TEST-07 | **MUST** keep a hardware matrix in `docs/compatibility/hardware.md`: machine, firmware, boot result, Wi-Fi, GPU, compositor, tester, date, WraithDock version. |
| TEST-08 | **MUST** map each README acceptance case to at least one test ID, tracked in `tests/README.md`. |
| TEST-09 | **MUST** leave no container or network behind, also when the test run is killed: each one carries the process id of the run that made it as a label, a watcher removes it once that process is gone, and a run first removes those of runs that no longer exist. |

## Acceptance criteria

- **AC-1** `pytest` with no markers finishes in < 2 min on a CI runner.
- **AC-2** Every README "Required acceptance cases" bullet has a passing test (or a signed-off manual record for hardware) before 1.0.
- **AC-3** The harness reproduces the M0 scenarios unattended (PRD-01 AC-4).
- **AC-4** The leak scanner catches a deliberately planted code in a log (scanner self-test).
