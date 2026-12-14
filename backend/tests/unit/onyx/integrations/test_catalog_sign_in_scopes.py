from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from mcp.shared.auth import ProtectedResourceMetadata

from onyx.error_handling.exceptions import OnyxError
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


def test_the_scopes_are_those_that_the_sign_in_discovers_for_the_chosen_products() -> (
    None
):
    google = {
        product.key: product.url for product in CATALOG["google_workspace"].products
    }
    discover = AsyncMock(
        return_value=[
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/documents",
        ]
    )
    with patch("onyx.integrations.connections.discover_servers_scopes", discover):
        scopes = catalog_sign_in_scopes(
            ADMIN, "google_workspace", ["gmail", "docs", "gmail"]
        )

    discover.assert_awaited_once_with([google["gmail"], google["docs"]], strict=True)
    assert scopes == [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/documents",
    ]


def test_onyx_client_asks_github_only_for_its_approved_scopes() -> None:
    github = CATALOG["github"]
    published = [
        "repo",
        "read:org",
        "read:user",
        "user:email",
        "read:packages",
        "write:packages",
        "read:project",
        "project",
        "gist",
        "notifications",
    ]
    discover = AsyncMock(return_value=[*published, "admin:org"])
    with patch("onyx.integrations.connections.discover_servers_scopes", discover):
        scopes = mcp_sign_in_scopes([github.products[0].url], github)

    # GitHub grants a scope that another requested scope includes under the
    # wider one only, so a request for both never matches the grant.
    assert scopes == [
        scope for scope in published if scope not in ("read:packages", "read:project")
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


def test_a_server_that_cannot_be_read_fails_the_list_but_not_the_sign_in() -> None:
    google = {
        product.key: product.url for product in CATALOG["google_workspace"].products
    }
    with patch(
        "onyx.server.features.mcp.oauth_discovery._discover_metadata",
        _drive_unreachable,
    ):
        # The sign-in goes on with the servers that answer.
        assert mcp_sign_in_scopes([google["gmail"], google["drive"]], None) == [
            "https://mail.google.com/"
        ]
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


def test_a_server_that_answers_only_server_errors_fails_the_list() -> None:
    with (
        patch(
            "onyx.server.features.mcp.oauth_discovery._discover_metadata",
            _drive_answers_with_server_errors,
        ),
        pytest.raises(OnyxError, match="Could not read the scopes"),
    ):
        catalog_sign_in_scopes(ADMIN, "google_workspace", ["gmail", "drive"])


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
