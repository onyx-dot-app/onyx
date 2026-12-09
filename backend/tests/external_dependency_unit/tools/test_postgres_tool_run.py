"""Tests for PostgresTool.run(): LLM-arg validation, per-table dispatch to the
DB query layer, and result formatting (counts, grouped counts, rows with
ids/links, truncation notes).

The fine-grained ACL/ownership behavior is covered by the DB-layer tests
(test_postgres_tool_queries.py); here we
exercise the tool end-to-end minus the LLM and HTTP layers, with a real
Postgres.
"""

import contextvars
import threading
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.configs.constants import (
    DocumentSource,
)
from onyx.context.search.models import SearchDocsResponse
from onyx.db.models import (
    ConnectorCredentialPair,
    DocumentByConnectorCredentialPair,
    User,
)
from onyx.db.models import Document as DbDocument
from onyx.db.postgres_tool_models import DocumentScope
from onyx.kg.models import KGStage
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.postgres import (
    postgres_tool as postgres_tool_module,
)
from onyx.tools.tool_implementations.postgres.postgres_tool import (
    PostgresTool,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)


def _invoke_in_context(
    tool: PostgresTool,
    context: ToolContext,
    call_index: int,
    llm_kwargs: dict[str, JsonValue],
) -> ToolResult:
    result = tool.run(
        ToolInvocation(
            call_id="call",
            arguments=llm_kwargs,
            call_index=call_index,
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        context,
    )
    assert isinstance(result, ToolResult)
    return result


def _invoke(tool: PostgresTool, **llm_kwargs: JsonValue) -> ToolResult:
    return _invoke_in_context(tool, ToolContext(), 0, llm_kwargs)


def _run(tool: PostgresTool, **llm_kwargs: JsonValue) -> str:
    result = _invoke(tool, **llm_kwargs)
    assert not result.is_error, result.content
    return result.content


def _run_error(tool: PostgresTool, **llm_kwargs: JsonValue) -> str:
    """Rejected calls come back to the model as an error result."""
    result = _invoke(tool, **llm_kwargs)
    assert result.is_error
    return result.content


@dataclass
class ToolEnv:
    tag: str
    tool: PostgresTool
    user: User
    cc_pair: ConnectorCredentialPair


@pytest.fixture()
def tool_env(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[ToolEnv, None, None]:
    tag = uuid4().hex[:8]
    now = datetime.now(timezone.utc)
    user = make_test_user(f"pgtool_run_{tag}")

    cc_pair = make_cc_pair(db_session, source=DocumentSource.WEB)
    for idx, days_ago in enumerate([1, 40]):
        doc_id = f"pgtool_run_doc_{idx}_{tag}"
        db_session.add(
            DbDocument(
                id=doc_id,
                semantic_id=f"Runbook {idx} {tag}",
                link=f"https://example.com/{doc_id}",
                primary_owners=[f"owner_{tag}@example.com"],
                doc_updated_at=now - timedelta(days=days_ago),
                kg_stage=KGStage.NOT_STARTED,
            )
        )
        db_session.flush()
        db_session.add(
            DocumentByConnectorCredentialPair(
                id=doc_id,
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                has_been_indexed=True,
            )
        )

    db_session.commit()

    tool = PostgresTool(user=user, scope=DocumentScope())

    yield ToolEnv(
        tag=tag,
        tool=tool,
        user=user,
        cc_pair=cc_pair,
    )

    db_session.rollback()
    cleanup_cc_pair(db_session, cc_pair)
    db_session.commit()


def test_validation_errors(tool_env: ToolEnv) -> None:
    tool = tool_env.tool

    message = _run_error(tool)
    assert "'table' is required" in message

    message = _run_error(tool, table="user")
    assert "must be one of" in message

    # The user's past chats are not a table of this tool.
    message = _run_error(tool, table="chat_session")
    assert "must be one of" in message

    message = _run_error(tool, table="hierarchy_node", title_contains="x")
    assert "do not apply to table 'hierarchy_node'" in message

    message = _run_error(tool, table="document", group_by="source")
    assert "requires count=true" in message

    message = _run_error(tool, table="hierarchy_node", count=True, group_by="owner")
    assert "not valid for table 'hierarchy_node'" in message

    message = _run_error(tool, table="document", updated_after="last tuesday")
    assert "not a valid ISO date" in message

    message = _run_error(tool, table="document", source_type="carrier_pigeon")
    assert "Invalid source_type" in message

    message = _run_error(tool, table="document", limit=0)
    assert "'limit' must be at least 1" in message

    message = _run_error(tool, table="document", frobnicate=1)
    assert "Unknown field" in message


def test_document_rows_and_truncation(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    text = _run(tool_env.tool, table="document", title_contains=tag)
    assert "2 matching documents" in text
    assert f"Runbook 0 {tag}" in text
    assert f"Runbook 1 {tag}" in text
    assert f"https://example.com/pgtool_run_doc_0_{tag}" in text
    # Newest first.
    assert text.index(f"Runbook 0 {tag}") < text.index(f"Runbook 1 {tag}")


def _next_cursor(text: str) -> str | None:
    last_line = text.rsplit("\n", 1)[-1]
    prefix = "next_cursor: "
    return last_line[len(prefix) :] if last_line.startswith(prefix) else None


def test_list_filters(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    tool = tool_env.tool
    both = _run(
        tool,
        table="document",
        title_contains=[f"Runbook 0 {tag}", f"Runbook 1 {tag}"],
    )
    assert "2 matching documents" in both
    # One value still works without a list.
    one = _run(tool, table="document", title_contains=f"Runbook 1 {tag}")
    assert "1 matching documents" in one

    assert "must not be an empty list" in _run_error(
        tool, table="document", title_contains=[]
    )
    assert "at most 20 values" in _run_error(
        tool, table="document", title_contains=[str(i) for i in range(21)]
    )
    assert "Invalid source_type" in _run_error(
        tool, table="document", source_type=["web", "not-a-source"]
    )


def test_document_order_by(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    tool = tool_env.tool
    oldest = _run(
        tool, table="document", title_contains=tag, order_by="updated_asc", limit=1
    )
    assert oldest.startswith("Showing 1 of 2 matching documents, oldest first:")
    assert f"Runbook 1 {tag}" in oldest
    cursor = _next_cursor(oldest)
    assert cursor is not None

    # A cursor continues only its own order.
    assert "different filters" in _run_error(
        tool, table="document", title_contains=tag, cursor=cursor
    )
    rest = _run(
        tool,
        table="document",
        title_contains=tag,
        order_by="updated_asc",
        cursor=cursor,
    )
    assert f"Runbook 0 {tag}" in rest

    assert "Invalid order_by" in _run_error(
        tool, table="document", title_contains=tag, order_by="score"
    )
    assert "only to document listings" in _run_error(
        tool, table="document", count=True, order_by="title_asc"
    )
    assert "only to document listings" in _run_error(
        tool, table="hierarchy_node", order_by="title_asc"
    )


def test_document_paging(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    tool = tool_env.tool
    first = _run(tool, table="document", title_contains=tag, limit=1)
    assert first.startswith("Showing 1 of 2 matching documents, newest first:")
    assert f"Runbook 0 {tag}" in first
    cursor = _next_cursor(first)
    assert cursor is not None

    # The page size may change between pages; the filters may not.
    last = _run(tool, table="document", title_contains=tag, limit=5, cursor=cursor)
    assert last.startswith("The last 1 matching documents:")
    assert f"Runbook 1 {tag}" in last
    assert f"Runbook 0 {tag}" not in last
    assert _next_cursor(last) is None

    other_filters = _run_error(
        tool, table="document", title_contains=f"Runbook 1 {tag}", cursor=cursor
    )
    assert "different filters" in other_filters
    assert "not a valid next_cursor" in _run_error(
        tool, table="document", title_contains=tag, cursor="not-a-cursor"
    )
    assert "only to document listings" in _run_error(
        tool, table="document", title_contains=tag, count=True, cursor=cursor
    )
    assert "only to document listings" in _run_error(
        tool, table="hierarchy_node", cursor=cursor
    )

    scoped = _scoped_tool(
        tool_env, DocumentScope(attached_document_ids=[f"pgtool_run_doc_1_{tag}"])
    )
    assert "different filters" in _run_error(
        scoped, table="document", title_contains=tag, cursor=cursor
    )


def test_listed_documents_are_citable(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    doc_0, doc_1 = f"pgtool_run_doc_0_{tag}", f"pgtool_run_doc_1_{tag}"
    result = _invoke_in_context(
        tool_env.tool,
        ToolContext(citation_mapping={4: doc_1}, next_citation_num=5),
        1,
        {"table": "document", "title_contains": tag},
    )
    assert isinstance(result.details, SearchDocsResponse)
    # A doc already cited keeps its number; new docs draw from this call's block.
    assert result.details.citation_mapping == {105: doc_0, 4: doc_1}
    assert [d.document_id for d in result.details.search_docs] == [doc_0, doc_1]
    assert result.details.search_docs[0].source_type == DocumentSource.WEB
    # The chat sidebar hides documents without a score.
    assert all(d.score is not None for d in result.details.search_docs)
    assert f"[105] Runbook 0 {tag}" in result.content
    assert f"[4] Runbook 1 {tag}" in result.content

    counted = _invoke(tool_env.tool, table="document", title_contains=tag, count=True)
    assert counted.details is None


def test_document_count_and_group_by(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    assert "2 matching documents." in _run(
        tool_env.tool, table="document", title_contains=tag, count=True
    )

    grouped = _run(
        tool_env.tool,
        table="document",
        title_contains=tag,
        count=True,
        group_by="source",
    )
    assert "by source" in grouped
    assert "web: 2" in grouped

    by_owner = _run(
        tool_env.tool,
        table="document",
        title_contains=tag,
        count=True,
        group_by="owner",
    )
    assert f"owner_{tag}@example.com: 2" in by_owner

    dated = _run(
        tool_env.tool,
        table="document",
        title_contains=tag,
        updated_after=(datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),
        count=True,
    )
    assert "1 matching documents." in dated


def test_group_by_owner_without_owners(db_session: Session, tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    doc_id = f"pgtool_run_ownerless_{tag}"
    db_session.add(
        DbDocument(
            id=doc_id, semantic_id=f"Ownerless {tag}", kg_stage=KGStage.NOT_STARTED
        )
    )
    db_session.flush()
    db_session.add(
        DocumentByConnectorCredentialPair(
            id=doc_id,
            connector_id=tool_env.cc_pair.connector_id,
            credential_id=tool_env.cc_pair.credential_id,
            has_been_indexed=True,
        )
    )
    db_session.commit()

    by_owner = _run(
        tool_env.tool,
        table="document",
        title_contains=f"Ownerless {tag}",
        count=True,
        group_by="owner",
    )
    assert by_owner.startswith("No matching documents have a recorded owner.")


def _scoped_tool(env: ToolEnv, scope: DocumentScope) -> PostgresTool:
    return PostgresTool(user=env.user, scope=scope)


def test_scoped_tool_counts_only_the_knowledge(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    tool = _scoped_tool(
        tool_env,
        DocumentScope(attached_document_ids=[f"pgtool_run_doc_0_{tag}"]),
    )
    counted = _run(tool, table="document", title_contains=tag, count=True)
    assert counted.startswith("Results are limited to this agent's knowledge")
    assert "1 matching documents." in counted

    listed = _run(tool, table="document", title_contains=tag)
    assert f"Runbook 0 {tag}" in listed
    assert f"Runbook 1 {tag}" not in listed


def test_scope_that_matches_no_documents(tool_env: ToolEnv) -> None:
    tag = tool_env.tag
    user_files_only = _scoped_tool(tool_env, DocumentScope(includes_user_files=True))
    for table in ("document", "hierarchy_node"):
        message = _run(user_files_only, table=table, count=True)
        assert message.startswith("This agent's knowledge is limited to uploaded files")

    no_sources = _scoped_tool(tool_env, DocumentScope(source_types=[]))
    message = _run(no_sources, table="document", title_contains=tag)
    assert message.startswith("This chat's search filters exclude every source")


@contextmanager
def _all_document_count_slots_taken() -> Iterator[None]:
    slots = postgres_tool_module._tenant_document_count_slots()
    for _ in range(postgres_tool_module._MAX_CONCURRENT_DOCUMENT_COUNTS):
        assert slots.acquire(blocking=False)
    try:
        yield
    finally:
        for _ in range(postgres_tool_module._MAX_CONCURRENT_DOCUMENT_COUNTS):
            slots.release()


def test_document_counts_give_up_when_no_slot_frees(
    tool_env: ToolEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    tag = tool_env.tag
    tool = tool_env.tool
    monkeypatch.setattr(postgres_tool_module, "_DOCUMENT_COUNT_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(postgres_tool_module, "_DOCUMENT_COUNT_POLL_SECONDS", 0.05)
    with _all_document_count_slots_taken():
        for group_by in (None, "source"):
            kwargs: dict[str, JsonValue] = {"group_by": group_by} if group_by else {}
            message = _run_error(
                tool, table="document", count=True, title_contains=tag, **kwargs
            )
            assert "Too many document counts are running at once" in message
        # A listing skips its optional total instead of waiting.
        first = _run(tool, table="document", title_contains=tag, limit=1)
        assert first.startswith("The first 1 matching documents, newest first")
        # Other tables, and scopes that match nothing, do not use the slots.
        _run(tool, table="hierarchy_node", count=True)
        no_sources = _scoped_tool(tool_env, DocumentScope(source_types=[]))
        message = _run(no_sources, table="document", count=True)
        assert message.startswith("This chat's search filters exclude every source")
    assert _run(tool, table="document", count=True, title_contains=tag) == (
        "2 matching documents."
    )


def test_document_count_runs_when_a_slot_frees(
    tool_env: ToolEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    tag = tool_env.tag
    # The cancellation check runs on each poll while a count waits for a slot.
    waiting = threading.Event()
    monkeypatch.setattr(postgres_tool_module, "check_cancelled", waiting.set)
    monkeypatch.setattr(postgres_tool_module, "_DOCUMENT_COUNT_POLL_SECONDS", 0.05)
    results: list[str] = []
    errors: list[BaseException] = []

    def count() -> None:
        try:
            results.append(
                _run(tool_env.tool, table="document", count=True, title_contains=tag)
            )
        except BaseException as e:
            errors.append(e)

    with _all_document_count_slots_taken():
        worker = threading.Thread(target=contextvars.copy_context().run, args=(count,))
        worker.start()
        assert waiting.wait(timeout=10), errors
        assert results == []
    worker.join(timeout=30)
    assert not worker.is_alive()
    assert errors == []
    assert results == ["2 matching documents."]


def test_cancelled_count_releases_its_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    class Cancelled(Exception):
        pass

    def cancel() -> None:
        raise Cancelled

    # A slot is free, so the count gets one at once. The turn is already
    # cancelled, so the count must not start, and must give the slot back.
    monkeypatch.setattr(postgres_tool_module, "check_cancelled", cancel)
    with pytest.raises(Cancelled):
        with postgres_tool_module._document_count_slot():
            pytest.fail("a cancelled count started")
    with _all_document_count_slots_taken():
        pass
