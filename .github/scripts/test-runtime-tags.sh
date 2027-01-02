#!/usr/bin/env bash
# Exercise the promotion workflow with a local registry stub.
set -euo pipefail
writes="$(mktemp)"
pointer="$(mktemp)"
trap 'rm -f "$writes" "$pointer"' EXIT
export writes

docker() {
  case "$3" in
    inspect)
      case "$4" in
        *@*)
          local build=123-1
          if [[ "$scenario" == legacy ]]; then echo '{}'; return; fi
          if [[ "$scenario" == mixed && "$4" == *-container ]]; then build=123-2; fi
          local config='{"config":{"Labels":{"app.onyx.sandbox-build":"%s"}}}' arm64_build="$build"
          if [[ "$scenario" == mixed_platform ]]; then arm64_build=123-2; fi
          if [[ "$4" == *-container ]]; then
            # shellcheck disable=SC2059 # The format holds the JSON shape.
            printf "{\"linux/amd64\":$config,\"linux/arm64\":$config}\n" "$build" "$arm64_build"
          else
            # shellcheck disable=SC2059
            printf "$config\n" "$build"
          fi
          ;;
        *)
          if [[ "$scenario" == missing && "$4" == *:v1-container ]] ||
             [[ "$scenario" == missing_app && "$4" == */onyx-model-server:v1 ]] ||
             [[ "$scenario" == missing_edge && "$4" == *:edge-dev-container ]]; then
            echo "ERROR: docker.io/$4: not found" >&2
            return 1
          fi
          local ref="${4##*:}"
          if [[ "$4" == */craft-runtime:v1-dev* ]]; then ref="${ref/-dev/}"; fi
          echo "sha256:$ref"
          ;;
      esac
      ;;
    create)
      echo "$*" >> "$writes"
      if [[ "$scenario" == ecr && "$*" == *"@$runtime" ]]; then return 1; fi
      if [[ "$scenario" == app_failure && "$*" == *'onyx-model-server@sha256:v1' ]]; then return 1; fi
      if [[ "$scenario" == failure && "$*" == *'@sha256:v1' ]]; then return 1; fi
      ;;
    *) return 2 ;;
  esac
}
sleep() { :; }
export -f docker sleep

for scenario in missing_app app_failure mixed mixed_platform legacy missing failure success; do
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
    missing_app)
      [[ $status != 0 && ! -s "$writes" ]] || exit 1
      ;;
    app_failure)
      [[ $status != 0 ]] || exit 1
      for repo in craft-runtime onyx-web-server onyx-backend onyx-model-server; do
        grep -q "$repo@sha256:beta$" "$writes"
      done
      grep -q 'craft-runtime@sha256:beta-container$' "$writes"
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
  grep -Fqx "buildx imagetools create --prefer-index=false -t onyxdotapp/$repo:latest onyxdotapp/$repo@sha256:v1" "$writes"
done

# Only audited digests can enter the tag plan, even for a test registry
# whose host has a port. A failed second write restores both prior digests.
export runtime container arm64
runtime="sha256:$(printf '%064d' 1)"
container="sha256:$(printf '%064d' 2)"
arm64="sha256:$(printf '%064d' 3)"
repo=registry.example.org:5000/cache/runtime
tag=$repo:test
: > "$writes"
for bad in "" "latest" "sha256:short" "$container"; do
  if bash -euo pipefail -c 'source .github/scripts/runtime-tags.sh; publish_runtime "$@"' _ "$bad" "$container" "$arm64" "$tag"; then exit 1; fi
  if bash -euo pipefail -c 'source .github/scripts/runtime-tags.sh; publish_runtime "$@"' _ "$runtime" "$container" "$bad" "$tag"; then exit 1; fi
  [[ ! -s "$writes" ]] || exit 1
done
export scenario=ecr
status=0
bash -euo pipefail -c 'source .github/scripts/runtime-tags.sh; publish_runtime "$@"' _ "$runtime" "$container" "$arm64" "$tag" || status=$?
[[ $status != 0 && $(wc -l < "$writes") -eq 6 ]] || exit 1
grep -Fqx "buildx imagetools create --prefer-index=false -t $tag-container $repo@$container $repo@$arm64" "$writes"
grep -Fqx "buildx imagetools create --prefer-index=false -t $tag $repo@$runtime" "$writes"
for suffix in -container ""; do
  grep -Fqx "buildx imagetools create --prefer-index=false -t $tag$suffix $repo@sha256:test$suffix" "$writes"
done

# Simulate a remote that accepts the push but loses its acknowledgment.
export pointer
git() {
  case "$1" in
    push)
      [[ "$2" == --force-with-lease=refs/tags/edge:old && "$4" == new:refs/tags/edge ]] || return 1
      case "$scenario" in
        edge_success) echo new > "$pointer"; return 0 ;;
        edge_lost_ack) echo new > "$pointer" ;;
        edge_changed) echo other > "$pointer" ;;
      esac
      return 1
      ;;
    ls-remote)
      [[ "$scenario" != edge_unreadable ]] || return 1
      printf '%s\trefs/tags/edge\n' "$(cat "$pointer")"
      ;;
    *) return 2 ;;
  esac
}
export -f git
for scenario in edge_lost_ack missing_edge edge_git_failure edge_changed edge_unreadable edge_success; do
  export scenario
  echo old > "$pointer"
  : > "$writes"
  status=0
  output=$(bash -euo pipefail -c '
    source .github/scripts/runtime-tags.sh
    plan="$(resolve_release edge v1)"
    publish_images "$plan" remote old new
  ') || status=$?
  case "$scenario" in
    missing_edge)
      [[ $status != 0 && ! -s "$writes" && "$output" == *"Missing rollback digest"* ]] || exit 1
      ;;
    edge_git_failure)
      [[ $status != 0 && $(wc -l < "$writes") -eq 20 ]] || exit 1
      [[ $(grep -c '@sha256:edge' "$writes") -eq 10 ]] || exit 1
      ;;
    edge_changed|edge_unreadable)
      [[ $status != 0 && $(wc -l < "$writes") -eq 10 && "$output" == *"Check refs/tags/edge"* ]] || exit 1
      ;;
    edge_success|edge_lost_ack)
      [[ $status == 0 && $(cat "$pointer") == new && $(wc -l < "$writes") -eq 10 ]] || exit 1
      ;;
  esac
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

# Build, audit and publication select the same repository. A test without
# its own registry must fail before any Docker Hub operation.
source .github/scripts/runtime-tags.sh
[[ "$(runtime_repository false)" == onyxdotapp/craft-runtime ]] || exit 1
[[ "$(RUNS_ON_ECR_CACHE=registry:5000/test runtime_repository true)" == registry:5000/test ]] || exit 1
if RUNS_ON_ECR_CACHE="" runtime_repository true; then exit 1; fi
if runtime_repository ""; then exit 1; fi
