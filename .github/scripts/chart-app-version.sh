#!/usr/bin/env bash
# Prints the appVersion for a published onyx chart: the highest stable Onyx
# tag (vX.Y.Z) among the local tags, or "latest" when there is none. A default
# install of the chart (empty global.version) runs the images of this release.
# The chart takes the Craft Firecracker image tags from it
# (onyx.craftFcReleaseTag).
#
# --require-images skips tags whose Onyx images are not in the registry yet: a
# tag exists before its image build ends, and a failed build publishes none.
# It checks the newest few tags and fails when none has its images.
#
# usage: chart-app-version.sh [--require-images]   (run in a checkout that has all tags)
set -euo pipefail

require_images=false
if [ "${1:-}" = "--require-images" ]; then
  require_images=true
fi

images_exist() {
  local image
  for image in onyx-backend onyx-web-server onyx-model-server; do
    docker manifest inspect "onyxdotapp/${image}:$1" >/dev/null 2>&1 || return 1
  done
}

tags="$(
  git tag --list 'v*' \
    | grep -E '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' \
    | sort -t. -k1.2,1nr -k2,2nr -k3,3nr \
    || true
)"
if [ -z "${tags}" ]; then
  printf 'latest\n'
  exit 0
fi
if [ "${require_images}" = false ]; then
  printf '%s\n' "${tags%%$'\n'*}"
  exit 0
fi

checked=0
while IFS= read -r tag; do
  if images_exist "${tag}"; then
    printf '%s\n' "${tag}"
    exit 0
  fi
  echo "skipping ${tag}: its Onyx images are not published" >&2
  checked=$((checked + 1))
  if [ "${checked}" -ge 5 ]; then
    break
  fi
done <<< "${tags}"
echo "no recent stable tag has its Onyx images published" >&2
exit 1
