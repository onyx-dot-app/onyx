"""Files that MCP tools return, through chat against a real server: the model
reads the name, type and ID of each file and the text of text files, read_file
reads a tool file in the same turn, after an approval wait and in a later
turn, and only a file stamped with the chat's session counts as the chat's."""

import base64
import json
from collections.abc import Callable, Generator, Sequence
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.chat.chat_utils import create_chat_session_from_request
from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import handle_stream_message_objects
from onyx.configs.constants import FileOrigin
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationActionPolicyValue
from onyx.db.models import ApprovalRequest, Integration, Persona, User
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.models import ChatFileType
from onyx.file_store.utils import load_chat_file_by_id, save_chat_output_file
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.model_response import Delta
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.query_and_chat.chat_backend import (
    _chat_session_file_record,
    decide_approval,
)
from onyx.server.query_and_chat.models import (
    ChatApprovalDecisionRequest,
    ChatSessionCreationRequest,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    CustomToolDelta,
    OverallStop,
    Packet,
)
from onyx.server.security.models import SSRFProtectionLevel
from onyx.tools.models import ToolCallException, ToolOptions
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.file_reader.file_reader_tool import FileReaderTool
from onyx.tools.tool_implementations.mcp.results import MAX_MCP_INLINE_TEXT_CHARS
from onyx.tools.tool_name import normalize_external_tool_name
from tests.external_dependency_unit.answer.stream_test_utils import final_answer
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    code_step,
    send,
    tool_step,
    tool_text,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    link_persona,
    make_mcp_integration,
    set_policy,
)
from tests.external_dependency_unit.mcp_test_servers import (
    raw_results_app,
    serve_asgi,
)

