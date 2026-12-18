#!/usr/bin/env bash
set -euo pipefail
source .github/scripts/runtime-tags.sh

alias_tag="$1"
version="$2"
if [[ "${APPLICATIONS_ONLY:-false}" != true ]]; then
  base="$(current_digest "$runtime_repo:$version")"
  container="$(current_digest "$runtime_repo:$version-container")"
  if [[ -z "$base" || -z "$container" ]] || ! checked_pair "$base" "$container"; then
    echo "::error::$version requires both runtime images from one sandbox-gated build."
    exit 1
  fi

  publish_pair "$runtime_repo:$alias_tag" "$base" "$container"
fi

for repo in onyxdotapp/onyx-web-server onyxdotapp/onyx-backend onyxdotapp/onyx-model-server; do
  docker buildx imagetools create -t "$repo:$alias_tag" "$repo:$version"
done
