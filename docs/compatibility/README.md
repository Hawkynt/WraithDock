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
| SSH shell / terminal / TUI | Untested | | | |
| X11 GUI | Untested | | | |
| Wayland GUI (node) | Experimental | Xpra 6.4.4 (Arch) | 2026-12-09 | `xpra start --backend=wayland` exists, but Arch's `xpra` package ships no `xpra/wayland/compositor` module (`pacman -Fl xpra`), so the backend cannot start from it. `test_wayland_trial.py` records each trial in `wayland-trial.json` |
| Wayland desktop (client) | Untested | | | |
| OpenGL / EGL | Untested | | | |
| Complete remote desktop | Untested | | | |
| Python / Perl | Untested | | | |
| C# / VB.NET / F# | Untested | | | |
| C / C++ | Untested | | | |
| Rust | Untested | | | |
| Java / Kotlin | Untested | | | |
| JavaScript / TypeScript | Untested | | | |
| VBA | Partial | | | LibreOffice runs Basic and part of VBA; Office's VBA/COM object model is not available |
| Docker / Compose | Untested | | | |
| Codex / Claude Code / Antigravity CLI | Untested | | | |

## Client desktops (CMP-01)

Window placement, desktop icons, tray and frozen-window rendering, per desktop.

| Desktop | Status | Version | Date | Evidence |
| --- | --- | --- | --- | --- |
| GNOME (Wayland) | Untested | | | |
| KDE Plasma (Wayland) | Untested | | | |
| KDE Plasma (X11) | Untested | | | |
| Sway | Untested | | | |
| Xfce (X11) | Untested | | | |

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
