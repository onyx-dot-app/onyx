"""The one playground caps endpoint: each admin gets the caps of the kinds
they manage."""

from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

from onyx.db.enums import Permission
from onyx.server import playground_caps


@pytest.fixture
def playground() -> Iterator[None]:
    limits = {"connectors": 5, "mcp_servers": 5, "custom_apis": 4}
    with (
        patch.object(playground_caps, "IS_PLAYGROUND", True),
        patch.object(
            playground_caps,
            "playground_cap",
            side_effect=lambda usage_type, _tenant: limits[usage_type.value],
        ),
        patch.object(playground_caps, "SITEMAP_PAGE_LIMIT", 200),
        patch.object(playground_caps, "PLAYGROUND_CONNECTOR_FILE_MAX_MB", 100),
        patch.object(playground_caps, "count_connectors", return_value=2),
        patch.object(playground_caps, "count_mcp_servers", return_value=1),
        patch.object(playground_caps, "count_custom_apis", return_value=4),
    ):
        yield


def _caps_for(
    *permissions: Permission, token: tuple[Permission, ...] | None = None
) -> playground_caps.PlaygroundCaps:
    """The caps for a user who holds ``permissions``, through a session, or a
    token scoped to ``token`` when given."""
    with (
        patch.object(
            playground_caps,
            "has_global_permission",
            side_effect=lambda _user, permission: permission in permissions,
        ),
        patch.object(
            playground_caps,
            "token_allows",
            side_effect=lambda _request, permission: (
                token is None or permission in token
            ),
        ),
    ):
        return playground_caps.get_playground_caps(
            MagicMock(), MagicMock(), MagicMock()
        )


@pytest.mark.usefixtures("playground")
def test_a_connector_manager_gets_the_connector_caps() -> None:
    caps = _caps_for(Permission.MANAGE_CONNECTORS)
    assert caps.connectors is not None
    assert (caps.connectors.used, caps.connectors.limit) == (2, 5)
    assert (caps.sitemap_pages, caps.connector_file_mb) == (200, 100)
    assert caps.mcp_servers is None and caps.custom_apis is None


@pytest.mark.usefixtures("playground")
def test_an_action_manager_gets_the_integration_caps() -> None:
    caps = _caps_for(Permission.MANAGE_ACTIONS)
    assert caps.mcp_servers is not None and caps.custom_apis is not None
    assert (caps.mcp_servers.used, caps.mcp_servers.limit) == (1, 5)
    assert (caps.custom_apis.used, caps.custom_apis.limit) == (4, 4)
    assert caps.connectors is None and caps.sitemap_pages is None


@pytest.mark.usefixtures("playground")
def test_an_admin_of_both_gets_both() -> None:
    caps = _caps_for(Permission.MANAGE_CONNECTORS, Permission.MANAGE_ACTIONS)
    assert caps.connectors is not None and caps.mcp_servers is not None


@pytest.mark.usefixtures("playground")
def test_a_token_gets_only_the_caps_its_scope_allows() -> None:
    """An admin of both, through a token scoped to connectors only."""
    caps = _caps_for(
        Permission.MANAGE_CONNECTORS,
        Permission.MANAGE_ACTIONS,
        token=(Permission.MANAGE_CONNECTORS,),
    )
    assert caps.connectors is not None
    assert caps.mcp_servers is None and caps.custom_apis is None


@pytest.mark.usefixtures("playground")
def test_a_user_who_manages_neither_gets_nothing() -> None:
    assert _caps_for() == playground_caps.PlaygroundCaps()


def test_a_lifted_cap_is_left_out() -> None:
    """Sales can lift a tenant's cap; the other limits still show."""
    with (
        patch.object(playground_caps, "IS_PLAYGROUND", True),
        patch.object(playground_caps, "playground_cap", return_value=None),
        patch.object(playground_caps, "SITEMAP_PAGE_LIMIT", 200),
        patch.object(playground_caps, "count_connectors", return_value=2),
        patch.object(playground_caps, "count_mcp_servers", return_value=1),
        patch.object(playground_caps, "count_custom_apis", return_value=4),
    ):
        caps = _caps_for(Permission.MANAGE_CONNECTORS, Permission.MANAGE_ACTIONS)
    assert caps.connectors is None and caps.mcp_servers is None
    assert caps.sitemap_pages is not None


def test_empty_off_the_playground() -> None:
    with patch.object(playground_caps, "IS_PLAYGROUND", False):
        caps = _caps_for(Permission.MANAGE_CONNECTORS, Permission.MANAGE_ACTIONS)
    assert caps == playground_caps.PlaygroundCaps()
