import pytest

from onyx.auth.email_utils import build_user_email_invite, send_email
from onyx.db.engine.sql_engine import SqlEngine
from onyx.server.features.email_layout.branding import load_branding


@pytest.mark.skip(
    reason="This sends real emails, so only run when you really want to test this!"
)
def test_send_user_email_invite() -> None:
    SqlEngine.init_engine(pool_size=20, max_overflow=5)

    FROM_EMAIL = "noreply@onyx.app"
    TO_EMAIL = "support@onyx.app"
    rendered = build_user_email_invite(load_branding(), TO_EMAIL, FROM_EMAIL)

    send_email(
        TO_EMAIL,
        rendered.subject,
        rendered.html,
        rendered.text,
        mail_from=FROM_EMAIL,
        inline_images=rendered.images,
    )
