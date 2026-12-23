# WraithDock

[![License](https://img.shields.io/github/license/Hawkynt/WraithDock)](https://github.com/Hawkynt/WraithDock/blob/main/LICENSE)
[![Language](https://img.shields.io/github/languages/top/Hawkynt/WraithDock?color=8957D5)](https://github.com/Hawkynt/WraithDock)

[![CI](https://github.com/Hawkynt/WraithDock/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Hawkynt/WraithDock/actions/workflows/ci.yml)
![Last Commit](https://img.shields.io/github/last-commit/Hawkynt/WraithDock?branch=main)
![Activity](https://img.shields.io/github/commit-activity/m/Hawkynt/WraithDock)

[![Stars](https://img.shields.io/github/stars/Hawkynt/WraithDock?color=FFD700)](https://github.com/Hawkynt/WraithDock/stargazers)
[![Forks](https://img.shields.io/github/forks/Hawkynt/WraithDock?color=008080)](https://github.com/Hawkynt/WraithDock/network/members)
[![Issues](https://img.shields.io/github/issues/Hawkynt/WraithDock)](https://github.com/Hawkynt/WraithDock/issues)
![Code Size](https://img.shields.io/github/languages/code-size/Hawkynt/WraithDock?color=4CAF50)
![Repo Size](https://img.shields.io/github/repo-size/Hawkynt/WraithDock?color=FF9800)

> Your machine. Your workspace. Any hardware. WraithDock turns bootable USB drives and existing Linux machines into portable development nodes, bringing their terminals, applications and computing power into your local desktop without making their lifetime depend on your network connection.

![The WraithDock node manager: bound nodes with their state, hardware and certificate, and a discovered node waiting to be bound](docs/screenshots/manager.png)

## 🧭 Vision

A computer should be a replaceable execution environment, not the boundary of a workspace. Plug a WraithDock drive into a compatible machine, boot it, bind it once, and use its computing power as naturally as the hardware under your own desk. Move between networks, suspend your laptop, or reboot your client; the applications on reachable, still-running nodes belong to the same workspace when you return. Unreachable nodes remain visible, and the interface makes stale state unmistakable instead of pretending that the last image is live.

The node's operating system, packages, repositories, credentials, build products and development tools travel with its USB drive. WraithDock is a small integration layer over existing, maintained Linux technologies, not a new remote-display protocol, SSH implementation, operating system, package manager or container runtime. No central account, mandatory cloud service or coordinator is required. Each node is independently usable with standard SSH tools.

## ✨ Features

The following are **target capabilities**, not claims about an existing release. This README is the initial implementation contract.

- One stick per node, created by the `wraithdock-stick` wizard: its own LUKS2 full-disk-encryption passphrase, users, root policy, pre-set hostname, Visual Studio-style workloads and performance tuning. Plug it into any PC and power it on. Also installable on existing Arch hosts.
- Automatic LAN node discovery with hardware and operating-system summaries.
- Explicit one-time enrollment using a screen-displayed code or QR code.
- Standard OpenSSH configuration and certificates, usable outside WraithDock.
- Persistent known-node registry and automatically managed terminal launchers.
- Local-looking remote GUI windows, native terminal windows and persistent TUI sessions.
- Offline launchers and frozen, visibly disconnected windows; automatic reconnection and state reconciliation.
- Parallel remote applications, shells, builds, containers and independent nodes.
- Files on a node like local ones: **Files** opens its home folder in your file manager to drag, copy and move between this computer and the node, and every bound node sits in the sidebar of file dialogs, and every online one among the mounted volumes of your file manager (SFTP through GVFS, no extra service).
- Persistent Git workspaces, packages, language SDKs, media and filesystem tooling, AI coding tools and container volumes.
- Explicit package and tool updates with diagnostics and recovery paths.
- Local-only control plane, revocable trust and no mandatory public-facing service.

## 🧩 Support matrix

All rows describe intended support. Experimental entries must not be advertised as working until their integration tests pass. The measured status of every row, with its evidence, is in [docs/compatibility](docs/compatibility/README.md).

| Workload / environment | Target | Notes | Reference |
| --- | --- | --- | --- |
| SSH shell / terminal / TUI | Core | Local terminal emulator; tmux maintains PTYs and scrollback on the node | [tmux](https://github.com/tmux/tmux/wiki) |
| X11 GUI | Core | Xpra seamless mode; persistent virtual display | [Xpra seamless](https://xpra-org.github.io/xpra/Usage/Seamless.html) |
| Wayland GUI (node) | Experimental | Xpra experimental Wayland backend; compatibility verified per app | [Xpra seamless](https://xpra-org.github.io/xpra/Usage/Seamless.html) |
| Wayland desktop (client) | Core via XWayland; native integration later | Window placement and desktop icons depend on compositor | [Wayland](https://wayland.freedesktop.org/) |
| OpenGL / EGL | Conditional | Software rendering first; VirtualGL for tested GPU/driver combinations; native Wayland/EGL is a separate test target | [Xpra OpenGL](https://github.com/Xpra-org/xpra/blob/master/docs/Usage/OpenGL.md) |
| Complete remote desktop | Optional fallback | Xpra desktop session for applications unsuitable for seamless mode | [Xpra desktop](https://xpra-org.github.io/xpra/Usage/Desktop.html) |
| Python / Perl | Core | System interpreters, venv/pipx and cpanminus as appropriate | [Python](https://docs.python.org/3/) / [Perl](https://perldoc.perl.org/) |
| C# / VB.NET / F# | Core | .NET SDK, build/test/run; Linux-compatible workloads only | [.NET](https://learn.microsoft.com/en-us/dotnet/core/install/linux) |
| C / C++ | Core | GCC, Clang, CMake, Ninja, Make, GDB | [CMake](https://cmake.org/documentation/) |
| Rust | Core | rustup, Cargo, rustc, clippy, rustfmt | [Rust](https://www.rust-lang.org/tools/install) |
| Java / Kotlin | Core | OpenJDK, Kotlin, Gradle and Maven | [Kotlin](https://kotlinlang.org/docs/command-line.html) |
| JavaScript / TypeScript | Core | Node.js, npm; optional project-specific version manager | [Node.js](https://nodejs.org/) |
| VBA | Partial | LibreOffice macro compatibility, not full Microsoft Office VBA/COM | [VBA compatibility](https://help.libreoffice.org/latest/en-US/text/sbasic/shared/vbasupport.html) |
| Docker / Compose | Core | Persistent engine storage, volumes and build caches; no unauthenticated daemon socket | [Docker](https://docs.docker.com/engine/) |
| Codex / Claude Code / Antigravity CLI | Core | Vendor binaries on the drive, user-owned credentials, separate update commands | [Codex](https://github.com/openai/codex) / [Claude Code](https://code.claude.com/docs/en/overview) / [agy](https://antigravity.google/docs/cli-reference/) |

## 📦 Installation

**Project status: pre-release.** Everything below is implemented and tested in CI (unit tests, a container lab with real OpenSSH, Avahi, tmux and Xpra, and sticks booted in QEMU). Nightly builds are published as dated prereleases; there is no stable release yet, and the physical hardware matrix is still being filled in. Install from a checkout until the AUR packages exist:

```bash
git clone https://github.com/Hawkynt/WraithDock.git
WraithDock/install.sh
```

`install.sh` sets a client PC up completely and asks only for your sudo password. It:
- builds the packages from the checkout and installs the client and the stick creator;
- makes nodes on the network findable: it enables Avahi, puts `mdns_minimal` into nsswitch.conf, switches systemd-resolved's own mDNS responder off and opens mDNS in firewalld or ufw;
- starts the client's user service;
- on a tileWin desktop, installs the status widget for this computer and the bound nodes (`wraithdock widget`). On a desktop without cards of your own it places a compact card at the top right. Otherwise it prints the `desktop_widgets` line to add.

Afterwards *WraithDock Manager* and *WraithDock Stick Creator* are in the application menu, and `wraithdock`, `wraithdock-ui` and `wraithdock-stick` are in every terminal, with fish completions. Run it again to update. To install the packages by hand instead, run `makepkg -si` in `packaging/arch` and pick `wraithdock-stick`, `wraithdock-node` and/or `wraithdock-client`.

- **Node:** x86-64 PC, USB boot support, wired Ethernet or configured Wi-Fi, sufficient RAM for the chosen workload. UEFI first; legacy BIOS support follows. Use a quality USB 3.x SSD or high-end flash drive, preferably 128 GB or larger for the full development profile. ARM64 and arbitrary GPU hardware are not initial guarantees.
- **Client:** Arch Linux with a graphical session, OpenSSH, a local terminal emulator and a supported launcher integration. Other Linux distributions can follow without changing the protocols.
- **Stick:** install the `wraithdock-stick` package on an Arch machine and run the wizard. It asks for the stick's encryption passphrase, users and passwords, root policy, hostname, locale and Wi-Fi, workloads and tuning, then writes exactly one encrypted stick (this erases that device). Profiles without secrets can be saved and reused for the next stick. No generic node image is published; every stick has its own secrets and identity. A stick never installs onto or mounts internal disks.
- **Existing Arch host:** install the `wraithdock-node` package, initialize identity, enable node services and configure access. No reinstallation required.
- **Client package:** the `wraithdock-client` package enables a graphical-session user service and installs the launcher, CLI and display integration.

**Verifying a download:** every release file comes with a minisign signature, and `SHA256SUMS` lists them all. The public key is [`minisign.pub`](minisign.pub), also in the pinned "Release signing key" issue:

```sh
minisign -Vm wraithdock-<version>.tar.gz -P RWS7+k8O/Dd5RxJYAg0sOYlVI+p6urrJUT7HDRGLWpH34q36uAMEXLs1
```

### Why a writable image instead of a conventional live ISO?

Use a normal, fully installed Arch root filesystem on USB, prepared with `pacstrap` by the stick wizard. A read-only live ISO plus overlay introduces unnecessary package, container-storage and update complications. `archiso` remains useful as an optional bootstrap/rescue medium. See [Arch on removable media](https://wiki.archlinux.org/title/Install_Arch_Linux_on_a_removable_medium). And it is always fully encrypted, so a stick taken away from one of our nodes does not compromise our data.

## 🚀 Quick start

### Existing-technology proof of concept (available now)

On an existing Arch test node, install OpenSSH, Xpra, xterm and tmux. Enable SSH only on a trusted network, configure your key and verify the host key independently. Do not use a production machine or a disk you cannot afford to overwrite for image tests.

```bash
# On the node, as its normal development user after installing packages:
sudo pacman -Syu openssh xpra xterm tmux
sudo systemctl enable --now sshd
xpra seamless :100 --start-child=xterm --exit-with-client=no --exit-with-children=no
```

```bash
# On the Arch client, with an already configured SSH host alias named wd-test:
sudo pacman -Syu openssh xpra
xpra attach ssh://wd-test/100 --ssh=ssh
# In another local terminal:
ssh -t wd-test 'tmux new-session -A -s workspace'
```

Disconnect the Xpra client and SSH terminal, then repeat the client commands. The remote processes should remain alive, provided the remote user session and Xpra server survive logout. This is a manual upstream-based smoke test, not yet tested by WraithDock CI; it does not demonstrate WraithDock's offline overlays or discovery.

### Intended WraithDock workflow

1. Boot a WraithDock USB node. Its local console shows its name, network status, SSH host fingerprint and an expiring pairing code/QR when enrollment is enabled.
2. Open the client. Select a discovered node, inspect its advertised specs and explicitly bind it to this client using the code/QR and verified host identity.
3. A terminal shortcut and node application catalog are created. Use them, or the managed SSH alias, to launch work.
4. Disconnect the client or take the laptop elsewhere. Nodes keep running; disconnected windows become read-only stale views.
5. Return to a reachable network. The client renews credentials if necessary, reconnects and reconciles each remote session. No application is restarted merely because a connection was lost.

The intended CLI (examples are a design contract, not currently executable):

```bash
wraithdock discover
wraithdock bind forge.local
wraithdock add 192.168.0.131 --node forge   # mDNS does not reach it (another subnet)
wraithdock nodes
wraithdock terminal forge
wraithdock files forge
wraithdock run forge --gui -- firefox
wraithdock run forge --tui -- htop
wraithdock run forge --job -- dotnet build -c Release
wraithdock run forge --desktop -- xfce4-session   # a whole desktop, for programs that need one
wraithdock sessions forge
wraithdock disconnect forge
wraithdock reconnect forge
wraithdock stop forge <session-id>   # tui:main, display:100, or an app's id from `sessions`
wraithdock configure forge   # the stick wizard on the running node: workloads, passwords, ...
wraithdock unbind forge

# Ordinary OpenSSH remains available after enrollment:
ssh wd-forge
```

`disconnect` is local and non-destructive; `stop` deliberately terminates the selected remote workload; `unbind` removes local integration and attempts remote revocation, with an explicit pending-revocation status if offline. Local forgetting is not equivalent to remote revocation.

## 🖼️ Screenshots

Every image here is rendered by `wraithdock-ui --screenshot-demo=<scenario>:<file.png>`: the real
GTK window over a fixed demo backend (no network, no secrets), regenerated by `generate.yml` on
every branch push.

| Binding | Application catalog |
| --- | --- |
| ![Binding a discovered node: identity, the host-key fingerprint to compare with the node's console, and the pairing code or a photo of the QR code](docs/screenshots/binding.png) | ![The application catalog of one node: search, open as GUI or terminal app, and favourite for a launcher](docs/screenshots/catalog.png) |

| Sessions | Settings |
| --- | --- |
| ![Sessions on a node: apps, tmux terminals, Xpra displays and background jobs with hide, reattach and stop](docs/screenshots/sessions.png) | ![Settings: discovery, reconnect policy, launchers, certificate display, preview cache, updates and terminal](docs/screenshots/settings.png) |

A node's launcher, on the desktop and in the menu, opens its apps directly: type to narrow the
list, Enter starts the first match, and a small window says what is starting until its window
appears, or why it did not. The terminal is the first entry:

![A node's launcher: its apps with their icons, filtered as you type, the terminal first](docs/screenshots/picker.png)

Adding a node takes what its screen shows, its name or an address. A node met before (a pre-bound
stick, or one on another network) is recognised by its host key; a new one goes on to binding:

![Adding a node by its name or an address, as the node's screen shows them](docs/screenshots/add.png)

The other end of a binding is the node's own console, where `sudo wraithdock-node pair` shows the
host-key fingerprint, the one-time code and the same as a QR code (synthetic values here):

![The node console while pairing: host-key fingerprint, one-time code and QR code](docs/screenshots/console.png)

Remote windows outlive their connection. While a node is unreachable its windows stay where they
are with their last picture and one still box in the middle: which window, which node, when the
connection was lost, and that it reconnects by itself. Nothing in it spins or counts down. Input
is paused, never queued (`python -m wraithdock.relay.demo --screenshot-demo=<scenario>:<file.png>`, the relay's own
painting over a stand-in window):

![A remote editor window frozen during an outage: its last picture with a box in the middle naming the window and its node, when the connection was lost, and that it reconnects by itself](docs/screenshots/relay-disconnected.png)

After the reconnect the same windows are live again; a window whose display restarted meanwhile
is marked Ended instead of being mapped onto a new one, and after a reboot of this computer the
windows of a node that is still unreachable wait as placeholders:

![Three windows after a reconnect: one live again, one marked Ended because the display restarted, one grey placeholder after a client reboot](docs/screenshots/relay-reconciled.png)

The stick wizard (`wraithdock-stick`), from drive selection to the summary that wants the
drive's serial typed before it erases anything:

| Target stick | Security |
| --- | --- |
| ![Choosing the target: removable drives offered, the system disk listed with the reason it is refused](docs/screenshots/wizard-target.png) | ![The full-disk-encryption passphrase with strength check, diceware generator and root policy](docs/screenshots/wizard-security.png) |

| Workloads | Tuning |
| --- | --- |
| ![Workloads and individual packages, with the installed size checked against the stick](docs/screenshots/wizard-workloads.png) | ![Tuning presets and the swap, /tmp, CPU scheduler and kernel choices](docs/screenshots/wizard-tuning.png) |

Individual packages: every package with the workloads that chose it, unchecked to remove, plus
additions from the Arch repositories, the AUR, a Git URL or a PKGBUILD directory, which are built
on this machine in a clean chroot:

![The Individual packages tab: a search over the repositories and the AUR, the Git or PKGBUILD entry, and the package list with the user's additions and removal first, each with the workload that chose it](docs/screenshots/wizard-packages.png)

| Locale and network | Summary |
| --- | --- |
| ![Locale, keymap and timezone, and Wi-Fi networks with their keys imported from this machine](docs/screenshots/wizard-locale.png) | ![The summary before creation: everything chosen, secrets masked, and the serial confirmation](docs/screenshots/wizard-summary.png) |

The same wizard changes a node you have bound: **Configure…** in the node manager, or
`wraithdock configure forge`. It opens filled in with the node's current setup, without the target
and pairing pages. The summary lists exactly what Apply will do, and Apply runs only those steps,
live, through one `sudo` on the node. Workloads and packages, the development user's password,
password-free login and SSH keys, root, the disk passphrase and recovery key, remote unlock,
locale, keymap, time zone, Wi-Fi, tuning, the desktop session and nightly updates can all change.
Empty password fields keep what the node has. Changes that need a reboot or a new login are listed
afterwards. The hostname and the package snapshot belong to the stick itself and stay as they are.
When the change adds components built from source (AUR, Git, a PKGBUILD), the summary asks where to
build them: on this machine, with the packages sent to the node, or on the node itself. Either way
they are built in a clean chroot, as for a new stick.

A stick that is not running can be changed the same way. The target page marks a WraithDock stick
it finds, and **Change this stick instead…** (or `wraithdock-stick wizard --stick /dev/sdX`) opens
it with its passphrase instead of erasing it. Apply changes its system in a chroot under the
administrator prompt creation uses. What needs a running system, such as reloading Wi-Fi or
starting a service now, happens when it next boots. Its components built from source are always
built on this machine.

| Security on a node | Summary on a node |
| --- | --- |
| ![The security page on a bound node: the current passphrase, a new one only if it should change, root and remote unlock](docs/screenshots/wizard-node-security.png) | ![The summary on a bound node: each change in the order Apply runs it, and the password sudo asks for on the node](docs/screenshots/wizard-node-summary.png) |

Still to come, with the Relay (PRD-07): the disconnected window and the reconciliation after a
reconnect.

No screenshot-only fake UI, live credentials or network dependencies in the deterministic screenshot suite. A local launcher error is tested but does not require a separate image if it is only a trivial message box.

## ⚙️ Portable node image

Each stick is a GPT disk with an EFI System Partition and one LUKS2-encrypted root partition holding Btrfs (snapshots, compression, subvolumes). Only the bootloader, kernel and initramfs are plaintext. A generic initramfs must boot on different storage controllers and hardware; include appropriate firmware, microcode and USB storage drivers. Use filesystem UUIDs, a removable-media UEFI boot path and a disk-local boot configuration, without writing host NVRAM by default. Keep the kernel/initramfs and bootloader recoverable after updates. The boot menu (rEFInd) and the passphrase prompt (Plymouth) share one honeycomb look that stays legible on HiDPI screens and name the stick that is booting. Any other Arch PC can have the same look with `sudo wraithdock-stick boot-screens`: rEFInd goes into a folder and firmware entry of its own, finds the PC's kernels itself, and `--remove` takes it back. Secure Boot and legacy BIOS are separate compatibility work. The `wraithdock-stick` wizard creates each stick: it asks for the encryption passphrase, the root password (or a locked root), users and passwords, the hostname, locale and keyboard, Wi-Fi networks and passwords, workloads and tuning, and starts from the locale, keyboard and timezone of the computer it runs on (Wi-Fi it takes from there on request). A tuning page sets swap (none, zram, zram + an encrypted swapfile), zram size and compression, `/tmp` (tmpfs or disk), the CPU scheduler (EEVDF or a `sched_ext` scheduler), CPU governor, I/O scheduler and kernel flavour, each with a description and presets for typical workers; sizes are rules resolved on the current hardware at boot. See [specs/PRD-02](specs/PRD-02-node-image.md).

| Persistent location | Content |
| --- | --- |
| `/etc` and `/usr` | OS configuration, installed packages, system binaries |
| `/home/<user>` | Repositories, settings, SDKs, agent auth and caches |
| `/home/<user>/workspaces` | Default Git/project directory |
| `/var/lib/wraithdock` | Node UUID, enrollment state, protected signing material, session metadata |
| `/var/lib/docker` | Docker images, layers, named volumes and build cache |
| `/var/lib/pacman` | Package database |
| `/var/log` | Bounded diagnostic logs |

Keep `/run` and transient sockets in tmpfs; bound logs and package caches to reduce flash wear. Never use host swap, internal disks or hibernation partitions. The stick is partitioned to its full size at creation. The wizard operates only on the explicitly selected, re-verified removable device (or an image file for tests), refuses mounted/system disks, and provides dry-run diagnostics.

In tileWin, closing the lid turns off the display, locks the session and keeps the node running. By default (*zram + swapfile*, a quarter of the stick, at most 16 GiB) the power button and a battery at 5 % hibernate into the stick's encrypted swapfile, and the node updates itself every night, so a node nobody looks after for days neither loses its work nor falls behind. Size the swapfile for the RAM of the machine that will run the stick. Resume on the same machine using the same kernel. Shut down before moving the stick to another machine.

Stick creation generates a fresh node UUID, `/etc/machine-id`, SSH host keys, node user CA and node signing key, written only into the encrypted root; the creating client may pre-bind itself to the new node. Images are never distributed. The UUID and keys persist on the stick across reboots and hardware changes; a new IP/MAC address is not a new node. A copied initialized stick is a cloned identity and must be detected or explicitly reinitialized. No stick contains default passwords, AI tokens or a universal pairing secret.

Every stick is LUKS2-encrypted with its own passphrase. It is unlocked at the node's console, from any bound client over SSH in the initramfs (for headless PCs: `wraithdock unlock <node>` or *Unlock…* on a node shown as `locked`; the initramfs is rebuilt whenever a client is bound or revoked; it comes up on cable and on the Wi-Fi networks ticked for *Boot unlock* in the wizard, which go in as their derived WPA keys, readable by whoever holds the stick because the initramfs is not encrypted; the other networks stay on the encrypted disk only), or optionally by a TPM2 keyslot enrolled for a specific PC. The prompt types with the stick's keyboard layout and asks again after every wrong passphrase, pausing a little longer each time (up to a minute); it never gives up into an emergency shell, and `wraithdock unlock` says `rejected` when the node asks again. A client that unlocks with the passphrase can let the node give it a disk key of its own (`--remember`, ticked by default in the app): from then on that client unlocks the node by itself at every boot, and revoking the client wipes its keyslot. USB removal while running is not a supported disconnect operation. Use shutdown/eject and backups; a portable drive is still a single point of failure.

### Workloads and updates

Workloads are package manifests in the repository, chosen in the wizard like Visual Studio workloads, with recommended and optional components and size estimates. As in the Visual Studio Installer, a workload only preselects packages: an *Individual packages* tab lets you remove any of them and add any package from the Arch repositories, the AUR or your own Git/PKGBUILD sources, all preinstalled and prebuilt on the stick; components without an Arch package (AUR, Git, DKMS) are built at creation time. Use `pacman -Syu` for full Arch upgrades, never partial upgrades. The wizard can make the stick update itself every night (snapshot, full upgrade, agent updates; never a reboot). Selecting every workload installs all runtimes in the support matrix and every agent CLI. Version-specific SDKs remain selectable per project; use native package managers or supported vendor installers rather than a custom language manager.

| Workload | Contents |
| --- | --- |
| Core | Arch, firmware, network, SSH, Avahi, tmux, fish (the users' shell), fastfetch, htop, basic tools, WraithDock node (always) |
| Repositories | Git, Git LFS, Mercurial, Subversion, CVS; optional tig, git-filter-repo (selected by default) |
| Editors | Neovim, Vim, NotepadNext, Visual Studio Code; optional Emacs, Helix |
| Browsers | Firefox, Chromium, Google Chrome (Google's terms accepted in the wizard); optional Firefox Developer Edition, Tor Browser |
| Remote GUI apps | Xpra, virtual display, xterm, DBus, fonts, GTK/Qt runtime, Mesa, the failBrauwser file manager and the tanksManager task manager; optional GPU tooling, Thunar, Dolphin, Nautilus |
| Desktop session | Optional local session for PCs with a screen: tileWin, KDE Plasma, GNOME or Xfce |
| Languages | Python, Node/TypeScript, Rust, C/C++, .NET (side-by-side SDKs), Java/Kotlin, Perl, Go, embedded cross toolchains — each its own workload |
| Filesystems | CompressionWorkbench (`cwb`) for every archive, image and filesystem format it supports, plus tools and drivers for ext4, XFS, Btrfs, exFAT, NTFS, F2FS, UDF, SquashFS; optional ZFS, bcachefs, HFS+, APFS |
| Image / Documents | PNGCrushCS, ImageMagick, libvips, exiftool, PNG/JPEG optimisers, JXL/AVIF/HEIF/WebP; Ghostscript, poppler, qpdf, pandoc, optional TeX Live |
| Video / Audio | FFmpeg and codecs, mkvtoolnix, mediainfo, GStreamer, VA-API drivers; SoX, FLAC, LAME, Opus, Vorbis, WavPack |
| DOS / BASIC | PB-Compiler (`pbc`), DOSBox-X; optional DOSBox-staging, FreeDOS tools, QB64 |
| Archives | 7-Zip, zstd, xz, lz4, brotli, lzip, zip, cabextract |
| Office | LibreOffice with explicit VBA compatibility limitations |
| Containers | Docker Engine, Compose, Buildx on the `@docker` subvolume, no TCP socket; optional rootless mode, Podman |
| Virtual machines | QEMU/KVM, libvirt, virt-manager; optional VirtualBox and VMware Workstation |
| Windows apps | Wine, winetricks; optional Proton (umu-launcher), DXVK/VKD3D-Proton |
| Web server / Databases | nginx or Apache with PHP; SQLite, PostgreSQL, optional MariaDB, Redis — installed disabled, localhost-only when enabled |
| 3D | Blender, FreeCAD, OpenSCAD; optional PrusaSlicer, F3D, MeshLab |
| Reverse engineering | Ghidra (with headless `analyzeHeadless`), radare2, rizin with Cutter, jadx, CFR and Procyon for Java, ILSpy for .NET, binwalk, capstone, GDB, strace/ltrace, Polypiler; optional ImHex, RetDec, YARA, UPX |
| AI agents | Codex, Claude Code, GitHub Copilot CLI, Google Antigravity CLI (`agy`), opencode, each selectable |
| Local models | `wraithdock-node models`: pick a model that fits (Bonsai, Qwen4, Qwen3.8, GLM, DeepSeek, Inkling, Flint, …), quant and context (256k/512k/1M); downloaded on first use, served by llama.cpp for opencode, auto-tuned |

The Desktop session workload is independent of remote windows: a stick without it still serves single windows, and one with it still forwards them. Under the workload the wizard picks the default session (tileWin, KDE Plasma, GNOME or Xfce) and the display manager (SDDM, GDM or LightDM). Each session comes with what its own defaults open: tileWin with its terminal (`xfce4-terminal`), `btop` for its Task Manager and the tools its taskbar flyouts call, Plasma with Konsole. In the tileWin session a status widget (a tileWin code widget) sits on the desktop, top right, over the normal wallpaper. Its head is green when the node is online and says how a client finds it, or red with what to do when there is no network. Below it, each resource has a graph of the last two minutes, hour and day, with what btop would add: kernel vs user time and a bar per core, temperatures and clock, cache, zram and swap, disk read and write, network in vs out and the link speed. Below it, like Task Manager, are CPU, memory, the system disk, the network and every GPU with its video memory: each shows the current value and a graph of the last two minutes, the last hour and the last day, kept across restarts. More sessions can sit side by side via the packages tab, and any file manager goes with any session. tileWin is built from its upstream PKGBUILD at its newest release; failBrauwser, which has none, from one that ships with the stick tool (`wd:failbrauwser`), as does tanksManager (`wd:tanksmanager`).

Containers come in two modes. The default runs the system Docker daemon and puts the development user into the `docker` group. Anyone in that group can start a container that mounts `/` and so has root on the node, without a password. Rootless mode (`wraithdock-stick profile new --docker-rootless`, or the checkbox under Containers in the wizard) runs a daemon per user from `docker-rootless-extras`, with subordinate IDs and `DOCKER_HOST` set for every session. In that mode there is no system daemon and no `docker` group. Rootless mode has the usual limits: no ports below 1024 without extra configuration, and overlay storage and cgroup limits depend on the kernel. Neither mode opens a TCP socket.

Server workloads (Web server, Databases) are installed with their services disabled. Under each one the wizard offers "start at boot" per service (`start_services` in the profile). nginx, Apache and MariaDB are bound to 127.0.0.1 at creation; PostgreSQL, Valkey and PHP-FPM already listen only locally. nginx hands `*.php` to PHP-FPM. To reach a service from the client, use an SSH tunnel, or edit the listen line yourself to open it.

The wizard names each workload's hardware needs: virtual machines need VT-x/AMD-V, and Proton/DXVK need a Vulkan driver. Because the stick moves between PCs, the node checks again at every boot and reports anything missing in `wraithdock-node status`. A missing capability never stops the node from booting. Proprietary or non-free components (VMware Workstation, unrar, the AI agents workload) show their licence terms when selected and stay selected only after you accept them. Accepted terms are recorded in `accepted_licences`, and no default or preset selects such a component. Your own workloads are TOML manifests in `~/.config/wraithdock/workloads/`, shown in the wizard next to the built-in ones. A built-in workload of the same name takes precedence.

Resolve actual Arch package names at image build time and record a manifest with versions, sources and checksums where available. Provision vendor tools with documented, versioned sources; if redistribution is not permitted, stage an authenticated first-boot installer rather than shipping an unauthorized binary. The AI agents workload is not ready until the selected agents are installed and `--version` checks pass. Use user-local locations (e.g. `~/.local/bin`, user npm prefix) and persist their settings. Every selected workload also gives the agents an Agent Skill describing what it installed, and registers its MCP servers (Ghidra, Blender, Git) with each agent CLI at first boot. No vendor login or token is baked into the image; interactive enrollment happens on the node. Cloud AI calls require the node's Internet access and the user's vendor account.

| Agent | Install / update policy |
| --- | --- |
| `codex` | Official npm package `@openai/codex` in a user-owned prefix, or documented standalone installer; update using the selected channel |
| `claude` | Official native installer; vendor auto-update or explicit `claude update` |
| `agy` | Official Google Antigravity CLI installer; `agy update` |

`wraithdock update forge --agents` invokes vendor-supported update commands as the development user. `--system` uses the full Arch upgrade path with explicit administrator approval; `--all` combines them. Do not silently reboot, kill sessions, or execute untrusted update hooks. Stage updates and warn if the node or display server must restart. Record failures and preserve a recovery path. Ordinary package installation, cloning and builds are performed with ordinary commands in the node's terminal; privileged access is a deliberate enrollment policy, not an unauthenticated package RPC. Docker group membership/rootful socket access is root-equivalent; prefer rootless where workable.

## 🛡️ Discovery, enrollment and trust

### Discovery

Use Avahi / DNS-SD (`_wraithdock._tcp.local`, SSH port as service endpoint) with IPv4/IPv6 support. Publish a small versioned TXT record: node UUID, protocol/schema version, display name, OS/architecture, CPU model/core count, memory size, coarse GPU/storage capability and enrollment availability. Keep it bounded (prefer under approximately 1 KiB total), avoid personal data and allow discovery details to be disabled. Discovery is untrusted: these values are hints, not proof of identity. Confirm authoritative inventory only over authenticated SSH using `/etc/os-release`, `lscpu`, `/proc/meminfo`, `lsblk`, `lspci` and relevant GPU probes.

Discover LAN nodes without subnet scanning. Allow manual host entry and DNS/VPN addresses for routed networks where multicast is unavailable. Track known nodes independently from discovery; multicast absence alone is not proof of downtime. Use authenticated reachability checks and jittered backoff, triggered early on network/resume events. Reject a host-key mismatch; never silently replace a known key because a new address advertises the same UUID.

### Pairing

Default to physical-presence enrollment, not trust on first use and not a universal shared secret. The node console opens a short pairing window, showing its SSH host key fingerprint, a one-time cryptographically random code and a QR encoding endpoint, node UUID, SSH host public key and high-entropy enrollment token. A manual code should have adequate entropy (e.g. 12 random base32 characters) and the client must verify the full displayed fingerprint before sending it. QR scanners can be local cameras or an imported image; no external web service is needed. A deliberately enabled unattended bootstrap option may use a unique per-stick, high-entropy secret injected at imaging time and distributed out of band together with host-key verification. Never share a global image password.

Implement enrollment over a temporary restricted **OpenSSH** listener/account using a one-time password or keyboard-interactive credential and a forced enrollment command. No shell, PTY, agent/X11 forwarding, tunnels or arbitrary commands. Apply short expiry, attempt throttling, single-use atomic consumption and explicit local approval where configured. The pairing listener is closed outside enrollment windows. Use OpenSSH's existing credential entry mechanism rather than a home-grown cryptographic handshake. Do not pass codes in process arguments, log them or publish them in mDNS. The forced command accepts only bounded, validated enrollment data and invokes a narrowly scoped privileged signing helper. Verify account restrictions with adversarial tests before shipping. The actual OpenSSH/PAM integration is a design item, not implemented yet.

### OpenSSH credentials

Use actual OpenSSH user certificates (not TLS/X.509 certificates). Each node generates its own protected user CA. The client generates per-binding Ed25519 keys locally and sends public keys only. Store a durable enrollment/renewal key separately from the interactive login key; bind both to a client ID and authorized principal. The node returns an expiring signed user certificate using `ssh-keygen -s`, its verified host key and node metadata. Configure `TrustedUserCAKeys`, a restricted principals policy and revocation as appropriate. Never copy a node CA private key to clients.

Before reconnect, a dedicated SSH renewal account/forced command accepts only the existing enrollment key, checks the binding and issues a new certificate for its registered login key and authorized principal. No shell or forwarding through that account. The node should be able to renew a certificate even after it expires; an expired interactive cert must not force another physical pairing. Use bounded validity (90 days, so a node can be away for weeks), clock synchronization and early renewal (after half of it). Retry with explicit auth failure status if clocks or renewal fail. Do not grant the renewal key broad shell privileges. Revoking a binding removes renewal authorization and its login principal or revokes the relevant cert/key in a KRL; existing SSH sessions are not magically terminated and require a separate explicit termination action. Users deliberately granted root/admin rights can change node policy; this is a personal/trusted-node model, not hostile multi-tenant isolation.

The client stores keys in user-owned protected files or a supported key store/SSH agent; keep private keys encrypted where feasible with an unlocked agent, or require unlock after reboot. Unattended reconnect after client reboot requires an available credential source; no bypass of the user's key protection. Pin each node's verified host key under a stable `HostKeyAlias`, and keep WraithDock-owned SSH config and known-hosts files separate. Include the generated SSH config in the user's ordinary `~/.ssh/config` with explicit consent; never overwrite unrelated user entries.

Example generated alias (paths illustrative; generated values must be safely escaped):

```ssh-config
Host wd-forge
    HostName forge.local
    HostKeyAlias wraithdock-8e28d41a
    User dock
    IdentityFile ~/.local/share/wraithdock/keys/forge/login
    CertificateFile ~/.local/share/wraithdock/keys/forge/login-cert.pub
    UserKnownHostsFile ~/.local/share/wraithdock/known_hosts
    StrictHostKeyChecking yes
    IdentitiesOnly yes
    BatchMode yes
    ForwardAgent no
    ConnectTimeout 5
    ServerAliveInterval 5
    ServerAliveCountMax 3
```

The interactive identity is usable with regular `ssh`, Git-over-SSH connections to the node, SFTP and Xpra (`--ssh=ssh`). For transparently renewed manual SSH connections, the background client keeps the certificate current; optional `wraithdock ssh` renews on demand. Third-party Git hosting credentials are separate, user-managed and stored on the node. No automatic SSH agent forwarding or clipboard access to secrets by default. Xpra/TUI data stay inside SSH transport; no exposed X11/Xpra/Docker listener.

References: [OpenSSH sshd_config](https://man.openbsd.org/sshd_config), [ssh-keygen](https://man.openbsd.org/ssh-keygen), [DNS-SD RFC 6763](https://www.rfc-editor.org/rfc/rfc6763).

## 💻 Desktop and session lifecycle

### Node ownership

A bound client is authorized to access a persistent development account on a node. Use one workspace/session collection per node account initially. Session ownership resides on the node, not in the SSH login process. Use systemd user services (with explicit lingering where required), persistent tmux sessions, Xpra displays and user services/transient units for background jobs. Launch GUI applications through the persistent display's supported start mechanism, not an SSH-bound `DISPLAY` export. Start services explicitly and supervise infrastructure separately from application jobs; never restart an app automatically after it exits unless the user specifically enabled that policy. Xpra server options must not exit on last client, last window or child exit. Configure logind and cgroups so disconnect/logout do not tear down the persistent user manager.

### Desktop integration

The client uses XDG directories, `xdg-user-dir DESKTOP`, `.desktop` launchers and `~/.local/share/applications`. Each bound node gets a stable launcher keyed by UUID that opens its app picker (the terminal is its first entry), with cached hardware/OS data, themed or desaturated icon and the node name/status. `.desktop` entries are regenerated atomically; update the icons with appropriate desktop refresh mechanisms and preserve unrelated user files. Some desktops do not implement icons on the wallpaper; use the application menu or supported shell integration there. Do not make offline launchers unclickable: clicking one must show the precise last known error and retry option without creating a remote workload. Launcher executable receives only the stable local node ID; never interpolate untrusted mDNS names as shell commands.

| State | Launcher and window behavior |
| --- | --- |
| Discovered / unbound | Show in node manager; no trusted SSH alias or desktop launcher |
| Online / bound | Normal icon; terminal/catalog launch enabled |
| Connecting | Pending status; existing windows remain frozen until synchronization completes |
| Offline / unreachable | Grey icon; click opens diagnostic with last seen and retry; frozen windows display stale timestamp and error |
| Authentication / identity failure | Grey or warning state; specific reason, no insecure fallback, require appropriate recovery |
| Reachable / session ended | Node icon active; old window explicitly marked ended or closed after reconciliation; never imply recovery of a dead process |

On a tileWin desktop the manager shows the same status widget the nodes do. The client service installs it and, on a desktop without cards of the user's own, places a compact card once, top right (beside existing cards it adds none: add it in tileWin's settings as `code:wraithdock-status` with `mode compact`). The card lists this computer and every bound node: a dot for the state, and a line per resource with its current value and its last two minutes. Removing the card keeps it removed. A full card (`mode full`, the default) shows one machine, this computer unless `source <node>` in its settings, or the right-click menu, picks another; the card keeps that choice. Clicking a card opens tanksManager for the machine clicked: for a node `tanksmanager --remote wd-<node>`, its processes with their usage, CPU features and memory, which you can end or reprioritise there. Its graphs fill the available space. The labels beside usage show the CPU model, temperature and clock, installed RAM, swap and zram usage and capacity, system disk capacity, network link speed, and GPU vendor, model and VRAM. The GPU row prefers the discrete adapter with the most reported VRAM. Smaller cards leave out the additional lines below these labels before shrinking the text. A node's status is streamed over its SSH connection (`wraithdock-node desktop --follow`) only while a card shows it, about 20 KB a second. A node that is locked, offline or refusing this computer's key says so in place of its graphs. The node streams the status its own session draws, or samples itself while nobody is logged in on its screen.

Prefer native local terminals connected over SSH to named tmux sessions for shells/TUIs. A reconnecting local terminal bridge supervises the ssh process without terminating the terminal surface, blocks input when offline and reattaches to the same session. While the node is out of reach, the last picture turns grey under a box that says since when and why, in any terminal emulator. A GUI terminal rendered by Xpra is also supported. Use an opt-in embedded terminal (e.g. VTE) where a full desaturated terminal surface cannot be implemented using the configured external emulator. Remote application catalog uses authenticated `.desktop` discovery, icons and standard Exec expansion; launch through argv-aware helpers, not arbitrary shell evaluation. GUI apps retain remotely rendered widget styling; optionally synchronize GTK/Qt theme and fonts. What a program in such a terminal copies (Claude Code, tmux's own copy mode, anything using OSC 52) lands on the local clipboard, whatever the terminal emulator supports.

### GUI windows and reconnection

Use stock Xpra first for visible-window disappearance/reappearance. Implement WraithDock Relay as the smallest viable upstream-compatible extension or patch series to the Xpra **client**, not a new wire protocol. Establish extension boundaries against a pinned Xpra release before committing to a patch design. Xpra's ability to detach/reattach does not by itself guarantee that the same local window objects survive a broken transport.

- Keep each last valid frame and local window object where supported, and draw one still box in its middle: the window, the node, when the connection was lost (and why, when that says more), and that it reconnects by itself. No spinner, no countdown: a desktop with many waiting windows stays calm.
- Disable remote mouse/keyboard, clipboard writes, drops and remote resize/close effects while disconnected; permit local movement, minimization and explicit local dismissal. Do not queue or replay input. Release/reset stuck remote modifiers on reattachment where the backend permits it.
- Reconnect independently per node/display. Hold the offline overlay until a complete current frame and window metadata are synchronized; reconcile opened, closed, renamed and resized windows before interaction resumes.
- Key a window by authenticated node ID, server/display instance generation and an opaque backend window ID. Do not assume that XIDs or Xpra window IDs remain valid across server restarts. Add minimal upstream-compatible identity metadata only if tests prove it necessary. Never resurrect a stale window against an unrelated new process.
- Persist desired workspace attachments, geometry, monitor/workspace hints and known node metadata to the client store. After a client reboot, recreate windows for still-running remote applications. Optional on-disk cached previews are disabled by default (sensitive contents); show grey metadata-only placeholders on restart while a node is unreachable. If explicitly enabled, protect previews and bound disk usage. Exact compositor placement is best-effort on Wayland.
- Limit cached frame memory per node and globally; evict old pixels to metadata-only placeholders rather than exhausting the client. Clear cached data on unbind and close. Disconnect does not signal application termination.
- The node's own screen shows them too: in its graphical session `wraithdock-mirror` joins the shared display as one more Xpra client and opens a local terminal on each tmux session as it appears. Every bound manager and the node itself see and control the same windows and panes. The node's screen has the say over its hardware: closing a terminal window there ends that session for every viewer, and closing an app's window closes the app. Detaching (tmux prefix d) or disconnecting the local display client only leaves the view, which then stays closed until the session or the display starts anew.
- Closing an online remote window sends the ordinary close request. Provide separate **Hide locally** and **Stop remotely** actions; offline stop is not silently queued. Explicit manual detach suspends automatic reattachment until `reconnect` or user choice.

Connection state: `DISCOVERED -> BOUND -> CONNECTING -> SYNCHRONIZING -> ONLINE`; transport failures go to `OFFLINE -> CONNECTING` with bounded exponential backoff and jitter; authentication and host-key failures enter distinct blocked states. Detect server generation changes (Linux boot ID plus display instance identity), and mark dead sessions rather than fabricating continuity. Presence, SSH authentication and each display/session connection are independently tracked. An unavailable GUI backend must not make a working SSH shell appear offline.

### Restart and power-loss semantics

| Event | Expected behavior |
| --- | --- |
| Wi-Fi loss, route change, suspend of client | Remote workloads continue; client recovers after reachability returns |
| Client process crash or reboot | Node workloads survive; registry/desired attachments reload, live windows reconstructed |
| SSH connection dies | tmux, Xpra and managed jobs remain in node services |
| Xpra server crashes | Display clients may terminate; report lost display, do not claim transparent recovery |
| Node reboots, loses power or USB is removed | RAM/process state is lost; disk data survives only to the extent safely written; reconnect to new generation, offer explicit relaunch |
| User closes/stops remote application | Application ends normally; do not relaunch on reconnect |

No general process checkpoint/restore is promised. Optional explicit autostart of designated services after node reboot is distinct from restoring the state of arbitrary processes. A completed build, exited program, OOM kill or application crash is legitimate termination, not a reason to invent a replacement process.

## 🗺️ Roadmap

Each milestone ends in a demonstrable vertical slice. Keep stock implementations until a test demonstrates the need for custom code.

| Milestone | Deliverable | Exit criterion |
| --- | --- | --- |
| M0 — Transport spike | Stock SSH, tmux and Xpra on two Arch VMs | Disconnect, reconnect, client reboot: same remote PID, GUI state and terminal session |
| M1 — Portable node | Stick wizard: encryption, users, hostname, tuning, Core workload | Wizard-created encrypted stick boots in QEMU and on real PC; install package, clone/build, create container volume, reboot; data and identity persist |
| M2 — Discovery and binding | DNS-SD, pairing console, SSH certificate issuance/renewal, trust registry | Two nodes discovered; bind once; renew expired cert; reject spoofed identity and replay; manual `ssh` works |
| M3 — Desktop integration | Client manager, terminal links, application catalog, native terminal reconnect | Online/offline icons, meaningful click error, tmux reattach, simultaneous nodes, client restart |
| M4 — Relay | Persistent local window objects, stale-frame overlay and reconciliation | Real GUI window survives a lost link locally; changed/closed/new remote windows reconcile; no replayed input |
| M5 — Workload catalog | All toolchains, media/filesystem tools, desktop sessions, container volumes and three updatable agents | Compile/run smoke projects for each supported language, media conversions, container persistence, agent install/update/version checks |
| M6 — Compatibility | Wayland backend, OpenGL/VirtualGL, desktop adapters, power/reboot handling | Publish measured compatibility matrix; mark unsupported combinations honestly |

## 🧪 Testing

Use unit tests for state transitions, discovery parsing, SSH config rendering, enrollment expiry/replay, certificate lifecycle, launcher generation, argv handling, and registry migrations. Use integration tests with real OpenSSH, Avahi, tmux and Xpra, isolated networks, disposable VMs and temporary credentials. Use QEMU/OVMF to boot a stick image created by the release `wraithdock-stick`, including LUKS unlock and a no-internal-disk-write regression test against a separate sentinel disk. Include a physical hardware test matrix for boot, Wi-Fi, GPU and compositor behavior. CI may use fake clocks and deterministic inputs, but process-lifetime tests must use real processes.

Required acceptance cases:

- Unbound discovery does not create trusted SSH entries, grant shell access or launch workloads; an adversary spoofing the UUID and name cannot replace a trusted host key.
- Pairing code expires, cannot be reused, is rate-limited, and cannot grant a shell through the bootstrap account; no secret appears in logs or multicast records. Renewal accepts only a registered binding, and revocation survives reboot.
- Two different USB nodes have independent identities; changing a node IP/hardware does not change its binding. A copied initialized identity does not silently join as a second node.
- Launch a GUI counter, editor with unsaved text, TUI and long-running build. Disconnect for a simulated multi-hour gap, change remote windows while offline, reconnect: verify process IDs, counter state, unsaved text, tmux scrollback and build result. Freeze overlay has correct timestamp, disables input and never replays input after reconnect.
- Crash/restart the client and reboot it while nodes remain alive. Reattach automatically, including after certificate expiry and IP changes, when credentials are available. No duplicate applications. Preserve window placement where the compositor permits.
- Reboot the node while client is offline. Reconnect to the new generation, mark lost processes ended, preserve stored files, packages, Docker volumes and trust. Do not equate process recovery with disk recovery.
- Node link changes online/offline and handles click with the correct error. Unbind removes managed aliases and launchers but preserves unrelated user files. Offline unbind reports pending revocation.
- Verify a stick with every workload: Python, Perl, C#, VB.NET, F#, Rust, C, C++, Java, Kotlin, Node/TypeScript, a compatible LibreOffice macro, Docker/Compose and version probes for Codex, Claude Code and agy. Run an actual build per language, not just `--version`; avoid live vendor credentials in CI.
- Test real screenshot generation via production UI, stable demos and the template's branch generation workflow. No fake screenshot or live connection is required to exercise deterministic UI states.

## 🏗️ Architecture

```mermaid
flowchart LR
    subgraph Client[Arch Linux client]
        UI[Node manager / tray / launchers / CLI]
        C[Client user service]
        DB[(Local registry and credentials)]
        R[Relay: extended Xpra client]
        T[Local terminal / VTE bridge]
        UI --> C
        C <--> DB
        C --> R
        C --> T
    end
    subgraph Node[Portable Arch node]
        A[Avahi / DNS-SD]
        SSH[OpenSSH]
        N[Node service / restricted pairing helper]
        X[Xpra server and persistent display]
        M[tmux and systemd user jobs]
        D[(Writable USB root and home)]
        SSH --> N
        SSH --> X
        SSH --> M
        N --> D
        X --> D
        M --> D
    end
    A -. discovery hints .-> C
    C <-->|SSH exec / certificate renewal| SSH
    R <-->|Xpra over SSH| SSH
    T <-->|SSH PTY| SSH
    I[Stick wizard] -. creates .-> Node
```

Only two WraithDock-specific services need to be continuously running: the node service and the graphical-session client service. Relay is a local client extension instantiated per attached display, not a network relay. The stick wizard runs only when creating a stick. CLI/GUI are frontends over the client service, not separate registries. A restricted enrollment/signing helper is invoked on demand and is not a general privileged RPC daemon.

| Component | Responsibility | Reuse |
| --- | --- | --- |
| Stick | Wizard and CLI that create one encrypted node stick: workloads, users, identity, tuning, manifests | pacstrap, mkinitcpio, cryptsetup, rEFInd, Plymouth, btrfs-progs, makechrootpkg |
| Node | Inventory, DNS-SD, enrollment, certificate issuance and session metadata | Avahi, OpenSSH, ssh-keygen, systemd |
| Client | Known-node state, monitoring, GUI/CLI, certificate renewal, desktop shortcuts and launch supervision | GTK/PyGObject, OpenSSH, systemd user manager, XDG desktop entries |
| Relay | Frozen window buffers, blocked input, synchronization and local window mapping | Pinned Xpra client and its existing wire protocol |
| Terminal bridge | Maintain local terminal surface while reconnecting to a named server-side session | SSH, tmux, VTE or external emulator |

Use Python 3 for the thin node/client integration and GTK/PyGObject UI, following the Arch system Python version; use type annotations and small typed models. This keeps the core close to Xpra's Python implementation and avoids maintaining two UI runtimes. Shell scripts are appropriate for image assembly and package provisioning, not certificate policy or complex state machines. Use standard-library SQLite for atomic persistent client records and a local Unix socket or D-Bus for GUI/CLI communication. Use subprocess argument arrays and bounded/versioned JSON for node metadata over SSH exec. No new network daemon protocol or serialized application objects; standard SSH carries control traffic. No mandatory server database, broker, container orchestrator, web frontend or duplicated SSH implementation.

Repository layout (one monorepo):

```text
WraithDock/
  src/wraithdock/
    common/             # Typed records, schema and shared helpers
    node/               # Discovery, inventory, enrollment, session operations
    client/             # Registry, supervisor, GTK UI, launchers, CLI
    relay/              # Xpra adapter and minimal upstream-compatible patches
    stick/              # Stick wizard: configuration model, GTK pages, creation pipeline
  image/
    build/              # Stick assembly helpers and validation
    workloads/          # Workload manifests: Arch packages, AUR/Git builds, vendor tools
    rootfs/             # Systemd units and static node configuration
  packaging/arch/       # PKGBUILD(s) for node and client
  tests/                # Unit, integration, QEMU, compatibility and demo tests
  docs/screenshots/     # Generated production UI screenshots
  .github/workflows/    # Thin smoke, CI, generation, nightly, release, merge train
  pyproject.toml
  VERSION
  README.md
```

Use existing template CI conventions, but replace .NET-only build jobs with Python, Linux integration and image jobs. Keep C#/VB/F# SDKs inside the node image, not as dependencies of WraithDock itself. Put per-project scripts under the owning component; do not vendor the template's shared release/documentation scripts. Upstream generic Relay fixes where practical, and isolate version-specific patches behind a small adapter. Review Xpra's GPL licensing and vendor-tool redistribution conditions before packaging: the WraithDock original integration code follows the template's LGPL license; patched Xpra components retain their applicable upstream license, notices and corresponding source obligations.

## 🔌 Dependencies

| Dependency | Role |
| --- | --- |
| [Arch Linux](https://archlinux.org/) / [arch-install-scripts](https://gitlab.archlinux.org/archlinux/arch-install-scripts) | Node OS and image build tooling |
| [OpenSSH](https://www.openssh.com/) | SSH transport, host identity, login certificates, restricted enrollment and renewal |
| [Avahi](https://avahi.org/) | mDNS/DNS-SD service advertisement and discovery |
| [systemd](https://systemd.io/) | Node and client service lifecycles; independent user jobs |
| [Xpra](https://github.com/Xpra-org/xpra) | Persistent remote GUI sessions, window forwarding, codecs and clipboard |
| [tmux](https://github.com/tmux/tmux) | Persistent terminal PTYs, session state and scrollback |
| [PyGObject](https://pygobject.gnome.org/) / [GTK](https://www.gtk.org/) / [VTE](https://gitlab.gnome.org/GNOME/vte) | Thin native UI and optional persistent terminal surface |
| [freedesktop desktop entry specification](https://specifications.freedesktop.org/desktop-entry-spec/latest/) | Desktop/app launchers |
| [Mesa](https://mesa3d.org/) / [VirtualGL](https://virtualgl.org/) | Software and conditional GPU-backed rendering |
| [Docker](https://docs.docker.com/engine/) | Containers and build environment |
| [qrencode](https://fukuchi.org/works/qrencode/) | Pairing QR generation; use maintained decoding tools for scan support |
| [QEMU](https://www.qemu.org/) / OVMF | Boot and end-to-end testing |

Licences: the Xpra Relay is also under the GPL, and a stick is built from Arch packages under their own licences. [docs/licences.md](docs/licences.md) has the review, including the components that need your acceptance.

## ⚠️ Limitations

- Pre-release: CLI contracts may still change before 1.0, and physical hardware has been checked on fewer machines than the hardware matrix asks for. [docs/compatibility](docs/compatibility/README.md) says what has been measured.
- Client reboot is recoverable while the node stays alive; node power loss, USB removal, display-server crash or application crash can destroy process state. Stored files and identities are not equivalent to a RAM snapshot.
- Xpra's native Wayland server is experimental; OpenGL/EGL and GPU passthrough/acceleration depend on backend, drivers and application. XWayland/local desktop compatibility, exact window identity reuse and offline overlay integration require a real implementation spike. Do not promise arbitrary Vulkan, DRM/KMS or GPU workloads in the first release.
- Native GUI widget appearance comes from the remote toolkit and theme; desktop decoration, input and positioning are local where supported. Some Wayland compositors do not permit arbitrary global window placement or desktop icons.
- Full Microsoft Office VBA/COM, WinForms, WPF and other Windows-only APIs are not provided by a Linux .NET or LibreOffice install. An optional properly licensed Windows VM is a separate project scope.
- mDNS is usually limited to the local link. Across networks, configured DNS, manual addresses or a VPN are required; WraithDock does not promise NAT traversal, Internet reachability or discovery through isolated Wi-Fi clients.
- Automatic reconnection requires available SSH keys, valid/renewable credentials, suitable clock state and reachable node. An encrypted stick needs unlocking, by a client holding a disk key for it or by somebody typing the passphrase; an encrypted client key may need user interaction after reboot.
- A stick with every workload is large, write-intensive and hardware dependent. USB SSDs are recommended. Rolling Arch upgrades and third-party agent release channels require continued compatibility testing.
- AI coding tools are vendor software and depend on subscriptions, availability, Internet and licensing; WraithDock cannot guarantee offline inference or redistribute proprietary binaries without permission.

## 🛠️ Building

### Build interface

The standard entry points:

```bash
python -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest -m 'not (slow or end_to_end or os_integration or external_interop or polyglot_interop or performance)'
python -m pytest                                   # everything; the lab and QEMU tiers need Docker and KVM
python -m build
```

The stick tool writes one selected stick; an image file target exists for VM tests:

```bash
wraithdock-stick                                             # the wizard
sudo wraithdock-stick create --profile worker.wdstick.toml --device /dev/sdX
sudo wraithdock-stick create --profile test.wdstick.toml --image-file dist/test-node.img
```

Use Linux/Arch build runners or disposable Arch VMs/containers with the required privileges; never run destructive disk tests against runner host drives. Releases publish the Python packages, the relay source, `SHA256SUMS` and minisign signatures; no node image is published. Smoke runs the fast tier and static checks, the merge train the full battery, and `integration.yml` the container lab and the QEMU stick tests.

## 🤝 Contributing

Keep changes small, replaceable and testable. Prefer existing upstream functionality; justify any new daemon, protocol, privileged helper or dependency. Do not vendor a full remote desktop stack or implement cryptography. Separate a demonstrated upstream limitation from an architectural assumption; add a failing integration test before extending Xpra. Follow the repository template's contribution, working-branch and merge-train rules.

## 🆘 Getting Help

Open an [issue](https://github.com/Hawkynt/WraithDock/issues) with the node/client OS, WraithDock version, Xpra and SSH versions, display backend, compositor, GPU/driver where relevant, connection lifecycle and sanitized logs. Never attach credentials, pairing QR codes, private keys or cached window contents.

## ❤️ Support

If this project saves you time or money, consider supporting its development:

[![GitHub Sponsors](https://img.shields.io/badge/GitHub-Sponsor-EA4AAA?logo=githubsponsors)](https://github.com/sponsors/Hawkynt)
[![PayPal](https://img.shields.io/badge/PayPal-Donate-00457C?logo=paypal)](https://www.paypal.me/hawkynt)

## 📜 License

Licensed under LGPL-3.0-or-later — see [LICENSE](LICENSE).
