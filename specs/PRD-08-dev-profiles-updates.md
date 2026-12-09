# PRD-08 — Development profiles, AI agent CLIs and updates

**Status:** Draft · **Milestone:** M5 · **Source:** README "Support matrix", "Development profiles and updates"

## Purpose

A node with the `full` profile can build and run every language in the support matrix, run containers, and host the three agent CLIs, with explicit, safe update paths.

## Requirements — profiles

| ID | Requirement |
| --- | --- |
| PROF-01 | **MUST** define the profiles as declarative manifests in `image/profiles/<name>.toml`: Arch packages, enabled units, vendor tools, `includes` for composition. `full` = all. |
| PROF-02 | **MUST** resolve package names at build time and fail the build on any missing package (no silent drops). Record the resolved versions in the image manifest (IMG-16). |
| PROF-03 | **MUST** have `base` include: firmware, NetworkManager or iwd, OpenSSH, Avahi + nss-mdns, tmux, Git, Git LFS, sudo, the wraithdock-node package. |
| PROF-04 | **MUST** have `gui` include Xpra (pinned per PRD-01), xorg-server-xvfb/dummy driver, xterm, DBus, fonts, GTK3/4 and Qt runtimes, Mesa. VirtualGL is optional. |
| PROF-05 | **MUST** have `dev` include: Python (+ pipx, venv), Perl (+ cpanminus), .NET SDK (C#, VB.NET, F#), GCC, Clang, CMake, Ninja, Make, GDB, rustup, JDK, Kotlin, Gradle, Maven, Node.js + npm, TypeScript. |
| PROF-06 | **MUST** have `office` include LibreOffice, and the docs must state the VBA compatibility limits. |
| PROF-07 | **MUST** have `containers` include Docker Engine, Compose and Buildx, with storage on `@docker`, and no TCP daemon socket. The docs explain that `docker` group membership is root-equivalent; rootless mode is offered as an option. |
| PROF-08 | **MUST** have `agents` install Codex (npm `@openai/codex` in a user prefix), Claude Code (official native installer) and Antigravity CLI `agy` (official installer) as the development user, at first boot if the license does not allow redistribution. No credentials are baked in. |

## Requirements — updates

| ID | Requirement |
| --- | --- |
| PROF-09 | **MUST** implement `wraithdock update <node> --agents`, which runs each vendor's own update command as the development user and reports per-tool before/after versions. |
| PROF-10 | **MUST** implement `--system` as a full `pacman -Syu` (never a partial upgrade). It needs explicit approval for admin rights on the node, through an interactive sudo in a terminal and never a stored password. |
| PROF-11 | **MUST** have `--all` combine both, warn first if the kernel, Xpra or systemd will change, and never reboot, kill sessions or restart displays on its own. |
| PROF-12 | **MUST** log each update to the node journal (`wraithdock-update` identifier) and keep the previous kernel entry bootable (IMG-10). If snapshots are enabled, take a Btrfs snapshot `@-pre-update-<ts>` first. |

## Acceptance criteria

- **AC-1** Smoke projects in `tests/profiles/` compile and run on the image: Python, Perl, C#, VB.NET, F#, C, C++, Rust, Java, Kotlin, Node/TypeScript, a LibreOffice Basic macro (headless), plus a Docker Compose stack with a named volume that survives reboot.
- **AC-2** `codex --version`, `claude --version` and `agy --version` succeed on a fresh full image after first boot, with no vendor login in CI.
- **AC-3** `update --agents` on an image with stale pinned agent versions moves them forward, or reports the vendor error verbatim.
- **AC-4** `update --system` with a kernel change: warns, does not reboot, and the old kernel entry still boots.
- **AC-5** An image secret scan finds no tokens or credentials from any agent.

## Open questions

1. Agent redistribution terms per vendor. Until confirmed, install at first boot (online) only.
2. The `full` image size limit for release assets (GitHub: 2 GiB per asset). It may require split assets or a slimmer published profile with `full` as a first-boot upgrade.
