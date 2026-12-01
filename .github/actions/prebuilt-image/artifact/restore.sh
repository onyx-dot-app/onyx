#!/usr/bin/env bash
set -euo pipefail

workflow_path=${GITHUB_WORKFLOW_REF#"$GITHUB_REPOSITORY/"}
workflow_path=${workflow_path%@*}
api="repos/$GITHUB_REPOSITORY/actions"
zip=$(mktemp)
trap 'rm -f "$zip"' EXIT

scope=$1
branch=main
if [[ "$scope" != main ]]; then
  branch=$HEAD_BRANCH
fi
name="$ARTIFACT_PREFIX$scope"
artifacts=$(timeout 8 gh api --method GET "$api/artifacts" \
  -f name="$name" -F per_page=100)

# Names are caller-controlled. Check GitHub's record of the producer.
candidates=$(jq -r --arg name "$name" --argjson repo "$GITHUB_REPOSITORY_ID" --arg branch "$branch" '
  .artifacts[]
  | select(.name == $name and .expired == false and .size_in_bytes <= 1024)
  | select(.workflow_run.repository_id == $repo and .workflow_run.head_repository_id == $repo)
  | select(.workflow_run.head_branch == $branch)
  | [.id, .workflow_run.id] | @tsv
' <<< "$artifacts")

# Exit 3 for an ordinary miss. Other failures get a workflow warning.
result=3
while IFS=$'\t' read -r artifact_id run_id; do
  [[ -n "$artifact_id" ]] || break
  if ! run=$(timeout 8 gh api "$api/runs/$run_id"); then
    result=1
    continue
  fi
  if ! jq -e --arg workflow "$workflow_path" --arg scope "$scope" --arg pr "$PR_NUMBER" '
    .path == $workflow and
    (if $scope == "main" then .event == "push" and .head_branch == "main"
     else .event == "pull_request" and any(.pull_requests[]; (.number | tostring) == $pr) end)
  ' <<< "$run" >/dev/null; then
    continue
  fi

  if [[ "$scope" == main ]]; then
    # The run API reports the short ref name for both branch and tag pushes.
    sha=$(jq -r '.head_sha' <<< "$run")
    [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || continue
    if ! status=$(timeout 8 gh api "repos/$GITHUB_REPOSITORY/compare/$sha...refs%2Fheads%2Fmain?per_page=1" --jq '.status'); then
      result=1
      continue
    fi
    [[ "$status" == identical || "$status" == ahead ]] || continue
  fi

  if ! curl --fail --silent --show-error --location --max-time 8 --max-filesize 1024 \
       -H "Authorization: Bearer $GH_TOKEN" \
       "$GITHUB_API_URL/$api/artifacts/$artifact_id/zip" -o "$zip"; then
    result=1
    continue
  fi
  if digest=$(unzip -p "$zip" digest | head -c 72) &&
     [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] &&
     timeout 8 docker buildx imagetools inspect "$IMAGE_REPO@$digest" >/dev/null; then
    echo "Reusing $IMAGE_REPO@$digest from $scope workflow run $run_id"
    echo "digest=$digest" >> "$GITHUB_OUTPUT"
    exit 0
  fi
done <<< "$candidates"
exit "$result"
