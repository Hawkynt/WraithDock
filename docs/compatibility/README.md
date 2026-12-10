# Compatibility

What has been checked, on what, and where the evidence is (PRD-11 CMP-06). The status vocabulary:

- **Works**: passes its automated test or a dated manual check; the evidence column links it.
- **Partial**: works with stated limits.
- **Experimental**: not advertised as working; trials only.
- **Broken**: known not to work.
- **Untested**: no evidence yet.

`tests/test_compatibility.py` keeps this page and the README's support matrix in step: every row
there is a row here, and an Experimental or Broken row here is labelled that way there.

## Workloads and environments

| Workload / environment | Status | Version | Date | Evidence |
| --- | --- | --- | --- | --- |
| SSH shell / terminal / TUI | Works | OpenSSH, tmux (Arch) | 2026-12-10 | [48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_transport_spike.py`, `test_client_lab.py` (container lab) |
| X11 GUI | Works | Xpra 6.4.4 (Arch) | 2026-12-10 | [48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_relay_lab.py`, `test_lab.py` (container lab) |
| Wayland GUI (node) | Experimental | Xpra 6.4.4 (Arch) | 2026-12-09 | `xpra start --backend=wayland` exists, but Arch's `xpra` package ships no `xpra/wayland/compositor` module (`pacman -Fl xpra`), so the backend cannot start from it. `test_wayland_trial.py` records each trial in `wayland-trial.json` |
| Wayland desktop (client) | Works | Xwayland 24.1.15 | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): the relay through XWayland on GNOME, KDE Plasma and Sway; per desktop below |
| OpenGL / EGL | Works | Mesa 26.3.1, VirtualGL 3.1.5 | 2026-12-10 | [2026-12-10 record](https://github.com/Hawkynt/WraithDock/blob/main/docs/compatibility/evidence/gl-2026-12-10.md): llvmpipe on the Xpra display, VirtualGL on NVIDIA and Intel; per configuration below |
| Complete remote desktop | Works | Xpra 6.4.4 (Arch) | 2026-12-10 | [48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_desktop_lab.py` (`xpra start-desktop`) |
| Python / Perl | Works | Arch packages | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_workloads_e2e.py` on a stick booted in QEMU |
| C# / VB.NET / F# | Works | .NET SDK (Arch) | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_workloads_e2e.py`, C#, VB.NET and F# projects |
| C / C++ | Works | GCC, Clang, CMake (Arch) | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_workloads_e2e.py` |
| Rust | Works | rustup stable | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_workloads_e2e.py` |
| Java / Kotlin | Works | OpenJDK, Kotlin (Arch) | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_workloads_e2e.py` |
| JavaScript / TypeScript | Works | Node.js, TypeScript (Arch) | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_workloads_e2e.py` |
| VBA | Partial | | | LibreOffice runs Basic and part of VBA; Office's VBA/COM object model is not available |
| Docker / Compose | Works | Docker, Compose (Arch) | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): `test_workloads_e2e.py`, a Compose volume that survives a reboot |
| Codex / Claude Code / Antigravity CLI | Works | vendor installers | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171): each CLI installs at first boot and answers `--version`; vendor sign-in is the user's and not exercised |

## Client desktops (CMP-01)

Window placement, desktop icons, tray and frozen-window rendering, per desktop.

