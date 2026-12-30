# PRD-06 — Desktop integration: node manager, launchers, app catalog, terminal bridge

**Status:** Draft · **Milestone:** M3 · **Source:** README "Desktop integration", "Screenshots"

## Purpose

Make bound nodes feel like part of the local desktop. That means a node manager window with a tray indicator, per-node launchers that show their state, a remote application catalog, and terminals that survive reconnects.

## Requirements — node manager UI (GTK, PyGObject)

| ID | Requirement |
| --- | --- |
| DESK-01 | **MUST** list nodes with name, state badge, CPU/RAM/GPU/OS, last seen and auth/cert state. Unbound discovered nodes go in a separate section. |
| DESK-02 | **MUST** provide a binding dialog: identity summary, fingerprint, manual code input, QR import (file or camera through a local decoder), and distinct errors for expired, invalid, throttled and fingerprint mismatch. |
| DESK-03 | **MUST** provide a per-node application catalog (from NODE-10) with search and launch buttons for GUI/TUI/terminal. |
| DESK-04 | **MUST** provide a sessions view (apps, tmux, displays, jobs) with **Hide locally**, **Stop remotely** (confirmation that names what runs in it) and **Reattach**. It opens on a node that is online, asks again when it is shown, after a stop and on **Refresh**, and says why when the node does not answer or refuses a stop. |
| DESK-05 | **MUST** provide settings for discovery, retry policy, desktop integration (desktop icons yes/no, menu entries), security (cert validity display, preview cache off/on) and updates. |
| DESK-06 | **SHOULD** offer a tray/StatusNotifierItem with node states and quick terminal launch where the desktop supports it. |
| DESK-07 | **MUST** be a view over the client service only (CLI-13), with no own state besides window geometry. |

## Requirements — launchers

| ID | Requirement |
| --- | --- |
| DESK-08 | **MUST** generate one `.desktop` file per bound node: `wraithdock-node-<uuid>.desktop` in `~/.local/share/applications`, and optionally a copy in `$(xdg-user-dir DESKTOP)`. `Exec=wraithdock-ui --apps <uuid>` holds only the UUID and opens the node's app picker: its apps with their icons, filtered as you type, the terminal first; picking one starts it and says what is starting until its window appears. |
| DESK-09 | **MUST** write files atomically (temp + rename), regenerate them when state changes, and switch icons between normal, grey (offline) and warning (auth/identity). Run `update-desktop-database` / `gio set … metadata::trusted` where applicable. |
| DESK-10 | **MUST** keep offline launchers clickable. Clicking one opens a diagnostic with the last error, last seen and a Retry button, and starts no remote workload. |
| DESK-11 | **MUST** delete exactly the files it manages on unbind, identified by name prefix **and** an `X-WraithDock-Managed=true` key, and leave any other file alone. |
| DESK-12 | **SHOULD** offer per-app launchers for favourited remote apps: `wraithdock run --node-id <uuid> --app <desktop-id>`. |
| DESK-21 | **SHOULD** let the user copy and move files between this computer and a node without a terminal: **Files** on a node (manager and `wraithdock files <node>`) opens the node's home folder in the local file manager over SFTP (GVFS, the login certificate), where files are dragged, copied, pasted and moved like local ones; every bound node is listed in the sidebar of file dialogs and file managers (GTK bookmarks, label `<name> (WraithDock)`), so an app saves to or opens from a node directly. While a node is online its home is also mounted (GVFS), so a file manager that lists mounts but no network bookmarks (failBrauwser) shows it at once; disconnected, unbound or switched off, or offline for a minute, the mount goes again, so nothing hangs on a node that is away. A probe under way or a node missed for less than that leaves the mount alone: a file open on it (a playing video) stays open. The entries follow the bound nodes and go on unbind; other bookmarks stay byte-identical. A setting turns the entries and the mounts off. |

## Requirements — terminal bridge

