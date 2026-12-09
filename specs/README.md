# WraithDock specifications

The root [README](../README.md) is the product contract. The PRDs here break it into buildable parts, each with numbered requirements and acceptance criteria. [CHECKLIST.md](CHECKLIST.md) orders the work from an empty repository to release 1.0.

## Index

| PRD | Part | Milestone | Status |
| --- | --- | --- | --- |
| [PRD-00](PRD-00-product.md) | Product: scope, personas, release definition | all | Draft |
| [PRD-01](PRD-01-transport-spike.md) | Transport spike: stock SSH + tmux + Xpra | M0 | Draft |
| [PRD-02](PRD-02-node-image.md) | Stick builder wizard: encryption, users, hostname, workloads, tuning | M1 | Draft |
| [PRD-03](PRD-03-node-service.md) | Node service: identity, inventory, DNS-SD, sessions | M1–M2 | Draft |
| [PRD-04](PRD-04-enrollment-trust.md) | Pairing, SSH certificates, renewal, revocation | M2 | Draft |
| [PRD-05](PRD-05-client-core.md) | Client service: registry, discovery, connection state, CLI | M2–M3 | Draft |
| [PRD-06](PRD-06-desktop-integration.md) | Node manager UI, launchers, app catalog, terminal bridge | M3 | Draft |
| [PRD-07](PRD-07-relay.md) | Relay: frozen windows and reconciliation on the Xpra client | M4 | Draft |
| [PRD-08](PRD-08-dev-profiles-updates.md) | Workload catalog, AI agent CLIs, updates | M5 | Draft |
| [PRD-09](PRD-09-packaging-ci-release.md) | Repository, CI, packaging, signed releases | M0–1.0 | Draft |
| [PRD-10](PRD-10-test-infrastructure.md) | Test infrastructure: unit, integration, QEMU, hardware | M0–1.0 | Draft |
| [PRD-11](PRD-11-compatibility.md) | Compatibility: Wayland, OpenGL, desktops, power events | M6 | Draft |

## Conventions

- **Requirement IDs** (`IMG-07`, `TRUST-12`) are stable. Never renumber; retire with `~~strike~~` and a reason. Commits, tests and checklist items cite them.
- **Keywords:** MUST is required for 1.0. SHOULD is required unless the PRD records a justified exception. MAY is optional.
- **Acceptance criteria** (`AC-x`) are observable and map to automated tests unless marked *manual*.
- **Open questions** stay in the PRD that owns them. A resolved question moves into the requirements, and the decision is recorded in the commit body.
- **Status:** Draft → Agreed (requirements frozen for the milestone) → Implemented (all MUST ACs pass in CI) → Verified (hardware/manual ACs signed off).
- When a PRD and the root README disagree, fix one of them in the same change.

## Issues and labels

Every checklist step has a [GitHub issue](https://github.com/Hawkynt/WraithDock/issues), linked from
CHECKLIST.md; each component has an epic (`type:epic`) listing its issues; each phase is a
milestone (M0 … M6, 1.0).

| Label group | Values | Set by |
| --- | --- | --- |
| `area:*` | transport, stick, node, trust, client, desktop, relay, workloads, ci, tests, compat | creation (from the requirement IDs) |
| `type:*` | epic, feature, spike, security, chore, release | creation |
| `priority:*` | must, should, may — the strongest keyword among the step's requirements | creation |
| `status:*` | ready, in-progress, in-review (automatic); blocked, needs-decision (by hand) | `issue-status.yml` and people |

## Component map

```text
src/wraithdock/common   PRD-03, PRD-04, PRD-05  shared typed records, schema versions
src/wraithdock/node     PRD-03, PRD-04          node service, enrollment and renewal helpers
src/wraithdock/client   PRD-05, PRD-06          registry, supervisor, CLI, GTK UI, launchers
src/wraithdock/relay    PRD-07                  Xpra client adapter and patches
src/wraithdock/stick    PRD-02, PRD-08          stick builder wizard and CLI
image/                  PRD-02, PRD-08          workload manifests, rootfs units, build helpers
packaging/arch          PRD-09                  PKGBUILDs
tests/                  PRD-10                  all test tiers
```
