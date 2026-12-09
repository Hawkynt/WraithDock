# Checklist: from empty repository to WraithDock 1.0

Work top to bottom. Every phase ends in a demonstrable state, the **gate**. Do not start a phase before the previous gate passes, except where a step is marked *parallel*. Brackets cite the requirements a step fulfils. Tick a box only when its "done when" holds in CI or is recorded (manual items).

Each step is one or a few PRs through the merge train (AGENTS.md). Commits use the `+ - * # !` prefixes and cite requirement IDs in the body.

---

## Phase 0 — Repository bootstrap  *(PRD-09)*

- [x] **0.1** Set up a working branch `feat/bootstrap` and keep `main` merge-train-only from now on.
- [x] **0.2** Rewrite `AGENTS.md` and `CONTRIBUTING.md` for Python/pytest/ruff/mypy, keeping the commit and sourcing rules. [REL-01, REL-02]
  *Done when:* no remaining `dotnet`, `.sln`, `NUnit` or `ProjectName` in either file.
- [x] **0.3** Remove `Directory.Build.props`, C# fixtures, NuGet publishing, `merge-train/__pycache__/`, and template-internal actions/scripts not consumed locally. [REL-03]
- [x] **0.4** Add `pyproject.toml`, `VERSION` (`0.1.0`), `src/wraithdock/{common,node,client,relay}/__init__.py`, `tests/test_smoke.py` (imports the package), and stub entry points `wraithdock` / `wraithdock-node` that print the version. [REL-04]
- [x] **0.5** Rewrite `smoke.yml` and `ci.yml` jobs for Python: ruff, mypy, pytest fast tier, shellcheck. Keep the `wake-train` jobs. Point `nightly.yml` at a Python build. [REL-06]
- [ ] **0.6** Run smoke on the branch, open a PR and land it through the merge train. [REL-05 AC-2 precondition]
- [ ] **0.7** Apply the ruleset (`scripts/apply-ruleset.sh`). [REL-05]
- [x] **0.8** Fix the README typo "tha asks" → "that asks" (*Portable node image*), and decide PRD-00 OQ-1 (encryption default). *Decided: LUKS2 mandatory, one wizard-created stick per node.*

**Gate 0:** a trivial PR goes from push → smoke green → train → `main` with no manual merge, and the nightly runs green.

---

## Phase 1 — M0 transport spike  *(PRD-01, PRD-10)*

- [ ] **1.1** Build `tests/harness/` VM/container scaffolding: two Arch guests on an isolated network, mDNS working. [TEST-01, SPK-01]
- [ ] **1.2** Add the link-fault injector (down/up, loss, latency, IP change). [TEST-02]
- [ ] **1.3** Write the fixture apps: GUI counter/editor with state query and input log, and a TUI pattern printer. [TEST-03, SPK-04]
- [ ] **1.4** Node guest: Xpra and tmux as lingering user units with no-exit options. Confirm that SSH logout keeps them alive. [SPK-02, SPK-03]
- [ ] **1.5** Script the scenarios (link drop, client kill, client reboot, 30 min gap) and the measurements. [SPK-05, SPK-06]
- [ ] **1.6** Pin the Xpra version. Read and document the client window lifecycle on transport loss. [SPK-07]
- [ ] **1.7** *Parallel:* repeat under XWayland on GNOME or KDE. [SPK-08]
- [ ] **1.8** Write `docs/spikes/m0-transport.md` with a go/no-go for each Relay feature. Resolve PRD-01 OQ-1, PRD-06 OQ-1 (GTK3/4) and PRD-07 OQ-1. [SPK-09]
- [ ] **1.9** Run the scenarios as the first `integration` job in `ci.yml`. [SPK AC-4]

**Gate 1 (M0):** remote PID, counter value, unsaved text and tmux scrollback survive disconnect, client kill and client reboot, in CI.

---

## Phase 2 — M1 portable node: the stick wizard  *(PRD-02, PRD-03 identity part, PRD-08 Core workload)*

