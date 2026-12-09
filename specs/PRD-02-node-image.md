# PRD-02 — Portable node image and image builder

**Status:** Draft · **Milestone:** M1 · **Source:** README "Installation", "Portable node image", "Why a writable image"

## Purpose

Produce a bootable, writable, optionally LUKS2-encrypted Arch Linux USB system. It boots on different x86-64 UEFI PCs, keeps its identity and data across reboots and hardware changes, and never touches the host's internal disks.

## Users and flows

1. **Personalized build (primary):** run `build-image` on an Arch machine. It asks for the encryption passphrase, username/passwords, locale/keymap/timezone and Wi-Fi networks, optionally copying them from the running system. It writes an image file, or flashes it to a verified removable device.
2. **Generic image:** download the signed release image, verify it, write it with `wraithdock-flash` or `dd`, and complete setup in the first-run wizard on the node console.
3. **Existing Arch host:** `pacman -U wraithdock-node` and `wraithdock-node init`. No image involved (PRD-03).

## Requirements — image layout and boot

| ID | Requirement |
| --- | --- |
| IMG-01 | **MUST** produce a raw GPT image: an ESP (FAT32, ≥ 512 MiB) and a root partition, compressed with zstd for release. |
| IMG-02 | **MUST** install a full Arch root via `pacstrap` from a profile manifest (PRD-08). It is not a live ISO with an overlay. |
| IMG-03 | **MUST** boot via the removable-media path `\EFI\BOOT\BOOTX64.EFI` (systemd-boot), without writing host NVRAM. |
| IMG-04 | **MUST** build a generic initramfs (mkinitcpio `fallback`-style, or `autodetect` removed) with USB storage, NVMe/AHCI/xHCI drivers, `sd-encrypt` and microcode for Intel and AMD. |
| IMG-05 | **MUST** reference filesystems by UUID only. |
| IMG-06 | **MUST** use Btrfs with zstd compression and subvolumes `@`, `@home`, `@docker`, `@log`, `@pkg`. ext4 is a documented fallback build option. |
| IMG-07 | **MUST** support LUKS2 on the root partition (`cryptsetup luksFormat --type luks2`, argon2id). The passphrase is entered on the node console at boot. |
| IMG-08 | **MUST** keep `/run` and sockets on tmpfs, cap the journal (`SystemMaxUse`), clean the pacman cache, and use `noatime`. |
| IMG-09 | **MUST NOT** activate host swap, hibernation partitions or internal disks. Mask the auto-mount of non-boot disks, using udev rules that tag only the boot disk. |
| IMG-10 | **MUST** keep a bootable fallback kernel entry after updates, with a pacman hook copying the kernel/initramfs into the ESP. |

## Requirements — builder safety

| ID | Requirement |
| --- | --- |
| IMG-11 | **MUST** write to an image file by default. A device target needs `--device /dev/sdX --i-understand-this-erases` plus an interactive confirmation that shows model, serial and size. |
| IMG-12 | **MUST** refuse devices that are mounted, non-removable (unless `--allow-fixed`), host-booted, part of a RAID/LVM, or the root disk. |
| IMG-13 | **MUST** offer `--dry-run`, which prints every partition/format/write operation without executing any. |
| IMG-14 | **MUST** read secrets (passphrases, Wi-Fi keys) from a TTY prompt or file descriptor. Never from argv or the environment, never logged. |
| IMG-15 | **MUST** offer importing locale, keymap, timezone and Wi-Fi profiles from the running system (NetworkManager or iwd), listing each item and confirming it individually. |
| IMG-16 | **MUST** emit a manifest (packages, versions, sources, checksums) and a build log without secrets. |
| IMG-17 | **SHOULD** be reproducible: same manifest and pinned Arch Archive date produce an identical package set. |

## Requirements — first boot and identity

| ID | Requirement |
| --- | --- |
| IMG-18 | **MUST** generate on first boot: node UUID, hostname (`wd-<adjective>-<noun>` default), fresh `/etc/machine-id`, SSH host keys, node user CA, node signing key. The distributable image contains none of these. |
| IMG-19 | **MUST** grow the root partition and filesystem (and LUKS container) to the device size on first boot, after checking that the device is the boot disk. |
| IMG-20 | **MUST** run the first-run wizard on the console for generic images: user, passwords, locale, network, optional in-place encryption (OQ-1). |
| IMG-21 | **MUST** detect a cloned initialized identity. Record the boot device's serial/WWN at init; on mismatch, block enrollment and renewal and show "moved or cloned" with two actions: *re-initialize identity* or *confirm move*. |
| IMG-22 | **MUST NOT** contain default passwords, universal pairing secrets, SSH keys or vendor tokens in any image. CI scans the image (PRD-09). |

## Acceptance criteria

- **AC-1** The image boots in QEMU/OVMF with a separate sentinel disk attached. The sentinel's checksum is unchanged after boot, first run, update and shutdown.
- **AC-2** Install a package, clone a repo, build, create a Docker volume, reboot: everything persists, and the node UUID and SSH host key are unchanged.
- **AC-3** The same stick booted on two different (virtual) hardware configs with different NICs/MACs keeps its UUID.
- **AC-4** `dd`-copy an initialized image and boot the copy: enrollment is blocked with the clone message.
- **AC-5** The builder rejects a mounted loop device, a fixed disk without `--allow-fixed`, and argv-passed secrets (tested).
- **AC-6** A LUKS2 image prompts for the passphrase and boots. The root partition shows no readable filesystem signature without it.
- **AC-7** *Manual:* boots on ≥ 3 physical PCs from different vendors (PRD-10 hardware matrix).

## Open questions

1. **Generic image plus encryption.** A downloadable image cannot be pre-encrypted with the user's key. Options: (a) the first-run wizard converts in place with `cryptsetup reencrypt --encrypt` (slow, needs space reserved at partition end); (b) the generic image is unencrypted and the docs push users to the builder; (c) the generic image ships only as a rescue/installer that runs the builder against a second stick. *Recommendation:* (c) for 1.0, as it has the fewest moving parts.
2. Bootloader: systemd-boot (simple, UEFI-only) vs GRUB (BIOS later). *Recommendation:* systemd-boot for 1.0.
3. Signing format for images: minisign vs GPG. Decide in PRD-09.
