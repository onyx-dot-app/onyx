"""The Onyx integration catalog: suggested vendor MCP servers that an admin
can set up in a few clicks, as many times as the organization needs. It holds
only what no server publishes: the products and their default URLs, the setup
steps of the vendor's console, and which products Onyx's own client serves.
The servers publish their sign-in: Onyx discovers the OAuth endpoints, the
client registration and the scopes at sign-in.

The catalog is a data file, ``integration_catalog.json``, next to this module."""

import json
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy.orm import Session

from onyx.configs.app_configs import (
    ONYX_OAUTH_GITHUB_CLIENT_ID,
    ONYX_OAUTH_GITHUB_CLIENT_SECRET,
    ONYX_OAUTH_GOOGLE_CLIENT_ID,
    ONYX_OAUTH_GOOGLE_CLIENT_SECRET,
    ONYX_OAUTH_HUBSPOT_CLIENT_ID,
    ONYX_OAUTH_HUBSPOT_CLIENT_SECRET,
    ONYX_OAUTH_SLACK_CLIENT_ID,
    ONYX_OAUTH_SLACK_CLIENT_SECRET,
)
from onyx.db.integration import list_mcp_servers
from onyx.db.models import Integration, MCPServer
from onyx.integrations.models import MCP_PRODUCT_SEPARATOR, McpEndpoint, McpServerConfig
from onyx.utils.url import normalize_mcp_server_url
from shared_configs.configs import MULTI_TENANT


