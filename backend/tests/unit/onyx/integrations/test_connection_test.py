import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.db.enums import IntegrationAuthMethod, IntegrationAuthMode, IntegrationKind
from onyx.db.models import Integration, IntegrationAction, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import action_call, service
from onyx.integrations import connection_test as ct
from onyx.integrations.connection_models import ConnectionProblem, ConnectionState
from onyx.integrations.models import (
    OTHER_REQUEST_ACTION_KEY,
    IntegrationActionSpec,
    McpEndpoint,
    McpServerActions,
    McpServerConfig,
)
from onyx.llm.models import ToolResult
from onyx.tools.models import CustomToolCallSummary, CustomToolUserFileSnapshot
from onyx.tools.tool_implementations.http_request import failed_tool_result

# Actions: r read-only (the only safe call), w write, p read-only with a path
# parameter, f read-only that answers with a file, q read-only whose stored
# row predates the required argument that the spec now lists, u read-only that
# no listing has confirmed. "!" fails the
# call; "3" fails it with a rejected redirect; "x" has no sign-in. For an MCP
# server, "-" is a server that did not answer and "0" turns every server off.
CASES = {
    "no sign-in": ("api", "rx", {"outcome": "not_connected", "detail": "No."}),
    "no safe call": ("api", "wp", {"outcome": "no_safe_call", "action_count": 2}),
    "passed": ("api", "wr", {"outcome": "passed", "status_code": 200}),
    "failed": (
        "api",
        "r!",
        {
            "outcome": "failed",
            "status_code": 401,
            "detail": "Pets refused the sign-in. Connect it again.",
        },
    ),
    "redirect": ("api", "r3", {"outcome": "failed", "status_code": 302}),
    "stale row": ("api", "q", {"outcome": "no_safe_call", "action_count": 1}),
    "unconfirmed": ("api", "u", {"outcome": "no_safe_call"}),
    "file answer": ("api", "f", {"outcome": "passed", "status_code": 200}),
    "tool list": ("mcp", "rr", {"outcome": "passed", "action_count": 2}),
    "empty tool list": ("mcp", "", {"outcome": "passed"}),
    "no server on": ("mcp", "rr0", {"outcome": "no_safe_call"}),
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


def _patch_action_call(monkeypatch: pytest.MonkeyPatch, handler: MagicMock) -> None:
    """The kind handler that builds the tool of the test call."""
    monkeypatch.setattr(action_call, "get_kind_handler", lambda _: handler)
    monkeypatch.setattr(action_call, "ChatToolContext", MagicMock())


@pytest.mark.parametrize("kind, codes, expected", CASES.values(), ids=CASES)
def test_connection_test(
    monkeypatch: pytest.MonkeyPatch, kind: str, codes: str, expected: dict[str, Any]
) -> None:
    fails = "!" in codes
    redirect = "3" in codes
    tool = MagicMock()
    tool.run.return_value = (
        failed_tool_result(
            tool_name="t", integration_id=7, message="Redirect.", status_code=302
        )
        if redirect
        else ToolResult(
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
    )
    tool.tool_definition.return_value.parameters = {
        "properties": {"status": {"default": "open"}, "any": True}
    }
    handler = MagicMock()
    handler.build_chat_tools.return_value = [tool]
    file_store = MagicMock()
    no_sign_in = ConnectionProblem(code=ConnectionState.NOT_CONNECTED, reason="No.")
    actions = [
        IntegrationAction(
            key=f"{code}{i}",
            display_name=code,
            read_only=code != "w",
            available=code != "u",
            # OpenAPI 3.1 takes `true` as a schema.
            # The built tool renders the USER_ID placeholder.
            input_schema={
                "properties": {"status": {"default": "USER_ID"}, "any": True}
            },
            path_template="/{id}" if code == "p" else "/pets",
        )
        for i, code in enumerate(codes.strip("!x-30"))
    ]
    handler.discover_actions.return_value = [
        IntegrationActionSpec.model_construct(
            key=action.key,
            read_only=action.read_only,
            input_schema={**(action.input_schema or {}), "required": ["tenant"]}
            if action.key.startswith("q")
            else action.input_schema,
            path_template=action.path_template,
        )
        for action in actions
    ]
    listing = McpServerActions(
        actions=[
            IntegrationActionSpec.model_construct(key=action.key) for action in actions
        ],
        instructions=None,
        listed_server_ids=[1] if "-" in codes else [1, 2],
    )
    config = McpServerConfig(
        endpoints=(
            McpEndpoint(
                mcp_server_id=1,
                name="cal",
                url="https://cal.example.com/",
                transport=None,
                enabled="0" not in codes,
            ),
            McpEndpoint(
                mcp_server_id=2,
                name="docs",
                url="https://docs.example.com/",
                transport=None,
                enabled="0" not in codes,
            ),
        )
    )
    for name, value in {
        "resolve_call_credentials": lambda *_: no_sign_in if "x" in codes else 1,
        "list_integration_actions": lambda *_: actions,
        "load_mcp_actions_for_test__no_commit": _fail if fails else lambda *_: listing,
        "load_mcp_server_config": lambda *_: config,
    }.items():
        monkeypatch.setattr(ct, name, value)
    _patch_action_call(monkeypatch, handler)
    monkeypatch.setattr(action_call, "get_default_file_store", lambda: file_store)
    monkeypatch.setattr(service, "ApiKindHandler", lambda: handler)

    result = ct.run_connection_test__no_commit(
        User(email="a@example.com"),
        Integration(
            id=7,
            kind=IntegrationKind(kind),
            name="Pets",
            auth_method=IntegrationAuthMethod.OAUTH2,
        ),
        None,
        MagicMock(),
    )

    assert result.model_dump(exclude_defaults=True).items() >= expected.items()
    if kind == "api" and result.outcome in ("passed", "failed"):
        # The safe action runs with the defaults of the built tool.
        assert tool.run.call_args.args[0].arguments == {"status": "open"}
    # A file that the test call saved does not stay.
    assert [call.args[0] for call in file_store.delete_file.call_args_list] == (
        ["saved"] if "f" in codes else []
    )


def test_an_action_id_that_is_not_a_safe_action_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    action = IntegrationAction(
        id=1, key="list", read_only=True, path_template="/pets", available=True
    )
    handler = MagicMock()
    handler.discover_actions.return_value = [action]
    for name, value in {
        "resolve_call_credentials": lambda *_: 1,
        "list_integration_actions": lambda *_: [action],
    }.items():
        monkeypatch.setattr(ct, name, value)
    _patch_action_call(monkeypatch, handler)
    monkeypatch.setattr(service, "ApiKindHandler", lambda: handler)

    with pytest.raises(OnyxError):
        ct.run_connection_test__no_commit(
            User(email="a@example.com"),
            Integration(id=7, kind=IntegrationKind.API, name="Pets"),
            2,
            MagicMock(),
        )
    handler.build_chat_tools.assert_not_called()


def _patch_api_test(
    monkeypatch: pytest.MonkeyPatch,
    actions: list[IntegrationAction],
    specs: list[IntegrationActionSpec],
    tool: MagicMock | None = None,
) -> MagicMock:
    handler = MagicMock()
    handler.discover_actions.return_value = specs
    handler.build_chat_tools.return_value = [tool] if tool else []
    for name, value in {
        "resolve_call_credentials": lambda *_: 1,
        "list_integration_actions": lambda *_: actions,
    }.items():
        monkeypatch.setattr(ct, name, value)
    _patch_action_call(monkeypatch, handler)
    monkeypatch.setattr(service, "ApiKindHandler", lambda: handler)
    return handler


@pytest.mark.parametrize(
    ("read_only", "available", "path", "message"),
    [
        (True, True, "/pets/{id}", "Onyx can test only actions that need no input."),
        (False, True, "/pets/{id}", "Onyx can test only read-only actions."),
        (True, False, "/pets", "This action is not available now."),
    ],
)
def test_an_action_that_cannot_be_tested_says_why(
    monkeypatch: pytest.MonkeyPatch,
    read_only: bool,
    available: bool,
    path: str,
    message: str,
) -> None:
    action = IntegrationAction(
        id=2, key="get", read_only=read_only, path_template=path, available=available
    )
    spec = IntegrationActionSpec.model_construct(
        key="get", read_only=read_only, input_schema={}, path_template=path
    )
    _patch_api_test(monkeypatch, [action], [spec])

    with pytest.raises(OnyxError) as error:
        ct.run_connection_test__no_commit(
            User(email="a@example.com"),
            Integration(id=7, kind=IntegrationKind.API, name="Pets"),
            2,
            MagicMock(),
        )
    assert error.value.detail == message


def test_a_graphql_error_shows_its_message_and_the_count_skips_other_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A GraphQL server refuses a call with HTTP 200 and an ``errors`` list.
    The test shows the first message, not the status and the raw answer. The
    count is the one the add flow showed, without "Any other request"."""
    actions = [
        IntegrationAction(id=1, key="query.tickets", read_only=True, available=True),
        IntegrationAction(
            id=2, key=OTHER_REQUEST_ACTION_KEY, read_only=None, available=True
        ),
    ]
    answer = {"errors": [{"message": "Cannot query\n field 'tickets'."}]}
    tool = MagicMock()
    tool.run.return_value = ToolResult(
        content=json.dumps(answer),
        is_error=True,
        details=CustomToolCallSummary(
            tool_name="t", response_type="json", tool_result=answer, status_code=200
        ),
    )
    _patch_api_test(
        monkeypatch,
        actions,
        [
            IntegrationActionSpec.model_construct(
                key="query.tickets", read_only=True, input_schema={}
            )
        ],
        tool,
    )

    result = ct.run_connection_test__no_commit(
        User(email="a@example.com"),
        Integration(id=7, kind=IntegrationKind.API, name="Tickets"),
        None,
        MagicMock(),
    )
    assert result.model_dump() == {
        "outcome": "failed",
        "status_code": None,
        "detail": "The API answered with an error: Cannot query field 'tickets'.",
        "action_count": 1,
    }


def test_the_actions_view_offers_test_only_for_actions_the_test_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The stored row of "stale" predates the required argument of the spec.
    actions = [
        IntegrationAction(
            id=i, key=key, display_name=key, read_only=True, available=True
        )
        for i, key in enumerate(["stale", "safe"])
    ]
    handler = MagicMock()
    handler.discover_actions.return_value = [
        IntegrationActionSpec.model_construct(
            key=action.key,
            read_only=True,
            input_schema={"required": ["tenant"]} if action.key == "stale" else {},
            path_template=None,
        )
        for action in actions
    ]
    monkeypatch.setattr(service, "ApiKindHandler", lambda: handler)
    monkeypatch.setattr(service, "get_policy_rows", lambda *_: MagicMock(admin={}))
    monkeypatch.setattr(service, "list_integration_actions", lambda *_: actions)

    view = service.admin_actions(
        Integration(id=7, kind=IntegrationKind.API, name="Pets"), MagicMock()
    )

    assert {action.key: action.can_test for action in view.actions} == {
        "stale": False,
        "safe": True,
    }


def test_the_test_listing_marks_a_refused_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch = MagicMock()
    for name in ("_mcp_target", "_save_mcp_listing__no_commit"):
        monkeypatch.setattr(service, name, MagicMock())
    monkeypatch.setattr(service, "fetch_mcp_actions", fetch)

    service.load_mcp_actions_for_test__no_commit(
        User(email="a@example.com"),
        Integration(id=7, kind=IntegrationKind.MCP, name="Docs"),
        MagicMock(),
    )

    assert fetch.call_args.kwargs.get("reject_credentials", True) is True


@pytest.mark.parametrize(
    "status, refused",
    # A 403 can refuse only the resource of the safe action, not the key.
    [(401, True), (403, False), (500, False), (200, False)],
)
def test_an_api_key_that_the_service_refuses_is_not_saved(
    monkeypatch: pytest.MonkeyPatch, status: int, refused: bool
) -> None:
    action = IntegrationAction(
        id=1, key="list", read_only=True, path_template="/pets", available=True
    )
    tool = MagicMock()
    tool.run.return_value = ToolResult(
        content="{}",
        is_error=status != 200,
        details=CustomToolCallSummary(
            tool_name="t", response_type="json", tool_result=None, status_code=status
        ),
    )
    handler = MagicMock()
    handler.build_chat_tools.return_value = [tool]
    handler.discover_actions.return_value = [action]
    for name, value in {
        "list_integration_actions": lambda *_: [action],
        "checked_credential_fields": lambda _, fields: fields,
    }.items():
        monkeypatch.setattr(ct, name, value)
    monkeypatch.setattr(action_call, "get_kind_handler", lambda _: handler)
    monkeypatch.setattr(service, "ApiKindHandler", lambda: handler)
    integration = Integration(
        id=7,
        kind=IntegrationKind.API,
        name="Pets",
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )

    def check() -> None:
        ct.check_api_key_fields(integration, None, {"api_key": "k"}, MagicMock())

    if refused:
        with pytest.raises(OnyxError) as error:
            check()
        assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
        assert error.value.detail == "Pets refused the key. Check it and try again."
    else:
        check()
    # The check sends the new key, with no stored connection to mark.
    credentials = handler.build_chat_tools.call_args.args[2].credentials
    assert credentials.headers == {"Authorization": "Bearer k"}
    assert credentials.connection_id is None


def test_the_key_check_skips_an_integration_with_no_safe_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write = IntegrationAction(
        id=1, key="add", read_only=False, path_template="/p", available=True
    )
    handler = MagicMock()
    handler.discover_actions.return_value = [write]
    for name, value in {
        "list_integration_actions": lambda *_: [write],
        "checked_credential_fields": lambda _, fields: fields,
    }.items():
        monkeypatch.setattr(ct, name, value)
    monkeypatch.setattr(action_call, "get_kind_handler", lambda _: handler)
    monkeypatch.setattr(service, "ApiKindHandler", lambda: handler)

    ct.check_api_key_fields(
        Integration(
            id=7,
            kind=IntegrationKind.API,
            name="Pets",
            auth_method=IntegrationAuthMethod.API_KEY,
        ),
        None,
        {"api_key": "k"},
        MagicMock(),
    )

    handler.build_chat_tools.assert_not_called()


@pytest.mark.parametrize(
    "auth_mode, code, detail",
    [
        (
            IntegrationAuthMode.SHARED,
            ConnectionState.NOT_SET_UP,
            "Connect the organization account first.",
        ),
        (IntegrationAuthMode.INDIVIDUAL, ConnectionState.NOT_CONNECTED, "No."),
    ],
)
def test_a_manager_without_the_organization_account_is_told_to_connect_it(
    monkeypatch: pytest.MonkeyPatch,
    auth_mode: IntegrationAuthMode,
    code: ConnectionState,
    detail: str,
) -> None:
    problem = ConnectionProblem(code=code, reason="No.")
    monkeypatch.setattr(ct, "resolve_call_credentials", lambda *_: problem)

    result = ct.run_connection_test__no_commit(
        User(email="a@example.com"),
        Integration(id=7, kind=IntegrationKind.API, name="Pets", auth_mode=auth_mode),
        None,
        MagicMock(),
    )

    assert (result.outcome, result.detail) == ("not_connected", detail)


@pytest.mark.parametrize(
    "method, status, detail",
    # A 401 is marked Needs reconnect by the tool call itself, as in chat.
    # A 403 marks nothing: the key can lack permission for this one call.
    # With no sign-in, there is no credential to refuse.
    [
        (
            IntegrationAuthMethod.API_KEY,
            401,
            "Pets refused the key. Connect it again.",
        ),
        (
            IntegrationAuthMethod.API_KEY,
            403,
            "Pets refused this request. The key may not have permission for it.",
        ),
        (
            IntegrationAuthMethod.OAUTH2,
            403,
            "Pets refused this request. The sign-in may not have permission for it.",
        ),
        (IntegrationAuthMethod.API_KEY, 404, "{}"),
        (IntegrationAuthMethod.API_KEY, 200, None),
        (None, 401, "{}"),
        (None, 403, "{}"),
    ],
)
def test_a_test_call_that_the_service_refuses_says_why(
    monkeypatch: pytest.MonkeyPatch,
    method: IntegrationAuthMethod | None,
    status: int,
    detail: str | None,
) -> None:
    action = IntegrationAction(
        id=1, key="list", read_only=True, path_template="/pets", available=True
    )
    tool = MagicMock()
    tool.run.return_value = ToolResult(
        content="{}",
        is_error=status != 200,
        details=CustomToolCallSummary(
            tool_name="t", response_type="json", tool_result=None, status_code=status
        ),
    )
    handler = MagicMock()
    handler.build_chat_tools.return_value = [tool]
    handler.discover_actions.return_value = [action]
    for name, value in {
        "resolve_call_credentials": lambda *_: MagicMock(),
        "list_integration_actions": lambda *_: [action],
    }.items():
        monkeypatch.setattr(ct, name, value)
    _patch_action_call(monkeypatch, handler)
    monkeypatch.setattr(service, "ApiKindHandler", lambda: handler)

    result = ct.run_connection_test__no_commit(
        User(email="a@example.com"),
        Integration(
            id=7,
            kind=IntegrationKind.API,
            name="Pets",
            auth_method=method,
        ),
        None,
        MagicMock(),
    )

    assert result.detail == detail
