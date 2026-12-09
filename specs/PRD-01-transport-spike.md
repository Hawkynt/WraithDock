# PRD-01 — Transport spike (M0)

**Status:** Draft · **Milestone:** M0 · **Source:** README "Quick start", "Roadmap M0", "Restart and power-loss semantics"

## Purpose

Prove, with stock upstream software and no WraithDock code, that remote workloads survive transport loss. Then measure exactly where stock Xpra falls short of the frozen-window behavior (PRD-07). The spike's findings decide whether Relay is needed at all and pin the Xpra version for it.

## Scope

Two disposable Arch VMs (node, client) on an isolated virtual network. OpenSSH, tmux, Xpra (seamless), xterm, plus a small GUI test app.

## Requirements

| ID | Requirement |
| --- | --- |
| SPK-01 | **MUST** provide a reproducible VM setup script (QEMU or libvirt) that builds both VMs from scratch, with no manual steps. |
| SPK-02 | **MUST** run Xpra as a systemd **user** service with lingering enabled, `--exit-with-client=no --exit-with-children=no`, independent of any SSH login. |
| SPK-03 | **MUST** run tmux sessions under the same user manager so SSH logout does not kill them (check logind `KillUserProcesses`). |
| SPK-04 | **MUST** ship a GUI test fixture: a counter window plus an editable text field, exposing its state for assertions (e.g. state file or D-Bus). |
| SPK-05 | **MUST** script the scenarios: link drop (`ip link set down` / nftables drop), client process kill, client VM reboot, long gap (≥ 30 min, fake-clock-free). |
| SPK-06 | **MUST** record per scenario: remote PIDs before/after, fixture state, tmux scrollback, what the local Xpra client showed during the outage, time to interactive. |
| SPK-07 | **MUST** pin an Xpra release (version + commit) and document its client window lifecycle on transport loss: which local window objects survive, which are destroyed, and which hooks exist. |
| SPK-08 | **SHOULD** repeat SPK-05 under XWayland on a Wayland client session (GNOME or KDE). |
| SPK-09 | **MUST** produce `docs/spikes/m0-transport.md` with findings, the pinned versions, and a go/no-go recommendation for each Relay feature in PRD-07. |

## Acceptance criteria

- **AC-1** After disconnect, client kill and client reboot, the remote counter PID and value, the unsaved text and the tmux scrollback are unchanged on reattach.
- **AC-2** A running `sleep`-based build job started over SSH finishes while the client is disconnected, and its result is readable after reattach.
- **AC-3** The report names the specific Xpra client classes/functions to extend (or proves stock behavior is enough) for frozen frames, input blocking and window identity.
- **AC-4** The scripts run in CI as the first integration job (PRD-10, tier `integration`).

## Out of scope

Discovery, pairing, image building, any WraithDock UI.

## Open questions

1. **Decided** ([spike report](../docs/spikes/m0-transport.md)): no. The 6.4.4 client quits on connection loss, destroys all windows, and `--reconnect` re-execs a new process; Relay keeps one client process and swaps its transport. *Was:* Xpra 6.x client: does `xpra attach` keep window models across a reconnect in one process, or must Relay keep the client process alive and swap the transport? (This answer decides the PRD-07 design.)
2. *Moved to checklist 8.10 (needs real radios; netem in the lab for a first cut).* Which Xpra encoding/compression defaults to use on low-bandwidth Wi-Fi? Measure; do not guess.
