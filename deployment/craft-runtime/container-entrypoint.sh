#!/bin/sh
# Starts the guest daemon in a sandbox container, as root: it runs each chat
# session as its own user and the browser as onyx-browser.
# Args go to guest-daemon after --container (for example --listen tcp:...,
# --key-file, --tls-cert, --tls-key). Docker runs it through firewall-init
# (entrypoint-root mode).
set -eu
if [ "$(id -u)" != 0 ]; then
  echo "sandbox-entrypoint: run as root; the daemon switches users" >&2
  exit 1
fi
# Kubernetes emptyDirs are mode 0777. A leading "00" also clears setgid.
install -d -o root -g root -m 00711 /home/onyx/workspaces /tmp/onyx /tmp/onyx/tool-results
install -d -o root -g root -m 00755 /var/lib/onyx/skills
install -d -o root -g root -m 01733 /tmp/onyx/renders
chmod 01777 /tmp
# Chrome trusts its own NSS database, not the system bundle: add the egress
# proxy CA to the browser user's. A failure is only logged, as in a VM.
ca="${SANDBOX_PROXY_CA_BUNDLE_SRC:-/sandbox-ca/ca.crt}"
if [ -r "${ca}" ]; then
  nssdb=/home/onyx-browser/.pki/nssdb
  as_browser() { setpriv --reuid=900 --regid=900 --clear-groups -- "$@"; }
  if { [ -f "${nssdb}/cert9.db" ] || as_browser certutil -N -d "sql:${nssdb}" --empty-password; } &&
    as_browser certutil -A -d "sql:${nssdb}" -n sandbox-proxy -t "C,," -i "${ca}"; then
    echo "sandbox-entrypoint: added the proxy CA to ${nssdb}" >&2
  else
    echo "sandbox-entrypoint: could not add the proxy CA to ${nssdb}" >&2
  fi
fi
# tini (PID 1) reaps orphaned command children; the daemon waits only for
# its own children.
exec /usr/bin/tini -s -- /usr/local/bin/guest-daemon --container "$@"
