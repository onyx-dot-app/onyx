#!/bin/sh
set -eu

apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    iptables tini util-linux && \
    rm -rf /var/lib/apt/lists/*
