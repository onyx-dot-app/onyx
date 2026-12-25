####################################################################################################
# Builder stage
#
# Installs the build toolchain and compiles/installs all Python dependencies. Only the resulting
# site-packages + console scripts are copied into the runtime stage; the build toolchain never
# reaches the shipped image.
####################################################################################################
# Registry prefix for base images. Defaults to Docker Hub; CI overrides this to the ECR
# pull-through cache (<account>.dkr.ecr.us-east-2.amazonaws.com/docker-hub) to avoid Docker
# Hub rate limits. Declared before the first FROM so it applies to every base image below.
ARG BASE_IMAGE_REGISTRY=docker.io
FROM ${BASE_IMAGE_REGISTRY}/library/python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 /uv /uvx /bin/

# System dependencies for compiling the Python wheels.
# cmake/libxmlsec1-dev/pkg-config/gcc needed to compile native wheels (e.g. xmlsec)
# libkrb5-dev needed to compile gssapi and krb5 (Kerberos for the Windows file share connector)
# ca-certificates for HTTPS when fetching from PyPI
RUN apt-get update && \
    apt-get install -y \
        cmake \
        curl \
        ca-certificates \
        libgnutls30 \
        libblkid1 \
        libmount1 \
        libsmartcols1 \
        libuuid1 \
        libxmlsec1-dev \
        libkrb5-dev \
        pkg-config \
        gcc \
        && \
    rm -rf /var/lib/apt/lists/* && \
    apt-get clean

# Install Python dependencies
COPY ./requirements/default.txt /tmp/requirements.txt
COPY ./requirements/ee.txt /tmp/ee-requirements.txt
COPY ./requirements/kerberos.txt /tmp/kerberos-requirements.txt
# requirements/*.txt are a complete, pre-resolved lock export, so --no-deps installs them as-is
# without re-resolving. It is also required, not just an optimization: mitmproxy pins tight
# transitive caps (e.g. hyperframe<=6.0.1) that are only loosened by [tool.uv] override-dependencies
# in pyproject.toml, which is absent from this build context — a resolving install would fail.
RUN --mount=type=secret,id=build_ca_bundle \
    if [ -f /run/secrets/build_ca_bundle ]; then \
        export SSL_CERT_FILE=/run/secrets/build_ca_bundle; \
    fi && \
    uv pip install --system --no-cache-dir --no-deps --require-hashes \
        -r /tmp/requirements.txt \
        -r /tmp/ee-requirements.txt \
        -r /tmp/kerberos-requirements.txt && \
    # https://github.com/tornadoweb/tornado/issues/3107
    rm -f /usr/local/lib/python3.13/site-packages/tornado/test/test.key && \
    rm -rf ~/.cache/uv /tmp/*.txt


####################################################################################################
# Runtime stage
#
# The actual shipped image. Installs only runtime system libraries and copies the already-built
# Python packages from the builder stage.
####################################################################################################
FROM ${BASE_IMAGE_REGISTRY}/library/python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS os

# Install runtime system dependencies only (no build toolchain). This stage is
# everything the shipped image holds outside the lockfiles, so the audit gate
# builds and scans it on its own before the full build.
# ca-certificates for HTTPS
# libxmlsec1-openssl is the runtime counterpart to the build-time libxmlsec1-dev
# libatomic1 is needed by the Node.js binary that the playwright driver runs
# libgssapi-krb5-2 is the runtime counterpart to the build-time libkrb5-dev
# Interactive debugging tools (curl, vim, nano, psql, ps) are deliberately absent to keep the
# shipped image minimal; they live in the dev stage below, published with a -dev tag suffix.
RUN apt-get update && \
    apt-get install -y \
        ca-certificates \
        libgnutls30 \
        libblkid1 \
        libmount1 \
        libsmartcols1 \
        libuuid1 \
        libjemalloc2 \
        libgssapi-krb5-2 \
        libxmlsec1-openssl \
        libatomic1 \
        && \
    rm -rf /var/lib/apt/lists/* && \
    apt-get clean

# Chromium's OS-level runtime libraries come from the locked playwright's own
# list, so the stage installs that exact playwright (the builder's copy lands on
# top of it later) and lets it pick the packages.
#
# perl-base is part of the base Python Debian image but not needed for Onyx functionality; it is
# removed for CVE surface reduction (requires --allow-remove-essential). It must be removed AFTER the
# first `playwright install-deps`, because the font/X11 packages that install-deps pulls in run perl
# scripts in their dpkg configure step. The second `playwright install-deps` then restores any
# chromium runtime libs (libnss3, libnspr4, etc.) that autoremove swept up in the cascade. The
# runtime image stays perl-free from here on.
RUN --mount=type=bind,source=requirements/default.txt,target=/requirements.txt \
    --mount=type=secret,id=build_ca_bundle \
    if [ -f /run/secrets/build_ca_bundle ]; then \
        export PIP_CERT=/run/secrets/build_ca_bundle; \
    fi && \
    pip install --no-cache-dir --no-deps "playwright==$(sed -n 's/^playwright==\([^ \\]*\).*/\1/p' /requirements.txt)" && \
    playwright install-deps chromium && \
    apt-get remove -y --allow-remove-essential perl-base && \
    apt-get autoremove -y && \
    playwright install-deps chromium && \
    rm -rf /var/lib/apt/lists/* && \
    apt-get clean

