"""The playground asks the control plane before it gives a sign-up a tenant.

The answer decides between provisioning, a refusal page and the join-or-new
choice. A control plane that cannot answer refuses: no tenant without the rules.
"""

import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from ee.onyx.server.tenants.models import SignUpDomainState
from ee.onyx.server.tenants.playground_emails import PLAYGROUND_READY_EMAIL
from ee.onyx.server.tenants.provisioning import (
    PLAYGROUND_CHECK_FAILED_CODE,
    PLAYGROUND_FREE_MAIL_CODE,
    PLAYGROUND_REFUSAL_CODES,
    check_playground_address,
    check_playground_sign_up,
    fetch_sign_up_domain_state,
    get_or_provision_tenant,
    is_team_choice_refusal,
)
from ee.onyx.server.tenants.signup_cap import PLAYGROUND_SIGNUP_FULL_CODE
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

_MODULE = "ee.onyx.server.tenants.provisioning"
EMAIL = "someone@example.com"


# Kept before any patch: the tests patch `httpx.AsyncClient` on the module.
_ASYNC_CLIENT = httpx.AsyncClient


def _client_answering(
    handler: Callable[[httpx.Request], httpx.Response],
) -> Callable[..., httpx.AsyncClient]:
    """An httpx client that routes to `handler` instead of the network."""

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return _ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    return factory


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


class TestFetchSignUpDomainState:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", list(SignUpDomainState))
    async def test_returns_the_control_plane_answer(
        self, state: SignUpDomainState
    ) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"state": state.value})

        with (
            patch(f"{_MODULE}.generate_data_plane_token", return_value="token"),
            patch(f"{_MODULE}.httpx.AsyncClient", _client_answering(handler)),
        ):
            answer = await fetch_sign_up_domain_state(EMAIL)

        assert answer is state
        (request,) = seen
        assert request.url.path == "/sign-up-domain"
        assert request.headers["Authorization"] == "Bearer token"
        assert json.loads(request.content) == {"email": EMAIL}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("handler", "error"),
        [
            (lambda _request: httpx.Response(500, text="down"), httpx.HTTPStatusError),
            (
                lambda _request: httpx.Response(200, json={"state": "something new"}),
                ValueError,
            ),
            (_unreachable, httpx.ConnectError),
        ],
        ids=["error status", "unknown state", "unreachable"],
    )
    async def test_a_failing_control_plane_raises(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        error: type[Exception],
    ) -> None:
        with (
            patch(f"{_MODULE}.generate_data_plane_token", return_value="token"),
            patch(f"{_MODULE}.httpx.AsyncClient", _client_answering(handler)),
        ):
            with pytest.raises(error):
                await fetch_sign_up_domain_state(EMAIL)


class TestCheckPlaygroundSignUp:
    @pytest.fixture(autouse=True)
    def work_address(self) -> Iterator[MagicMock]:
        """EMAIL is a work address unless a test says otherwise. Patched so no
        test downloads the free-mail list."""
        with patch(f"{_MODULE}.is_free_mail_email", return_value=False) as check:
            yield check

    @pytest.mark.asyncio
    async def test_a_free_mail_address_is_refused_before_the_control_plane(
        self, work_address: MagicMock
    ) -> None:
        work_address.return_value = True
        control_plane = AsyncMock(return_value=SignUpDomainState.NEW)
        with patch(f"{_MODULE}.fetch_sign_up_domain_state", control_plane):
            with pytest.raises(OnyxError) as exc_info:
                await check_playground_sign_up("someone@gmail.com", start_new_team=True)

        assert exc_info.value.error_code is OnyxErrorCode.REGISTRATION_DISABLED
        assert exc_info.value.detail == PLAYGROUND_FREE_MAIL_CODE
        work_address.assert_called_once_with("someone@gmail.com")
        control_plane.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_new_passes(self) -> None:
        with patch(
            f"{_MODULE}.fetch_sign_up_domain_state",
            AsyncMock(return_value=SignUpDomainState.NEW),
        ):
            await check_playground_sign_up(EMAIL, start_new_team=False)

    @pytest.mark.asyncio
    async def test_a_control_plane_that_cannot_answer_refuses(self) -> None:
        """Even a new team: no tenant without the rules."""
        with patch(
            f"{_MODULE}.fetch_sign_up_domain_state",
            AsyncMock(side_effect=httpx.ConnectError("refused")),
        ):
            with pytest.raises(OnyxError) as exc_info:
                await check_playground_sign_up(EMAIL, start_new_team=True)

        assert exc_info.value.error_code is OnyxErrorCode.REGISTRATION_DISABLED
        assert exc_info.value.detail == PLAYGROUND_CHECK_FAILED_CODE

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", list(PLAYGROUND_REFUSAL_CODES))
    async def test_refuses_with_the_code_of_the_page(
        self, state: SignUpDomainState
    ) -> None:
        with patch(
            f"{_MODULE}.fetch_sign_up_domain_state", AsyncMock(return_value=state)
        ):
            with pytest.raises(OnyxError) as exc_info:
                await check_playground_sign_up(EMAIL, start_new_team=False)

        assert exc_info.value.error_code is OnyxErrorCode.REGISTRATION_DISABLED
        assert exc_info.value.detail == f"PLAYGROUND_{state.value.upper()}"

    @pytest.mark.asyncio
    async def test_a_new_team_passes_a_running_trial(self) -> None:
        with patch(
            f"{_MODULE}.fetch_sign_up_domain_state",
            AsyncMock(return_value=SignUpDomainState.ACTIVE_TENANT),
        ):
            await check_playground_sign_up(EMAIL, start_new_team=True)

    @pytest.mark.asyncio
    async def test_a_new_team_does_not_pass_the_limit(self) -> None:
        with patch(
            f"{_MODULE}.fetch_sign_up_domain_state",
            AsyncMock(return_value=SignUpDomainState.LIMIT_REACHED),
        ):
            with pytest.raises(OnyxError) as exc_info:
                await check_playground_sign_up(EMAIL, start_new_team=True)

        assert exc_info.value.detail == "PLAYGROUND_LIMIT_REACHED"


