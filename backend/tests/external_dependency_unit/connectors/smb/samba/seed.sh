#!/bin/bash
# Loads the users, the groups and the fixed part of the fixture tree. The
# tests write the files they change into their own folders. Each step is safe
# to run again, so a seed that stopped part of the way can start again.
set -euo pipefail

PASSWORD="${SMB_TEST_PASSWORD:-Onyx-Test-Passw0rd}"
SHARE_PATH="${SMB_TEST_SHARE_PATH:-/srv/plans}"
HR_SHARE_PATH="${SMB_TEST_HR_SHARE_PATH:-/srv/hr}"
MAIL_DOMAIN="${SMB_TEST_MAIL_DOMAIN:-onyx.test}"

ensure_user() {
    local name="$1"
    shift
    samba-tool user show "${name}" >/dev/null 2>&1 \
        || samba-tool user create "${name}" "${PASSWORD}" "$@"
}

ensure_group() {
    samba-tool group show "$1" >/dev/null 2>&1 || samba-tool group add "$1"
}

# Adds each member that the group does not hold yet.
ensure_members() {
    local group="$1"
    shift
    local present member
    present="$(samba-tool group listmembers "${group}")"
    for member in "$@"; do
        if ! grep -qixF -- "${member}" <<<"${present}"; then
            samba-tool group addmembers "${group}" "${member}"
        fi
    done
}

# The service account the connector signs in with: a plain domain user.
ensure_user svc-onyx
for user in alice bob carol dave; do
    ensure_user "${user}" --mail-address="${user}@${MAIL_DOMAIN}"
done
# A disabled account gets no access. Disabling it again does no harm.
samba-tool user disable dave

ensure_group Engineering
ensure_group Backend
ensure_group Restricted
# alice is in Engineering only through the nested group.
ensure_members Backend alice
ensure_members Engineering Backend bob
ensure_members Restricted carol dave
# Each user's primary group is Domain Users, which is not in memberOf. Staff
# holds Domain Users, so every user is a member of Staff only through it.
ensure_group Staff
ensure_members Staff "Domain Users"

# Tests make their own folders here as the administrator.
mkdir -p "${SHARE_PATH}/Fixtures/NoAccess" "${SHARE_PATH}/Fixtures/Loop"
echo "secret" > "${SHARE_PATH}/Fixtures/NoAccess/secret.txt"
echo "fixture" > "${SHARE_PATH}/Fixtures/readme.txt"
# A link to the folder above it. Samba follows it on the server and shows a
# plain folder, so a walk without a depth limit never ends.
ln -sfn .. "${SHARE_PATH}/Fixtures/Loop/again"

# Authenticated Users: read. Administrators: full control. Children inherit.
samba-tool ntacl set "O:BAG:DUD:PAI(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;AU)" \
    "${SHARE_PATH}"
samba-tool ntacl set "O:BAG:DUD:PAI(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;AU)" \
    "${SHARE_PATH}/Fixtures"
# Only administrators may open this folder: the service account cannot list it.
samba-tool ntacl set "O:BAG:DUD:PAI(A;OICI;FA;;;BA)" \
    "${SHARE_PATH}/Fixtures/NoAccess"

# hr: NTFS lets in Authenticated Users, and the share permissions let in
# Engineering only. Permission sync would grant too much on this share.
samba-tool ntacl set "O:BAG:DUD:PAI(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;AU)" \
    "${HR_SHARE_PATH}"
engineering_sid="$(samba-tool group show Engineering --attributes=objectSid \
    | sed -n 's/^objectSid: //p')"
sharesec hr --replace="S-1-5-32-544:ALLOWED/0/FULL,${engineering_sid}:ALLOWED/0/READ"
