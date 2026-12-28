import re
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from aiosmtpd.handlers import Mailbox

from onyx.db.engine.sql_engine import get_catalog_session
from onyx.db.models import UserTenantMapping
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.pat import PATManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.tests.mobile_auth._helpers import mobile_login


@pytest.mark.usefixtures("reset_multitenant")
@pytest.mark.parametrize(
    "scenario", ["signed-out", "other-workspace", "retired-membership"]
)
def test_password_recovery(smtp_inbox: Mailbox, scenario: str) -> None:
    user = UserManager.create(email=f"reset_{uuid4().hex}@example.com")
    pat = PATManager.create("recovery", None, user).token
    assert pat is not None
    client.cookies.clear()
    assert PATManager.authenticate(pat).json()["email"] == user.email
    other = (
        UserManager.create(email=f"other_{uuid4().hex}@example.com")
        if scenario != "signed-out"
        else None
    )
    headers = other.headers if other else {}
    response = client.post(
        f"{API_SERVER_URL}/auth/forgot-password",
        json={"email": user.email},
        headers=headers,
    )
    assert response.status_code == 202
    [message] = [
        mail
        for mail in smtp_inbox.mailbox
        if mail["To"] == user.email and "Reset" in mail["Subject"]
    ]
    body = (
        BytesParser(policy=policy.default)
        .parsebytes(message.as_bytes())
        .get_body(("plain",))
    )
    assert body is not None
    [link] = re.findall(r"https?://\S+/auth/reset-password\?\S+", body.get_content())
    query = parse_qs(urlsplit(link).query)
    assert set(query) == {"token"}
    token = query["token"][0]
    password = f"New!9a{uuid4().hex}"
    url = f"{API_SERVER_URL}/auth/reset-password"
    payload = {"token": token, "password": password}
    assert client.post(url, json={**payload, "token": token + "x"}).status_code == 400
    if scenario == "retired-membership":
        assert other is not None
        with get_catalog_session() as db:
            mapping = db.query(UserTenantMapping).filter_by(email=user.email).one()
            destination = db.query(UserTenantMapping).filter_by(email=other.email).one()
            mapping.active = False
            db.flush()
            db.add(
                UserTenantMapping(
                    email=user.email, tenant_id=destination.tenant_id, active=True
                )
            )
            db.commit()
        assert client.post(url, json=payload).status_code == 400
        assert PATManager.authenticate(pat).status_code == 200
        with get_catalog_session() as db:
            assert (
                not db.query(UserTenantMapping)
                .filter_by(email=user.email, tenant_id=mapping.tenant_id)
                .one()
                .active
            )
        return
    assert client.post(url, json=payload, headers=headers).status_code == 200
    if other:
        me = client.get(f"{API_SERVER_URL}/me", headers=other.headers)
        assert me.json()["email"] == other.email
        assert mobile_login(other.email, other.password).status_code == 200
    assert client.post(url, json=payload).status_code == 400
    assert PATManager.authenticate(pat).status_code in (401, 403)
    assert client.get(f"{API_SERVER_URL}/me", headers=user.headers).status_code in (
        401,
        403,
    )
    assert mobile_login(user.email, user.password).status_code == 400
    assert mobile_login(user.email, password).status_code == 200
