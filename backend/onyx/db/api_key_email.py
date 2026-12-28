from typing import Any

from sqlalchemy import ColumnElement, and_, func

from onyx.configs.constants import (
    DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN,
    DANSWER_API_KEY_PREFIX,
)


def is_api_key_email_address(email: str) -> bool:
    """The address an API key's user gets (`get_api_key_fake_email`): the
    `API_KEY__` name before the last @, and the dummy domain after it. The
    domain alone also matches a person's address such as
    user@notonyxapikey.ai."""
    name, _, domain = email.lower().rpartition("@")
    return name.startswith(DANSWER_API_KEY_PREFIX.lower()) and domain.endswith(
        DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN
    )


def api_key_email_clause(email_col: ColumnElement[Any]) -> ColumnElement[bool]:
    """`is_api_key_email_address` as SQL, so a query and the code classify an
    address the same way."""
    return and_(
        func.lower(email_col).startswith(
            DANSWER_API_KEY_PREFIX.lower(), autoescape=True
        ),
        func.lower(email_col).endswith(DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN),
    )
