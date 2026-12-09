# PRD-11 — Compatibility: Wayland, OpenGL, desktops, power events

**Status:** Draft · **Milestone:** M6 · **Source:** README "Support matrix", "Limitations", "Restart and power-loss semantics"

## Purpose

Measure, and publish honestly, how WraithDock behaves beyond the core X11/XWayland path. 1.0 needs the **measured matrix**, not universal support.

## Requirements

| ID | Requirement |
| --- | --- |
| CMP-01 | **MUST** test the client on GNOME (Wayland), KDE Plasma (Wayland and X11), Sway and one X11-only WM (e.g. i3/Xfce). Record window placement, desktop icons, tray and frozen-window rendering for each. |
| CMP-02 | **MUST** test OpenGL apps on the node with software rendering (llvmpipe) as the baseline. Test VirtualGL on at least one NVIDIA and one AMD/Intel GPU configuration and record the driver versions. |
| CMP-03 | **SHOULD** run the Xpra experimental Wayland backend against the fixture apps and a short list of real apps (terminal, editor, browser, IDE), marked *Experimental*. |
| CMP-04 | **MUST** run the full desktop-session fallback (`xpra desktop`) for at least one app that does not work in seamless mode. |
| CMP-05 | **MUST** verify each row of the README "Restart and power-loss semantics" table with an automated test where possible (client suspend via `systemctl suspend` in VM, Xpra server kill, node hard reset in QEMU). The rest are manual records. |
| CMP-06 | **MUST** publish `docs/compatibility/README.md`: a matrix with Works / Partial / Broken / Untested, version, date and link to evidence. Any Experimental or Broken row is labeled that way in the README support matrix. |
| CMP-07 | **MUST NOT** advertise GPU passthrough, Vulkan or DRM/KMS workloads as supported in 1.0. |

## Acceptance criteria

- **AC-1** The matrix covers every row of the README support matrix and every desktop in CMP-01.
- **AC-2** Every "Works" entry links to a CI run or a dated manual record.
- **AC-3** The README support matrix and `docs/compatibility/README.md` agree (checked by a script in CI).
