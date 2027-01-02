"""A sign-in accepts the address's only pending invitation, and only after the
credentials were checked. The acceptance can bill a seat, so a wrong password
must reach neither the invitation nor Stripe."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.security import OAuth2PasswordRequestForm

from onyx.auth.users import UserManager, _AuthenticatedLogin
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

_MODULE = "onyx.auth.users"
EMAIL = "invited@example.com"
TENANT_ID = "tenant_invited"


class _Catalog:
    """The catalog calls that a sign-in makes, by name."""

    def __init__(self, is_member: bool, accepts: bool | OnyxError) -> None:
        self.calls: list[str] = []
        self._is_member = is_member
        self._accepts = accepts

    def fetch(self, _module: str, attribute: str, *_default: Any) -> Any:
        return {
            "get_tenant_id_for_email": self._get_tenant_id_for_email,
            "is_active_member": self._is_active_member,
            "accept_sole_invitation": self._accept_sole_invitation,
        }[attribute]

    def _get_tenant_id_for_email(self, _email: str) -> str:
        self.calls.append("get_tenant_id_for_email")
        return TENANT_ID

    def _is_active_member(self, *_args: Any) -> bool:
        self.calls.append("is_active_member")
        return self._is_member

    def _accept_sole_invitation(self, email: str, tenant_id: str) -> bool:
        self.calls.append("accept_sole_invitation")
        assert (email, tenant_id) == (EMAIL, TENANT_ID)
        if isinstance(self._accepts, OnyxError):
            raise self._accepts
        return self._accepts


@pytest.fixture
def user() -> MagicMock:
    user = MagicMock()
    user.email = EMAIL
    return user


def _signed_in(user: MagicMock) -> UserManager:
    manager = UserManager.__new__(UserManager)
    manager._login = _AuthenticatedLogin(user, TENANT_ID)
    return manager


@pytest.fixture
def multi_tenant() -> Iterator[None]:
    with patch(f"{_MODULE}.MULTI_TENANT", True):
        yield


async def _session_tenant(catalog: _Catalog, user: MagicMock) -> str:
    with patch(f"{_MODULE}.fetch_ee_implementation_or_noop", side_effect=catalog.fetch):
        return await _signed_in(user).session_tenant(user)


@pytest.mark.asyncio
@pytest.mark.usefixtures("multi_tenant")
async def test_a_member_signs_in_without_touching_an_invitation(
    user: MagicMock,
) -> None:
    catalog = _Catalog(is_member=True, accepts=False)

    assert await _session_tenant(catalog, user) == TENANT_ID
    assert catalog.calls == ["is_active_member"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("multi_tenant")
async def test_the_session_accepts_the_sole_invitation(user: MagicMock) -> None:
    catalog = _Catalog(is_member=False, accepts=True)

    assert await _session_tenant(catalog, user) == TENANT_ID
    assert catalog.calls == ["is_active_member", "accept_sole_invitation"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("multi_tenant")
async def test_a_seat_that_cannot_be_billed_fails_the_sign_in(
    user: MagicMock,
) -> None:
    declined = OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "card declined")
    catalog = _Catalog(is_member=False, accepts=declined)

    with pytest.raises(OnyxError) as raised:
        await _session_tenant(catalog, user)

    assert raised.value is declined


@pytest.mark.asyncio
@pytest.mark.usefixtures("multi_tenant")
async def test_nothing_to_accept_is_a_changed_membership(user: MagicMock) -> None:
    catalog = _Catalog(is_member=False, accepts=False)

    with pytest.raises(OnyxError) as raised:
        await _session_tenant(catalog, user)

    assert raised.value.error_code is OnyxErrorCode.UNAUTHENTICATED


@pytest.mark.asyncio
@pytest.mark.usefixtures("multi_tenant")
async def test_a_wrong_password_accepts_nothing(user: MagicMock) -> None:
    """The workspace of the address is resolved before the password is
    checked. That lookup, and the failed sign-in after it, must not accept."""
    catalog = _Catalog(is_member=False, accepts=True)
    user.account_type.allows_password_login.return_value = True
    manager = UserManager.__new__(UserManager)
    manager.password_helper = MagicMock()
    manager.password_helper.verify_and_update.return_value = (False, None)
    manager.user_db = MagicMock()
    manager.user_db.get_by_email = AsyncMock(return_value=user)

    @asynccontextmanager
    async def tenant_session(_tenant_id: str) -> AsyncIterator[MagicMock]:
        yield MagicMock()

    credentials = cast(
        OAuth2PasswordRequestForm, SimpleNamespace(username=EMAIL, password="wrong")
    )
    with (
        patch(f"{_MODULE}.fetch_ee_implementation_or_noop", side_effect=catalog.fetch),
        patch.object(manager, "_tenant_session_with_bound_user_db", tenant_session),
        patch(f"{_MODULE}.emit_audit_event"),
        patch(f"{_MODULE}.count_failure"),
    ):
        assert await manager.authenticate(credentials) is None

    assert catalog.calls == ["get_tenant_id_for_email"]
