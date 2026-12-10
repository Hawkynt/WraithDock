# Contributing

Thanks for helping improve **WraithDock**. This guide covers building, testing, and the conventions
every change is expected to follow. Coding agents must also read [`AGENTS.md`](AGENTS.md).

## Prerequisites

- Arch Linux (the node and client target; other distributions may work for unit tests).
- Python ≥ 3.12 — the Arch system Python. The GTK UI later needs `python-gobject` from pacman, so
  create the virtual environment with `--system-site-packages`.
- For integration and image tests, as they arrive: `openssh`, `avahi`, `tmux`, `xpra`, `qemu-base`,
  `edk2-ovmf`, `arch-install-scripts`, `cryptsetup` (specs/PRD-10).

## Build

```bash
python -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m build            # sdist + wheel into dist/, as _build.yml does
```

## Test

```bash
python -m ruff check . && python -m ruff format --check . && python -m mypy
python -m pytest                                                     # everything
python -m pytest -m "not (slow or end_to_end or os_integration or external_interop or polyglot_interop or performance)"   # the fast tier
```

Tests are [pytest](https://pytest.org). New behaviour is test-first: add the failing test, then make
it pass. Keep test data deterministic (fixed seeds, strings, clocks) and generate it in setup rather
than committing large binary fixtures.

### The two tiers

A test belongs to the **fast tier** unless it says otherwise. That direction is deliberate: marking
every fast test would mean remembering to mark each new one, and the one somebody forgets silently
drops out of the fast tier without anybody noticing. Opting out is a decision somebody makes once, in
the open.

A test opts out by carrying one of these markers (registered in `pyproject.toml`; `--strict-markers`
rejects a typo):

| Marker | For |
|---|---|
| `slow` | Quick in kind, expensive in practice — a large fixture, a long deadline, a wall-clock wait. The general escape hatch. |
| `end_to_end` | Drives a built artifact end to end: a stick image created by `wraithdock-stick` and booted in QEMU/OVMF. |
| `os_integration` | Needs real host services: OpenSSH, Avahi, systemd user managers, tmux, Xpra, loop devices. |
| `external_interop` | Checks our behaviour against a third-party tool. |
| `polyglot_interop` | Round-trips through another language ecosystem. |
| `performance` | Asserts on wall-clock or throughput. Advisory: a shared runner must never turn a timing assertion into a red pull request. |

**Opting out defers a test, it never skips one.** Everything except `performance` runs in the merge
train's full battery, and `performance` runs there advisory. The tiers decide *when*, not *whether*.
The shared `polyglot-ci.yml` applies these filters; every test sees `TEST_TIER` (`fast` or `full`).

- **A test in the fast tier finishes in well under a second.** If it does not, either make it so or
  mark it `slow`. A fast tier that creeps up to twenty minutes stops being read.
- **Measure over a window long enough to mean something.** A test that reads a rate needs a sustained
  sample; run it to a *duration*, not to a fixed iteration count, and mark it `performance`.

## Issues and branches

Pick an issue (the `status:ready` ones in the current milestone are unblocked), branch as
`<issue>-<slug>`, and put `Closes #<issue>` in the pull request description. Status labels follow
automatically, landing closes the issue and the merged branch is deleted. Details: AGENTS.md,
"Issues, branches and pull requests".

## Commit conventions

- One concern per commit, with a descriptive body.
- Subject lines start with a prefix — `+` added · `-` removed · `*` changed · `#` bug fixed ·
  `!` critical todo. Never begin with "fix"/"changed"/"modified".
- Write everything as if authored by hand: no AI attribution anywhere.

## Code style

- `ruff format` and `ruff check` (configured in `pyproject.toml`), `mypy --strict`. Type annotations
  on everything, 4-space indent, line length 100, LF endings.
- Subprocesses take argv lists; never `shell=True`. Secrets travel through file descriptors only.
- Shell scripts (image assembly): `set -euo pipefail`, shellcheck clean.

## GUI screenshots

GUI applications treat screenshots as generated product documentation. The README/docs should show
**all primary dialogs and top-level windows that represent distinct workflows**, not just whatever
window appears at startup. Typical candidates are the main window, settings/preferences,
import/open/add flows, editors/configuration dialogs, export/save/publish flows, previews/results,
reports, and substantial wizards. Do not multiply screenshots for trivial confirmation boxes or
visually identical variants.

One of them is the hero shot and goes directly under the README's pitch, with no heading — it is the
image that decides whether a reader keeps reading. The rest are the tour, under `## 🖼️ Screenshots`.
A repo that sets `repo-readme-gui: true` on the shared workflow has both checked.

Each documented surface needs an application-owned demo scenario. Prefer a hidden/documentation-only
startup option such as `--screenshot-demo=<scenario>:<output>` or an equivalent internal entry point
that opens the real UI in a deterministic state and writes the image without operator interaction.
The exact mechanism is project-specific; these properties are not:

- Build the scenario from the application's real domain models, presenters/view-models and controls.
  Do not draw fake table rows over the UI, stitch screenshots, or maintain a parallel mock screen.
- Populate enough plausible data to make the screenshot useful: multiple representative items,
  meaningful names and values, different statuses, optional fields, edits/warnings where relevant,
  and edge cases worth seeing. An empty dialog is technically reproducible and practically useless.
- Keep it deterministic and private: fixed values/seeds/timestamps, no personal data, no live network
  or cloud dependency, and no dependency on locally installed third-party tools when equivalent
  in-memory/pre-parsed data can drive the same production UI.
- Make scenarios independently addressable so CI can capture each primary dialog/window directly.
  Adding a new primary surface means adding its scenario and screenshot in the same change.
- Store generated images under a descriptive path such as `screenshots/` or `docs/screenshots/`, use
  descriptive kebab-case filenames, reference them from README/docs with useful alt text, and keep
  the surrounding text authoritative — screenshots complement documentation rather than replacing it.

`generate.yml` should regenerate every committed screenshot on a working-branch push and commit the
changed files through `Hawkynt/RepositoryTemplate/commit-generated-file@v1`. The generation job should
also sanity-check that each expected image exists and is a plausible image before committing it.

## Continuous integration

Workflows live in `.github/workflows/`:

| Workflow | Trigger | Purpose |
|---|---|---|
| `smoke.yml` | push to a working branch; a pull request from a fork | The reduced battery, and the gate a pull request needs to board the train. One OS, fast tests only. Minutes. |
| `generate.yml` | push to a working branch | Refreshes derived files (screenshots, references), commits them onto the branch, then dispatches `smoke.yml` for the new head. |
| `ci.yml` | dispatched by the train on `merge-train`; called by `release.yml` | The full battery. Every OS, every category, coverage. Never on a pull request. |
| `train.yml` | a finished Smoke or CI run, the `wake-train` job of a dispatched one, a `/merge` comment, every 30 minutes | The merge train: batches the eligible pull requests, runs `ci.yml` once on the batch, merges it. A run started with `GITHUB_TOKEN` (the train's own full run, Generate's smoke run) fires no `workflow_run` event and the schedule is best-effort, so the train's own `wake` job waits for such runs and dispatches `train.yml` when they are done (see *Waking*); `ci.yml`, `smoke.yml` and `self-test.yml` also end in a `wake-train` job that does the same. |
| `integration.yml` | daily; manual dispatch; called by `ci.yml` once `FULL_GATE` is `true` | The container lab: `os_integration` tests (an Arch node and client under Docker, the M0 transport scenarios including a 30-minute gap), `performance` advisory. See *Bootstrap gate*. |
| `_build.yml` | called by release/nightly | Shared build/pack step so both paths produce identical artifacts. |
| `nightly.yml` | after the train merges into `main` | Dated `nightly-YYYYMMDD` prerelease, GFS-pruned. |
| `release.yml` | manual dispatch | Cuts a dated `vYYYYMMDD` release with the built artifacts attached. |

### Reduced on every push, full once per batch

```
push to a working branch  ->  smoke.yml + generate.yml     reduced battery, one OS, derived files refreshed
pull request              ->  nothing new                  smoke.yml on its head is the ticket to board
merge train               ->  ci.yml on merge-train        the full battery, once for the whole batch
push to main              ->  only the train, via the merge API; then nightly.yml
```

### Bootstrap gate

Until release hardening, the train's full battery leaves out the container lab: it adds minutes
per batch (half an hour for the long-gap scenario) while the code under it changes daily. It runs
daily instead, and a red daily run is fixed before anything else lands. Checklist step 8.0 turns it
into a train gate for good:

```sh
gh variable set FULL_GATE --body true --repo Hawkynt/WraithDock
```

The workflows call shared reusable workflows, so a repo declares intent rather than
copying a matrix:

```yaml
# .github/workflows/smoke.yml
jobs:
  smoke:
    uses: Hawkynt/RepositoryTemplate/.github/workflows/polyglot-ci.yml@v1
    with:
      tier: fast
      projects: '[{"language":"python","path":".","lint":"python -m ruff check . && ..."}]'
```

Three properties of this split are not negotiable:

- **Every job declares `timeout-minutes`.** Without one a job inherits GitHub's six-hour default, so
  anything wedged — a hung mount, a deadlocked pump, a UI waiting on a window that never opens —
  holds a runner for six hours and queues every other job behind it. Size it at roughly twice the
  observed successful run. `polyglot-ci.yml` takes a `timeout-minutes` input and defaults to 20 for
  the fast tier and 60 for the full one.
- **Coverage is a reporting metric, not a gate.** Instrumentation costs several times the test run.
  Once it exceeds what a pull request can wait for, set `coverage: false` on the shared workflow and
  measure on a schedule instead, in a workflow that is *not* `cancel-in-progress` so it can actually
  finish. Coverage that never completes before the next push supersedes it reports nothing while
  blocking everything — that is not a stricter gate, it is an unread one.
- **Every category has somewhere it runs.** A category excluded from the main filter needs its own
  step, or its tests execute nowhere. This is easy to get wrong by omission and invisible when you
  do: one repo excluded `ExternalInterop` from the core filter and never added the step, so 17 files
  and ~167 cases — the ones checking our output against real 7-Zip, zstd and flac — never ran on any
  runner. After changing a filter, list the categories and confirm each appears in some step.

### The merge train

`main` takes changes only from the train. A repo's `train.yml` is a dozen lines calling
`Hawkynt/RepositoryTemplate/.github/workflows/merge-train.yml@v1`; the logic lives in
`merge-train/train.py`. Nothing runs outside GitHub.

**Boarding.** A pull request is *eligible* when all of these hold:

- it is open, not a draft, targets the default branch, and has no `train:hold` label;
- the gate workflow succeeded on its current head commit: the newest run of it on that head decides,
  whatever event made it, and a skipped run does not count. The gate is `smoke.yml`; a repo without a
  reduced tier passes `gate-workflow: ci.yml` and keeps `ci.yml` on its working-branch pushes;
- its head commit carries no failed `train/full` status (see *Failure*);
- either the repository owner or its own automation (`github-actions[bot]`) opened it from a branch
  of this repository, **or** the owner commented
  `/merge` on it after its current head was pushed. Identity is the numeric account id, never the
  login. A push after the comment voids it: the owner approves a commit, not a pull request;
- it changes nothing under `.github/workflows/`, unless the `MERGE_TRAIN_APP_ID` /
  `MERGE_TRAIN_APP_KEY` secrets are set. `GITHUB_TOKEN` may not write workflow files, so such a pull
  request gets the `merge-manually` label and waits for a human.

**Assembling.** When no train is running, the train takes the eligible pull requests oldest first
and squashes each onto `main` with `git merge-tree` — the same three-way merge GitHub's squash
performs. One that conflicts with the batch waits for the next train; one that conflicts with `main`
itself gets the `needs-rebase` label. At most `max-batch` (default 8) board. The result is pushed to
the `merge-train` branch, every boarded head gets a pending `train/full` status, and the full
workflow is dispatched on that branch. Pull requests that become eligible while a train runs wait for
the next one: that is the batching, and it needs no timer.

**Landing.** When the full run succeeds, each boarded pull request is merged through the merge API in
boarding order: squash, pinned to the tested head commit, titled with the pull request title (a `* `
prefix is added when it has none) and `(#n)`, with the pull request description as the body. Lines
naming an AI co-author or a "Generated with" footer are dropped. Before each merge its head gets a
successful `train/full` status, which is the one status the `main` ruleset requires. A pull request
that changed after boarding stops the landing there; it and those behind it ride the next train.
One GitHub refuses to merge (unsigned commits, say — `required_signatures` judges a pull request's own
commits, and a squash does not launder them) gets a failed `train/full` status and a comment with
GitHub's reason, and the landing stops there too.
Afterwards the tree of `main` is compared with the tested tree, and a mismatch is reported as a
failed check and re-tested by dispatching the full workflow on `main`. The nightly is dispatched,
because a merge made with `GITHUB_TOKEN` fires no `push` event.

**Refresh.** Documents and images on `main` must never lag behind the code. Every pull request
regenerates its own on its branch (`generate.yml` on push), but two pull requests landing together
can each be right alone and stale together. So after every landing the train dispatches the repo's
refresh workflows (`refresh-workflows`, default `generate.yml`; one the repo does not have is
skipped) on the default branch — unless everything that landed was itself a refresh, which would
loop. A refresh workflow regenerates the whole derived set and commits each file through
`commit-generated-file`, which on the default branch does not commit there: it commits onto the
`generated/refresh` branch (reset to the default branch first when that moved on), opens a pull
request labelled `generated` if none is open, and dispatches the gate on it. That pull request comes
from a branch of this repository and was opened by its own automation (`github-actions[bot]`), so it
is eligible like the owner's own and rides the next train. A file whose content is already on the
branch is not committed again, so a deterministic generator settles after one round.

**Failure.** A failed full run is re-run once (failed jobs only), because the commonest red is a
flaky runner. If it fails again:

- a train of one marks that head with a failed `train/full` status and comments the run link on the
  pull request. A new push, or `/merge` from the owner, lets it board again;
- a longer train is split: the first half boards alone as the next train, the rest rejoin the queue.
  Halving finds a culprit in log2(n) runs and lands every innocent half on the way.

**Staleness.** If `main` moved under a running train (a human merge through the ruleset bypass), the
run is cancelled and the train reassembled.

**Waking.** A run started with `GITHUB_TOKEN` — the train's own full run, Generate's dispatch of the
gate — fires no `workflow_run` event, and GitHub drops most runs of the 30-minute schedule. So every
train run ends in a `wake` job of `merge-train.yml` itself, outside the train's concurrency group: it
looks for dispatched runs of the gate or full workflow that are still queued or running, waits until
they are all done (at most 50 minutes), and then dispatches the calling `train.yml` on the default
branch. With nothing in flight it ends at once. Only the newest `wake` job waits; a newer one cancels
it, and sees the same runs. A repo needs nothing in its own workflows for this. A workflow that ends in
its own `wake-train` job (one that runs `gh workflow run train.yml`, as `ci.yml`, `smoke.yml` and
`self-test.yml` here do) is not waited for: it wakes the train itself, and a waiting job would only
hold one of the account's few concurrent runners.

**`/merge`.** Only from the owner, only on a pull request. It approves the current head, approves any
workflow runs of a fork waiting for approval, and clears a failed `train/full` status. Anyone else's
`/merge` is ignored.

**The `main` ruleset.** Applied by `scripts/apply-ruleset.sh` to every repository with a train: no
deletion, no force push, linear history, signed commits, changes through a pull request, squash only,
and the required status `train/full`. Automation never bypasses it — `release.yml` proposes its
CHANGELOG through `commit-generated-file` like any generated file, and the train merges it. The admin
role may bypass the checks on a pull request, never on a push: that is how a `merge-manually` pull
request (one changing `.github/workflows` without the App secrets) gets merged — by hand, but still
as a pull request. Merges made through the API are signed by GitHub, so the signature rule holds.

**Security.** The full run executes the code of every boarded pull request, including a fork's the
owner approved. `ci.yml` therefore gets `contents: read` and no secrets; the train job, which holds
the write token, never executes code from a pull request — it only runs `git merge-tree` and API
calls.

Versions come from files, not git tags: the shared `stamp-version` action stamps each manifest with
its own folder's commit count, so sibling packages version independently, while the repo-level marker
is simply the date (`vYYYYMMDD` / `nightly-YYYYMMDD`). The versioning, changelog and prune scripts
live in `Hawkynt/RepositoryTemplate` and reach this repo through composite actions — there is no
`scripts/` directory here to keep in sync.

To validate workflow edits, [`actionlint`](https://github.com/rhysd/actionlint) is the recommended
linter:

```bash
actionlint .github/workflows/*.yml
```

### When the repo-README check fails

Nothing above applies. This one reads one file and generates nothing, so there is no artifact to
fetch, no SDK to match and no line endings to argue with — reproduce it in full with one command:

```bash
curl -sL https://raw.githubusercontent.com/Hawkynt/RepositoryTemplate/v1/scripts/repo-readme.mjs -o /tmp/repo-readme.mjs
node /tmp/repo-readme.mjs --check . --repo OWNER/REPO
```

Every finding names the rule that produced it and the line it sits on, and CI reports them as
annotations on the diff. `--write` fixes the badge block; the rest are prose decisions, which is why
they are left to a person. The rules and the canonical order are in
[`repo-readme/README.md`](https://github.com/Hawkynt/RepositoryTemplate/blob/main/repo-readme/README.md).

## Releases

Stable releases are cut manually by the maintainer:

```bash
gh workflow run release.yml
```

Never cut a release unless explicitly asked.

A release also renders the AUR package of its tag (`packaging/aur/render.py`): `PKGBUILD` and
`.SRCINFO`, built from the tag archive pinned by its SHA-256, are attached to the release as
`wraithdock.PKGBUILD` and `wraithdock.SRCINFO`. With the repository secret `AUR_SSH_KEY` (the
private key of the AUR account that maintains `wraithdock`) the job pushes them to
`aur.archlinux.org/wraithdock.git` as well; without it, push the two files there by hand.
