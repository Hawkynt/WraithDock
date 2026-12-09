# PRD-00 — Product

**Status:** Draft · **Milestones:** all · **Source:** README "Vision", "Features", "Limitations"

## Problem

A developer's workspace is tied to whichever machine they sit at. Spare or borrowed hardware has computing power but lacks their environment. Existing remote tools either assume a permanently connected network (dropped windows and terminals on disconnect), need a cloud broker or account, or force a full remote desktop instead of individual windows.

## Product

WraithDock turns an encrypted USB stick (or an existing Arch host) into a **node** that carries its own OS, toolchains, repositories and credentials. One stick is one node: the `wraithdock-stick` wizard creates each stick individually, with its own disk-encryption passphrase, users, hostname, workloads and tuning, so it can be plugged into any PC and powered on. A **client** on the user's Arch desktop discovers nodes, binds each one once using a code shown on the node's own screen, and shows the node's terminals and GUI windows as local windows. Remote workloads outlive the connection. While a node is unreachable, its windows stay visible as frozen, clearly stale views, and they reconnect when the network returns.

WraithDock is integration glue over OpenSSH, Avahi, systemd, tmux and Xpra. It adds no new network protocol, cryptography, cloud service or account.

## Personas

| Persona | Need |
| --- | --- |
| **Roaming developer** | Laptop as thin front end; heavy builds and containers on a desk tower; work survives Wi-Fi changes and suspend. |
| **Homelab owner** | Repurposes old PCs as build/AI-agent nodes without reinstalling them; all trust stays local. |
| **Hardware hopper** | Carries one USB SSD; boots it on whatever PC is available; same identity, files and tools everywhere. |
| **Security-conscious user** | A lost stick exposes no data (mandatory LUKS2, one passphrase per stick); no default passwords; every credential is revocable. |
| **Worker fleet owner** | Creates several specialised sticks (a Rust build worker, a .NET worker, an AI-agent box) from saved profiles, each tuned for its job. |

## Goals for 1.0

1. A new node stick, configured in the wizard and created, in under 30 minutes, without editing config files by hand. An existing Arch host becomes a node with one package and one command.
2. Bind a node in under 2 minutes using only the node's screen and the client UI, or with no extra steps when the creating client pre-bound it.
3. Shell, TUI and X11 GUI apps from several nodes run side by side on one desktop.
4. Client network loss, suspend or reboot never kills a remote workload. Reconnection needs no user action when credentials are available.
5. Stale state is always visible. Nothing implies a live window or process that is not live.
6. Every node remains usable with plain `ssh wd-<name>` and standard tools.

## Non-goals (1.0)

- NAT traversal, relay servers, Internet discovery, accounts, cloud control plane.
- Process checkpoint/restore across node reboot or power loss.
- Hostile multi-tenant isolation on a node.
- Native Wayland server backend, Vulkan, DRM/KMS and arbitrary GPU workloads (measured and reported in PRD-11, not promised).
- Non-Arch clients or nodes, ARM64, legacy BIOS, Secure Boot. These are post-1.0.
- Windows-only APIs (WinForms, WPF, Office COM).

## Release definition — WraithDock 1.0

1.0 ships when all of the following hold:

- Milestones M0–M5 are complete and every MUST requirement in PRD-01…PRD-10 has passing acceptance tests.
- PRD-11 has published a *measured* compatibility matrix. Experimental rows may fail, but they must be labeled honestly.
- Signed `wraithdock-node`, `wraithdock-client` and `wraithdock-stick` Arch packages and SHA-256 sums are attached to a GitHub release. No node image is published: every stick is created locally with its own secrets and identity.
- The README's acceptance cases (README "Testing") pass on the release artifacts, including a QEMU boot of a stick image created by the released `wraithdock-stick`, and the physical hardware matrix.
- The README has real, generated screenshots, and `repo-readme-gui: true` passes.

## Success metrics

| Metric | Target |
| --- | --- |
| Reconnect after network return (credentials valid) | p95 < 10 s to interactive |
| Workload survival across client disconnect/suspend/reboot | 100 % in acceptance suite |
| False "online" state after node loss | 0 in acceptance suite |
| Secrets in logs, mDNS or images | 0 (automated scan) |
| First-boot to bindable node (USB 3 SSD) | < 5 min |

## Cross-cutting requirements

| ID | Requirement |
| --- | --- |
| X-01 | **MUST** reuse OpenSSH, Avahi, systemd, tmux and Xpra. Custom code needs a failing test that proves the upstream limitation. |
| X-02 | **MUST NOT** implement cryptography or a new wire protocol. |
| X-03 | **MUST NOT** require any always-on service other than the node service and the client user service. |
| X-04 | **MUST NOT** log or publish pairing codes, tokens, private keys or window contents. |
| X-05 | **MUST** build every subprocess call from an argv array. Untrusted strings never reach a shell. |
| X-06 | **MUST** version every persisted or exchanged schema (registry, TXT record, SSH-exec JSON). |
| X-07 | **SHOULD** keep original code under LGPL-3.0-or-later. Patched Xpra code keeps the GPL and its source obligations. |

## Open questions

1. ~~Encryption default.~~ *Decided:* LUKS2 is mandatory on every stick; there is no unencrypted mode (PRD-02 IMG-07).
2. ~~Public generic image.~~ *Decided:* none. Each stick is created by the `wraithdock-stick` wizard with its own passphrase, users, hostname, workloads and tuning (PRD-02).
3. Project name and trademark search before 1.0 publicity.
