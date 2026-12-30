"""Shared personal index rows and a fake re-check connector, for tests that
use Postgres and Redis but no stack. Every area uses these helpers; no area
writes its own template or connection setup.

The row helpers flush and do not commit. A test that reads the rows from
another session (the token source opens its own) commits, and removes the
rows with ``delete_integration_rows`` at the end."""

import threading
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar
from unittest.mock import patch
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.access.personal_index_gate import mark_personal_index_recheck_needed
from onyx.configs.constants import DocumentSource
from onyx.connectors import factory as connector_factory
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.interfaces import (
    BaseConnector,
    CheckpointedSlimConnector,
    PermissionRecheckConnector,
    SecondsSinceUnixEpoch,
    SlimCheckpointOutput,
)
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorFailure,
    InputType,
    SlimDocumentStub,
)
from onyx.connectors.personal_index import build as recheck_build
from onyx.connectors.personal_index.models import (
    AccessResult,
    DocumentAccessCheck,
    IntegrationAccessToken,
)
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    PairingMode,
)
from onyx.db.integration_connection import get_connection
from onyx.db.models import (
    Connector,
    Connector__ConnectGroup,
    ConnectorCredentialPair,
    Credential,
    Integration,
    IntegrationConnection,
    IntegrationOAuthClient,
)

MOCK_RECHECK_SOURCE = DocumentSource.MOCK_CONNECTOR
TEMPLATE_PRUNE_FREQ_S = 30 * 24 * 3600


def user_token(email: str) -> str:
    """The access token that the fixtures store for the user. The mock
    connector server and FakeRecheckConnector key their answers by it."""
    return f"pi-token-{email}"


def create_oauth_integration(
    db_session: Session,
    owner_user_id: UUID | None = None,
    scopes: list[str] | None = None,
) -> Integration:
    """An integration with auth_method oauth2 and auth_mode individual, and a
    manual OAuth client with dummy URLs. Its kind is ``mcp`` with no MCP
    server: an ``api`` integration needs a tool or an API app
    (``ck_integration_kind_source``), and the index uses only the client and
    the connections."""
    integration = Integration(
        kind=IntegrationKind.MCP,
        name=f"pi-integration-{uuid4().hex[:8]}",
        owner_user_id=owner_user_id,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    db_session.add(integration)
    db_session.flush()
    db_session.add(
        IntegrationOAuthClient(
            integration_id=integration.id,
            provider_mode=IntegrationOAuthProviderMode.MANUAL,
            authorization_url="https://pi-oauth.invalid/authorize",
            token_url="https://pi-oauth.invalid/token",
            scopes=scopes or [],
            client_id="pi-client-id",
            client_secret="pi-client-secret",
        )
    )
    db_session.flush()
    return integration


def create_user_connection(
    db_session: Session,
    integration_id: int,
    user_id: UUID,
    *,
    access_token: str,
    refresh_token: str | None = None,
    scopes: list[str] | None = None,
    status: IntegrationConnectionStatus = IntegrationConnectionStatus.CONNECTED,
    expires_at: datetime | None = None,
) -> IntegrationConnection:
    """The user's connection. ``expires_at`` defaults to one day ahead, so
    ``ensure_fresh_connection`` does not refresh (the token URL is a dummy)."""
    connection = IntegrationConnection(
        integration_id=integration_id,
        user_id=user_id,
        secret={
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "Bearer",
        },
        expires_at=expires_at or datetime.now(timezone.utc) + timedelta(days=1),
        granted_scopes=scopes,
        status=status,
    )
    db_session.add(connection)
    db_session.flush()
    return connection


def create_template(
    db_session: Session,
    integration_id: int,
    *,
    name: str = "pi-template",
    connect_public: bool = True,
    group_ids: Sequence[int] = (),
    source: DocumentSource = MOCK_RECHECK_SOURCE,
    connector_specific_config: dict[str, Any] | None = None,
    mock_server_host: str = "localhost",
    mock_server_port: int = 8001,
) -> Connector:
    """A template as F3's create route writes it. ``connector_specific_config``
    defaults to the mock connector server's address."""
    connector = Connector(
        name=f"{name}-{uuid4().hex[:8]}",
        source=source,
        input_type=InputType.POLL,
        connector_specific_config=(
            connector_specific_config
            if connector_specific_config is not None
            else {
                "mock_server_host": mock_server_host,
                "mock_server_port": mock_server_port,
            }
        ),
        prune_freq=TEMPLATE_PRUNE_FREQ_S,
        pairing_mode=PairingMode.PER_USER,
        integration_id=integration_id,
        connect_enabled=True,
        connect_public=connect_public,
    )
    db_session.add(connector)
    db_session.flush()
    for group_id in group_ids:
        db_session.add(
            Connector__ConnectGroup(connector_id=connector.id, user_group_id=group_id)
        )
    db_session.flush()
    return connector


def connect_user(
    db_session: Session,
    connector: Connector,
    user_id: UUID,
    user_email: str,
    *,
    status: ConnectorCredentialPairStatus = ConnectorCredentialPairStatus.SCHEDULED,
) -> ConnectorCredentialPair:
    """The user's credential (linked to the user's connection on the
    template's integration, or unlinked when there is none) and user pair, as
    F4's connect writes them. Does not join document sets and does not start
    an index attempt."""
    if connector.integration_id is None:
        raise ValueError("The connector is not a template.")
    connection = get_connection(db_session, connector.integration_id, user_id)
    credential = Credential(
        source=connector.source,
        credential_json=None,
        user_id=user_id,
        admin_public=False,
        integration_connection_id=connection.id if connection else None,
    )
    db_session.add(credential)
    db_session.flush()
    mark_personal_index_recheck_needed()
    pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=f"{connector.name} ({user_email})",
        status=status,
        access_type=AccessType.PERSONAL,
        role=CCPairRole.USER,
        creator_id=user_id,
        total_docs_indexed=0,
    )
    db_session.add(pair)
    db_session.flush()
    return pair


