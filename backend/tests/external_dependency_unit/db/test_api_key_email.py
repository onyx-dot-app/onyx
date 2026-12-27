import pytest
from sqlalchemy import literal, select
from sqlalchemy.orm import Session

from onyx.configs.constants import SLACK_SERVICE_ACCOUNT_EMAIL
from onyx.db.api_key import get_api_key_fake_email
from onyx.db.api_key_email import api_key_email_clause, is_api_key_email_address


@pytest.mark.parametrize(
    ("email", "is_api_key"),
    [
        (get_api_key_fake_email("nightly-sync", "2f3c8a10"), True),
        (get_api_key_fake_email("nightly-sync", "2f3c8a10").lower(), True),
        (get_api_key_fake_email("sync@corp", "2f3c8a10"), True),
        (SLACK_SERVICE_ACCOUNT_EMAIL, True),
        ("user@notonyxapikey.ai", False),
        ("api_key__x@corp.com", False),
        # The prefix's underscores are literal, not LIKE wildcards.
        ("apixkeyxxname@onyxapikey.ai", False),
    ],
)
def test_code_and_sql_classify_an_address_alike(
    db_session: Session, email: str, is_api_key: bool
) -> None:
    assert is_api_key_email_address(email) is is_api_key
    in_sql = db_session.scalar(select(api_key_email_clause(literal(email))))
    assert in_sql is is_api_key
