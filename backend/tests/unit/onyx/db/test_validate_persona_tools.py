from unittest.mock import MagicMock, patch

import pytest

from onyx.db.enums import UserFileStatus
from onyx.db.models import Persona, Tool, UserFile
from onyx.db.persona import upsert_persona, validate_persona_tools
from onyx.tools.tool_implementations.search.search_tool import SearchTool


def _search_tool() -> Tool:
    return Tool(name="internal_search", in_code_tool_id=SearchTool.__name__)


@pytest.fixture(autouse=True)
def no_searchable_content() -> object:
    with (
        patch("onyx.configs.app_configs.DISABLE_VECTOR_DB", False),
        patch.object(SearchTool, "is_available", return_value=False) as mocked,
    ):
        yield mocked


@pytest.mark.parametrize("status", [UserFileStatus.PROCESSING, UserFileStatus.INDEXING])
def test_search_is_allowed_while_the_agents_own_files_index(
    status: UserFileStatus,
) -> None:
    validate_persona_tools([_search_tool()], MagicMock(), [UserFile(status=status)])


@pytest.mark.parametrize(
    "user_files",
    [[], [UserFile(status=UserFileStatus.FAILED)]],
    ids=["no_files", "failed_file"],
)
def test_search_is_refused_without_content_to_index(
    user_files: list[UserFile],
) -> None:
    with pytest.raises(ValueError, match="SearchTool is not available"):
        validate_persona_tools([_search_tool()], MagicMock(), user_files)


def test_indexing_files_do_not_enable_search_without_a_vector_db() -> None:
    with (
        patch("onyx.configs.app_configs.DISABLE_VECTOR_DB", True),
        pytest.raises(ValueError, match="SearchTool is not available"),
    ):
        validate_persona_tools(
            [_search_tool()],
            MagicMock(),
            [UserFile(status=UserFileStatus.PROCESSING)],
        )


def test_update_that_omits_files_keeps_search_while_saved_files_index() -> None:
    search_tool = _search_tool()
    agent = Persona(
        id=1,
        name="agent",
        builtin_persona=False,
        tools=[],
        user_files=[UserFile(status=UserFileStatus.INDEXING)],
    )
    db_session = MagicMock()
    db_session.query.return_value.filter_by.return_value.first.return_value = agent
    db_session.query.return_value.filter.return_value.all.return_value = [search_tool]

    with patch("onyx.db.persona._write_persona_integrations"):
        upsert_persona(
            user=None,
            name="agent",
            description="",
            starter_messages=None,
            system_prompt=None,
            task_prompt=None,
            datetime_aware=None,
            is_public=None,
            db_session=db_session,
            persona_id=agent.id,
            tool_ids=[1],
        )

    assert agent.tools == [search_tool]


def _update_tools(agent: Persona, requested: list[Tool]) -> None:
    db_session = MagicMock()
    db_session.query.return_value.filter_by.return_value.first.return_value = agent
    db_session.query.return_value.filter.return_value.all.return_value = requested
    with patch("onyx.db.persona._write_persona_integrations"):
        upsert_persona(
            user=None,
            name="agent",
            description="",
            starter_messages=None,
            system_prompt=None,
            task_prompt=None,
            datetime_aware=None,
            is_public=None,
            db_session=db_session,
            persona_id=agent.id,
            tool_ids=[tool.id for tool in requested],
        )


def test_an_update_keeps_a_tool_that_became_unavailable() -> None:
    search_tool = _search_tool()
    search_tool.id = 1
    agent = Persona(
        id=1, name="agent", builtin_persona=False, tools=[search_tool], user_files=[]
    )

    _update_tools(agent, [search_tool])

    assert agent.tools == [search_tool]


def test_an_update_cannot_add_an_unavailable_tool() -> None:
    search_tool = _search_tool()
    search_tool.id = 1
    agent = Persona(id=1, name="agent", builtin_persona=False, tools=[], user_files=[])

    with pytest.raises(ValueError, match="SearchTool is not available"):
        _update_tools(agent, [search_tool])
