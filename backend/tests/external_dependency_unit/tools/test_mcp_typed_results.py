"""MCP tool results through chat against a real server: media become chat
files that only the chat's readers can open, structured content of any JSON
type reaches the model once, a result that does not match its output schema
still succeeds, and the result renders the same after a reload."""

import base64
import json
from collections.abc import Generator, Sequence
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.access.access import user_can_access_chat_file
from onyx.chat.chat_utils import create_chat_session_from_request
from onyx.db.chat import delete_chat_session
from onyx.db.enums import IntegrationActionPolicyValue
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.db.models import IntegrationAction, Persona, ToolCall, User
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.model_response import Delta
from onyx.server.query_and_chat.chat_backend import get_chat_session
from onyx.server.query_and_chat.models import ChatSessionCreationRequest
from onyx.server.query_and_chat.streaming_models import CustomToolDelta, Packet
from onyx.tools.models import ToolResultFile
from onyx.tools.tool_implementations.code_mode.models import (
    CellClosing,
    CodeModeExecutionResult,
)
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.mcp.results import IMAGE_NOTE
from tests.external_dependency_unit.answer.stream_test_utils import final_answer
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    code_step,
    last_tool_text,
    send,
    tool_step,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    link_persona,
    make_mcp_integration,
    set_policy,
    stored_action_id,
)
from tests.external_dependency_unit.mcp_test_servers import (
    raw_results_app,
    serve_asgi,
)

PNG = b"\x89PNG\r\n\x1a\ntest image"
MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00"
PDF = b"%PDF-1.4 test"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


RESULTS: dict[str, dict[str, Any]] = {
    "media": {
        "content": [
            {"type": "text", "text": "Here is the chart."},
            {"type": "image", "mimeType": "image/png", "data": _b64(PNG)},
            {"type": "audio", "mimeType": "audio/mpeg", "data": _b64(MP3)},
            {
                "type": "resource",
                "resource": {
                    "uri": "file:///reports/q2.pdf",
                    "mimeType": "application/pdf",
                    "blob": _b64(PDF),
                },
            },
            {
                "type": "resource",
                "resource": {"uri": "file:///notes.txt", "text": "Sales rose."},
            },
            {
                "type": "resource_link",
                "uri": "https://example.com/q2",
                "name": "q2",
                "description": "The full report",
            },
        ],
        "_meta": {"host.example/trace": "secret-trace-id"},
    },
    "rows": {
        "content": [{"type": "text", "text": '[{"id": 1}, {"id": 2}]'}],
        "structuredContent": [{"id": 1}, {"id": 2}],
    },
    "nothing": {"content": [], "structuredContent": None},
    "count": {"content": [{"type": "text", "text": "3 rows"}], "structuredContent": 3},
    "bad_forecast": {
        "content": [{"type": "text", "text": "Oslo"}],
        "structuredContent": {"city": "Oslo"},
    },
    # FastMCP wraps a non-object return value and marks the schema.
    "wrapped": {
        "content": [{"type": "text", "text": "[1, 2]"}],
        "structuredContent": {"result": [1, 2]},
    },
    "voice": {
        "content": [{"type": "audio", "mimeType": "audio/wav", "data": _b64(MP3)}]
    },
}

SCHEMAS: dict[str, dict[str, JsonValue]] = {
    "bad_forecast": {
        "type": "object",
        "properties": {"city": {"type": "string"}, "high": {"type": "integer"}},
        "required": ["city", "high"],
    },
    "rows": {"type": "array", "items": {"type": "object"}},
    "wrapped": {
        "type": "object",
        "properties": {"result": {"type": "array", "items": {"type": "integer"}}},
        "required": ["result"],
        "x-fastmcp-wrap-result": True,
    },
}


@pytest.fixture(scope="module")
def server_url() -> Generator[str, None, None]:
    # The server declares the catalog that _persona saves, so the chat's
    # background refresh of the tools changes nothing.
    with serve_asgi(raw_results_app(RESULTS, output_schemas=SCHEMAS)) as base:
        yield f"{base}/mcp"


# The integrations that each test makes, deleted after it.
_created: list[int] = []


@pytest.fixture(autouse=True)
def _delete_integrations(db_session: Session) -> Generator[None, None, None]:
    yield
    delete_integrations(db_session, _created)
    _created.clear()


def _persona(
    db_session: Session, user: User, server_url: str, tools: Sequence[str]
) -> tuple[Persona, str]:
    integration, server = make_mcp_integration(
        db_session,
        server_url=server_url,
        name="raw",
        tools=tools,
        input_schema={"type": "object"},
    )
    _created.append(integration.id)
    for name, schema in SCHEMAS.items():
        db_session.execute(
            update(IntegrationAction)
            .where(
                IntegrationAction.integration_id == integration.id,
                IntegrationAction.key == name,
            )
            .values(output_schema=schema)
        )
    give_access(db_session, [integration])
    persona = Persona(
        name=f"Typed results {uuid4().hex[:8]}",
        description="Persona with raw MCP tools",
        system_prompt="You are a helpful assistant",
        task_prompt="",
        tools=[],
        document_sets=[],
        user_id=user.id,
        groups=[],
        is_listed=True,
        is_public=True,
        display_priority=None,
        starter_messages=None,
        deleted=False,
    )
    db_session.add(persona)
    db_session.flush()
    link_persona(db_session, persona.id, integration.id)
    for name in tools:
        set_policy(
            db_session,
            integration.id,
            stored_action_id(db_session, integration.id, name, mcp_server_id=server.id),
            IntegrationActionPolicyValue.ALLOW,
        )
    db_session.commit()
    return persona, f"mcp__{integration.name}"