| ID | Requirement |
| --- | --- |
| DESK-13 | **MUST** open terminals in the configured local emulator, running `wraithdock attach --node-id <uuid> --session <name>`. That bridge supervises `ssh -t … tmux new-session -A -s <name>`, with tmux letting a program's copy (OSC 52) through, and puts each copy on this computer's clipboard (`wl-copy`, else `xclip`/`xsel`), since VTE terminals ignore OSC 52; a request to read the clipboard is never answered. |
| DESK-14 | **MUST** keep the terminal window open when ssh dies. In every terminal emulator the last picture turns grey (its palette with OSC 4/10/11, RGB colours with DECCARA where the terminal has it) under one still box in its middle: the session and node, when the connection was lost and why, that it reconnects by itself (as RLY-02). An attempt gives up after 10 s without an answer. Attempts to reconnect write nothing and the box is drawn again only when what it says changes. Input is discarded while offline, attempts included (never queued); Ctrl+C closes the window. It reattaches to the same tmux session, with its colours back. Trouble on this computer while it waits, such as a busy registry, is one more failed attempt: it never closes the window (CLI-18). |
| DESK-15 | **SHOULD** offer an embedded VTE terminal mode that desaturates the surface while offline, for emulators that cannot do this. |
| DESK-16 | **MUST** let tmux keep scrollback on the node. After reattach the user sees the current pane content. |

## Requirements — screenshot demos

| ID | Requirement |
| --- | --- |
| DESK-17 | **MUST** support `--screenshot-demo=<scenario>:<output.png>`, which opens the real UI with a fake client-service backend in a deterministic state and writes the image (no network, no secrets). |
| DESK-18 | **MUST** cover these scenarios: node manager (hero), binding, node console (synthetic QR), app catalog, disconnected window (needs Relay, PRD-07), reconciliation/recovery, settings. |
| DESK-19 | **MUST** let the manager do without a terminal: **Add node…** (a name or an address, then binding when the node is new), **Unbind** per node, **Create a stick…** (the stick wizard), and with no node yet a welcome that names the three steps from stick to node. |
| DESK-20 | **SHOULD** show the node status widget (PRD-03 NODE-17, NODE-18) on a client with a tileWin desktop: this computer sampled like a node, and every bound node, its status streamed over its SSH connection only while a widget shows it and otherwise its state from the registry (locked, offline, refused). The widget takes the options `source` (`local` or a node) and `mode full|compact`; the compact one lists several with each resource's value and last two minutes. A card's machine is its `source`, or the one picked in its right-click menu (tileWin widget API 2), which is kept for that card; a click opens the process view of the machine clicked (`tanksmanager`, for a node `tanksmanager --remote wd-<node>`: its processes, their usage, CPU features and memory, ending and prioritising them there), and neither a click nor the wheel switches machines. The client installs the widget and places a compact card once, only on a desktop without cards of the user's own (one it adds among theirs takes the cells an unplaced card of theirs had); the user may remove it. The card is laid out for the size it is given: the graphs, with their grid and time scales, widen and grow taller with it. Full cards show the CPU model, clock and temperature, installed memory, swap and zram, physical disk capacity, link speed, and GPU vendor, model and VRAM beside their resource names and values. The GPU row selects the discrete adapter with the most reported VRAM, falling back to integrated graphics when there is no discrete adapter. An unavailable utilization counter is shown as a dash. The remaining small lines may drop out as the card shrinks. |

## Acceptance criteria

- **AC-1** Bind → launcher appears; node offline → icon turns grey within one backoff cycle; click → diagnostic; node online → normal icon.
- **AC-2** A hostile mDNS name (`"; rm -rf ~; "`, newline, `%f`) shows up as literal text and never reaches `Exec`.
- **AC-3** Unbind removes only the managed files. Unrelated `.desktop` files in the same folder are byte-identical before and after.
- **AC-4** The terminal bridge survives a 5-minute link loss. Keys typed during the outage are not delivered, and the tmux session shows the same scrollback.
- **AC-5** Two nodes' terminals and catalogs are in use at the same time.
- **AC-6** The screenshot demos run headless (Xvfb or a headless Wayland compositor) in CI and produce stable images.
- **AC-7** **Files** on an online node opens its home folder here; a file copied there arrives unchanged, one moved back is gone from the node; unbind removes the node's sidebar entry and nothing else.

## Open questions

1. **Decided** ([spike report](../docs/spikes/m0-transport.md)): GTK3 for 1.0, since Relay lives inside the GTK3 Xpra client. *Was:* GTK3 vs GTK4. Xpra's client is GTK3. A shared toolkit eases embedding and theming. *Recommendation:* GTK3 for 1.0 unless Relay runs as a separate process anyway (decided after the M0 spike).
2. Desktop icons on GNOME need an extension. Document menu-only mode as the GNOME default.
