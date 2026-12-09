# PRD-09 — Repository, CI, packaging and releases

**Status:** Draft · **Milestones:** M0 → 1.0 · **Source:** README "Building", "Architecture" (layout), "Bootstrap the repository"

## Purpose

Adapt the repository template (created from `Hawkynt/RepositoryTemplate`, which is C#/.NET) to a Python + Arch Linux + disk-image project. Keep the template's merge train, smoke/full split, generated-file commits, file-derived versioning and LGPL license.

## Requirements — repository bootstrap

| ID | Requirement |
| --- | --- |
| REL-01 | **MUST** rewrite `AGENTS.md` "What this is", along with the build/test loop and test tiers, for Python/pytest. Keep the commit conventions and the sourcing ladder; drop the C#-only package table (rung 0) or replace it with the relevant one. |
| REL-02 | **MUST** rewrite `CONTRIBUTING.md` for: Python version (Arch system Python), `pip install -e '.[test]'`, pytest markers, ruff + mypy, image build prerequisites. |
| REL-03 | **MUST** remove the .NET-only parts: `Directory.Build.props`, `dotnet-ci.yml`/`dotnet-smoke.yml` usage, NuGet publishing, the C# fixtures, and the template-internal actions this repo does not consume (they are used from the template at `@v1`, never vendored). |
| REL-04 | **MUST** add `pyproject.toml` (package `wraithdock`, entry points `wraithdock` and `wraithdock-node`), a `VERSION` file read by the template's `version.pl`/`stamp-version`, and the planned layout (`src/`, `image/`, `packaging/arch/`, `tests/`, `docs/`). |
| REL-05 | **MUST** apply the repository ruleset (`scripts/apply-ruleset.sh` from the template) once CI is green, so `main` only takes changes from the merge train. |

## Requirements — CI

| ID | Requirement |
| --- | --- |
| REL-06 | **MUST** have `smoke.yml` call the shared `Hawkynt/RepositoryTemplate/.github/workflows/polyglot-ci.yml@v1` with `tier: fast` on each push to a working branch: ruff, ruff format, strict mypy, the pytest fast tier (house markers), and later shellcheck for `image/` scripts and the README checker. |
| REL-07 | **MUST** have `ci.yml` (full battery, run by the train) call `polyglot-ci.yml` with `tier: full`, and add jobs for: `os_integration` tests in an Arch container/VM with real OpenSSH, Avahi, tmux and Xpra (PRD-10), a package build (`makepkg` in a clean chroot), an `end_to_end` stick-image build with `wraithdock-stick --image-file` plus a QEMU/OVMF boot, and the secret scan. Until checklist step 8.0 (`FULL_GATE`) these jobs run daily from `integration.yml` rather than in every train batch, so bootstrap work merges at fast-battery speed; a red daily run is fixed first. |
| REL-08 | **MUST** keep CI from writing to runner host disks. Image tests use loop files or VM disks only. |
| REL-09 | **MUST** have the nightly publish a dated prerelease containing the Python distribution and, once they exist, the Arch packages. No node image. GFS pruning comes from the template. |
| REL-10 | **MUST** have `generate.yml` build the README screenshots from DESK-17 demos and commit them through the template's signed generated-commit action. Enable `repo-readme: true` once the README conforms, and `repo-readme-gui: true` once all screenshots exist. |

## Requirements — packaging and release artifacts

| ID | Requirement |
| --- | --- |
| REL-11 | **MUST** provide `packaging/arch/PKGBUILD` with split packages `wraithdock-node` (units, sshd/PAM drop-ins, helper), `wraithdock-client` (user unit, CLI, UI, launcher assets) and `wraithdock-stick` (wizard, workload manifests, rootfs units; depends on `arch-install-scripts`, `cryptsetup`, `btrfs-progs`). Checked by `namcap`. |
| REL-12 | **MUST** make the release workflow (manual dispatch only) attach: the Arch packages, `SHA256SUMS`, signatures, and source + patches for any modified Xpra component. No node image is published (PRD-02). |
| REL-13 | **MUST** sign the artifacts (minisign or GPG, decided in this PRD). Document the public key in the README and in a pinned issue. |
| REL-14 | **MUST** generate release notes from commits with the template's `release-notes` action. |
| REL-15 | **MUST** complete a license review before the first image release: Xpra GPL obligations, vendor agent CLIs, firmware blobs, and the Arch package licenses listed in the manifest. |
| REL-16 | **SHOULD** publish the packages to the AUR (`wraithdock-node`, `wraithdock-client`) at 1.0. |

## Acceptance criteria

- **AC-1** A fresh clone runs `pip install -e '.[test]' && pytest -m "not integration"` green on Arch with no extra setup.
- **AC-2** A PR runs smoke, boards the merge train and lands on `main` without manual merging.
- **AC-3** A nightly prerelease exists with installable packages. `pacman -U` succeeds in a clean Arch container.
- **AC-4** A release dry run (on a fork or a `release-test` tag) produces every REL-12 artifact, and the signatures verify.
- **AC-5** The secret scan (gitleaks/trufflehog-style plus custom checks for SSH keys, password hashes and `machine-id`) passes on the release packages and on the ESP of a test-profile stick image.

## Open questions

1. ~~Signing tool~~ *Decided:* minisign with an Ed25519 key (`minisign.pub` in the repository root), so minisign 0.x and 2.x both verify it. Every release file gets a `.minisig`, and `SHA256SUMS` lists them. GPG is reconsidered only if packages go to a pacman repository.
2. Stick-image test builds need root or `systemd-nspawn`/loop devices. Decide between GitHub-hosted runners with `sudo` and a self-hosted Arch runner.
