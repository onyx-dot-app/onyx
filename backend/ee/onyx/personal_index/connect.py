"""The member side of the personal index: the templates a user may connect,
the connect flow, and what happens to a user pair when its user stops
indexing or loses the connection."""

from uuid import UUID

from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_connect import (
    MemberPairRow,
    fetch_document_set_template_ids_for_sets,
    fetch_live_user_pair_ids_for_user,
    fetch_member_pairs,
    fetch_open_templates,
    insert_template_credential__no_commit,
    lock_user_connections__no_commit,
    relink_credential__no_commit,
    set_hidden_from_chat__no_commit,
    user_in_connect_groups,
)
from ee.onyx.personal_index.templates import create_template_user_pair__no_commit
from ee.onyx.server.personal_index.models import (
    ConnectTemplateResponse,
    MemberTemplate,
    MemberTemplateState,
)
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.constants import (
    CHECK_FOR_INDEXING_EXPIRES_SECONDS,
    OnyxCeleryPriority,
    OnyxCeleryTask,
)
from onyx.connectors.factory import ConnectorMissingException, identify_connector_class
from onyx.connectors.interfaces import IntegrationTokenConnector
from onyx.db.connector import fetch_template, mark_ccpair_with_indexing_trigger
from onyx.db.connector_credential_pair import (
    lock_connector_credential_pair_row,
    set_cc_pair_status__no_commit,
)
from onyx.db.deletion_attempt import mark_cc_pair_deleting__no_commit
from onyx.db.document_set import (
    TemplateDocumentSetsChangedError,
    lock_template_after_its_document_sets__no_commit,
)
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexingMode,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
)
from onyx.db.integration import get_integration_by_id
from onyx.db.integration_access import load_user_integration_states
from onyx.db.integration_connection import get_connection
from onyx.db.models import Connector, IntegrationConnection, User
from onyx.db.persona import get_persona_by_id
from onyx.db.personal_index import get_user_pair, get_user_pairs_for_connection
from onyx.db.users import lock_user_row
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.oauth import start_integration_oauth
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def _not_found(connector_id: int) -> OnyxError:
    # A template the user may not connect reads as missing.
    return OnyxError(
        OnyxErrorCode.CONNECTOR_NOT_FOUND,
        f"Personal index template {connector_id} does not exist.",
    )


def _token_connector_class(
    connector: Connector,
) -> type[IntegrationTokenConnector] | None:
    try:
        connector_class = identify_connector_class(connector.source)
    except ConnectorMissingException:
        return None
    if not issubclass(connector_class, IntegrationTokenConnector):
        return None
    return connector_class


def missing_scopes(
    connector: Connector, connection: IntegrationConnection | None
) -> list[str]:
    """The source's scopes that no granted scope covers
    (``personal_index_scope_covers``). A connection that reports
    no scopes counts as having them: the provider returned none, which means
    the requested ones (RFC 6749 section 5.1). A source that refuses the
    token later shows Reconnect."""
    connector_class = _token_connector_class(connector)
    if connector_class is None:
        return []
    required = connector_class.personal_index_scopes
    if connection is None:
        return list(required)
    if connection.granted_scopes is None:
        return []
    granted = connection.granted_scopes
    return [
        needed
        for needed in required
        if not any(
            connector_class.personal_index_scope_covers(scope, needed)
            for scope in granted
        )
    ]


def _personal_index_scopes(connector: Connector) -> list[str]:
    connector_class = _token_connector_class(connector)
    if connector_class is None:
        return []
    return list(connector_class.personal_index_scopes)


def _scopes_to_request(
    connector: Connector, connection: IntegrationConnection | None, missing: list[str]
) -> list[str]:
    """The scopes that the connection holds, then the missing ones. A
    provider that leaves ``scope`` out of its answer gets the requested
    scopes recorded as the new grant, and only Google adds the old grant by
    itself (include_granted_scopes). With no missing scope (a grant with no
    recorded scopes counts as covering), a Reconnect asks for the source's
    scopes again."""
    if not missing:
        return _personal_index_scopes(connector)
    held = connection.granted_scopes if connection is not None else None
    return list(dict.fromkeys([*(held or []), *missing]))


def _accessible_integration_ids(
    db_session: Session, user: User, integration_ids: list[int]
) -> set[int]:
    return {
        state.integration_id
        for state in load_user_integration_states(
            [user.id], db_session, integration_ids
        )
    }


