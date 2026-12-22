"""Check access when searching (personal index, stack C): the settings of a
SYNC connector whose synced grants the retrieval re-check confirms with each
user's own sign-in on ``Connector.integration_id``."""

from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors import factory as connector_factory
from onyx.connectors.factory import ConnectorMissingException
from onyx.connectors.interfaces import PermissionRecheckConnector
from onyx.db.enums import AccessType, IntegrationAuthMethod, IntegrationAuthMode
from onyx.db.integration import get_integration_by_id
from onyx.db.models import Integration, User
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop


def _integration_not_found(integration_id: int) -> ValueError:
    return ValueError(
        f"Integration {integration_id} does not exist or you cannot manage it."
    )


def _load_integration(
    db_session: Session, user: User | None, integration_id: int
) -> Integration:
    """Through the integrations routes' manager scope: binding a connector
    to an integration makes every user's sign-in on it gate search, which is
    configuring the integration."""
    if user is None:
        integration = get_integration_by_id(integration_id, db_session)
        if integration is None:
            raise _integration_not_found(integration_id)
        return integration
    # Imported here: onyx.integrations.service imports the connector routes
    # that import this module.
    from onyx.integrations.service import get_manageable_integration

    try:
        return get_manageable_integration(user, integration_id, db_session)
    except OnyxError as e:
        raise _integration_not_found(integration_id) from e


def ensure_search_time_check_available(user: User) -> None:
    """Raises ValueError when the personal-index flag is off for the
    user's tenant. Only the settings are gated: the retrieval re-check
    enforces a stored check whatever the flag (F7)."""
    if not fetch_ee_implementation_or_noop(
        "onyx.server.personal_index.flag",
        "personal_index_enabled",
        noop_return_value=False,
    )(user):
        raise ValueError("Check access when searching is not available.")


def validate_search_time_check(
    db_session: Session,
    *,
    user: User | None,
    source: DocumentSource,
    access_type: AccessType,
    search_time_check: bool,
    integration_id: int | None,
) -> None:
    """Raises ValueError when the settings are not valid together:

    - ``search_time_check`` or ``integration_id`` on an access type that is
      not SYNC;
    - ``search_time_check`` with no integration
      (``ck_connector_search_time_check_integration``);
    - an integration that does not exist or that ``user`` may not manage
      (one message for both, so the error does not show which IDs exist), or
      that does not sign in each user with OAuth (auth method oauth2,
      individual sign-in). Pass ``user`` whenever the caller sets or changes
      the integration; None only when it stays as stored;
    - ``search_time_check`` on a source whose connector cannot re-check
      access (not a PermissionRecheckConnector)."""
    if not search_time_check and integration_id is None:
        return
    if access_type != AccessType.SYNC:
        raise ValueError(
            "Check access when searching and its integration apply only to the "
            "SYNC access type."
        )
    if integration_id is None:
        raise ValueError(
            "Check access when searching needs an integration that each user "
            "signs in to."
        )
    integration = _load_integration(db_session, user, integration_id)
    if (
        integration.auth_method != IntegrationAuthMethod.OAUTH2
        or integration.auth_mode != IntegrationAuthMode.INDIVIDUAL
    ):
        raise ValueError(
            "Check access when searching needs an integration where each user "
            "signs in with OAuth (auth method oauth2, individual sign-in)."
        )
    if not search_time_check:
        return
    try:
        connector_class = connector_factory.identify_connector_class(source)
    except ConnectorMissingException:
        connector_class = None
    if connector_class is None or not issubclass(
        connector_class, PermissionRecheckConnector
    ):
        raise ValueError(
            f"Source {source.value} cannot check access when searching: its "
            "connector cannot re-check access with a user's own sign-in."
        )