def _call(
    db_session: Session,
    user: User,
    server_url: str,
    tool: str,
) -> tuple[str, list[CustomToolDelta], list[CustomToolDelta]]:
    """Calls ``tool`` in a chat. Returns what the model read, and the
    result packets live and after a reload."""
    persona, namespace = _persona(db_session, user, server_url, [tool])
    chat_session = create_chat_session_from_request(
        chat_session_request=ChatSessionCreationRequest(persona_id=persona.id),
        user=user,
        db_session=db_session,
    )
    llm = ChatLLM(
        [
            tool_step(
                f"{namespace}__{tool}",
                "c",
                {},
            ),
            Delta(content="Done."),
        ]
    )
    parts = send(chat_session.id, user, llm, "Run it.", code_mode=False)
    assert final_answer(parts) == "Done."
    live = [
        part.obj
        for part in parts
        if isinstance(part, Packet) and isinstance(part.obj, CustomToolDelta)
    ]
    detail = get_chat_session(
        session_id=chat_session.id, user=user, db_session=db_session
    )
    reloaded = [
        packet.obj
        for turn in detail.packets
        for packet in turn
        if isinstance(packet.obj, CustomToolDelta)
    ]
    return last_tool_text(llm, "c"), live, reloaded


def _saved(file: ToolResultFile, kind: str) -> dict[str, JsonValue]:
    return {
        "file_id": file.file_id,
        "name": file.name,
        "mime_type": file.mime_type,
        "note": IMAGE_NOTE
        if kind == "image"
        else f"The tool returned this {kind}. Onyx saved it as a chat file, "
        "which the user can open. Its content is not shown to you.",
    }


def test_media_become_chat_files_that_only_the_chats_readers_open(
    db_session: Session, make_test_user: MakeTestUser, server_url: str
) -> None:
    owner = make_test_user("typed-media-owner")
    stranger = make_test_user("typed-media-stranger")

    text, live, reloaded = _call(db_session, owner, server_url, "media")

    model_view = json.loads(text)
    assert model_view["tool_result"] == (
        "Here is the chart.\n\n[resource file:///notes.txt]\nSales rose.\n\n"
        "link: https://example.com/q2 title: q2 description: The full report"
    )
    # Host-only metadata stays out of the model's context.
    assert "secret-trace-id" not in text

    [delta] = live
    assert delta.files is not None
    assert [(f.name, f.mime_type) for f in delta.files] == [
        ("media-2.png", "image/png"),
        ("media-3.mp3", "audio/mpeg"),
        ("q2.pdf", "application/pdf"),
    ]
    # The model reads the name, type and ID of each file, and no content.
    image, audio, pdf = delta.files
    assert model_view["media"] == [
        _saved(image, "image"),
        _saved(audio, "audio"),
        {"uri": "file:///reports/q2.pdf", **_saved(pdf, "resource")},
    ]
    assert delta.file_ids == [f.file_id for f in delta.files]
    assert delta.data == model_view
    # The reload renders the same result and files.
    assert [d.model_dump() for d in reloaded] == [delta.model_dump()]

    store = get_default_file_store()
    for file, content in zip(delta.files, (PNG, MP3, PDF), strict=True):
        assert isinstance(file, ToolResultFile)
        assert store.read_file(file.file_id).read() == content
        assert user_can_access_chat_file(file.file_id, owner, db_session)
        assert not user_can_access_chat_file(file.file_id, stranger, db_session)


@pytest.mark.parametrize(
    ("tool", "expected"),
    [
        pytest.param(
            "rows", {"structured_content": [{"id": 1}, {"id": 2}]}, id="array"
        ),
        pytest.param("nothing", {"structured_content": None}, id="explicit-null"),
        pytest.param(
            "count", {"structured_content": 3, "text": "3 rows"}, id="scalar-and-text"
        ),
        pytest.param(
            "wrapped", {"structured_content": [1, 2]}, id="fastmcp-wrapped-value"
        ),
    ],
)
def test_structured_content_reaches_the_model_once(
    db_session: Session,
    make_test_user: MakeTestUser,
    server_url: str,
    tool: str,
    expected: dict[str, JsonValue],
) -> None:
    user = make_test_user(f"typed-{tool}")

    text, _live, reloaded = _call(db_session, user, server_url, tool)

    assert json.loads(text) == expected
    assert [delta.data for delta in reloaded] == [expected]