def may_connect_template(db_session: Session, user: User, connector: Connector) -> bool:
    """connect_enabled, the user may use the integration, and connect_public
    or the user is in a group the template lists."""
    if (
        user.is_anonymous
        or not connector.connect_enabled
        or connector.deleting_at is not None
        or connector.integration_id is None
    ):
        return False
    if not _accessible_integration_ids(db_session, user, [connector.integration_id]):
        return False
    return connector.connect_public or bool(
        user_in_connect_groups(db_session, user.id, [connector.id])
    )


def _state(pair: MemberPairRow | None) -> MemberTemplateState:
    if pair is None:
        return MemberTemplateState.NOT_CONNECTED
    if (
        pair.connection_status is not IntegrationConnectionStatus.CONNECTED
        or pair.status == ConnectorCredentialPairStatus.INVALID
    ):
        return MemberTemplateState.NEEDS_RECONNECT
    if not pair.last_successful_index_time_set:
        return MemberTemplateState.INDEXING
    return MemberTemplateState.CONNECTED


def _member_template(
    connector: Connector,
    integration_id: int,
    integration_name: str,
    pair: MemberPairRow | None,
) -> MemberTemplate:
    return MemberTemplate(
        connector_id=connector.id,
        name=connector.name,
        source=connector.source,
        integration_id=integration_id,
        integration_name=integration_name,
        state=_state(pair),
        cc_pair_id=pair.cc_pair_id if pair else None,
        docs_indexed=pair.docs_indexed if pair else 0,
        hidden_from_chat=pair.hidden_from_chat if pair else False,
    )


def _persona_template_ids(
    db_session: Session, user: User, persona_id: int
) -> set[int] | None:
    """The templates the agent's knowledge can search. None: every template
    (the agent searches all connected sources)."""
    try:
        persona = get_persona_by_id(persona_id, user, db_session, is_for_edit=False)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.PERSONA_NOT_FOUND, str(e)) from e
    if persona.document_sets:
        return fetch_document_set_template_ids_for_sets(
            db_session, [document_set.id for document_set in persona.document_sets]
        )
    if persona.hierarchy_nodes or persona.attached_documents or persona.user_files:
        return set()
    return None


def list_member_templates(
    db_session: Session, user: User, persona_id: int | None = None
) -> list[MemberTemplate]:
    """The templates the user may connect or has connected. With
    ``persona_id``: only those the agent can search and the user has not
    connected ("Sources you can connect")."""
    templates = fetch_open_templates(db_session)
    connector_ids = [connector.id for connector, _, _ in templates]
    pairs = fetch_member_pairs(db_session, user.id, connector_ids)
    accessible = _accessible_integration_ids(
        db_session,
        user,
        sorted({integration_id for _, integration_id, _ in templates}),
    )
    in_groups = user_in_connect_groups(db_session, user.id, connector_ids)

    def may_connect(connector: Connector) -> bool:
        return (
            not user.is_anonymous
            and connector.connect_enabled
            and connector.integration_id in accessible
            and (connector.connect_public or connector.id in in_groups)
        )

    if persona_id is not None:
        searchable = _persona_template_ids(db_session, user, persona_id)
        return [
            _member_template(connector, integration_id, name, None)
            for connector, integration_id, name in templates
            if connector.id not in pairs
            and may_connect(connector)
            and (searchable is None or connector.id in searchable)
        ]
    # A user keeps seeing a pair they made, also after the admin stops new
    # connections, so they can stop indexing it.
    return [
        _member_template(connector, integration_id, name, pairs.get(connector.id))
        for connector, integration_id, name in templates
        if connector.id in pairs or may_connect(connector)
    ]


def member_template(
    db_session: Session, user: User, connector_id: int
) -> MemberTemplate:
    for template in list_member_templates(db_session, user):
        if template.connector_id == connector_id:
            return template
    raise _not_found(connector_id)


