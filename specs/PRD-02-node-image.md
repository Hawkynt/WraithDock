# PRD-02 — Stick builder (`wraithdock-stick`) and the portable node system

**Status:** Draft · **Milestone:** M1 · **Source:** README "Installation", "Portable node image", "Why a writable image"

## Purpose

One stick is one node. `wraithdock-stick` is a wizard that configures and creates exactly one encrypted USB stick. The stick's settings are fixed at creation: its own full-disk-encryption passphrase, users and passwords, root policy, pre-set hostname and selected workloads. You plug the finished stick into any x86-64 UEFI PC and power it on, and that PC becomes the node. The stick keeps its identity, data and tools across reboots and hardware changes, and never touches the host's internal disks.

No generic node image is published. Every stick is created locally, so no two sticks share a passphrase, key, password or identity.

## Users and flows

1. **Create a stick (primary).** Run `wraithdock-stick` on an Arch machine, usually the WraithDock client. Walk through the wizard, insert and select the stick, review the summary, create. Optionally pre-bind the creating machine as a client (TRUST-20), so the node is trusted and launchable on first boot.
2. **Create another like it.** Load a saved stick profile (workloads, locale, network, users with no secrets), change hostname and secrets, create. This works the way a Visual Studio `.vsconfig` is reused.
3. **Headless or batch creation.** `wraithdock-stick create --profile forge.wdstick.toml --device /dev/sdX` reads the secrets from TTY prompts or file descriptors.
4. **Existing Arch host.** `pacman -S wraithdock-node && wraithdock-node init`. No stick involved (PRD-03).

## Wizard pages

Any page already passed, and any later one whose predecessors are complete, opens with a click on its name in the sidebar. The window closes at any time except while a creation is running.

