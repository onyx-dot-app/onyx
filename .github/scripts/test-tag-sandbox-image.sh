#!/usr/bin/env bash
# Exercise the registry boundary without pushing to Docker Hub.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
writes=$(mktemp)
trap 'rm -f "$writes"' EXIT
export writes
export REGISTRY_IMAGE=onyxdotapp/craft-fc-host-agent IMAGE_TAG=v1.0.0
DIGEST="sha256:$(printf '%064d' 1)"
export DIGEST
docker() {
  case "$3" in
    inspect)
      case "$scenario" in
        missing) echo "ERROR: docker.io/$4: not found" >&2; return 1 ;;
        matching) echo "$DIGEST" ;;
        conflict) printf 'sha256:%064d\n' 2 ;;
        denied) echo "unauthorized" >&2; return 1 ;;
      esac
      ;;
    create) echo "$*" >> "$writes" ;;
    *) return 2 ;;
  esac
}
sleep() { :; }
export -f docker sleep
for scenario in missing matching conflict denied; do
  export scenario
  : > "$writes"
  status=0
  output=$(bash -euo pipefail -c 'source .github/scripts/runtime-tags.sh; tag_sandbox_image "$@"' _ "$REGISTRY_IMAGE:$IMAGE_TAG" "$DIGEST" 2>&1) || status=$?
  case "$scenario" in
    missing)
      [[ $status == 0 && $(wc -l < "$writes") -eq 1 ]]
      grep -Fxq "buildx imagetools create --prefer-index=false -t $REGISTRY_IMAGE:$IMAGE_TAG $REGISTRY_IMAGE@$DIGEST" "$writes"
      ;;
    matching) [[ $status == 0 && ! -s "$writes" ]] ;;
    conflict) [[ $status != 0 && ! -s "$writes" && "$output" == *"Refusing to replace"* ]] ;;
    denied) [[ $status != 0 && ! -s "$writes" && "$output" == *unauthorized* ]] ;;
  esac
done
