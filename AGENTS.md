# Agent guide — WraithDock

Working agreement for **all** coding agents (Claude Code, Codex, Copilot, …) and human contributors
in this repository. These rules are not optional. This file is the per-repo distillation of the
house standard.

## What this is

WraithDock turns encrypted USB sticks into portable Linux development nodes and brings their
terminals and GUI windows onto a local desktop over OpenSSH, tmux and Xpra. Python 3 (the Arch system
version; `requires-python >= 3.12`) with GTK/PyGObject for the UI; shell only for image assembly.
One package, `src/wraithdock/`, with `common/` (typed records, schemas), `node/` (node service,
enrollment), `client/` (registry, supervisor, CLI, UI), `relay/` (Xpra client adapter) and `stick/`
(the stick builder wizard). `image/` holds rootfs units and workload manifests, `packaging/arch/` the
PKGBUILDs, `tests/` every tier, `specs/` the PRDs and the release checklist.

**The README is a forward-looking specification** — it is authoritative, and `specs/` breaks it into
PRDs with stable requirement IDs (`IMG-07`, `TRUST-13`). When code and spec disagree, the spec wins
unless the spec itself is being revised in the same change. Cite the requirement IDs a change
implements in the commit body, and tick the matching `specs/CHECKLIST.md` item when its "done when"
holds.

## Commits

- **Group changes semantically** — one requirement/concern per commit, with a detailed body.
- **Every subject line starts with a prefix**: `+` added · `-` removed · `*` changed · `#` bug fixed
  · `!` critical todo.
- Never start a subject with "fix"/"bugfix"/"changed"/"modified".
- **No AI traces anywhere**: no `Co-Authored-By` AI lines, no "Generated with" footers, no agent
  mentions in messages, comments, authorship, or docs. Author identity is the maintainer's own.

## The loop (always, in this order)

1. **Before committing**: `python -m ruff check .`, `python -m ruff format --check .`,
   `python -m mypy` and `python -m pytest` until green (CI runs the same). New behaviour is
   test-first (TDD): add the failing test, then make it pass. While iterating, the fast tier is
   `python -m pytest -m "not (slow or end_to_end or os_integration or external_interop or polyglot_interop or performance)"`;
   run the whole suite before you push.
2. **Commit** (rules above), **push** to a working branch, and open a pull request to `main`. Never
   push to `main`: the merge train is the only way in.
3. **Wait for the smoke run** (the reduced battery). Once it is green the merge train batches the
   pull request with the others, runs the full battery once on the batch and merges it — your own
   pull requests automatically, anybody else's after the owner comments `/merge`. A red full run comes
   back as a failed `train/full` status and a comment with the run link: fix and push again. A merge
   triggers the nightly (dated prerelease + GFS prune). See CONTRIBUTING.md, "The merge train".

Stable releases are **manual** (`gh workflow run release.yml`) — never cut one unless explicitly
asked.

## Issues, branches and pull requests

Every step of `specs/CHECKLIST.md` has an issue; the checklist links it. Epics (`type:epic`) collect
the issues of one component, milestones the issues of one phase.

- **One branch per issue, named `<issue>-<slug>`** (e.g. `12-stick-config-model`). Pushing it marks
  the issue `status:in-progress` automatically (`issue-status.yml`).
- **The pull request description says `Closes #<issue>`** for every issue it completes, one line
  each. Opening the pull request marks those issues `status:in-review`. The train squashes with the
  description as the commit message, so landing closes the issues, and the repository deletes the
  merged branch. A pull request that only advances an issue says `Refs #<issue>` instead.