class CatalogSetupStep(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    url: str | None = None


class CatalogSetup(BaseModel):
    """What an admin does in the vendor's console before the first sign-in."""

    model_config = ConfigDict(frozen=True)

    console_url: str | None = None
    steps: tuple[CatalogSetupStep, ...] = ()
    apis_to_enable: tuple[str, ...] = ()
    enable_command: str | None = None


class McpToolFileFields(BaseModel):
    """The fields of one tool that carry file content as base64 when the
    tool's schema does not mark them (`format: byte` or `contentEncoding:
    base64`). A field is a path of property names joined by `.`, with `[]`
    after an array: `attachments[].content`."""

    model_config = ConfigDict(frozen=True)

    arguments: tuple[str, ...] = ()
    result: tuple[str, ...] = ()


class CatalogProduct(BaseModel):
    """One MCP server of a catalog entry."""

    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    url: str
    default_on: bool = True
    # Onyx's own client serves the product. A curated choice: a product off
    # this list needs the organization's own client.
    onyx_client: bool = False
    # By tool name.
    file_fields: dict[str, McpToolFileFields] = {}
    # The server asks the user to confirm its sensitive actions with a form
    # (MCP elicitation), so each of its tools runs without Onyx's approval
    # card by default.
    confirms_actions: bool = False

    @field_validator("key")
    @classmethod
    def _key_has_no_separator(cls, key: str) -> str:
        if not key or MCP_PRODUCT_SEPARATOR in key:
            raise ValueError(f"Product key {key!r} is empty or holds the separator")
        return key


class CatalogIntegration(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    description: str
    # Names the Onyx client of the vendor, for cloud.
    vendor: str
    # The issuer of the vendor's authorization server. Onyx's own client
    # signs in only there, so its secret never goes to another server.
    authorization_server: str | None = None
    # The scopes that Onyx's own client is approved for. None: Onyx's client
    # does not serve this catalog entry.
    onyx_client_scopes: tuple[str, ...] | None = None
    # The vendor gives no automatic client registration, so the admin
    # creates a client in the vendor's console and enters it.
    needs_oauth_client: bool
    setup: CatalogSetup = CatalogSetup()
    products: tuple[CatalogProduct, ...]

    @field_validator("products")
    @classmethod
    def _unique_products(
        cls, products: tuple[CatalogProduct, ...]
    ) -> tuple[CatalogProduct, ...]:
        keys = [product.key for product in products]
        if not keys or len(keys) != len(set(keys)):
            raise ValueError("A catalog entry needs products with unique keys")
        return products

    def product(self, key: str | None) -> CatalogProduct | None:
        return next((product for product in self.products if product.key == key), None)


class IntegrationCatalog(BaseModel):
    integrations: tuple[CatalogIntegration, ...]


CATALOG: dict[str, CatalogIntegration] = {
    entry.key: entry
    for entry in IntegrationCatalog.model_validate(
        json.loads((Path(__file__).parent / "integration_catalog.json").read_text())
    ).integrations
}

_ONYX_CLIENTS: dict[str, tuple[str, str]] = {
    "google": (ONYX_OAUTH_GOOGLE_CLIENT_ID, ONYX_OAUTH_GOOGLE_CLIENT_SECRET),
    "slack": (ONYX_OAUTH_SLACK_CLIENT_ID, ONYX_OAUTH_SLACK_CLIENT_SECRET),
    "github": (ONYX_OAUTH_GITHUB_CLIENT_ID, ONYX_OAUTH_GITHUB_CLIENT_SECRET),
    "hubspot": (ONYX_OAUTH_HUBSPOT_CLIENT_ID, ONYX_OAUTH_HUBSPOT_CLIENT_SECRET),
}


def onyx_client(entry: CatalogIntegration) -> tuple[str, str] | None:
    """Onyx's own client ID and secret for the vendor of the catalog entry.
    Only cloud has one, only when the deployment sets it, and only for an
    entry with an approved scope list and a known authorization server."""
    client_id, client_secret = _ONYX_CLIENTS.get(entry.vendor, ("", ""))
    if (
        not MULTI_TENANT
        or not client_id
        or not client_secret
        or entry.onyx_client_scopes is None
        or entry.authorization_server is None
    ):
        return None
    return client_id, client_secret


def uses_onyx_client(entry: CatalogIntegration, stored_client_id: str | None) -> bool:
    """An integration from the catalog entry that stores no client of its own
    signs in with Onyx's client, when this deployment has one. Onyx never
    stores its client in a tenant."""
    return stored_client_id is None and onyx_client(entry) is not None


def product_allowed(product: CatalogProduct, onyx: bool) -> bool:
    """Whether the product can be on: with Onyx's own client, only a product
    that it serves."""
    return not onyx or product.onyx_client


def on_catalog_host(product: CatalogProduct | None, url: str) -> bool:
    """Whether ``url`` has the scheme and host of the catalog product. Onyx's
    own client signs in only there, so its tokens never go over plain HTTP
    or to another host."""
    if product is None:
        return False
    parsed, catalog = urlparse(url), urlparse(product.url)
    return (parsed.scheme, parsed.hostname) == (catalog.scheme, catalog.hostname)


def on_catalog_hosts(entry: CatalogIntegration, servers: Sequence[MCPServer]) -> bool:
    """Whether each server is a product of the catalog entry at the catalog's
    host. Onyx's own client serves an integration only then."""
    return all(
        on_catalog_host(entry.product(server.product_key), server.server_url)
        for server in servers
    )


def catalog_entry_of(integration: Integration) -> CatalogIntegration | None:
    """The catalog entry that the integration was set up from, if the catalog
    still has it."""
    if integration.catalog_key is None:
        return None
    return CATALOG.get(integration.catalog_key)


def mcp_server_config(
    servers: Sequence[MCPServer], entry: CatalogIntegration | None
) -> McpServerConfig:
    """The servers of an MCP integration, oldest first, with what the
    catalog entry says of each product. The action keys of a
    catalog product start with the product."""
    return McpServerConfig(
        endpoints=tuple(
            McpEndpoint(
                mcp_server_id=server.id,
                url=server.server_url,
                transport=server.transport,
                sends_chat_file_ids=server.sends_chat_file_ids,
                enabled=server.enabled,
                product=server.product_key,
                product_name=product.name if product is not None else None,
                # Only the product's own endpoint confirms actions with forms.
                confirms_actions=product is not None
                and product.confirms_actions
                and normalize_mcp_server_url(server.server_url)
                == normalize_mcp_server_url(product.url),
            )
            for server in servers
            for product in [
                entry.product(server.product_key) if entry is not None else None
            ]
        )
    )


def load_mcp_server_config(
    integration: Integration, db_session: Session
) -> McpServerConfig:
    return mcp_server_config(
        list_mcp_servers(integration.id, db_session), catalog_entry_of(integration)
    )