def create_content_pair(
    db_session: Session,
    connector: Connector,
    admin_user_id: UUID,
    *,
    status: ConnectorCredentialPairStatus = ConnectorCredentialPairStatus.ACTIVE,
) -> ConnectorCredentialPair:
    """The template's content pair (stack B), as F11's create writes it: an
    ordinary credential that the admin owns, and a pair with role CONTENT and
    access type PERSONAL that grants no one."""
    credential = Credential(
        source=connector.source,
        credential_json={"pi_content": "admin"},
        user_id=admin_user_id,
        admin_public=False,
    )
    db_session.add(credential)
    db_session.flush()
    mark_personal_index_recheck_needed()
    pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=f"{connector.name} (content)",
        status=status,
        access_type=AccessType.PERSONAL,
        role=CCPairRole.CONTENT,
        creator_id=admin_user_id,
        total_docs_indexed=0,
    )
    db_session.add(pair)
    db_session.flush()
    return pair


def create_sync_pair(
    db_session: Session,
    integration_id: int | None,
    *,
    search_time_check: bool = True,
    name: str = "pi-sync",
    source: DocumentSource = MOCK_RECHECK_SOURCE,
    status: ConnectorCredentialPairStatus = ConnectorCredentialPairStatus.ACTIVE,
) -> ConnectorCredentialPair:
    """Stack C: an ordinary connector with a ``SYNC`` pair on an admin
    credential. With ``search_time_check``, its synced grants are checked
    with each user's own connection on ``integration_id``. A connector with
    an integration goes with ``delete_integration_rows``."""
    if search_time_check:
        mark_personal_index_recheck_needed()
    connector = Connector(
        name=f"{name}-{uuid4().hex[:8]}",
        source=source,
        input_type=InputType.POLL,
        connector_specific_config={},
        integration_id=integration_id,
        search_time_check=search_time_check,
    )
    db_session.add(connector)
    db_session.flush()
    credential = Credential(source=source, credential_json={}, admin_public=True)
    db_session.add(credential)
    db_session.flush()
    pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=connector.name,
        status=status,
        access_type=AccessType.SYNC,
        total_docs_indexed=0,
    )
    db_session.add(pair)
    db_session.flush()
    return pair


