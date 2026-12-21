from uuid import UUID

import httpx
from pydantic import TypeAdapter

from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.utils import SortOrder
from onyx.server.documents.models import PaginatedReturn
from onyx.server.features.library.models import (
    CreateFolderRequest,
    ItemsRequest,
    LibraryChild,
    LibraryFileFeedView,
    LibraryFileView,
    LibraryFolderView,
    LibrarySort,
    LibraryVersionView,
    MoveRequest,
    PatchItemRequest,
    RestoreRequest,
    SaveToLibraryRequest,
    UploadOutcome,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser

LIBRARY_URL = f"{API_SERVER_URL}/library"
_UPLOAD_OUTCOME: TypeAdapter[UploadOutcome] = TypeAdapter(UploadOutcome)


class LibraryManager:
    @staticmethod
    def get_feed_response(
        file_id: UUID,
        user_performing_action: DATestUser,
        *,
        after: int | None = None,
        limit: int | None = None,
    ) -> httpx.Response:
        params: dict[str, int] = {}
        if after is not None:
            params["after"] = after
        if limit is not None:
            params["limit"] = limit
        return client.get(
            f"{LIBRARY_URL}/files/{file_id}/feed",
            params=params,
            headers=user_performing_action.headers,
        )

    @staticmethod
    def get_feed(
        file_id: UUID,
        user_performing_action: DATestUser,
        *,
        after: int | None = None,
    ) -> LibraryFileFeedView:
        response = LibraryManager.get_feed_response(
            file_id, user_performing_action, after=after
        )
        response.raise_for_status()
        return LibraryFileFeedView.model_validate(response.json())

    @staticmethod
    def get_drives_response(user_performing_action: DATestUser) -> httpx.Response:
        return client.get(
            f"{LIBRARY_URL}/drives", headers=user_performing_action.headers
        )

    @staticmethod
    def get_drives(user_performing_action: DATestUser) -> list[LibraryFolderView]:
        response = LibraryManager.get_drives_response(user_performing_action)
        response.raise_for_status()
        return [LibraryFolderView.model_validate(item) for item in response.json()]

    @staticmethod
    def create_drives(user_performing_action: DATestUser) -> list[LibraryFolderView]:
        response = client.post(
            f"{LIBRARY_URL}/drives", headers=user_performing_action.headers
        )
        response.raise_for_status()
        return [LibraryFolderView.model_validate(item) for item in response.json()]

    @staticmethod
    def get_folder_response(
        folder_id: UUID, user_performing_action: DATestUser
    ) -> httpx.Response:
        return client.get(
            f"{LIBRARY_URL}/folders/{folder_id}",
            headers=user_performing_action.headers,
        )

    @staticmethod
    def get_folder(
        folder_id: UUID, user_performing_action: DATestUser
    ) -> LibraryFolderView:
        response = LibraryManager.get_folder_response(folder_id, user_performing_action)
        response.raise_for_status()
        return LibraryFolderView.model_validate(response.json())

    @staticmethod
    def get_children(
        folder_id: UUID,
        user_performing_action: DATestUser,
        *,
        page: int = 0,
        page_size: int = 50,
        sort: LibrarySort = LibrarySort.NAME,
        order: SortOrder = SortOrder.ASC,
        kind: ItemKind | None = None,
    ) -> PaginatedReturn[LibraryChild]:
        params: dict[str, str | int] = {
            "page": page,
            "page_size": page_size,
            "sort": sort.value,
            "order": order.value,
        }
        if kind is not None:
            params["kind"] = kind.value
        response = client.get(
            f"{LIBRARY_URL}/folders/{folder_id}/children",
            params=params,
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return PaginatedReturn[LibraryChild].model_validate(response.json())

    @staticmethod
    def get_file_response(
        file_id: UUID, user_performing_action: DATestUser
    ) -> httpx.Response:
        return client.get(
            f"{LIBRARY_URL}/files/{file_id}",
            headers=user_performing_action.headers,
        )

    @staticmethod
    def record_view(file_id: UUID, user_performing_action: DATestUser) -> None:
        response = client.post(
            f"{LIBRARY_URL}/files/{file_id}/view",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def get_file(file_id: UUID, user_performing_action: DATestUser) -> LibraryFileView:
        response = LibraryManager.get_file_response(file_id, user_performing_action)
        response.raise_for_status()
        return LibraryFileView.model_validate(response.json())

    @staticmethod
    def get_versions_response(
        file_id: UUID, user_performing_action: DATestUser
    ) -> httpx.Response:
        return client.get(
            f"{LIBRARY_URL}/files/{file_id}/versions",
            headers=user_performing_action.headers,
        )

    @staticmethod
    def get_versions(
        file_id: UUID, user_performing_action: DATestUser
    ) -> list[LibraryVersionView]:
        response = LibraryManager.get_versions_response(file_id, user_performing_action)
        response.raise_for_status()
        return [LibraryVersionView.model_validate(item) for item in response.json()]

    @staticmethod
    def _get_page(
        path: str,
        user_performing_action: DATestUser,
        *,
        page: int,
        page_size: int,
        q: str | None = None,
    ) -> PaginatedReturn[LibraryChild]:
        params: dict[str, str | int] = {"page": page, "page_size": page_size}
        if q is not None:
            params["q"] = q
        response = client.get(
            f"{LIBRARY_URL}/{path}",
            params=params,
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return PaginatedReturn[LibraryChild].model_validate(response.json())

    @staticmethod
    def get_recent(
        user_performing_action: DATestUser, *, page: int = 0, page_size: int = 50
    ) -> PaginatedReturn[LibraryChild]:
        return LibraryManager._get_page(
            "recent", user_performing_action, page=page, page_size=page_size
        )

    @staticmethod
    def get_suggested(user_performing_action: DATestUser) -> list[LibraryChild]:
        response = client.get(
            f"{LIBRARY_URL}/suggested", headers=user_performing_action.headers
        )
        response.raise_for_status()
        return [LibraryChild.model_validate(item) for item in response.json()]

    @staticmethod
    def search(
        q: str,
        user_performing_action: DATestUser,
        *,
        page: int = 0,
        page_size: int = 50,
    ) -> PaginatedReturn[LibraryChild]:
        return LibraryManager._get_page(
            "search", user_performing_action, page=page, page_size=page_size, q=q
        )

    @staticmethod
    def create_folder_response(
        parent_id: UUID, name: str, user_performing_action: DATestUser
    ) -> httpx.Response:
        return client.post(
            f"{LIBRARY_URL}/folders",
            json=CreateFolderRequest(parent_id=parent_id, name=name).model_dump(
                mode="json"
            ),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def create_folder(
        parent_id: UUID, name: str, user_performing_action: DATestUser
    ) -> LibraryFolderView:
        response = LibraryManager.create_folder_response(
            parent_id, name, user_performing_action
        )
        response.raise_for_status()
        return LibraryFolderView.model_validate(response.json())

    @staticmethod
    def patch_item_response(
        item: LibraryItemRef,
        patch: PatchItemRequest,
        user_performing_action: DATestUser,
    ) -> httpx.Response:
        kind = "folders" if item.kind == ItemKind.FOLDER else "files"
        return client.patch(
            f"{LIBRARY_URL}/{kind}/{item.id}",
            json=patch.model_dump(mode="json", exclude_none=True),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def patch_folder(
        folder_id: UUID, patch: PatchItemRequest, user_performing_action: DATestUser
    ) -> LibraryFolderView:
        response = LibraryManager.patch_item_response(
            LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id),
            patch,
            user_performing_action,
        )
        response.raise_for_status()
        return LibraryFolderView.model_validate(response.json())

    @staticmethod
    def patch_file(
        file_id: UUID, patch: PatchItemRequest, user_performing_action: DATestUser
    ) -> LibraryFileView:
        response = LibraryManager.patch_item_response(
            LibraryItemRef(kind=ItemKind.FILE, id=file_id),
            patch,
            user_performing_action,
        )
        response.raise_for_status()
        return LibraryFileView.model_validate(response.json())

    @staticmethod
    def move_response(
        items: list[LibraryItemRef],
        target_folder_id: UUID,
        user_performing_action: DATestUser,
    ) -> httpx.Response:
        return client.post(
            f"{LIBRARY_URL}/move",
            json=MoveRequest(items=items, target_folder_id=target_folder_id).model_dump(
                mode="json"
            ),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def move(
        items: list[LibraryItemRef],
        target_folder_id: UUID,
        user_performing_action: DATestUser,
    ) -> list[LibraryChild]:
        response = LibraryManager.move_response(
            items, target_folder_id, user_performing_action
        )
        response.raise_for_status()
        return [LibraryChild.model_validate(item) for item in response.json()]

    @staticmethod
    def upload_file_response(
        folder_id: UUID,
        name: str,
        content: bytes,
        user_performing_action: DATestUser,
        *,
        on_conflict: OnConflict = OnConflict.ASK,
    ) -> httpx.Response:
        # httpx sets the multipart Content-Type.
        headers = {
            key: value
            for key, value in user_performing_action.headers.items()
            if key.lower() != "content-type"
        }
        return client.post(
            f"{LIBRARY_URL}/files",
            data={"folder_id": str(folder_id), "on_conflict": on_conflict.value},
            files={"file": (name, content, "application/octet-stream")},
            headers=headers,
        )

    @staticmethod
    def upload_file(
        folder_id: UUID,
        name: str,
        content: bytes,
        user_performing_action: DATestUser,
        *,
        on_conflict: OnConflict = OnConflict.ASK,
    ) -> UploadOutcome:
        response = LibraryManager.upload_file_response(
            folder_id, name, content, user_performing_action, on_conflict=on_conflict
        )
        response.raise_for_status()
        return _UPLOAD_OUTCOME.validate_python(response.json())

    @staticmethod
    def upload_version_response(
        file_id: UUID,
        content: bytes,
        expected_version: int,
        user_performing_action: DATestUser,
        *,
        name: str = "upload.md",
    ) -> httpx.Response:
        # httpx sets the multipart Content-Type.
        headers = {
            key: value
            for key, value in user_performing_action.headers.items()
            if key.lower() != "content-type"
        }
        return client.post(
            f"{LIBRARY_URL}/files/{file_id}/versions",
            data={"expected_version": str(expected_version)},
            files={"file": (name, content, "application/octet-stream")},
            headers=headers,
        )

    @staticmethod
    def upload_version(
        file_id: UUID,
        content: bytes,
        expected_version: int,
        user_performing_action: DATestUser,
        *,
        name: str = "upload.md",
    ) -> UploadOutcome:
        response = LibraryManager.upload_version_response(
            file_id, content, expected_version, user_performing_action, name=name
        )
        response.raise_for_status()
        return _UPLOAD_OUTCOME.validate_python(response.json())

    @staticmethod
    def restore_version_response(
        file_id: UUID,
        version: int,
        expected_version: int,
        user_performing_action: DATestUser,
    ) -> httpx.Response:
        return client.post(
            f"{LIBRARY_URL}/files/{file_id}/versions/{version}/restore",
            json=RestoreRequest(expected_version=expected_version).model_dump(),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def restore_version(
        file_id: UUID,
        version: int,
        expected_version: int,
        user_performing_action: DATestUser,
    ) -> LibraryFileView:
        response = LibraryManager.restore_version_response(
            file_id, version, expected_version, user_performing_action
        )
        response.raise_for_status()
        return LibraryFileView.model_validate(response.json())

    @staticmethod
    def save_to_library_response(
        file_id: UUID,
        user_performing_action: DATestUser,
        folder_id: UUID | None = None,
    ) -> httpx.Response:
        return client.post(
            f"{LIBRARY_URL}/files/{file_id}/save",
            json=SaveToLibraryRequest(folder_id=folder_id).model_dump(mode="json"),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def save_to_library(
        file_id: UUID,
        user_performing_action: DATestUser,
        folder_id: UUID | None = None,
    ) -> LibraryFileView:
        response = LibraryManager.save_to_library_response(
            file_id, user_performing_action, folder_id
        )
        response.raise_for_status()
        return LibraryFileView.model_validate(response.json())

    @staticmethod
    def delete_response(
        items: list[LibraryItemRef], user_performing_action: DATestUser
    ) -> httpx.Response:
        return client.post(
            f"{LIBRARY_URL}/delete",
            json=ItemsRequest(items=items).model_dump(mode="json"),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def delete(items: list[LibraryItemRef], user_performing_action: DATestUser) -> None:
        LibraryManager.delete_response(items, user_performing_action).raise_for_status()
