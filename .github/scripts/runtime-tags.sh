#!/usr/bin/env bash
# Sourced by the release and promotion workflows.

# The digest of an image, or nothing when the tag does not exist. A
# registry error fails, so a lost read never looks like a missing
# image.
current_digest() {
  local attempt out
  for attempt in 1 2 3; do
    if out="$(docker buildx imagetools inspect "$1" --format '{{.Manifest.Digest}}' 2>&1)"; then
      echo "${out}"
      return 0
    fi
    if grep -qi 'not found' <<< "${out}"; then
      return 0
    fi
    sleep $((attempt * 10))
  done
  echo "${out}" >&2
  return 1
}

runtime_repo=onyxdotapp/craft-runtime

# Only the publication job sets this label, after the sandbox gate passes.
sandbox_build() {
  docker buildx imagetools inspect "$runtime_repo@$1" --format '{{json .Image}}' |
    jq -er '.config.Labels["app.onyx.sandbox-build"] | strings | select(length > 0)'
}

checked_pair() {
  local base container
  base="$(sandbox_build "$1")" && container="$(sandbox_build "$2")" && [[ "$base" == "$container" ]]
}

write_variant() {
  local tag="$1" suffix="$2" digest="$3"
  if [[ -n "$digest" ]]; then
    docker buildx imagetools create --prefer-index=false -t "$tag$suffix" "$runtime_repo@$digest"
  else
    docker tag "$runtime_repo:release-check$suffix" "$tag$suffix" && docker push "$tag$suffix"
  fi
}

# Write the base tag last. Docker Hub has no atomic multi-tag push.
# Restore existing tags on failure. Never delete a shared manifest.
publish_pair() (
  set -euo pipefail
  tag="$1"
  previous="$(current_digest "$tag")"
  previous_container="$(current_digest "$tag-container")"
  # shellcheck disable=SC2329 # Called by the EXIT trap.
  restore_pair() {
    trap - EXIT
    for suffix in -container ""; do
      old="$previous"
      if [[ -n "$suffix" ]]; then old="$previous_container"; fi
      if [[ -n "$old" ]]; then
        write_variant "$tag" "$suffix" "$old" || echo "::error::Could not restore $tag$suffix to $old"
      else
        echo "::warning::Check new tag $tag$suffix before retrying publication."
      fi
    done
    exit 1
  }
  trap restore_pair EXIT
  write_variant "$tag" -container "${3:-}"
  write_variant "$tag" "" "${2:-}"
  trap - EXIT
)
