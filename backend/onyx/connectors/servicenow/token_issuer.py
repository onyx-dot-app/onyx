"""Binds a user's ServiceNow token to the instance that issued it.

A template's ``base_url`` is the host that every member's token goes to. An
admin who edits it to another host would collect those tokens, so a token
goes only to the origin of its integration's OAuth endpoints."""

from urllib.parse import urlsplit

from onyx.connectors.exceptions import ConnectorValidationError
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.integration_connection import get_oauth_client

_DEFAULT_PORTS: dict[str, int] = {"https": 443, "http": 80}


def url_origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url.strip())
    scheme: str = parts.scheme.lower()
    return (
        scheme,
        (parts.hostname or "").lower(),
        parts.port or _DEFAULT_PORTS.get(scheme),
    )


def integration_oauth_urls(integration_id: int) -> list[str]:
    """The integration's OAuth authorization and token URLs that are set."""
    with get_session_with_current_tenant() as db_session:
        oauth_client = get_oauth_client(db_session, integration_id)
        if oauth_client is None:
            return []
        return [
            url
            for url in (oauth_client.authorization_url, oauth_client.token_url)
            if url
        ]


def ensure_token_issuer(base_url: str, integration_id: int) -> None:
    """Raises ConnectorValidationError unless the integration has OAuth
    endpoints and each of them is on the origin of ``base_url``."""
    oauth_urls: list[str] = integration_oauth_urls(integration_id)
    if not oauth_urls:
        raise ConnectorValidationError(
            "The ServiceNow integration has no OAuth authorization or token URL, "
            "so Onyx cannot confirm that the template's instance issued the "
            "user's token."
        )
    instance_origin = url_origin(base_url)
    if any(url_origin(url) != instance_origin for url in oauth_urls):
        raise ConnectorValidationError(
            "The template's ServiceNow instance is not the instance whose OAuth "
            "endpoints issue the user's token. Use the same instance URL in the "
            "template and in the integration."
        )
