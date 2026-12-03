#!/usr/bin/env bash
# Regenerates the lockfiles and exports that CI checks, for the changed paths
# given as arguments. Package managers can run package code, so run this
# without secrets.
set -euo pipefail

# Prints the nearest directory at or above the path's directory that holds the
# given file, or nothing.
owner_dir() {
  local dir
  dir="$(dirname "$1")"
  while [ ! -f "${dir}/$2" ] && [ "${dir}" != "." ]; do
    dir="$(dirname "${dir}")"
  done
  if [ -f "${dir}/$2" ]; then
    echo "${dir}"
  fi
}

uv_project=false
bun_projects=""
go_modules=""
for path in "$@"; do
  case "${path}" in
    pyproject.toml | uv.lock | backend/requirements/*)
      uv_project=true
      ;;
    package.json | */package.json | bun.lock | */bun.lock)
      # A workspace member, such as widget/, is locked by its workspace root.
      bun_projects+="$(owner_dir "${path}" bun.lock)"$'\n'
      ;;
    go.mod | */go.mod | *.go)
      go_modules+="$(owner_dir "${path}" go.mod)"$'\n'
      ;;
  esac
done

while IFS= read -r dir; do
  [ -z "${dir}" ] || bun install --lockfile-only --ignore-scripts --cwd "${dir}"
done < <(sort -u <<< "${bun_projects}")

# The Golang Tests workflow fails when `go mod tidy` changes go.mod or go.sum.
while IFS= read -r dir; do
  [ -z "${dir}" ] || (cd "${dir}" && go mod tidy)
done < <(sort -u <<< "${go_modules}")

if [ "${uv_project}" = true ]; then
  # prek exits 1 when a hook rewrites a file, so the second run must find the
  # files current. uvx, not the checkout's lock: an older branch can predate
  # the prek dependency group.
  uvx prek@0.5.10 run uv-lock uv-export --all-files \
    || uvx prek@0.5.10 run uv-lock uv-export --all-files
fi
