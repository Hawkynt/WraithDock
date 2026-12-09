#!/usr/bin/env bash
# A Compose stack with a named volume (PROF-07, AC-1): the first run writes a token into the
# volume, every later run (after a reboot) must find the same token.
set -euo pipefail
token=$(docker compose run --rm keeper sh -c \
  'test -s /data/token || head -c 12 /dev/urandom | od -An -tx1 | tr -d " \n" > /data/token; cat /data/token')
state="$HOME/.local/state/wraithdock-smoke-compose"
if [ -s "$state" ]; then
  [ "$(cat "$state")" = "$token" ] || { echo "volume lost: $token != $(cat "$state")"; exit 1; }
else
  mkdir -p "$(dirname "$state")"; echo "$token" > "$state"
fi
echo "SMOKE-OK compose"
