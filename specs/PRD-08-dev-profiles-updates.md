# PRD-08 — Workloads, AI agent CLIs and updates

**Status:** Draft · **Milestone:** M5 · **Source:** README "Support matrix", "Development profiles and updates"

## Purpose

Each stick carries exactly the tools its role needs. The `wraithdock-stick` wizard (PRD-02) offers a **workload catalog** that works like Visual Studio's installer: workloads (".NET development", "Rust development", "Containers", …) bundle a set of components, each with required, recommended and optional parts, and show their sizes. The selection is saved in the stick profile so a second worker of the same kind is two clicks away. A node with every workload selected can build and run every language in the support matrix, run containers, and host the three agent CLIs, with explicit, safe update paths.

## Workload catalog (initial)

| Workload | Recommended components | Optional components |
| --- | --- | --- |
| Core (always) | firmware, NetworkManager/iwd, OpenSSH, Avahi + nss-mdns, tmux, Git, Git LFS, sudo, wraithdock-node | neovim, htop, btop |
| Remote GUI apps | Xpra (pinned), Xvfb/dummy driver, xterm, D-Bus, fonts, GTK3/4 + Qt runtimes, Mesa, failBrauwser (file manager), tanksManager (task manager) | VirtualGL; more file managers as remote apps: Thunar, Dolphin, Nautilus |
| Desktop session | — (pick one or more) | tileWin (+ tilewin-panel), KDE Plasma, GNOME, Xfce; a display manager; used when the stick runs on a PC with a screen and for Xpra's desktop-mode fallback |
| Filesystems | CompressionWorkbench (`cwb` CLI + desktop UI, release asset) for every archive, image and filesystem format it reads and writes, btrfs-progs, e2fsprogs, xfsprogs, dosfstools, exfatprogs, ntfs-3g, f2fs-tools, squashfs-tools, udftools, mtools, cryptsetup, lvm2, mdadm | ZFS (`zfs-dkms`), bcachefs-tools, hfsprogs, apfs-fuse, nilfs-utils, jfsutils (built where only AUR/DKMS sources exist, PROF-16) |
| Image | PNGCrushCS (CLI + viewer; built from source until it publishes a Linux asset), ImageMagick, libvips, exiftool, optipng, oxipng, pngcrush, jpegoptim, libjxl, libavif, libheif, libwebp | GraphicsMagick, GIMP, Inkscape (as remote GUI apps) |
| Documents | Ghostscript, poppler, qpdf, pandoc | TeX Live (scheme selectable), LibreOffice headless |
| Video | FFmpeg, x264, x265, SVT-AV1, dav1d, mkvtoolnix-cli, mediainfo, GStreamer plugins | VA-API/VDPAU drivers (intel-media-driver, libva-mesa-driver), yt-dlp |
| Audio | SoX, FLAC, LAME, opus-tools, vorbis-tools, WavPack | Audacity (as a remote GUI app) |
| Archives | 7-Zip, zstd, xz, lz4, brotli, lzip, zip/unzip, cabextract | unrar (non-free, opt-in) |
| Python | python, pip, pipx, venv | uv, poetry, pyenv-style extra interpreters |
| Node.js / TypeScript | nodejs LTS, npm, TypeScript | pnpm, yarn, other Node majors |
| Rust | rustup, stable toolchain, clippy, rustfmt | nightly toolchain, extra targets, cargo-nextest |
| C / C++ | gcc, clang, cmake, ninja, make, gdb | lldb, valgrind, vcpkg, conan, ccache |
| .NET (C#, F#, VB.NET) | .NET SDK (current LTS) | additional SDK channels (e.g. 8, 9, 10) side by side |
| Java / Kotlin | JDK (LTS), Gradle, Maven, Kotlin | other JDK versions |
| Perl | perl, cpanminus | Perl::Critic, Perl::Tidy |
| Go | go, gopls, delve | golangci-lint |
| DOS / BASIC | PB-Compiler (`pbc`, release asset), DOSBox-X | DOSBox-staging, classic DOSBox, FreeDOS tools, QB64 |
| Embedded / cross | arm-none-eabi toolchain, avr-gcc, OpenOCD | PlatformIO, ESP-IDF, cross toolchains for aarch64/riscv64 |
| Containers | Docker Engine, Compose, Buildx | rootless mode, Podman, Buildah, kind/k3s |
| Virtual machines | QEMU/KVM, libvirt, OVMF, virt-manager (as a remote GUI app) | VirtualBox (+ DKMS modules), VMware Workstation (AUR, proprietary licence accepted by the user in the wizard), Vagrant |
| Windows apps | Wine (staging), winetricks, Wine Mono/Gecko | Proton via umu-launcher, DXVK/VKD3D-Proton, Bottles (as a remote GUI app) |
| Web server | nginx, PHP + php-fpm, Composer | Apache httpd (+ mod_php or php-fpm), Caddy, certbot, Node.js runtime for SSR |
| Databases | SQLite, PostgreSQL | MariaDB, Redis/Valkey, MongoDB (AUR), pgAdmin/DBeaver (as remote GUI apps) |
| Office / VBA | LibreOffice (with VBA compatibility limits documented) | — |
| AI agents | — (each agent chosen individually) | Codex, Claude Code, Antigravity CLI |
| Editors | — | VS Code (code-oss), JetBrains Toolbox (first-boot download) |
| Browsers | Firefox, Chromium, Google Chrome (AUR, Google's terms accepted by the user in the wizard) | Firefox Developer Edition, Tor Browser |

## Requirements — workloads

| ID | Requirement |
| --- | --- |
| PROF-01 | **MUST** define workloads as declarative manifests in `image/workloads/<id>.toml`: title, description, components (each with Arch packages, enabled units, vendor installers, size estimate and `required`/`recommended`/`optional`), and dependencies on other workloads. "Everything" selects all. |
| PROF-02 | **MUST** resolve package names at build time and fail the build on any missing package (no silent drops). Record the resolved versions in the image manifest (IMG-16). |
| PROF-03 | **MUST** have the Core workload include: firmware, NetworkManager or iwd, OpenSSH, Avahi + nss-mdns, tmux, sudo, the wraithdock-node package. Version control is the Repositories workload (Git, Git LFS, Mercurial, Subversion, CVS), selected by default but removable. |
| PROF-04 | **MUST** have the Remote GUI apps workload include Xpra (pinned per PRD-01), xorg-server-xvfb/dummy driver, xterm, DBus, fonts, GTK3/4 and Qt runtimes, Mesa. VirtualGL is optional. |
| PROF-05 | **MUST** provide language workloads that together include: Python (+ pipx, venv), Perl (+ cpanminus), .NET SDK (C#, VB.NET, F#), GCC, Clang, CMake, Ninja, Make, GDB, rustup, JDK, Kotlin, Gradle, Maven, Node.js + npm, TypeScript. |
| PROF-06 | **MUST** have the Office workload include LibreOffice, and the docs must state the VBA compatibility limits. |
| PROF-07 | **MUST** have the Containers workload include Docker Engine, Compose and Buildx, with storage on `@docker`, and no TCP daemon socket. The docs explain that `docker` group membership is root-equivalent; rootless mode is offered as an option. |
| PROF-08 | **MUST** have the AI agents workload install Codex (npm `@openai/codex`) and GitHub Copilot CLI (npm `@github/copilot`) in a user prefix, Claude Code (official native installer) and Antigravity CLI `agy` (official installer) as the development user, at first boot if the license does not allow redistribution, and opencode from the Arch repositories. No credentials are baked in. |

## Requirements — updates

| ID | Requirement |
| --- | --- |
| PROF-09 | **MUST** implement `wraithdock update <node> --agents`, which runs each vendor's own update command as the development user and reports per-tool before/after versions. |
| PROF-10 | **MUST** implement `--system` as a full `pacman -Syu` (never a partial upgrade). It needs explicit approval for admin rights on the node, through an interactive sudo in a terminal and never a stored password. |
| PROF-11 | **MUST** have `--all` combine both, warn first if the kernel, Xpra or systemd will change, and never reboot, kill sessions or restart displays on its own. |
| PROF-12 | **MUST** log each update to the node journal (`wraithdock-update` identifier) and keep the previous kernel entry bootable (IMG-10). If snapshots are enabled, take a Btrfs snapshot `@-pre-update-<ts>` first. |

## Requirements — catalog behaviour

| ID | Requirement |
| --- | --- |
| PROF-13 | **MUST** show per-component and per-workload size estimates in the wizard, and resolve dependencies between workloads (deselecting one that another needs explains why). |
| PROF-14 | **MUST** allow side-by-side versions where the ecosystem supports it (.NET SDK channels, JDKs, Node majors, Rust toolchains) as optional components. |
| PROF-15 | **SHOULD** let a running node add or remove workloads later (`wraithdock-node workloads add rust`, or `wraithdock workloads <node>` from the client), using the same manifests as the wizard. Adding one upgrades the whole system with it (PROF-10..12 apply): the mirror no longer has the versions of an older package list. |
| PROF-16 | **MUST** let a component come from the AUR or from a Git source when Arch has no package (tileWin, failBrauwser, ZFS, apfs-fuse). The stick tool builds it at creation time in a clean chroot (`makechrootpkg`), caches the built package on the builder, and records source URL, commit and checksum in the manifest. A dependency no repository carries is resolved from the AUR the same way, preferring a prebuilt `-bin` provider, built first, installed into the build chroot and onto the stick; one that the AUR does not have either fails the component by name. DKMS modules are built against the selected kernel flavour (IMG-41), and a module that fails to build fails that component visibly, never silently. The wizard marks such components "built from source" with their extra build time. |
| PROF-17 | **MUST** offer the desktop session as optional and independent of the remote-GUI workload: a stick with no desktop session still serves remote windows, and a stick with one still forwards single windows. Several sessions may be installed side by side; the wizard picks the default session and display manager, the session brings what its own defaults open (its terminal, task manager and the tools of its panel, removable on the packages tab), and logs the development user into it automatically unless the user turns that off (the disk passphrase already proved who is at the stick). |
| PROF-18 | **MUST** keep desktop choices free of fixed pairings: any file manager can be combined with any desktop session (e.g. tileWin + failBrauwser, KDE Plasma + Thunar, GNOME + Dolphin). |
| PROF-19 | **MUST** keep server-like workloads (Web server, Databases) installed but **disabled** by default; the wizard offers "start at boot" per service, and enabled services listen on localhost only unless the user opens them explicitly (the node is no public server). |
| PROF-20 | **MUST** state hardware prerequisites in the wizard and check them on the node at boot: KVM/VirtualBox/VMware need VT-x/AMD-V on the PC the stick runs on (reported in `wraithdock-node status`, never a boot failure); Proton/DXVK need Vulkan-capable GPU drivers. |
| PROF-21 | **MUST** show licence terms for proprietary or non-free components (VMware Workstation, unrar, vendor agents) and require explicit acceptance before they are selected; they are never preselected by a preset. |
| PROF-22 | **SHOULD** keep the catalog open-ended: a workload is one manifest file, and user-defined workloads in `~/.config/wraithdock/workloads/` appear in the wizard next to the built-in ones. |
| PROF-23 | **MUST** treat workloads as a preselection, not a lock: selecting a workload checks its packages on the **Individual packages** tab, where each package shows which workloads selected it. The user can uncheck any package that is not required (unchecking a required one explains which workload needs it and offers to drop that workload) and can add any other package. |
| PROF-24 | **MUST** let the Individual packages tab add packages from three sources: the Arch repositories (searched by name and description from a fresh sync database), the AUR, and user-supplied Git URLs or PKGBUILD directories. AUR and Git packages are built at creation time the PROF-16 way and installed preinstalled and prebuilt on the stick, never deferred to first boot; their build log is kept with the creation record. |
| PROF-25 | **MUST** store the package selection in the stick profile as workloads plus explicit additions and removals (not as a flat expanded list), so a later catalog update still brings new workload packages while the user's own changes stay. The summary page shows the final package count, total size, and the additions and removals against the workloads. |
| PROF-26 | **MUST** support a GitHub release asset as a component source: repository, asset pattern (e.g. `pbc-linux-x64.tar.gz`), channel (latest stable, else newest nightly) and an install layout. The download is checksummed into the manifest and installed under `/opt/<tool>` with launchers and `.desktop` entries. When no asset matches the platform, the component falls back to building from its Git source (`dotnet publish -r linux-x64 --self-contained` for .NET tools, of the project the asset names, else of the repository), the PROF-16 way; the asset may name its executable when it is not called like the tool. |
| PROF-27 | **MUST** let a workload name MCP servers (`[mcp]`, server name → command) and give its agents a skill: an Agent Skill per selected workload, generated at creation from what it installed plus the workload's own `skill` text, under `/usr/share/wraithdock/agents`. At first boot and on `--agents` updates the node registers every server whose command is installed with each agent CLI present: through the agent's own `mcp add` (Claude Code, Codex), else merged into its configuration (Copilot CLI, opencode), never replacing an entry the user made; and links the skills where each agent looks. A failure here is logged and never blocks the first boot. |
| PROF-28 | **SHOULD** offer a nightly self-update, on by default and confirmed at creation (`nightly_updates`; a node nobody looks after for days stays current): a timer at about 03:30 (`Persistent`, so a missed night runs at the next boot) that takes the PROF-12 snapshot, runs the full `pacman -Syu` without prompts and then the agents' own updates as the development user. Choosing it at creation is the PROF-10 approval for these runs. It never reboots, restarts displays or ends sessions; a new kernel runs from the next boot the user chooses, and the previous one stays bootable (IMG-10). Arch publishes no kernel livepatches, so the stock kernel is kept rather than a livepatch build that would have nothing to apply. |
| PROF-29 | **SHOULD** offer local models for opencode (the Local models workload): `wraithdock-node models list` shows the catalog with what fits this PC (RAM, VRAM, the KV cache of the chosen context), `models use <id> --context 256k|512k|1m` downloads the model on first use (resumable, into the user's home; no model ships on the stick), fetches the pinned llama.cpp build for the GPU found, serves it on 127.0.0.1 as a user service with the model's own measured flags (MTP drafting, cache types, CPU-expert split), threads pinned to the physical cores, and adds it to opencode as provider `wraithdock` without replacing the user's choice. `models tune` benches batch sizes and CPU-expert layers and keeps the fastest typical turn. Quant variants of one model are separate catalog entries. Strata engines follow in a later step. |
| PROF-30 | **MUST** let a workload name its command-line programs (`[terminal_apps]`, command → name) and give each a desktop entry with `Terminal=true`, so the node's app list offers it and opens it in a terminal; fish runs it, so programs the user installed into `~/.local/bin` (the agents) are found. The wizard's change adds and removes these entries with their workload. |
| PROF-31 | **MUST** give every node with the Remote GUI apps workload a file manager (failBrauwser) and a task manager (tanksManager) without choosing them; both are built from source (PROF-16) and can be removed like any package (PROF-24). |

## Acceptance criteria

- **AC-1** Smoke projects in `tests/workloads/` compile and run on a stick with every workload selected: Python, Perl, C#, VB.NET, F#, C, C++, Rust, Java, Kotlin, Node/TypeScript, a LibreOffice Basic macro (headless), plus a Docker Compose stack with a named volume that survives reboot.
- **AC-2** `codex --version`, `claude --version` and `agy --version` succeed on a fresh stick with the AI agents workload after first boot, with no vendor login in CI.
- **AC-3** `update --agents` on an image with stale pinned agent versions moves them forward, or reports the vendor error verbatim.
- **AC-4** `update --system` with a kernel change: warns, does not reboot, and the old kernel entry still boots.
- **AC-5** An image secret scan finds no tokens or credentials from any agent.
- **AC-6** A stick with only Core + Rust contains no .NET, JDK or Docker packages, and its size matches the wizard estimate within 15 %.
- **AC-7** `wraithdock-node workloads add python` on a running node installs the workload, and the stick manifest records it.
- **AC-8** A stick with the Filesystems, Image, Documents, Video and Audio workloads mounts ext4, XFS, exFAT, NTFS, F2FS, Btrfs and (if selected) ZFS test images read-write, and converts sample files with `magick`, `gs`, `ffmpeg` and `sox`.
- **AC-9** A stick with tileWin + failBrauwser (both built from source) boots into the tileWin session on a PC with a screen, and failBrauwser also opens as a remote window on the client.
- **AC-10** Windows apps: a test `.exe` (e.g. a console hello-world built with mingw) runs under Wine; a small GUI `.exe` opens as a remote window.
- **AC-11** Web server: with the service enabled, `curl http://localhost/info.php` on the node returns PHP output from nginx + php-fpm; with it disabled, nothing listens on port 80. No service listens on a non-loopback address unless opened.
- **AC-12** Virtual machines: on a KVM-capable PC (or nested QEMU in CI), the node boots a small VM with QEMU/KVM; on a PC without VT-x, `wraithdock-node status` reports the missing capability and the node still boots.
- **AC-13** Individual packages: select the Rust workload, uncheck `cargo-nextest`, add `htop` (repo), an AUR package and a package from a local PKGBUILD; the created stick has exactly that set (manifest diff), the AUR and PKGBUILD packages are installed at first boot without network, and the profile stores the workload plus three additions and one removal.
- **AC-14** A stick with DOS/BASIC, Filesystems and Image runs `pbc --version`, `cwb --help` and the PNGCrushCS CLI; `cwb` lists the contents of a test archive and a test disk image. PNGCrushCS, without a Linux asset, was built from Git at creation.

## Open questions

1. Agent redistribution terms per vendor. Until confirmed, install at first boot (online) only.
2. ~~Release asset size limit.~~ *Moot: no node image is published; sticks are created locally (PRD-02).*
