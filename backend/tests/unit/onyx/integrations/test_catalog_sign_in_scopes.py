from collections.abc import Iterator, Sequence
from itertools import combinations
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from mcp.shared.auth import ProtectedResourceMetadata

from onyx.db.enums import IntegrationOAuthProviderMode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import integration_catalog
from onyx.integrations.connections import mcp_sign_in_scopes
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.service import catalog_sign_in_scopes
from onyx.server.features.mcp.models import OAuthServerMetadata

ADMIN = MagicMock()


@pytest.fixture(autouse=True)
def _admin_can_set_up() -> Iterator[None]:
    with patch(
        "onyx.integrations.service._can_set_up",
        side_effect=lambda user, _: user is ADMIN,
    ):
        yield


@pytest.fixture
def undeclared_google() -> Iterator[None]:
    """A Google entry whose products declare no scopes: each sign-in asks for
    the scopes that the servers publish."""
    google = CATALOG["google_workspace"]
    catalog = {
        **CATALOG,
        "google_workspace": google.model_copy(
            update={
                "products": tuple(
                    product.model_copy(update={"scopes": None})
                    for product in google.products
                )
            }
        ),
    }
    with (
        patch.dict(integration_catalog.CATALOG, catalog),
        patch.object(
            integration_catalog,
            "PRODUCTS_BY_URL",
            integration_catalog.products_by_url(catalog.values()),
        ),
    ):
        yield


GOOGLE_URLS = {
    product.key: product.url for product in CATALOG["google_workspace"].products
}
# Part of what the servers publish in scopes_supported.
PUBLISHED_GOOGLE_SCOPES = {
    GOOGLE_URLS["gmail"]: [
        "https://mail.google.com/",
        "https://www.googleapis.com/auth/gmail.messages.delete",
        "https://www.googleapis.com/auth/gmail.drafts.readonly",
        "https://www.googleapis.com/auth/gmail.modify",
    ],
    GOOGLE_URLS["drive"]: [
        "https://www.googleapis.com/auth/drive",
        "https://www.googleapis.com/auth/drive.readonly",
    ],
}


async def _published(
    urls: Sequence[str],
    *,
    strict: bool = False,  # noqa: ARG001 - the signature of discover_servers_scopes
) -> list[str]:
    """What the servers publish, in place of ``discover_servers_scopes``."""
    return [
        scope
        for url in urls
        for scope in PUBLISHED_GOOGLE_SCOPES.get(url, ["admin:org"])
    ]


@pytest.mark.parametrize(
    ("product", "scopes"),
    [
        ("gmail", ["gmail.modify", "gmail.settings.basic"]),
        ("drive", ["drive"]),
        ("docs", ["documents"]),
        ("sheets", ["spreadsheets"]),
        ("slides", ["presentations"]),
        (
            "calendar",
            ["calendar.calendarlist.readonly", "calendar.freebusy", "calendar.events"],
        ),
        ("tasks", ["tasks"]),
    ],
)
def test_each_google_product_asks_only_for_its_declared_scopes(
    product: str, scopes: list[str]
) -> None:
    declared = [f"https://www.googleapis.com/auth/{scope}" for scope in scopes]
    with patch("onyx.integrations.connections.discover_servers_scopes", _published):
        assert catalog_sign_in_scopes(ADMIN, "google_workspace", [product]) == declared
        assert mcp_sign_in_scopes([GOOGLE_URLS[product]]) == (declared, True)


def test_an_own_client_asks_gmail_and_drive_only_for_their_declared_scopes() -> None:
    declared = [
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.settings.basic",
        "https://www.googleapis.com/auth/drive",
    ]
    with patch("onyx.integrations.connections.discover_servers_scopes", _published):
        assert (
            catalog_sign_in_scopes(ADMIN, "google_workspace", ["gmail", "drive"])
            == declared
        )
        assert mcp_sign_in_scopes([GOOGLE_URLS["gmail"], GOOGLE_URLS["drive"]]) == (
            declared,
            True,
        )


def test_a_product_without_declared_scopes_asks_for_what_its_server_publishes() -> None:
    hubspot = CATALOG["hubspot"].products[0]
    assert hubspot.scopes is None
    discover = AsyncMock(return_value=["crm.objects.contacts.read", "oauth"])
    with patch("onyx.integrations.connections.discover_servers_scopes", discover):
        scopes = catalog_sign_in_scopes(ADMIN, "hubspot", ["hubspot", "hubspot"])

    discover.assert_awaited_once_with([hubspot.url], strict=True)
    assert scopes == ["crm.objects.contacts.read", "oauth"]


