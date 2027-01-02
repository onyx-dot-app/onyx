from uuid import uuid4

from onyx.server.features.sandbox.harness_base import ONYX_VM_FILES_ROOT
from onyx.server.features.sandbox.models import SESSION_WORKSPACE_ROOT
from onyx.tools.tool_implementations.sandbox.models import (
    PublishedFileView,
    published_path,
)


def _view(path: str) -> PublishedFileView:
    return PublishedFileView(
        file_id=str(uuid4()), name="a.csv", path=path, size=1, mime_type="text/csv"
    )


def test_display_path_is_relative_to_the_working_directory() -> None:
    inside = f"{SESSION_WORKSPACE_ROOT}/{uuid4()}/drafts/a.csv"
    outside = f"{ONYX_VM_FILES_ROOT}/a.csv"

    assert _view(inside).display_path == "drafts/a.csv"
    assert _view(outside).display_path == outside


def test_published_path_is_in_the_working_directory_of_the_chat() -> None:
    chat_id = uuid4()
    workspace = f"{SESSION_WORKSPACE_ROOT}/{chat_id}"

    assert published_path(chat_id, "drafts/./a.csv") == f"{workspace}/drafts/a.csv"
    assert published_path(chat_id, f"{workspace}/a.csv") == f"{workspace}/a.csv"


def test_the_display_path_of_one_chat_gives_the_same_file_in_another() -> None:
    other_chat_id = uuid4()
    view = _view(f"{SESSION_WORKSPACE_ROOT}/{uuid4()}/drafts/a.csv")

    assert (
        published_path(other_chat_id, view.display_path)
        == f"{SESSION_WORKSPACE_ROOT}/{other_chat_id}/drafts/a.csv"
    )