- **Tick the checklist box in the same pull request** that closes the issue.
- Status labels are automation's job: `status:ready`, `status:in-progress`, `status:in-review`, and
  by hand only `status:blocked` and `status:needs-decision` (say in a comment what it waits for).
  `area:*`, `type:*` and `priority:*` (from the PRD's MUST/SHOULD/MAY) are set when the issue is
  created.

## Tests come in two tiers

A test is in the **fast tier** unless it says otherwise — that direction, never the other, because
the fast test somebody forgets to mark would drop out silently. A test opts out with
`@pytest.mark.slow` (quick in kind, expensive in practice) or with one of the markers that are slow
by nature: `end_to_end` (a stick image booted in QEMU), `os_integration` (real OpenSSH, Avahi,
systemd, tmux, Xpra), `external_interop`, `polyglot_interop`, `performance` (advisory).

Opting out **defers** a test; it never skips one. The merge train's full battery runs everything.

- A fast-tier test finishes in well under a second. If yours does not, make it so or mark it `slow`.
- Process lifetimes are tested with real processes; fakes are for clocks and inputs only
  (specs/PRD-10). Nothing in the fast tier touches the network, a block device or the host's
  services.
- **Changing a marker filter means checking every marker still has a job that runs it.** A marker
  excluded from the main run with no job of its own executes nowhere, and nothing reports that.

## Sourcing an implementation

Never write a format, codec, cipher or compression scheme out of your own understanding when
somebody has already got it right. Work **down** this ladder, stop at the first rung that applies,
and say in the commit body which rung you used and why the ones above it did not.

**0 — An upstream system component already owns it.** OpenSSH (transport, certificates, forced
commands), Avahi (DNS-SD), systemd (lifecycles, `systemd-cryptenroll`), tmux (terminal sessions),
Xpra (GUI windows), cryptsetup (LUKS2), `pacstrap`/mkinitcpio (the stick's system). WraithDock is
integration glue over these (README "Vision", PRD-00 X-01/X-02): before writing code, show with a
failing test that the upstream tool cannot do it. Never implement cryptography, a wire protocol or
an SSH client.

**1 — Licence-compatible source you can take.** MIT, BSD, Apache-2.0, LGPL, public domain: anything
this repository's LGPL-3.0-or-later can absorb. Search for it before writing anything. There are two
ways to take it and the choice is not cosmetic:

- **Vendor it** — a verbatim subtree under `Vendored/<Library>/` next to its own `LICENSE.txt`, kept
  in the upstream's own formatting. Do *not* restyle it: the whole point is that the next upstream
  version still applies cleanly, and a reformatted copy conflicts on every update. Keep it out of
  the published API surface with the `exclude-namespace` input of the `package-readme` action rather
  than by editing the source.
- **Convert it** — carry the algorithm across into this codebase properly. Converted code is *our*
  code, so every rule under "Code conventions" applies to it, including the current Python
  version's idioms wherever they say the same thing more plainly. Do not restate those rules
  here or anywhere else: one stale copy of them is how this guide spent years asking for a brace
  style the code had never used. A conversion that still reads like C, or like a decompiler's
  output, is not finished.

Either way, record where it came from — a `THIRD_PARTY_NOTICES.md` in the package, or a
`THIRD-PARTY-NOTICE.<Name>.txt` beside the code. Attribution is a licence term, not a courtesy.

**2 — Licence-incompatible source: use it, but not its code.** GPL where we ship LGPL, anything
proprietary, anything with no licence at all. Read it and *build material from it*: a written
specification, a set of test cases, and a third-party oracle you can run to produce expected output.
Then implement from that derived material. Do not paste it, do not transliterate it line by line,
and do not carry its file layout or its identifier names across — that is still the same copy.

**Constants are not expression.** Tables, S-boxes, magic numbers, CRC polynomials, Huffman code
tables, quantisation matrices, window and filter coefficients: copy them exactly, from whichever
source is authoritative, on every rung of this ladder. A re-derived S-box is simply a wrong S-box,
and a table somebody worked out for themselves is the defect that nothing catches until real files
arrive. Where a value is arbitrary-but-agreed, matching it *is* the specification.

**3 — Original reference material.** The specification, the standard (RFC, ITU-T, ISO, ECMA), the
academic paper, the vendor's own documentation, the format author's write-up. Prefer the normative
text over anybody's description of it; where the two disagree, the normative text wins and the
disagreement is worth a comment.

**4 — Other trusted sources.** Reverse-engineering write-ups, articles and blog posts by named
people with a track record, and long-lived project wikis that cite their evidence.

**5 — Untrusted material, by agreement only.** Forum answers, unattributed gists, wiki edits with no
provenance. Only when nothing above exists, and only where several *independent* sources agree —
majority vote, discounting the ones that plainly copied each other. Treat the result as a hypothesis
and mark it as one in the code.

Whatever rung you land on, the finished implementation is judged the same way: it must agree with an
oracle or with real files, not merely compile and look plausible. When a licence-incompatible
implementation was your oracle, keep the comparison as a test wherever it can run, and where it
cannot, commit the captured expected output with a note saying what produced it.

## Code conventions

- Python: `ruff format` (line length 100, 4-space indent), `ruff check` clean, `mypy --strict` clean.
  Type annotations everywhere; small frozen dataclasses for records; `from __future__ import
  annotations`. LF line endings.
- **Subprocesses take argv lists, never `shell=True`** and never a string built from untrusted input
  (PRD-00 X-05). mDNS names, desktop entries and remote output are untrusted.
- Secrets (passphrases, pairing codes, keys) never reach argv, the environment of children, logs or
  saved files (PRD-02 IMG-14, PRD-04 TRUST-09). Pass them through file descriptors.
- Every persisted or exchanged structure carries a schema version (X-06).
- Shell (image assembly only): `#!/usr/bin/env bash`, `set -euo pipefail`, shellcheck clean.
- Versions come from files, never git tags. The root `VERSION` is the human-authored base; the shared
  `stamp-version` action composes `X.Y.Z.BUILD` from it and the build writes that into the checkout.
  The repo-level marker is the date: releases tag `vYYYYMMDD`, nightlies `nightly-YYYYMMDD`. This
  repo carries no `scripts/` — they live in `Hawkynt/RepositoryTemplate`.

## README & repo conventions

- Standard frame: title → grouped shields.io badges → one-line `>` blockquote → for a GUI repo one
  hero image → body → `## ❤️ Support` (Sponsors + PayPal, mirrors `.github/FUNDING.yml`) →
  `## 📜 License`. The body is a funnel: Vision and Features say what the thing is, Installation and
  Quick start get the reader running, the free band goes deeper, and what a *contributor* needs —
  dependencies, building, contributing, issues — comes last.
- **The canonical section order and the emoji vocabulary live in [`repo-readme/README.md`](https://github.com/Hawkynt/RepositoryTemplate/blob/main/repo-readme/README.md),
  and the `repo-readme` action enforces them.** One emoji means one thing, a section shared with the
  package convention carries the same name and emoji on both sides, and `## 📜 License` is the last
  heading in the file. The tables are not reproduced here for the reason given under "Sourcing an
  implementation": one stale copy is how this guide spent years asking for a brace style the code had
  never used.
- **GUI repositories document the whole primary UI, not merely the startup window.** Every main
  top-level window/dialog that represents a distinct user workflow or substantial state needs a
  committed screenshot: the main window plus relevant settings/preferences, import/open/add,
  editor/configuration, export/save/publish, preview/results/report, wizard, and comparable primary
  surfaces. Tiny confirmations, trivial message boxes, and duplicate variants do not need their own
  image. A GUI repo sets `repo-readme-gui: true` on the shared workflow, which makes both the single
  hero image under the pitch and the `## 🖼️ Screenshots` tour required rather than merely expected.
- GUI screenshots are **generated documentation**, never hand-maintained glamour shots. The
  application itself must expose a documentation/demo mode that can populate each screenshot surface
  with deterministic, plausible, visually useful demo data. Reuse the real production controls,
  presenters/view-models, domain objects, formatting, and validation paths; do not paint fake rows or
  maintain a second mock UI solely for screenshots.
- Demo scenarios must be self-contained and reproducible in CI: fixed values, no personal/user data,
  no network dependency, no clock/random dependence unless fixed, and no required external tools or
  services when equivalent pre-parsed/in-memory data can exercise the real UI. Prefer representative
  variety — multiple rows/items, meaningful labels, different statuses, optional fields, pending
  changes, warnings, edge cases — so screenshots explain what the application can actually do.
- `generate.yml` regenerates **all** committed GUI screenshots on working-branch pushes. Adding or
  materially changing a primary dialog/window therefore includes its demo scenario, generated
  screenshot, README/docs reference, and CI generation step in the same change. Use descriptive
  filenames and useful alt text.
- License is LGPL-3.0-or-later (full `LICENSE`); no per-file license headers in source files.
- CI lives in `.github/workflows/{smoke,ci,train,generate,_build,nightly,release}.yml`, calling the
  template's shared `polyglot-ci.yml` and composite actions at `@v1`; all workflows set
  `FORCE_JAVASCRIPT_ACTIONS_TO_NODE24`. Releases are dated `vYYYYMMDD`, nightlies `nightly-YYYYMMDD`.
