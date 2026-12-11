"""A My Drive file's owner becomes the document's primary owner. A shared
drive file has no owner, so its document has none."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.connectors.google_drive.doc_conversion import convert_drive_item_to_document
from onyx.connectors.google_drive.file_retrieval import (
    DriveFileFieldType,
    get_fields_for_file_type,
)
from onyx.connectors.google_drive.models import GDriveMimeType
from onyx.connectors.google_drive.source_operations import (
    GoogleDriveSourceOperations,
)
from onyx.connectors.models import BasicExpertInfo, Document

_USER = "user@example.com"


def _convert(file: dict[str, Any]) -> Document:
    ops = MagicMock(spec=GoogleDriveSourceOperations)
    ops.fetch_google_doc.return_value = {
        "tabs": [
            {
                "tabProperties": {"tabId": "t.0"},
                "documentTab": {
                    "body": {
                        "content": [
                            {
                                "paragraph": {
                                    "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                    "elements": [{"textRun": {"content": "Text\n"}}],
                                }
                            }
                        ]
                    }
                },
            }
        ]
    }
    result = convert_drive_item_to_document(
        ops,
        allow_images=False,
        size_threshold=10_000,
        permission_sync_context=None,
        retriever_emails=[_USER],
        # Skip the folder lookup, which fills a module-level cache.
        folder_path=[],
        file={
            "id": "doc",
            "name": "A doc",
            "mimeType": GDriveMimeType.DOC.value,
            "webViewLink": "https://docs.google.com/document/d/doc/edit",
            "modifiedTime": "2026-10-01T00:00:00+00:00",
            **file,
        },
    )
    assert isinstance(result, Document)
    return result


@pytest.mark.parametrize("field_type", list(DriveFileFieldType))
def test_listing_requests_the_owner_display_name(
    field_type: DriveFileFieldType,
) -> None:
    assert "owners(emailAddress, displayName)" in get_fields_for_file_type(field_type)


def test_my_drive_owner_is_the_primary_owner() -> None:
    document = _convert(
        {"owners": [{"emailAddress": "ann@example.com", "displayName": "Ann Lee"}]}
    )

    assert document.primary_owners == [
        BasicExpertInfo(display_name="Ann Lee", email="ann@example.com")
    ]
    assert document.metadata == {"owner_names": "Ann Lee"}


def test_shared_drive_file_has_no_owner() -> None:
    document = _convert({"driveId": "shared-drive"})

    assert document.primary_owners is None
    assert "owner_names" not in document.metadata