def test_onyx_client_asks_only_for_the_scopes_of_the_products_it_serves() -> None:
    google = CATALOG["google_workspace"]
    with patch("onyx.integrations.connections.discover_servers_scopes", _published):
        github, github_complete = mcp_sign_in_scopes(
            [CATALOG["github"].products[0].url]
        )
        workspace, workspace_complete = mcp_sign_in_scopes(
            [product.url for product in google.products if product.onyx_client]
        )

    assert github_complete and workspace_complete

    # GitHub grants a scope that another requested scope includes under the
    # wider one only, so a request for both never matches the grant.
    assert github == [
        "repo",
        "read:org",
        "read:user",
        "user:email",
        "write:packages",
        "project",
        "gist",
        "notifications",
    ]
    # Onyx's client serves Docs, Sheets, Slides and Calendar only.
    assert workspace == [
        "https://www.googleapis.com/auth/documents",
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/presentations",
        "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
        "https://www.googleapis.com/auth/calendar.freebusy",
        "https://www.googleapis.com/auth/calendar.events",
    ]


def test_a_product_that_the_entry_does_not_have_is_refused() -> None:
    with pytest.raises(OnyxError, match="has no product jira"):
        catalog_sign_in_scopes(ADMIN, "github", ["github", "jira"])


async def _drive_unreachable(
    _client: object, server_url: str, _challenge_url: str | None
) -> OAuthServerMetadata:
    if "drivemcp" in server_url:
        raise httpx2.ConnectError("unreachable")
    return OAuthServerMetadata(challenge_scope="https://mail.google.com/")


@pytest.mark.usefixtures("undeclared_google")
def test_a_server_that_cannot_be_read_fails_the_list_but_not_the_sign_in() -> None:
    google = {
        product.key: product.url for product in CATALOG["google_workspace"].products
    }
    with patch(
        "onyx.server.features.mcp.oauth_discovery._discover_metadata",
        _drive_unreachable,
    ):
        # The sign-in goes on with the servers that answer, and the list may
        # be incomplete.
        assert mcp_sign_in_scopes([google["gmail"], google["drive"]]) == (
            ["https://mail.google.com/"],
            False,
        )
        # A list that an admin copies must be complete.
        with pytest.raises(OnyxError, match="Could not read the scopes"):
            catalog_sign_in_scopes(ADMIN, "google_workspace", ["gmail", "drive"])


def test_a_user_who_cannot_set_up_the_entry_cannot_read_its_scopes() -> None:
    with pytest.raises(OnyxError, match="cannot set up Google Workspace"):
        catalog_sign_in_scopes(MagicMock(), "google_workspace", ["gmail"])


async def _drive_answers_with_server_errors(
    _client: object, server_url: str, _challenge_url: str | None
) -> OAuthServerMetadata:
    if "drivemcp" in server_url:
        return OAuthServerMetadata(saw_server_error=True)
    return OAuthServerMetadata(challenge_scope="https://mail.google.com/")


@pytest.mark.usefixtures("undeclared_google")
def test_a_server_that_answers_only_server_errors_fails_the_list() -> None:
    with (
        patch(
            "onyx.server.features.mcp.oauth_discovery._discover_metadata",
            _drive_answers_with_server_errors,
        ),
        pytest.raises(OnyxError, match="Could not read the scopes"),
    ):
        catalog_sign_in_scopes(ADMIN, "google_workspace", ["gmail", "drive"])


@pytest.mark.usefixtures("undeclared_google")
def test_an_empty_scope_list_that_the_server_publishes_is_kept() -> None:
    async def published_empty(
        _client: object, _server_url: str, _challenge_url: str | None
    ) -> OAuthServerMetadata:
        return OAuthServerMetadata(
            resource_metadata=ProtectedResourceMetadata(
                resource="https://mcp.example.com",
                authorization_servers=["https://mcp.example.com"],
                scopes_supported=[],
            ),
            saw_server_error=True,
        )

    with patch(
        "onyx.server.features.mcp.oauth_discovery._discover_metadata", published_empty
    ):
        assert catalog_sign_in_scopes(ADMIN, "google_workspace", ["gmail"]) == []


