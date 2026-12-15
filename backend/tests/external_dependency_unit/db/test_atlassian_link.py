"""Signing in to Atlassian links the account's email to the user who started
the sign-in, only that user can finish it, an email another Onyx account holds
is refused, and only an active, verified Atlassian account counts. Atlassian's
endpoints are stubbed."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
import requests
from sqlalchemy.orm import Session

from ee.onyx.auth import atlassian_link
from ee.onyx.db.user_linked_email import fetch_linked_email_rows
from ee.onyx.server.linked_emails.api import finish_atlassian_sign_in
from onyx.access.access import get_acl_for_user
from onyx.access.utils import prefix_user_email
from onyx.db.enums import LinkedEmailSource
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.oauth.protocol import OAuthFlowParams
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

pytestmark = pytest.mark.usefixtures("enable_ee", "tenant_context")


def _atlassian_email() -> str:
    return f"alex.smith.{uuid4().hex[:8]}@atlassian.example.com"


@pytest.fixture
def users(db_session: Session) -> Generator[list[User], None, None]:
    created: list[User] = []
    yield created
    db_session.rollback()
    delete_test_user(db_session, *created)
    db_session.commit()


@pytest.fixture(autouse=True)
def atlassian_app() -> Generator[None, None, None]:
    params = OAuthFlowParams(
        authorization_url="https://auth.atlassian.com/authorize",
        token_url="https://auth.atlassian.com/oauth/token",
        client_id="client",
        client_secret="secret",
    )
    with patch.object(atlassian_link, "_FLOW_PARAMS", params):
        yield


def _finish(
    user: User,
    db_session: Session,
    state: str,
    code: str | None = "code",
    error: str | None = None,
) -> str:
    response = finish_atlassian_sign_in(
        state=state, code=code, error=error, user=user, db_session=db_session
    )
    return parse_qs(urlparse(response.headers["location"]).query)["message"][0]


def _new_user(db_session: Session, users: list[User], prefix: str) -> User:
    user = create_test_user(db_session, prefix, assign_default_group=False)
    users.append(user)
    return user


def _state_of(authorization_url: str) -> str:
    return parse_qs(urlparse(authorization_url).query)["state"][0]


@contextmanager
def _sign_in_as(atlassian_email: str) -> Iterator[None]:
    with (
        patch.object(
            atlassian_link,
            "exchange_oauth_code_for_token",
            return_value={"access_token": "token"},
        ),
        patch.object(
            atlassian_link, "_fetch_atlassian_email", return_value=atlassian_email
        ),
    ):
        yield


def _linked(db_session: Session, user: User) -> set[tuple[str, LinkedEmailSource]]:
    db_session.expire_all()
    return {
        (row.email, row.source) for row in fetch_linked_email_rows(db_session, user.id)
    }


def test_signing_in_links_the_atlassian_email(
    db_session: Session, users: list[User]
) -> None:
    user = _new_user(db_session, users, "atlassian_link_owner")
    atlassian_email = _atlassian_email()

    authorization_url = atlassian_link.start_atlassian_link(user)
    query = parse_qs(urlparse(authorization_url).query)
    assert authorization_url.startswith("https://auth.atlassian.com/authorize?")
    assert query["audience"] == ["api.atlassian.com"]
    assert query["scope"] == ["read:me"]
    assert query["redirect_uri"] == [atlassian_link.ATLASSIAN_LINK_REDIRECT_URI]

    with _sign_in_as(atlassian_email):
        message = _finish(user, db_session, _state_of(authorization_url))

    assert message == "atlassian_linked"
    assert _linked(db_session, user) == {(atlassian_email, LinkedEmailSource.ATLASSIAN)}
    assert prefix_user_email(atlassian_email) in get_acl_for_user(user, db_session)

    atlassian_link.unlink_atlassian(user, db_session)
    assert _linked(db_session, user) == set()


def test_only_the_user_who_started_can_finish(
    db_session: Session, users: list[User]
) -> None:
    starter = _new_user(db_session, users, "atlassian_link_starter")
    other = _new_user(db_session, users, "atlassian_link_other")
    state = _state_of(atlassian_link.start_atlassian_link(starter))

    with _sign_in_as(_atlassian_email()), pytest.raises(OnyxError) as error:
        atlassian_link.complete_atlassian_link(other, "code", state, db_session)

    assert error.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert _linked(db_session, other) == set()


def test_an_email_another_account_signs_in_with_is_refused(
    db_session: Session, users: list[User]
) -> None:
    user = _new_user(db_session, users, "atlassian_link_user")
    holder = _new_user(db_session, users, "atlassian_link_holder")
    state = _state_of(atlassian_link.start_atlassian_link(user))

    with _sign_in_as(holder.email):
        message = _finish(user, db_session, state)

    assert message == "atlassian_link_conflict"
    assert _linked(db_session, user) == set()


def test_the_users_own_email_is_already_theirs(
    db_session: Session, users: list[User]
) -> None:
    user = _new_user(db_session, users, "atlassian_link_same")
    state = _state_of(atlassian_link.start_atlassian_link(user))

    with _sign_in_as(user.email.upper()):
        message = _finish(user, db_session, state)

    assert message == "atlassian_link_already_yours"
    assert _linked(db_session, user) == set()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("access_denied", "atlassian_link_cancelled"),
        ("unauthorized_client", "atlassian_link_failed"),
    ],
)
def test_an_atlassian_error_links_nothing(
    db_session: Session, users: list[User], error: str, expected: str
) -> None:
    user = _new_user(db_session, users, "atlassian_link_error")
    state = _state_of(atlassian_link.start_atlassian_link(user))

    assert _finish(user, db_session, state, code=None, error=error) == expected
    assert _linked(db_session, user) == set()
    # The attempt is gone, so the state cannot be replayed.
    with _sign_in_as(_atlassian_email()), pytest.raises(OnyxError):
        atlassian_link.complete_atlassian_link(user, "code", state, db_session)


def test_an_inactive_atlassian_account_does_not_count() -> None:
    profile = MagicMock()
    profile.json.return_value = {
        "account_type": "atlassian",
        "account_status": "inactive",
        "email": "alex@atlassian.example.com",
    }
    with (
        patch.object(requests.Session, "get", return_value=profile),
        pytest.raises(OnyxError) as error,
    ):
        atlassian_link._fetch_atlassian_email("token")

    assert error.value.error_code == OnyxErrorCode.BAD_GATEWAY
