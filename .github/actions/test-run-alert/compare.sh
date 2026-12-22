#!/usr/bin/env bash
# Decides whether a test run posts to Slack. Writes `title` and `details`
# to GITHUB_OUTPUT when it does. See action.yml.
set -uo pipefail

REMIND_EVERY=3
MAX_LISTED=15

# Prints "job / step" for each failed job of a run, sorted.
failed_jobs() {
  # shellcheck disable=SC2016 # $steps is a jq variable.
  gh api --paginate "repos/${REPO}/actions/runs/$1/jobs?per_page=100" --jq '
    def failed: .conclusion == "failure" or .conclusion == "cancelled";
    .jobs[] | select(failed)
    | ([.steps[]? | select(failed) | .name] | join(", ")) as $steps
    | if $steps == "" then .name else "\(.name) / \($steps)" end' | sort -u
}

# Conclusion and ID of the earlier runs of the same event, newest first. Cancelled and
# skipped runs do not change the state. When GitHub does not answer, the list
# is empty and a failure posts.
runs=""
if workflow_id="$(gh api "repos/${REPO}/actions/runs/${RUN_ID}" --jq '.workflow_id')"; then
  # With 99 earlier failures, every later run is a third one and posts.
  runs="$(gh api "repos/${REPO}/actions/workflows/${workflow_id}/runs?event=${EVENT}&branch=${BRANCH}&status=completed&per_page=99" \
    --jq ".workflow_runs[] | select(.id < ${RUN_ID}) | select(.conclusion == \"success\" or .conclusion == \"failure\") | \"\(.conclusion) \(.id)\"")" || runs=""
fi

read -r previous previous_id <<<"$runs"
streak=1
while read -r conclusion _; do
  [ "$conclusion" = failure ] || break
  streak=$((streak + 1))
done <<<"$runs"

# A job that reaches its time limit is "cancelled". A cancelled workflow does
# not start the alert job, so a cancelled result here is a time limit.
[ "$RESULT" != cancelled ] || RESULT=failure

title=""
details=""
if [ "$RESULT" = success ] && [ "$previous" = failure ]; then
  title="✅ ${NAME} recovered"
elif [ "$RESULT" = failure ]; then
  failed="$(failed_jobs "$RUN_ID")" || failed=""
  if [ "$previous" != failure ]; then
    title="🚨 ${NAME} failed!"
  elif [ -n "$failed" ] && previous_failed="$(failed_jobs "$previous_id")" && [ "$failed" != "$previous_failed" ]; then
    title="🚨 ${NAME} failed in a different job!"
  elif [ $(((streak - 1) % REMIND_EVERY)) -eq 0 ]; then
    title="🚨 ${NAME} still fail: ${streak} runs in a row"
  fi
  if [ -n "$title" ] && [ -n "$failed" ]; then
    details="*Failed jobs:*"$'\n'"$(head -n "$MAX_LISTED" <<<"$failed")"
    more=$(($(wc -l <<<"$failed") - MAX_LISTED))
    [ "$more" -le 0 ] || details+=$'\n'"and ${more} more"
  fi
  if [ -n "$title" ] && [ -n "$DETAILS" ]; then
    details+="${details:+$'\n\n'}${DETAILS}"
  fi
fi

echo "Result: ${RESULT}. Previous: ${previous:-none}. Failed runs in a row: ${streak}. Post: ${title:-no}"
{
  echo "title=${title}"
  echo "details<<TEST_RUN_ALERT_EOF"
  printf '%s\n' "$details"
  echo "TEST_RUN_ALERT_EOF"
} >>"$GITHUB_OUTPUT"