def delete_integration_rows(db_session: Session, integration_id: int) -> None:
    """Deletes the integration and its templates, pairs, credentials and
    connections, and commits. For tests that did not index: a pair with
    documents or index attempts must go through cc-pair deletion."""
    connector_ids = list(
        db_session.scalars(
            select(Connector.id).where(Connector.integration_id == integration_id)
        )
    )
    credential_ids = list(
        db_session.scalars(
            select(ConnectorCredentialPair.credential_id).where(
                ConnectorCredentialPair.connector_id.in_(connector_ids)
            )
        )
    )
    db_session.execute(
        delete(ConnectorCredentialPair).where(
            ConnectorCredentialPair.connector_id.in_(connector_ids)
        )
    )
    db_session.execute(delete(Credential).where(Credential.id.in_(credential_ids)))
    db_session.execute(delete(Connector).where(Connector.id.in_(connector_ids)))
    db_session.execute(
        delete(IntegrationConnection).where(
            IntegrationConnection.integration_id == integration_id
        )
    )
    db_session.execute(delete(Integration).where(Integration.id == integration_id))
    db_session.commit()


class StaticTokenSource(IntegrationTokenSource):
    """A token source that reads no database, for unit-level checks of a
    connector. Gives the tokens in order, then the last one again, and counts
    the reads in ``reads``. A token is a string (no expiry) or a pair of the
    token and its expiry. ``error`` is raised on each read."""

    def __init__(
        self,
        integration_id: int,
        *tokens: str | tuple[str, datetime | None],
        error: Exception | None = None,
    ) -> None:
        self._integration_id = integration_id
        self._tokens = [
            (token, None) if isinstance(token, str) else token
            for token in (tokens or ("t",))
        ]
        self._error = error
        self.reads = 0

    @property
    def integration_id(self) -> int:
        return self._integration_id

    def get_access_token(self) -> IntegrationAccessToken:
        self.reads += 1
        if self._error is not None:
            raise self._error
        token, expires_at = self._tokens[min(self.reads, len(self._tokens)) - 1]
        return IntegrationAccessToken(access_token=token, expires_at=expires_at)


class FakeRecheckConnector(PermissionRecheckConnector):
    """In-process re-check connector. Answers are set per (token, id); a
    missing id is left out of the answer (UNKNOWN). Records each call. The
    state is on the class, because the framework builds a new instance for
    each check. Use ``fake_recheck_connector()`` to register it for
    MOCK_RECHECK_SOURCE and reset its state."""

    same_content_for_every_reader: ClassVar[bool] = True

    _lock: ClassVar[threading.Lock] = threading.Lock()
    document_results: ClassVar[dict[tuple[str, str], AccessResult]] = {}
    node_results: ClassVar[dict[tuple[str, str], AccessResult]] = {}
    auth_error_tokens: ClassVar[set[str]] = set()
    delay_s: ClassVar[float] = 0.0
    # (token, kind, ids) per call; kind is "document" or "node".
    calls: ClassVar[list[tuple[str, str, list[str]]]] = []

    def __init__(self, **_config: Any) -> None:
        self.token_source: IntegrationTokenSource | None = None

    def load_credentials(
        self,
        credentials: dict[str, Any],  # noqa: ARG002
    ) -> dict[str, Any] | None:
        raise RuntimeError("Bug: a personal index connector loaded credentials.")

    def set_integration_token_source(
        self, token_source: IntegrationTokenSource
    ) -> None:
        self.token_source = token_source

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls.document_results = {}
            cls.node_results = {}
            cls.auth_error_tokens = set()
            cls.delay_s = 0.0
            cls.calls = []

    @classmethod
    def set_access(
        cls,
        token: str,
        results: dict[str, AccessResult],
        *,
        kind: str = "document",
        auth_error: bool = False,
    ) -> None:
        with cls._lock:
            target = cls.document_results if kind == "document" else cls.node_results
            for item_id, result in results.items():
                target[(token, item_id)] = result
            if auth_error:
                cls.auth_error_tokens.add(token)
            else:
                cls.auth_error_tokens.discard(token)

    def _answer(self, ids: Sequence[str], kind: str) -> dict[str, AccessResult]:
        if self.token_source is None:
            raise RuntimeError("Bug: the fake connector has no token source.")
        token = self.token_source.get_access_token().access_token
        cls = type(self)
        with cls._lock:
            cls.calls.append((token, kind, list(ids)))
            auth_error = token in cls.auth_error_tokens
            source = cls.document_results if kind == "document" else cls.node_results
            answer = {
                item_id: source[(token, item_id)]
                for item_id in ids
                if (token, item_id) in source
            }
        if cls.delay_s > 0:
            time.sleep(cls.delay_s)  # test-flakes: allow a slow source
        if auth_error:
            raise CredentialExpiredError("The fake source refused the token.")
        return answer

    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,  # noqa: ARG002
    ) -> dict[str, AccessResult]:
        return self._answer([check.document_id for check in checks], "document")

    def check_hierarchy_node_access(
        self,
        raw_node_ids: Sequence[str],
        *,
        deadline_monotonic: float | None = None,  # noqa: ARG002
    ) -> dict[str, AccessResult]:
        return self._answer(raw_node_ids, "node")