def request_first_index(tenant_id: str, db_session: Session, cc_pair_id: int) -> None:
    """Asks for an index of the pair now, at high priority. Always an UPDATE,
    never a REINDEX: the pre-download gate stays on only for an attempt that
    is not from the beginning (contracts section 7, F5)."""
    # Read the trigger under the row lock, so a REINDEX that commits first
    # is not replaced. The helper below takes the same lock and commits.
    cc_pair = lock_connector_credential_pair_row(db_session, cc_pair_id)
    if cc_pair is None or cc_pair.indexing_trigger == IndexingMode.REINDEX:
        db_session.rollback()
        return
    mark_ccpair_with_indexing_trigger(cc_pair_id, IndexingMode.UPDATE, db_session)
    try:
        client_app.send_task(
            OnyxCeleryTask.CHECK_FOR_INDEXING,
            priority=OnyxCeleryPriority.HIGH,
            kwargs={"tenant_id": tenant_id},
            expires=CHECK_FOR_INDEXING_EXPIRES_SECONDS,
        )
    except Exception:
        # The indexing beat picks the trigger up on its own schedule.
        logger.exception("Could not send the indexing check")


def _link_pair__no_commit(
    db_session: Session,
    user: User,
    connector_id: int,
    connection: IntegrationConnection,
    *,
    after_sign_in: bool,
) -> int:
    """Creates the user's pair, or links the existing one to the connection.
    Only a link ``after_sign_in`` sets an INVALID pair back to ACTIVE: the
    sign-in replaced the token that indexing refused.
    Lock order, as in deactivation and Disconnect: the user row (FOR SHARE;
    an inactive user is refused), the user's connection row, the template
    row, then the pair. A deactivation or Disconnect that holds the user or
    connection row finishes first, and this call then finds no active user
    or no connection; one that comes later waits and then lists this pair.
    Holding the template row makes a template delete or edit wait."""
    if not lock_user_row(db_session, user.id, share=True):
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "The user is not active.")
    locked = get_connection(
        db_session, connection.integration_id, user.id, for_update=True
    )
    if (
        locked is None
        or locked.id != connection.id
        or locked.status is not IntegrationConnectionStatus.CONNECTED
    ):
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The sign-in was removed while connecting. Connect again.",
        )
    # The new pair joins the template's document sets: their locks first.
    try:
        connector, _set_ids = lock_template_after_its_document_sets__no_commit(
            db_session, connector_id
        )
    except TemplateDocumentSetsChangedError as error:
        raise OnyxError(OnyxErrorCode.CONFLICT, str(error))
    if connector is None or not may_connect_template(db_session, user, connector):
        raise _not_found(connector_id)
    existing = get_user_pair(db_session, connector_id, user.id)
    if existing is not None:
        # A Stop indexing locks only the pair, so read its status under the
        # pair lock.
        cc_pair = lock_connector_credential_pair_row(db_session, existing.id)
        if cc_pair is None or cc_pair.status == ConnectorCredentialPairStatus.DELETING:
            raise OnyxError(
                OnyxErrorCode.CONFLICT,
                "Indexing of this source stopped while connecting. Connect again.",
            )
        if (
            cc_pair.status == ConnectorCredentialPairStatus.INVALID
            and not after_sign_in
        ):
            # Indexing refused the token after this request decided that no
            # sign-in was needed.
            raise OnyxError(
                OnyxErrorCode.CONFLICT,
                "Indexing refused the sign-in while connecting. Connect again.",
            )
        relink_credential__no_commit(db_session, cc_pair.credential_id, connection.id)
        if cc_pair.status == ConnectorCredentialPairStatus.INVALID:
            set_cc_pair_status__no_commit(
                db_session, cc_pair, ConnectorCredentialPairStatus.ACTIVE
            )
        return cc_pair.id
    credential = insert_template_credential__no_commit(
        db_session, connector, user.id, connection.id
    )
    return create_template_user_pair__no_commit(
        db_session, connector, user, credential
    ).id


