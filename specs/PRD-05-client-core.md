# PRD-05 — Client service, registry, connection state and CLI

**Status:** Draft · **Milestones:** M2–M3 · **Source:** README "Discovery", "OpenSSH credentials", "GUI windows and reconnection" (state machine), "Intended WraithDock workflow"

## Purpose

`wraithdock-client.service` is a systemd user service in the graphical session. It is the single source of truth for known nodes, credentials, desired attachments and connection state. The CLI and GTK UI are thin frontends over it.

## Requirements — registry

| ID | Requirement |
| --- | --- |
| CLI-01 | **MUST** persist state in SQLite at `$XDG_DATA_HOME/wraithdock/registry.db` (WAL, `user_version` migrations, forward-only, migration tests per version). |
| CLI-02 | **MUST** store per node: UUID, display name, pinned host key, addresses (mDNS, manual, DNS/VPN), cached inventory, binding (client ID, principal, cert expiry), last seen, last error, generation, desired attachments (displays, tmux sessions, window geometry hints). |
| CLI-03 | **MUST** keep keys under `$XDG_DATA_HOME/wraithdock/keys/<uuid>/` (0700/0600) and **SHOULD** load login keys into the user's ssh-agent when present. Passphrase-protected keys are supported and never bypassed. |
| CLI-04 | **MUST** render `$XDG_CONFIG_HOME/wraithdock/ssh_config` and a separate `known_hosts` (README example), escaping every value. Add the `Include` line to `~/.ssh/config` only after explicit consent, and never rewrite other entries. |

## Requirements — discovery and reachability

| ID | Requirement |
| --- | --- |
| CLI-05 | **MUST** browse `_wraithdock._tcp` through Avahi D-Bus. TXT values are untrusted hints, length-checked and never used in shell, paths or launcher Exec lines. |
| CLI-06 | **MUST** support manual nodes (`wraithdock add <host[:port]>`) and DNS/VPN addresses. No subnet scanning. |
| CLI-07 | **MUST** decide reachability by an authenticated SSH probe (`wraithdock-node rpc ping`), not by mDNS presence. Use jittered exponential backoff (1 s → 60 s cap) and reset it on NetworkManager connectivity changes and logind `PrepareForSleep(false)`. |
| CLI-08 | **MUST** use OpenSSH ControlMaster (one control socket per node) for probes and RPC, to keep connection costs low. |

## Requirements — connection state machine

States per node: `DISCOVERED → BOUND → CONNECTING → SYNCHRONIZING → ONLINE`, `OFFLINE`, `AUTH_FAILED`, `HOSTKEY_MISMATCH`, `CLOCK_SKEW`, `CLONED_IDENTITY`, `PENDING_REVOCATION`. Each display and each tmux session has its own sub-state.

| ID | Requirement |
| --- | --- |
| CLI-09 | **MUST** implement the machine as a pure, table-driven model. Every transition is unit-tested, including the illegal ones, using fake clocks. |
| CLI-10 | **MUST** track presence, SSH auth and per-display/session connections independently. A failed display never marks a node offline whose SSH works. |
| CLI-11 | **MUST** detect a generation change (NODE-03), mark the affected sessions `ENDED` and never auto-relaunch them. |
| CLI-12 | **MUST** stop reconnecting a node or display after manual `disconnect`, until `reconnect` or a user action. |

## Requirements — IPC and CLI

| ID | Requirement |
| --- | --- |
| CLI-13 | **MUST** expose a D-Bus session API `io.github.hawkynt.WraithDock1` (or a Unix socket at `$XDG_RUNTIME_DIR/wraithdock.sock` with JSON lines). It carries methods for every CLI verb and signals for state changes. |
| CLI-18 | **MUST** run whenever the user is in a graphical session, also on desktops that never reach `graphical-session.target` (tileWin): the manager, the tray and the app picker start it (`systemctl --user start --no-block wraithdock.service`) when its socket does not answer. Without it nothing probes or renews, and certificates expire. |
| CLI-14 | **MUST** provide the CLI verbs: `discover`, `add`, `bind`, `nodes`, `terminal`, `run --gui/--tui/--job`, `sessions`, `disconnect`, `reconnect`, `stop`, `unbind`, `ssh`, `update` (PRD-08), `doctor`. All support `--json`. `add` takes what the user knows, an address or a name (a bare name is also tried as `<name>.local`), and tells a node met before by its host key: that node gets the address first, a new one is registered for binding. |
| CLI-15 | **MUST** have `bind` accept a QR payload (`--qr-image <file>`, decoded locally with zbar) or a manual code, and show the fingerprint for confirmation before submitting (TRUST-06). |
| CLI-16 | **MUST** have `doctor` print the versions (ssh, xpra, tmux, avahi), the registry schema, per-node state with the last error, and certificate expiry. Never secrets. |
| CLI-17 | **MUST** use documented exit codes: 0 ok, 2 usage, 3 node offline, 4 auth, 5 host key, 6 remote error. |
| CLI-19 | **MUST** keep what the user has open through a busy moment. A registry write waits up to 30 s for another process's; a probe round that still fails is tried again on the next tick, and never ends the client service. The service's own helpers, such as its logind watcher, end with it. A remembered tmux session (CLI-02) is forgotten only when the node's answer lists its sessions and that one is missing: a listing that failed or hung (`"tmux": null`) forgets none. |
| CLI-20 | **MUST** leave no helper behind. The service runs with `KillMode=process`, so the relays and the shared SSH connections (ControlMaster) outlive a restart and the apps and terminals on them stay open. The service's own helpers (its logind watcher, the status feeds, `gio`) run in its own process session; what the user sees (relays, terminal windows, remote desktops) and the shared connections run in a session of their own. A process in the service's control group whose session's leader has ended is a helper of an earlier start, and the service ends it when it starts. Started outside `wraithdock.service` (from a terminal), the service ends nothing. |

## Acceptance criteria

- **AC-1** Two nodes are discovered, one is bound, and the other stays unbound with no SSH alias or launcher created.
- **AC-2** Kill the network for 10 min, then restore it: the node reaches `ONLINE` within p95 10 s, and terminal/GUI attachments return without user action.
- **AC-3** The client service restarts while nodes are busy: the registry reloads, attachments are re-established, and no duplicate launches occur.
- **AC-4** The node IP changes (DHCP) while the client is offline: it reconnects via mDNS/hostname and the binding is unchanged.
- **AC-5** Node reboot: sessions are marked `ENDED`, and the UI and `sessions --json` agree.
- **AC-6** `ssh_config` rendering: golden-file tests including hostile names (quotes, spaces, newlines, `%` tokens).
- **AC-7** A registry migration from every released schema version is tested against fixture databases.

## Open questions

1. D-Bus vs Unix socket. *Recommendation:* D-Bus. GTK/PyGObject already has it, and it supports activation.
2. CLI framework: stdlib `argparse` (no dependency) is proposed.
