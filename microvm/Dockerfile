
ARG BASE_IMAGE_REGISTRY=docker.io
# Tag of onyxdotapp/craft-fc-artifacts. It must match the ARG values in
# deployment/craft-fc/Dockerfile.artifacts and the SHA256 pins in internal/binaries.
ARG ARTIFACTS_TAG=6.18.62-127.179-fc1.17.0
ARG ARTIFACTS_IMAGE=${BASE_IMAGE_REGISTRY}/onyxdotapp/craft-fc-artifacts:${ARTIFACTS_TAG}

FROM ${ARTIFACTS_IMAGE} AS artifacts

FROM --platform=$BUILDPLATFORM ${BASE_IMAGE_REGISTRY}/library/golang:1.27.4-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS builder
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
ARG TARGETARCH
ARG VERSION=dev
RUN CGO_ENABLED=0 GOOS=linux GOARCH=${TARGETARCH} \
    go build -trimpath -ldflags="-s -w -X main.version=${VERSION}" -o /out/host-agent ./cmd/host-agent

FROM ${BASE_IMAGE_REGISTRY}/library/debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS xfsprogs
ARG DEBIAN_FRONTEND=noninteractive
# /out gets mkfs.xfs, the libraries it links that the base image does not have,
# and the dpkg records (status.d, as distroless images do) and copyright files
# of their packages, so image scanners still see xfsprogs and its libraries.
RUN set -eu; \
    apt-get update; \
    dpkg-query -W -f '${Package}\n' > /tmp/base-packages; \
    apt-get install -y --no-install-recommends xfsprogs; \
    mkdir -p /out/usr/sbin /out/usr/lib/x86_64-linux-gnu /out/var/lib/dpkg/status.d /out/usr/share/doc; \
    cp /usr/sbin/mkfs.xfs /out/usr/sbin/; \
    if ldd /usr/sbin/mkfs.xfs | grep -q 'not found'; then exit 1; fi; \
    pkgs=xfsprogs; \
    for lib in $(ldd /usr/sbin/mkfs.xfs | awk '$2 == "=>" { print $3 }'); do \
      pkg="$(dpkg-query -S "$(readlink -f "${lib}")" | cut -d: -f1)"; \
      if ! grep -qx "${pkg}" /tmp/base-packages; then \
        cp -L "${lib}" "/out/usr/lib/x86_64-linux-gnu/$(basename "${lib}")"; \
        pkgs="${pkgs} ${pkg}"; \
      fi; \
    done; \
    for pkg in ${pkgs}; do \
      dpkg-query -s "${pkg}" > "/out/var/lib/dpkg/status.d/${pkg}"; \
      mkdir -p "/out/usr/share/doc/${pkg}"; \
      cp "/usr/share/doc/${pkg}/copyright" "/out/usr/share/doc/${pkg}/"; \
    done

FROM ${BASE_IMAGE_REGISTRY}/library/debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates e2fsprogs util-linux \
    && rm -rf /var/lib/apt/lists/*
COPY --from=xfsprogs /out/ /
COPY --from=artifacts /craft-fc/ /opt/craft-fc/
COPY --from=builder /out/host-agent /usr/local/bin/host-agent
USER root
ENTRYPOINT ["/usr/local/bin/host-agent"]
