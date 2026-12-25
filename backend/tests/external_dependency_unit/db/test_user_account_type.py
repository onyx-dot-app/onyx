"""
Tests that account_type is correctly set when creating users through
the internal DB functions: add_slack_user_if_not_exists and
batch_add_ext_perm_user_if_not_exists.

These functions are called by background workers (Slack bot, permission sync)
and are not exposed via API endpoints, so they must be tested directly.
"""

from sqlalchemy.orm import Session

from onyx.db.enums import AccountType
from onyx.db.models import User
from onyx.db.users import (
    add_slack_user_if_not_exists,
    batch_add_ext_perm_user_if_not_exists,
)


def test_slack_user_creation_sets_account_type_bot(db_session: Session) -> None:
    """add_slack_user_if_not_exists sets account_type=BOT."""
    user = add_slack_user_if_not_exists(db_session, "slack_acct_type@test.com")

    assert user.account_type == AccountType.BOT


def test_ext_perm_user_creation_sets_account_type(db_session: Session) -> None:
    """batch_add_ext_perm_user_if_not_exists sets account_type=EXT_PERM_USER."""
    email = "extperm_acct_type@test.com"
    user_ids = batch_add_ext_perm_user_if_not_exists(db_session, [email])

    assert list(user_ids) == [email]
    user = db_session.get(User, user_ids[email])
    assert user is not None
    assert user.account_type == AccountType.EXT_PERM_USER


def test_ext_perm_to_slack_upgrade_updates_account_type(
    db_session: Session,
) -> None:
    """When an EXT_PERM_USER is upgraded via the slack path, account_type flips to BOT."""
    email = "ext_to_slack_acct_type@test.com"

    # Create as ext_perm user first
    batch_add_ext_perm_user_if_not_exists(db_session, [email])

    user = add_slack_user_if_not_exists(db_session, email)

    assert user.account_type == AccountType.BOT