- [ ] **2.1** Stick configuration model (`wraithdock.stick`): typed, versioned, validated; profile load/save without secrets. Unit tests for validation and the no-secrets guarantee. [IMG-23, 24, 42, AC-7]
- [ ] **2.2** Workload manifest format and the Core + Remote GUI apps manifests; size estimation; resolution fails on unknown packages. [PROF-01..04, 13, IMG-29]
- [ ] **2.3** Device discovery and the safety layer: removable-only listing, serial re-check before wipe, refusal paths, `--dry-run` plan. [IMG-11..13, AC-5]
- [ ] **2.4** Secret handling: wizard fields, TTY prompts and fd input only; passphrase policy and diceware generator; optional recovery key. [IMG-14, 25]
- [ ] **2.5** Creation pipeline on a loop-backed `--image-file`: GPT, ESP, LUKS2 (argon2id), Btrfs subvolumes, `pacstrap`, fstab/crypttab by UUID. [IMG-01, 02, 05..07]
- [ ] **2.6** Boot: systemd-boot on the removable path, generic initramfs with `sd-encrypt` and keymap, microcode, fallback entry + pacman hook, hostname shown at the unlock prompt. [IMG-03, 04, 10, 33]
- [ ] **2.7** Identity at creation: UUID, `machine-id`, host keys, CA, signing key written only into the encrypted root; boot-device serial recorded; clone detection. [IMG-18, 21]
- [ ] **2.8** Users and root policy, hostname, locale/keymap/timezone, Wi-Fi import from NetworkManager/iwd. [IMG-15, 26..28]
- [ ] **2.9** Tuning: swap (none / zram / zram + swapfile on `@swap`), zram, `/tmp`, CPU scheduler (EEVDF / sched_ext), governor, I/O scheduler, kernel flavour; presets with descriptions; rules resolved at boot. [IMG-35..42]
- [ ] **2.10** Flash-wear settings and the internal-disk lockout. [IMG-08, 09]
- [ ] **2.11** Manifest on the stick and secret-free creation record. [IMG-16]
- [ ] **2.12** QEMU/OVMF runner: sentinel disk, LUKS unlock over serial, RAM as parameter. [TEST-04]
- [ ] **2.13** `end_to_end` tests: sentinel unchanged, persistence across reboot, UUID stable across virtual hardware, clone detected, no plaintext signature, tuning resolved at 2 and 16 GiB. [IMG AC-1..4, 6, 8, 11..13]
- [ ] **2.14** GTK wizard pages over the same model, with a `--screenshot-demo` scenario per page. [IMG-23, DESK-17]
- [ ] **2.15** Device-target creation on a real stick (`--device`), then eject. *Manual:* create sticks and boot them on ≥ 3 physical PCs; record them in the hardware matrix. [IMG-11, AC-10, TEST-07]
- [ ] **2.16** `wraithdock-node init` for existing Arch hosts, idempotent. [NODE-01, 02, AC-6]
- [ ] **2.17** *Parallel, SHOULD:* initramfs remote unlock; *MAY:* TPM2 "remember machines". [IMG-31, 32, AC-9]

**Gate 2 (M1):** a wizard-created, encrypted stick boots in QEMU and on real hardware with its own passphrase, hostname and users. Package install, clone, build and a Docker volume survive reboot, and identity persists.

---

## Phase 3 — M2 discovery and binding  *(PRD-03, PRD-04, PRD-05 registry/discovery)*

- [ ] **3.1** Shared typed records and schema versions in `wraithdock.common`. JSON codec with size bounds. [X-06]
- [ ] **3.2** Node: `generation` (boot ID + display instance). [NODE-03]
- [ ] **3.3** Node: Avahi service file writer, TXT builder with size and privacy lint, and the details toggle. [NODE-04..07, AC-1, AC-2]
- [ ] **3.4** Node: `rpc` dispatcher with `ping`, `inventory`, `sessions`; fuzz the JSON input. [NODE-08, 09, AC-3]
- [ ] **3.5** Node: console status screen and the local pairing trigger. [NODE-15, 16]
- [ ] **3.6** Node: pairing window, code/token generation, QR rendering on the VT. [TRUST-01, 02]
- [ ] **3.7** Node: `wd-enroll` sshd drop-in and PAM verifier: single use, throttled, closed by default. [TRUST-03..05, 09]
- [ ] **3.8** Node: signing helper (socket-activated, peer-cred checked) and the `enroll` forced command. [TRUST-07, 08, 11, 15]
- [ ] **3.9** Node: sshd `TrustedUserCAKeys`, principals files, KRL; `wd-renew` account and `renew`/`revoke-self`. [TRUST-12, 13, 16]
- [ ] **3.10** Client: SQLite registry with migrations, key storage, `ssh_config`/`known_hosts` rendering, consented `Include`. [CLI-01..04, AC-6, AC-7]
- [ ] **3.11** Client: Avahi browser, manual nodes, authenticated probe with ControlMaster and backoff. [CLI-05..08]
- [ ] **3.12** Client: connection state machine (pure, table-driven, fully unit-tested). [CLI-09..12]
- [ ] **3.13** Client: `bind` (code + QR image via zbar, fingerprint confirmation first), renewal scheduler, clock-skew state. [CLI-15, TRUST-06, 14]
- [ ] **3.14** Client: `unbind` with remote self-revocation and pending-revocation retry. [TRUST-17, 18]
- [ ] **3.14a** Pre-binding at stick creation: client keys, certificate signed by the new CA inside the build, registry entry with pinned host key; normal pairing still works for further clients. [TRUST-20..22, AC-8]
- [ ] **3.15** Adversarial integration suite: forbidden PTY/shell/forwarding/sftp, code reuse/expiry/throttle, spoofed host key, renewal for a foreign key, replay, revocation across reboot, leak scan. [TRUST AC-1..7, TEST-06]
- [ ] **3.16** Plain `ssh`, `sftp`, `git` and `xpra attach` work through the generated alias. [TRUST AC-6]

