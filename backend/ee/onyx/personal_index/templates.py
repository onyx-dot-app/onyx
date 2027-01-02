"""Personal index templates: one connector that many users connect.

A template is a connector with pairing_mode PER_USER on an integration. Each
connected user gets one user pair (role USER, PERSONAL) whose credential reads
the user's integration connection. Only full admins manage templates in v1:
manage rights live on pairs today, and a template has no admin pair.
"""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_templates import (
    delete_template_row__no_commit,
    fetch_all_template_ids,
    fetch_existing_user_group_ids,
    fetch_live_personal_index_pair_ids,
    insert_template__no_commit,
    insert_user_pair__no_commit,
    set_connect_groups__no_commit,
    template_has_pairs,
)
from ee.onyx.server.personal_index.models import (
    ConnectSettingsUpdateRequest,
    TemplateCreateRequest,
)
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.factory import (
    validate_connector_allowed,
    validate_connector_config,
)
from onyx.connectors.personal_index.build import (
    check_template_config,
    is_personal_index_eligible,
)
from onyx.db.connector import (
    connector_by_name_source_exists,
    fetch_template,
    user_pair_name,
)
from onyx.db.deletion_attempt import mark_cc_pair_deleting__no_commit
from onyx.db.document_set import (
    TemplateDocumentSetsChangedError,
    add_user_pair_to_template_document_sets__no_commit,
    lock_template_after_its_document_sets__no_commit,
    mark_template_document_sets_dirty__no_commit,
)
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
)
from onyx.db.integration import get_integration_by_id
from onyx.db.models import Connector, ConnectorCredentialPair, Credential, User
from onyx.db.personal_index import get_template_user_pairs
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError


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


def create_template__no_commit(
    db_session: Session, request: TemplateCreateRequest
) -> Connector:
    """Creates the template with no user pairs.

    Raises:
        OnyxError: The deployment does not allow the source, or the source
            cannot re-check access per user (F2); the integration is missing
            or does not sign in each user with OAuth; the name is taken; the config does not match the
            source; a frequency or a group is not valid; the connector refuses
            the config with the integration (``check_template_config``).
    """
    try:
        validate_connector_allowed(request.source)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    if not is_personal_index_eligible(request.source, request.input_type):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Source {request.source.value} with input type "
            f"{request.input_type.value} cannot be a personal index template: "
            "its connector cannot re-check access with each user's own sign-in.",
        )
    _validate_integration(db_session, request.integration_id)
    _validate_group_ids(db_session, request.connect_group_ids)
    if connector_by_name_source_exists(request.name, request.source, db_session):
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"A {request.source.value} connector named {request.name!r} exists.",
        )
    try:
        validate_connector_config(request.source, request.connector_specific_config)
        check_template_config(
            request.source,
            request.input_type,
            request.connector_specific_config,
            request.integration_id,
        )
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
        )
    except (ValueError, ConnectorValidationError) as e:
        # pydantic.ValidationError is a ValueError.
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    set_connect_groups__no_commit(db_session, connector.id, request.connect_group_ids)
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


def lock_template_or_404(db_session: Session, connector_id: int) -> Connector:
    """The template row lock, taken after the locks of its document sets
    (``lock_template_after_its_document_sets__no_commit``)."""
    try:
        template, _set_ids = lock_template_after_its_document_sets__no_commit(
            db_session, connector_id
        )
    except TemplateDocumentSetsChangedError as error:
        raise OnyxError(OnyxErrorCode.CONFLICT, str(error))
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


def delete_template__no_commit(
    db_session: Session, tenant_id: str, connector_id: int
) -> bool:
    """Deletes a template. With no pairs, the row goes at once (returns
    True). Else stops new connections, sets every user pair to DELETING and
    sets ``deleting_at``; the deletion task deletes the row with the last
    pair (returns False)."""
    # A set marked while pairs remain only syncs again.
    template = lock_template_or_404(db_session, connector_id)
    mark_template_document_sets_dirty__no_commit(db_session, [connector_id])
    if not template_has_pairs(db_session, connector_id):
        delete_template_row__no_commit(db_session, template)
        return True
    template.connect_enabled = False
    if template.deleting_at is None:
        template.deleting_at = datetime.now(timezone.utc)
    for cc_pair_id in template_child_pair_ids(db_session, connector_id):
        mark_cc_pair_deleting__no_commit(db_session, tenant_id, cc_pair_id)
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
        # An admin delete can remove a template with no pairs after the read.
        if fetch_template(db_session, connector_id, for_update=True) is None:
            continue
        if not delete_template__no_commit(db_session, tenant_id, connector_id):
            any_deleting = True
    for cc_pair_id in fetch_live_personal_index_pair_ids(db_session):
        mark_cc_pair_deleting__no_commit(db_session, tenant_id, cc_pair_id)
        any_deleting = True
    return any_deleting
