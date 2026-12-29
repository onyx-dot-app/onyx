"""The seat lock of a bulk invite covers the seat check and the write of the
invite list, and is free while the emails go out."""

from collections.abc import Iterator
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from ee.onyx.db.license import seat_lock_id_for_tenant
from onyx.auth.invited_users import (
    add_invited_users,
    get_invited_users,
    remove_user_from_invited_users,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.server.manage import users as manage_users
from onyx.server.manage.models import EmailInviteStatus
from onyx.server.manage.users import bulk_invite_users
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser


@pytest.fixture(autouse=True)
def _restore_invites() -> Iterator[None]:
    invited = set(get_invited_users())
    yield
    for email in set(get_invited_users()) - invited:
        remove_user_from_invited_users(email)


def _another_session_can_take_the_seat_lock() -> bool:
    with get_session_with_current_tenant() as session:
        return bool(
            session.scalar(
                text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                {"lock_id": seat_lock_id_for_tenant(get_current_tenant_id())},
            )
        )


@pytest.mark.usefixtures("enable_ee")
def test_seat_lock_ends_after_the_invites_are_stored(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    admin: User = make_test_user("invite-admin", is_admin=True)
    emails = [f"invitee-{uuid4().hex[:8]}@example.com" for _ in range(3)]
    free_during_write: list[bool] = []
    free_during_email: list[bool] = []
    stored_before_email: list[bool] = []
    sent: list[tuple[str, str]] = []

    def write(new_emails: list[str]) -> int:
        free_during_write.append(_another_session_can_take_the_seat_lock())
        return add_invited_users(new_emails)

    def send(email: str, sender: User) -> None:
        free_during_email.append(_another_session_can_take_the_seat_lock())
        stored_before_email.append(set(emails) <= set(get_invited_users()))
        sent.append((email, sender.email))

    with (
        patch.object(manage_users, "ENABLE_EMAIL_INVITES", True),
        patch.object(manage_users, "EMAIL_CONFIGURED", True),
        patch.object(manage_users, "add_invited_users", write),
        patch.object(manage_users, "send_user_email_invite", send),
    ):
        response = bulk_invite_users(emails, admin, db_session)

    assert free_during_write == [False]
    assert free_during_email == [True, True, True]
    assert stored_before_email == [True, True, True]
    assert sent == [(email, admin.email) for email in emails]
    assert response.email_invite_status == EmailInviteStatus.SENT


def test_a_lost_connection_does_not_stop_the_emails(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    admin = make_test_user("invite-admin", is_admin=True)
    email = f"invitee-{uuid4().hex[:8]}@example.com"
    sent: list[str] = []

    with get_session_with_current_tenant() as request_session:
        backend_pid = request_session.scalar(text("SELECT pg_backend_pid()"))

        def write_then_lose_connection(new_emails: list[str]) -> int:
            stored = add_invited_users(new_emails)
            db_session.execute(
                text("SELECT pg_terminate_backend(:pid)"), {"pid": backend_pid}
            )
            return stored

        with (
            patch.object(manage_users, "ENABLE_EMAIL_INVITES", True),
            patch.object(manage_users, "EMAIL_CONFIGURED", True),
            patch.object(manage_users, "add_invited_users", write_then_lose_connection),
            patch.object(
                manage_users,
                "send_user_email_invite",
                lambda address, _sender: sent.append(address),
            ),
        ):
            response = bulk_invite_users([email], admin, request_session)

    assert sent == [email]
    assert response.email_invite_status == EmailInviteStatus.SENT