# The Chromium build used by Playwright ships outside the lockfiles and apt, so
# it lives in this audited stage with a CycloneDX inventory next to it, in the
# sandbox browser's format, for `ods audit image --sbom`.
#
# `--only-shell` installs the headless shell and skips the full headed Chromium build (~364 MB). Every
# launch site in the backend passes headless=True with no channel, so Playwright picks the shell.
# Remove the flag if a call site ever needs a headed browser or a branded channel.
ENV PLAYWRIGHT_BROWSERS_PATH="/app/.cache/ms-playwright"
RUN --mount=type=secret,id=build_ca_bundle \
    if [ -f /run/secrets/build_ca_bundle ]; then \
        export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca_bundle; \
    fi && \
    playwright install --only-shell chromium && \
    version="$("${PLAYWRIGHT_BROWSERS_PATH}"/chromium_headless_shell-*/chrome-*/chrome-headless-shell --version | grep -oE '[0-9]+(\.[0-9]+){3}')" && \
    printf '{\n  "bomFormat": "CycloneDX",\n  "specVersion": "1.5",\n  "version": 1,\n  "components": [{\n    "type": "application",\n    "name": "chrome",\n    "version": "%s",\n    "cpe": "cpe:2.3:a:google:chrome:%s:*:*:*:*:*:*:*"\n  }]\n}\n' \
        "${version}" "${version}" > "${PLAYWRIGHT_BROWSERS_PATH}/browser.cdx.json"

FROM os AS runtime

LABEL com.danswer.maintainer="founders@onyx.app"
LABEL com.danswer.description="This image is the web/frontend container of Onyx which \
contains code for both the Community and Enterprise editions of Onyx. If you do not \
have a contract or agreement with DanswerAI, you are not permitted to use the Enterprise \
Edition features outside of personal development or testing purposes. Please reach out to \
founders@onyx.app for more information. Please visit https://github.com/onyx-dot-app/onyx"

# DO_NOT_TRACK is used to disable telemetry for Unstructured
ENV ONYX_RUNNING_IN_DOCKER="true" \
    DO_NOT_TRACK="true"

# Create non-root user for security best practices
RUN groupadd -g 1001 onyx && \
    useradd -u 1001 -g onyx -m -s /bin/bash onyx && \
    mkdir -p /var/log/onyx && \
    chmod 755 /var/log/onyx && \
    chown onyx:onyx /var/log/onyx

# Copy the compiled Python packages and only the console scripts our services launch (api server,
# celery workers/beat, alembic migrations, supervisord, Playwright). Both stages share the same base
# image digest, so paths and ABI match. Listing the scripts explicitly keeps the base interpreter
# binaries and any build-stage executables out of the shipped /usr/local/bin.
COPY --from=builder /usr/local/lib/python3.13/site-packages /usr/local/lib/python3.13/site-packages
COPY --from=builder \
    /usr/local/bin/alembic \
    /usr/local/bin/celery \
    /usr/local/bin/uvicorn \
    /usr/local/bin/supervisord \
    /usr/local/bin/supervisorctl \
    /usr/local/bin/playwright \
    /usr/local/bin/monty \
    /usr/local/bin/

# uv installs no bytecode. Without this step each new container compiles every module on its first
# import, and a non-root or read-only container does that on every start. The excluded trees are
# large and no service imports them at startup; olefile2.py is Python 2 source.
RUN python -W ignore -m compileall -q -j 0 \
        -x '/tests?/|/sympy/|/google/cloud/aiplatform|/olefile2\.py$' \
        /usr/local/lib/python3.13

RUN ln -s /usr/local/bin/supervisord /usr/bin/supervisord

# Pre-downloading models for setups with limited egress
RUN --mount=type=secret,id=build_ca_bundle \
    if [ -f /run/secrets/build_ca_bundle ]; then \
        export SSL_CERT_FILE=/run/secrets/build_ca_bundle HF_HUB_DISABLE_XET=1; \
    fi && \
    python -c "from tokenizers import Tokenizer; \
Tokenizer.from_pretrained('nomic-ai/nomic-embed-text-v1')"

