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

runtime_repository() {
  case "$1" in
    false) echo "$runtime_repo" ;;
    true)
      if [[ -z "${RUNS_ON_ECR_CACHE:-}" ]]; then
        echo "::error::Missing test registry" >&2
        return 1
      fi
      echo "$RUNS_ON_ECR_CACHE"
      ;;
    *) echo "::error::Missing test run classification" >&2; return 1 ;;
  esac
}

# Both audited variants must come from the same release build.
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
  # Each row contains a destination tag and the digest to publish.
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
    copy_digest "$target" "${sources[i]}"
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
  local runtime="$1" container="$2" tag plan=""
  shift 2
  if [[ ! "$runtime" =~ ^sha256:[a-f0-9]{64}$ || ! "$container" =~ ^sha256:[a-f0-9]{64}$ || "$runtime" == "$container" ]]; then
    echo "::error::Expected two distinct audited sandbox digests" >&2
    return 1
  fi
  for tag in "$@"; do
    plan+="$tag-container $container"$'\n'
    plan+="$tag $runtime"$'\n'
  done
  publish_images "${plan%$'\n'}"
}

# A retry may find that the previous attempt already tagged the audited image.
# Host agent and root drive tags never move to a different digest.
tag_sandbox_image() {
  local target=$1 digest=$2 current
  [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] || return 1
  current="$(current_digest "$target")" || return 1
  if [[ "$current" == "$digest" ]]; then
    echo "$target already points to $digest."
  elif [[ -n "$current" ]]; then
    echo "::error::Refusing to replace $target at $current. Publish a new version." >&2
    return 1
  else
    docker buildx imagetools create --prefer-index=false -t "$target" "${target%:*}@$digest"
  fi
}
