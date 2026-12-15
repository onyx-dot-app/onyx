from collections.abc import Iterator, Sequence
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from mcp.shared.auth import ProtectedResourceMetadata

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
    # Onyx's client is approved for none of the Gmail and Drive scopes.
    assert workspace == [
        "https://www.googleapis.com/auth/documents",
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/presentations",
        "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
        "https://www.googleapis.com/auth/calendar.freebusy",
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/tasks",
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
