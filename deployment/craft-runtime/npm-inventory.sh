#!/usr/bin/env bash
# npm sbom rejects the unversioned global root. Query the installed trees so
# the inventory includes npm's bundled packages and omits uninstalled options.
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export npm_config_cache="$work/cache"
npm query '*' --global --offline > "$work/global.json"
npm query '*' --prefix /opt/onyx/browser-service --offline > "$work/browser.json"

jq -es '
  def installed:
    map(select(.location != "") |
      if (.name | test("^(@[A-Za-z0-9._~-]+/)?[A-Za-z0-9._~-]+$"))
        and (.version | test("^[0-9]+[.][0-9]+[.][0-9]+([-+][0-9A-Za-z.+-]+)?$"))
      then .
      else error("Invalid npm package at \(.location)") end);
  def require_packages($names):
    ($names - map(.location)) as $missing |
    if $missing == [] then . else error("Missing npm packages: \($missing)") end;
  (.[0] | installed | require_packages(["node_modules/npm", "node_modules/agent-browser", "node_modules/sharp", "node_modules/pptxgenjs"])) as $global |
  (.[1] | installed | require_packages(["node_modules/playwright-core"])) as $browser |
  {
    bomFormat: "CycloneDX",
    specVersion: "1.5",
    version: 1,
    components: ($global + $browser | unique_by([.name, .version]) | map(
      ("pkg:npm/" + (.name | gsub("@"; "%40")) + "@" + (.version | @uri)) as $purl |
      {type: "library", name, version, purl: $purl, "bom-ref": $purl}
    ))
  }
' "$work/global.json" "$work/browser.json"