**Gate 3 (M2):** two nodes discovered; one bound once; an expired cert is renewed silently; the spoof and replay attempts are rejected; manual `ssh wd-<name>` works.

---

## Phase 4 — M3 desktop integration  *(PRD-03 sessions/launch, PRD-05 IPC/CLI, PRD-06)*

- [ ] **4.1** Node: `apps` (desktop entry parsing, icons) and `launch` (GUI via Xpra start, TUI via tmux, job via `systemd-run --user`), plus `stop`. [NODE-10..13, AC-4, AC-5]
- [ ] **4.2** Client: D-Bus API and the full CLI verb set with `--json` and exit codes; `doctor`. [CLI-13, 14, 16, 17]
- [ ] **4.3** Launcher generator: atomic writes, state icons, clickable offline diagnostics, managed-file-only deletion, hostile-name tests. [DESK-08..11, AC-1..3]
- [ ] **4.4** Terminal bridge: supervised `ssh -t … tmux new-session -A`, offline status line, input discarded while offline, reattach. [DESK-13, 14, 16, AC-4]
- [ ] **4.5** GTK node manager: node list, binding dialog, app catalog, sessions view, settings. A view over D-Bus only. [DESK-01..05, 07]
- [ ] **4.6** *Parallel:* tray/StatusNotifierItem; optional VTE terminal mode. [DESK-06, 15]
- [ ] **4.7** `--screenshot-demo` mechanism with a fake backend. Produce all scenarios except the disconnected window. [DESK-17, 18]
- [ ] **4.8** Client restart, IP change, node reboot scenarios. [CLI AC-2..5]
- [ ] **4.9** `wraithdock-client` user unit; package both halves in the PKGBUILD; `namcap` clean. [REL-11]

**Gate 4 (M3):** online/offline icons, meaningful click errors, tmux reattach, two nodes at once, client restart with nothing lost.

---

## Phase 5 — M4 Relay  *(PRD-07)*

- [ ] **5.1** Write failing integration tests for RLY-01..06 against stock pinned Xpra (proof that custom code is needed). [X-01]
- [ ] **5.2** Adapter module skeleton `wraithdock.relay.xpra_<major>` following the M0 design decision.
- [ ] **5.3** Keep window objects and last frames on transport loss; desaturation plus overlay. [RLY-01, 02, AC-6]
- [ ] **5.4** Input/clipboard/DnD/resize/close blocking, no queueing, modifier release on reattach. [RLY-03, 04, AC-2]
- [ ] **5.5** Synchronization barrier and reconciliation of new, closed, changed windows. [RLY-05, AC-1]
- [ ] **5.6** Window identity keyed on generation/instance; Ended state; relaunch offer. [RLY-06, 11, AC-3]
- [ ] **5.7** Per-node independent reconnect; manual detach suspends it. [RLY-07, 12]
- [ ] **5.8** Persist attachments and geometry; restore after client reboot; placeholders while unreachable. [RLY-08, AC-4]
- [ ] **5.9** Frame memory caps and eviction; opt-in protected preview cache. [RLY-09, 10, AC-5]
- [ ] **5.10** Disconnected-window and reconciliation screenshot demos. [DESK-18]
- [ ] **5.11** Upstream: open an Xpra issue/PR for generic parts; document the remaining patches with their GPL source obligations. [X-07, REL-12]

**Gate 5 (M4):** a real GUI window survives a lost link locally; remote changes made while offline reconcile; no input is replayed.

---

## Phase 6 — M5 workload catalog  *(PRD-08)*

