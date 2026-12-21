#!/usr/bin/env bash
# Prints the onyx chart version that an Onyx release tag publishes: vX.Y.Z
# publishes chart X.Y.Z, built from the chart at that tag. Prints nothing for a
# tag that publishes no chart: not a stable vX.Y.Z tag, or a release before
# v6.0.0. Before v6, customers use the charts that main publishes (0.x).
#
# usage: chart-release-version.sh <tag>
set -euo pipefail

tag="${1:?usage: chart-release-version.sh <tag>}"
if [[ "$tag" =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] \
  && (( BASH_REMATCH[1] >= 6 )); then
  printf '%s\n' "${tag#v}"
fi
