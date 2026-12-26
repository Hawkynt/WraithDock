# Hardware matrix

Sticks created by `wraithdock-stick` on physical media, and where they were booted (PRD-10
TEST-07, PRD-02 AC-10). Every row is a dated manual record. The 1.0 release needs at least three
physical PCs from different vendors booted with sticks from the release candidate (CHECKLIST 2.15,
8.7). QEMU rows show the stick on the real medium, not the PC.

| Machine | Firmware | Boot result | Wi-Fi | GPU | Compositor | Tester | Date | WraithDock |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| QEMU 11.1 q35 + KVM on the builder, the real stick attached over USB (read-only, writes to a snapshot) | OVMF (edk2), UEFI | systemd-boot menu (`wd-hawk-test (linux)`), kernel and initramfs up to the LUKS passphrase prompt; not unlocked | n/a | n/a (no display) | n/a | Hawkynt | 2026-12-10 | 0.1.0, branch `37-node-trust` |
| MSI GT70 2PC (laptop), i7-4800MQ, 32 GB, stick `de5129` | American Megatrends E1763IMS.50S (2014-02-05), UEFI, Secure Boot off | rEFInd menu, themed passphrase prompt, unlocked at the keyboard; node online and bound, terminals, remote apps, the status widget and nightly updates (2026-12-26: 220 packages, no restart) in daily use. Remote unlock over Wi-Fi first failed at boot (wpa_supplicant exited, fixed in #279) and is untested since. Hibernation configured (resume from the root mapper) | Qualcomm Atheros AR9462 (Killer Wireless-N 1202, `ath9k`): works, also the only network in use | Intel HD 4600 (`i915`) drives the screen: works. GeForce GTX 870M (Kepler, `nouveau`, no screen): graphics-engine timeouts from the first seconds of every boot, two hard freezes (2026-12-22, 2026-12-23); `nouveau.runpm=0` set, not yet booted with it | tileWin | Hawkynt | 2026-12-26 | 0.1.0, `main` `75030c4` |
| Dell OptiPlex Micro Plus 7010 (desktop), i5-13500T, 16 GB, stick `claudette` | Dell 1.30.0 (2025-09-04), UEFI, Secure Boot off | rEFInd menu, themed passphrase prompt, unlocked; node online and bound, in daily use since 2026-12-14 without a restart: terminals, remote apps, file dialogs, the status widget, the remote process view, nightly updates (2026-12-26: 221 packages, no restart). Created with `noresume`; resume added to its boot entry on 2026-12-23, not yet booted with it | none (Intel I219-LM Ethernet, `e1000e`: works) | Intel UHD 770 (`i915`): works | tileWin | Hawkynt | 2026-12-26 | 0.1.0, `main` `75030c4` |

## Stick creation records

| Medium | Builder | Command | Result | Tester | Date |
| --- | --- | --- | --- | --- | --- |
| Samsung SSD 850 EVO M.2 1 TB in a USB enclosure (`/dev/sda`, reports itself non-removable) | Arch Linux, kernel 7.2.10 | `wraithdock-stick create --profile … --device /dev/sda`, workloads core + remote-gui | created `wd-hawk-test`: ESP `WDESP` (vfat) and LUKS2 `wraithdock`; the closing `eject` was refused by the enclosure ("Auswerfen nicht möglich") and the creation still succeeded | Hawkynt | 2026-12-09 |

## Nodes installed from the package

Not a stick: the node packages installed on a PC's own Arch Linux (`pacman -U`, then
`wraithdock-node init` and a bind). They show the node on that hardware, not the stick's boot.

| Machine | Firmware | Result | Wi-Fi | GPU | Compositor | Tester | Date | WraithDock |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Dell Precision 7760 (laptop), i9-11950H, 128 GB, `archbtw2`, kernel 7.3.9-tilewin1 | Dell 1.37.1 (2024-12-13), UEFI, Secure Boot off | made a node remotely without a restart and bound; terminals, the node's own screen, the status widget, nightly updates (2026-12-26: 26 packages, no restart). Its disk unlock is the older `encrypt` hook: no remote unlock. The PC boot screens (rEFInd, Plymouth) installed 2026-12-23, not yet booted | Intel AX210 Wi-Fi 6E (`iwlwifi`): works, the only network in use | Intel UHD (TGL GT1, `i915`, Mesa 26.3.3, OpenGL 4.6): works; RTX A5000 Mobile on NVIDIA's own driver (`nvidia`), not tested with WraithDock | tileWin | Hawkynt | 2026-12-26 | 0.1.0, `main` `75030c4` |

## Physical PCs

Two vendors so far (MSI, Dell), neither stick from a release candidate: CHECKLIST 2.15 and 8.7
stay open. For each PC: boot the stick, unlock it, check `wraithdock-node status`, Wi-Fi
(if the stick has a network), the GPU (`glxinfo -B`, `vglrun -d /dev/dri/card0 glxinfo -B`), and
bind a client; then add a row above.
