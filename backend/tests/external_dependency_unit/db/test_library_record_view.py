"""record_view keeps one library_view row per user and file, with the latest
open time."""

from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.library_files import record_view
from onyx.db.models import ChatArtifact, LibraryView
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


def test_record_view_twice_keeps_one_row_with_the_later_time(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("library_record_view")
    artifact_id = uuid4()
    db_session.add(ChatArtifact(id=artifact_id))
    db_session.commit()
    view_times = select(LibraryView.last_opened_at).where(
        LibraryView.user_id == user.id, LibraryView.file_id == artifact_id
    )
    try:
        # This transaction starts first and writes last.
        db_session.execute(select(1))
        with Session(SqlEngine.get_engine()) as later:
            record_view(later, user.id, artifact_id)
            later.commit()
            first = later.scalars(view_times).one()

        record_view(db_session, user.id, artifact_id)
        db_session.commit()
        rows = db_session.scalars(view_times).all()

        assert len(rows) == 1
        assert rows[0] > first
    finally:
        db_session.rollback()
        # The row has no user, so the user teardown does not delete it.
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == artifact_id))
        db_session.commit()
