"""Which retrieved documents the personal index re-check asks the source
about, and with which connector.

A document is checked only when no pair grants it to the user outright. A
document that is public, in a pair the user can open (group, own credential),
or synced to the user by a connector without a search-time check is kept
with no source call. A synced grant through connectors that all check at
search time is a SYNC_CHECK target. Hierarchy (F8) uses the same selection
for node documents.

Postgres decides, not the index. A document with pair rows, no outright
grant and no conditional target drops with no source call (``ungranted``).
The index can still return it to the user after a pair row is gone (a
revoke, a disconnect, a cleanup whose index update failed), whatever other
pairs hold it. The grant rows cover every access route of the index query:
public pairs and public documents, the pairs open to the user (credential
owner, personal creator, data-access groups) and the ACL pairs with the
document's user emails, external groups, public external groups, or a
censoring-only source (the index opens it; the censor runs before this). So
a document that the index returns legitimately always has a grant here.

Stack B: a template's content pair grants no one. Before the first listing
of a user's user pair, every document of the content pair is checked for
the user (CONTENT_WINDOW). Outside the window, a content-pair document
with no other grant is ``ungranted``.

Order of the rules for a document with no outright grant: USER_PAIR, then
CONTENT_WINDOW, then SYNC_CHECK, then HIDDEN (the user's own hidden or
non-granting pair), then ``ungranted`` (a content pair outside the window,
a checked synced grant whose Postgres ACL no longer names the user, any
other pair that grants the user nothing)."""

from collections import defaultdict
from collections.abc import Collection

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_recheck import (
    DocumentGrantRow,
    get_document_grant_rows,
    get_window_content_pair_ids,
)
from ee.onyx.external_permissions.sync_params import get_censoring_only_sources
from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from onyx.access.hierarchy_access import get_user_external_group_ids
from onyx.connectors.personal_index.models import DocumentAccessCheck
from onyx.db.enums import AccessType, CCPairRole
from onyx.db.models import User


class CheckSelection(BaseModel):
    # document_id -> target. A document in no field here is kept, unchecked.
    # CheckTarget is shared with the REVOKED handler (check_target.py).
    targets: dict[str, CheckTarget]
    # document_id -> the request object for the source, for every target.
    checks: dict[str, DocumentAccessCheck]
    # Requested documents with no pair row at all: no pair holds them any
    # more, but their chunks can still be in the index (a cleanup that ran
    # out of retries, the end of a connector deletion). The caller drops
    # them (fail closed). The caller must not pass documents that have no
    # pair rows by design (user files, chat artifacts, federated results).
    unlinked: set[str] = Field(default_factory=set)
    # Requested documents whose pair rows grant the user nothing now (no
    # outright grant, no conditional target). Only stale chunks can match
    # them; the caller drops them with no source call and no notice.
    ungranted: set[str] = Field(default_factory=set)


def _grants_outright(row: DocumentGrantRow) -> bool:
    """Rule 1: the pair grants the document to the user with no check."""
    if not row.is_granting:
        return False
    if row.access_type == AccessType.PUBLIC:
        return True
    # A user pair is PERSONAL and its credential is the user's, so it is in
    # the open set; only a STANDARD pair counts here. This keeps hand-made
    # PERSONAL pairs and PRIVATE group pairs unchecked.
    if row.role == CCPairRole.STANDARD and row.is_open:
        return True
    # A synced grant through a connector with search_time_check is
    # conditional (SYNC_CHECK). One synced pair without the check grants the
    # document outright: the document has one ACL, which every pair shares.
    return _is_synced_grant(row) and not row.search_time_check


def _is_synced_grant(row: DocumentGrantRow) -> bool:
    """The pair is a granting perm-synced pair in the user's ACL set, and the
    document's ACL names the user."""
    return row.is_granting and row.is_acl and row.document_acl_match