| Desktop | Status | Version | Date | Evidence |
| --- | --- | --- | --- | --- |
| GNOME (Wayland) | Partial | GNOME Shell 51.2 | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171), `desktop-gnome.json`: placement, launchers and reconnection work through XWayland; no tray without the AppIndicator extension; headless GNOME takes no synthetic input and never repaints a GTK3 window for X capture, so clicks and the frozen picture are not checked there |
| KDE Plasma (Wayland) | Works | Plasma 6.8.4, KWin 6.8.4 | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171), `desktop-kde-wayland.json`: placement, launchers, tray icon registered, frozen picture dimmed; reconnection checked from the node (KWin routes synthetic input through libei) |
| KDE Plasma (X11) | Broken | Plasma 6.8.4 | 2026-12-10 | Plasma 6.8 ships no X11 session (no `kwin_x11`); use the Wayland session |
| Sway | Works | Sway 1.12 | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171), `desktop-sway.json`: placement, launchers, frozen picture dimmed, clicks after reconnection; the tray needs a bar that hosts StatusNotifierItems |
| Xfce (X11) | Works | Xfce 4.20 | 2026-12-10 | [run 48503226171](https://github.com/Hawkynt/WraithDock/actions/runs/48503226171), `desktop-xfce.json`: placement, launchers, tray icon registered, frozen picture dimmed, clicks after reconnection |

Ubuntu's AppArmor profiles for `ssh` and `ssh-keyscan` (seen on the Ubuntu 26.04 CI runners,
2026-12-10) deny those tools the Avahi socket, so their own lookup of a `.local` name fails with
"Temporary failure in name resolution". `wraithdock bind <name>` avoids it by binding through the
address discovery reported; plain `ssh <node>.local` on such a client needs the node's address,
or the profile adjusted.

## GPU and OpenGL (CMP-02)

| Configuration | Status | Driver | Date | Evidence |
| --- | --- | --- | --- | --- |
| llvmpipe (software) | Works | Mesa 26.3.1 (LLVM 23.1.5) | 2026-12-10 | [2026-12-10 record](https://github.com/Hawkynt/WraithDock/blob/main/docs/compatibility/evidence/gl-2026-12-10.md); `test_gl_lab.py::test_llvmpipe_renders_on_the_xpra_display` in the container lab |
| VirtualGL, NVIDIA | Works | VirtualGL 3.1.5, NVIDIA 615.78.08 (RTX A5000 Laptop) | 2026-12-10 | [2026-12-10 record](https://github.com/Hawkynt/WraithDock/blob/main/docs/compatibility/evidence/gl-2026-12-10.md) |
| VirtualGL, AMD or Intel | Works | VirtualGL 3.1.5, Mesa 26.3.1 (Intel UHD, TGL GT1) | 2026-12-10 | [2026-12-10 record](https://github.com/Hawkynt/WraithDock/blob/main/docs/compatibility/evidence/gl-2026-12-10.md) |

`vglrun -d` takes the card node (`/dev/dri/card0`) or `egl0`; a render node (`renderD128`) is
refused as "Invalid EGL device".

GPU passthrough, Vulkan and DRM/KMS workloads are not supported in 1.0 (CMP-07).

## Restart and power-loss semantics (CMP-05)

Each row of the README table and the tests that check it automatically. Suspend is simulated by
freezing every client process (`docker pause`) past the SSH keepalive. A physical laptop's
suspend is recorded manually in the hardware matrix.

| Event | Tests |
| --- | --- |
| Wi-Fi loss, route change, suspend of client | `test_transport_spike.py::test_remote_work_survives[link_drop, long_gap, client_suspend]`, `test_client_lab.py::test_address_change_is_followed_by_name`, `test_lab.py::test_link_faults` |
| Client process crash or reboot | `test_transport_spike.py::test_remote_work_survives[client_kill, client_reboot]`, `test_client_lab.py::test_client_service_restart_keeps_the_registry` |
| SSH connection dies | `test_transport_spike.py::test_remote_work_survives[ssh_killed]` |
| Xpra server crashes | `test_client_lab.py::test_a_crashed_display_is_reported_lost_not_recovered`, `test_relay_lab.py::test_a_restarted_display_ends_the_old_windows` |
| Node reboots, loses power or USB is removed | `test_client_lab.py::test_node_reboot_ends_sessions_and_both_views_agree`, `test_stick_e2e.py::test_boots_unlocks_persists_and_leaves_other_disks_alone` (clean power-off, then a hard reset) |
| User closes/stops remote application | `test_relay_lab.py::test_windows_reconcile_after_the_outage` (a window closed meanwhile does not come back) |
