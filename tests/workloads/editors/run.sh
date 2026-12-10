#!/usr/bin/env bash
# Editors workload (PROF-06): each editor edits a file without a terminal attached.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
printf 'draft\n' >"$work/a.txt"
nvim --headless -c '%s/draft/nvim/' -c 'wq' "$work/a.txt" >/dev/null 2>&1
vim -Es -c '%s/nvim/vim/' -c 'wq' "$work/a.txt" >/dev/null 2>&1
[ "$(cat "$work/a.txt")" = vim ] && echo "SMOKE-OK editors"