| # | Page | Content |
| --- | --- | --- |
| 1 | Profile | Start empty, from a saved profile, or from "this machine" (imports locale, keymap, timezone, Wi-Fi) |
| 2 | Target stick | Removable devices with model, serial, size and current partitions; refresh on hot-plug; fixed and system disks hidden |
| 3 | Identity | Hostname (pre-burned), display name, optional description/icon colour |
| 4 | Security | FDE passphrase (+ confirm, strength meter, diceware generator), optional LUKS recovery key, root password or locked root, TPM2 "remember machines" option, remote-unlock option |
| 5 | Users | Development user (required): name, password (empty for none), shell, sudo. Optional extra users. Optional SSH public keys to authorize |
| 6 | Locale & network | Country (sets language, keymap and timezone from the host's tzdata, glibc and systemd tables), language among the country's locales, keymap, timezone picked on a world map, NTP, Wi-Fi networks (imported or entered), wired defaults |
| 7 | Workloads · Individual packages | Two tabs, as in the Visual Studio Installer (PRD-08). **Workloads:** catalog with recommended and optional components, per-item size, running total against stick capacity. **Individual packages:** every package the workloads preselected, shown checked with the workload that brought it, plus search over the Arch repositories, the AUR and user-supplied Git/PKGBUILD sources to add or remove single packages |
| 8 | Tuning (advanced) | Swap, `/tmp`, zram, CPU scheduler, CPU governor, I/O scheduler, kernel flavour. Each option has a description, the recommended default and a "when to change this" hint; presets such as *Balanced*, *Build worker*, *Memory-hungry worker*, *Low-latency GUI* fill them in |
| 9 | Pairing | Pre-bind this client (default on when `wraithdock-client` runs for this user), certificate validity |
| 10 | Summary | Everything chosen, except secrets shown masked; size check; "Save profile…"; destructive-action confirmation: the device's model, serial and size, and the word `wipe` typed; the build tools this machine lacks, with "Install them now" |
| 11 | Create | Progress per phase (partition, encrypt, install, configure, identity, verify); cancellable until the device is wiped |
| 12 | Done | Hostname, SSH host key fingerprint, QR for binding other clients, recovery-key reminder, "Eject" |

## Requirements — stick layout and boot

| ID | Requirement |
| --- | --- |
| IMG-01 | **MUST** create a GPT layout on the selected stick: an ESP (FAT32, ≥ 512 MiB) and one LUKS2 partition holding the root filesystem. An `--image-file` target with the same layout exists for VM tests. |
| IMG-02 | **MUST** install a full Arch root with `pacstrap` from the selected workloads (PRD-08). It is not a live ISO with an overlay. |
| IMG-03 | **MUST** boot through the removable-media path `\EFI\BOOT\BOOTX64.EFI` (rEFInd, with `use_nvram false` and only its own entries), without writing host NVRAM. |
| IMG-04 | **MUST** build a generic initramfs (no `autodetect`) with USB storage, NVMe/AHCI/xHCI drivers, `sd-encrypt`, keyboard and keymap hooks, and Intel and AMD microcode. |
| IMG-05 | **MUST** reference filesystems and the LUKS container by UUID only. |
| IMG-06 | **MUST** use Btrfs inside LUKS, with zstd compression and subvolumes `@`, `@home`, `@docker`, `@log`, `@pkg`, `@snapshots`. |
| IMG-07 | **MUST** always encrypt the root (`cryptsetup luksFormat --type luks2 --pbkdf argon2id`). There is no unencrypted mode. Only the ESP (bootloader, kernel, initramfs) is plaintext. |
| IMG-08 | **MUST** keep `/run` and sockets on tmpfs, cap the journal (`SystemMaxUse`), clean the pacman cache and mount with `noatime`. |
| IMG-09 | **MUST NOT** activate host swap, hibernation partitions or internal disks. Mask the auto-mount of non-boot disks, using udev rules that tag only the boot stick. |
| IMG-10 | **MUST** keep a bootable fallback kernel entry after updates, with a pacman hook copying the kernel/initramfs into the ESP. |

## Requirements — builder safety

| ID | Requirement |
| --- | --- |
| IMG-11 | **MUST** write only to the stick selected in the wizard or given as `--device`. Before wiping, confirm by showing model, serial and size and having a confirmation typed (the wizard asks for `wipe`, the CLI for the serial), then check again that the serial still matches (guards against a swapped device). |
| IMG-12 | **MUST** refuse devices that are mounted, non-removable (unless `--allow-fixed`), host-booted, part of a RAID/LVM, or the root disk. |
| IMG-13 | **MUST** offer `--dry-run` and a summary-page "plan", which print every partition/format/write operation without executing any. |
| IMG-14 | **MUST** read secrets only from the wizard's password fields, a TTY prompt or a file descriptor. Never from argv, the environment, logs or saved profiles. Keep them in memory only and wipe them after use. |
| IMG-15 | **MUST** offer importing locale, keymap, timezone and Wi-Fi profiles from the running system (NetworkManager or iwd), listing each item and confirming it individually. A new stick starts from the running system's locale, keymap and timezone (US English and UTC only where it names none). Wi-Fi keys count as secrets (IMG-14). |
| IMG-16 | **MUST** write a manifest (packages, versions, sources, checksums) onto the stick (`/var/lib/wraithdock/manifest.json`), plus a secret-free creation record into the client registry when one exists. |
| IMG-17 | **SHOULD** be reproducible: the same profile and a pinned Arch Archive date produce the same package set. |
| IMG-34 | **MUST** build on an Arch Linux host for 1.0 (`pacstrap`). A non-Arch host is supported later through an Arch bootstrap container. |

## Requirements — identity, users and secrets

| ID | Requirement |
| --- | --- |
| IMG-18 | **MUST** generate the node identity at creation time, inside the build: node UUID, `/etc/machine-id`, SSH host keys, node user CA and node signing key. These are written only into the encrypted root. Afterwards the builder keeps no private node material (only the client's own binding keys, if pre-bound). |
| ~~IMG-19~~ | ~~Grow the root on first boot.~~ *Retired: the stick is partitioned to its full size at creation.* |
| ~~IMG-20~~ | ~~First-run wizard for generic images.~~ *Retired: there are no generic images; the wizard runs at creation time.* |
| IMG-21 | **MUST** detect a cloned stick. Record the stick's serial/WWN at creation; on mismatch, block enrollment and renewal and show "moved or cloned" with two actions: *re-initialize identity* or *confirm move*. |
| IMG-22 | **MUST NOT** contain default passwords, universal secrets or vendor tokens on any stick. The release pipeline scans a test-profile stick image (PRD-09). |
| IMG-23 | **MUST** provide the wizard (GTK, pages above) and an equivalent non-interactive CLI (`create --profile`). Both share one validated configuration model. |
| IMG-24 | **MUST** save and load stick profiles (`*.wdstick.toml`, versioned schema) containing workloads, locale, network names, users (no passwords), hostname pattern and options. Profiles never contain secrets. Loading a profile always asks for the secrets again. |
| IMG-25 | **MUST** require an FDE passphrase: entered twice, with a strength estimate (warn below the configured minimum, default 12 characters or a 5-word diceware phrase; refuse only an empty one, since a short one is the owner's choice) and an optional generated diceware passphrase. **SHOULD** offer a separate LUKS recovery key, shown once and printable. |
| IMG-26 | **MUST** let the user either set a root password or lock root (default: locked, with the development user in `wheel` with sudo). |
| IMG-27 | **MUST** create the development user (required) with a password, or with none when the owner leaves it empty (the profile records that choice, never a password), and optional extra users. Passwords are stored only as yescrypt hashes. Optional SSH public keys go into `authorized_keys`. Users log in to fish, which the local and the remote terminal then open; fish has `~/.local/bin` on its PATH, where the user's own installers put their programs. |
| IMG-28 | **MUST** set the hostname at creation: validated per RFC 1123 and warned about when a known node (client registry) already uses it. The default suggestion is `wd-<adjective>-<noun>`. |
| IMG-29 | **MUST** estimate the installed size from the selected workloads and refuse sticks smaller than estimate + 20 % headroom. Show the remaining free space. |
| IMG-30 | **SHOULD** offer pre-binding of the creating client (TRUST-20). |
| IMG-31 | **MAY** offer "remember machines" at first boot: enroll a TPM2-bound LUKS keyslot for the current PC (`systemd-cryptenroll --tpm2-device=auto`, PCR 7), so that PC unlocks without a passphrase. Other PCs still ask. List and remove these slots with `wraithdock-node machines`. |
| IMG-32 | **SHOULD** support remote unlock: an initramfs SSH server (tinyssh or dropbear) that accepts only bound client keys and runs `systemd-tty-ask-password-agent` as its only command. `wraithdock unlock <node>` sends the passphrase from the client, so headless PCs work; a client holding a disk key (TRUST-23) does so by itself at boot. On by default; every bound client may unlock (TRUST-21). |
| IMG-50 | **SHOULD** bring up Wi-Fi in the initramfs for remote unlock (IMG-32), on by default with it: `wpa_supplicant` joins the networks the owner ticked for it (**Boot unlock** beside each Wi-Fi network in the wizard, none by default, `/etc/wraithdock/boot-unlock-wifi` on the node) among those NetworkManager knows (autoconnect on, the secret stored in the connection); networkd asks for an address by MAC as on cable. The other networks stay on the encrypted root only. WPA-PSK goes in as the derived key (PBKDF2, IEEE 802.11i), never as the passphrase; SAE and open networks go in as they are; enterprise, WEP and agent-owned secrets stay out. The initramfs lies unencrypted on the ESP, so whoever holds the stick can read that key: the owner's choice. A change to the connections or to the ticks rebuilds the initramfs. |
| IMG-33 | **MUST** show the node hostname at the local unlock prompt, so the user knows which stick is asking: the themed prompt (IMG-44) on a screen, the plain console prompt on a serial console. |

## Requirements — tuning for the stick's role

The stick moves between PCs with different RAM and CPUs, so every setting is stored as a rule that is
resolved at boot on the current hardware (e.g. "zram = 50 % of RAM"), never as a value measured on
the machine that created the stick. The settings are part of the saved profile (IMG-24). They can be
changed later on the running node with `wraithdock-node tune`, which edits the same configuration
and says whether a reboot is needed.

| ID | Requirement |
| --- | --- |
| IMG-35 | **MUST** offer the tuning page with a description of each option, the recommended default, its trade-offs (flash wear, RAM use, latency, throughput) and the presets *Balanced* (default), *Build worker*, *Memory-hungry worker* and *Low-latency GUI*. A preset fills in the fields, which stay editable. The summary lists every value that differs from *Balanced*. |
| IMG-36 | **MUST** configure swap as one of: *none*; *zram only*; *zram + swapfile* (default: a node left alone for days hibernates instead of losing its work). The swapfile takes the size chosen, or by default (0) a quarter of the stick, 1 to 16 GiB. The swapfile lives inside the encrypted root on a no-CoW Btrfs subvolume `@swap` (`btrfs filesystem mkswapfile`), with size in GiB and lower priority than zram. The wizard warns about flash wear for swap on USB media. With a swapfile, the power button requests hibernation and the primary boot entry resumes from its offset on the stick's encrypted root device. Booting the previous kernel skips resume. Hibernation requires sufficient free swap and resume uses the same machine and kernel. The stick never uses host swap (IMG-09). |
| IMG-37 | **MUST** configure zram via `zram-generator`: on/off, size as a fraction of RAM with an optional cap (default `min(ram / 2, 8 GiB)`), compression algorithm (`zstd` default, `lz4`, `lzo-rle`) and swap priority. **SHOULD** offer `vm.swappiness` and `vm.page-cluster` with zram-appropriate defaults (e.g. 180 and 0), each with its own explanation. |
| IMG-38 | **MUST** configure `/tmp` as tmpfs (default) with a size limit as a fraction of RAM (default 50 %), or as on-disk `/tmp` cleaned at boot (for workloads with large temporary files). The wizard explains that tmpfs contents count against RAM and swap. |
| IMG-39 | **MUST** configure the CPU scheduler: the kernel default (EEVDF, recommended), or a `sched_ext` scheduler from `scx-scheds` (e.g. `scx_lavd` for interactive/latency, `scx_bpfland` for desktop responsiveness, `scx_rusty` for throughput-oriented build workers), started by its service with a fallback to the kernel default when it fails to load. Each choice carries a description and the kernel requirement (sched_ext needs a kernel built with it; the wizard checks the selected kernel flavour). |
| IMG-40 | **SHOULD** configure the CPU frequency governor (`schedutil` default, `performance`, `powersave`) and the I/O scheduler of the boot stick (`mq-deadline` default for USB, `bfq`, `kyber`, `none`), applied by udev rules and resolved per device at boot. |
| IMG-41 | **SHOULD** offer the kernel flavour (`linux` default, `linux-lts` for stability, `linux-zen` for desktop latency). The fallback boot entry (IMG-10) always uses the same flavour plus its fallback initramfs. |
| IMG-42 | **MUST** validate combinations and explain any conflict instead of silently fixing it (e.g. a sched_ext scheduler with a kernel lacking sched_ext; swapfile size larger than the free space estimate; tmpfs `/tmp` with zram off on a small-RAM preset). |
| IMG-43 | **MUST** give the graphical login and sessions the keyboard of the console keymap: the X11 layout systemd's `kbd-model-map` pairs with it (the table `localectl` converts with) in `/etc/X11/xorg.conf.d/00-keyboard.conf` for Xorg and localed, and as `XKB_DEFAULT_*` in `/etc/environment.d` for wlroots compositors, with US as a second layout switched by Alt+Shift. |
| IMG-44 | **SHOULD** give the boot menu and the unlock prompt one look that stays legible on HiDPI screens: rEFInd's graphical menu (which doubles icons and text above 1920 pixels) and a Plymouth script theme sized from the screen, both drawn as a honeycomb from artwork generated at build time. |
| IMG-51 | **MAY** put the same boot screens on a PC that is no stick: `wraithdock-stick boot-screens` (root) installs rEFInd with the honeycomb theme in an ESP folder of its own (`EFI/wraithdock`) and a firmware entry of its own, first in the boot order, and makes the Plymouth theme the default. rEFInd finds the PC's kernels and unified kernel images by itself and starts the last one booted; plain kernels beside it start with the options of the running boot (`refind_linux.conf`, written unless the owner has one); every other firmware entry, loader and kernel stays as it was, so the old way still boots. `--remove` takes it back. |
| IMG-45 | **SHOULD** open the wizard on a bound node (the manager's **Configure…**, `wraithdock configure <node>`) filled from the node's own profile: kept at `/etc/wraithdock/profile.wdstick.toml` from creation (no secrets) and read back from the system's files on nodes made before. The target and pairing pages are left out; the hostname, the package snapshot and rootless Docker are shown but stay as the stick made them. |
| IMG-46 | **MUST** change a node by the difference only, taken against the profile the wizard was opened with rather than whatever the node holds when Apply runs, so a value the wizard could not see is never changed. The summary lists every step. Apply runs `wraithdock-node config apply` under one `sudo`; the password, the passphrases, the user and root passwords and Wi-Fi keys reach it only on stdin. The node keeps its profile and manifest current, says which changes wait for a reboot or a login, never stops the running display manager, and refuses, with the reason, a change only a new stick can make. Components built from source are built in a clean chroot (PROF-16), on the builder with the packages sent in the request or on the node itself, as the summary asks. |
| IMG-47 | **SHOULD** apply the same change to an existing stick on the builder: unlocked with its passphrase, its system changed in a chroot, without the steps that need a running system. Its components built from source are always built on the builder. |
| IMG-48 | **MUST** keep asking at the local unlock prompt until the passphrase opens the disk, pausing longer after each wrong one (1 s, doubling, at most a minute), never giving up into emergency mode; the root device waits without a time limit. The prompt types with the console keymap's keyboard: `vconsole.conf` carries the X11 layout (`XKBLAYOUT`, `XKBMODEL`, `XKBVARIANT`, `XKBOPTIONS`) Plymouth reads, beside `KEYMAP`. `wraithdock unlock` says `unlocked` only when the node leaves its initramfs, and `rejected` when it asks again. |
| IMG-49 | **MUST** keep a node running when the laptop lid closes. The default tileWin session turns off the panel and locks the session, leaving any docked external display on. |
| IMG-52 | **MUST**, with a swapfile, hibernate a node on battery before the battery runs out: UPower acts at 5 % (`CriticalPowerAction=Hibernate`, warnings at 15 % and 8 %), so its sessions continue at the next start. |

## Acceptance criteria

- **AC-1** A test-profile stick image boots in QEMU/OVMF with a separate sentinel disk attached. The sentinel's checksum is unchanged after unlock, boot, update and shutdown.
- **AC-2** Install a package, clone a repo, build, create a Docker volume, reboot: everything persists, and the node UUID and SSH host key are unchanged.
- **AC-3** The same stick booted on two different (virtual) hardware configs with different NICs/MACs keeps its UUID and hostname.
- **AC-4** `dd`-copy a created stick image and boot the copy: enrollment is blocked with the clone message.
- **AC-5** The builder rejects a mounted loop device, a fixed disk without `--allow-fixed`, a serial change between confirmation and wipe, and argv-passed secrets (tested).
- **AC-6** The root partition has no readable filesystem signature without the passphrase. A wrong passphrase does not boot. The ESP contains no secrets (scan).
- **AC-7** A saved profile contains no passphrase, password hash, Wi-Fi key or private key (scan). Loading it and creating a second stick yields a different UUID, host key and CA.
- **AC-8** Two sticks created from the same profile with different hostnames and passphrases both boot. Each passphrase unlocks only its own stick.
- **AC-9** Remote unlock (if IMG-32 is implemented): a pre-bound client unlocks a headless QEMU node, and any other key is refused.
- **AC-9b** Over Wi-Fi only (IMG-50), a bound client unlocks a real node; the initramfs holds the derived WPA key and not the passphrase.
- **AC-10** *Manual:* boots on ≥ 3 physical PCs from different vendors (PRD-10 hardware matrix).
- **AC-11** In QEMU with 2 GiB and then 16 GiB RAM, the same stick resolves zram and tmpfs sizes from its rules (e.g. 1 GiB vs 8 GiB zram for `min(ram/2, 8 GiB)`). `swapon --show`, `findmnt /tmp` and `zramctl` match the profile.
- **AC-12** The swapfile is inside the LUKS container (no swap signature readable on the raw device), on `@swap` with no-CoW, and has lower priority than zram.
- **AC-13** A profile with a `sched_ext` scheduler boots with it active (`/sys/kernel/sched_ext/state` is `enabled`). When the scheduler fails to load, the node falls back to EEVDF and reports it in `wraithdock-node status`.
- **AC-14** `wraithdock-node tune` changes zram size and the scheduler on a running node and reports whether a reboot is needed. The change persists across reboots.

## Open questions

1. Remote unlock needs the client to find the node before the OS is up, when mDNS is not available. Options: the initramfs announces via mDNS (`avahi` in initramfs is heavy); the client tries the last known IPs plus DHCP-hostname DNS; or the stick sends a broadcast "unlock me" beacon. *Recommendation:* last known address + hostname lookup for 1.0.
2. Bootloader: systemd-boot (simple, UEFI-only) vs GRUB (BIOS later). *Decided:* rEFInd, UEFI-only like systemd-boot, because it can be themed and scales on HiDPI screens (IMG-44).
3. Secure Boot with a per-stick signing key (sbctl) would protect the plaintext ESP from tampering, but needs the key enrolled in every PC's firmware. Post-1.0.
