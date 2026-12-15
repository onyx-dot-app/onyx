import pytest

from onyx.integrations import integration_catalog
from onyx.integrations.integration_catalog import CATALOG, onyx_client
from onyx.integrations.service import (
    catalog_entry_works_personally,
    catalog_product_works_personally,
)


@pytest.mark.parametrize(
    ("multi_tenant", "client_id", "client_secret", "offered"),
    [
        (True, "github-client", "github-secret", True),
        (True, "", "", False),
        (True, "github-client", "", False),
        (False, "github-client", "github-secret", False),
    ],
)
def test_onyx_client_serves_github_only_on_cloud_with_its_client(
    monkeypatch: pytest.MonkeyPatch,
    multi_tenant: bool,
    client_id: str,
    client_secret: str,
    offered: bool,
) -> None:
    monkeypatch.setattr(integration_catalog, "MULTI_TENANT", multi_tenant)
    monkeypatch.setitem(
        integration_catalog._ONYX_CLIENTS, "github", (client_id, client_secret)
    )
    github = CATALOG["github"]

    assert (onyx_client(github) is not None) is offered
    assert catalog_entry_works_personally(github) is offered
    assert catalog_product_works_personally(github, github.products[0]) is offered
