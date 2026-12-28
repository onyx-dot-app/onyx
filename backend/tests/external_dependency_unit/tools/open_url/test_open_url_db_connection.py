"""open_url holds no database connection during the crawl and the index
reads. It resolves URLs and builds the access filters in a short session,
then crawls and reads the index with no session open.

Real Postgres backs the URL resolution and the access filters; only the
crawler and the document index are fakes, which record the connections
checked out from the pool beyond those open before the call.
"""

from collections.abc import Generator, Iterator
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.agents.runtime import Agent
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.models import Document as DBDocument
from onyx.kg.models import KGStage
from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import AssistantMessage, ToolCall, ToolResultMessage
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.open_url.models import WebContent
from onyx.tools.tool_implementations.open_url.open_url_tool import (
    OPEN_URL_SHAPES,
    OpenURLTool,
)
from onyx.tracing.flows import LLMFlow
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.unit.onyx.agents.fakes import FakeModelClient


@pytest.fixture
def indexed_url(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[str, None, None]:
    url = f"https://example.com/open-url-connection-{uuid4().hex[:8]}"
    db_session.add(DBDocument(id=url, semantic_id=url, kg_stage=KGStage.NOT_STARTED))
    db_session.commit()
    yield url
    db_session.query(DBDocument).filter(DBDocument.id == url).delete()
    db_session.commit()


def test_open_url_holds_no_connection_during_crawl_and_index_reads(
    db_session: Session, make_test_user: MakeTestUser, indexed_url: str
) -> None:
    user = make_test_user("open_url_connection")
    db_session.commit()
    pool = cast(QueuePool, SqlEngine.get_engine().pool)
    baseline = pool.checkedout()
    crawls: list[int] = []
    index_reads: list[int] = []

    def crawl(urls: list[str]) -> Iterator[WebContent]:
        # Samples the pool before and after each page, while the tool reads
        # the stream.
        for url in urls:
            crawls.append(pool.checkedout() - baseline)
            yield WebContent(
                title="",
                link=url,
                full_content="",
                scrape_successful=False,
                failure_reason="not reachable",
            )
        crawls.append(pool.checkedout() - baseline)

    def id_based_retrieval(**_kwargs: Any) -> list[Any]:
        index_reads.append(pool.checkedout() - baseline)
        return []

    provider = MagicMock()
    provider.iter_contents.side_effect = crawl
    index = MagicMock()
    index.id_based_retrieval.side_effect = id_based_retrieval
    tool = OpenURLTool(
        shape=OPEN_URL_SHAPES[ToolFamily.OPENAI],
        tool_id=1,
        document_index=index,
        user=user,
        content_provider=provider,
    )
    call = ToolCall(id="open", name=tool.name, arguments={"urls": [indexed_url]})
    run = Agent(
        FakeModelClient(lambda *_: AssistantMessage(content=[call])),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[tool.bind(lambda: ToolContext())],
    ).start(max_steps=1)
    run.result(timeout=30)
    assert run.wait_for_idle(30)

    assert [
        message
        for message in run.snapshot().messages
        if isinstance(message, ToolResultMessage)
    ]
    assert crawls == [0, 0]
    assert index_reads == [0]
