#!/usr/bin/env bash
# Exercise the promotion workflow with a local registry stub.
set -euo pipefail
writes="$(mktemp)"
trap 'rm -f "$writes"' EXIT
export writes

docker() {
  case "$1" in
    tag) return 0 ;;
    push)
      echo "$*" >> "$writes"
      [[ "$2" == *-container ]]
      return
      ;;
  esac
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

# Explicit application recovery must not inspect or write a runtime tag.
export scenario=missing
: > "$writes"
APPLICATIONS_ONLY=true bash .github/scripts/promote-release.sh latest v1
[[ $(wc -l < "$writes") -eq 3 ]] || exit 1
for repo in onyx-web-server onyx-backend onyx-model-server; do
  grep -Fqx "buildx imagetools create -t onyxdotapp/$repo:latest onyxdotapp/$repo:v1" "$writes"
done

# Fail the base push after the container push succeeds. Both saved digests
# belong to the test registry, including when its host has a port.
export scenario=ecr
: > "$writes"
tag=registry.example.org:5000/cache/runtime:test
status=0
bash -euo pipefail -c 'source .github/scripts/runtime-tags.sh; publish_pair "$1"' _ "$tag" || status=$?
[[ $status != 0 && $(wc -l < "$writes") -eq 4 ]] || exit 1
for suffix in -container ""; do
  grep -Fqx "buildx imagetools create --prefer-index=false -t $tag$suffix registry.example.org:5000/cache/runtime@sha256:test$suffix" "$writes"
done

# The release job and manual promotions must hold the same lock through
# rollback. Check the workflow boundary so application writes are covered too.
for workflow in deployment docker-tag-latest docker-tag-beta; do
  header="$(sed '/^jobs:/,$d' ".github/workflows/$workflow.yml")"
  grep -q '^concurrency:$' <<< "$header"
  if [[ "$workflow" == deployment ]]; then
    grep -Fq "&& 'promote-release-images' ||" <<< "$header"
  else
    grep -qx '  group: promote-release-images' <<< "$header"
  fi
  grep -qx '  queue: max' <<< "$header"
done
