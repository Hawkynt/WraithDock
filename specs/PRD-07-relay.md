# PRD-07 — Relay: persistent local windows over the Xpra client

**Status:** Draft · **Milestone:** M4 · **Source:** README "GUI windows and reconnection"

## Purpose

When the transport to a node drops, the node's GUI windows stay on screen as frozen, non-interactive views with a still status box. When the link returns, they reconcile with the live remote state. Relay is the smallest possible extension or patch set on a **pinned Xpra client**. It adds no new protocol and no network relay. It depends on the M0 findings (PRD-01 SPK-07/SPK-09).

## Design constraints

- Relay is built only after a failing integration test shows that stock Xpra lacks the behavior.
- Version-specific code sits behind an adapter module, `wraithdock.relay.xpra_<major>`. Generic fixes go upstream where practical.
- Patched Xpra files keep the GPL. Relay ships patches plus corresponding source (PRD-09).

## Requirements

| ID | Requirement |
| --- | --- |
| RLY-01 | **MUST** keep each local window object and its last valid frame when the transport is lost. |
| RLY-02 | **MUST** keep the frozen frame and draw one still box in its middle: the window's title, the node it is from, when the connection was lost (with the reason when it says more than that), and that it reconnects by itself; for an Ended window, that it cannot come back. No animation and no countdown: the box is repainted only when what it says changes. Xpra's own "not answering" alert (shade and spinner) is replaced by the same box. |
| RLY-03 | **MUST** block remote mouse, keyboard, clipboard writes, drag-and-drop, remote resize and close while offline. Local move, minimize and **Hide locally** stay allowed. |
| RLY-04 | **MUST NOT** queue or replay input. On reattach, release stuck modifiers and keys where the backend allows. |
| RLY-05 | **MUST** keep the overlay until a complete current frame and window metadata have been received, then reconcile: update moved/renamed/resized windows, close the ones closed remotely, open the new ones. |
| RLY-06 | **MUST** key windows by (node UUID, generation, display instance, backend window ID). A changed generation or instance never maps an old local window onto a new remote one; such windows are marked **Ended**. |
| RLY-07 | **MUST** reconnect each node/display on its own. One node failing never affects another's windows. |
| RLY-08 | **MUST** persist desired attachments and geometry/monitor/workspace hints, and recreate the windows of still-running apps after a client reboot. While a node is unreachable after a reboot, show grey metadata-only placeholders. |
| RLY-09 | **MUST** limit frozen-frame memory per node and globally (defaults: 256 MiB per node, 1 GiB total). Past the limit, evict the oldest frames to metadata-only placeholders. |
| RLY-10 | **MUST** keep on-disk preview caching off by default. When enabled: 0600 files, size-bounded, cleared on unbind and on demand. |
| RLY-11 | **MUST** handle closing an online window with the normal close request, and offer **Stop remotely** separately. An offline stop is refused with an explanation, never queued. |
| RLY-12 | **MUST** make manual detach suspend auto-reattach for that display (CLI-12). |
| RLY-13 | **MUST** show every frame received: a region is drawn on the window after its pixels are painted, also when updates follow each other closely. No output waits for the next key press or update. |

## Acceptance criteria

- **AC-1** GUI counter + editor with unsaved text; link down for 30 min (simulated); while offline, change the counter remotely, open a window and close another; link up: local windows match the remote state, and the counter and unsaved text are intact.
- **AC-2** Keys and clicks during the outage never arrive remotely (verified by the fixture's input log).
- **AC-3** Node reboot during the outage: windows show **Ended**, the apps are not relaunched, and the relaunch action is offered.
- **AC-4** Client reboot with the node alive: windows come back, with placement preserved on X11; on Wayland it is best effort and documented.
- **AC-5** Memory cap: with 50 large windows, resident memory stays inside the configured bound, and evicted windows show placeholders.
- **AC-6** Overlay timestamp accuracy within 1 s of the last frame received.

## Open questions

1. **Decided** ([spike report](../docs/spikes/m0-transport.md)): keep the Xpra client process alive and swap its transport. *Was:* Depends on PRD-01 OQ-1: either keep the Xpra client process alive and swap its transport, or run a supervisor process that owns the GTK windows while Xpra client instances come and go. Decide at the end of M0 and record the decision here.
2. Upstream route: propose a "keep windows on disconnect" mode to Xpra, if the maintainers are open to it.
