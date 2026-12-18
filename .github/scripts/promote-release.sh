#!/usr/bin/env bash
set -euo pipefail
source .github/scripts/runtime-tags.sh

if ! plan="$(resolve_release "$1" "$2" "${APPLICATIONS_ONLY:-false}")"; then
  echo "::error::Cannot promote $2. Check application images and the sandbox-gated build pair."
  exit 1
fi
publish_images "$plan"
