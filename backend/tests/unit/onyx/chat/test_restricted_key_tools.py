from unittest.mock import MagicMock, patch
from uuid import uuid4

from onyx.chat import execution
from onyx.db.models import User
from onyx.llm.cancellation import CancellationSignal
from onyx.tools.constants import INTERNAL_SEARCH_TOOL_NAME


def test_a_restricted_key_turn_keeps_the_plugin_hooks_on_its_search() -> None:
    """A restricted key's turn offers only the search tool, and the
    organization's PreToolUse and PostToolUse hooks still run around it."""
    search = MagicMock()
    search.name = INTERNAL_SEARCH_TOOL_NAME
    other = MagicMock()
    other.name = "open_url"
    setup = MagicMock()
    setup.search_only = True
    attach = MagicMock()
    with (
        patch.object(execution, "construct_tools", return_value=[search, other]),
        patch.object(execution, "SearchToolConfig"),
        patch.object(execution, "CustomToolConfig"),
        patch.object(execution, "FileReaderToolConfig"),
        patch.object(execution, "_plugin_hook_attacher", return_value=attach),
    ):
        tools, sandbox, returned_attach = execution.construct_chat_tools(
            setup, User(id=uuid4()), 0, CancellationSignal(), False
        )

    assert tools == [search]
    assert sandbox is None
    attach.assert_called_once_with([search])
    assert returned_attach is attach
