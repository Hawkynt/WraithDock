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
| Wayland GUI (node) | Experimental | | | |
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

## GPU and OpenGL (CMP-02)

| Configuration | Status | Driver | Date | Evidence |
| --- | --- | --- | --- | --- |
| llvmpipe (software) | Untested | | | |
| VirtualGL, NVIDIA | Untested | | | |
| VirtualGL, AMD or Intel | Untested | | | |

GPU passthrough, Vulkan and DRM/KMS workloads are not supported in 1.0 (CMP-07).
