#!/usr/bin/env bash
# Prints the image that holds everything the component's runtime image ships
# outside its lockfiles: the pinned hardened runtime base for web and
# model-server, the backend apt stage, and the final sandbox images built
# from this checkout.
#
# usage: base-image-ref.sh <web|model-server|backend|sandbox|sandbox-container|sandbox-rootfs|craft-fc-host-agent>
#
# The hardened digests come from the environment the dhi-base-images action
# exports in CI, or straight from that action's file otherwise (a local run),
# so both scan the base the release ships. Pulling it needs `docker login
# dhi.io`.
set -euo pipefail

dhi_action=.github/actions/dhi-base-images/action.yml

component="$1"
case "${component}" in
  web)
    ref="$(printf '%s\n' "${DHI_NODE_BUILD_ARGS:-}" | sed -n 's/^NODE_RUNTIME_IMAGE=//p')"
    [ -n "${ref}" ] || ref="$(sed -n 's/^ *echo "NODE_RUNTIME_IMAGE=\(.*\)"$/\1/p' "${dhi_action}")"
    ;;
  model-server)
    ref="$(printf '%s\n' "${DHI_PYTHON_BUILD_ARGS:-}" | sed -n 's/^PYTHON_RUNTIME_IMAGE=//p')"
    [ -n "${ref}" ] || ref="$(sed -n 's/^ *echo "PYTHON_RUNTIME_IMAGE=\(.*\)"$/\1/p' "${dhi_action}")"
    ;;
  backend)
    docker build --quiet --target os --tag onyx-backend-os:audit backend >&2
    ref="onyx-backend-os:audit"
    ;;
  sandbox | sandbox-container | sandbox-rootfs)
    target=runtime
    ref=onyx-sandbox:audit
    if [ "${component}" = sandbox-container ]; then
      target=container
      ref="${ref}-container"
    fi
    args=(--load)
    if [ -n "${SSL_CERT_FILE:-}" ]; then
      args+=(--set "${target}.secret=id=build_ca_bundle,src=${SSL_CERT_FILE}")
    fi
    REGISTRY_IMAGE=onyx-sandbox TAG=audit docker buildx bake -f deployment/craft-runtime/docker-bake.hcl \
      "${args[@]}" "${target}" >&2
    if [ "${component}" = sandbox-rootfs ]; then
      work="$(mktemp -d)"
      trap 'rm -rf "${work}"' EXIT
      CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go -C microvm build -trimpath -o "${work}/" ./cmd/guest-daemon ./cmd/egress-relay >&2
      bash deployment/craft-fc/rootfs/build-rootfs.sh --image "${ref}" --audit-image onyx-sandbox-rootfs:audit \
        --daemon-bin "${work}/guest-daemon" --relay-bin "${work}/egress-relay" >&2
      ref=onyx-sandbox-rootfs:audit
    fi
    ;;
  craft-fc-host-agent)
    docker build --quiet --platform linux/amd64 --tag onyx-craft-fc-host-agent:audit microvm >&2
    ref="onyx-craft-fc-host-agent:audit"
    ;;
  *)
    echo "unknown component: ${component}" >&2
    exit 2
    ;;
esac
[ -n "${ref}" ] || { echo "no runtime base found for ${component}" >&2; exit 1; }
printf '%s\n' "${ref}"