def _conditional_target(
    rows: list[DocumentGrantRow],
    user: User,
    window_connector_ids: Collection[int] = frozenset(),
) -> CheckTarget | None:
    """Rule 2: the first conditional grant, or None (no grant: the caller
    drops the document). ``window_connector_ids``: the templates where the
    user's user pair has not finished its first listing (stack B)."""
    if user.is_anonymous:
        # Contracts 6.8: the anonymous user has no user pair and no
        # connection, so it never gets a conditional grant. A synced grant
        # that needs a check cannot be checked for it: drop, no call.
        synced = [row for row in rows if _is_synced_grant(row)]
        if synced:
            return _sync_target(CheckKind.HIDDEN, synced[0])
        return None
    own_rows = [
        row
        for row in rows
        if row.role == CCPairRole.USER and row.credential_user_id == user.id
    ]
    granting_rows = [row for row in own_rows if row.is_granting]
    visible_rows = [row for row in granting_rows if not row.hidden_from_chat]
    if visible_rows:
        return _user_pair_target(CheckKind.USER_PAIR, visible_rows[0])
    # CONTENT_WINDOW, then SYNC_CHECK. Both come before HIDDEN: a hidden
    # user pair hides only documents with no other conditional grant. A
    # document that both a window content pair and a checked synced pair
    # hold is checked once, with the user's token (CONTENT_WINDOW); it drops
    # unless the source answers GRANTED.
    window_rows = [
        row
        for row in rows
        if row.role == CCPairRole.CONTENT
        and row.is_granting
        and row.connector_id in window_connector_ids
    ]
    if window_rows:
        return _content_target(CheckKind.CONTENT_WINDOW, window_rows[0])

    # SYNC_CHECK: rule 1 found no outright grant, so every synced grant of
    # the document comes through a connector with search_time_check.
    synced = [row for row in rows if _is_synced_grant(row)]
    if synced:
        return _sync_target(CheckKind.SYNC_CHECK, synced[0])
    if own_rows:
        # HIDDEN: drop with no source call (hidden from chat, or the user's
        # own pair is not granting). A pair that is DELETING or awaiting a
        # permission sync grants nothing, but the chunk can still carry the
        # user's access until the index is written, so it drops (fail closed).
        return _user_pair_target(CheckKind.HIDDEN, (granting_rows or own_rows)[0])
    return None


def _content_target(kind: CheckKind, row: DocumentGrantRow) -> CheckTarget:
    """A target with no pair: the window asks the source with the user's
    connection token (no user pair holds the document yet)."""
    if row.integration_id is None:
        raise RuntimeError(
            f"Bug: content pair {row.cc_pair_id} is on connector {row.connector_id}, which has no integration"
        )
    return CheckTarget(
        kind=kind,
        connector_id=row.connector_id,
        integration_id=row.integration_id,
        cc_pair_id=None,
        credential_id=None,
    )


def _user_pair_target(kind: CheckKind, row: DocumentGrantRow) -> CheckTarget:
    if row.integration_id is None:
        # ck_connector_per_user_integration: a template has an integration.
        raise RuntimeError(
            f"Bug: user pair {row.cc_pair_id} is on connector {row.connector_id}, which has no integration"
        )
    return CheckTarget(
        kind=kind,
        connector_id=row.connector_id,
        integration_id=row.integration_id,
        cc_pair_id=row.cc_pair_id,
        credential_id=row.credential_id,
    )


def _sync_target(kind: CheckKind, row: DocumentGrantRow) -> CheckTarget:
    if row.integration_id is None:
        # ck_connector_search_time_check_integration: a connector with the
        # check has an integration.
        raise RuntimeError(
            f"Bug: connector {row.connector_id} checks at search time but has no integration"
        )
    # No pair: the check uses the user's own connection on the integration.
    return CheckTarget(
        kind=kind,
        connector_id=row.connector_id,
        integration_id=row.integration_id,
        cc_pair_id=None,
        credential_id=None,
    )


def select_check_targets(
    db_session: Session,
    user: User,
    document_ids: list[str],
) -> CheckSelection:
    """The check target of each document that needs one, in one query. A
    document whose pairs grant this user nothing is in ``ungranted``. A
    document with no pair row at all is in ``unlinked``."""
    if user.is_anonymous:
        user_id = None
        user_emails: list[str] = []
        external_group_ids: list[str] = []
    else:
        user_id = user.id
        user_emails = [user.email, *user.prior_emails]
        external_group_ids = get_user_external_group_ids(db_session, user)

    rows_by_document: dict[str, list[DocumentGrantRow]] = defaultdict(list)
    for row in get_document_grant_rows(
        db_session,
        set(document_ids),
        user_id=user_id,
        user_emails=user_emails,
        external_group_ids=external_group_ids,
        censoring_only_sources=get_censoring_only_sources(),
    ):
        rows_by_document[row.document_id].append(row)

    # Only documents with no outright grant need the window; most searches
    # have none, and skip the query.
    window_connector_ids: set[int] = set()
    if user_id is not None and any(
        not any(_grants_outright(row) for row in rows)
        for rows in rows_by_document.values()
    ):
        window_connector_ids = set(get_window_content_pair_ids(db_session, user_id))

    targets: dict[str, CheckTarget] = {}
    checks: dict[str, DocumentAccessCheck] = {}
    ungranted: set[str] = set()
    for document_id, rows in rows_by_document.items():
        if any(_grants_outright(row) for row in rows):
            continue
        target = _conditional_target(rows, user, window_connector_ids)
        if target is None:
            ungranted.add(document_id)
            continue
        targets[document_id] = target
        checks[document_id] = DocumentAccessCheck(document_id=document_id)
    return CheckSelection(
        targets=targets,
        checks=checks,
        unlinked=set(document_ids) - set(rows_by_document),
        ungranted=ungranted,
    )
