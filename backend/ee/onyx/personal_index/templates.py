"""Personal index templates: one connector that many users connect.

A template is a connector with pairing_mode PER_USER on an integration. Each
connected user gets one user pair (role USER, PERSONAL) whose credential reads
the user's integration connection. Only full admins manage templates in v1:
manage rights live on pairs today, and a template has no admin pair.

Stack B: a template can also have one content pair (role CONTENT), made at
creation with an admin credential. It fetches content and grants no one; each
user pair then lists only document IDs with the user's own sign-in.
"""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_templates import (
    delete_template_row__no_commit,
    fetch_all_template_ids,
    fetch_existing_user_group_ids,
    fetch_live_personal_index_pair_ids,
    insert_content_pair__no_commit,
    insert_template__no_commit,
    insert_user_pair__no_commit,
    set_connect_groups__no_commit,
    template_has_pairs,
)
from ee.onyx.server.personal_index.models import (
    ConnectSettingsUpdateRequest,
    TemplateCreateRequest,
)
from onyx.connectors.factory import (
    validate_connector_allowed,
    validate_connector_config,
)
from onyx.connectors.personal_index.build import (
    is_personal_index_eligible,
    supports_content_credential,
)
from onyx.db.connector import (
    connector_by_name_source_exists,
    content_pair_name,
    fetch_template,
    user_pair_name,
)
from onyx.db.connector_credential_pair import (
    lock_connector_credential_pair_row,
    set_cc_pair_status__no_commit,
)
from onyx.db.credentials import fetch_credential_by_id_for_user
from onyx.db.document_set import (
    add_user_pair_to_template_document_sets__no_commit,
    mark_template_document_sets_dirty__no_commit,
)
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IntegrationAuthMethod,
    IntegrationAuthMode,
)
from onyx.db.index_attempt import cancel_indexing_attempts_for_ccpair
from onyx.db.integration import get_integration_by_id
from onyx.db.models import Connector, ConnectorCredentialPair, Credential, User
from onyx.db.personal_index import get_content_pair, get_template_user_pairs
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.redis.redis_connector import RedisConnector


def _validate_integration(db_session: Session, integration_id: int) -> None:
    """A template's users sign in through the integration's OAuth client,
    each with their own grant."""
    integration = get_integration_by_id(integration_id, db_session)
    if integration is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"Integration {integration_id} does not exist."
        )
    if (
        integration.auth_method != IntegrationAuthMethod.OAUTH2
        or integration.auth_mode != IntegrationAuthMode.INDIVIDUAL
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A personal index template needs an integration where each user "
            "signs in with OAuth (auth method oauth2, individual sign-in).",
        )


def _validate_group_ids(db_session: Session, group_ids: list[int]) -> None:
    missing = sorted(
        set(group_ids) - fetch_existing_user_group_ids(db_session, group_ids)
    )
    if missing:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, f"User groups {missing} do not exist."
        )


def _validate_content_credential(
    db_session: Session, request: TemplateCreateRequest, admin: User
) -> int | None:
    """The content credential's ID, or None when the template has none.

    Raises:
        OnyxError: ``relist_freq`` without a content credential; the source's
            user pairs cannot list with the user's token; the admin cannot
            use the credential; the credential is of another source or is a
            user's sign-in (a template credential)."""
    if request.content_credential_id is None:
        if request.relist_freq is not None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "relist_freq applies only to a template with a content credential.",
            )
        return None
    if not supports_content_credential(request.source):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Source {request.source.value} cannot take an admin content credential: "
            "its connector cannot list documents with each user's own sign-in.",
        )
    credential = fetch_credential_by_id_for_user(
        request.content_credential_id, admin, db_session
    )
    if credential is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"Credential {request.content_credential_id} does not exist.",
        )
    if credential.source != request.source:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Credential {credential.id} is for {credential.source.value}, "
            f"not {request.source.value}.",
        )
    if credential.integration_connection_id is not None or (
        credential.credential_json is None
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Credential {credential.id} is a user's sign-in, not an admin credential.",
        )
    return credential.id


def create_template__no_commit(
    db_session: Session, request: TemplateCreateRequest, admin: User
) -> Connector:
    """Creates the template with no user pairs. With a content credential,
    also creates the content pair (fixed at creation); the caller requests
    its first index after the commit (``request_first_index``).

    Raises:
        OnyxError: The deployment does not allow the source, or the source
            cannot re-check access per user (F2); the integration is missing
            or does not sign in each user with OAuth; the name is taken; the config does not match the
            source; a frequency or a group is not valid; the content
            credential is not valid (``_validate_content_credential``).
    """
    try:
        validate_connector_allowed(request.source)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    if not is_personal_index_eligible(request.source):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Source {request.source.value} cannot be a personal index template: "
            "its connector cannot re-check access with each user's own sign-in.",
        )
    _validate_integration(db_session, request.integration_id)
    _validate_group_ids(db_session, request.connect_group_ids)
    content_credential_id = _validate_content_credential(db_session, request, admin)
    if connector_by_name_source_exists(request.name, request.source, db_session):
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"A {request.source.value} connector named {request.name!r} exists.",
        )
    try:
        validate_connector_config(request.source, request.connector_specific_config)
        connector = insert_template__no_commit(
            db_session,
            name=request.name,
            source=request.source,
            input_type=request.input_type,
            connector_specific_config=request.connector_specific_config,
            integration_id=request.integration_id,
            refresh_freq=request.refresh_freq,
            prune_freq=request.prune_freq,
            indexing_start=request.indexing_start,
            connect_enabled=request.connect_enabled,
            connect_public=request.connect_public,
            relist_freq=request.relist_freq,
        )
    except ValueError as e:
        # pydantic.ValidationError is a ValueError.
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    set_connect_groups__no_commit(db_session, connector.id, request.connect_group_ids)
    if content_credential_id is not None:
        insert_content_pair__no_commit(
            db_session,
            connector_id=connector.id,
            credential_id=content_credential_id,
            admin_user_id=admin.id,
            name=content_pair_name(connector.name),
        )
    return connector


