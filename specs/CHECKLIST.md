# Checklist: from empty repository to WraithDock 1.0

Work top to bottom. Every phase ends in a demonstrable state, the **gate**. Do not start a phase before the previous gate passes, except where a step is marked *parallel*. Brackets cite the requirements a step fulfils. Tick a box only when its "done when" holds in CI or is recorded (manual items).

Each step has a GitHub issue (linked after its number) and is one or a few PRs through the merge train: branch `<issue>-<slug>`, `Closes #<issue>` in the PR description (AGENTS.md, "Issues, branches and pull requests"). Commits use the `+ - * # !` prefixes and cite requirement IDs in the body.

---

## Phase 0 — Repository bootstrap  *(PRD-09)*

- [x] **0.1** [#3](https://github.com/Hawkynt/WraithDock/issues/3) Set up a working branch `feat/bootstrap` and keep `main` merge-train-only from now on.
- [x] **0.2** [#4](https://github.com/Hawkynt/WraithDock/issues/4) Rewrite `AGENTS.md` and `CONTRIBUTING.md` for Python/pytest/ruff/mypy, keeping the commit and sourcing rules. [REL-01, REL-02]
  *Done when:* no remaining `dotnet`, `.sln`, `NUnit` or `ProjectName` in either file.
- [x] **0.3** [#5](https://github.com/Hawkynt/WraithDock/issues/5) Remove `Directory.Build.props`, C# fixtures, NuGet publishing, `merge-train/__pycache__/`, and template-internal actions/scripts not consumed locally. [REL-03]
- [x] **0.4** [#6](https://github.com/Hawkynt/WraithDock/issues/6) Add `pyproject.toml`, `VERSION` (`0.1.0`), `src/wraithdock/{common,node,client,relay}/__init__.py`, `tests/test_smoke.py` (imports the package), and stub entry points `wraithdock` / `wraithdock-node` that print the version. [REL-04]
- [x] **0.5** [#7](https://github.com/Hawkynt/WraithDock/issues/7) Rewrite `smoke.yml` and `ci.yml` jobs for Python: ruff, mypy, pytest fast tier, shellcheck. Keep the `wake-train` jobs. Point `nightly.yml` at a Python build. [REL-06]
- [x] **0.6** [#8](https://github.com/Hawkynt/WraithDock/issues/8) Run smoke on the branch, open a PR and land it through the merge train. [REL-05 AC-2 precondition]
- [x] **0.7** [#9](https://github.com/Hawkynt/WraithDock/issues/9) Apply the ruleset (`scripts/apply-ruleset.sh`). [REL-05]
- [x] **0.8** [#10](https://github.com/Hawkynt/WraithDock/issues/10) Fix the README typo "tha asks" → "that asks" (*Portable node image*), and decide PRD-00 OQ-1 (encryption default). *Decided: LUKS2 mandatory, one wizard-created stick per node.*

**Gate 0:** a trivial PR goes from push → smoke green → train → `main` with no manual merge, and the nightly runs green.

---

## Phase 1 — M0 transport spike  *(PRD-01, PRD-10)*

- [x] **1.1** [#11](https://github.com/Hawkynt/WraithDock/issues/11) Build `tests/harness/` VM/container scaffolding: two Arch guests on an isolated network, mDNS working. [TEST-01, SPK-01]
- [x] **1.2** [#12](https://github.com/Hawkynt/WraithDock/issues/12) Add the link-fault injector (down/up, loss, latency, IP change). [TEST-02]
- [x] **1.3** [#13](https://github.com/Hawkynt/WraithDock/issues/13) Write the fixture apps: GUI counter/editor with state query and input log, and a TUI pattern printer. [TEST-03, SPK-04]
- [x] **1.4** [#14](https://github.com/Hawkynt/WraithDock/issues/14) Node guest: Xpra and tmux as lingering user units with no-exit options. Confirm that SSH logout keeps them alive. [SPK-02, SPK-03]
- [x] **1.5** [#15](https://github.com/Hawkynt/WraithDock/issues/15) Script the scenarios (link drop, client kill, client reboot, 30 min gap) and the measurements. [SPK-05, SPK-06]
- [x] **1.6** [#16](https://github.com/Hawkynt/WraithDock/issues/16) Pin the Xpra version. Read and document the client window lifecycle on transport loss. [SPK-07]
- [x] **1.7** [#17](https://github.com/Hawkynt/WraithDock/issues/17) *Parallel:* repeat under XWayland on GNOME or KDE. [SPK-08] *Moved into 7.1 (XTEST cannot drive a headless compositor; 7.1 has real Wayland sessions).*
- [x] **1.8** [#18](https://github.com/Hawkynt/WraithDock/issues/18) Write `docs/spikes/m0-transport.md` with a go/no-go for each Relay feature. Resolve PRD-01 OQ-1, PRD-06 OQ-1 (GTK3/4) and PRD-07 OQ-1. [SPK-09]
- [x] **1.9** [#19](https://github.com/Hawkynt/WraithDock/issues/19) Run the scenarios as the first `integration` job in `ci.yml`. [SPK AC-4]

**Gate 1 (M0):** remote PID, counter value, unsaved text and tmux scrollback survive disconnect, client kill and client reboot, in CI.

---

## Phase 2 — M1 portable node: the stick wizard  *(PRD-02, PRD-03 identity part, PRD-08 Core workload)*

- [x] **2.1** [#20](https://github.com/Hawkynt/WraithDock/issues/20) Stick configuration model (`wraithdock.stick`): typed, versioned, validated; profile load/save without secrets. Unit tests for validation and the no-secrets guarantee. [IMG-23, 24, 42, AC-7]
- [x] **2.2** [#21](https://github.com/Hawkynt/WraithDock/issues/21) Workload manifest format and the Core + Remote GUI apps manifests; size estimation; resolution fails on unknown packages. [PROF-01..04, 13, IMG-29]
- [x] **2.3** [#22](https://github.com/Hawkynt/WraithDock/issues/22) Device discovery and the safety layer: removable-only listing, serial re-check before wipe, refusal paths, `--dry-run` plan. [IMG-11..13, AC-5]
- [x] **2.4** [#23](https://github.com/Hawkynt/WraithDock/issues/23) Secret handling: wizard fields, TTY prompts and fd input only; passphrase policy and diceware generator; optional recovery key. [IMG-14, 25]
- [x] **2.5** [#24](https://github.com/Hawkynt/WraithDock/issues/24) Creation pipeline on a loop-backed `--image-file`: GPT, ESP, LUKS2 (argon2id), Btrfs subvolumes, `pacstrap`, fstab/crypttab by UUID. [IMG-01, 02, 05..07]
- [x] **2.6** [#25](https://github.com/Hawkynt/WraithDock/issues/25) Boot: systemd-boot on the removable path, generic initramfs with `sd-encrypt` and keymap, microcode, fallback entry + pacman hook, hostname shown at the unlock prompt. [IMG-03, 04, 10, 33]
- [x] **2.7** [#26](https://github.com/Hawkynt/WraithDock/issues/26) Identity at creation: UUID, `machine-id`, host keys, CA, signing key written only into the encrypted root; boot-device serial recorded; clone detection. [IMG-18, 21]
- [x] **2.8** [#27](https://github.com/Hawkynt/WraithDock/issues/27) Users and root policy, hostname, locale/keymap/timezone, Wi-Fi import from NetworkManager/iwd. [IMG-15, 26..28]
- [x] **2.9** [#28](https://github.com/Hawkynt/WraithDock/issues/28) Tuning: swap (none / zram / zram + swapfile on `@swap`), zram, `/tmp`, CPU scheduler (EEVDF / sched_ext), governor, I/O scheduler, kernel flavour; presets with descriptions; rules resolved at boot. [IMG-35..42]
- [x] **2.10** [#29](https://github.com/Hawkynt/WraithDock/issues/29) Flash-wear settings and the internal-disk lockout. [IMG-08, 09]
- [x] **2.11** [#30](https://github.com/Hawkynt/WraithDock/issues/30) Manifest on the stick and secret-free creation record. [IMG-16]
- [x] **2.12** [#31](https://github.com/Hawkynt/WraithDock/issues/31) QEMU/OVMF runner: sentinel disk, LUKS unlock over serial, RAM as parameter. [TEST-04]
- [x] **2.13** [#32](https://github.com/Hawkynt/WraithDock/issues/32) `end_to_end` tests: sentinel unchanged, persistence across reboot, UUID stable across virtual hardware, clone detected, no plaintext signature, tuning resolved at 2 and 16 GiB. [IMG AC-1..4, 6, 8, 11..13]
- [x] **2.14** [#33](https://github.com/Hawkynt/WraithDock/issues/33) GTK wizard pages over the same model, with a `--screenshot-demo` scenario per page. [IMG-23, DESK-17]
- [ ] **2.15** [#34](https://github.com/Hawkynt/WraithDock/issues/34) Device-target creation on a real stick (`--device`), then eject. *Manual:* create sticks and boot them on ≥ 3 physical PCs; record them in the hardware matrix. [IMG-11, AC-10, TEST-07]
- [x] **2.16** [#35](https://github.com/Hawkynt/WraithDock/issues/35) `wraithdock-node init` for existing Arch hosts, idempotent. [NODE-01, 02, AC-6]
- [x] **2.17** [#36](https://github.com/Hawkynt/WraithDock/issues/36) *Parallel, SHOULD:* initramfs remote unlock; *MAY:* TPM2 "remember machines". [IMG-31, 32, AC-9]

**Gate 2 (M1):** a wizard-created, encrypted stick boots in QEMU and on real hardware with its own passphrase, hostname and users. Package install, clone, build and a Docker volume survive reboot, and identity persists.

---

## Phase 3 — M2 discovery and binding  *(PRD-03, PRD-04, PRD-05 registry/discovery)*

- [x] **3.1** [#37](https://github.com/Hawkynt/WraithDock/issues/37) Shared typed records and schema versions in `wraithdock.common`. JSON codec with size bounds. [X-06]
- [x] **3.2** [#38](https://github.com/Hawkynt/WraithDock/issues/38) Node: `generation` (boot ID + display instance). [NODE-03]
- [x] **3.3** [#39](https://github.com/Hawkynt/WraithDock/issues/39) Node: Avahi service file writer, TXT builder with size and privacy lint, and the details toggle. [NODE-04..07, AC-1, AC-2]
- [x] **3.4** [#40](https://github.com/Hawkynt/WraithDock/issues/40) Node: `rpc` dispatcher with `ping`, `inventory`, `sessions`; fuzz the JSON input. [NODE-08, 09, AC-3]
- [x] **3.5** [#41](https://github.com/Hawkynt/WraithDock/issues/41) Node: console status screen and the local pairing trigger. [NODE-15, 16]
- [x] **3.6** [#42](https://github.com/Hawkynt/WraithDock/issues/42) Node: pairing window, code/token generation, QR rendering on the VT. [TRUST-01, 02]
- [x] **3.7** [#43](https://github.com/Hawkynt/WraithDock/issues/43) Node: `wd-enroll` sshd drop-in and PAM verifier: single use, throttled, closed by default. [TRUST-03..05, 09]
- [x] **3.8** [#44](https://github.com/Hawkynt/WraithDock/issues/44) Node: signing helper (socket-activated, peer-cred checked) and the `enroll` forced command. [TRUST-07, 08, 11, 15]
- [x] **3.9** [#45](https://github.com/Hawkynt/WraithDock/issues/45) Node: sshd `TrustedUserCAKeys`, principals files, KRL; `wd-renew` account and `renew`/`revoke-self`. [TRUST-12, 13, 16]
- [x] **3.10** [#46](https://github.com/Hawkynt/WraithDock/issues/46) Client: SQLite registry with migrations, key storage, `ssh_config`/`known_hosts` rendering, consented `Include`. [CLI-01..04, AC-6, AC-7]
- [x] **3.11** [#47](https://github.com/Hawkynt/WraithDock/issues/47) Client: Avahi browser, manual nodes, authenticated probe with ControlMaster and backoff. [CLI-05..08]
- [x] **3.12** [#48](https://github.com/Hawkynt/WraithDock/issues/48) Client: connection state machine (pure, table-driven, fully unit-tested). [CLI-09..12]
- [x] **3.13** [#49](https://github.com/Hawkynt/WraithDock/issues/49) Client: `bind` (code + QR image via zbar, fingerprint confirmation first), renewal scheduler, clock-skew state. [CLI-15, TRUST-06, 14]
- [x] **3.14** [#50](https://github.com/Hawkynt/WraithDock/issues/50) Client: `unbind` with remote self-revocation and pending-revocation retry. [TRUST-17, 18]
- [x] **3.14a** [#51](https://github.com/Hawkynt/WraithDock/issues/51) Pre-binding at stick creation: client keys, certificate signed by the new CA inside the build, registry entry with pinned host key; normal pairing still works for further clients. [TRUST-20..22, AC-8]
- [x] **3.15** [#52](https://github.com/Hawkynt/WraithDock/issues/52) Adversarial integration suite: forbidden PTY/shell/forwarding/sftp, code reuse/expiry/throttle, spoofed host key, renewal for a foreign key, replay, revocation across reboot, leak scan. [TRUST AC-1..7, TEST-06]
- [x] **3.16** [#53](https://github.com/Hawkynt/WraithDock/issues/53) Plain `ssh`, `sftp`, `git` and `xpra attach` work through the generated alias. [TRUST AC-6]

**Gate 3 (M2):** two nodes discovered; one bound once; an expired cert is renewed silently; the spoof and replay attempts are rejected; manual `ssh wd-<name>` works.

---

## Phase 4 — M3 desktop integration  *(PRD-03 sessions/launch, PRD-05 IPC/CLI, PRD-06)*

- [x] **4.1** [#54](https://github.com/Hawkynt/WraithDock/issues/54) Node: `apps` (desktop entry parsing, icons) and `launch` (GUI via Xpra start, TUI via tmux, job via `systemd-run --user`), plus `stop`. [NODE-10..13, AC-4, AC-5]
- [x] **4.2** [#55](https://github.com/Hawkynt/WraithDock/issues/55) Client: D-Bus API and the full CLI verb set with `--json` and exit codes; `doctor`. [CLI-13, 14, 16, 17]
- [x] **4.3** [#56](https://github.com/Hawkynt/WraithDock/issues/56) Launcher generator: atomic writes, state icons, clickable offline diagnostics, managed-file-only deletion, hostile-name tests. [DESK-08..11, AC-1..3]
- [x] **4.4** [#57](https://github.com/Hawkynt/WraithDock/issues/57) Terminal bridge: supervised `ssh -t … tmux new-session -A`, offline status line, input discarded while offline, reattach. [DESK-13, 14, 16, AC-4]
- [x] **4.5** [#58](https://github.com/Hawkynt/WraithDock/issues/58) GTK node manager: node list, binding dialog, app catalog, sessions view, settings. A view over D-Bus only. [DESK-01..05, 07]
- [x] **4.6** [#59](https://github.com/Hawkynt/WraithDock/issues/59) *Parallel:* tray/StatusNotifierItem; optional VTE terminal mode. [DESK-06, 15]
- [x] **4.7** [#60](https://github.com/Hawkynt/WraithDock/issues/60) `--screenshot-demo` mechanism with a fake backend. Produce all scenarios except the disconnected window. [DESK-17, 18]
- [x] **4.8** [#61](https://github.com/Hawkynt/WraithDock/issues/61) Client restart, IP change, node reboot scenarios. [CLI AC-2..5]
- [x] **4.9** [#62](https://github.com/Hawkynt/WraithDock/issues/62) `wraithdock-client` user unit; package both halves in the PKGBUILD; `namcap` clean. [REL-11]
- [x] **4.10** [#252](https://github.com/Hawkynt/WraithDock/issues/252) Remote apps: list and end them, file dialogs on the remote display, requests that survive a hung tool, failBrauwser and tanksManager on every node. [NODE-09, 12, 19, 20, DESK-04, PROF-31]
- [x] **4.11** [#254](https://github.com/Hawkynt/WraithDock/issues/254) Terminals: grey picture and one still box while the node is out of reach, in any emulator; invisible reconnects, no replayed keys. [DESK-14]
- [x] **4.12** [#262](https://github.com/Hawkynt/WraithDock/issues/262) Files: a node's home folder in the local file manager and in the sidebar of file dialogs, copy and move by drag and drop. [DESK-21, AC-7]
- [x] **4.13** [#267](https://github.com/Hawkynt/WraithDock/issues/267) The client service runs on desktops without `graphical-session.target`: the manager, tray and app picker start it. [CLI-18]
- [x] **4.14** [#266](https://github.com/Hawkynt/WraithDock/issues/266) Login certificates last 90 days, renewed after 45. [TRUST-11, TRUST-14]
- [x] **4.15** [#270](https://github.com/Hawkynt/WraithDock/issues/270) Remote unlock over Wi-Fi: the initramfs joins the networks NetworkManager knows. [IMG-50, AC-9b]
- [x] **4.16** [#272](https://github.com/Hawkynt/WraithDock/issues/272) The stick boot screens on a PC that is no stick: `wraithdock-stick boot-screens`. [IMG-51]
- [x] **4.17** [#274](https://github.com/Hawkynt/WraithDock/issues/274) Remote apps and terminals on the node's own screen too: `wraithdock-mirror`. [NODE-21]
- [x] **4.18** [#276](https://github.com/Hawkynt/WraithDock/issues/276) New sticks hibernate on the power key and a low battery, lock on lid close and update nightly by default. [IMG-36, IMG-49, IMG-52, PROF-28]
- [x] **4.19** [#280](https://github.com/Hawkynt/WraithDock/issues/280) A status card opens the process view of its machine; its node is picked in its settings or right-click menu. [DESK-20]
- [x] **4.20** [#288](https://github.com/Hawkynt/WraithDock/issues/288) Remote terminals survive a busy registry and a busy node: windows stay open, the service keeps running, a hung listing forgets nothing. [CLI-19, DESK-14]
- [x] **4.21** [#292](https://github.com/Hawkynt/WraithDock/issues/292) Nothing outlives what started it: no helper from an earlier service start, no shell on a node after its SSH session, no second terminal from a listing that failed, no test container after a killed run. [CLI-20, NODE-21, NODE-22, TEST-09]

**Gate 4 (M3):** online/offline icons, meaningful click errors, tmux reattach, two nodes at once, client restart with nothing lost.

---

## Phase 5 — M4 Relay  *(PRD-07)*

- [x] **5.1** [#63](https://github.com/Hawkynt/WraithDock/issues/63) Write failing integration tests for RLY-01..06 against stock pinned Xpra (proof that custom code is needed). [X-01]
- [x] **5.2** [#64](https://github.com/Hawkynt/WraithDock/issues/64) Adapter module skeleton `wraithdock.relay.xpra_<major>` following the M0 design decision.
- [x] **5.3** [#65](https://github.com/Hawkynt/WraithDock/issues/65) Keep window objects and last frames on transport loss; a still status box over them. [RLY-01, 02, AC-6]
- [x] **5.4** [#66](https://github.com/Hawkynt/WraithDock/issues/66) Input/clipboard/DnD/resize/close blocking, no queueing, modifier release on reattach. [RLY-03, 04, AC-2]
- [x] **5.5** [#67](https://github.com/Hawkynt/WraithDock/issues/67) Synchronization barrier and reconciliation of new, closed, changed windows. [RLY-05, AC-1]
- [x] **5.6** [#68](https://github.com/Hawkynt/WraithDock/issues/68) Window identity keyed on generation/instance; Ended state; relaunch offer. [RLY-06, 11, AC-3]
- [x] **5.7** [#69](https://github.com/Hawkynt/WraithDock/issues/69) Per-node independent reconnect; manual detach suspends it. [RLY-07, 12]
- [x] **5.8** [#70](https://github.com/Hawkynt/WraithDock/issues/70) Persist attachments and geometry; restore after client reboot; placeholders while unreachable. [RLY-08, AC-4]
- [x] **5.9** [#71](https://github.com/Hawkynt/WraithDock/issues/71) Frame memory caps and eviction; opt-in protected preview cache. [RLY-09, 10, AC-5]
- [x] **5.10** [#72](https://github.com/Hawkynt/WraithDock/issues/72) Disconnected-window and reconciliation screenshot demos. [DESK-18]
- [x] **5.11** [#73](https://github.com/Hawkynt/WraithDock/issues/73) Upstream: open an Xpra issue/PR for generic parts; document the remaining patches with their GPL source obligations. [X-07, REL-12]
- [x] **5.12** [#178](https://github.com/Hawkynt/WraithDock/issues/178) Every received frame is shown at once: closely following updates no longer wait for a key press. [RLY-13]

**Gate 5 (M4):** a real GUI window survives a lost link locally; remote changes made while offline reconcile; no input is replayed.

---

## Phase 6 — M5 workload catalog  *(PRD-08)*

- [x] **6.1** [#74](https://github.com/Hawkynt/WraithDock/issues/74) Language workload manifests: Python, Node/TypeScript, Rust, C/C++, .NET (side-by-side SDK channels), Java/Kotlin, Perl. [PROF-05, 14]
- [x] **6.2** [#75](https://github.com/Hawkynt/WraithDock/issues/75) Containers workload: Docker on `@docker`, no TCP socket, rootless option, docs on group risk. [PROF-07]
- [x] **6.3** [#76](https://github.com/Hawkynt/WraithDock/issues/76) Media and tooling workloads: Filesystems, Image, Documents, Video, Audio, Archives. [PROF AC-8]
- [x] **6.3a** [#77](https://github.com/Hawkynt/WraithDock/issues/77) Server and platform workloads: Web server (nginx/Apache/PHP), Databases, Virtual machines (QEMU/KVM, VirtualBox, VMware), Windows apps (Wine, Proton/umu), Go, Embedded/cross; services disabled by default, hardware prerequisites and licence acceptance. [PROF-19..22, AC-10..12]
- [x] **6.3b** [#78](https://github.com/Hawkynt/WraithDock/issues/78) Individual packages tab: workload preselection with provenance, repo/AUR/Git search and add, removal with requirement explanations, profile storage as additions/removals. [PROF-23..25, AC-13]
- [x] **6.3c** [#119](https://github.com/Hawkynt/WraithDock/issues/119) Own tools as components: release-asset source with Git fallback; DOS/BASIC workload (PB-Compiler, DOSBox-X), CompressionWorkbench in Filesystems, PNGCrushCS in Image. [PROF-26, AC-14]
- [x] **6.4** [#79](https://github.com/Hawkynt/WraithDock/issues/79) Build-from-source components: AUR/Git builds in a clean chroot with a cache, DKMS against the chosen kernel (ZFS), visible failures. [PROF-16]
- [x] **6.5** [#80](https://github.com/Hawkynt/WraithDock/issues/80) Desktop session workload: tileWin + tilewin-panel, KDE Plasma, GNOME, Xfce, display manager; file managers (failBrauwser, Thunar, Dolphin, Nautilus) as free choices. [PROF-17, 18, AC-9]
- [x] **6.6** [#81](https://github.com/Hawkynt/WraithDock/issues/81) Office and Editors workloads. [PROF-06]
- [x] **6.7** [#82](https://github.com/Hawkynt/WraithDock/issues/82) AI agents workload: first-boot installer as the development user; no credentials. Confirm redistribution terms (PRD-08 OQ-1). [PROF-08]
- [x] **6.8** [#83](https://github.com/Hawkynt/WraithDock/issues/83) Smoke projects in `tests/workloads/` and an `end_to_end` CI job; agent version probes. [PROF AC-1, AC-2, AC-6]
- [x] **6.9** [#84](https://github.com/Hawkynt/WraithDock/issues/84) `wraithdock update --agents/--system/--all` with warnings, no auto-reboot, journal logging, pre-update snapshot. [PROF-09..12, AC-3, AC-4]
- [x] **6.10** [#85](https://github.com/Hawkynt/WraithDock/issues/85) `wraithdock-node workloads add/remove` on a running node. [PROF-15, AC-7]

**Gate 6 (M5):** every supported language builds and runs on a stick with all workloads, the media/filesystem tools work, container data persists, a desktop session boots locally, and all three agents install, update and report versions.

---

## Phase 7 — M6 compatibility  *(PRD-11)*

- [x] **7.1** [#86](https://github.com/Hawkynt/WraithDock/issues/86) Client desktop runs: GNOME, KDE (Wayland + X11), Sway, an X11 WM; includes the M0 scenarios under XWayland (from 1.7). [CMP-01, SPK-08]
- [x] **7.2** [#87](https://github.com/Hawkynt/WraithDock/issues/87) OpenGL: llvmpipe baseline, VirtualGL on NVIDIA and AMD/Intel. [CMP-02]
- [x] **7.3** [#88](https://github.com/Hawkynt/WraithDock/issues/88) *Parallel:* Xpra Wayland backend trials. [CMP-03]
- [x] **7.4** [#89](https://github.com/Hawkynt/WraithDock/issues/89) Desktop-session fallback for a seamless-incompatible app. [CMP-04]
- [x] **7.5** [#90](https://github.com/Hawkynt/WraithDock/issues/90) Power/restart semantics tests (suspend, Xpra kill, node hard reset). [CMP-05]
- [x] **7.6** [#91](https://github.com/Hawkynt/WraithDock/issues/91) Publish `docs/compatibility/README.md`; script that cross-checks it against the README matrix in CI. [CMP-06, AC-3]

**Gate 7 (M6):** the measured matrix is published and every "Works" row links to evidence.

---

## Phase 8 — Release hardening and 1.0  *(PRD-00 release definition, PRD-09)*

- [x] **8.0** [#122](https://github.com/Hawkynt/WraithDock/issues/122) Close the bootstrap gate: `gh variable set FULL_GATE --body true`, so every train batch runs the container lab (`integration.yml`) too (CONTRIBUTING.md, "Bootstrap gate"). [REL-07]

- [x] **8.1** [#92](https://github.com/Hawkynt/WraithDock/issues/92) Map every README acceptance case to test IDs in `tests/README.md`; all green. [TEST-08, PRD-10 AC-2]
- [x] **8.2** [#93](https://github.com/Hawkynt/WraithDock/issues/93) Security review of the pairing, renewal and signing paths and of the launcher/Exec handling (external reviewer if possible). Fix or document every finding.
- [x] **8.3** [#94](https://github.com/Hawkynt/WraithDock/issues/94) License review: Xpra patches + sources, agent CLIs, firmware, manifest licenses. [REL-15]
- [x] **8.4** [#95](https://github.com/Hawkynt/WraithDock/issues/95) Choose the signing tool and publish the public key. [REL-13]
- [x] **8.5** [#96](https://github.com/Hawkynt/WraithDock/issues/96) Release workflow dry run producing all artifacts; verify signatures from a clean machine. [REL-12, AC-4]
- [x] **8.6** [#97](https://github.com/Hawkynt/WraithDock/issues/97) Secret scan of the release packages and of a test-profile stick image created by the release candidate. [IMG-22, REL AC-5]
- [ ] **8.7** [#98](https://github.com/Hawkynt/WraithDock/issues/98) Full hardware matrix pass with sticks created by the release candidate. [TEST-07]
- [x] **8.8** [#99](https://github.com/Hawkynt/WraithDock/issues/99) Generate all screenshots through `generate.yml`; insert the hero; enable `repo-readme: true` and `repo-readme-gui: true`. [REL-10]
- [x] **8.9** [#100](https://github.com/Hawkynt/WraithDock/issues/100) Update the README: project status, real install instructions, support matrix from measurements; remove "design / pre-alpha" wording.
- [x] **8.10** [#101](https://github.com/Hawkynt/WraithDock/issues/101) Measure the PRD-00 success metrics (reconnect p95, survival rate, false-online count) and record the results in the release notes.
- [x] **8.11** [#102](https://github.com/Hawkynt/WraithDock/issues/102) Cut the release: `gh workflow run release.yml` (manual, only when explicitly decided). [REL-12, REL-14]
- [ ] **8.12** [#103](https://github.com/Hawkynt/WraithDock/issues/103) *Parallel:* AUR packages; announcement (r/archlinux, r/selfhosted, r/homelab, Hacker News "Show HN", Xpra mailing list/discussions). [REL-16]

**Gate 8 (1.0):** every item in the PRD-00 release definition holds.
