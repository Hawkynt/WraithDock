# Licence review

Done before the first image release (PRD-09 REL-15). It covers what WraithDock ships, what a stick
is built from, and what the user must accept. Repeat it when a workload, a bundled file or a
release artifact changes.

## What WraithDock ships

| Artifact | Licence | Notes |
| --- | --- | --- |
| `wraithdock` package (sdist, wheel, Arch packages) | LGPL-3.0-or-later | Every file except the two rows below |
| `wraithdock/relay/xpra_6.py` | GPL-2.0-or-later, in addition | Runs combined with Xpra; corresponding source in every package and in `wraithdock-relay-source-<version>.tar.gz` ([relay.md](relay.md), `THIRD-PARTY-NOTICE.Xpra.txt`) |
| `wraithdock/stick/eff_large_wordlist.txt` | CC BY 3.0 US | Attribution in `src/wraithdock/stick/THIRD_PARTY_NOTICES.md` |
| `wraithdock/stick/pkgbuilds/failbrauwser/PKGBUILD` | LGPL-3.0-or-later (ours) | Build instructions only; failBrauwser's sources are fetched at creation |
| `wraithdock/stick/pkgbuilds/tanksmanager/PKGBUILD` | LGPL-3.0-or-later (ours) | Build instructions only; tanksManager's sources are fetched at creation |

The release ships no Xpra file, no Arch package, no firmware and no vendor binary. There is no
published node image: every stick is created on the user's own machine (PRD-02).

## What a stick is built from

A stick is assembled on the user's machine from the Arch repositories, the AUR and Git sources,
so WraithDock distributes none of it. Each package licence is listed in the stick manifest
(`/var/lib/wraithdock/manifest.json`, key `licences`, from `pacman -Qi`). If a user gives a stick
to someone else, that person receives the binaries, and the manifest shows what that obliges.
For GPL packages, Arch publishes the corresponding source.

| Component | Licence | How it reaches the stick |
| --- | --- | --- |
| Arch packages, including `linux-firmware` | Per package (manifest) | `pacstrap` from Arch mirrors; firmware is redistributable under its WHENCE terms |
| Xpra | GPL-2.0-or-later | Arch package `xpra` |
| tileWin | MIT | Built from its upstream PKGBUILD at creation |
| failBrauwser | GPL-3.0-only | Built from upstream source with the bundled PKGBUILD at creation |
| tanksManager | GPL-3.0-or-later | Built from upstream source with the bundled PKGBUILD at creation |
| Own tools (CompressionWorkbench, PNGCrushCS, PB-Compiler) | Their repositories' licences | Release assets or Git builds at creation (PROF-26) |

## What the user accepts (PROF-21)

These are never preselected. The wizard shows their terms, and creation refuses them until they
are accepted and recorded in `accepted_licences`:

| Component | Terms | Why acceptance is needed |
| --- | --- | --- |
| VMware Workstation | Broadcom EULA, proprietary | Not open source, not redistributable |
| unrar | RARLAB freeware licence | Non-free: may not be used to re-create RAR compression |
| AI agents workload | Claude Code and Antigravity CLI: vendor terms; Codex CLI: Apache-2.0 | Installed at first boot by each vendor's own installer as the user, so WraithDock never redistributes them; using them means signing in under the vendor's terms |

## Tools used only in CI

Gitleaks (MIT) scans the release packages and is downloaded at build time, pinned by checksum.
It is not shipped.
