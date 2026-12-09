# M0 transport spike: stock OpenSSH + tmux + Xpra

PRD-01 asked whether remote work survives losing the client with nothing but upstream software, and
exactly where stock Xpra falls short of the frozen windows in PRD-07. This is the answer.

## Setup

The container lab (`tests/harness/`, PRD-10 TEST-01) runs an Arch node and an Arch client on an
internal Docker network. The node runs Xpra `:100` with the counter fixture and a tmux session with
the pattern fixture, both as lingering systemd user units started with
`--exit-with-client=no --exit-with-children=no`. The client starts Xvfb and a stock
`xpra attach --ssh=ssh ssh://dev@wd-node.local/100`, finds the node over mDNS, and sends input via
XTEST on its own display. `tests/test_transport_spike.py` runs the scenarios; `integration.yml`
runs them on GitHub runners.

### Pinned versions (SPK-07)

| Component | Version | Pin |
| --- | --- | --- |
| Xpra | 6.4.4 (`v6.4.4`, commit `0354841fac407036d7dbb1b29b4dc46f4e643ff3`) | Arch Linux Archive snapshot `2026/12/01` |
| Everything else in the guests (OpenSSH, tmux, systemd, Xorg + dummy driver, Avahi) | as in that snapshot | `ARCHIVE_DATE` in `tests/harness/Containerfile` |

Moving the pin means changing `ARCHIVE_DATE`, re-running `integration.yml` and updating this table.

## Results (SPK-05, SPK-06)

| Scenario | Node processes | Counter | Unsaved text | Scrollback | Client windows during outage | Back to interactive |
| --- | --- | --- | --- | --- | --- | --- |
| Link drop (20 s) | unchanged | kept ticking (17 → 49) | kept | unbroken | 0 | 6.9 s |
| Client kill | unchanged | kept ticking (50 → 64) | kept | unbroken | 0 | 7.6 s |
| Client reboot | unchanged | kept ticking (65 → 81) | kept | unbroken | 0 | 7.7 s |
| Long gap (30 min) | asserted the same way; measured by the daily `integration.yml` run | | | | | |

A build job started over SSH finished during every outage, and its output was there afterwards
(AC-2). **Gate 1 holds:** remote PID, counter, unsaved text and tmux scrollback survive
disconnect, client kill and client reboot, in CI.

"Back to interactive" runs from the moment the fault ends until a click on the client display
shows up in the fixture's input log. Most of it is SSH setup and Xpra's handshake, not WraithDock.

## The stock client on transport loss (SPK-07, AC-3)

Read from the 6.4.4 sources and confirmed by the lab:

1. **Before the timeout, the client freezes and keeps its windows.** `PingClient` (`xpra/client/subsystem/ping.py`)
   clears `_server_ok` when a ping goes unanswered. `UIXpraClient.server_connection_state_change`
   (`xpra/client/gui/ui_client_base.py`) then calls `window.set_alert_state(True)` on every window
   and redraws them every 100 ms. The cairo backing (`xpra/client/gtk3/cairo_backing_base.py`)
   paints the `XPRA_ALERT_MODE` spinner over **the last frame**, which stays in the window object.
2. **At the timeout, the client quits.** No echo for `XPRA_PING_TIMEOUT` (60 s) in
   `check_echo_timeout`, or a closed socket in `_process_connection_lost` (`xpra/client/base/client.py`),
   ends in `warn_and_quit(ExitCode.CONNECTION_LOST)`. `WindowClient.cleanup`
   (`xpra/client/subsystem/window.py`) calls `destroy_all_windows()`, so every window object and
   its frame is gone. The lab saw exactly this: zero windows in every outage longer than the SSH
   keepalive window.
3. **"Reconnect" is a new process.** `CONNECTION_LOST` is in `RETRY_EXIT_CODES`
   (`xpra/exit_codes.py`), so `run_client` (`xpra/scripts/main.py`) calls `exec_reconnect`, which
   `os.execv`s a fresh `xpra attach`. New process, new GTK windows, new window IDs locally.
4. Input during the alert state is still sent to the protocol layer and dropped with the dead
   connection. Nothing queues it, but nothing blocks it either, and stuck modifiers are not
   released on reattach.

**PRD-01 OQ-1 / PRD-07 OQ-1, decided:** stock Xpra does *not* keep window models across a
reconnect within one process. Relay therefore keeps **one long-lived client process** and swaps
its transport:

- on connection loss, suppress the quit and `destroy_all_windows()`, and stay in the alert state;
- reconnect a new protocol object into the same `UIXpraClient`;
- reconcile window IDs against the server's fresh `new-window` packets (PRD-07 RLY-05/06).

The extension points are `warn_and_quit`/`_process_connection_lost` (keep the process),
`WindowClient.cleanup` (keep the windows), `set_alert_state` plus the backing's alert painting
(frozen-frame overlay), and the keyboard/pointer send paths (input blocking).

**PRD-06 OQ-1, decided:** GTK3 for 1.0. Relay lives inside the Xpra client process, which is GTK3,
so the node manager uses the same toolkit.

## Go / no-go per Relay feature

| Requirement | Stock 6.4.4 | Decision |
| --- | --- | --- |
| RLY-01 keep windows and last frame | until the ping timeout only | **Go:** suppress quit/cleanup, keep the process |
| RLY-02 desaturated frame + overlay | spinner overlay exists | **Go:** replace the alert painting with our overlay |
| RLY-03 block remote input while offline | not blocked | **Go:** gate the send paths on `_server_ok` |
| RLY-04 no queueing, release modifiers | no queue; no release | **Go:** release modifiers on reattach only |
| RLY-05 barrier + reconciliation | none (new process) | **Go:** reconcile on the fresh window list |
| RLY-06 identity keyed on generation | none | **Go:** needs node `generation` (PRD-03) |
| RLY-07 per-node reconnect | one process per server already | **Go:** one Relay client per node/display |
| RLY-08 persist attachments, recreate after reboot | none | **Go:** client registry, not Xpra |
| RLY-09 frame memory caps | n/a | **Go** |
| RLY-10 disk preview cache off | n/a | **Go** (off is the default; nothing to write) |
| RLY-11 close vs. stop remotely | close request exists | **Go:** refuse offline closes |
| RLY-12 manual detach suspends reattach | n/a | **Go:** supervisor flag |

## Not covered here

- **XWayland (SPK-08, SHOULD).** A headless compositor in a container cannot take XTEST input, so
  the interactive check cannot run there. The XWayland pass moves into the client-desktop matrix
  (checklist 7.1), which has real GNOME and KDE Wayland sessions.
- **Encoding defaults on weak Wi-Fi (PRD-01 OQ-2)** need real radios. The lab's `netem` can add loss
  and latency, so the measurement belongs with the performance tier (checklist 8.10).
