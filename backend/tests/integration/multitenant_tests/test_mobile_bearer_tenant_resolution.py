"""Mobile clients must stay in the same workspace without an auth cookie."""

from uuid import uuid4

from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.mobile_auth._helpers import assert_mobile_session_lifecycle


def test_mobile_bearer_resolves_tenant(reset_multitenant: None) -> None:  # noqa: ARG001
    # A fresh email provisions its own tenant; the first user is ADMIN and lives
    # in that tenant's schema, not the default/public schema.
    unique = uuid4().hex
    user: DATestUser = UserManager.create(
        name=f"mobile_{unique}", email=f"mobile_{unique}@example.com"
    )
    assert UserManager.is_admin(user)

    assert_mobile_session_lifecycle(user)
