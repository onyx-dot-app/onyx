#!/usr/bin/env bash
# Scan a browser shipped in an image through its CycloneDX inventory,
# independently of Debian's inventory.
#
# usage: audit-browser-sbom.sh <image> <inventory path in image> [--require-stable]
# --require-stable also fails when the browser is older than the current stable Chrome.
# A critical finding fails the audit unless the audit allowlist that
# `ods audit image` applies accepts it. AUDIT_IGNORE_URL overrides the
# allowlist location (an s3:// URL or a local file; empty means none).
set -euo pipefail

image="$1"
sbom="$2"
require_stable="${3:-}"
case "$require_stable" in
  "" | --require-stable) ;;
  *) echo "usage: $0 <image> <inventory path in image> [--require-stable]" >&2; exit 1 ;;
esac
inventory="$(mktemp -d)"
container=""
cleanup() {
  if [ -n "$container" ]; then docker rm "$container" >/dev/null; fi
  rm -rf "$inventory"
}
trap cleanup EXIT
container="$(docker create "$image")"
docker cp "$container:$sbom" "$inventory/browser.cdx.json"
if ! installed="$(jq -er '
  .components | select(length == 1) | .[0]
  | select(.name == "chrome" and .cpe == ("cpe:2.3:a:google:chrome:" + .version + ":*:*:*:*:*:*:*"))
  | .version
' "$inventory/browser.cdx.json")"; then
  echo "Invalid browser inventory $sbom: expected one Chrome component with a version-specific Google Chrome CPE." >&2
  exit 1
fi
# New Chrome advisories can precede the vulnerability database's CPE ranges.
# The sandbox requires the current stable release or newer as well as a clean scan.
if [ "$require_stable" = --require-stable ]; then
  if ! latest="$("$(dirname "$0")/chrome-stable-version.sh")"; then
    echo "Could not read the current stable Chrome version." >&2
    exit 1
  fi
  if [ "$(printf '%s\n' "$latest" "$installed" | sort -V | head -n 1)" != "$latest" ]; then
    echo "Sandbox Chrome ${installed} is older than current stable ${latest}; run .github/scripts/update-sandbox-browser.sh on install-browser.sh." >&2
    exit 1
  fi
fi
docker_args=(--rm --env GRYPE_CHECK_FOR_APP_UPDATE=false)
if [ -n "${SSL_CERT_FILE:-}" ]; then
  docker_args+=(--mount "type=bind,source=${SSL_CERT_FILE},target=/certs/ca.pem,readonly" --env SSL_CERT_FILE=/certs/ca.pem)
fi
docker run "${docker_args[@]}" \
  --mount "type=bind,source=${inventory},target=/inventory,readonly" \
  "${BASE_IMAGE_REGISTRY:-docker.io}/anchore/grype:v0.121.1@sha256:6b06708b036f74b2cd70e94b706b4586af96d1932e6ac46255940b2e39dd44a9" \
  sbom:/inventory/browser.cdx.json --output json >"$inventory/report.json"

# Like `ods audit image`, an allowlist that cannot be read suppresses nothing.
ignore_url="${AUDIT_IGNORE_URL-s3://onyx-internal-tools/audit/ignores.json}"
ignores='[]'
if [ -n "$ignore_url" ]; then
  case "$ignore_url" in
    s3://*) fetch=(aws s3 cp --quiet "$ignore_url" "$inventory/ignores.json") ;;
    *) fetch=(cp "$ignore_url" "$inventory/ignores.json") ;;
  esac
  if ! "${fetch[@]}" || ! ignores="$(jq -ce '.ignores // [] | arrays' "$inventory/ignores.json")"; then
    echo "Could not read the allowlist from ${ignore_url}; continuing with no suppressions." >&2
    ignores='[]'
  fi
fi
# The allowlist rules of `ods audit image`: an entry matches the advisory id or
# a related id, case-insensitively, within its optional ecosystem, through its
# inclusive expiry date. A malformed date never expires.
# shellcheck disable=SC2016 # jq variables, not shell ones
filter='
  def allowlisted($match):
    [$match.vulnerability.id, $match.relatedVulnerabilities[]?.id] | map(ascii_downcase) as $ids
    | any($ignores[];
        (.id // "") != ""
        and ((.expires // "") as $expires
          | $expires == "" or ($expires | test("^[0-9]{4}-[0-9]{2}-[0-9]{2}$") | not) or $expires >= $today)
        and ((.ecosystem // "") == "" or (.ecosystem | ascii_downcase) == ($match.artifact.type | ascii_downcase))
        and (.id | ascii_downcase) as $id | $ids | index($id) != null);
  .matches | arrays | map(. + {allowlisted: allowlisted(.)})
'
matches="$(jq -ce --argjson ignores "$ignores" --arg today "$(date -u +%F)" "$filter" "$inventory/report.json")"
jq -r '.[] | [.artifact.name, .artifact.version, .vulnerability.id, .vulnerability.severity, (if .allowlisted then "allowlisted" else "" end)] | @tsv' <<<"$matches"
blocking="$(jq '[.[] | select((.vulnerability.severity | ascii_downcase) == "critical" and (.allowlisted | not))] | length' <<<"$matches")"
if [ "$blocking" -gt 0 ]; then
  echo "${blocking} critical vulnerabilities that the allowlist does not accept in ${sbom}" >&2
  exit 1
fi
