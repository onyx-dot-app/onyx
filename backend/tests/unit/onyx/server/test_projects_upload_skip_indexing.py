"""The skip_indexing upload flag stores files as SKIPPED and sends no
PROCESS_SINGLE_USER_FILE task, so nothing indexes or captions them."""

from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import UploadFile

from onyx.db import projects
from onyx.db.enums import UserFileStatus
from onyx.db.models import User
from onyx.server.features.projects import upload
from onyx.server.features.projects.projects_file_utils import CategorizedFiles


@pytest.mark.parametrize(
    ("skip_indexing", "expected_statuses", "expected_tasks"),
    [
        # Without the flag, only the file that the upload checks skip is skipped.
        (False, [UserFileStatus.PROCESSING, UserFileStatus.SKIPPED], 1),
        (True, [UserFileStatus.SKIPPED, UserFileStatus.SKIPPED], 0),
    ],
)
def test_skip_indexing_stores_skipped_files_without_processing(
    skip_indexing: bool,
    expected_statuses: list[UserFileStatus],
    expected_tasks: int,
) -> None:
    categorized = CategorizedFiles()
    categorized.accept(UploadFile(file=BytesIO(b"a"), filename="a.png"), 10)
    categorized.accept(
        UploadFile(file=BytesIO(b"b"), filename="b.xlsx"), 10, skip_indexing=True
    )
    with (
        patch.object(projects, "categorize_uploaded_files", return_value=categorized),
        patch.object(
            projects, "upload_files", return_value=MagicMock(file_paths=["fa", "fb"])
        ),
        patch.object(upload, "get_current_tenant_id", return_value="test_tenant"),
        patch.object(upload, "client_app", new_callable=MagicMock) as client_app,
    ):
        result = upload.upload_files_to_user_files_with_indexing(
            files=categorized.acceptable,
            project_id=None,
            user=User(id=uuid4()),
            temp_id_map=None,
            db_session=MagicMock(),
            skip_indexing=skip_indexing,
        )

    assert [user_file.status for user_file in result.user_files] == expected_statuses
    assert client_app.send_task.call_count == expected_tasks
