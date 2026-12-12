from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.db.enums import IntegrationKind
from onyx.db.models import Integration, IntegrationAction, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import connection_test as ct
from onyx.integrations.connection_models import ConnectionProblem, ConnectionState
from onyx.integrations.models import (
    IntegrationActionSpec,
    McpEndpoint,
    McpServerActions,
    McpServerConfig,
)
from onyx.llm.models import ToolResult
from onyx.tools.models import CustomToolCallSummary, CustomToolUserFileSnapshot

# Actions: r read-only (the only safe call), w write, p read-only with a path
# parameter, f read-only that answers with a file. "!" fails the call; "x"
# has no sign-in. For an MCP server, "-" is a server that did not answer.
CASES = {
    "no sign-in": ("api", "rx", {"outcome": "not_connected", "detail": "No."}),
    "no safe call": ("api", "wp", {"outcome": "no_safe_call", "action_count": 2}),
    "passed": ("api", "wr", {"outcome": "passed", "status_code": 200}),
    "failed": ("api", "r!", {"outcome": "failed", "status_code": 401}),
    "file answer": ("api", "f", {"outcome": "passed", "status_code": 200}),
    "tool list": ("mcp", "rr", {"outcome": "passed", "action_count": 2}),
    "bad tool list": ("mcp", "!", {"outcome": "failed", "detail": "Bad key."}),
    "one server failed": (
        "mcp",
        "rr-",
        {
            "outcome": "failed",
            "detail": "These servers did not answer: https://docs.example.com/.",
            "action_count": 2,
        },
    ),
}


def _fail(*_: Any) -> None:
    raise OnyxError(OnyxErrorCode.BAD_GATEWAY, "Bad key.")


@pytest.mark.parametrize("kind, codes, expected", CASES.values(), ids=CASES)
def test_connection_test(
    monkeypatch: pytest.MonkeyPatch, kind: str, codes: str, expected: dict[str, Any]
) -> None:
    fails = "!" in codes
    tool = MagicMock()
    tool.run.return_value = ToolResult(
        content="{}",
        is_error=fails,
        details=CustomToolCallSummary(
            tool_name="t",
            response_type="csv" if "f" in codes else "json",
            tool_result=CustomToolUserFileSnapshot(file_ids=["saved"])
            if "f" in codes
            else None,
            status_code=401 if fails else 200,
        ),
    )
    handler = MagicMock()
    handler.build_chat_tools.return_value = [tool]
    file_store = MagicMock()
    no_sign_in = ConnectionProblem(code=ConnectionState.NOT_CONNECTED, reason="No.")
    actions = [
        IntegrationAction(
            key=f"{code}{i}",
            display_name=code,
            read_only=code != "w",
            # OpenAPI 3.1 takes `true` as a schema.
            input_schema={"properties": {"status": {"default": "open"}, "any": True}},
            path_template="/{id}" if code == "p" else "/pets",
        )
        for i, code in enumerate(codes.strip("!x-"))
    ]
    listing = McpServerActions(
        actions=[
            IntegrationActionSpec.model_construct(key=action.key) for action in actions
        ],
        instructions=None,
        failed_server_ids=[2] if "-" in codes else [],
    )
    config = McpServerConfig(
        endpoints=(
            McpEndpoint(
                mcp_server_id=1, url="https://cal.example.com/", transport=None
            ),
            McpEndpoint(
                mcp_server_id=2, url="https://docs.example.com/", transport=None
            ),
        )
    )
    for name, value in {
        "resolve_call_credentials": lambda *_: no_sign_in if "x" in codes else 1,
        "integration_actions": lambda *_: actions,
        "get_kind_handler": lambda _: handler,
        "ChatToolContext": MagicMock(),
        "load_mcp_actions_for_test__no_commit": _fail if fails else lambda *_: listing,
        "load_mcp_server_config": lambda *_: config,
        "get_default_file_store": lambda: file_store,
    }.items():
        monkeypatch.setattr(ct, name, value)

    result = ct.run_connection_test__no_commit(
        User(email="a@example.com"),
        Integration(id=7, kind=IntegrationKind(kind), name="Pets"),
        None,
        MagicMock(),
    )

    assert result.model_dump(exclude_defaults=True).items() >= expected.items()
    if kind == "api" and result.outcome in ("passed", "failed"):
        # The safe action runs with the defaults of the spec.
        assert tool.run.call_args.args[0].arguments == {"status": "open"}
    # A file that the test call saved does not stay.
    assert [call.args[0] for call in file_store.delete_file.call_args_list] == (
        ["saved"] if "f" in codes else []
    )
