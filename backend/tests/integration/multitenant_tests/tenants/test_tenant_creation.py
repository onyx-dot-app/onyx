from http import HTTPStatus
from uuid import uuid4

from onyx.configs.constants import DocumentSource
from onyx.db.enums import AccessType
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.connector import ConnectorManager
from tests.integration.common_utils.managers.credential import CredentialManager
from tests.integration.common_utils.managers.image_generation import (
    ImageModelManager,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


def test_first_user_is_admin(reset_multitenant: None) -> None:  # noqa: ARG001
    """Test that the first user of a tenant is automatically assigned ADMIN role."""
    unique = uuid4().hex
    test_user: DATestUser = UserManager.create(
        name=f"test_{unique}", email=f"test_{unique}@example.com"
    )
    assert UserManager.is_admin(test_user)


def test_admin_can_create_credential(
    reset_multitenant: None,  # noqa: ARG001
) -> None:  # noqa: ARG001
    """Test that an admin user can create a credential in their tenant."""
    unique = uuid4().hex
    test_user: DATestUser = UserManager.create(
        name=f"test_{unique}", email=f"test_{unique}@example.com"
    )
    assert UserManager.is_admin(test_user)

    test_credential = CredentialManager.create(
        name="admin_test_credential",
        source=DocumentSource.FILE,
        curator_public=False,
        user_performing_action=test_user,
    )
    assert test_credential is not None


def test_admin_can_create_connector(
    reset_multitenant: None,  # noqa: ARG001
) -> None:  # noqa: ARG001
    """Test that an admin user can create a connector in their tenant."""
    unique = uuid4().hex
    test_user: DATestUser = UserManager.create(
        name=f"test_{unique}", email=f"test_{unique}@example.com"
    )
    assert UserManager.is_admin(test_user)

    test_connector = ConnectorManager.create(
        name="admin_test_connector",
        source=DocumentSource.FILE,
        access_type=AccessType.PRIVATE,
        user_performing_action=test_user,
    )
    assert test_connector is not None


def test_admin_can_create_and_verify_cc_pair(
    reset_multitenant: None,  # noqa: ARG001
) -> None:
    """Test that an admin user can create and verify a connector-credential pair in their tenant."""
    unique = uuid4().hex
    test_user: DATestUser = UserManager.create(
        name=f"test_{unique}", email=f"test_{unique}@example.com"
    )
    assert UserManager.is_admin(test_user)

    test_credential = CredentialManager.create(
        name="admin_test_credential",
        source=DocumentSource.FILE,
        curator_public=False,
        user_performing_action=test_user,
    )

    test_connector = ConnectorManager.create(
        name="admin_test_connector",
        source=DocumentSource.FILE,
        access_type=AccessType.PRIVATE,
        user_performing_action=test_user,
    )

    test_cc_pair = CCPairManager.create(
        connector_id=test_connector.id,
        credential_id=test_credential.id,
        name="admin_test_cc_pair",
        access_type=AccessType.PERSONAL,
        user_performing_action=test_user,
    )
    assert test_cc_pair is not None

    CCPairManager.verify(cc_pair=test_cc_pair, user_performing_action=test_user)


def test_settings_access() -> None:
    """Calls to the enterprise settings endpoint without authentication should fail with
    403 (and not 500, which will lock the web UI into a "maintenance mode" page)"""

    response = client.get(url=f"{API_SERVER_URL}/enterprise-settings")
    assert response.status_code == HTTPStatus.FORBIDDEN


def test_image_model_selected_on_tenant_provision(
    reset_multitenant: None,  # noqa: ARG001
) -> None:
    """Tenant provisioning selects an image model on the OpenAI provider and
    makes it the default."""
    unique = uuid4().hex
    test_user: DATestUser = UserManager.create(
        name=f"test_{unique}", email=f"test_{unique}@example.com"
    )
    assert UserManager.is_admin(test_user)

    default = ImageModelManager.get_default(user_performing_action=test_user)
    assert default is not None, "Provisioning should set a default image model"
    assert default["model_name"] == "gpt-image-2.5-flare"

    listed = ImageModelManager.get_listed_model(
        default["provider_id"], default["model_name"], test_user
    )
    assert listed["is_enabled"] is True
