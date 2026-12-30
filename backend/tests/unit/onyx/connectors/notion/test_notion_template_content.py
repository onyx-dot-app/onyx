"""The content of a personal index template (N3), against the mock Notion
server: a template reads only the text that every reader of a page sees."""

import pytest

from onyx.connectors.models import (
    Document,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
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
_FULL_PAGE_DATABASE = "20000000-0000-4000-8000-0000000000d2"
_WORKSPACE = "bbbbbbbb-0000-4000-8000-000000000000"
_ADMIN_TOKEN = "secret_admin"


def _text(content: str) -> dict:
    return {"type": "text", "text": {"content": content}, "plain_text": content}


_CORPUS = {
    "workspace": {"id": _WORKSPACE, "name": "Acme"},
    "members": [
        {"id": "alice", "email": "alice@example.com"},
        {"id": "bob", "email": "bob@example.com"},
    ],
    "databases": [
        {"id": _DATABASE, "title": "Tasks", "parent": _PAGE},
        # A full-page child database whose access is narrower than its page.
        {
            "id": _FULL_PAGE_DATABASE,
            "title": "Salaries",
            "parent": _PAGE,
            "full_page": True,
            "access": {"alice": "full", "bob": "none"},
        },
    ],
    "pages": [
        {
            "id": _PAGE,
            "title": "Plan",
            "access": {"alice": "full", "bob": "full"},
            "text": ["Shared plan text."],
            "blocks": [
                # A linked view of a database that lives somewhere else.
                {"type": "child_database", "child_database": {"title": "Roadmap"}},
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
            "access": {"alice": "full"},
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


@pytest.mark.usefixtures("workspace")
@pytest.mark.parametrize("role", [CCPairRole.CONTENT, CCPairRole.USER])
def test_a_template_names_the_database_and_gives_it_a_headers_document(
    role: CCPairRole,
) -> None:
    texts = _page_texts(role)

    # The page names the database and its columns, never a row's values.
    assert "Database Tasks: columns" in texts[_PAGE]
    assert "Status" in texts[_PAGE]
    # The database has a document of its own: the same headers, no rows.
    database = texts[_DATABASE]
    assert database.startswith("Database Tasks: columns")
    assert "Status" in database
    assert "Row status text." not in database


@pytest.mark.usefixtures("workspace")
def test_a_standard_pair_stores_no_database_document() -> None:
    assert _DATABASE not in _page_texts(CCPairRole.STANDARD)


@pytest.mark.usefixtures("workspace")
def test_a_template_prune_keeps_the_database_document() -> None:
    connector = NotionConnector(recursive_index_enabled=False)
    connector.load_credentials({"notion_integration_token": _ADMIN_TOKEN})
    connector.set_personal_index_role(CCPairRole.CONTENT)

    ids = {
        item.id
        for batch in connector.retrieve_all_slim_docs()
        for item in batch
        if isinstance(item, SlimDocument)
    }

    assert {_PAGE, _DATABASE} <= ids


@pytest.mark.parametrize(
    ("shared", "claims_database"), [([_PAGE], True), ([_BARE], False)]
)
def test_a_user_listing_claims_a_database_document_only_when_it_reads_it(
    workspace: MockNotion, shared: list[str], claims_database: bool
) -> None:
    token = workspace.connect("alice", shared)["access_token"]
    connector = NotionConnector(recursive_index_enabled=False)
    connector.set_integration_token_source(FakeTokenSource(token))
    connector.set_personal_index_role(CCPairRole.USER)

    ids = {
        item.id
        for batch in connector.retrieve_all_slim_docs()
        for item in batch
        if not isinstance(item, HierarchyNode)
    }

    assert (_DATABASE in ids) is claims_database


@pytest.mark.usefixtures("workspace")
def test_a_template_database_document_has_no_table() -> None:
    """A template never stores a database's rows as a table, even with a
    file store: a row can have its own access."""
    staged: list[str] = []
    connector = NotionConnector(recursive_index_enabled=False)
    connector.load_credentials({"notion_integration_token": _ADMIN_TOKEN})
    connector.set_personal_index_role(CCPairRole.CONTENT)
    connector.set_raw_file_callback(
        lambda _file, content_type: staged.append(content_type) or "file"
    )
    database = next(
        item
        for batch in connector.load_from_state()
        for item in batch
        if isinstance(item, Document) and item.id == _DATABASE
    )

    assert [type(section) for section in database.sections] == [TextSection]
    assert staged == []


@pytest.mark.usefixtures("workspace")
@pytest.mark.parametrize("role", [CCPairRole.CONTENT, CCPairRole.USER])
def test_a_template_page_does_not_name_a_full_page_child_database(
    role: CCPairRole,
) -> None:
    """A full-page child database can have less access than its page: only
    the database's own document, which the re-check shows per user, holds
    its title."""
    texts = _page_texts(role)

    assert "Salaries" not in texts[_PAGE]
    assert texts[_FULL_PAGE_DATABASE].startswith("Database Salaries")


@pytest.mark.usefixtures("workspace")
@pytest.mark.parametrize("role", [CCPairRole.CONTENT, CCPairRole.USER])
def test_a_template_page_does_not_name_a_linked_database_view(
    role: CCPairRole,
) -> None:
    texts = _page_texts(role)

    assert "Roadmap" not in texts[_PAGE]
    assert not any("Roadmap" in text for text in texts.values())


def test_a_page_reader_without_database_access_does_not_claim_it(
    workspace: MockNotion,
) -> None:
    token = workspace.connect("bob", [_PAGE])["access_token"]
    connector = NotionConnector(recursive_index_enabled=False)
    connector.set_integration_token_source(FakeTokenSource(token))
    connector.set_personal_index_role(CCPairRole.USER)

    ids = {
        item.id
        for batch in connector.retrieve_all_slim_docs()
        for item in batch
        if not isinstance(item, HierarchyNode)
    }

    assert _PAGE.replace("-", "") in {i.replace("-", "") for i in ids}
    assert _FULL_PAGE_DATABASE not in ids