- [ ] **6.1** Language workload manifests: Python, Node/TypeScript, Rust, C/C++, .NET (side-by-side SDK channels), Java/Kotlin, Perl. [PROF-05, 14]
- [ ] **6.2** Containers workload: Docker on `@docker`, no TCP socket, rootless option, docs on group risk. [PROF-07]
- [ ] **6.3** Media and tooling workloads: Filesystems, Image, Documents, Video, Audio, Archives. [PROF AC-8]
- [ ] **6.3a** Server and platform workloads: Web server (nginx/Apache/PHP), Databases, Virtual machines (QEMU/KVM, VirtualBox, VMware), Windows apps (Wine, Proton/umu), Go, Embedded/cross; services disabled by default, hardware prerequisites and licence acceptance. [PROF-19..22, AC-10..12]
- [ ] **6.3b** Individual packages tab: workload preselection with provenance, repo/AUR/Git search and add, removal with requirement explanations, profile storage as additions/removals. [PROF-23..25, AC-13]
- [ ] **6.4** Build-from-source components: AUR/Git builds in a clean chroot with a cache, DKMS against the chosen kernel (ZFS), visible failures. [PROF-16]
- [ ] **6.5** Desktop session workload: tileWin + tilewin-panel, KDE Plasma, GNOME, Xfce, display manager; file managers (failBrauwser, Thunar, Dolphin, Nautilus) as free choices. [PROF-17, 18, AC-9]
- [ ] **6.6** Office and Editors workloads. [PROF-06]
- [ ] **6.7** AI agents workload: first-boot installer as the development user; no credentials. Confirm redistribution terms (PRD-08 OQ-1). [PROF-08]
- [ ] **6.8** Smoke projects in `tests/workloads/` and an `end_to_end` CI job; agent version probes. [PROF AC-1, AC-2, AC-6]
- [ ] **6.9** `wraithdock update --agents/--system/--all` with warnings, no auto-reboot, journal logging, pre-update snapshot. [PROF-09..12, AC-3, AC-4]
- [ ] **6.10** `wraithdock-node workloads add/remove` on a running node. [PROF-15, AC-7]

**Gate 6 (M5):** every supported language builds and runs on a stick with all workloads, the media/filesystem tools work, container data persists, a desktop session boots locally, and all three agents install, update and report versions.

---

## Phase 7 — M6 compatibility  *(PRD-11)*

- [ ] **7.1** Client desktop runs: GNOME, KDE (Wayland + X11), Sway, an X11 WM. [CMP-01]
- [ ] **7.2** OpenGL: llvmpipe baseline, VirtualGL on NVIDIA and AMD/Intel. [CMP-02]
- [ ] **7.3** *Parallel:* Xpra Wayland backend trials. [CMP-03]
- [ ] **7.4** Desktop-session fallback for a seamless-incompatible app. [CMP-04]
- [ ] **7.5** Power/restart semantics tests (suspend, Xpra kill, node hard reset). [CMP-05]
- [ ] **7.6** Publish `docs/compatibility/README.md`; script that cross-checks it against the README matrix in CI. [CMP-06, AC-3]

**Gate 7 (M6):** the measured matrix is published and every "Works" row links to evidence.

---

## Phase 8 — Release hardening and 1.0  *(PRD-00 release definition, PRD-09)*

- [ ] **8.1** Map every README acceptance case to test IDs in `tests/README.md`; all green. [TEST-08, PRD-10 AC-2]
- [ ] **8.2** Security review of the pairing, renewal and signing paths and of the launcher/Exec handling (external reviewer if possible). Fix or document every finding.
- [ ] **8.3** License review: Xpra patches + sources, agent CLIs, firmware, manifest licenses. [REL-15]
- [ ] **8.4** Choose the signing tool and publish the public key. [REL-13]
- [ ] **8.5** Release workflow dry run producing all artifacts; verify signatures from a clean machine. [REL-12, AC-4]
- [ ] **8.6** Secret scan of the release packages and of a test-profile stick image created by the release candidate. [IMG-22, REL AC-5]
- [ ] **8.7** Full hardware matrix pass with sticks created by the release candidate. [TEST-07]
- [ ] **8.8** Generate all screenshots through `generate.yml`; insert the hero; enable `repo-readme: true` and `repo-readme-gui: true`. [REL-10]
- [ ] **8.9** Update the README: project status, real install instructions, support matrix from measurements; remove "design / pre-alpha" wording.
- [ ] **8.10** Measure the PRD-00 success metrics (reconnect p95, survival rate, false-online count) and record the results in the release notes.
- [ ] **8.11** Cut the release: `gh workflow run release.yml` (manual, only when explicitly decided). [REL-12, REL-14]
- [ ] **8.12** *Parallel:* AUR packages; announcement (r/archlinux, r/selfhosted, r/homelab, Hacker News "Show HN", Xpra mailing list/discussions). [REL-16]

**Gate 8 (1.0):** every item in the PRD-00 release definition holds.
