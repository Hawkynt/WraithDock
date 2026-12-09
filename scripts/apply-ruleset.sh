#!/usr/bin/env bash
# Puts a repository under the merge train (CONTRIBUTING.md, "The merge train"):
#   - squash merges only, the pull request title and description as the commit, branches deleted
#     after the merge;
#   - one ruleset on the default branch, "main through the merge train": no deletion, no force push,
#     linear history, signed commits, changes only through a pull request, and the required status
#     `train/full`, which only the train sets;
#   - automation never bypasses it: release.yml proposes its CHANGELOG as a pull request like any other
#     generated file. The admin role may bypass the checks on a pull request — never on a push — for
#     the one case the train cannot land without an App token: a pull request labelled merge-manually
#     because it changes .github/workflows;
#   - workflows may open pull requests: the refresh after a landing proposes regenerated documents
#     and images as one, and the train merges it;
#   - the rulesets and classic branch protection it replaces are removed.
# Run it only after the repository's train.yml is on its default branch, or nothing can merge.
#
#   scripts/apply-ruleset.sh Hawkynt/Polypiler [Hawkynt/Other ...]
set -euo pipefail
NAME='main through the merge train'
REPLACED='DontDelete|Reviewed by Hawkynt'

for repo in "$@"; do
  echo "== $repo"
  gh api --method PATCH "repos/$repo" --silent \
    -F allow_squash_merge=true -F allow_merge_commit=false -F allow_rebase_merge=false \
    -F delete_branch_on_merge=true -F allow_update_branch=true \
    -f squash_merge_commit_title=PR_TITLE -f squash_merge_commit_message=PR_BODY

  gh api --method PUT "repos/$repo/actions/permissions/workflow" --silent \
    -f default_workflow_permissions=read -F can_approve_pull_request_reviews=true

  ruleset=$(jq -n --arg name "$NAME" '{
    name: $name, target: "branch", enforcement: "active",
    conditions: {ref_name: {include: ["~DEFAULT_BRANCH"], exclude: []}},
    bypass_actors: [{actor_id: 5, actor_type: "RepositoryRole", bypass_mode: "pull_request"}],
    rules: [
      {type: "deletion"}, {type: "non_fast_forward"}, {type: "required_linear_history"},
      {type: "required_signatures"},
      {type: "pull_request", parameters: {
        required_approving_review_count: 0, dismiss_stale_reviews_on_push: false,
        require_code_owner_review: false, require_last_push_approval: false,
        required_review_thread_resolution: false, allowed_merge_methods: ["squash"]}},
      {type: "required_status_checks", parameters: {
        strict_required_status_checks_policy: false, do_not_enforce_on_create: false,
        required_status_checks: [{context: "train/full"}]}}
    ]}')

  existing=$(gh api "repos/$repo/rulesets" --jq ".[] | select(.name == \"$NAME\") | .id")
  if [ -n "$existing" ]; then
    gh api --method PUT "repos/$repo/rulesets/$existing" --input - --silent <<<"$ruleset"
  else
    gh api --method POST "repos/$repo/rulesets" --input - --silent <<<"$ruleset"
  fi

  gh api "repos/$repo/rulesets" --jq ".[] | select(.name | test(\"^($REPLACED)\$\")) | .id" |
  while read -r id; do
    gh api --method DELETE "repos/$repo/rulesets/$id" --silent && echo "   removed ruleset $id"
  done

  branch=$(gh api "repos/$repo" --jq .default_branch)
  if gh api "repos/$repo/branches/$branch/protection" --silent 2>/dev/null; then
    gh api --method DELETE "repos/$repo/branches/$branch/protection" --silent && echo "   removed classic protection"
  fi
  echo "   ruleset '$NAME' active on $branch"
done
