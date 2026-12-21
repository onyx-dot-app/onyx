# syntax=docker/dockerfile:1
# check=skip=InvalidDefaultArgInFrom
# Base images and tool versions are supplied by docker-bake.hcl.
ARG NODE_IMAGE
ARG PYTHON_IMAGE
ARG UV_IMAGE
ARG GO_IMAGE
FROM ${NODE_IMAGE} AS node_source
ARG NPM_VERSION
RUN --mount=type=secret,id=build_ca_bundle,mode=0444 \
    if [ -f /run/secrets/build_ca_bundle ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca_bundle; fi && \
    npm install -g "npm@${NPM_VERSION}" && \
    npm cache clean --force && rm -rf /root/.npm

FROM node_source AS javascript
ARG AGENT_BROWSER_VERSION
ARG PPTXGENJS_VERSION
ARG SHARP_VERSION
ARG LUCIDE_VERSION
ARG TABLER_VERSION
RUN --mount=type=secret,id=build_ca_bundle,mode=0444 \
    if [ -f /run/secrets/build_ca_bundle ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca_bundle; fi && \
    npm install -g --allow-scripts=agent-browser \
        "agent-browser@${AGENT_BROWSER_VERSION}" \
        "pptxgenjs@${PPTXGENJS_VERSION}" "sharp@${SHARP_VERSION}" && \
    npm uninstall -g --ignore-scripts corepack && \
    npm install --prefix /tmp/icons --ignore-scripts \
        "lucide-static@${LUCIDE_VERSION}" "@tabler/icons@${TABLER_VERSION}" && \
    mkdir -p /opt/onyx/assets/icons/lucide /opt/onyx/assets/icons/tabler && \
    cp -a /tmp/icons/node_modules/lucide-static/icons /opt/onyx/assets/icons/lucide/ && \
    cp -a /tmp/icons/node_modules/lucide-static/LICENSE /opt/onyx/assets/icons/lucide/ && \
    cp -a /tmp/icons/node_modules/@tabler/icons/icons /opt/onyx/assets/icons/tabler/ && \
    cp -a /tmp/icons/node_modules/@tabler/icons/LICENSE /opt/onyx/assets/icons/tabler/ && \
    rm -rf /tmp/icons /root/.npm

FROM node_source AS browser_service
WORKDIR /opt/onyx/browser-service
COPY deployment/craft-runtime/browser-service/package.json \
     deployment/craft-runtime/browser-service/package-lock.json ./
RUN --mount=type=secret,id=build_ca_bundle,mode=0444 \
    if [ -f /run/secrets/build_ca_bundle ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca_bundle; fi && \
    npm ci --omit=dev --ignore-scripts && \
    npm cache clean --force && rm -rf /root/.npm
COPY deployment/craft-runtime/browser-service/main.ts \
     deployment/craft-runtime/browser-service/LICENSE-T3 ./
COPY deployment/craft-runtime/browser-service/src ./src

FROM node_source AS github_cli
ARG GH_CLI_VERSION
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && \
    rm -rf /var/lib/apt/lists/*
RUN --mount=type=secret,id=build_ca_bundle,mode=0444 \
    if [ -f /run/secrets/build_ca_bundle ]; then export CURL_CA_BUNDLE=/run/secrets/build_ca_bundle; fi && \
    set -eu; \
    tarball="gh_${GH_CLI_VERSION}_linux_${TARGETARCH}.tar.gz"; \
    base="https://github.com/cli/cli/releases/download/v${GH_CLI_VERSION}"; \
    cd /tmp; \
    curl -fsSL -o "${tarball}" "${base}/${tarball}"; \
    curl -fsSL -o checksums.txt "${base}/gh_${GH_CLI_VERSION}_checksums.txt"; \
    grep " ${tarball}\$" checksums.txt | sha256sum -c -; \
    tar -xzf "${tarball}"; \
    install -m 0755 "gh_${GH_CLI_VERSION}_linux_${TARGETARCH}/bin/gh" /usr/local/bin/gh

FROM ${UV_IMAGE} AS uv_source

FROM ${PYTHON_IMAGE} AS os
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git procps unzip zip zstd ripgrep jq \
    libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 \
    libcups2t64 libdbus-1-3 libdrm2 libgbm1 libgtk-3-0t64 libnss3 libnss3-tools \
    libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 \
    xvfb xauth \
    libreoffice-core libreoffice-common libreoffice-writer libreoffice-calc libreoffice-impress libreoffice-draw \
    poppler-utils fontconfig \
    fonts-dejavu-core fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    fonts-noto-core fonts-noto-color-emoji fonts-inter fonts-montserrat fonts-lato \
    fonts-ebgaramond fonts-firacode && \
    rm -rf /var/lib/apt/lists/*

COPY deployment/craft-runtime/install-browser.sh /tmp/install-browser.sh
RUN --mount=type=secret,id=build_ca_bundle,mode=0444 \
    if [ -f /run/secrets/build_ca_bundle ]; then export CURL_CA_BUNDLE=/run/secrets/build_ca_bundle; fi && \
    bash /tmp/install-browser.sh && rm /tmp/install-browser.sh

# Include the container's extra apt packages in OS audits without building
# the language toolchains or adding firewall tools to Firecracker guests.
FROM os AS audit
RUN --mount=type=bind,source=deployment/craft-runtime/install-container-packages.sh,target=/tmp/install-container-packages.sh \
    sh /tmp/install-container-packages.sh

FROM os AS runtime
LABEL org.opencontainers.image.title="Craft Runtime"
COPY --from=javascript /usr/local/bin/node /usr/local/bin/node
COPY --from=javascript /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=javascript /opt/onyx/assets /opt/onyx/assets
COPY --from=browser_service /opt/onyx/browser-service /opt/onyx/browser-service
COPY --from=github_cli /usr/local/bin/gh /usr/local/bin/gh
COPY --from=uv_source /uv /uvx /usr/local/bin/
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
    ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx && \
    ln -s ../lib/node_modules/agent-browser/bin/agent-browser.js /usr/local/bin/agent-browser

COPY deployment/craft-runtime/requirements.txt /tmp/requirements.txt
RUN --mount=type=secret,id=build_ca_bundle,mode=0444 \
    if [ -f /run/secrets/build_ca_bundle ]; then export PIP_CERT=/run/secrets/build_ca_bundle; fi && \
    python -m venv /opt/onyx/python && \
    /opt/onyx/python/bin/python -m pip install --no-cache-dir --only-binary=:all: \
        --require-hashes -r /tmp/requirements.txt && \
    rm /tmp/requirements.txt

RUN useradd --uid 1000 --create-home --shell /bin/bash sandbox && \
    mkdir -p /workspace/sessions /workspace/managed /root/.config/gh /home/sandbox/.config/gh && \
    printf 'git_protocol: https\nprompt: disabled\n' > /home/sandbox/.config/gh/config.yml && \
    cp /home/sandbox/.config/gh/config.yml /root/.config/gh/config.yml && \
    chown -R sandbox:sandbox /home/sandbox /workspace && \
    chown root:root /workspace/managed
RUN --mount=type=bind,source=deployment/craft-runtime/npm-inventory.sh,target=/tmp/npm-inventory.sh \
    bash /tmp/npm-inventory.sh > /opt/onyx/npm.cdx.json
COPY deployment/craft-runtime/templates/pptx/ /workspace/templates/pptx/
COPY deployment/craft-runtime/smoke-test.sh /opt/onyx/check-runtime
ARG IMAGE_VERSION
LABEL org.opencontainers.image.version="${IMAGE_VERSION}"
RUN chmod 0755 /opt/onyx/check-runtime
# A login shell (`bash -lc`, which models often run) resets PATH in
# /etc/profile, then sources /etc/profile.d.
RUN printf 'export PATH="/opt/onyx/python/bin:$PATH"\n' > /etc/profile.d/onyx-python.sh

ENV PATH="/opt/onyx/python/bin:${PATH}" \
    NODE_PATH=/usr/local/lib/node_modules \
    AGENT_BROWSER_EXECUTABLE_PATH=/opt/chrome/chrome \
    PYTHONUNBUFFERED=1
WORKDIR /workspace
CMD ["/bin/bash"]

FROM --platform=$BUILDPLATFORM ${GO_IMAGE} AS guest_daemon
WORKDIR /src
COPY microvm/go.mod microvm/go.sum ./
RUN --mount=type=secret,id=build_ca_bundle,mode=0444 \
    if [ -f /run/secrets/build_ca_bundle ]; then export SSL_CERT_FILE=/run/secrets/build_ca_bundle; fi && \
    go mod download
COPY microvm/cmd/ ./cmd/
COPY microvm/internal/ ./internal/
COPY microvm/proto/ ./proto/
ARG TARGETARCH
ARG IMAGE_VERSION
RUN CGO_ENABLED=0 GOOS=linux GOARCH=${TARGETARCH} \
    go build -trimpath -ldflags="-s -w -X main.version=${IMAGE_VERSION}" -o /out/guest-daemon ./cmd/guest-daemon

# One sandbox per container (no KVM): the runtime plus the guest daemon,
# firewall-init.sh (proxy CA + iptables egress lockdown), iptables and
# setpriv (util-linux). The daemon and commands run as the sandbox user.
# The programs and /workspace are root's: a Docker restart runs
# firewall-init as root again, and it changes the owner of
# /workspace/sessions, so the sandbox user must not be able to replace
# either. tini is PID 1 and reaps the children that commands leave.
FROM runtime AS container
LABEL org.opencontainers.image.title="Craft Runtime (container)"
RUN --mount=type=bind,source=deployment/craft-runtime/install-container-packages.sh,target=/tmp/install-container-packages.sh \
    sh /tmp/install-container-packages.sh
COPY --from=guest_daemon /out/guest-daemon /usr/local/bin/guest-daemon
COPY deployment/craft-runtime/firewall-init.sh /usr/local/bin/firewall-init
COPY deployment/craft-runtime/container-entrypoint.sh /usr/local/bin/sandbox-entrypoint
RUN chown root:root /usr/local/bin/guest-daemon /usr/local/bin/firewall-init /usr/local/bin/sandbox-entrypoint && \
    chmod 0755 /usr/local/bin/guest-daemon /usr/local/bin/firewall-init /usr/local/bin/sandbox-entrypoint && \
    chown root:root /workspace && chmod 0755 /workspace && \
    install -d -m 0755 -o root -g root /var/lib/onyx && \
    install -d -m 0755 -o sandbox -g sandbox /var/lib/onyx/skills /home/onyx /home/onyx/workspaces && \
    install -d -m 0755 -o root -g root /etc/ssl/sandbox && \
    command -v iptables ip6tables setpriv getent update-ca-certificates tini >/dev/null
USER 1000:1000
ENTRYPOINT ["/usr/local/bin/sandbox-entrypoint"]
CMD []
