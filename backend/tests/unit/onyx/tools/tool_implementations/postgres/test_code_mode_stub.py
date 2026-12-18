"""Code mode type-checks a program's postgres_query calls against the stub
built from the tool's schema."""

from unittest.mock import MagicMock

from onyx.configs.constants import DocumentSource
from onyx.db.postgres_tool_models import DocumentScope
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.code_mode.stubs import build_tool_stubs
from onyx.tools.tool_implementations.postgres.postgres_tool import (
    _PARAMETER_SCHEMA,
    PostgresTool,
)


def test_list_filters_take_one_value_or_a_list() -> None:
    tool = PostgresTool(user=MagicMock(), scope=DocumentScope())
    stub = build_tool_stubs(OPENAI_CODE_MODE, [tool]).listed_text
    assert "title_contains: str | list[str] | None" in stub
    assert "parent_id: int | list[int] | None" in stub


def test_source_type_lists_the_source_ids_it_accepts() -> None:
    single, listed = _PARAMETER_SCHEMA["source_type"]["anyOf"]
    assert single["enum"] == [source.value for source in DocumentSource]
    assert listed["items"]["enum"] == single["enum"]
    tool = PostgresTool(user=MagicMock(), scope=DocumentScope())
    stub = build_tool_stubs(OPENAI_CODE_MODE, [tool]).listed_text
    assert "'google_drive'" in stub


def test_group_by_says_it_does_not_take_content_contains() -> None:
    assert "Not with content_contains" in _PARAMETER_SCHEMA["group_by"]["description"]
    assert _PARAMETER_SCHEMA["group_by"]["enum"] == [
        "source",
        "owner",
        "day",
        "week",
        "month",
    ]
