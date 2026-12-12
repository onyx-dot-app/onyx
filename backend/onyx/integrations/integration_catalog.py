"""The Onyx integration catalog: suggested vendor MCP servers that an admin
can set up in a few clicks, as many times as the organization needs. It holds
only what no server publishes: the products and their default URLs, the setup
steps of the vendor's console, and which products Onyx's own client serves.
The servers publish their sign-in: Onyx discovers the OAuth endpoints, the
client registration and the scopes at sign-in.

The catalog is a data file, ``integration_catalog.json``, next to this module.
Tests can replace it with TEST_INTEGRATION_CATALOG_PATH."""

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, field_validator, model_validator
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
    TEST_INTEGRATION_CATALOG_PATH,
)
from onyx.db.enums import IntegrationOAuthProviderMode
from onyx.db.integration import list_mcp_servers
from onyx.db.models import Integration, MCPServer
from onyx.integrations.models import McpEndpoint, McpServerConfig
from onyx.utils.url import mcp_server_match_key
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


class CatalogProduct(BaseModel):
    """One MCP server of a catalog entry."""

    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    url: str
    # URLs that the product had before: a server stored at one is still this
    # product. Setup and new servers use ``url``; a stored URL is never
    # changed.
    former_urls: tuple[str, ...] = ()
    default_on: bool = True
    # Onyx's own client serves the product. A curated choice: a product off
    # this list needs the organization's own client.
    onyx_client: bool = False
    # The server asks the user to confirm its sensitive actions with a form
    # (MCP elicitation), so each of its tools runs without Onyx's approval
    # card by default.
    confirms_actions: bool = False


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

    @model_validator(mode="after")
    def _one_product_at_each_url(self) -> "IntegrationCatalog":
        urls = [
            mcp_server_match_key(url)
            for entry in self.integrations
            for product in entry.products
            for url in (product.url, *product.former_urls)
        ]
        if None in urls or len(urls) != len(set(urls)):
            raise ValueError(
                "Each catalog product needs URLs of its own, former URLs included"
            )
        return self


CATALOG: dict[str, CatalogIntegration] = {
    entry.key: entry
    for entry in IntegrationCatalog.model_validate(
        json.loads(
            Path(
                TEST_INTEGRATION_CATALOG_PATH
                or Path(__file__).parent / "integration_catalog.json"
            ).read_text()
        )
    ).integrations
}


class CatalogMatch(NamedTuple):
    entry: CatalogIntegration
    product: CatalogProduct


def products_by_url(
    entries: Iterable[CatalogIntegration],
) -> dict[str, CatalogMatch]:
    """The catalog product at the match key (utils/url.py:mcp_server_match_key)
    of each product URL and each former URL of a product."""
    return {
        key: CatalogMatch(entry=entry, product=product)
        for entry in entries
        for product in entry.products
        for url in (product.url, *product.former_urls)
        if (key := mcp_server_match_key(url)) is not None
    }


PRODUCTS_BY_URL = products_by_url(CATALOG.values())


def catalog_product_of(url: str) -> CatalogMatch | None:
    """The catalog product at the server URL, whether the server came from
    the catalog or an admin added it by URL."""
    key = mcp_server_match_key(url)
    return PRODUCTS_BY_URL.get(key) if key is not None else None


def server_identity(url: str) -> str | None:
    """What makes two server URLs one server: the match key of the
    product's catalog URL for a catalog product (its URL or a former one),
    else the match key of the URL (utils/url.py:mcp_server_match_key)."""
    match = catalog_product_of(url)
    return mcp_server_match_key(match.product.url if match is not None else url)


def confirms_actions(url: str) -> bool:
    """The catalog product at the server URL asks the user to confirm its
    sensitive actions itself."""
    match = catalog_product_of(url)
    return match is not None and match.product.confirms_actions


def catalog_entry_of(server_urls: Iterable[str]) -> CatalogIntegration | None:
    """The catalog entry of an MCP integration: the entry whose products all
    of its servers are, else None (a custom integration)."""
    entry: CatalogIntegration | None = None
    for url in server_urls:
        match = catalog_product_of(url)
        if match is None or (entry is not None and match.entry.key != entry.key):
            return None
        entry = match.entry
    return entry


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


def uses_onyx_client(
    entry: CatalogIntegration | None, provider_mode: IntegrationOAuthProviderMode | None
) -> bool:
    """An admin picked Onyx's own client for the integration (the onyx
    provider mode), and this deployment has one for its catalog entry. Onyx
    never stores its client in a tenant."""
    return (
        entry is not None
        and provider_mode is IntegrationOAuthProviderMode.ONYX
        and onyx_client(entry) is not None
    )


def onyx_client_serves(entry: CatalogIntegration, server_urls: Iterable[str]) -> bool:
    """Whether Onyx's own client of the entry may sign in to each server: a
    product of the entry that the client serves."""
    return all(
        (match := catalog_product_of(url)) is not None
        and match.entry.key == entry.key
        and match.product.onyx_client
        for url in server_urls
    )


def product_allowed(product: CatalogProduct, onyx: bool) -> bool:
    """Whether the product can be on: with Onyx's own client, only a product
    that it serves."""
    return not onyx or product.onyx_client


def mcp_server_config(servers: Sequence[MCPServer]) -> McpServerConfig:
    """The servers of an MCP integration, oldest first."""
    return McpServerConfig(
        endpoints=tuple(
            McpEndpoint(
                mcp_server_id=server.id,
                name=server.name,
                url=server.server_url,
                transport=server.transport,
                sends_chat_file_ids=server.sends_chat_file_ids,
                enabled=server.enabled,
            )
            for server in servers
        )
    )


def load_mcp_server_config(
    integration: Integration, db_session: Session
) -> McpServerConfig:
    return mcp_server_config(list_mcp_servers(integration.id, db_session))
