# Hardware matrix

Sticks created by `wraithdock-stick` on physical media, and where they were booted (PRD-10
TEST-07, PRD-02 AC-10). Every row is a dated manual record. The 1.0 release needs at least three
physical PCs from different vendors booted with sticks from the release candidate (CHECKLIST 2.15,
8.7). QEMU rows show the stick on the real medium, not the PC.

| Machine | Firmware | Boot result | Wi-Fi | GPU | Compositor | Tester | Date | WraithDock |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| QEMU 11.1 q35 + KVM on the builder, the real stick attached over USB (read-only, writes to a snapshot) | OVMF (edk2), UEFI | systemd-boot menu (`wd-hawk-test (linux)`), kernel and initramfs up to the LUKS passphrase prompt; not unlocked | n/a | n/a (no display) | n/a | Hawkynt | 2026-12-10 | 0.1.0, branch `37-node-trust` |

## Stick creation records

| Medium | Builder | Command | Result | Tester | Date |
| --- | --- | --- | --- | --- | --- |
| Samsung SSD 850 EVO M.2 1 TB in a USB enclosure (`/dev/sda`, reports itself non-removable) | Arch Linux, kernel 7.2.10 | `wraithdock-stick create --profile … --device /dev/sda`, workloads core + remote-gui | created `wd-hawk-test`: ESP `WDESP` (vfat) and LUKS2 `wraithdock`; the closing `eject` was refused by the enclosure ("Auswerfen nicht möglich") and the creation still succeeded | Hawkynt | 2026-12-09 |

## Physical PCs

None recorded yet. For each PC: boot the stick, unlock it, check `wraithdock-node status`, Wi-Fi
(if the stick has a network), the GPU (`glxinfo -B`, `vglrun -d /dev/dri/card0 glxinfo -B`), and
bind a client; then add a row above.
