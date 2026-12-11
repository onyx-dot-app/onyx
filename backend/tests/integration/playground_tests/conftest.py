"""Fixtures for the playground tests. The data plane runs with IS_PLAYGROUND
set and reads each tenant's limits from a mock control plane at
CONTROL_PLANE_API_BASE_URL."""

from collections.abc import Iterator
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from pydantic import BaseModel

from ee.onyx.db.user_tenant_mapping import get_tenant_id_for_email
from onyx.configs.app_configs import CONTROL_PLANE_API_BASE_URL
from shared_configs.configs import IS_PLAYGROUND
from tests.integration.common_utils.managers.control_plane import ControlPlaneManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_control_plane.server import create_app
from tests.integration.mock_services.mock_llm_server.server import run_in_thread

# These tests need a playground data plane. Elsewhere they are not collected.
collect_ignore_glob = [] if IS_PLAYGROUND else ["test_*.py"]


class PlaygroundTenant(BaseModel):
    admin: DATestUser
    tenant_id: str


@pytest.fixture(scope="session", autouse=True)
def control_plane() -> Iterator[ControlPlaneManager]:
    url = urlparse(CONTROL_PLANE_API_BASE_URL)
    if url.hostname is None or url.port is None:
        raise ValueError(
            f"CONTROL_PLANE_API_BASE_URL needs a host and a port: {CONTROL_PLANE_API_BASE_URL}"
        )
    # The data plane reads the URL at startup, so the mock serves at it.
    with run_in_thread(url.hostname, url.port, app=create_app()) as base_url:
        yield ControlPlaneManager(base_url)


@pytest.fixture
def playground_tenant(control_plane: ControlPlaneManager) -> PlaygroundTenant:
    """A new tenant for each test, so no test sees another's usage. The
    control plane knows it, with no overrides."""
    unique = uuid4().hex
    admin = UserManager.create(name=f"pg_{unique}", email=f"pg_{unique}@example.com")
    tenant_id = get_tenant_id_for_email(admin.email)
    control_plane.set(tenant_id)
    return PlaygroundTenant(admin=admin, tenant_id=tenant_id)
