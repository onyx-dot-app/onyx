import base64
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.configs.constants import DocumentSource
from onyx.db.models import Document, User
from onyx.db.postgres_tool_models import DocumentCursor, DocumentOrder, DocumentScope
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.models import ToolCallException, ToolContext
from onyx.tools.tool_implementations.postgres import postgres_tool


def test_rows_the_recheck_drops_are_not_listed() -> None:
    """The postgres tool lists document titles and links: the personal index
    re-check (EE) runs on the page before it is shown."""
    user = User(id=uuid4(), email="alice@co.com")
    rows = [
        (Document(id="kept"), DocumentSource.GOOGLE_DRIVE),
        (Document(id="revoked"), DocumentSource.GOOGLE_DRIVE),
    ]
    calls: list[list[str]] = []

    tool_session = MagicMock()

    def recheck(
        checked_user: User,
        document_ids: list[str],
        notices: None,
        *,
        db_session: Session,
    ) -> set[str]:
        assert checked_user is user
        assert notices is None
        # One pooled connection: the selection runs on the tool's session.
        assert db_session is tool_session
        calls.append(document_ids)
        return {"kept"}

    with patch.object(
        postgres_tool, "fetch_ee_implementation_or_noop", return_value=recheck
    ):
        kept = postgres_tool._rechecked_rows(tool_session, user, rows)
        assert postgres_tool._rechecked_rows(tool_session, user, []) == []

    assert [doc.id for doc, _ in kept] == ["kept"]
    assert calls == [["kept", "revoked"]]


def test_without_ee_every_row_is_listed() -> None:
    rows = [(Document(id="a"), DocumentSource.GOOGLE_DRIVE)]

    assert (
        postgres_tool._rechecked_rows(
            MagicMock(), User(id=uuid4(), email="a@co.com"), rows
        )
        == rows
    )


def test_a_page_the_recheck_empties_keeps_its_cursor() -> None:
    """Every row of a page can drop while more documents match: the answer
    gives the cursor and does not say the listing ended."""
    text = postgres_tool._format_document_page(
        [],
        total=None,
        continued=True,
        next_cursor="abc",
        order=DocumentOrder.UPDATED_DESC,
    )

    assert "next_cursor: abc" in text
    assert "No more matching documents" not in text


class _DictCache:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

    def set(self, key: str, value: str, ex: int) -> None:  # noqa: ARG002
        self.values[key] = value.encode()

    def get(self, key: str) -> bytes | None:
        return self.values.get(key)


def test_a_cursor_on_a_dropped_row_stays_on_the_server() -> None:
    """The cursor names the last row: its title (title orders) and its id.
    When the re-check dropped that row, the model gets a random key."""
    cache = _DictCache()
    token = postgres_tool._encode_cursor(
        DocumentCursor(sort_value="Secret plan", document_id="revoked"), "query-a"
    )
    shown = [(Document(id="kept"), DocumentSource.GOOGLE_DRIVE)]
    to_store: dict[str, str] = {}
    reset = postgres_tool._cursors_to_store.set(to_store)
    try:
        for_model = postgres_tool._cursor_for_model(
            token, postgres_tool._cursor_row_shown("revoked", shown)
        )
        assert (
            postgres_tool._cursor_for_model(
                token, postgres_tool._cursor_row_shown("kept", shown)
            )
            == token
        )
    finally:
        postgres_tool._cursors_to_store.reset(reset)
    assert for_model.startswith("s.")
    assert "Secret" not in base64.urlsafe_b64decode(
        for_model[2:] + "=" * (-len(for_model[2:]) % 4)
    ).decode(errors="ignore")

    with patch.object(postgres_tool, "get_cache_backend", return_value=cache):
        postgres_tool._store_cursors(to_store)
        assert postgres_tool._cursor_from_model(for_model) == token
        with pytest.raises(ToolCallException):
            postgres_tool._cursor_from_model("s.unknown")


def test_the_cursor_cache_runs_outside_the_tool_session() -> None:
    """The Postgres cache backend takes a second pooled connection: the tool
    reads and writes stored cursors only while it holds no session."""
    session_open = False
    calls: list[tuple[str, bool]] = []

    class _Cache(_DictCache):
        def set(self, key: str, value: str, ex: int) -> None:
            calls.append(("set", session_open))
            super().set(key, value, ex)

        def get(self, key: str) -> bytes | None:
            calls.append(("get", session_open))
            return super().get(key)

    @contextmanager
    def _session() -> Iterator[MagicMock]:
        nonlocal session_open
        session_open = True
        try:
            yield MagicMock()
        finally:
            session_open = False

    def _execute(*_args: object) -> ToolResult:
        assert session_open
        return ToolResult(content=postgres_tool._cursor_for_model("token", False))

    cache = _Cache()
    cache.values["postgres_tool_cursor:old"] = b"old-token"
    tool = postgres_tool.PostgresTool(
        user=User(id=uuid4(), email="a@co.com"), scope=DocumentScope()
    )
    with (
        patch.object(postgres_tool, "get_cache_backend", return_value=cache),
        patch.object(
            postgres_tool, "get_session_with_current_tenant", side_effect=_session
        ),
        patch.object(postgres_tool, "tool_transaction", return_value=nullcontext()),
        patch.object(
            postgres_tool,
            "_decode_cursor",
            side_effect=AssertionError("decode is not reached"),
        ),
        patch.object(postgres_tool.PostgresTool, "_execute", side_effect=_execute),
    ):
        result = tool.run(
            ToolInvocation(
                call_id="call",
                arguments={"table": "document", "cursor": "s.old"},
                cancellation=CancellationSignal(),
                update=lambda _: None,
            ),
            ToolContext(),
        )

    assert isinstance(result, ToolResult)
    assert result.content.startswith("s.")
    assert calls == [("get", False), ("set", False)]
