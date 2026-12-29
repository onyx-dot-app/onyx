"""A change of an agent sends the check that syncs its files, and does not wait for beat."""

from collections.abc import Callable, Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.constants import OnyxCeleryTask
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import UserFileStatus
from onyx.db.models import Persona__UserFile, User, UserFile
from onyx.server.features.persona import api as persona_api
from onyx.server.features.persona.models import PersonaUpsertRequest
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


@pytest.fixture
def send_task() -> Generator[MagicMock, None, None]:
    # The instance, because another test can leave its own attribute on it.
    # patch.object removes the attribute that it adds.
    with patch.object(client_app, "send_task") as sender:
        yield sender


@pytest.fixture
def owner(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[User, None, None]:
    """An admin. Teardown unlinks the files, so that the agents can be deleted."""
    user = make_test_user("agent-sync-owner", is_admin=True)
    yield user
    db_session.rollback()
    db_session.execute(
        delete(Persona__UserFile).where(
            Persona__UserFile.user_file_id.in_(
                select(UserFile.id).where(UserFile.user_id == user.id)
            )
        )
    )
    db_session.execute(delete(UserFile).where(UserFile.user_id == user.id))
    db_session.commit()


def _make_file(db_session: Session, owner: User) -> UserFile:
    user_file = UserFile(
        id=uuid4(),
        user_id=owner.id,
        file_id=f"agent_sync_{uuid4().hex[:8]}",
        name="file.txt",
        file_type="text/plain",
        status=UserFileStatus.COMPLETED,
    )
    db_session.add(user_file)
    db_session.commit()
    return user_file


def _request(user_file_ids: list[str]) -> PersonaUpsertRequest:
    return PersonaUpsertRequest(
        name=f"agent-sync-{uuid4().hex[:8]}",
        description="",
        document_set_ids=[],
        tool_ids=[],
        user_file_ids=user_file_ids,
        system_prompt="",
        task_prompt="",
        datetime_aware=True,
    )


def test_each_agent_route_sends_one_check_for_its_files(
    db_session: Session,
    make_test_user: MakeTestUser,
    owner: User,
    send_task: MagicMock,
) -> None:
    reader = make_test_user("agent-sync-reader")
    user_file = _make_file(db_session, owner)

    user_file_id = user_file.id
    flags_at_send: list[bool | None] = []

    def _read_flag_as_the_worker(*_: object, **__: object) -> None:
        with get_session_with_current_tenant() as other_session:
            flags_at_send.append(
                other_session.scalar(
                    select(UserFile.needs_persona_sync).where(
                        UserFile.id == user_file_id
                    )
                )
            )

    send_task.side_effect = _read_flag_as_the_worker

    def _assert_one_check(action: Callable[[], object]) -> None:
        user_file.needs_persona_sync = False
        db_session.commit()
        send_task.reset_mock()
        flags_at_send.clear()
        action()
        send_task.assert_called_once()
        assert send_task.call_args.args == (
            OnyxCeleryTask.CHECK_FOR_USER_FILE_PROJECT_SYNC,
        )
        assert send_task.call_args.kwargs["kwargs"] == {
            "tenant_id": get_current_tenant_id()
        }
        assert flags_at_send == [True]
        db_session.refresh(user_file)

    persona_id = persona_api.create_persona(
        _request([str(user_file.id)]), user=owner, db_session=db_session
    ).id

    _assert_one_check(
        lambda: persona_api.patch_user_persona_public_status(
            persona_id,
            persona_api.IsPublicRequest(is_public=False),
            user=owner,
            db_session=db_session,
        )
    )
    _assert_one_check(
        lambda: persona_api.share_persona(
            persona_id,
            persona_api.PersonaShareRequest(user_ids=[reader.id]),
            user=owner,
            db_session=db_session,
        )
    )
    _assert_one_check(
        lambda: persona_api.leave_persona_shares(
            persona_id, user=reader, db_session=db_session
        )
    )
    _assert_one_check(
        lambda: persona_api.delete_persona(
            persona_id, user=owner, db_session=db_session
        )
    )
    _assert_one_check(
        lambda: persona_api.undelete_persona(
            persona_id, user=owner, db_session=db_session
        )
    )
    # The agent no longer has the file, but the index still links them.
    _assert_one_check(
        lambda: persona_api.update_persona(
            persona_id, _request([]), user=owner, db_session=db_session
        )
    )
    _assert_one_check(
        lambda: persona_api.update_persona(
            persona_id,
            _request([str(user_file.id)]),
            user=owner,
            db_session=db_session,
        )
    )
    _assert_one_check(
        lambda: persona_api.transfer_persona_ownership_endpoint(
            persona_id,
            persona_api.TransferPersonaOwnershipRequest(new_owner_user_id=reader.id),
            user=owner,
            db_session=db_session,
        )
    )


def test_create_sends_the_check_and_survives_a_broker_error(
    db_session: Session, owner: User, send_task: MagicMock
) -> None:
    user_file = _make_file(db_session, owner)
    send_task.side_effect = ConnectionError("broker down")

    snapshot = persona_api.create_persona(
        _request([str(user_file.id)]), user=owner, db_session=db_session
    )

    send_task.assert_called_once()
    db_session.refresh(user_file)
    assert user_file.needs_persona_sync
    assert [str(file_id) for file_id in snapshot.user_file_ids] == [str(user_file.id)]
