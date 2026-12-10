#!/usr/bin/env bash
# A LibreOffice Basic macro run headless (PROF-06): it writes a file, which proves it ran.
set -euo pipefail
profile=$(mktemp -d "$HOME/.lo-smoke.XXXXXX")
trap 'rm -rf "$profile"' EXIT
office=(soffice "-env:UserInstallation=file://$profile" --headless --norestore)
"${office[@]}" --terminate_after_init
basic="$profile/user/basic/Standard"
mkdir -p "$basic"
sed "s|@OUT@|$profile/macro.out|" Module1.xba > "$basic/Module1.xba"
cp script.xlb "$basic/script.xlb"
timeout 120 "${office[@]}" "macro:///Standard.Module1.Main"
grep -qx "SMOKE-OK libreoffice" "$profile/macro.out" && cat "$profile/macro.out"
