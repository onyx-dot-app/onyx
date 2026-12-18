#!/usr/bin/env bash
# Sourced by the release and promotion workflows.

# The digest of an image, or nothing when the tag does not exist. A
# registry error fails, so a lost read never looks like a missing
# image.
current_digest() {
  local attempt out
  for attempt in 1 2 3; do
    if out="$(docker buildx imagetools inspect "$1" --format '{{.Manifest.Digest}}' 2>&1)"; then
      if [[ "$out" != sha256:* || "$out" == *[[:space:]]* ]]; then
        echo "::error::Invalid digest for $1" >&2
        return 1
      fi
      echo "${out}"
      return 0
    fi
    if [[ "$out" == *"$1: not found" ]]; then
      return 0
    fi
    if (( attempt < 3 )); then sleep $((attempt * 10)); fi
  done
  echo "${out}" >&2
  return 1
}

runtime_repo=onyxdotapp/craft-runtime

# Only the publication job sets this label, after the sandbox gate passes.
sandbox_build() {
  docker buildx imagetools inspect "$runtime_repo@$1" --format '{{json .Image}}' |
    jq -r '.config.Labels["app.onyx.sandbox-build"] // empty'
}

retry() {
  local attempt
  for attempt in 1 2 3; do
    if "$@"; then return 0; fi
    echo "Attempt ${attempt} failed: $*"
    if (( attempt < 3 )); then sleep $((attempt * 10)); fi
  done
  return 1
}

# Resolve every source before changing any alias. Edge can skip an incomplete
# candidate (1), but must stop on a registry or configuration error (2).
resolve_release() {
  local alias_tag="$1" version="$2" applications_only="${3:-false}"
  local repo suffix digest base container build container_build release_base release_container
  local variants=("")
  if [[ "$alias_tag" == edge ]]; then variants+=(-dev); fi
  if [[ "$applications_only" != true ]]; then
    for suffix in "${variants[@]}"; do
      container="$(current_digest "$runtime_repo:$version$suffix-container")" || return 2
      base="$(current_digest "$runtime_repo:$version$suffix")" || return 2
      [[ -n "$base" && -n "$container" ]] || return 1
      if [[ -z "$suffix" ]]; then
        build="$(sandbox_build "$base")" || return 2
        container_build="$(sandbox_build "$container")" || return 2
        [[ -n "$build" && "$build" == "$container_build" ]] || return 1
        release_base="$base"
        release_container="$container"
      else
        [[ "$base" == "$release_base" && "$container" == "$release_container" ]] || return 1
      fi
      echo "$runtime_repo:$alias_tag$suffix-container $container"
      echo "$runtime_repo:$alias_tag$suffix $base"
    done
  fi
  for repo in onyxdotapp/onyx-web-server onyxdotapp/onyx-backend onyxdotapp/onyx-model-server; do
    for suffix in "${variants[@]}"; do
      digest="$(current_digest "$repo:$version$suffix")" || return 2
      [[ -n "$digest" ]] || return 1
      echo "$repo:$alias_tag$suffix $digest"
    done
  done
}

copy_digest() {
  retry docker buildx imagetools create --prefer-index=false -t "$1" "${1%:*}@$2"
}

# Docker Hub updates one tag per request. Snapshot the entire set before
# writing and roll back attempted writes, including an ambiguous failed push.
publish_images() (
  set -euo pipefail
  # Each row contains the destination tag and either a pinned digest or
  # a checked local image. Keep the rollback state inside this subshell.
  plan="$1"
  edge_remote="${2:-}"
  targets=() sources=() previous=()
  while read -r target source; do
    [[ -n "$target" && -n "$source" ]] || exit 1
    targets+=("$target")
    sources+=("$source")
    old="$(current_digest "$target")"
    # The Git edge tag must always have a complete rollback set.
    if [[ -z "$old" && -n "$edge_remote" ]]; then
      echo "::error::Missing rollback digest for $target"
      exit 1
    fi
    previous+=("$old")
  done <<< "$plan"

  # shellcheck disable=SC2329 # Called by the EXIT trap.
  restore_images() {
    trap - EXIT
    for ((i=last; i>=0; i--)); do
      target="${targets[i]}"
      old="${previous[i]}"
      if [[ -n "$old" ]]; then
        copy_digest "$target" "$old" || echo "::error::Could not restore $target to $old"
      else
        echo "::warning::Check new tag $target before retrying publication."
      fi
    done
    exit 1
  }
  last=-1
  trap restore_images EXIT
  for i in "${!targets[@]}"; do
    last=$i
    target="${targets[i]}"
    if [[ "${sources[i]}" == sha256:* ]]; then
      copy_digest "$target" "${sources[i]}"
    else
      docker tag "${sources[i]}" "$target"
      docker push "$target"
    fi
  done
  # Once Git can accept the push, a local error can no longer prove that
  # rollback is safe. Only restore after confirming the old ref remotely.
  trap - EXIT
  [[ -n "$edge_remote" ]] || exit 0
  old_ref="$3"
  new_ref="$4"
  ref=refs/tags/edge
  if retry git push "--force-with-lease=$ref:$old_ref" "$edge_remote" "$new_ref:$ref"; then
    exit 0
  fi
  if remote="$(git ls-remote --refs "$edge_remote" "$ref")"; then
    if [[ "$remote" == "$new_ref"$'\t'"$ref" ]]; then
      echo "The remote accepted $ref at $new_ref."
      exit 0
    fi
    if [[ "$remote" == "$old_ref"$'\t'"$ref" || ( -z "$old_ref" && -z "$remote" ) ]]; then
      echo "::error::$ref did not move. Restoring the previous images."
      restore_images
    fi
  fi
  echo "::error::Check refs/tags/edge before retrying. Could not confirm $old_ref or $new_ref. Leaving the promoted images in place."
  exit 1
)

publish_runtime() {
  local tag plan=""
  for tag in "$@"; do
    plan+="$tag-container $runtime_repo:release-check-container"$'\n'
    plan+="$tag $runtime_repo:release-check"$'\n'
  done
  publish_images "${plan%$'\n'}"
}
