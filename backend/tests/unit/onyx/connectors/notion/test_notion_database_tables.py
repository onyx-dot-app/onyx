"""A database on a page: the page names the database and its columns, and the
database is a document of its own with its rows as a table."""

import io
from contextlib import ExitStack
from typing import IO, Any, Iterator
from unittest.mock import patch

from onyx.connectors.models import Document, TabularSection, TextSection
from onyx.connectors.notion.connector import (
    NotionConnector,
    NotionDataSource,
    NotionPage,
)
from onyx.connectors.notion.models import NotionSearchObjectType, NotionSearchResponse

_CREATED = "2026-01-01T00:00:00.000Z"
_PAGE = "page-plan"
_DATABASE = "db-tasks"


def _title(text: str) -> dict[str, Any]:
    return {
        "type": "title",
        "title": [{"type": "text", "text": {"content": text}, "plain_text": text}],
    }


def _row(row_id: str, name: str, status: str) -> dict[str, Any]:
    return {
        "id": row_id,
        "object": "page",
        "properties": {
            "Name": _title(name),
            "Status": {"type": "select", "select": {"name": status}},
        },
    }


_RAW_PAGE: dict[str, Any] = {
    "id": _PAGE,
    "created_time": _CREATED,
    "last_edited_time": _CREATED,
    "in_trash": False,
    "properties": {"Name": _title("Plan")},
    "url": f"https://notion.so/{_PAGE}",
    "parent": {"type": "workspace", "workspace": True},
}

_BLOCKS = [
    {
        "id": "para-1",
        "type": "paragraph",
        "paragraph": {"rich_text": [{"text": {"content": "The plan."}}]},
        "has_children": False,
    },
    {
        "id": _DATABASE,
        "type": "child_database",
        "child_database": {"title": "Tasks"},
        "has_children": False,
    },
]


def _search(
    *, object_type: NotionSearchObjectType, **_kwargs: Any
) -> Iterator[NotionSearchResponse]:
    results = [] if object_type == NotionSearchObjectType.DATA_SOURCE else [_RAW_PAGE]
    yield NotionSearchResponse(results=results, next_cursor=None, has_more=False)


def _fetch_child_blocks(block_id: str, _cursor: str | None = None) -> dict[str, Any]:
    return {"results": _BLOCKS if block_id == _PAGE else [], "next_cursor": None}


def _fetch_data_source(
    _data_source_id: str, _cursor: str | None = None
) -> dict[str, Any]:
    return {
        "results": [
            _row("row-1", "Ship it", "Done"),
            _row("row-2", "Write, test", "Open"),
        ],
        "next_cursor": None,
    }


class _FileStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def stage(self, file: IO[bytes], _content_type: str) -> str:
        file_id = f"file-{len(self.files)}"
        self.files[file_id] = file.read()
        return file_id


def _load(file_store: _FileStore | None) -> dict[str, Document]:
    connector = NotionConnector(recursive_index_enabled=False)
    connector.load_credentials({"notion_integration_token": "fake-token"})
    if file_store is not None:
        connector.set_raw_file_callback(file_store.stage)
    with ExitStack() as stack:
        stack.enter_context(
            patch.object(
                connector.source_operations, "iter_search", side_effect=_search
            )
        )
        stack.enter_context(
            patch.object(
                connector, "_fetch_child_blocks", side_effect=_fetch_child_blocks
            )
        )
        stack.enter_context(
            patch.object(
                connector,
                "_fetch_page",
                side_effect=lambda _page_id: NotionPage(**_RAW_PAGE),
            )
        )
        stack.enter_context(
            patch.object(
                connector, "_fetch_workspace_info", return_value=("ws-1", "Acme")
            )
        )
        stack.enter_context(
            patch.object(
                connector,
                "_fetch_data_sources_for_database",
                return_value=[NotionDataSource(id="ds-1", name="Tasks")],
            )
        )
        stack.enter_context(
            patch.object(
                connector, "_fetch_data_source", side_effect=_fetch_data_source
            )
        )
        return {
            item.id: item
            for batch in connector.load_from_state()
            for item in batch
            if isinstance(item, Document)
        }


def _text(document: Document) -> str:
    return "\n".join(
        section.text
        for section in document.sections
        if isinstance(section, TextSection)
    )


def test_the_page_names_the_database_and_its_columns_without_rows() -> None:
    page = _load(_FileStore())[_PAGE]

    text = _text(page)
    assert "The plan." in text
    assert "Database Tasks: columns Name, Status" in text
    assert "Ship it" not in text
    assert "Done" not in text


def test_the_database_is_a_document_with_its_rows_as_a_table() -> None:
    file_store = _FileStore()
    database = _load(file_store)[_DATABASE]

    assert database.semantic_identifier == "Tasks"
    assert database.parent_hierarchy_raw_node_id == _PAGE
    header, table = database.sections
    assert isinstance(header, TextSection)
    assert header.text == "Database Tasks: columns Name, Status"
    assert isinstance(table, TabularSection)
    rows = io.StringIO(file_store.files[table.csv_file_id].decode()).read()
    assert rows == 'Name,Status\nShip it,Done\n"Write, test",Open\n'


def test_without_a_file_store_the_database_keeps_its_header() -> None:
    database = _load(None)[_DATABASE]

    assert [type(section) for section in database.sections] == [TextSection]
