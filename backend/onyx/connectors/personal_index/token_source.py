"""The user's access token for a personal index connector.

A user pair's credential holds no token. It references the user's
``integration_connection`` row, which every use of the integration (the
index, its MCP servers) shares. Each read goes through
``ensure_fresh_connection``, which refreshes under one lock per connection,
so indexing, the re-check and plugin calls never race on a rotating refresh
token."""

import abc
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.connectors.exceptions import CredentialExpiredError, CredentialInvalidError
from onyx.connectors.personal_index.models import IntegrationAccessToken
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import IntegrationConnectionStatus
from onyx.db.integration import get_integration_by_id
from onyx.db.integration_connection import (
    get_connection,
    get_connection_by_id,
    mark_connection_needs_reconnect__no_commit,
)
from onyx.db.models import Credential, IntegrationConnection
from onyx.db.personal_index_credential import (
    credential_has_user_pair,
    get_credential_connection_id,
    get_credential_integration_id,
)
from onyx.integrations.connection_models import read_connection
from onyx.integrations.connections import (
    ensure_fresh_connection,
    refresh_after_rejected_token,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()


class TokenRefreshPendingError(CredentialExpiredError):
    """The token expired and its refresh did not complete (a short error at
    the provider, or another caller held the refresh lock). The source did
    not refuse anything, so the user is not asked to reconnect."""


class RejectedTokenKind(str, Enum):
    # The source refused the token (HTTP 401): a refresh can fix it.
    EXPIRED = "expired"
    # The token lacks a permission (scope) the source needs: only a new
    # sign-in fixes it.
    INVALID = "invalid"


def rejected_token_kind(error: BaseException) -> RejectedTokenKind | None:
    """What a credential error from a source call says about the token.
    None when it says nothing (the refresh did not complete) or it is not a
    credential error."""
    if isinstance(error, TokenRefreshPendingError):
        return None
    if isinstance(error, CredentialInvalidError):
        return RejectedTokenKind.INVALID
    if isinstance(error, CredentialExpiredError):
        return RejectedTokenKind.EXPIRED
    return None


_MISSING_PERMISSION_REASON = (
    "The sign-in does not give a permission that the source needs. Reconnect."
)


def report_rejected_token(
    tenant_id: str,
    kind: RejectedTokenKind,
    *,
    connection_id: int | None,
) -> None:
    """A source refused a token of this connection. A missing permission
    sets Needs reconnect. A refused token gets one refresh
    (``refresh_after_rejected_token``), which sets Needs reconnect when the
    provider refuses the refresh too. Then the member state shows Reconnect
    and Connect starts a new sign-in. Logs its errors and never raises."""
    if connection_id is None:
        return
    try:
        with _tenant_session(tenant_id) as db_session:
            connection = get_connection_by_id(db_session, connection_id)
            if (
                connection is None
                or connection.status is not IntegrationConnectionStatus.CONNECTED
            ):
                return
            if kind is RejectedTokenKind.INVALID:
                mark_connection_needs_reconnect__no_commit(
                    db_session, connection, _MISSING_PERMISSION_REASON
                )
                db_session.commit()
                return
            integration = get_integration_by_id(connection.integration_id, db_session)
            if integration is not None:
                refresh_after_rejected_token(connection, integration)
    except Exception:
        logger.exception(
            "Personal index: could not handle a refused token of connection %s",
            connection_id,
        )


def credential_connection_id(tenant_id: str, credential_id: int) -> int | None:
    with _tenant_session(tenant_id) as db_session:
        return get_credential_connection_id(db_session, credential_id)


def user_connection_id(
    tenant_id: str, integration_id: int, user_id: UUID
) -> int | None:
    with _tenant_session(tenant_id) as db_session:
        connection = get_connection(db_session, integration_id, user_id)
        return connection.id if connection is not None else None


class IntegrationTokenSource(abc.ABC):
    """Gives a connector the user's access token. Every read refreshes
    through ``ensure_fresh_connection``, under its one lock per connection.
    Call ``get_access_token`` before each source request (or each batch), or
    reuse its answer until its ``expires_at``: the token can change between
    two calls."""

    @property
    @abc.abstractmethod
    def integration_id(self) -> int:
        raise NotImplementedError

    @abc.abstractmethod
    def get_access_token(self) -> IntegrationAccessToken:
        """Raises CredentialExpiredError when the connection is gone, is
        NEEDS_RECONNECT, or has no access token after the refresh."""
        raise NotImplementedError


@contextmanager
def _tenant_session(tenant_id: str) -> Generator[Session, None, None]:
    # The refresh opens its own session and lock on the current tenant, and
    # a re-check runs in a thread pool that may not carry the contextvar.
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        with get_session_with_tenant(tenant_id=tenant_id) as db_session:
            yield db_session
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def _fresh_access_token(
    db_session: Session, connection: IntegrationConnection | None
) -> IntegrationAccessToken:
    if connection is None:
        raise CredentialExpiredError("The integration connection does not exist.")
    if connection.status is not IntegrationConnectionStatus.CONNECTED:
        raise CredentialExpiredError("The integration connection needs a reconnect.")
    integration = get_integration_by_id(connection.integration_id, db_session)
    if integration is None:
        raise CredentialExpiredError("The integration does not exist.")
    fresh = ensure_fresh_connection(connection, integration, db_session)
    if fresh is None:
        raise CredentialExpiredError("The integration connection does not exist.")
    record = read_connection(fresh)
    if record.status is not IntegrationConnectionStatus.CONNECTED:
        raise CredentialExpiredError("The integration connection needs a reconnect.")
    if not record.secret.access_token:
        raise CredentialExpiredError("The integration connection has no access token.")
    # A refresh that failed for a short time, or that another caller held
    # the lock for, leaves the old token. Like _connection_or_problem, an
    # expired token after the refresh attempt is not usable.
    if record.expires_at is not None and record.expires_at <= datetime.now(
        timezone.utc
    ):
        raise TokenRefreshPendingError(
            "The integration sign-in expired and the refresh did not complete."
        )
    return IntegrationAccessToken(
        access_token=record.secret.access_token,
        expires_at=record.expires_at,
    )


class ConnectionTokenSource(IntegrationTokenSource):
    """For a user pair: reads ``Credential.integration_connection_id``. A
    credential whose link is NULL (its connection was deleted) raises
    CredentialExpiredError, so the pair shows Reconnect."""

    def __init__(self, tenant_id: str, credential_id: int) -> None:
        self._tenant_id = tenant_id
        self._credential_id = credential_id
        self._integration_id: int | None = None

    @property
    def integration_id(self) -> int:
        if self._integration_id is None:
            with _tenant_session(self._tenant_id) as db_session:
                integration_id = get_credential_integration_id(
                    db_session, self._credential_id
                )
            if integration_id is None:
                raise ValueError(
                    f"Credential {self._credential_id} has no integration connection and no user pair on a template."
                )
            self._integration_id = integration_id
        return self._integration_id

    def get_access_token(self) -> IntegrationAccessToken:
        with _tenant_session(self._tenant_id) as db_session:
            connection_id = get_credential_connection_id(
                db_session, self._credential_id
            )
            connection = (
                None
                if connection_id is None
                else get_connection_by_id(db_session, connection_id)
            )
            return _fresh_access_token(db_session, connection)


class UserTokenSource(IntegrationTokenSource):
    """For a check with no user pair (the content window of stack B, a
    SYNC_CHECK target of stack C): the user's connection on the
    integration."""

    def __init__(self, tenant_id: str, integration_id: int, user_id: UUID) -> None:
        self._tenant_id = tenant_id
        self._integration_id = integration_id
        self._user_id = user_id

    @property
    def integration_id(self) -> int:
        return self._integration_id

    def get_access_token(self) -> IntegrationAccessToken:
        with _tenant_session(self._tenant_id) as db_session:
            return _fresh_access_token(
                db_session,
                get_connection(db_session, self._integration_id, self._user_id),
            )


def uses_integration_token(db_session: Session, credential: Credential) -> bool:
    """True when the credential is a personal index credential: it links an
    integration connection, or it holds no secret and a user pair uses it
    (its connection was deleted, so the link is NULL)."""
    if credential.integration_connection_id is not None:
        return True
    if credential.credential_json is not None:
        return False
    return credential_has_user_pair(db_session, credential.id)
