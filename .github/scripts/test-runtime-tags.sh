#!/usr/bin/env bash
# Exercise the promotion workflow with a local registry stub.
set -euo pipefail
writes="$(mktemp)"
trap 'rm -f "$writes"' EXIT
export writes

docker() {
  case "$3" in
    inspect)
      case "$4" in
        *@*)
          local build=123-1
          if [[ "$scenario" == legacy ]]; then echo '{}'; return; fi
          if [[ "$scenario" == mixed && "$4" == *-container ]]; then build=123-2; fi
          printf '{"config":{"Labels":{"app.onyx.sandbox-build":"%s"}}}\n' "$build"
          ;;
        *)
          if [[ "$scenario" == missing && "$4" == *:v1-container ]]; then
            echo 'not found' >&2
            return 1
          fi
          echo "sha256:${4##*:}"
          ;;
      esac
      ;;
    create)
      echo "$*" >> "$writes"
      if [[ "$scenario" == failure && "$*" == *'@sha256:v1' ]]; then return 1; fi
      ;;
    *) return 2 ;;
  esac
}
export -f docker

for scenario in mixed legacy missing failure success; do
  export scenario
  : > "$writes"
  status=0
  output="$(bash .github/scripts/promote-release.sh beta v1)" || status=$?
  case "$scenario" in
    success)
      [[ $status == 0 && $(wc -l < "$writes") -eq 5 ]] || exit 1
      grep -q '@sha256:v1-container$' "$writes"
      grep -q '@sha256:v1$' "$writes"
      ;;
    failure)
      [[ $status != 0 ]] || exit 1
      grep -q '@sha256:beta-container$' "$writes"
      grep -q '@sha256:beta$' "$writes"
      ;;
    *)
      [[ $status != 0 && ! -s "$writes" && "$output" == *"sandbox-gated build"* ]] || exit 1
      ;;
  esac
done
