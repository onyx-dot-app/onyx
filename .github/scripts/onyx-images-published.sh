#!/usr/bin/env bash
# Exits 0 when the Onyx images that a default chart install pulls exist in the
# registry for the tag, else 1. A tag exists before its image build ends, and a
# failed build publishes none.
#
# usage: onyx-images-published.sh <tag>
set -euo pipefail

tag="${1:?usage: onyx-images-published.sh <tag>}"
for image in onyx-backend onyx-web-server onyx-model-server; do
  docker manifest inspect "onyxdotapp/${image}:${tag}" >/dev/null 2>&1 || exit 1
done
