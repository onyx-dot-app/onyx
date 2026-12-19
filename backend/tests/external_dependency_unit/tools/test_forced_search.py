from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from onyx.context.search.models import PersonaSearchInfo
from onyx.db.models import User
from onyx.llm.interfaces import LLM
from onyx.tools import tool_constructor
from onyx.tools.models import PersonaToolConfiguration, SearchToolUsage
from onyx.tools.tool_implementations.search.search_tool import SearchTool


@pytest.mark.parametrize("disable_vector_db", [True, False])
def test_forced_search_requires_a_vector_database(
    db_session: Session,
    user: User,
    monkeypatch: pytest.MonkeyPatch,
    disable_vector_db: bool,
) -> None:
    monkeypatch.setattr(tool_constructor, "DISABLE_VECTOR_DB", disable_vector_db)
    tools = tool_constructor.construct_tools(
        configuration=PersonaToolConfiguration(
            persona_id=1,
            persona_name="Agent without tools",
            tools=[],
            search=PersonaSearchInfo(
                document_set_names=[],
                search_start_date=None,
                attached_document_ids=[],
                hierarchy_node_ids=[],
            ),
        ),
        db_session=db_session,
        user=user,
        llm=MagicMock(spec=LLM),
        enable_memory_tool=False,
        read_memories=False,
        search_usage_forcing_setting=SearchToolUsage.ENABLED,
    )

    assert any(isinstance(tool, SearchTool) for tool in tools) is not disable_vector_db
