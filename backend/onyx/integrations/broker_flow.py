"""Self-hosted Google authorization boundary. No provider or installation secrets in the database."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from onyx.auth.pkce import generate_pkce_pair
from onyx.cache.factory import get_cache_backend
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationKind,
    IntegrationOAuthProviderMode,
)
from onyx.db.integration import list_mcp_servers
from onyx.db.integration_connection import get_oauth_client
from onyx.db.models import Integration
from onyx.integrations import broker_client
from onyx.integrations.broker_config import CLIENT
from onyx.integrations.integration_catalog import CATALOG
from onyx.oauth.authorization_attempt import (
    AuthorizationAttemptStore,
    canonical_json_fingerprint,
)
from onyx.oauth.models import OAuthConfigurationFingerprint, PKCECodeVerifier
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop


class _Pending(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    fingerprint: OAuthConfigurationFingerprint
    verifier: PKCECodeVerifier = Field(repr=False)


_ATTEMPTS = AuthorizationAttemptStore(
    cache_backend_provider=get_cache_backend,
    namespace="google_broker",
    payload_type=_Pending,
)


class Connection(BaseModel):
    """Resolve on both legs from the current authenticated session and authorized integration."""

    model_config = ConfigDict(frozen=True)
    user_id: UUID
    session_id: str = Field(repr=False, exclude=True)
    integration_id: int
    configuration_fingerprint: str
    server_urls: frozenset[str]


def _binding(
    client: broker_client.BrokerClient, connection: Connection
) -> tuple[str, str]:
    if not connection.session_id or not connection.configuration_fingerprint:
        raise broker_client.BrokerRejected
    owner = canonical_json_fingerprint(
        [str(connection.user_id), connection.session_id, client.tenant_id]
    )
    fingerprint = canonical_json_fingerprint(
        [
            connection.integration_id,
            connection.configuration_fingerprint,
            client.origin,
            client.thumbprint,
            sorted(connection.server_urls),
        ]
    )
    return owner, fingerprint


def selection(server_urls: frozenset[str]) -> tuple[frozenset[str], frozenset[str]]:
    catalog = CATALOG.get("google_workspace")
    if catalog is None:
        raise broker_client.BrokerRejected
    products = set()
    scopes: set[str] = set()
    for product in catalog.products:
        if product.url not in server_urls:
            continue
        permissions = product.managed_scopes(workspace=True)
        if not permissions:
            raise broker_client.BrokerRejected
        scopes.update(permissions)
        products.add(product.key)
    if not products or len(products) != len(server_urls):
        raise broker_client.BrokerRejected
    return frozenset(products), frozenset(scopes)


def begin(
    client: broker_client.BrokerClient,
    connection: Connection,
    *,
    state: str,
    db_session: Session | None = None,
) -> str:
    products, _ = selection(connection.server_urls)
    owner, fingerprint = _binding(client, connection)
    verifier, challenge = generate_pkce_pair()
    license_row = None
    if db_session is not None:
        license_row = fetch_ee_implementation_or_noop("onyx.db.license", "get_license")(
            db_session
        )
    url = broker_client.start(
        client,
        products=products,
        state=state,
        challenge=challenge,
        license_data=license_row.license_data if license_row else None,
    )
    _ATTEMPTS.store(
        owner_id=owner,
        state=state,
        payload=_Pending(fingerprint=fingerprint, verifier=verifier),
    )
    return url


def complete(
    client: broker_client.BrokerClient,
    connection: Connection,
    *,
    state: str,
    ticket: str | None,
) -> broker_client.BrokerGrant | None:
    """Return a pending grant. Call activate after tool validation and durable local commit."""
    owner, fingerprint = _binding(client, connection)
    attempt = _ATTEMPTS.consume(owner_id=owner, state=state)
    if fingerprint != attempt.payload.fingerprint:
        raise broker_client.BrokerRejected
    if ticket is None:
        return None
    _, scopes = selection(connection.server_urls)
    return broker_client.redeem(
        client, ticket=ticket, verifier=attempt.payload.verifier, scopes=scopes
    )


def urls(integration: Integration, db_session: Session) -> frozenset[str]:
    return frozenset(
        server.server_url
        for server in list_mcp_servers(integration.id, db_session)
        if server.enabled
    )


def for_integration(
    integration: Integration, db_session: Session
) -> broker_client.BrokerClient | None:
    if (
        CLIENT is None
        or integration.kind is not IntegrationKind.MCP
        or integration.auth_method is not IntegrationAuthMethod.OAUTH2
    ):
        return None
    client = get_oauth_client(db_session, integration.id)
    if client is None or client.provider_mode is not IntegrationOAuthProviderMode.ONYX:
        return None
    try:
        selection(urls(integration, db_session))
    except broker_client.BrokerRejected:
        return None
    return CLIENT