def template_or_404(
    db_session: Session, connector_id: int, *, for_update: bool = False
) -> Connector:
    template = fetch_template(db_session, connector_id, for_update=for_update)
    if template is None:
        raise OnyxError(
            OnyxErrorCode.CONNECTOR_NOT_FOUND,
            f"Personal index template {connector_id} does not exist.",
        )
    return template


def update_connect_settings__no_commit(
    db_session: Session, connector_id: int, request: ConnectSettingsUpdateRequest
) -> Connector:
    """Changes who may connect. Existing user pairs stay: turning connect
    off stops new connections only."""
    template = template_or_404(db_session, connector_id, for_update=True)
    if template.deleting_at is not None:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"Personal index template {connector_id} is being deleted.",
        )
    if request.connect_enabled is not None:
        template.connect_enabled = request.connect_enabled
    if request.connect_public is not None:
        template.connect_public = request.connect_public
    if request.connect_group_ids is not None:
        _validate_group_ids(db_session, request.connect_group_ids)
        set_connect_groups__no_commit(
            db_session, connector_id, request.connect_group_ids
        )
    return template


def mark_user_pair_deleting__no_commit(
    db_session: Session, tenant_id: str, cc_pair_id: int
) -> None:
    """Sets a template pair (a user pair, or the content pair) to DELETING
    and cancels its index attempts, as the admin deletion route does. The connector deletion beat then deletes the
    pair and the documents only it holds. Call
    ``send_connector_deletion_check`` after the commit. Never commits: the
    deactivate, user delete and Disconnect paths roll it back with the rest
    of their transaction."""
    cc_pair = lock_connector_credential_pair_row(db_session, cc_pair_id)
    if cc_pair is None or cc_pair.status == ConnectorCredentialPairStatus.DELETING:
        return
    # A new deletion starts its own revoke-and-wait.
    RedisConnector(tenant_id, cc_pair_id).stop.clear_timeout()
    cancel_indexing_attempts_for_ccpair(
        cc_pair_id=cc_pair_id, db_session=db_session, include_secondary_index=True
    )
    set_cc_pair_status__no_commit(
        db_session, cc_pair, ConnectorCredentialPairStatus.DELETING
    )


def delete_template__no_commit(
    db_session: Session, tenant_id: str, connector_id: int
) -> bool:
    """Deletes a template. With no pairs, the row goes at once (returns
    True). Else stops new connections, sets every user pair to DELETING and
    sets ``deleting_at``; the deletion task deletes the row with the last
    pair (returns False)."""
    # Document set rows before the template row, the order of a document set
    # edit that links the template. A set marked while pairs remain only
    # syncs again.
    mark_template_document_sets_dirty__no_commit(db_session, [connector_id])
    template = template_or_404(db_session, connector_id, for_update=True)
    # A set that an edit linked before the template lock: the sets locked
    # above cost no wait.
    mark_template_document_sets_dirty__no_commit(db_session, [connector_id])
    if not template_has_pairs(db_session, connector_id):
        delete_template_row__no_commit(db_session, template)
        return True
    template.connect_enabled = False
    if template.deleting_at is None:
        template.deleting_at = datetime.now(timezone.utc)
    for cc_pair_id in template_child_pair_ids(db_session, connector_id):
        mark_user_pair_deleting__no_commit(db_session, tenant_id, cc_pair_id)
    content_pair = get_content_pair(db_session, connector_id)
    if content_pair is not None:
        mark_user_pair_deleting__no_commit(db_session, tenant_id, content_pair.id)
    return False


def create_template_user_pair__no_commit(
    db_session: Session, connector: Connector, user: User, credential: Credential
) -> ConnectorCredentialPair:
    """The user's pair on the template: PERSONAL, role USER, SCHEDULED, named
    after the template and the user. It joins every document set that links
    the template. The caller holds the template row lock (connect), so a
    template delete cannot miss it. The only way, with the stack B content
    pair, to add a pair to a template."""
    cc_pair = insert_user_pair__no_commit(
        db_session,
        connector_id=connector.id,
        credential_id=credential.id,
        user_id=user.id,
        name=user_pair_name(connector.name, user.email),
    )
    add_user_pair_to_template_document_sets__no_commit(
        db_session, connector.id, cc_pair.id
    )
    return cc_pair


def template_child_pair_ids(db_session: Session, connector_id: int) -> list[int]:
    """The template's live user pairs."""
    return [pair.id for pair in get_template_user_pairs(db_session, connector_id)]


def delete_all_personal_index_data__no_commit(
    db_session: Session, tenant_id: str
) -> bool:
    """For the Community downgrade. The personal index is Enterprise only,
    and its pairs must never become public. Deletes every template as the
    admin delete route does, then sets any other live personal index pair to
    DELETING. Returns whether a pair is now DELETING: then call
    ``send_connector_deletion_check`` after the commit."""
    any_deleting = False
    template_ids = fetch_all_template_ids(db_session)
    # The document sets of every template first, in one id order: the
    # transaction keeps each template lock until its commit.
    mark_template_document_sets_dirty__no_commit(db_session, template_ids)
    for connector_id in template_ids:
        if not delete_template__no_commit(db_session, tenant_id, connector_id):
            any_deleting = True
    for cc_pair_id in fetch_live_personal_index_pair_ids(db_session):
        mark_user_pair_deleting__no_commit(db_session, tenant_id, cc_pair_id)
        any_deleting = True
    return any_deleting
