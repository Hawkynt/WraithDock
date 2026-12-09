#!/usr/bin/env bash
# Runs the named smoke projects (default: all) and reports each; non-zero if any failed.
set -uo pipefail
cd "$(dirname "$0")"
failed=0
for project in "${@:-$(ls -d */ | tr -d /)}"; do
  if out=$(cd "$project" && bash ./run.sh 2>&1) && grep -q "^SMOKE-OK $project$" <<<"$out"; then
    echo "SMOKE-OK $project"
  else
    echo "SMOKE-FAIL $project"; sed 's/^/    /' <<<"$out" | tail -20; failed=1
  fi
done
exit "$failed"