def test_an_audio_file_gets_the_extension_of_its_type(
    db_session: Session, make_test_user: MakeTestUser, server_url: str
) -> None:
    user = make_test_user("typed-voice")

    text, _live, _reloaded = _call(db_session, user, server_url, "voice")

    model_view = json.loads(text)
    assert model_view["tool_result"] == ""
    [entry] = model_view["media"]
    assert (entry["name"], entry["mime_type"]) == ("voice-1.wav", "audio/wav")


def test_a_result_that_does_not_match_its_output_schema_succeeds(
    db_session: Session, make_test_user: MakeTestUser, server_url: str
) -> None:
    # A server can change a schema before Onyx refreshes the saved copy.
    user = make_test_user("typed-invalid")

    text, live, _reloaded = _call(db_session, user, server_url, "bad_forecast")

    assert json.loads(text) == {"structured_content": {"city": "Oslo"}, "text": "Oslo"}
    assert [delta.response_type for delta in live] == ["json"]


def test_a_program_gets_structured_content_of_any_json_type(
    db_session: Session, make_test_user: MakeTestUser, server_url: str
) -> None:
    user = make_test_user("typed-program")
    persona, namespace = _persona(
        db_session, user, server_url, ["rows", "nothing", "bad_forecast", "media"]
    )
    chat_session = create_chat_session_from_request(
        chat_session_request=ChatSessionCreationRequest(persona_id=persona.id),
        user=user,
        db_session=db_session,
    )
    program = (
        f"rows = await tools.{namespace}__rows()\n"
        f"nothing = await tools.{namespace}__nothing()\n"
        "print(type(rows['structuredContent']).__name__, len(rows['structuredContent']))\n"
        "print('structuredContent' in nothing, nothing['structuredContent'])\n"
        f"bad = await tools.{namespace}__bad_forecast()\n"
        "print(bad['isError'], bad['content'][0]['text'])\n"
        f"media = await tools.{namespace}__media()\n"
        "print('meta seen:', 'secret-trace-id' in str(media))\n"
    )
    llm = ChatLLM([code_step(OPENAI_CODE_MODE, "code", program), Delta(content="Ok.")])

    assert final_answer(send(chat_session.id, user, llm, "Read rows.")) == "Ok."
    output = last_tool_text(llm, "code")
    assert "list 2\nTrue None" in output
    # Host-only metadata stays out of what the program can print.
    assert "meta seen: False" in output
    # A result that does not match its schema is not an error.
    assert "False Oslo" in output


@pytest.mark.parametrize("in_closing", [False, True])
def test_a_hard_deleted_chat_deletes_its_mcp_files(
    db_session: Session,
    make_test_user: MakeTestUser,
    server_url: str,
    in_closing: bool,
) -> None:
    user = make_test_user("typed-hard-delete")
    persona, namespace = _persona(db_session, user, server_url, ["media"])
    chat_session = create_chat_session_from_request(
        chat_session_request=ChatSessionCreationRequest(persona_id=persona.id),
        user=user,
        db_session=db_session,
    )
    # A direct call, then a call inside a code mode cell.
    direct = ChatLLM(
        [
            tool_step(
                f"{namespace}__media",
                "c",
                {},
            ),
            Delta(content="Done."),
        ]
    )
    send(chat_session.id, user, direct, "Run it.", code_mode=False)
    program = ChatLLM(
        [
            code_step(
                OPENAI_CODE_MODE,
                "code",
                f"media = await tools.{namespace}__media()\n"
                "print(len(media['content']))\n",
            ),
            Delta(content="Ok."),
        ]
    )
    send(chat_session.id, user, program, "Run it in code.")
    assert "Output:\n6" in last_tool_text(program, "code")
    detail = get_chat_session(
        session_id=chat_session.id, user=user, db_session=db_session
    )
    file_ids = [
        file.file_id
        for turn in detail.packets
        for packet in turn
        if isinstance(packet.obj, CustomToolDelta)
        for file in packet.obj.files or []
    ]
    # Three media blocks for each of the two calls.
    assert len(file_ids) == 6
    if in_closing:
        _move_calls_to_the_closing_window(db_session, chat_session.id)

    delete_chat_session(user.id, chat_session.id, db_session, hard_delete=True)

    db_session.expire_all()
    assert [
        file_id
        for file_id in file_ids
        if get_filerecord_by_file_id_optional(file_id, db_session) is not None
    ] == []


def _move_calls_to_the_closing_window(
    db_session: Session, chat_session_id: UUID
) -> None:
    """Saves the code mode call as one that ended after the cell's last
    observation, in its closing record."""
    (row,) = [
        row
        for row in db_session.query(ToolCall).filter(
            ToolCall.chat_session_id == chat_session_id
        )
        if row.result is not None
        and isinstance(row.result.details, CodeModeExecutionResult)
    ]
    result = row.result
    if result is None or not isinstance(result.details, CodeModeExecutionResult):
        raise AssertionError("Bug: the filter keeps only code mode results")
    details = result.details
    row.result = result.model_copy(
        update={
            "details": details.model_copy(
                update={
                    "calls": [],
                    "closing": CellClosing(
                        reason="response_ended",
                        status="completed",
                        calls=details.calls,
                    ),
                }
            )
        }
    )
    db_session.commit()
