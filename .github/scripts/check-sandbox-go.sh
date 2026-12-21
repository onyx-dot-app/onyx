#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../../microvm"
# Run the scanner on the local host, but scan the Linux packages the images ship.
bin=$(mktemp -d)
trap 'rm -rf "$bin"' EXIT
GOBIN="$bin" go install golang.org/x/vuln/cmd/govulncheck@v1.3.0
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 "$bin/govulncheck" ./...