def connect_template(
    db_session: Session,
    user: User,
    connector_id: int,
    return_path: str | None,
    *,
    token_may_manage: bool,
) -> ConnectTemplateResponse:
    """Connects the template with the user's integration connection. Without
    a usable connection with the source's scopes, starts a sign-in that
    connects the template when it completes. Idempotent.
    ``token_may_manage``: whether the request's token allows Manage actions
    (the API-token scope cap of the sign-in routes)."""
    connector = fetch_template(db_session, connector_id)
    if (
        connector is None
        or connector.integration_id is None
        or not may_connect_template(db_session, user, connector)
    ):
        raise _not_found(connector_id)
    integration = get_integration_by_id(connector.integration_id, db_session)
    if integration is None:
        raise _not_found(connector_id)
    if integration.auth_mode is not IntegrationAuthMode.INDIVIDUAL:
        # A personal index reads each user's own grant; it must never start
        # or use the organization's sign-in.
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} does not sign in each user, so the template "
            "cannot be connected.",
        )
    connection = get_connection(db_session, connector.integration_id, user.id)
    missing = missing_scopes(connector, connection)
    pair = get_user_pair(db_session, connector_id, user.id)
    if (
        connection is None
        or connection.status is not IntegrationConnectionStatus.CONNECTED
        or missing
        # Indexing refused this connection's token. A new sign-in replaces
        # it; relinking the same token would fail again.
        or (pair is not None and pair.status == ConnectorCredentialPairStatus.INVALID)
    ):
        authorization_url = start_integration_oauth(
            integration,
            user,
            db_session,
            return_path,
            token_may_manage=token_may_manage,
            extra_scopes=_scopes_to_request(connector, connection, missing),
            personal_index_connector_id=connector_id,
        )
        return ConnectTemplateResponse(
            state="sign_in_required", authorization_url=authorization_url
        )
    cc_pair_id = _link_pair__no_commit(
        db_session, user, connector_id, connection, after_sign_in=False
    )
    db_session.commit()
    request_first_index(get_current_tenant_id(), db_session, cc_pair_id)
    return ConnectTemplateResponse(state="connected", cc_pair_id=cc_pair_id)


def connect_after_sign_in(db_session: Session, user: User, connector_id: int) -> None:
    """Called by ``complete_integration_oauth`` after a sign-in that a
    connect started. The sign-in has succeeded; a failure here only logs,
    and the frontend's connect call on return reports it."""
    try:
        connector = fetch_template(db_session, connector_id)
        if connector is None or connector.integration_id is None:
            return
        connection = get_connection(db_session, connector.integration_id, user.id)
        if (
            connection is None
            or connection.status is not IntegrationConnectionStatus.CONNECTED
            or missing_scopes(connector, connection)
        ):
            logger.info(
                "The sign-in did not grant what template %s needs", connector_id
            )
            return
        cc_pair_id = _link_pair__no_commit(
            db_session, user, connector_id, connection, after_sign_in=True
        )
        db_session.commit()
        request_first_index(get_current_tenant_id(), db_session, cc_pair_id)
    except Exception:
        db_session.rollback()
        logger.exception("Could not connect template %s after sign-in", connector_id)


def set_hidden_from_chat(
    db_session: Session, user: User, connector_id: int, hidden: bool
) -> MemberTemplate:
    """Hides the user's pair from chat search, or shows it again. The pair
    keeps indexing."""
    pair = get_user_pair(db_session, connector_id, user.id)
    if pair is None:
        raise _not_found(connector_id)
    set_hidden_from_chat__no_commit(db_session, pair.id, hidden)
    db_session.commit()
    return member_template(db_session, user, connector_id)


def stop_indexing__no_commit(
    db_session: Session, tenant_id: str, user: User, connector_id: int
) -> bool:
    """Sets the user's pair to DELETING. The connection stays, so other uses
    of the integration keep working. Returns False when there is no pair."""
    pair = get_user_pair(db_session, connector_id, user.id)
    if pair is None:
        return False
    mark_cc_pair_deleting__no_commit(db_session, tenant_id, pair.id)
    return True


def on_connection_deleting__no_commit(
    db_session: Session, integration_id: int, user_id: UUID
) -> None:
    """Sets every user pair of this user on templates of this integration to
    DELETING. A Disconnect and a deactivation call it before they delete the
    connection. The connector deletion beat deletes the pairs. Locks the
    connection row first, so a connect that holds it finishes first (and its
    pair is listed here) or waits and then finds no connection."""
    tenant_id = get_current_tenant_id()
    get_connection(db_session, integration_id, user_id, for_update=True)
    for cc_pair in get_user_pairs_for_connection(db_session, integration_id, user_id):
        mark_cc_pair_deleting__no_commit(db_session, tenant_id, cc_pair.id)


def on_user_deactivating__no_commit(db_session: Session, user_id: UUID) -> None:
    """Sets every live user pair of the user to DELETING, also pairs whose
    connection is already gone. Every deactivate path and the user delete
    call it. Lock order: the user row, the user's connections, the pairs."""
    tenant_id = get_current_tenant_id()
    lock_user_row(db_session, user_id)
    lock_user_connections__no_commit(db_session, user_id)
    for cc_pair_id in fetch_live_user_pair_ids_for_user(db_session, user_id):
        mark_cc_pair_deleting__no_commit(db_session, tenant_id, cc_pair_id)
