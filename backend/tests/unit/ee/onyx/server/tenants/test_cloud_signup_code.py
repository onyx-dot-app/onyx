"""Cloud can ask for a code before a sign-up gets a new tenant.

The code comes from a sign-up link. An address that already maps to a tenant
never reaches the check, so members and invited users are not affected.
"""

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ee.onyx.server.tenants.provisioning import (
    CLOUD_SIGNUP_CODE_REQUIRED_CODE,
    check_cloud_signup_code,
    get_or_provision_tenant,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

_MODULE = "ee.onyx.server.tenants.provisioning"
EMAIL = "someone@example.com"
CODES = frozenset({"spring-launch", "partner-acme"})


class TestCheckCloudSignupCode:
    @pytest.mark.parametrize("code", [None, "", "anything"])
    def test_passes_when_no_codes_are_set(self, code: str | None) -> None:
        with patch(f"{_MODULE}.CLOUD_SIGNUP_CODES", frozenset()):
            check_cloud_signup_code(code)

    @pytest.mark.parametrize(
        "code", ["spring-launch", "partner-acme", " partner-acme "]
    )
    def test_passes_with_a_code_that_is_set(self, code: str) -> None:
        with patch(f"{_MODULE}.CLOUD_SIGNUP_CODES", CODES):
            check_cloud_signup_code(code)

    @pytest.mark.parametrize(
        "code",
        [None, "", "  ", "spring", "SPRING-LAUNCH", "spring-launch,partner-acme"],
        ids=["none", "empty", "blank", "prefix", "other case", "both codes"],
    )
    def test_refuses_without_a_code_that_is_set(self, code: str | None) -> None:
        with patch(f"{_MODULE}.CLOUD_SIGNUP_CODES", CODES):
            with pytest.raises(OnyxError) as exc_info:
                check_cloud_signup_code(code)

        assert exc_info.value.error_code is OnyxErrorCode.REGISTRATION_DISABLED
        assert exc_info.value.detail == CLOUD_SIGNUP_CODE_REQUIRED_CODE


class TestGetOrProvisionTenant:
    """The check sits after the mapping lookup and before provisioning."""

    @pytest.fixture
    def pool(self) -> Iterator[AsyncMock]:
        """A pool tenant, so a sign-up that passes completes without a database."""
        available = AsyncMock(return_value="tenant_pool")
        with (
            patch(f"{_MODULE}.MULTI_TENANT", True),
            patch(f"{_MODULE}.IS_PLAYGROUND", False),
            patch(f"{_MODULE}.DEV_MODE", True),
            patch(f"{_MODULE}.CLOUD_SIGNUP_CODES", CODES),
            patch(f"{_MODULE}.get_available_tenant", available),
            patch(f"{_MODULE}.run_alembic_migrations", MagicMock()),
            patch(f"{_MODULE}.assign_tenant_to_user", AsyncMock()),
        ):
            yield available

    @pytest.mark.asyncio
    async def test_an_address_with_a_tenant_needs_no_code(
        self, pool: AsyncMock
    ) -> None:
        """A member, or a user with a pending invitation."""
        with patch(f"{_MODULE}.resolve_tenant_id", return_value="tenant_existing"):
            tenant_id = await get_or_provision_tenant(email=EMAIL)

        assert tenant_id == "tenant_existing"
        pool.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", [None, "not-a-code"])
    async def test_a_new_tenant_is_refused_before_provisioning(
        self, pool: AsyncMock, code: str | None
    ) -> None:
        """A refusal, not the 500 that provisioning errors turn into."""
        with patch(f"{_MODULE}.resolve_tenant_id", return_value=None):
            with pytest.raises(OnyxError) as exc_info:
                await get_or_provision_tenant(email=EMAIL, signup_code=code)

        assert exc_info.value.error_code is OnyxErrorCode.REGISTRATION_DISABLED
        assert exc_info.value.detail == CLOUD_SIGNUP_CODE_REQUIRED_CODE
        pool.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_code_gets_a_new_tenant(self, pool: AsyncMock) -> None:
        with patch(f"{_MODULE}.resolve_tenant_id", return_value=None):
            tenant_id = await get_or_provision_tenant(
                email=EMAIL, signup_code="spring-launch"
            )

        assert tenant_id == "tenant_pool"
        pool.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_sign_up_stays_open_when_no_codes_are_set(
        self, pool: AsyncMock
    ) -> None:
        with (
            patch(f"{_MODULE}.CLOUD_SIGNUP_CODES", frozenset()),
            patch(f"{_MODULE}.resolve_tenant_id", return_value=None),
        ):
            tenant_id = await get_or_provision_tenant(email=EMAIL)

        assert tenant_id == "tenant_pool"
        pool.assert_awaited_once()
