"""Unit tests for audit-event emission from admin-config / access-control seams.

The API-key endpoints are the thinnest admin endpoints (each just calls one DB
function then emits), so they're used here as representatives of the uniform
emit-on-success wiring shared by the LLM-provider, connector, cc-pair,
credential, and user endpoints. Emission itself is covered in
tests/unit/onyx/utils/test_audit.py.
"""

import logging
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from onyx.db.enums import HostedPageRole
from onyx.server.api_key.api import (
    create_api_key,
    delete_api_key,
    regenerate_existing_api_key,
    update_existing_api_key,
)
from onyx.server.manage.llm.api import delete_llm_provider
from onyx.server.query_and_chat.chat_backend import (
    delete_hosted_page_as_admin,
    hand_over_hosted_page_as_admin,
    remove_hosted_page_group_share_as_admin,
    remove_hosted_page_user_share_as_admin,
)
from onyx.server.query_and_chat.models import (
    AdminHostedPage,
    HostedPageGroupShare,
    HostedPageHandOver,
    HostedPageShares,
    HostedPageUserShare,
)
from tests.utils.audit import audit_events

# Audit emission needs EE and the Enterprise tier.
pytestmark = pytest.mark.usefixtures("enterprise_audit")


@patch("onyx.server.api_key.api.insert_api_key")
def test_create_api_key_emits_event(
    mock_insert: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_insert.return_value = MagicMock(api_key_id=7)
    user = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        create_api_key(MagicMock(), user=user, db_session=MagicMock())

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "api_key.create"
    assert events[0]["outcome"] == "success"
    assert events[0]["resource_type"] == "api_key"
    assert events[0]["resource_id"] == "7"
    assert events[0]["actor"]["email"] == "admin@example.com"


@patch("onyx.server.api_key.api.regenerate_api_key")
def test_regenerate_api_key_emits_event(
    _mock_regen: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        regenerate_existing_api_key(api_key_id=42, user=user, db_session=MagicMock())

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "api_key.regenerate"
    assert events[0]["resource_id"] == "42"


@patch("onyx.server.api_key.api.update_api_key")
def test_update_api_key_emits_event(
    _mock_update: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Updating a key replaces every group the service account belongs to, and
    those groups are what grant it permissions — so the groups are in the payload."""
    user = MagicMock(id="admin-1", email="admin@example.com")
    args = MagicMock(name="ci-key", group_ids=[3, 9])

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        update_existing_api_key(
            api_key_id=42, api_key_args=args, user=user, db_session=MagicMock()
        )

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "api_key.update"
    assert events[0]["resource_id"] == "42"
    assert events[0]["extra"]["group_ids"] == [3, 9]


@patch("onyx.server.api_key.api.remove_api_key")
def test_delete_api_key_emits_event(
    _mock_remove: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        delete_api_key(api_key_id=99, user=user, db_session=MagicMock())

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "api_key.delete"
    assert events[0]["outcome"] == "success"
    assert events[0]["resource_id"] == "99"


@patch("onyx.server.manage.llm.api.invalidate_provider_listing_cache")
@patch("onyx.server.manage.llm.api.remove_llm_provider")
@patch(
    "onyx.server.manage.llm.api.fetch_existing_llm_provider_by_id", return_value=None
)
def test_delete_llm_provider_emits_event(
    _mock_fetch: MagicMock,
    _mock_remove: MagicMock,
    _mock_invalidate: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        # force=True skips the default-provider lookup so no DB is needed.
        delete_llm_provider(
            provider_id=5, force=True, user=user, db_session=MagicMock()
        )

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "llm_provider.delete"
    assert events[0]["ocsf_class"] == "api_activity"
    assert events[0]["resource_id"] == "5"


_PAGE_ID = UUID("5b1d2c3e-0000-4000-8000-000000000000")
_SHARED_USER_ID = UUID("7c2e3d4f-0000-4000-8000-000000000000")
_SHARED_GROUP_ID = 12


def _listed_page() -> AdminHostedPage:
    now = datetime.now(timezone.utc)
    return AdminHostedPage(
        artifact_id=_PAGE_ID,
        name="dashboard.html",
        title="Sales dashboard",
        version=2,
        owner_email="ana@example.com",
        updated_at=now,
        hosted_at=now,
        last_opened_at=None,
        published_at=now,
        integrations=[],
        shares=HostedPageShares(
            users=[
                HostedPageUserShare(
                    user_id=_SHARED_USER_ID,
                    email="ben@example.com",
                    role=HostedPageRole.VIEWER,
                )
            ],
            groups=[
                HostedPageGroupShare(
                    group_id=_SHARED_GROUP_ID, name="Sales", role=HostedPageRole.EDITOR
                )
            ],
        ),
    )


@patch("onyx.server.query_and_chat.chat_backend.delete_chat_artifacts_from_index")
@patch("onyx.server.query_and_chat.chat_backend.delete_chat_artifact")
@patch("onyx.server.query_and_chat.chat_backend.get_listed_hosted_page")
@patch("onyx.server.query_and_chat.chat_backend.get_session_with_current_tenant")
def test_an_admin_delete_of_a_hosted_page_emits_event(
    _mock_session: MagicMock,
    mock_page: MagicMock,
    mock_delete: MagicMock,
    _mock_index: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_page.return_value = _listed_page()
    mock_delete.return_value = 2
    user = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        delete_hosted_page_as_admin(_PAGE_ID, user=user)

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "hosted_page.delete"
    assert events[0]["outcome"] == "success"
    assert events[0]["resource_id"] == str(_PAGE_ID)
    # The page is gone after the delete, so the event says whose it was.
    assert events[0]["extra"] == {
        "name": "dashboard.html",
        "owner_email": "ana@example.com",
    }


@patch("onyx.server.query_and_chat.chat_backend.remove_page_group_share__no_commit")
@patch("onyx.server.query_and_chat.chat_backend.remove_page_user_share__no_commit")
@patch("onyx.server.query_and_chat.chat_backend.get_listed_hosted_page")
def test_an_admin_removal_of_a_hosted_page_share_emits_event(
    mock_page: MagicMock,
    _mock_remove_user: MagicMock,
    _mock_remove_group: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_page.return_value = _listed_page()
    user = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        remove_hosted_page_user_share_as_admin(
            _PAGE_ID, _SHARED_USER_ID, user=user, db_session=MagicMock()
        )
        remove_hosted_page_group_share_as_admin(
            _PAGE_ID, _SHARED_GROUP_ID, user=user, db_session=MagicMock()
        )

    events = audit_events(caplog)
    assert [event["action"] for event in events] == ["hosted_page.share_remove"] * 2
    assert all(event["resource_id"] == str(_PAGE_ID) for event in events)
    assert all(event["actor"]["email"] == "admin@example.com" for event in events)
    page = {"name": "dashboard.html", "owner_email": "ana@example.com"}
    assert events[0]["extra"] == {**page, "user_email": "ben@example.com"}
    assert events[1]["extra"] == {**page, "group_name": "Sales"}


@patch("onyx.server.query_and_chat.chat_backend.send_chat_artifact_index_tasks")
@patch("onyx.server.query_and_chat.chat_backend.delete_chat_artifacts_from_index")
@patch("onyx.server.query_and_chat.chat_backend.hand_over_hosted_page__no_commit")
@patch("onyx.server.query_and_chat.chat_backend.has_global_permission")
@patch("onyx.server.query_and_chat.chat_backend.fetch_user_email")
@patch("onyx.server.query_and_chat.chat_backend.fetch_user_by_id")
@patch("onyx.server.query_and_chat.chat_backend.get_listed_hosted_page")
def test_an_admin_hand_over_of_a_hosted_page_emits_event(
    mock_page: MagicMock,
    mock_user: MagicMock,
    mock_email: MagicMock,
    _mock_permission: MagicMock,
    mock_hand_over: MagicMock,
    _mock_delete: MagicMock,
    _mock_send: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Another hand-over came between the read of the list and the lock: the
    # event names the owner that this hand-over took the page from.
    mock_page.return_value = _listed_page()
    mock_user.return_value = MagicMock(is_active=True, email="ben@example.com")
    old_owner_id = uuid4()
    mock_hand_over.return_value = old_owner_id
    mock_email.side_effect = lambda _db_session, user_id: {
        old_owner_id: "cho@example.com"
    }[user_id]
    user = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        hand_over_hosted_page_as_admin(
            _PAGE_ID,
            HostedPageHandOver(user_id=_SHARED_USER_ID),
            user=user,
            db_session=MagicMock(),
        )

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "hosted_page.hand_over"
    assert events[0]["outcome"] == "success"
    assert events[0]["resource_id"] == str(_PAGE_ID)
    assert events[0]["actor"]["email"] == "admin@example.com"
    assert events[0]["extra"] == {
        "name": "dashboard.html",
        "owner_email": "cho@example.com",
        "new_owner_email": "ben@example.com",
    }
