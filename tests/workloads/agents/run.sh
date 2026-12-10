#!/usr/bin/env bash
# AI agents workload (PROF-08, AC-2): the first-boot installs ran as this user; each CLI answers
# --version. No vendor login: nothing here needs credentials.
set -euo pipefail
for _ in $(seq 180); do
  state=$(systemctl --user show -p ActiveState --value wraithdock-first-boot.service)
  [ "$state" != activating ] && break
  sleep 5
done
[ -e ~/.local/state/wraithdock/first-boot.done ] || {
  systemctl --user status --no-pager wraithdock-first-boot.service || true
  exit 1
}
export PATH="$HOME/.local/bin:$PATH"
for tool in codex claude agy; do
  printf '%s ' "$tool"; "$tool" --version </dev/null | head -1
done
echo "SMOKE-OK agents"
