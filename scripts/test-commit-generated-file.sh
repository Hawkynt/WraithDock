#!/usr/bin/env bash
# Self-test of commit-generated-file.sh against a fake `gh`: where it commits, which gate workflow it
# dispatches afterwards so the new head can board the merge train, and the refresh pull request it
# proposes when it runs on the default branch.
set -euo pipefail
script="$(cd "$(dirname "$0")" && pwd)/commit-generated-file.sh"
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin" "$work/repo"
cat > "$work/bin/gh" <<'FAKE'
#!/usr/bin/env bash
echo "gh $*" >> "$CALLS"
case "$*" in
  *"--jq .default_branch"*) echo main;;
  *"actions/workflows/smoke.yml"*) [ -n "$HAS_SMOKE" ];;
  *"git/ref/heads/generated/refresh"*) [ -n "$REFRESH_EXISTS" ];;
  *"compare/generated/refresh..."*) echo "${BEHIND:-0}";;
  *"contents/f.txt?ref="*|*"contents/shots/"*) [ -n "$BLOB" ] && echo "$BLOB" || exit 1;;
  *"pulls?head="*) echo "${OPEN_PR:-0}";;
  *"-X POST repos/o/r/pulls "*) echo 5;;
  "api -X PUT"*) cat >/dev/null; echo "committed 12345678, verified=true";;
esac
FAKE
chmod +x "$work/bin/gh"
cd "$work/repo" && git init -q && git -c commit.gpgsign=false -c user.name=t -c user.email=t@t commit -q --allow-empty -m init
failures=0
run() { # branch, then VAR=value pairs for the fake
  local branch=$1; shift
  echo new > f.txt
  : > "$work/calls"
  env PATH="$work/bin:$PATH" CALLS="$work/calls" GH_TOKEN=x GITHUB_REPOSITORY=o/r GITHUB_REF_NAME="$branch" \
      GITHUB_HEAD_REF= GITHUB_SHA=abc FILE=f.txt MESSAGE='+ gen' HAS_SMOKE=1 DISPATCH=smoke.yml "$@" \
      bash "$script" > /dev/null 2>&1 || echo "     (the script exited non-zero)"
}
expect() { # name, extended regex that must appear among the calls; a leading ! means must not
  local name=$1 pattern=$2 want=1 got=0
  if [ "${pattern:0:1}" = '!' ]; then want=0; pattern=${pattern:1}; fi
  if grep -qE -- "$pattern" "$work/calls"; then got=1; fi
  if [ "$got" = "$want" ]; then echo "ok   $name"; else echo "FAIL $name"; failures=$((failures + 1)); fi
}
run topic
expect 'a commit on a working branch dispatches smoke.yml there' 'workflow run smoke.yml --repo o/r --ref topic$'
run topic HAS_SMOKE=
expect 'without smoke.yml it dispatches ci.yml'                  'workflow run ci.yml --repo o/r --ref topic$'
run topic DISPATCH=
expect 'an empty dispatch input dispatches nothing'              '!workflow run'
run merge-train
expect 'merge-train is left alone'                               '!-X PUT'
run main
expect 'on main the refresh branch is created from the run commit' 'git/refs -f ref=refs/heads/generated/refresh -f sha=abc'
expect 'on main the commit goes onto the refresh branch'         '-X PUT .*-f branch=generated/refresh'
expect 'on main nothing is committed to main'                    '!-f branch=main'
expect 'on main a refresh pull request is opened'                '-X POST repos/o/r/pulls .*head=generated/refresh'
expect 'on main the gate is dispatched on the refresh branch'    'workflow run smoke.yml --repo o/r --ref generated/refresh$'
run main REFRESH_EXISTS=1 BEHIND=3 OPEN_PR=1
expect 'a refresh branch behind main is reset to it'             '-X PATCH repos/o/r/git/refs/heads/generated/refresh -f sha=abc -F force=true'
expect 'an open refresh pull request is not opened twice'        '!-X POST repos/o/r/pulls '
run main REFRESH_EXISTS=1 BLOB="$(cd "$work/repo" && echo new | git hash-object --stdin)"
expect 'content already on the branch is not committed again'    '!-X PUT'
expect '... and dispatches nothing'                               '!workflow run'
echo new > f.txt; mkdir -p shots; echo a > shots/a.png; echo b > shots/b.png; : > "$work/calls"
env PATH="$work/bin:$PATH" CALLS="$work/calls" GH_TOKEN=x GITHUB_REPOSITORY=o/r GITHUB_REF_NAME=topic \
    GITHUB_HEAD_REF= GITHUB_SHA=abc FILE='f.txt shots/*.png' MESSAGE='+ gen' HAS_SMOKE=1 DISPATCH=smoke.yml \
    bash "$script" > /dev/null 2>&1 || echo "     (the script exited non-zero)"
expect 'several files and a glob are each committed'            'contents/shots/b.png -f message'
expect '... the plain one too'                                   'contents/f.txt -f message'
[ "$(grep -c 'workflow run' "$work/calls")" = 1 ] && echo "ok   ... and the gate is dispatched once" || { echo "FAIL ... and the gate is dispatched once"; failures=$((failures + 1)); }
exit "$failures"
