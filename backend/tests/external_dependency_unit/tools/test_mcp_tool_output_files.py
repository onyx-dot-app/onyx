"""Files that MCP tools return, through chat against a real server: the model
reads the name, type and ID of each file and the text of text files, read_file
reads a tool file in the same turn, after an approval wait and in a later
turn, and only a file stamped with the chat's session, or published by the
chat, counts as the chat's.
Each request gives a model that takes images the images that tools returned,
and gives any other model a marker in their place; a code mode program gives
only the images that it shows with image(). At the end of the turn the
files become files of the answer, also the files of subagent calls, so later
turns find them; an incognito turn keeps none, and a chat delete deletes them
but not a file that another chat lists."""

import base64
import json
import re
from collections.abc import Callable, Generator, Sequence
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.chat.chat_utils import create_chat_session_from_request
from onyx.chat.execution import chat_turn_work
from onyx.chat.files import chat_session_stored_file_ids
from onyx.chat.incognito import delete_incognito_generated_files
from onyx.chat.incognito_context import (
    load_incognito_context,
    teardown_incognito_session,
)
from onyx.chat.process_message import handle_stream_message_objects
from onyx.chat.tool_images import NOT_SUPPORTED, _prepared_image
from onyx.configs.constants import FileOrigin, MessageType
from onyx.db.chat import (
    add_chats_to_session_from_slack_thread,
    delete_messages_and_files_from_chat_session,
    get_chat_session_file_descriptors,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IncognitoRecordMode, IntegrationActionPolicyValue
from onyx.db.file_record import get_incognito_file_ids
from onyx.db.models import (
    ApprovalRequest,
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    FileRecord,
    Integration,
    Persona,
    User,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.models import ChatFileType, FileDescriptor
from onyx.file_store.utils import (
    load_chat_file_by_id,
    save_chat_output_file,
    save_files,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import ChatCompletionMessage, ToolMessage, UserMessage
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    Delta,
    ResponseFunctionCall,
)
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    ImageContentPart,
    TextContent,
    TextContentPart,
    ToolCall,
    ToolResultMessage,
)
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.features.mcp.models import ONYX_MCP_META_KEY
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
from onyx.tools.constants import SPAWN_AGENT_TOOL_NAME, WAIT_AGENT_TOOL_NAME
from onyx.tools.models import ToolCallException, ToolOptions
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.file_reader.file_reader_tool import FileReaderTool
from onyx.tools.tool_implementations.mcp.results import (
    IMAGE_NOTE,
    MAX_MCP_IMAGE_SIDE_PX,
    MAX_MCP_INLINE_TEXT_CHARS,
)
from onyx.tools.tool_name import model_tool_name
from tests.external_dependency_unit.answer.stream_test_utils import final_answer
from tests.external_dependency_unit.chat.test_wait_agent import (
    ScriptedLLM as WaitAgentLLM,
)
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    Step,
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
    stored_action_id,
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


def _png(color: str, size: tuple[int, int] = (8, 8)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


RED = _png("red")
BLUE = _png("blue")
# Wider than the model gets it.
WIDE = _png("green", (MAX_MCP_IMAGE_SIDE_PX * 2, 10))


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
    "red": {"content": [{"type": "image", "mimeType": "image/png", "data": _b64(RED)}]},
    "blue": {
        "content": [
            {"type": "text", "text": "A blue square."},
            _blob("file:///blue.png", "image/png", BLUE),
        ]
    },
    "wide": {
        "content": [{"type": "image", "mimeType": "image/png", "data": _b64(WIDE)}]
    },
    "invalid": {
        "content": [{"type": "image", "mimeType": "image/png", "data": _b64(PNG)}]
    },
    "send": {"content": [{"type": "text", "text": "Sent."}]},
}


# The params of each call that the test server gets.
CALLS: list[dict[str, Any]] = []


@pytest.fixture(scope="module")
def server_url() -> Generator[str, None, None]:
    with serve_asgi(raw_results_app(RESULTS, calls=CALLS)) as base:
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
        integration, server = make_mcp_integration(
            db_session,
            server_url=server_url,
            name="files",
            tools=list(RESULTS),
            input_schema={"type": "object"},
        )
        server.sends_chat_file_ids = True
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
                stored_action_id(
                    db_session, integration.id, name, mcp_server_id=server.id
                ),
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
        return model_tool_name("files", name)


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
    for entry in media[2:-1]:
        assert "not shown to you" in entry["note"]
    # The note of an image is the same for any model.
    assert media[-1]["note"] == IMAGE_NOTE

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


def _send_through_an_approval(
    chat: ToolChat,
    user: User,
    llm: ChatLLM,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Send `message`, which stops at one approval request, approve it, and
    wait for the resumed turn."""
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
                message=message,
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

    _send_through_an_approval(chat, user, llm, "Send the sales.", monkeypatch)

    assert len(llm.requests) == 4
    assert "north,7" in tool_text(llm.requests[-1]["prompt"], "c3")


def _published_file(db_session: Session, chat_session_id: UUID, user: User) -> str:
    """A file that the chat published, before the turn's message lists it."""
    file_id = get_default_file_store().save_file(
        content=BytesIO(b"published"),
        display_name="report.md",
        file_origin=FileOrigin.CHAT_ARTIFACT,
        file_type="text/markdown",
    )
    artifact = ChatArtifact(
        chat_session_id=chat_session_id, user_id=user.id, path=f"/w/{file_id}.md"
    )
    db_session.add(artifact)
    db_session.flush()
    db_session.add(
        ChatArtifactVersion(artifact_id=artifact.id, version=1, file_id=file_id)
    )
    db_session.commit()
    return file_id


def test_only_a_file_stamped_with_or_published_by_the_chat_counts_as_the_chats(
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
    published = _published_file(db_session, chat.chat_session_id, owner)
    published_by_other = _published_file(db_session, other.chat_session_id, owner)
    without_artifact = get_default_file_store().save_file(
        content=BytesIO(b"no artifact"),
        display_name="draft.md",
        file_origin=FileOrigin.CHAT_ARTIFACT,
        file_type="text/markdown",
    )
    request = MagicMock(headers={})

    for file_id in (own, published):
        record = _chat_session_file_record(
            chat.chat_session_id, file_id, owner, request, db_session
        )
        assert record.file_id == file_id
    for file_id in (
        of_other_chat,
        unstamped,
        published_by_other,
        without_artifact,
    ):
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
    for file_id in (own, published):
        assert str(reader._validate_file_id(file_id)) == file_id
    for file_id in (
        of_other_chat,
        unstamped,
        published_by_other,
        without_artifact,
    ):
        with pytest.raises(ToolCallException):
            reader._validate_file_id(file_id)


class ImageLLM(ChatLLM):
    """A scripted model that takes image input, or not."""

    def __init__(
        self, steps: Sequence[Step], *, images: bool, provider: str = "openai"
    ) -> None:
        super().__init__(steps)
        self.images = images
        self.provider = provider

    @property
    def config(self) -> LLMConfig:
        return super().config.model_copy(
            update={"supports_images": self.images, "model_provider": self.provider}
        )


@pytest.fixture(autouse=True)
def fresh_tool_images() -> Generator[None, None, None]:
    """Each test prepares its tool images again, with its own limits."""
    _prepared_image.cache_clear()
    yield
    _prepared_image.cache_clear()


def _parallel_step(*calls: tuple[str, str]) -> Delta:
    return Delta(
        tool_calls=[
            ChatCompletionDeltaToolCall(
                id=call_id,
                index=index,
                function=ResponseFunctionCall(name=name, arguments="{}"),
            )
            for index, (name, call_id) in enumerate(calls)
        ]
    )


def _after_results(
    prompt: Sequence[ChatCompletionMessage], call_id: str
) -> list[TextContentPart | ImageContentPart]:
    """The content of the message right after the tool result of `call_id`,
    which must be the image message of its step."""
    [index] = [
        index
        for index, message in enumerate(prompt)
        if isinstance(message, ToolMessage) and message.tool_call_id == call_id
    ]
    message = prompt[index + 1]
    assert isinstance(message, UserMessage)
    assert isinstance(message.content, list)
    return list(message.content)


_COLORS = {(255, 0, 0): "red", (0, 0, 255): "blue", (0, 128, 0): "green"}


def _colors(parts: Sequence[TextContentPart | ImageContentPart]) -> list[str]:
    """The color of each image part, by the nearest known color."""
    colors = []
    for part in parts:
        if not isinstance(part, ImageContentPart):
            continue
        data = base64.b64decode(part.image_url.url.split(",", 1)[1])
        with Image.open(BytesIO(data)) as image:
            pixel = tuple(image.convert("RGB").tobytes()[:3])
        colors.append(
            min(
                _COLORS.items(),
                key=lambda item: sum(
                    abs(a - b) for a, b in zip(item[0], pixel, strict=True)
                ),
            )[1]
        )
    return colors


def _texts(parts: Sequence[TextContentPart | ImageContentPart]) -> list[str]:
    return [part.text for part in parts if isinstance(part, TextContentPart)]


def test_a_vision_model_sees_the_images_of_parallel_calls_after_all_results(
    make_test_user: MakeTestUser, make_chat: Callable[..., ToolChat]
) -> None:
    user = make_test_user("tool-images-parallel")
    chat = make_chat(user)
    llm = ImageLLM(
        [
            _parallel_step(
                (chat.tool("red"), "c1"),
                (chat.tool("blue"), "c2"),
                (chat.tool("wide"), "c3"),
            ),
            Delta(content="Red, blue and green."),
        ],
        images=True,
    )

    send(chat.chat_session_id, user, llm, "Get the images.", code_mode=False)

    prompt = llm.requests[1]["prompt"]
    # Every result stays, and the images come after the last one.
    assert _media(prompt, "c1")[0]["note"] == IMAGE_NOTE
    assert "A blue square." in tool_text(prompt, "c2")
    assert _media(prompt, "c3")[0]["note"] == IMAGE_NOTE
    parts = _after_results(prompt, "c3")
    assert _colors(parts) == ["red", "blue", "green"]
    # The wide image is shrunk to the side limit.
    wide = [part for part in parts if isinstance(part, ImageContentPart)][-1]
    data = base64.b64decode(wide.image_url.url.split(",", 1)[1])
    with Image.open(BytesIO(data)) as decoded:
        assert max(decoded.size) == MAX_MCP_IMAGE_SIDE_PX
    first, second, _third = _texts(parts)
    assert chat.tool("red") in first
    assert _file_id(prompt, "c1", "red-1.png") in first
    assert "not a message from the user" in first
    assert chat.tool("blue") in second
    assert _file_id(prompt, "c2", "blue.png") in second


def test_a_text_only_model_gets_a_marker_for_each_image(
    make_test_user: MakeTestUser, make_chat: Callable[..., ToolChat]
) -> None:
    user = make_test_user("tool-images-text-only")
    chat = make_chat(user)
    llm = ImageLLM(
        [tool_step(chat.tool("red"), "c1", {}), Delta(content="I cannot see it.")],
        images=False,
    )

    parts = send(chat.chat_session_id, user, llm, "What color?", code_mode=False)

    assert final_answer(parts) == "I cannot see it."
    prompt = llm.requests[1]["prompt"]
    content = _after_results(prompt, "c1")
    assert _colors(content) == []
    [marker] = _texts(content)
    assert chat.tool("red") in marker
    assert _file_id(prompt, "c1", "red-1.png") in marker
    assert "not the user" in marker
    assert NOT_SUPPORTED in marker


def test_each_request_follows_its_own_model_after_a_switch(
    make_test_user: MakeTestUser, make_chat: Callable[..., ToolChat]
) -> None:
    user = make_test_user("tool-images-switch")
    chat = make_chat(user)
    vision = ImageLLM(
        [tool_step(chat.tool("red"), "c1", {}), Delta(content="Red.")], images=True
    )
    send(chat.chat_session_id, user, vision, "What color?", code_mode=False)
    assert _colors(_after_results(vision.requests[1]["prompt"], "c1")) == ["red"]

    # The replay of the earlier turn builds the image for each new model.
    text_only = ImageLLM([Delta(content="Red, I said.")], images=False)
    send(chat.chat_session_id, user, text_only, "Again?", code_mode=False)
    replayed = _after_results(text_only.requests[0]["prompt"], "c1")
    assert _colors(replayed) == []
    assert NOT_SUPPORTED in _texts(replayed)[0]

    vision_again = ImageLLM([Delta(content="Still red.")], images=True)
    send(chat.chat_session_id, user, vision_again, "And now?", code_mode=False)
    replayed = _after_results(vision_again.requests[0]["prompt"], "c1")
    assert _colors(replayed) == ["red"]


def test_a_large_or_invalid_image_gets_a_marker_and_the_chat_goes_on(
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_test_user("tool-images-limits")
    chat = make_chat(user)
    # The wide image is over the limit; the blue one is not.
    monkeypatch.setattr("onyx.chat.tool_images.MAX_MCP_IMAGE_BYTES", len(WIDE) - 1)
    assert len(BLUE) < len(WIDE)
    first = ImageLLM(
        [
            _parallel_step(
                (chat.tool("wide"), "c1"),
                (chat.tool("invalid"), "c2"),
                (chat.tool("blue"), "c3"),
            ),
            Delta(content="Done."),
        ],
        images=True,
    )

    parts = send(chat.chat_session_id, user, first, "Get them.", code_mode=False)

    assert final_answer(parts) == "Done."
    content = _after_results(first.requests[1]["prompt"], "c3")
    too_large, invalid, blue_label = _texts(content)
    assert "larger than" in too_large
    assert "not a valid image" in invalid
    assert chat.tool("blue") in blue_label
    assert _colors(content) == ["blue"]

    second = ImageLLM([Delta(content="Still here.")], images=True)
    parts = send(chat.chat_session_id, user, second, "Next.", code_mode=False)
    assert final_answer(parts) == "Still here."
    replayed = _texts(_after_results(second.requests[0]["prompt"], "c3"))
    assert replayed[:2] == [too_large, invalid]


def _in_result(
    prompt: Sequence[ChatCompletionMessage], call_id: str
) -> list[TextContentPart | ImageContentPart]:
    """The parts after the text of the tool result of `call_id`, on a route
    that takes images in a tool result."""
    [message] = [
        message
        for message in prompt
        if isinstance(message, ToolMessage) and message.tool_call_id == call_id
    ]
    assert isinstance(message.content, list)
    return list(message.content[1:])


def test_a_request_leaves_out_the_oldest_images_in_groups_on_any_provider(
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_test_user("tool-images-cap")
    chat = make_chat(user)
    monkeypatch.setattr("onyx.chat.tool_images.MAX_MCP_IMAGES_PER_REQUEST", 2)
    monkeypatch.setattr("onyx.chat.tool_images.MCP_IMAGE_EVICTION_STEP", 2)
    llm = ImageLLM(
        [
            tool_step(chat.tool("red"), "c1", {}),
            tool_step(chat.tool("blue"), "c2", {}),
            tool_step(chat.tool("red"), "c3", {}),
            Delta(content="Done."),
        ],
        images=True,
        provider="anthropic",
    )

    send(chat.chat_session_id, user, llm, "Get three.", code_mode=False)

    # Two images fit, so the request before the third result sends both.
    second = llm.requests[2]["prompt"]
    assert _colors(_in_result(second, "c1")) == ["red"]
    assert _colors(_in_result(second, "c2")) == ["blue"]
    # One image over the cap leaves out a whole group of two.
    prompt = llm.requests[-1]["prompt"]
    for call_id in ("c1", "c2"):
        oldest = _in_result(prompt, call_id)
        assert _colors(oldest) == []
        assert "at most 2 tool images" in _texts(oldest)[0]
    assert _colors(_in_result(prompt, "c3")) == ["red"]


def test_a_program_gives_the_model_only_the_images_that_it_shows(
    make_test_user: MakeTestUser, make_chat: Callable[..., ToolChat]
) -> None:
    user = make_test_user("tool-images-code-mode")
    chat = make_chat(user)
    llm = ImageLLM(
        [
            code_step(
                OPENAI_CODE_MODE,
                "c1",
                f"await tools.{chat.tool('red')}()\n"
                f"blue = await tools.{chat.tool('blue')}()\n"
                "print('shown', await image(blue['content'][1]['fileId']))\n",
            ),
            Delta(content="Blue."),
        ],
        images=True,
    )

    send(chat.chat_session_id, user, llm, "Get both.", code_mode=True)

    prompt = llm.requests[1]["prompt"]
    parts = _after_results(prompt, "c1")
    assert _colors(parts) == ["blue"]
    [label] = _texts(parts)
    [shown] = re.findall(r"shown (\S+)", tool_text(prompt, "c1"))
    assert shown in label


def test_a_program_shows_a_generated_image_and_not_another_chats_image(
    make_test_user: MakeTestUser, make_chat: Callable[..., ToolChat]
) -> None:
    user = make_test_user("tool-images-generated")
    chat = make_chat(user)
    other = make_chat(make_test_user("tool-images-other-user"))
    # Saved as image generation saves its images.
    [generated] = save_files([_b64(RED)], chat.chat_session_id)
    [elsewhere] = save_files([_b64(BLUE)], other.chat_session_id)
    llm = ImageLLM(
        [
            code_step(
                OPENAI_CODE_MODE,
                "c1",
                f"await image({generated!r})\n"
                f"try:\n    await image({elsewhere!r})\n"
                "except ValueError as error:\n    print(error)\n",
            ),
            Delta(content="Red."),
        ],
        images=False,
    )

    send(chat.chat_session_id, user, llm, "Check the image.", code_mode=True)

    prompt = llm.requests[1]["prompt"]
    assert f"No file of this chat has the reference {elsewhere!r}" in tool_text(
        prompt, "c1"
    )
    [marker] = _texts(_after_results(prompt, "c1"))
    assert generated in marker and NOT_SUPPORTED in marker


def test_the_images_stay_after_an_approval_wait(
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_test_user("tool-images-approval")
    chat = make_chat(user, ask=["send"])
    llm = ImageLLM(
        [
            tool_step(chat.tool("red"), "c1", {}),
            tool_step(chat.tool("send"), "c2", {}),
            Delta(content="Sent the red one."),
        ],
        images=True,
    )

    _send_through_an_approval(chat, user, llm, "Send the red one.", monkeypatch)

    assert len(llm.requests) == 3
    # The resumed turn builds the image of the step before the wait again.
    assert _colors(_after_results(llm.requests[-1]["prompt"], "c1")) == ["red"]


def _answer_files(db_session: Session, chat_session_id: UUID) -> list[FileDescriptor]:
    """The files of the chat's newest answer."""
    db_session.expire_all()
    answer = db_session.scalars(
        select(ChatMessage)
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
        .order_by(ChatMessage.id.desc())
        .limit(1)
    ).one()
    return list(answer.files or [])


def _not_tool_results(prompt: Sequence[ChatCompletionMessage]) -> str:
    return "\n".join(
        str(message.content)
        for message in prompt
        if not isinstance(message, ToolMessage)
    )


def test_tool_files_are_files_of_the_answer_in_later_turns(
    db_session: Session,
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
) -> None:
    user = make_test_user("tool-files-persist")
    chat = make_chat(user)
    first = ImageLLM(
        [
            tool_step(chat.tool("csv"), "c1", {}),
            tool_step(chat.tool("red"), "c2", {}),
            Delta(content="Done."),
        ],
        images=True,
    )
    send(
        chat.chat_session_id,
        user,
        first,
        "Get the sales and the image.",
        code_mode=False,
    )
    csv_id = _file_id(first.requests[-1]["prompt"], "c1", "sales.csv")
    red_id = _file_id(first.requests[-1]["prompt"], "c2", "red-1.png")

    assert _answer_files(db_session, chat.chat_session_id) == [
        FileDescriptor(
            id=csv_id, type=ChatFileType.TABULAR, name="sales.csv", tool_output=True
        ),
        FileDescriptor(
            id=red_id, type=ChatFileType.IMAGE, name="red-1.png", tool_output=True
        ),
    ]

    CALLS.clear()
    second = ImageLLM(
        [
            tool_step(FileReaderTool.NAME, "c3", {"file_id": csv_id}),
            tool_step(chat.tool("send"), "c4", {}),
            Delta(content="Red, and north sold 7."),
        ],
        images=True,
    )
    send(chat.chat_session_id, user, second, "What do they show?", code_mode=False)

    prompt = second.requests[0]["prompt"]
    # The reminder of the new files names both as tool files.
    context = _not_tool_results(prompt)
    assert f'- {csv_id}: "sales.csv" (tool)' in context
    assert f'- {red_id}: "red-1.png" (tool)' in context
    # A tool file never comes back as an attachment: its text is only in
    # the results.
    assert "north,7" not in context
    # The replay builds the same image.
    assert _colors(_after_results(prompt, "c2")) == ["red"]
    assert "north,7" in tool_text(second.requests[-1]["prompt"], "c3")
    # A server with sends_chat_file_ids gets both files as the chat's.
    [call] = CALLS
    sent = {
        file["file_id"]: file["source"]
        for file in call["_meta"][ONYX_MCP_META_KEY]["files"]
    }
    assert sent == {csv_id: "tool", red_id: "tool"}
    # The session file endpoint serves them as files of the chat's messages.
    chat_session = db_session.get_one(ChatSession, chat.chat_session_id)
    assert {csv_id, red_id} <= chat_session_stored_file_ids(
        chat_session, db_session, attachments_only=True
    )


def test_a_subagent_tool_file_reaches_the_parent_now_and_later(
    db_session: Session,
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_test_user("tool-files-subagent")
    chat = make_chat(user)
    found: list[str] = []
    read: list[str] = []

    def generate(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        texts = [message.text for message in request.messages]
        results = [
            message.text
            for message in request.messages
            if isinstance(message, ToolResultMessage)
        ]
        if "Task helper" in texts:
            if not results:
                return AssistantMessage(
                    content=[
                        ToolCall(id="child-csv", name=chat.tool("csv"), arguments={})
                    ]
                )
            [entry] = json.loads(results[-1])["media"]
            found.append(entry["file_id"])
            return AssistantMessage(content=[TextContent(text=f"FILE={found[0]}")])
        if not results:
            return AssistantMessage(
                content=[
                    ToolCall(
                        id="spawn",
                        name=SPAWN_AGENT_TOOL_NAME,
                        arguments={"task_name": "helper", "message": "Task helper"},
                    )
                ]
            )
        if not any("FILE=" in text for text in texts):
            return AssistantMessage(
                content=[
                    ToolCall(
                        id=f"wait-{len(results)}",
                        name=WAIT_AGENT_TOOL_NAME,
                        arguments={},
                    )
                ]
            )
        if not read:
            read.append(found[0])
            return AssistantMessage(
                content=[
                    ToolCall(
                        id="read",
                        name=FileReaderTool.NAME,
                        arguments={"file_id": found[0]},
                    )
                ]
            )
        read.append(results[-1])
        return AssistantMessage(content=[TextContent(text="Done.")])

    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", False)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona",
        lambda **_kwargs: WaitAgentLLM(generate),
    )
    monkeypatch.setattr(
        "onyx.server.features.mcp.ssrf.get_security_settings",
        lambda: MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
    )
    for _part in handle_stream_message_objects(
        new_msg_req=SendMessageRequest(
            message="Ask a helper for the sales.",
            chat_session_id=chat.chat_session_id,
            accepts_follow_ups=True,
        ),
        user=user,
    ):
        pass
    assert chat_turn_work.wait_idle(timeout=60)

    # The parent read the subagent's file in the same turn.
    [file_id] = found
    assert "north,7" in read[-1]
    # The subagent's session is its own; a response of the chat lists it.
    db_session.expire_all()
    assert FileDescriptor(
        id=file_id, type=ChatFileType.TABULAR, name="sales.csv", tool_output=True
    ) in get_chat_session_file_descriptors(chat.chat_session_id, db_session)

    later = ChatLLM(
        [
            tool_step(FileReaderTool.NAME, "c1", {"file_id": file_id}),
            Delta(content="Done."),
        ]
    )
    send(
        chat.chat_session_id,
        user,
        later,
        "Read it again.",
        code_mode=False,
        tool_options=ToolOptions(allowed=[]),
    )
    assert f"- {file_id}: sales.csv (tool)" in _not_tool_results(
        later.requests[0]["prompt"]
    )
    assert "north,7" in tool_text(later.requests[-1]["prompt"], "c1")


def test_an_incognito_turn_keeps_no_tool_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
) -> None:
    user = make_test_user("tool-files-incognito")
    chat = make_chat(user)
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == chat.chat_session_id)
        .values(incognito_record_mode=IncognitoRecordMode.USAGE_ONLY)
    )
    db_session.commit()
    try:
        llm = ChatLLM([tool_step(chat.tool("files"), "c1", {}), Delta(content="Done.")])
        parts = send(chat.chat_session_id, user, llm, "Get the files.", code_mode=False)
        assert final_answer(parts) == "Done."
        [delta] = [
            part.obj
            for part in parts
            if isinstance(part, Packet) and isinstance(part.obj, CustomToolDelta)
        ]
        assert delta.files
        file_ids = [file.file_id for file in delta.files]

        assert _answer_files(db_session, chat.chat_session_id) == []
        history = load_incognito_context(chat.chat_session_id)
        assert history.messages
        assert len(history.model_dump_json()) < 1024 * 1024
        assert sorted(
            get_incognito_file_ids(str(chat.chat_session_id), db_session)
        ) == sorted(file_ids)

        # Session end deletes the files.
        assert delete_incognito_generated_files(chat.chat_session_id)
        db_session.expire_all()
        assert (
            db_session.scalars(
                select(FileRecord).where(FileRecord.file_id.in_(file_ids))
            ).all()
            == []
        )
    finally:
        teardown_incognito_session(chat.chat_session_id)


def test_a_chat_delete_keeps_a_tool_file_that_another_chat_lists(
    db_session: Session,
    make_test_user: MakeTestUser,
    make_chat: Callable[..., ToolChat],
) -> None:
    user = make_test_user("tool-files-delete")
    chat = make_chat(user)
    llm = ChatLLM([tool_step(chat.tool("csv"), "c1", {}), Delta(content="Done.")])
    send(chat.chat_session_id, user, llm, "Get the sales.", code_mode=False)
    file_id = _file_id(llm.requests[-1]["prompt"], "c1", "sales.csv")
    copy = make_chat(user)
    add_chats_to_session_from_slack_thread(
        db_session, chat.chat_session_id, copy.chat_session_id
    )

    delete_messages_and_files_from_chat_session(copy.chat_session_id, db_session)

    assert load_chat_file_by_id(file_id).content == CSV.encode()
    delete_messages_and_files_from_chat_session(chat.chat_session_id, db_session)
    db_session.expire_all()
    assert db_session.get(FileRecord, file_id) is None