class TestMagicLinkHooks:
    """What the magic link routes reach for on the playground."""

    def test_the_address_check_refuses_free_mail_alone(self) -> None:
        with patch(f"{_MODULE}.is_free_mail_email", return_value=True):
            with pytest.raises(OnyxError) as exc_info:
                check_playground_address("someone@gmail.com")
        assert exc_info.value.detail == PLAYGROUND_FREE_MAIL_CODE

        with patch(f"{_MODULE}.is_free_mail_email", return_value=False):
            check_playground_address(EMAIL)

    @pytest.mark.parametrize(
        ("code", "is_question"),
        [
            (PLAYGROUND_REFUSAL_CODES[SignUpDomainState.ACTIVE_TENANT], True),
            (PLAYGROUND_REFUSAL_CODES[SignUpDomainState.EMAIL_USED], False),
            (PLAYGROUND_REFUSAL_CODES[SignUpDomainState.LIMIT_REACHED], False),
            (PLAYGROUND_CHECK_FAILED_CODE, False),
            (PLAYGROUND_FREE_MAIL_CODE, False),
        ],
    )
    def test_only_a_running_trial_is_a_question(
        self, code: str, is_question: bool
    ) -> None:
        error = OnyxError(OnyxErrorCode.REGISTRATION_DISABLED, code)
        assert is_team_choice_refusal(error) is is_question


class _SlotRecorder:
    """Stands in for `playground_signup_slot`: records when it is entered and
    what the body raised through it."""

    def __init__(self, events: list[str], refusal: OnyxError | None) -> None:
        self.events = events
        self.refusal = refusal
        self.raised: list[BaseException] = []

    def __call__(self, _user_email: str) -> Any:
        @asynccontextmanager
        async def slot() -> AsyncIterator[None]:
            self.events.append("slot")
            if self.refusal is not None:
                raise self.refusal
            try:
                yield
            except BaseException as error:
                self.raised.append(error)
                raise

        return slot()


class _SignUp:
    """Fakes what `get_or_provision_tenant` reaches for a new address, so the
    call completes without a database, and records the order of its steps."""

    def __init__(
        self,
        *,
        playground: bool = True,
        check: AsyncMock | None = None,
        pool_tenant: str | None = "tenant_pool",
        built: AsyncMock | None = None,
        cap_refusal: OnyxError | None = None,
    ) -> None:
        self.events: list[str] = []

        async def rules(_email: str, _start_new_team: bool) -> None:
            self.events.append("rules")

        async def take_from_pool() -> str | None:
            self.events.append("pool")
            return pool_tenant

        self.check = check or AsyncMock(side_effect=rules)
        self.pool = AsyncMock(side_effect=take_from_pool)
        self.built = built or AsyncMock(return_value="tenant_built")
        self.slot = _SlotRecorder(self.events, cap_refusal)
        self.email = AsyncMock()
        self._patches = [
            patch(f"{_MODULE}.MULTI_TENANT", True),
            patch(f"{_MODULE}.IS_PLAYGROUND", playground),
            patch(f"{_MODULE}.DEV_MODE", True),
            patch(f"{_MODULE}.resolve_tenant_id", return_value=None),
            patch(f"{_MODULE}.check_playground_sign_up", self.check),
            patch(f"{_MODULE}.get_available_tenant", self.pool),
            patch(f"{_MODULE}.run_alembic_migrations", MagicMock()),
            patch(f"{_MODULE}.assign_tenant_to_user", AsyncMock()),
            patch(f"{_MODULE}.create_tenant", self.built),
            patch(f"{_MODULE}.playground_signup_slot", self.slot),
            patch(f"{_MODULE}.send_email_quietly", self.email),
        ]

    def __enter__(self) -> "_SignUp":
        for active in self._patches:
            active.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        for active in reversed(self._patches):
            active.__exit__(*exc)


