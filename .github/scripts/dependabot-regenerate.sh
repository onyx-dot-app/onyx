#!/usr/bin/env bash
# Regenerates the lockfiles and exports that CI checks, for the changed paths
# given as arguments. Package managers can run package code, so run this
# without secrets.
set -euo pipefail

uv_project=false
bun_projects=""
for path in "$@"; do
  case "${path}" in
    pyproject.toml | uv.lock | backend/requirements/*)
      uv_project=true
      ;;
    package.json | */package.json | bun.lock | */bun.lock)
      # A workspace member, such as widget/, is locked by its workspace root.
      dir="$(dirname "${path}")"
      while [ ! -f "${dir}/bun.lock" ] && [ "${dir}" != "." ]; do
        dir="$(dirname "${dir}")"
      done
      if [ -f "${dir}/bun.lock" ]; then
        bun_projects+="${dir}"$'\n'
      fi
      ;;
  esac
done

while IFS= read -r dir; do
  [ -z "${dir}" ] || bun install --lockfile-only --ignore-scripts --cwd "${dir}"
done < <(sort -u <<< "${bun_projects}")

if [ "${uv_project}" = true ]; then
  # prek exits 1 when a hook rewrites a file, so the second run must find the
  # files current. uvx, not the checkout's lock: an older branch can predate
  # the prek dependency group.
  uvx prek@0.5.10 run uv-lock uv-export --all-files \
    || uvx prek@0.5.10 run uv-lock uv-export --all-files
fi
