# PRD-03 — Node service

**Status:** Draft · **Milestones:** M1–M2 · **Source:** README "Discovery", "Node ownership", "Architecture"

## Purpose

The node side of WraithDock: a small system service plus SSH forced-command entry points. It owns node identity, publishes discovery hints, answers authenticated inventory and session queries, and supervises the persistent session infrastructure. It opens no network listener of its own.

## Components

| Unit | Kind | Role |
| --- | --- | --- |
| `wraithdock-node.service` | system service | Identity check, DNS-SD record upkeep, pairing window lifecycle, console status |
| `wraithdock-node` CLI | binary | `init`, `status`, `pair`, `bindings`, `revoke`, `reinit-identity`, `tune` (PRD-02 IMG-35…42), `workloads` (PRD-08 PROF-15), `machines` (IMG-31); also SSH forced-command dispatcher |
| `wraithdock-display@.service` | user service | One persistent Xpra seamless display per index |
| `wraithdock-tmux.service` | user service | tmux server for the development user |
| `wraithdock-job@.service` / transient units | user | Background jobs (`systemd-run --user`) |

## Requirements — identity and state

| ID | Requirement |
| --- | --- |
| NODE-01 | **MUST** store state in `/var/lib/wraithdock` (root 0700): `node.json` (UUID, created, schema), `ca/` (user CA private key 0600), `bindings/`, `krl`, `boot-device`. |
| NODE-02 | **MUST** implement `wraithdock-node init` for existing hosts. It is idempotent, creates the identity (IMG-18 subset, keeping the existing host keys), enables the units and enables lingering for the development user. |
| NODE-03 | **MUST** expose `generation` = Linux boot ID (`/proc/sys/kernel/random/boot_id`) + per-display instance ID, so clients can detect node reboots and restarted displays. |

## Requirements — discovery advertisement

| ID | Requirement |
| --- | --- |
| NODE-04 | **MUST** publish `_wraithdock._tcp` via an Avahi static service file, with the port set to sshd's port, over IPv4 and IPv6. On a stick Avahi is the only responder: systemd-resolved's LLMNR is off, so beyond localhost only sshd accepts connections unless the user opens a service. |
| NODE-05 | **MUST** publish TXT keys: `v` (schema), `id` (UUID), `name`, `os`, `arch`, `cpu`, `cores`, `mem`, `gpu` (coarse class), `disk` (coarse), `enroll` (0/1). Each string ≤ 255 bytes, total ≤ 1 KiB, with no usernames, serials or MACs. |
| NODE-06 | **MUST** allow disabling detail keys (`discovery.details = false` leaves only `v`, `id`, `enroll`) and disabling advertisement entirely. |
| NODE-07 | **MUST** rewrite the service file atomically and only when it changes. Avahi reloads it itself. |

## Requirements — authenticated queries (SSH exec)

All queries arrive over SSH as `wraithdock-node rpc <verb>` with bounded JSON on stdin/stdout (≤ 64 KiB, schema-versioned, unknown fields ignored, errors as `{"error": {"code", "message"}}`).