CSV = "region,sales\nnorth,7\nsouth,9\n"
# Longer than the inline limit, so the model reads its start in the result.
LOG = "".join(f"line {n}\n" for n in range(MAX_MCP_INLINE_TEXT_CHARS // 4))
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "
BLOB = bytes(range(256))
PNG = b"\x89PNG\r\n\x1a\ntest image"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _blob(uri: str, mime_type: str, data: bytes) -> dict[str, Any]:
    return {
        "type": "resource",
        "resource": {"uri": uri, "mimeType": mime_type, "blob": _b64(data)},
    }


RESULTS: dict[str, dict[str, Any]] = {
    "files": {
        "content": [
            {"type": "text", "text": "Here are the files."},
            _blob("file:///sales.csv", "text/csv", CSV.encode()),
            _blob("file:///run.log", "text/plain; charset=utf-8", LOG.encode()),
            {"type": "audio", "mimeType": "audio/wav", "data": _b64(WAV)},
            _blob("file:///data.bin", "application/x-unknown", BLOB),
            {
                "type": "resource",
                "resource": {"uri": "file:///notes.txt", "text": "Sales rose."},
            },
            {"type": "image", "mimeType": "image/png", "data": _b64(PNG)},
        ]
    },
    "csv": {"content": [_blob("file:///sales.csv", "text/csv", CSV.encode())]},
    "send": {"content": [{"type": "text", "text": "Sent."}]},
}


@pytest.fixture(scope="module")
def server_url() -> Generator[str, None, None]:
    with serve_asgi(raw_results_app(RESULTS)) as base:
        yield f"{base}/mcp"


@pytest.fixture(autouse=True)
def vector_db_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployment with a vector DB, where the persona's read_file is not
    available."""
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.file_reader.file_reader_tool.DISABLE_VECTOR_DB",
        False,
    )


class ToolChat:
    """A user's chat with an agent whose only tools are the test server's.
    The agent does not list read_file."""

    def __init__(
        self, db_session: Session, user: User, server_url: str, ask: Sequence[str]
    ) -> None:
        self.user = user
        integration, _ = make_mcp_integration(
            db_session,
            server_url=server_url,
            name="files",
            tools=list(RESULTS),
            input_schema={"type": "object"},
        )
        self.integration: Integration = integration
        give_access(db_session, [integration])
        persona = Persona(
            name=f"Tool files {uuid4().hex[:8]}",
            description="Persona with MCP tools that return files",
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
        for name in RESULTS:
            set_policy(
                db_session,
                integration.id,
                name,
                IntegrationActionPolicyValue.ASK
                if name in ask
                else IntegrationActionPolicyValue.ALLOW,
            )
        db_session.commit()
        self.chat_session_id = create_chat_session_from_request(
            chat_session_request=ChatSessionCreationRequest(persona_id=persona.id),
            user=user,
            db_session=db_session,
        ).id

    def tool(self, name: str) -> str:
        return normalize_external_tool_name(
            f"mcp__{self.integration.id}__files__{name}"
        )


@pytest.fixture
def make_chat(
    db_session: Session, server_url: str
) -> Generator[Callable[..., ToolChat], None, None]:
    chats: list[ToolChat] = []

    def make(user: User, ask: Sequence[str] = ()) -> ToolChat:
        chat = ToolChat(db_session, user, server_url, ask)
        chats.append(chat)
        return chat

    yield make
    assert chat_turn_work.wait_idle(timeout=30)
    db_session.rollback()
    for chat in chats:
        delete_messages_and_files_from_chat_session(chat.chat_session_id, db_session)
    delete_integrations(db_session, [chat.integration.id for chat in chats])


def _media(prompt: Sequence[ChatCompletionMessage], call_id: str) -> list[Any]:
    return json.loads(tool_text(prompt, call_id))["media"]


def _file_id(prompt: Sequence[ChatCompletionMessage], call_id: str, name: str) -> str:
    """The ID that the model read for the file `name` in a call's result."""
    [file_id] = [
        entry["file_id"]
        for entry in _media(prompt, call_id)
        if isinstance(entry, dict) and entry["name"] == name
    ]
    return file_id


def _read_file(
    call_id: str, file_of: Callable[[Sequence[ChatCompletionMessage]], str], **args: Any
) -> Callable[[list[ChatCompletionMessage]], Delta]:
    """A step that calls read_file for the file that `file_of` finds."""
    return lambda prompt: tool_step(
        FileReaderTool.NAME, call_id, {"file_id": file_of(prompt), **args}
    )


def test_the_model_reads_text_files_and_the_id_of_every_file(
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
) -> None:
    user = make_test_user("tool-files-view")
    chat = make_chat(user)
    llm = ChatLLM([tool_step(chat.tool("files"), "c1", {}), Delta(content="Done.")])

    parts = send(chat.chat_session_id, user, llm, "Get the files.", code_mode=False)

    assert final_answer(parts) == "Done."
    [delta] = [
        part.obj
        for part in parts
        if isinstance(part, Packet) and isinstance(part.obj, CustomToolDelta)
    ]
    assert delta.files is not None
    csv, log, wav, blob, png = delta.files
    view = json.loads(tool_text(llm.requests[-1]["prompt"], "c1"))
    assert view["tool_result"] == (
        "Here are the files.\n\n[resource file:///notes.txt]\nSales rose."
    )
    media = view["media"]
    # Every file gives its name, type and ID.
    assert [(e["name"], e["mime_type"], e["file_id"]) for e in media] == [
        (f.name, f.mime_type, f.file_id) for f in delta.files
    ]
    assert media[0]["text"] == CSV
    # The text files of one result share the inline limit.
    shown = MAX_MCP_INLINE_TEXT_CHARS - len(CSV)
    assert media[1]["text"] == LOG[:shown]
    assert f"start_char={shown}" in media[1]["note"]
    for entry in media[2:]:
        assert "text" not in entry
        assert "not shown to you" in entry["note"]

    # Loading a tool file gives the type that saving gave: audio and unknown
    # types are never text.
    assert [
        load_chat_file_by_id(f.file_id).file_type for f in (csv, log, wav, blob, png)
    ] == [
        ChatFileType.TABULAR,
        ChatFileType.PLAIN_TEXT,
        ChatFileType.BINARY,
        ChatFileType.BINARY,
        ChatFileType.IMAGE,
    ]


def test_read_file_reads_a_tool_file_of_the_same_turn(
    make_test_user: MakeTestUser, make_chat: Callable[..., ToolChat]
) -> None:
    user = make_test_user("tool-files-same-turn")
    chat = make_chat(user)
    shown = MAX_MCP_INLINE_TEXT_CHARS - len(CSV)
    llm = ChatLLM(
        [
            tool_step(chat.tool("files"), "c1", {}),
            _read_file("c2", lambda p: _file_id(p, "c1", "run.log"), start_char=shown),
            _read_file("c3", lambda p: _file_id(p, "c1", "files-4.wav")),
            _read_file("c4", lambda p: _file_id(p, "c1", "data.bin")),
            Delta(content="Done."),
        ]
    )

    send(chat.chat_session_id, user, llm, "Read the log.", code_mode=False)

    prompt = llm.requests[-1]["prompt"]
    assert LOG[shown : shown + 1000] in tool_text(prompt, "c2")
    # Binary files are never decoded as text.
    assert "cannot be read as text" in tool_text(prompt, "c3")
    assert "cannot be read as text" in tool_text(prompt, "c4")


@pytest.mark.parametrize("code_mode", [False, True])
def test_read_file_reads_a_tool_file_in_a_later_turn_without_the_mcp_tool(
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
    code_mode: bool,
) -> None:
    user = make_test_user(f"tool-files-later-{code_mode}")
    chat = make_chat(user)
    # A program reads the saved file's ID from its content block.
    first = ChatLLM(
        [
            code_step(
                OPENAI_CODE_MODE,
                "c1",
                f"r = await tools.{chat.tool('csv')}()\n"
                "print('ID=' + r['content'][0]['fileId'])\n",
            )
            if code_mode
            else tool_step(chat.tool("csv"), "c1", {}),
            Delta(content="Done."),
        ]
    )
    send(chat.chat_session_id, user, first, "Get the sales.", code_mode=code_mode)
    output = tool_text(first.requests[-1]["prompt"], "c1")
    file_id = (
        output.split("ID=", 1)[1].split()[0]
        if code_mode
        else _file_id(first.requests[-1]["prompt"], "c1", "sales.csv")
    )
    second = ChatLLM(
        [
            tool_step(FileReaderTool.NAME, "c2", {"file_id": file_id}),
            Delta(content="Done."),
        ]
    )

    # The next turn offers no tool of the agent.
    send(
        chat.chat_session_id,
        user,
        second,
        "Read it again.",
        code_mode=False,
        tool_options=ToolOptions(allowed=[]),
    )

    offered = {tool["function"]["name"] for tool in second.requests[0]["tools"]}
    assert FileReaderTool.NAME in offered
    assert chat.tool("csv") not in offered
    assert "north,7" in tool_text(second.requests[-1]["prompt"], "c2")


def test_read_file_reads_a_tool_file_after_an_approval_wait(
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_test_user("tool-files-approval")
    chat = make_chat(user, ask=["send"])
    llm = ChatLLM(
        [
            tool_step(chat.tool("csv"), "c1", {}),
            tool_step(chat.tool("send"), "c2", {}),
            # The turn resumes in a new setup after the approval.
            _read_file("c3", lambda p: _file_id(p, "c1", "sales.csv")),
            Delta(content="Done."),
        ]
    )
    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", False)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    monkeypatch.setattr(
        "onyx.server.features.mcp.ssrf.get_security_settings",
        lambda: MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
    )

    stops = [
        packet.obj
        for packet in handle_stream_message_objects(
            new_msg_req=SendMessageRequest(
                message="Send the sales.",
                chat_session_id=chat.chat_session_id,
                stream=True,
            ),
            user=user,
        )
        if isinstance(packet, Packet) and isinstance(packet.obj, OverallStop)
    ]
    assert [stop.stop_reason for stop in stops] == [AWAITING_USER]
    with get_session_with_current_tenant() as session:
        [approval] = session.scalars(
            select(ApprovalRequest).where(
                ApprovalRequest.chat_session_id == chat.chat_session_id
            )
        ).all()
        decide_approval(
            approval_id=approval.id,
            body=ChatApprovalDecisionRequest(decision=ApprovalChoice.APPROVE_ONCE),
            request=Request({"type": "http", "headers": []}),
            user=user,
            db_session=session,
        )
    assert chat_turn_work.wait_idle(timeout=60)

    assert len(llm.requests) == 4
    assert "north,7" in tool_text(llm.requests[-1]["prompt"], "c3")


def test_only_a_file_stamped_with_the_chat_counts_as_the_chats(
    db_session: Session,
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
) -> None:
    owner = make_test_user("tool-files-stamp")
    chat = make_chat(owner)
    other = make_chat(owner)
    own = save_chat_output_file(
        b"own",
        display_name="own.txt",
        file_type="text/plain",
        chat_session_id=chat.chat_session_id,
    )
    of_other_chat = save_chat_output_file(
        b"other",
        display_name="other.txt",
        file_type="text/plain",
        chat_session_id=other.chat_session_id,
    )
    unstamped = get_default_file_store().save_file(
        content=BytesIO(b"open"),
        display_name="open.txt",
        file_origin=FileOrigin.CHAT_IMAGE_GEN,
        file_type="text/plain",
    )
    request = MagicMock(headers={})

    record = _chat_session_file_record(
        chat.chat_session_id, own, owner, request, db_session
    )
    assert record.file_id == own
    for file_id in (of_other_chat, unstamped):
        with pytest.raises(OnyxError):
            _chat_session_file_record(
                chat.chat_session_id, file_id, owner, request, db_session
            )

    reader = FileReaderTool(
        tool_id=0,
        user_file_ids=[],
        chat_file_ids=[],
        chat_session_id=chat.chat_session_id,
    )
    assert str(reader._validate_file_id(own)) == own
    for file_id in (of_other_chat, unstamped):
        with pytest.raises(ToolCallException):
            reader._validate_file_id(file_id)