class FakeListingRecheckConnector(
    FakeRecheckConnector, CheckpointedSlimConnector[ConnectorCheckpoint]
):
    """Stack B: FakeRecheckConnector that also lists, so its user pairs can
    run listing-only attempts (``supports_listing_only``). The listing yields
    the stubs set for the token, in one call. With an admin credential (the
    content pair) it loads the credential and has no token source. Use
    ``fake_listing_connector()`` to register it."""

    supports_listing_only: ClassVar[bool] = True

    listings: ClassVar[dict[str, list[SlimDocumentStub | ConnectorFailure]]] = {}
    # Each listing call's token.
    listing_calls: ClassVar[list[str]] = []

    def load_credentials(
        self,
        credentials: dict[str, Any],  # noqa: ARG002
    ) -> dict[str, Any] | None:
        return None

    @classmethod
    def reset(cls) -> None:
        super().reset()
        with cls._lock:
            cls.listings = {}
            cls.listing_calls = []

    @classmethod
    def set_listing(
        cls, token: str, stubs: list[SlimDocumentStub | ConnectorFailure]
    ) -> None:
        """``stubs`` can hold a ConnectorFailure: the listing yields it."""
        with cls._lock:
            cls.listings[token] = list(stubs)

    def retrieve_slim_docs_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,  # noqa: ARG002
        end: SecondsSinceUnixEpoch,  # noqa: ARG002
        checkpoint: ConnectorCheckpoint,  # noqa: ARG002
        include_permissions: bool = False,  # noqa: ARG002
    ) -> SlimCheckpointOutput[ConnectorCheckpoint]:
        if self.token_source is None:
            raise RuntimeError("Bug: a listing-only attempt has no token source.")
        token = self.token_source.get_access_token().access_token
        cls = type(self)
        with cls._lock:
            cls.listing_calls.append(token)
            stubs = list(cls.listings.get(token, []))
        yield from stubs
        return ConnectorCheckpoint(has_more=False)

    def build_dummy_checkpoint(self) -> ConnectorCheckpoint:
        return ConnectorCheckpoint(has_more=True)

    def validate_checkpoint_json(self, checkpoint_json: str) -> ConnectorCheckpoint:
        return ConnectorCheckpoint.model_validate_json(checkpoint_json)


@contextmanager
def _register_fake(
    connector_class: type[FakeRecheckConnector],
) -> Generator[None, None, None]:
    original = connector_factory.identify_connector_class

    def identify(
        source: DocumentSource, input_type: InputType | None = None
    ) -> type[BaseConnector]:
        if source == MOCK_RECHECK_SOURCE and input_type != InputType.EVENT:
            return connector_class
        return original(source, input_type)

    connector_class.reset()
    with (
        patch.object(connector_factory, "identify_connector_class", identify),
        patch.object(recheck_build, "identify_connector_class", identify),
    ):
        try:
            yield
        finally:
            connector_class.reset()


@contextmanager
def fake_recheck_connector() -> Generator[type[FakeRecheckConnector], None, None]:
    """Registers FakeRecheckConnector for MOCK_RECHECK_SOURCE in
    ``instantiate_connector`` and ``build_recheck_connector``, with clean
    state. Other sources keep their classes."""
    with _register_fake(FakeRecheckConnector):
        yield FakeRecheckConnector


@contextmanager
def fake_listing_connector() -> Generator[
    type[FakeListingRecheckConnector], None, None
]:
    """Registers FakeListingRecheckConnector (stack B) as
    ``fake_recheck_connector`` does."""
    with _register_fake(FakeListingRecheckConnector):
        yield FakeListingRecheckConnector