def test_workspace_profile_isolates_managed_and_customer_permissions() -> None:

    products = CATALOG["google_workspace"].products
    scopes = {
        "gmail": ["gmail.modify", "gmail.settings.filters"],
        "drive": ["drive.readonly", "drive.file"],
        "docs": ["documents"],
        "sheets": ["spreadsheets"],
        "slides": ["presentations"],
        "calendar": ["calendar.calendarlist.readonly", "calendar.events"],
    }
    with patch.object(integration_catalog, "ONYX_OAUTH_GOOGLE_PROFILE", "workspace"):
        assert {
            p.key for p in products if integration_catalog.product_allowed(p, True)
        } == set(scopes)
        for size in range(1, len(scopes) + 1):
            for chosen in combinations(scopes, size):
                urls = [GOOGLE_URLS[key] for key in chosen]
                assert integration_catalog.onyx_client_serves(
                    CATALOG["google_workspace"], urls
                )
                assert mcp_sign_in_scopes(urls, onyx=True) == (
                    [
                        f"https://www.googleapis.com/auth/{scope}"
                        for key in chosen
                        for scope in scopes[key]
                    ],
                    True,
                )
        with pytest.raises(OnyxError, match="client"):
            mcp_sign_in_scopes([GOOGLE_URLS["tasks"]], onyx=True)
        assert catalog_sign_in_scopes(
            ADMIN, "google_workspace", ["gmail", "drive", "calendar", "tasks"]
        ) == [
            f"https://www.googleapis.com/auth/{scope}"
            for scope in (
                "gmail.modify",
                "gmail.settings.basic",
                "drive",
                "calendar.calendarlist.readonly",
                "calendar.freebusy",
                "calendar.events",
                "tasks",
            )
        ]


def test_workspace_client_requires_cloud_credentials_and_paid_access() -> None:
    google = CATALOG["google_workspace"]
    with (
        patch.dict(integration_catalog._ONYX_CLIENTS, {"google": ("client", "secret")}),
        patch.object(integration_catalog, "MULTI_TENANT", True),
        patch.object(integration_catalog, "ONYX_OAUTH_GOOGLE_PROFILE", "workspace"),
        patch.object(
            integration_catalog, "get_current_tenant_id", return_value="tenant_a"
        ) as tenant,
        patch.object(
            integration_catalog,
            "ONYX_OAUTH_GOOGLE_PILOT_TENANT_IDS",
            frozenset({"tenant_a"}),
        ),
        patch.object(
            integration_catalog,
            "fetch_ee_implementation_or_noop",
            return_value=MagicMock(return_value=False),
        ) as fetch_paid,
    ):
        assert integration_catalog.onyx_client(google) is None
        paid = fetch_paid.return_value
        paid.assert_called_once_with("tenant_a", payment_confirmed=False)
        paid.return_value = True
        tenant.return_value = "tenant_b"
        assert integration_catalog.onyx_client(google) is None
        tenant.return_value = "tenant_a"
        assert integration_catalog.onyx_client(google) == ("client", "secret")
        with patch.object(integration_catalog, "MULTI_TENANT", False):
            assert integration_catalog.onyx_client(google) is None
        with patch.dict(integration_catalog._ONYX_CLIENTS, {"google": ("client", "")}):
            assert integration_catalog.onyx_client(google) is None
        paid.return_value = False
        with patch.object(integration_catalog, "ONYX_OAUTH_GOOGLE_PROFILE", "default"):
            assert integration_catalog.onyx_client(google) == ("client", "secret")


def test_existing_workspace_grant_cannot_outlive_paid_access() -> None:
    client = MagicMock(provider_mode=IntegrationOAuthProviderMode.ONYX)
    with (
        patch.object(integration_catalog, "MULTI_TENANT", True),
        patch.object(integration_catalog, "ONYX_OAUTH_GOOGLE_PROFILE", "workspace"),
        patch.dict(integration_catalog._ONYX_CLIENTS, {"google": ("client", "secret")}),
        patch.object(
            integration_catalog,
            "list_mcp_servers",
            return_value=[MagicMock(server_url=GOOGLE_URLS["gmail"], enabled=True)],
        ),
        patch.object(integration_catalog, "get_oauth_client", return_value=client),
        patch.object(
            integration_catalog, "_workspace_subscription_access", return_value=True
        ) as paid,
    ):
        db = MagicMock()
        assert not integration_catalog.managed_mcp_access_denied(1, db)
        paid.return_value = False
        assert integration_catalog.managed_mcp_access_denied(1, db)
        client.provider_mode = IntegrationOAuthProviderMode.DISCOVERY
        assert not integration_catalog.managed_mcp_access_denied(1, db)