# Tokenizer of the default self-hosted embedding model (nomic above stays the
# default tokenizer). The API server loads it at hf_revision from
# shared_configs/embedding_models.py, so the revision must match.
RUN --mount=type=secret,id=build_ca_bundle \
    if [ -f /run/secrets/build_ca_bundle ]; then \
        export SSL_CERT_FILE=/run/secrets/build_ca_bundle HF_HUB_DISABLE_XET=1; \
    fi && \
    python -c "from tokenizers import Tokenizer; \
Tokenizer.from_pretrained('ibm-granite/granite-embedding-97m-multilingual-r2', revision='835ad14087e140460703cf0fae09f97d469d65c2')"

# Pre-downloading tiktoken for setups with limited egress
RUN --mount=type=secret,id=build_ca_bundle \
    if [ -f /run/secrets/build_ca_bundle ]; then \
        export REQUESTS_CA_BUNDLE=/run/secrets/build_ca_bundle; \
    fi && \
    python -c "import tiktoken; \
tiktoken.get_encoding('cl100k_base')"

# Set up application files
WORKDIR /app

# Enterprise Version Files
COPY --chown=onyx:onyx ./ee /app/ee
COPY supervisord.conf /etc/supervisor/conf.d/supervisord.conf

# Set up application files
COPY --chown=onyx:onyx ./onyx /app/onyx
COPY --chown=onyx:onyx ./shared_configs /app/shared_configs
COPY --chown=onyx:onyx ./alembic /app/alembic
COPY --chown=onyx:onyx ./alembic_tenants /app/alembic_tenants
COPY --chown=onyx:onyx ./alembic.ini /app/alembic.ini
COPY supervisord.conf /usr/etc/supervisord.conf
COPY --chown=onyx:onyx ./static /app/static
COPY --chown=onyx:onyx ./keys /app/keys

# Escape hatch scripts
COPY --chown=onyx:onyx ./scripts/debugging /app/scripts/debugging
COPY --chown=onyx:onyx ./scripts/force_delete_connector_by_id.py /app/scripts/force_delete_connector_by_id.py
COPY --chown=onyx:onyx ./scripts/supervisord_entrypoint.sh /app/scripts/supervisord_entrypoint.sh
COPY --chown=onyx:onyx ./scripts/reencrypt_secrets.py /app/scripts/reencrypt_secrets.py
COPY --chown=onyx:onyx ./scripts/backfill_scim_tenant_membership.py /app/scripts/backfill_scim_tenant_membership.py
COPY --chown=onyx:onyx ./scripts/rotate_llm_provider_keys.py /app/scripts/rotate_llm_provider_keys.py
COPY --chown=onyx:onyx ./scripts/seed_dev_license.py /app/scripts/seed_dev_license.py
COPY --chown=onyx:onyx ./scripts/craft_fc_smoke.py /app/scripts/craft_fc_smoke.py
RUN chmod +x /app/scripts/supervisord_entrypoint.sh

# A separate layer, so that a code change does not invalidate the bytecode of the dependencies.
RUN python -W ignore -m compileall -q -j 0 /app

# Put logo in assets
COPY --chown=onyx:onyx ./assets /app/assets

ENV PYTHONPATH=/app

# Default ONYX_VERSION, typically overriden during builds by GitHub Actions.
ARG ONYX_VERSION=0.0.0-dev
ENV ONYX_VERSION=${ONYX_VERSION}
# Git details of the build, set by GitHub Actions. Empty for local builds.
ARG ONYX_COMMIT_SHA=
ARG ONYX_COMMIT_DATE=
ARG ONYX_GIT_REF=
ENV ONYX_COMMIT_SHA=${ONYX_COMMIT_SHA} \
    ONYX_COMMIT_DATE=${ONYX_COMMIT_DATE} \
    ONYX_GIT_REF=${ONYX_GIT_REF}

# Use jemalloc instead of glibc malloc to reduce memory fragmentation
# in long-running Python processes (API server, Celery workers).
# The soname is architecture-independent; the dynamic linker resolves
# the correct path from standard library directories.
# Placed after all RUN steps so build-time processes are unaffected.
ENV LD_PRELOAD=libjemalloc.so.2

# Default command which does nothing
# This container is used by api server and background which specify their own CMD
CMD ["tail", "-f", "/dev/null"]


####################################################################################################
# Dev stage
#
# Superset of the runtime image, published with a -dev tag suffix (e.g. v1.2.3-dev, latest-dev).
# Adds interactive debugging conveniences that are deliberately excluded from the shipped image:
# curl for poking APIs, postgresql-client for manual DB inspection (pulls perl-base back in,
# acceptable here), procps so `ps aux` works in exec sessions, and the nano/vim editors.
#
# NOTE: as the last stage this is the default build target; builds of the shipped image must pin
# --target runtime (release and CI workflows and the docker-compose build blocks all do).
####################################################################################################
FROM runtime AS dev

RUN apt-get update && \
    apt-get install -y \
        curl \
        nano \
        postgresql-client \
        procps \
        vim \
        && \
    rm -rf /var/lib/apt/lists/* && \
    apt-get clean