| ID | Requirement |
| --- | --- |
| NODE-08 | **MUST** provide `inventory`: `/etc/os-release`, `lscpu -J`, `/proc/meminfo`, `lsblk -J`, `lspci -mm`, GPU driver/renderer probe, generation, WraithDock version. |
| NODE-09 | **MUST** provide `sessions`: tmux sessions (name, created, attached, last activity, running command), Xpra displays (index, instance ID, state), the apps on each live display (session ID, process, command, window titles; also an app without a window), jobs (unit, state, exit code, start/stop times). |
| NODE-10 | **MUST** provide `apps`: parsed `.desktop` entries from the XDG data dirs (Name, Icon as PNG ≤ 64 px base64, Categories, id). Never the raw Exec line. |
| NODE-11 | **MUST** provide `launch {kind: gui|tui|job, app-id | argv}`: GUI through Xpra's start mechanism (`xpra control :N start …` or equivalent), TUI as a new tmux window, job as a `systemd-run --user` transient unit. Argv only. Desktop `Exec` field codes are expanded with the spec rules. |
| NODE-12 | **MUST** provide `stop {session-id}`, which terminates exactly that workload. An app is asked to end (SIGTERM) and, when it still runs after 5 s, ended with everything it started (SIGKILL): an app that hangs does not react to the request. Its session ID carries the process start time, so a pid used again never ends another program. |
| NODE-13 | **MUST** ensure the display and tmux units exist and start on demand, and that they are never restarted automatically after a user-initiated exit. |
| NODE-14 | **SHOULD** offer opt-in autostart of designated apps after node reboot, recorded as a policy separate from session state. |
| NODE-19 | **MUST** keep apps on a remote display away from the node's own desktop session: they get the display's own session bus and none of the desktop's socket variables, so a file dialog (the XDG desktop portal) opens on the remote display and not on the node's screen, where it blocks the app. |
| NODE-20 | **MUST** answer every request even when a tool hangs in the kernel: a tool that takes more than 10 s (15 s for `xpra list`, which asks the sockets of dead displays twice) is left behind and its part of the answer stays empty. A request that waits for good keeps its SSH session, and sshd refuses new ones after ten. |
| NODE-21 | **SHOULD** show what the managers started on the node's own screen as well: in the node's graphical session `wraithdock-mirror` (XDG autostart, a program name of its own) joins the shared display (Xpra sharing) and opens a local terminal attached to each tmux session as it appears. Every viewer, each bound manager and the node itself, sees and controls the same windows and panes. The node's own screen has the say over its hardware: closing a local terminal window ends that tmux session for every viewer, and closing an app's window closes the app. Detaching (tmux prefix d) or disconnecting the local display client only leaves the view, which then stays closed until that session or the display starts anew. A tmux listing that failed or ran out of time opens nothing: only a session the node lists that has had no local terminal since it started gets one. |
| NODE-22 | **MUST** leave nothing behind on the node when the SSH session of a request ends. The client runs each of its own commands on the node with `exec` in front, so the command replaces the login shell sshd starts it under and no shell is left waiting for it once the session is gone. A command the user types (`wraithdock ssh <node> …`) runs as typed. |

## Requirements — console

| ID | Requirement |
| --- | --- |
| NODE-15 | **MUST** show a status screen on the local console/tty1 (`issue`-style or a small TUI): name, IPs, SSH host key fingerprint (SHA256), bindings count, enrollment state and identity warnings. |
| NODE-16 | **MUST** start the pairing window only by local action (console key or `sudo wraithdock-node pair`). The window shows the code and QR (PRD-04). |
| NODE-17 | **SHOULD** show the node's state on its own screen in a tileWin session, in a status widget on the desktop (a tileWin code widget, drawn from a status file in the runtime directory) over the user's own wallpaper (which it leaves alone): online, or plainly that the node has no network and what to do (cable, the taskbar's Wi-Fi flyout, the Wi-Fi networks the stick knows); how a client finds the node (`<hostname>.local` and its addresses); fastfetch's summary. It follows network changes within seconds. |
| NODE-18 | **SHOULD** add CPU, memory and disk-space widgets to the tileWin taskbar, and a load and a video-memory widget for every GPU that reports them (sysfs, `nvidia-smi`). The status widget shows those resources and the GPU selected by DESK-20, including Intel GPU load (RC6 residency) when selected. Each measured resource has the current value and a graph of the last two minutes by the second, the last hour by the minute and the last day by the quarter hour (average and peak), the hour and the day kept across restarts. The graphs include the CPU's kernel share and a bar per core, and page cache stacked over used memory. Report CPU model, package temperature and clock, memory capacity, zram and swap, disk capacity and I/O, network in and out and the default route's link speed, and GPU vendor, model, VRAM and temperature where available. Both are worked out at every login for the PC the stick runs on; the user's own taskbar layout stays. A tool that hangs, even one that cannot be killed, leaves its own part out; the rest of the status goes on. |

## Acceptance criteria

- **AC-1** `avahi-browse -rpt _wraithdock._tcp` on a second VM shows the record. The TXT size is ≤ 1 KiB and passes the privacy lint (no MAC/serial/user).
- **AC-2** With `details = false`, only `v`, `id` and `enroll` are published.
- **AC-3** The `rpc` verbs reject oversized input, unknown verbs and argv containing shell metacharacters as one argument (passed literally, never evaluated). Fuzz test for the JSON parser.
- **AC-4** Launch a GUI app, a TUI and a job, kill the SSH connection: all three keep running, and `sessions` reports them.
- **AC-5** After a node reboot, `generation` changes and old sessions are absent. No phantom entries.
- **AC-6** `init` on an existing Arch VM preserves the existing host keys and is idempotent (run twice, same state).

## Open questions

1. Is the console status a getty `issue` file (simplest) or a dedicated TUI on tty1? The pairing QR needs a framebuffer-capable renderer; `qrencode -t ansiutf8` works on a Linux VT.
2. Multiple development users per node: out of scope for 1.0 (one account), but keep `user` in the binding schema.
