from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.db.enums import IntegrationKind
from onyx.db.models import Integration, IntegrationAction, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import connection_test as ct
from onyx.integrations.connection_models import ConnectionProblem, ConnectionState
from onyx.llm.models import ToolResult
from onyx.tools.models import CustomToolCallSummary

# Actions: r read-only (the only safe call), w write, p read-only with a path
# parameter. "!" fails the call; "x" has no sign-in.
CASES = {
    "no sign-in": ("api", "rx", {"outcome": "not_connected", "detail": "No."}),
    "no safe call": ("api", "wp", {"outcome": "no_safe_call", "action_count": 2}),
    "passed": ("api", "wr", {"outcome": "passed", "status_code": 200}),
    "failed": ("api", "r!", {"outcome": "failed", "status_code": 401}),
    "tool list": ("mcp", "rr", {"outcome": "passed", "action_count": 2}),
    "bad tool list": ("mcp", "!", {"outcome": "failed", "detail": "Bad key."}),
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
            response_type="json",
            tool_result=None,
            status_code=401 if fails else 200,
        ),
    )
    handler = MagicMock()
    handler.build_chat_tools.return_value = [tool]
    no_sign_in = ConnectionProblem(code=ConnectionState.NOT_CONNECTED, reason="No.")
    actions = [
        IntegrationAction(
            key=f"{code}{i}",
            display_name=code,
            read_only=code != "w",
            input_schema={"properties": {"status": {"default": "open"}}},
            path_template="/{id}" if code == "p" else "/pets",
        )
        for i, code in enumerate(codes.strip("!x"))
    ]
    for name, value in {
        "resolve_call_credentials": lambda *_: no_sign_in if "x" in codes else 1,
        "integration_actions": lambda *_: actions,
        "get_kind_handler": lambda _: handler,
        "ChatToolContext": MagicMock(),
        "refresh_actions__no_commit": _fail if fails else lambda *_: None,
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
