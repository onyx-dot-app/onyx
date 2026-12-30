"""The content of a personal index template (N3), against the mock Notion
server: a template reads only the text that every reader of a page sees."""

import pytest

from onyx.connectors.models import Document
from onyx.connectors.notion.connector import NotionConnector
from onyx.db.enums import CCPairRole
from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    FakeTokenSource,
    MockNotion,
)

_PAGE = "20000000-0000-4000-8000-000000000001"
_DATABASE = "20000000-0000-4000-8000-0000000000d1"
_ROW = "20000000-0000-4000-8000-000000000002"
_BARE = "20000000-0000-4000-8000-000000000003"
_WORKSPACE = "bbbbbbbb-0000-4000-8000-000000000000"
_ADMIN_TOKEN = "secret_admin"


def _text(content: str) -> dict:
    return {"type": "text", "text": {"content": content}, "plain_text": content}


_CORPUS = {
    "workspace": {"id": _WORKSPACE, "name": "Acme"},
    "members": [{"id": "alice", "email": "alice@example.com"}],
    "databases": [{"id": _DATABASE, "title": "Tasks", "parent": _PAGE}],
    "pages": [
        {
            "id": _PAGE,
            "title": "Plan",
            "access": {"alice": "full"},
            "text": ["Shared plan text."],
            "blocks": [
                {
                    "type": "synced_block",
                    "synced_block": {"synced_from": None},
                    "children": [
                        {
                            "type": "paragraph",
                            "paragraph": {
                                "rich_text": [_text("Original synced text.")]
                            },
                        }
                    ],
                },
                {
                    "type": "synced_block",
                    "synced_block": {
                        "synced_from": {"type": "block_id", "block_id": "elsewhere"}
                    },
                    "children": [
                        {
                            "type": "paragraph",
                            "paragraph": {"rich_text": [_text("Copied synced text.")]},
                        }
                    ],
                },
                {
                    "type": "table_row",
                    "table_row": {
                        "cells": [
                            [_text("Cell text.")],
                            [{"type": "mention", "plain_text": "Secret page name"}],
                        ]
                    },
                },
            ],
        },
        {
            "id": _ROW,
            "title": "Row",
            "parent": _DATABASE,
            "properties": {
                "Status": {
                    "id": "status",
                    "type": "rich_text",
                    "rich_text": [_text("Row status text.")],
                }
            },
        },
        {
            "id": _BARE,
            "title": "Bare",
            "properties": {
                "Total": {
                    "id": "total",
                    "type": "rollup",
                    "rollup": {"type": "number", "number": 4242},
                },
                "Sum": {
                    "id": "sum",
                    "type": "formula",
                    "formula": {"type": "string", "string": "Formula value"},
                },
                "Note": {
                    "id": "note",
                    "type": "rich_text",
                    "rich_text": [
                        _text("Own note."),
                        {"type": "mention", "plain_text": "Mentioned in note"},
                    ],
                },
            },
        },
    ],
}


@pytest.fixture
def workspace(mock_notion: MockNotion) -> MockNotion:
    mock_notion.load(_CORPUS)
    mock_notion.connect(
        None, [_PAGE, _BARE], kind="internal", access_token=_ADMIN_TOKEN
    )
    return mock_notion


def _page_texts(role: CCPairRole) -> dict[str, str]:
    connector = NotionConnector(recursive_index_enabled=False)
    connector.load_credentials({"notion_integration_token": _ADMIN_TOKEN})
    connector.set_personal_index_role(role)
    return {
        item.id: "\n".join(section.text or "" for section in item.sections)
        for batch in connector.load_from_state()
        for item in batch
        if isinstance(item, Document)
    }


@pytest.mark.usefixtures("workspace")
def test_a_standard_pair_reads_the_reader_specific_text() -> None:
    texts = _page_texts(CCPairRole.STANDARD)

    assert "Row status text." in texts[_PAGE]
    assert "Copied synced text." in texts[_PAGE]
    assert "Secret page name" in texts[_PAGE]
    assert "4242" in texts[_BARE]
    assert "Formula value" in texts[_BARE]
    assert "Mentioned in note" in texts[_BARE]


@pytest.mark.usefixtures("workspace")
@pytest.mark.parametrize("role", [CCPairRole.CONTENT, CCPairRole.USER])
def test_a_template_reads_only_the_text_that_every_reader_sees(
    role: CCPairRole,
) -> None:
    texts = _page_texts(role)

    page = texts[_PAGE]
    assert "Shared plan text." in page
    assert "Original synced text." in page
    assert "Cell text." in page
    assert "Row status text." not in page
    assert "Copied synced text." not in page
    assert "Secret page name" not in page
    # The row stays a document of its own, with its own access.
    assert _ROW in texts
    assert "Own note." in texts[_BARE]
    assert "4242" not in texts[_BARE]
    assert "Formula value" not in texts[_BARE]
    assert "Mentioned in note" not in texts[_BARE]


def test_the_template_flags() -> None:
    assert NotionConnector.same_content_for_every_reader
    assert NotionConnector.requires_content_credential
    assert NotionConnector.second_listing_after_s == 60 * 60


def test_the_workspace_of_a_user_sign_in(workspace: MockNotion) -> None:
    token = workspace.connect("alice", [_PAGE])["access_token"]
    connector = NotionConnector(recursive_index_enabled=False)
    connector.set_integration_token_source(FakeTokenSource(token))

    assert connector.personal_index_workspace() == _WORKSPACE