class TestGetOrProvisionTenant:
    """The check sits after the mapping lookup and before provisioning."""

    @pytest.mark.asyncio
    async def test_cloud_never_asks(self) -> None:
        with _SignUp(playground=False) as run:
            tenant_id = await get_or_provision_tenant(email=EMAIL, start_new_team=True)

        assert tenant_id == "tenant_pool"
        run.check.assert_not_called()

    @pytest.mark.asyncio
    async def test_playground_asks_before_provisioning(self) -> None:
        with _SignUp() as run:
            tenant_id = await get_or_provision_tenant(email=EMAIL, start_new_team=True)

        assert tenant_id == "tenant_pool"
        run.check.assert_awaited_once_with(EMAIL, True)

    @pytest.mark.asyncio
    async def test_a_refusal_reaches_the_caller_unchanged(self) -> None:
        """Not the 500 that provisioning errors turn into."""
        refusal = OnyxError(
            OnyxErrorCode.REGISTRATION_DISABLED, "PLAYGROUND_LIMIT_REACHED"
        )
        with _SignUp(check=AsyncMock(side_effect=refusal)) as run:
            with pytest.raises(OnyxError) as exc_info:
                await get_or_provision_tenant(email=EMAIL)

        assert exc_info.value is refusal
        run.pool.assert_not_called()


class TestPlaygroundSignupSlot:
    """A new tenant takes a slot after the rules and before the pool, and an
    inline build on the playground sends the ready email."""

    @pytest.mark.asyncio
    async def test_the_slot_comes_after_the_rules_and_before_the_pool(self) -> None:
        with _SignUp() as run:
            assert await get_or_provision_tenant(email=EMAIL) == "tenant_pool"

        assert run.events == ["rules", "slot", "pool"]
        run.email.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_cap_refusal_reaches_the_caller_and_takes_no_tenant(
        self,
    ) -> None:
        refusal = OnyxError(
            OnyxErrorCode.REGISTRATION_DISABLED, PLAYGROUND_SIGNUP_FULL_CODE
        )
        with _SignUp(cap_refusal=refusal) as run:
            with pytest.raises(OnyxError) as exc_info:
                await get_or_provision_tenant(email=EMAIL)

        assert exc_info.value is refusal
        assert run.events == ["rules", "slot"]

    @pytest.mark.asyncio
    async def test_a_tenant_built_inline_sends_the_ready_email(self) -> None:
        with _SignUp(pool_tenant=None) as run:
            assert await get_or_provision_tenant(email=EMAIL) == "tenant_built"

        run.email.assert_awaited_once_with(EMAIL, PLAYGROUND_READY_EMAIL)

    @pytest.mark.asyncio
    async def test_a_failed_build_passes_through_the_slot(self) -> None:
        failing_build = AsyncMock(side_effect=RuntimeError("build failed"))
        with _SignUp(pool_tenant=None, built=failing_build) as run:
            with pytest.raises(OnyxError):
                await get_or_provision_tenant(email=EMAIL)

        assert len(run.slot.raised) == 1
        run.email.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_slow_build_is_logged(self) -> None:
        logger = MagicMock()
        with (
            _SignUp(pool_tenant=None),
            patch(f"{_MODULE}.monotonic", side_effect=[0.0, 130.0]),
            patch(f"{_MODULE}.logger", logger),
        ):
            await get_or_provision_tenant(email=EMAIL)

        logger.warning.assert_called_once_with(
            "Tenant built at sign-up in %.0f s", 130.0
        )

    @pytest.mark.asyncio
    async def test_other_deployments_send_no_ready_email(self) -> None:
        with _SignUp(playground=False, pool_tenant=None) as run:
            assert await get_or_provision_tenant(email=EMAIL) == "tenant_built"

        run.email.assert_not_called()
