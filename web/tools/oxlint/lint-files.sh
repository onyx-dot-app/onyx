#!/usr/bin/env bash
# Lints the given repo paths with the web/ oxlint config. A few rules read other
# files, so CI, and a change to the lint setup or the API types, lint all of web/.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

files=()
for path in "$@"; do
  case "$path" in
    web/.oxlintrc.json | web/package.json | web/bun.lock | \
      web/tools/oxlint/* | web/lib/shared/src/api/openapi.ts)
      exec bun run oxlint
      ;;
    web/*) files+=("${path#web/}") ;;
  esac
done

if [[ -n "${CI:-}" ]]; then
  exec bun run oxlint
fi
if ((${#files[@]})); then
  exec bun run oxlint --no-error-on-unmatched-pattern -- "${files[@]}"
fi
