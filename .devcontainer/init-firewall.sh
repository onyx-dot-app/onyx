#!/usr/bin/env bash

set -euo pipefail

echo "Setting up firewall..."

trap 'iptables -P INPUT DROP; iptables -P OUTPUT DROP; iptables -P FORWARD DROP' EXIT
iptables -P INPUT ACCEPT
iptables -P OUTPUT ACCEPT
iptables -P FORWARD ACCEPT

# Only flush the filter table.  The nat and mangle tables are managed by Docker
# (DNS DNAT to 127.0.0.11, container networking, etc.) and must not be touched —
# flushing them breaks Docker's embedded DNS resolver.
iptables -F
iptables -X

ipset create allowed-domains hash:net || true
ipset flush allowed-domains

GITHUB_IPS=$(curl -s https://api.github.com/meta | jq -r '.api[]' 2>/dev/null | grep -v ':' || echo "")
for ip in $GITHUB_IPS; do
    if ! ipset add allowed-domains "$ip" -exist 2>&1; then
        echo "warning: failed to add GitHub IP $ip to allowlist" >&2
    fi
done

ALLOWED_DOMAINS=(
    "github.com"
    "registry.npmjs.org"
    "api.anthropic.com"
    "api-staging.anthropic.com"
    "files.anthropic.com"
    "huggingface.co"
    "sentry.io"
    "update.code.visualstudio.com"
    "pypi.org"
    "files.pythonhosted.org"
    "go.dev"
    "proxy.golang.org"
    "sum.golang.org"
    "storage.googleapis.com"
    "dl.google.com"
    "static.rust-lang.org"
    "index.crates.io"
    "static.crates.io"
    "archive.ubuntu.com"
    "security.ubuntu.com"
    "bun.sh"
    "objects.githubusercontent.com"
)

for domain in "${ALLOWED_DOMAINS[@]}"; do
    IPS=$(getent ahosts "$domain" 2>/dev/null | awk '{print $1}' | grep -v ':' | sort -u || echo "")
    for ip in $IPS; do
        if ! ipset add allowed-domains "$ip/32" -exist 2>&1; then
            echo "warning: failed to add $domain ($ip) to allowlist" >&2
        fi
    done
done

DOCKER_GATEWAY=$(ip -4 route show default | awk '{print $3}')
if [ -n "$DOCKER_GATEWAY" ]; then
    if ! ipset add allowed-domains "$DOCKER_GATEWAY/32" -exist 2>&1; then
        echo "warning: failed to add Docker gateway $DOCKER_GATEWAY to allowlist" >&2
    fi
fi

for subnet in $(ip -4 -o addr show scope global | awk '{print $4}'); do
    if ! ipset add allowed-domains "$subnet" -exist 2>&1; then
        echo "warning: failed to add Docker subnet $subnet to allowlist" >&2
    fi
done

iptables -P FORWARD DROP
iptables -P INPUT DROP
iptables -P OUTPUT DROP

iptables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT

iptables -A INPUT -i lo -j ACCEPT
iptables -A OUTPUT -o lo -j ACCEPT

iptables -A OUTPUT -p udp --dport 53 -j ACCEPT
iptables -A OUTPUT -p tcp --dport 53 -j ACCEPT

iptables -A OUTPUT -m set --match-set allowed-domains dst -j ACCEPT

iptables -A OUTPUT -j REJECT --reject-with icmp-host-unreachable

echo "Validating firewall configuration..."

BLOCKED_SITES=("example.com" "google.com" "facebook.com")
for site in "${BLOCKED_SITES[@]}"; do
    if timeout 2 ping -c 1 "$site" &>/dev/null; then
        echo "Warning: $site is still reachable"
    fi
done

if ! timeout 5 curl -s https://api.github.com/meta > /dev/null; then
    echo "Warning: GitHub API is not accessible"
fi

pkill -x dnsmasq 2>/dev/null || true
dnsmasq -C /workspace/.devcontainer/dnsmasq.conf

cat > /etc/resolv.conf <<EOF
nameserver 127.0.0.1
options edns0 trust-ad
EOF

echo "Firewall setup complete"
