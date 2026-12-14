"""library_list, library_prepare_materialize and library_search against
FirecrackerHarnessSandbox with a fake host agent, Postgres and the file
store, and for search also OpenSearch and the model server: where a copy
lands, the cache, the conflict policies, refusals that never start the VM,
item errors, Stop, the write slots and tries, the chat file cleanup, what a
search finds, filters, sorts and pages, and chat turns through the chat flow
(the generic card, live and replayed, and the code mode group `library`).
Then the operations of
both tool families, and the text tools library_read and library_find: lines,
pages, versions, matching, refusals, the cached text and the result limit."""

import base64
import json
import threading
import time
from collections.abc import Callable, Generator, Sequence
from datetime import datetime, timedelta, timezone
from io import BytesIO
from itertools import product
from typing import IO, Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import openpyxl
import pytest
from botocore.exceptions import ClientError
from fastapi import Request
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel, JsonValue
from reportlab.pdfgen import canvas
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.agents.tools import ToolInvocation
from onyx.background.celery.tasks.chat_artifact_indexing.tasks import (
    process_single_chat_artifact,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.chat import process_message
from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import handle_stream_message_objects
from onyx.configs.constants import (
    DEFAULT_PERSONA_ID,
    FileOrigin,
    MessageType,
    OnyxRedisLocks,
)
from onyx.db import library as library_db
from onyx.db.chat import (
    create_chat_session,
    get_chat_published_files,
    get_user_published_files,
    save_chat_artifact,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    LibraryGrantPrincipal,
    LibraryItemKind,
    LibraryRole,
    ScheduledTaskRunStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.integration_policy import get_session_granted_builtin_actions
from onyx.db.library import (
    INDEX_PENDING,
    LibraryItemRef,
    delete_owned_library_items,
)
from onyx.db.models import (
    ApprovalRequest,
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    FileRecord,
    LibraryCheckout,
    LibraryFolder,
    LibraryGrant,
    ScheduledTask,
    User,
)
from onyx.db.sandbox import get_or_create_sandbox
from onyx.db.scheduled_task import create_scheduled_task, insert_run, mark_run_status
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.factory import build_opensearch_document_index
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing import extract_file_text
from onyx.file_store.constants import ARTIFACT_TEXT_MAX_FILE_BYTES
from onyx.file_store.file_store import (
    FileStore,
    S3BackedFileStore,
    get_default_file_store,
)
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.integrations.models import (
    LIBRARY_PUBLISH_ACTION,
    LIBRARY_WIDEN_ACTION,
    ApprovalMode,
)
from onyx.integrations.policy import action_always_asks
from onyx.library import commit
from onyx.library.models import (
    ArtifactAtPath,
    ArtifactById,
    ArtifactNotFound,
    KeptTitle,
    PublishedFile,
)
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import Delta
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ToolCall,
    ToolResult,
    ToolResultMessage,
)
from onyx.microvm.models import FileListing
from onyx.natural_language_processing.utils import HuggingFaceTokenizer, get_tokenizer
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.features.library import api as library_api
from onyx.server.features.sandbox import harness_factory
from onyx.server.features.sandbox.firecracker.harness_sandbox import (
    FirecrackerHarnessSandbox,
)
from onyx.server.features.sandbox.harness_base import (
    ARTIFACT_FILES_DIR,
    HarnessSandboxError,
    SessionFiles,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    session_workspace,
)
from onyx.server.query_and_chat import streaming_models as packets
from onyx.server.query_and_chat.chat_backend import (
    decide_approval,
    delete_chat_session_by_id,
)
from onyx.server.query_and_chat.models import (
    ChatApprovalDecisionRequest,
    SendMessageRequest,
)
from onyx.server.settings.store import load_settings
from onyx.tools.constants import SPAWN_AGENT_TOOL_NAME
from onyx.tools.models import (
    ToolCallException,
    ToolContext,
    ToolOptions,
)
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    OPENAI_CODE_MODE,
)
from onyx.tools.tool_implementations.sandbox import (
    artifact_operations,
    file_copies,
)
from onyx.tools.tool_implementations.sandbox.file_copies import TurnFileCopies
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_CURSOR,
    ARTIFACT_RESULT_MAX_CHARS,
    ARTIFACTS_CHAT_TITLE_MAX_CHARS,
    ARTIFACTS_PATH_MAX_CHARS,
    DELETE_OF_A_VERSION,
    LIBRARY_SEARCH_CHUNKS_PER_QUERY,
    ArtifactList,
    ArtifactPublished,
    ArtifactsFound,
    ArtifactsRead,
    DeleteOperation,
    FileUri,
    FoundText,
    LibraryFileTarget,
    LibraryListFilters,
    LibrarySearchResult,
    ManageLibraryArguments,
    ManageResult,
    ManageResults,
    MaterializedItems,
    PublishedFiles,
    PublishFileArgument,
    RenameOperation,
    RestoreVersionOperation,
    UpdateOperation,
    VmChatFile,
    artifact_url,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    ArtifactTool,
    LibraryCreateLibraryFileTool,
    LibraryFindTool,
    LibraryListTool,
    LibraryManageLibraryTool,
    LibraryPrepareMaterializeTool,
    LibraryReadTool,
    LibraryReplaceLibraryFileTool,
    LibrarySearchTool,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from tests.external_dependency_unit.chat.test_wait_agent import (
    ScriptedLLM as WaitAgentLLM,
)
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    code_step,
    last_tool_text,
    tool_step,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.microvm.conftest import (
    TENANT_ID,
    AddNode,
    Idle,
    NewFileCopyPool,
)
from tests.external_dependency_unit.microvm.fake_agent import (
    InsecureClientFactory,
    RunningFakeAgent,
)
from tests.external_dependency_unit.microvm.test_file_copies import _wrap, _Wrapped
from tests.external_dependency_unit.microvm.test_sandbox_tools import (
    SandboxChat,
    _forget_sandboxes,
    _stops,
    _wait_until,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture
def sandbox(
    monkeypatch: pytest.MonkeyPatch, client_factory: InsecureClientFactory
) -> FirecrackerHarnessSandbox:
    """The process's harness sandbox, on the fake agents."""
    instance = FirecrackerHarnessSandbox(
        template="tpl-1", client_factory=client_factory
    )
    monkeypatch.setattr(harness_factory, "HARNESS_SANDBOX_ENABLED", True)
    monkeypatch.setattr(harness_factory, "_instance", instance)
    monkeypatch.setattr(process_message, "sandbox_tools_available", lambda: True)
    monkeypatch.setattr(process_message, "sandbox_tools_configured", lambda: True)
    return instance


@pytest.fixture
def node(add_node: AddNode) -> RunningFakeAgent:
    return add_node(f"art-{uuid4().hex[:6]}")


@pytest.fixture
def user(
    db_session: Session,
    tenant_cache: CacheBackend,
    make_test_user: MakeTestUser,
    idle: Idle,
) -> Generator[User, None, None]:
    user = make_test_user("artifact_tools")
    yield user
    # A turn's last calls and saves, and a copy's write after a timeout or
    # a Stop, run on their own threads.
    assert chat_turn_work.wait_idle(timeout=30)
    _wait_until(idle)
    _forget_sandboxes(db_session, tenant_cache, user.id)


def _delete(db_session: Session, user: User, file_id: str | UUID) -> None:
    """Delete a published file, by any of its file or artifact ids."""
    artifact_id = (
        file_id
        if isinstance(file_id, UUID)
        else db_session.scalars(
            select(ChatArtifactVersion.artifact_id).where(
                ChatArtifactVersion.file_id == file_id
            )
        ).one()
    )
    items = [LibraryItemRef(kind=LibraryItemKind.FILE, id=artifact_id)]
    assert delete_owned_library_items(user.id, items).failed_ids == []


def _deleted(db_session: Session, artifact_id: UUID) -> bool:
    db_session.expire_all()
    return db_session.get(ChatArtifact, artifact_id) is None


def _chat(db_session: Session, owner: User, title: str = "A chat") -> UUID:
    return create_chat_session(
        db_session, title, owner.id, persona_id=DEFAULT_PERSONA_ID
    ).id


def _publish(chat_session_id: UUID, name: str, data: bytes) -> str:
    """The file ID of a file that a publish saved in the chat."""
    return save_chat_artifact(
        data,
        name=name,
        mime_type="text/plain",
        target=ArtifactAtPath(
            chat_session_id=chat_session_id,
            path=f"{session_workspace(chat_session_id)}/{name}",
        ),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    ).file_id


def _artifact_id(file_id: str) -> UUID:
    with get_session_with_current_tenant() as db_session:
        return db_session.scalars(
            select(ChatArtifactVersion.artifact_id).where(
                ChatArtifactVersion.file_id == file_id
            )
        ).one()


def _turn(
    owner: User, chat_session_id: UUID, family: ToolFamily = ToolFamily.OPENAI
) -> SandboxTurn:
    return SandboxTurn(
        tenant_id=TENANT_ID,
        user_id=owner.id,
        chat_session_id=chat_session_id,
        vm_chat_files=[],
        copy_vm_chat_files=False,
        shell=SHELL_SHAPES[family],
    )


def _ref(db_session: Session, owner: User, chat_session_id: UUID) -> HarnessSandboxRef:
    return HarnessSandboxRef(
        tenant_id=TENANT_ID,
        sandbox_id=get_or_create_sandbox(db_session, owner.id).id,
        session_id=chat_session_id,
    )


def _call(
    tool: SandboxTool,
    arguments: dict[str, JsonValue],
    cancellation: CancellationSignal | None = None,
) -> ToolResult:
    outcome = tool.run(
        ToolInvocation(
            call_id="call-1",
            arguments=arguments,
            cancellation=cancellation or CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(outcome, ToolResult)
    return outcome


def _copy(
    tool: LibraryPrepareMaterializeTool,
    items: list[JsonValue],
    destination: dict[str, JsonValue] | None = None,
    cancellation: CancellationSignal | None = None,
) -> ToolResult:
    arguments: dict[str, JsonValue] = {"items": items}
    if destination is not None:
        arguments["destination"] = destination
    return _call(tool, arguments, cancellation)


def _items(result: ToolResult) -> list[dict[str, JsonValue]]:
    assert not result.is_error, result.content
    return json.loads(result.content)["items"]


def _landed(file_id: str, name: str) -> str:
    return f"{ARTIFACT_FILES_DIR}/{file_id[:8]}-{name}"


def _vm_file(node: RunningFakeAgent, ref: HarnessSandboxRef, path: str) -> bytes | None:
    return node.agent.files.get((str(ref.sandbox_id), str(ref.session_id), path))


def _put_vm_file(
    node: RunningFakeAgent, ref: HarnessSandboxRef, path: str, data: bytes
) -> None:
    node.agent.files[(str(ref.sandbox_id), str(ref.session_id), path)] = data


@pytest.fixture
def chats(db_session: Session, user: User) -> tuple[UUID, UUID]:
    """A chat of the user with a published file, and the chat that calls."""
    return _chat(db_session, user, "Reports"), _chat(db_session, user, "Today")


@pytest.mark.usefixtures("sandbox")
def test_a_copy_lands_in_the_calling_chats_attachments_and_is_then_cached(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    data = b"a,b\n1,2\n"
    file_id = _publish(source, "report.csv", data)
    artifact_id = _artifact_id(file_id)
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))
    ref = _ref(db_session, user, calling)
    path = _landed(file_id, "report.csv")

    assert _items(_copy(tool, [{"file_id": file_id}])) == [
        {
            "library_file_id": str(artifact_id),
            "file_id": file_id,
            "version_number": 1,
            "file_name": f"{file_id[:8]}-report.csv",
            "path": path,
            "file_size_bytes": len(data),
            "mime_type": "text/plain",
            "url": artifact_url(artifact_id, 1),
            "status": "written",
        }
    ]
    assert _vm_file(node, ref, path) == data
    assert _vm_file(node, _ref(db_session, user, source), path) is None

    for policy in ("dedupe", "overwrite", "error"):
        [item] = _items(
            _copy(tool, [{"file_id": file_id}], {"conflict_policy": policy})
        )
        assert (item["status"], item["path"]) == ("cached", path)
    assert node.agent.write_paths.count(path) == 1

    _put_vm_file(node, ref, path, b"x")
    [item] = _items(_copy(tool, [{"file_id": file_id}], {"conflict_policy": "error"}))
    assert item["status"] == "written"
    assert _vm_file(node, ref, path) == data
    assert node.agent.write_paths.count(path) == 2


@pytest.mark.usefixtures("sandbox")
def test_a_library_file_id_copies_its_newest_version_and_a_file_id_its_own(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    first = _publish(source, "notes.md", b"first")
    second = _publish(source, "notes.md", b"second version")
    artifact_id = _artifact_id(first)
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))

    by_artifact, by_file = _items(
        _copy(tool, [{"library_file_id": str(artifact_id)}, {"file_id": first}])
    )
    assert (by_artifact["file_id"], by_artifact["version_number"]) == (second, 2)
    assert (by_file["file_id"], by_file["version_number"]) == (first, 1)
    ref = _ref(db_session, user, calling)
    assert _vm_file(node, ref, _landed(second, "notes.md")) == b"second version"
    assert _vm_file(node, ref, _landed(first, "notes.md")) == b"first"

    for item in ({}, {"file_id": first, "library_file_id": str(artifact_id)}):
        result = _copy(tool, [item])
        assert result.is_error
        assert "exactly one of file_id and library_file_id" in result.content


@pytest.mark.usefixtures("sandbox")
def test_each_conflict_policy_outside_the_default_names(
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    file_id = _publish(source, "report.csv", b"new")
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    # The VM starts empty, so the file goes in after it starts.
    ref = turn.start_call()
    turn.sandbox.ensure_running(ref)
    _put_vm_file(node, ref, "work/report.csv", b"old")

    # dedupe, the default, takes the first free name, also against the
    # names that the call itself wrote.
    first, second = _items(
        _copy(tool, [{"file_id": file_id}] * 2, {"directory": "work"})
    )
    assert (first["path"], second["path"]) == (
        "work/report (1).csv",
        "work/report (2).csv",
    )
    assert first["file_name"] == "report (1).csv"
    assert _vm_file(node, ref, "work/report.csv") == b"old"
    assert _vm_file(node, ref, "work/report (2).csv") == b"new"

    failed = _copy(
        tool, [{"file_id": file_id}], {"directory": "work", "conflict_policy": "error"}
    )
    assert failed.is_error
    assert failed.content == "No file was copied:\n- work/report.csv already exists"

    [item] = _items(
        _copy(
            tool,
            [{"file_id": file_id}],
            {"directory": "work", "conflict_policy": "overwrite"},
        )
    )
    assert (item["path"], item["status"]) == ("work/report.csv", "written")
    assert _vm_file(node, ref, "work/report.csv") == b"new"

    # file_name and relative_directory choose the place; parents are made,
    # and a name keeps only its last part, in its shell-safe form.
    [named] = _items(
        _copy(
            tool,
            [
                {
                    "file_id": file_id,
                    "file_name": "sub/Q3 $report.csv",
                    "relative_directory": "a/b",
                }
            ],
            {"directory": "."},
        )
    )
    assert named["path"] == "a/b/Q3 _report.csv"
    assert _vm_file(node, ref, "a/b/Q3 _report.csv") == b"new"
    [nested] = _items(_copy(tool, [{"file_id": file_id, "relative_directory": "x"}]))
    assert nested["path"] == f"{ARTIFACT_FILES_DIR}/x/report.csv"

    [absolute] = _items(
        _copy(
            tool,
            [{"file_id": file_id}],
            {
                "directory": f"{session_workspace(calling)}/work",
                "conflict_policy": "overwrite",
            },
        )
    )
    assert absolute["path"] == "work/report.csv"


@pytest.mark.usefixtures("sandbox")
def test_a_deduped_name_cuts_its_stem_to_fit_the_name_limit(
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    name = "\u00e9" * 125 + ".csv"
    file_id = _publish(source, name, b"new")
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    ref = turn.start_call()
    turn.sandbox.ensure_running(ref)
    _put_vm_file(node, ref, f"work/{name}", b"old")

    [deduped] = _items(_copy(tool, [{"file_id": file_id}], {"directory": "work"}))

    written = deduped["file_name"]
    assert isinstance(written, str)
    assert len(written.encode()) <= 255
    assert written.endswith(" (1).csv")
    assert _vm_file(node, ref, f"work/{written}") == b"new"


@pytest.mark.usefixtures("sandbox")
def test_the_conflict_check_sees_hidden_files_and_a_cut_listing(
    monkeypatch: pytest.MonkeyPatch,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    file_id = _publish(source, "report.csv", b"new")
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    ref = turn.start_call()
    turn.sandbox.ensure_running(ref)
    _put_vm_file(node, ref, "work/.env", b"secret")

    hidden = _copy(
        tool,
        [{"file_id": file_id, "file_name": ".env"}],
        {"directory": "work", "conflict_policy": "error"},
    )
    assert hidden.content == "No file was copied:\n- work/.env already exists"
    assert _vm_file(node, ref, "work/.env") == b"secret"

    # A listing cut before the name may miss a file there.
    _put_vm_file(node, ref, "work/a.txt", b"a")
    monkeypatch.setattr(file_copies, "MAX_LISTED", 1)
    cut = _copy(
        tool, [{"file_id": file_id}], {"directory": "work", "conflict_policy": "error"}
    )
    assert cut.content == "No file was copied:\n- work/report.csv may already exist"
    [deduped] = _items(_copy(tool, [{"file_id": file_id}], {"directory": "work"}))
    assert deduped["path"] == "work/report (1).csv"
    assert _vm_file(node, ref, "work/report.csv") is None


@pytest.mark.usefixtures("sandbox")
def test_a_copy_never_replaces_a_file_that_its_listing_missed(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    """The listing is a snapshot: a parallel copy can take a name after it.
    The write then refuses the name; error reports it, and dedupe tries the
    next free name, a bounded number of times."""
    source, calling = chats
    file_id = _publish(source, "report.csv", b"new")
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    ref = turn.start_call()
    turn.sandbox.ensure_running(ref)
    _put_vm_file(node, ref, "work/report.csv", b"old")
    _put_vm_file(node, ref, "work/report (1).csv", b"old 1")

    class _EmptyListing(_Wrapped):
        def list_files(
            self,
            directory: str,  # noqa: ARG002
            *,
            max_entries: int,  # noqa: ARG002
            include_hidden: bool = False,  # noqa: ARG002
        ) -> FileListing:
            return FileListing(entries=[], truncated=False)

    _wrap(monkeypatch, sandbox, _EmptyListing)
    failed = _copy(
        tool, [{"file_id": file_id}], {"directory": "work", "conflict_policy": "error"}
    )
    assert failed.content == "No file was copied:\n- work/report.csv already exists"
    [deduped] = _items(_copy(tool, [{"file_id": file_id}], {"directory": "work"}))
    assert deduped["path"] == "work/report (2).csv"
    assert _vm_file(node, ref, "work/report.csv") == b"old"
    assert _vm_file(node, ref, "work/report (1).csv") == b"old 1"
    assert _vm_file(node, ref, "work/report (2).csv") == b"new"

    monkeypatch.setattr(artifact_operations, "_MATERIALIZE_NAME_TRIES", 3)
    exhausted = _copy(tool, [{"file_id": file_id}], {"directory": "work"})
    assert exhausted.content == (
        "No file was copied:\n- work/report (2).csv and the names before it are "
        "taken; try again"
    )


@pytest.mark.usefixtures("sandbox", "node")
def test_a_listing_that_times_out_stops_the_remaining_items(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    """A listing past its deadline ends the copy, as a write does: the later
    items fail without another listing."""
    source, calling = chats
    file_ids = [_publish(source, f"f{index}.txt", b"x") for index in range(3)]
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    turn.start_call()
    listed: list[str] = []

    class _HungListing(_Wrapped):
        def list_files(
            self, directory: str, *, max_entries: int, include_hidden: bool = False
        ) -> FileListing:
            if directory != "work":
                return super().list_files(
                    directory, max_entries=max_entries, include_hidden=include_hidden
                )
            listed.append(directory)
            raise TimeoutError("the listing timed out")

    _wrap(monkeypatch, sandbox, _HungListing)
    failed = _copy(
        tool, [{"file_id": file_id} for file_id in file_ids], {"directory": "work"}
    )
    stopped = "- The copy failed: the sandbox did not respond; try again"
    assert failed.content == (
        f"No file was copied:\n- The copy timed out; try again\n{stopped}\n{stopped}"
    )
    assert listed == ["work"]


@pytest.mark.usefixtures("sandbox")
def test_only_an_item_that_needs_the_listing_lists_its_directory(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    """An overwrite outside the chat file names lists nothing; a chat file
    name lists its directory once, for the cache."""
    source, calling = chats
    file_ids = [_publish(source, f"f{index}.txt", b"x") for index in range(2)]
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    ref = turn.start_call()
    listed: list[str] = []

    class _CountedListing(_Wrapped):
        def list_files(
            self, directory: str, *, max_entries: int, include_hidden: bool = False
        ) -> FileListing:
            listed.append(directory)
            return super().list_files(
                directory, max_entries=max_entries, include_hidden=include_hidden
            )

    _wrap(monkeypatch, sandbox, _CountedListing)
    written = _items(
        _copy(
            tool,
            [{"file_id": file_id} for file_id in file_ids],
            {"directory": "work", "conflict_policy": "overwrite"},
        )
    )
    assert [item["status"] for item in written] == ["written", "written"]
    assert _vm_file(node, ref, "work/f1.txt") == b"x"
    assert listed == []

    _items(_copy(tool, [{"file_id": file_id} for file_id in file_ids]))
    assert listed == [ARTIFACT_FILES_DIR]


@pytest.mark.usefixtures("sandbox")
def test_bad_destinations_and_refused_files_never_start_the_vm(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
    make_test_user: MakeTestUser,
) -> None:
    source, calling = chats
    file_id = _publish(source, "a.txt", b"a")
    stranger = make_test_user("artifact_tools_stranger")
    theirs = _publish(_chat(db_session, stranger), "theirs.txt", b"theirs")
    in_deleted = _publish(_chat(db_session, user), "gone.txt", b"gone")
    _delete(db_session, user, in_deleted)
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))

    for directory, refusal in (
        ("../up", "leaves the working directory"),
        ("a/../../b", "leaves the working directory"),
        ("/tmp/onyx", "is outside the working directory"),
        ("attachments", "is not a destination"),
        ("attachments/project", "is not a destination"),
        ("attachments/search/x", "is not a destination"),
        (f"{session_workspace(calling)}/attachments/agent", "is not a destination"),
    ):
        result = _copy(tool, [{"file_id": file_id}], {"directory": directory})
        assert result.is_error
        assert result.content.startswith(f"{directory!r} "), result.content
        assert refusal in result.content

    inside = _copy(
        tool,
        [{"file_id": file_id, "relative_directory": "attachments/project"}],
        {"directory": "."},
    )
    assert inside.is_error
    assert "'attachments/project' is not a destination" in inside.content

    unknown = str(uuid4())
    unknown_library = str(uuid4())
    refused = _copy(
        tool,
        [
            {"file_id": theirs},
            {"file_id": in_deleted},
            {"file_id": unknown},
            {"library_file_id": unknown_library},
            {"file_id": file_id, "relative_directory": "../../../x"},
            {"file_id": file_id, "relative_directory": "/abs"},
        ],
    )
    assert refused.is_error
    lines = refused.content.splitlines()
    assert lines[0] == "No file was copied:"
    assert lines[1:5] == [
        f"- No published file {theirs} in your chats",
        f"- No published file {in_deleted} in your chats",
        f"- No published file {unknown} in your chats",
        f"- No published file {unknown_library} in your chats",
    ]
    assert [line.split("' ", 1)[1] for line in lines[5:]] == [
        "leaves the working directory",
        f"is outside the working directory {session_workspace(calling)}; use "
        "a shell command elsewhere",
    ]
    # Listing reads the database only.
    assert not _call(LibraryListTool(_turn(user, calling)), {}).is_error
    assert node.agent.create_calls == 0


@pytest.mark.usefixtures("sandbox")
def test_a_failed_item_does_not_stop_the_others(
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    first = _publish(source, "one.txt", b"one")
    second = _publish(source, "two.txt", b"two")
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    ref = turn.start_call()
    turn.sandbox.ensure_running(ref)
    _put_vm_file(node, ref, "out/one.txt", b"taken")
    unknown = str(uuid4())

    items = _items(
        _copy(
            tool,
            [
                {"file_id": first},
                {"file_id": unknown},
                {"file_id": second, "relative_directory": "../../x"},
                {"file_id": second},
            ],
            {"directory": "out", "conflict_policy": "error"},
        )
    )
    assert items == [
        {"file_id": first, "status": "error", "error": "out/one.txt already exists"},
        {
            "file_id": unknown,
            "status": "error",
            "error": f"No published file {unknown} in your chats",
        },
        {
            "file_id": second,
            "status": "error",
            "error": items[2]["error"],
        },
        {
            "library_file_id": str(_artifact_id(second)),
            "file_id": second,
            "version_number": 1,
            "file_name": "two.txt",
            "path": "out/two.txt",
            "file_size_bytes": 3,
            "mime_type": "text/plain",
            "url": artifact_url(_artifact_id(second), 1),
            "status": "written",
        },
    ]
    assert "leaves the working directory" in str(items[2]["error"])
    assert _vm_file(node, ref, "out/one.txt") == b"taken"
    assert _vm_file(node, ref, "out/two.txt") == b"two"


@pytest.mark.usefixtures("sandbox")
def test_a_stop_ends_the_wait_and_the_write_lands_on_its_own(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    file_id = _publish(source, "slow.txt", b"slow")
    later = _publish(source, "later.txt", b"later")
    path = _landed(file_id, "slow.txt")
    gate = threading.Event()
    node.agent.write_gates[path] = gate
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))
    signal = CancellationSignal()
    raised: list[BaseException] = []

    def copy() -> None:
        try:
            _copy(tool, [{"file_id": file_id}, {"file_id": later}], cancellation=signal)
        except BaseException as error:
            raised.append(error)

    thread = threading.Thread(target=copy)
    thread.start()
    try:
        _wait_until(lambda: path in node.agent.write_waiting)
        signal.cancel("user")
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert [type(error) for error in raised] == [AgentCancelled]
    finally:
        gate.set()
    ref = _ref(db_session, user, calling)
    _wait_until(lambda: _vm_file(node, ref, path) == b"slow")
    # The Stop came before the next item.
    assert _vm_file(node, ref, _landed(later, "later.txt")) is None
    [item] = _items(_copy(tool, [{"file_id": file_id}]))
    assert item["status"] == "cached"


@pytest.mark.usefixtures("sandbox")
def test_a_stop_before_the_next_item_ends_the_copy_without_writing(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    """Stop is checked at the start of each item, so an item that writes
    nothing (here a cached one) does not let the next item list its folder."""
    source, calling = chats
    cached = _publish(source, "cached.txt", b"cached")
    later = _publish(source, "later.txt", b"later")
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    ref = turn.start_call()
    turn.sandbox.ensure_running(ref)
    _put_vm_file(node, ref, _landed(cached, "cached.txt"), b"cached")
    signal = CancellationSignal()
    listed: list[str] = []

    class _StopWhileListing(_Wrapped):
        def list_files(
            self, directory: str, *, max_entries: int, include_hidden: bool = False
        ) -> FileListing:
            listed.append(directory)
            listing = super().list_files(
                directory, max_entries=max_entries, include_hidden=include_hidden
            )
            signal.cancel("user")
            return listing

    _wrap(monkeypatch, sandbox, _StopWhileListing)
    with pytest.raises(AgentCancelled):
        _copy(
            tool,
            [
                {"file_id": cached},
                {"file_id": later, "relative_directory": "later"},
            ],
            cancellation=signal,
        )
    assert listed == [ARTIFACT_FILES_DIR]
    assert _vm_file(node, ref, f"{ARTIFACT_FILES_DIR}/later/later.txt") is None


@pytest.mark.usefixtures("sandbox")
def test_a_sandbox_that_stops_responding_fails_the_remaining_items(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    """A write past its deadline ends the copy, as in the chat file copies:
    no retry, and the later items fail without a write. The gRPC error
    stays in the log."""
    source, calling = chats
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))
    monkeypatch.setattr(file_copies, "COPY_BASE_SECONDS", 0.2)
    hung = _publish(source, "hung.txt", b"hung")
    later = _publish(source, "later.txt", b"later")
    hung_path = _landed(hung, "hung.txt")
    gate = threading.Event()
    node.agent.write_gates[hung_path] = gate
    try:
        failed = _copy(tool, [{"file_id": hung}, {"file_id": later}])
    finally:
        gate.set()
    no_response = "- The copy failed: the sandbox did not respond; try again"
    assert failed.content == f"No file was copied:\n{no_response}\n{no_response}"
    ref = _ref(db_session, user, calling)
    assert _vm_file(node, ref, _landed(later, "later.txt")) is None


def test_a_vm_that_is_gone_fails_the_remaining_items(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    """A VM that is gone from its node ends the copy as a sandbox that stops
    responding does: a later file that the listing showed in place is not
    reported cached."""
    source, calling = chats
    first = _publish(source, "first.txt", b"first")
    second = _publish(source, "second.txt", b"second")
    cached = _publish(source, "cached.txt", b"cached")
    turn = _turn(user, calling)
    tool = LibraryPrepareMaterializeTool(turn)
    ref = turn.start_call()
    turn.sandbox.ensure_running(ref)
    _put_vm_file(node, ref, _landed(cached, "cached.txt"), b"cached")
    first_path = _landed(first, "first.txt")

    class _GoneAfterFirst(_Wrapped):
        def write(
            self,
            path: str,
            data: IO[bytes],
            *,
            timeout_seconds: float,
            overwrite: bool,
            replace_sha256: str | None = None,
        ) -> None:
            super().write(
                path,
                data,
                timeout_seconds=timeout_seconds,
                overwrite=overwrite,
                replace_sha256=replace_sha256,
            )
            if path == first_path:
                node.agent.vms.pop(str(ref.sandbox_id))

    _wrap(monkeypatch, sandbox, _GoneAfterFirst)
    items = _items(
        _copy(tool, [{"file_id": first}, {"file_id": second}, {"file_id": cached}])
    )
    no_response = "The copy failed: the sandbox did not respond; try again"
    assert [(item["status"], item.get("error")) for item in items] == [
        ("written", None),
        ("error", no_response),
        ("error", no_response),
    ]


@pytest.mark.usefixtures("node")
def test_the_next_items_write_keeps_its_busy_mark(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    """The end of one item's write never clears the busy mark that the next
    item's write set. A clear that comes after the item was reported waits
    for the next item's mark, as a slow clear would."""
    source, calling = chats
    first = _publish(source, "first.txt", b"first")
    second = _publish(source, "second.txt", b"second")
    second_path = _landed(second, "second.txt")
    events: list[str] = []
    reported = threading.Event()
    next_mark = threading.Event()

    class _Recorded(_Wrapped):
        def write(
            self,
            path: str,
            data: IO[bytes],
            *,
            timeout_seconds: float,
            overwrite: bool,
            replace_sha256: str | None = None,
        ) -> None:
            events.append(f"write {path}")
            super().write(
                path,
                data,
                timeout_seconds=timeout_seconds,
                overwrite=overwrite,
                replace_sha256=replace_sha256,
            )

        def mark_busy(self, seconds: float | None) -> None:
            if seconds is None and reported.is_set():
                next_mark.wait(10)
            events.append("set" if seconds is not None else "clear")
            if seconds is not None and reported.is_set():
                next_mark.set()
            super().mark_busy(seconds)

    class _Reported(file_copies.FileWrites):
        def __init__(
            self,
            ref: HarnessSandboxRef,
            pool: file_copies.FileCopyPool,
            files: SessionFiles,
            writes: Sequence[file_copies.FileWrite],
            superseded: Callable[[], bool],
            on_end: Callable[
                [Sequence[file_copies.FileWrite], file_copies.CopyFailure | None],
                None,
            ],
        ) -> None:
            def end(
                ended: Sequence[file_copies.FileWrite],
                failure: file_copies.CopyFailure | None,
            ) -> None:
                reported.set()
                on_end(ended, failure)

            super().__init__(ref, pool, files, writes, superseded, end)

    _wrap(monkeypatch, sandbox, _Recorded)
    monkeypatch.setattr(file_copies, "FileWrites", _Reported)
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))

    items = _items(_copy(tool, [{"file_id": first}, {"file_id": second}]))
    assert [item["status"] for item in items] == ["written", "written"]
    before_second = events[: events.index(f"write {second_path}")]
    assert [event for event in before_second if event in ("set", "clear")][-1] == "set"


@pytest.mark.usefixtures("sandbox")
def test_the_same_file_twice_in_one_call_is_written_once(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    file_id = _publish(source, "report.csv", b"a,b\n")
    path = _landed(file_id, "report.csv")
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))

    items = _items(_copy(tool, [{"file_id": file_id}, {"file_id": file_id}]))
    assert [(item["status"], item["path"]) for item in items] == [
        ("written", path),
        ("cached", path),
    ]
    assert node.agent.write_paths.count(path) == 1
    assert _vm_file(node, _ref(db_session, user, calling), path) == b"a,b\n"


@pytest.mark.usefixtures("sandbox")
def test_pod_shutdown_fails_the_later_items_without_a_listing(
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
    new_file_copy_pool: NewFileCopyPool,
) -> None:
    source, calling = chats
    new_file_copy_pool().shutdown()
    first = _publish(source, "first.txt", b"first")
    later = _publish(source, "later.txt", b"later")
    tool = LibraryPrepareMaterializeTool(_turn(user, calling))

    failed = _copy(
        tool, [{"file_id": first}, {"file_id": later, "relative_directory": "later"}]
    )
    shutdown = "the server is shutting down; try again"
    assert failed.content == (
        f"No file was copied:\n- The copy stopped: {shutdown}\n"
        f"- The copy failed: {shutdown}"
    )
    assert [path for path, _ in node.agent.list_requests] == [ARTIFACT_FILES_DIR]
    assert node.agent.write_paths == []


@pytest.mark.usefixtures("sandbox")
def test_parallel_copies_take_the_vms_write_slots(
    monkeypatch: pytest.MonkeyPatch,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
    new_file_copy_pool: NewFileCopyPool,
) -> None:
    """Copies read and write in the chat file copies' slots: at most
    VM_COPY_WRITES of one VM at a time."""
    source, calling = chats
    new_file_copy_pool()
    file_ids = [_publish(source, f"f{index}.txt", b"x") for index in range(5)]
    store = get_default_file_store()
    lock = threading.Lock()
    active = [0]
    most = [0]
    release = threading.Event()

    class CountingStore:
        def read_file(self, file_id: str, *, use_tempfile: bool) -> IO[bytes]:
            with lock:
                active[0] += 1
                most[0] = max(most[0], active[0])
            release.wait(10)
            try:
                return store.read_file(file_id, use_tempfile=use_tempfile)
            finally:
                with lock:
                    active[0] -= 1

    monkeypatch.setattr(file_copies, "get_default_file_store", CountingStore)
    turn = _turn(user, calling)
    results: list[ToolResult] = []
    threads = [
        threading.Thread(
            target=lambda file_id=file_id: results.append(
                _copy(
                    LibraryPrepareMaterializeTool(turn),
                    [{"file_id": file_id}],
                )
            )
        )
        for file_id in file_ids
    ]
    for thread in threads:
        thread.start()
    try:
        # Every copy got past its checks; two hold the slots.
        _wait_until(
            lambda: (
                node.agent.list_requests.count((ARTIFACT_FILES_DIR, False)) == 5
                and active[0] == file_copies.VM_COPY_WRITES
            )
        )
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            assert active[0] <= file_copies.VM_COPY_WRITES
            time.sleep(0.01)  # test-flakes: allow polls a bound for a short window
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=30)
    assert most[0] == file_copies.VM_COPY_WRITES
    assert node.agent.most_writes_running <= file_copies.VM_COPY_WRITES
    assert [result.is_error for result in results] == [False] * 5


@pytest.mark.usefixtures("sandbox", "node")
def test_a_queued_copy_waits_for_its_slot_until_pod_shutdown(
    monkeypatch: pytest.MonkeyPatch,
    user: User,
    chats: tuple[UUID, UUID],
    new_file_copy_pool: NewFileCopyPool,
) -> None:
    """A copy queued behind copies that hold both write slots waits past its
    own write timeout. Pod shutdown, which drops the queued write, fails it
    and the copies that wait for theirs."""
    source, calling = chats
    pool = new_file_copy_pool()
    monkeypatch.setattr(file_copies, "COPY_BASE_SECONDS", 0.3)
    held = [_publish(source, f"held{index}.txt", b"x") for index in range(2)]
    queued = _publish(source, "queued.txt", b"queued")
    dropped = _publish(source, "dropped.txt", b"dropped")
    store = get_default_file_store()
    release = threading.Event()
    reading: list[str] = []

    class HoldingStore:
        def read_file(self, file_id: str, *, use_tempfile: bool) -> IO[bytes]:
            if file_id in held:
                reading.append(file_id)
                release.wait(10)
            return store.read_file(file_id, use_tempfile=use_tempfile)

    queued_writes: list[str] = []

    class SeenWrites(file_copies.FileWrites):
        def __init__(
            self,
            ref: HarnessSandboxRef,
            pool: file_copies.FileCopyPool,
            files: SessionFiles,
            writes: Sequence[file_copies.FileWrite],
            superseded: Callable[[], bool],
            on_end: Callable[
                [Sequence[file_copies.FileWrite], file_copies.CopyFailure | None],
                None,
            ],
        ) -> None:
            super().__init__(ref, pool, files, writes, superseded, on_end)
            queued_writes.extend(write.file_id for write in writes)

    monkeypatch.setattr(file_copies, "get_default_file_store", HoldingStore)
    monkeypatch.setattr(file_copies, "FileWrites", SeenWrites)
    turn = _turn(user, calling)
    results: dict[str, ToolResult] = {}

    def copy(file_id: str) -> None:
        results[file_id] = _copy(
            LibraryPrepareMaterializeTool(turn),
            [{"file_id": file_id}],
        )

    threads = [threading.Thread(target=copy, args=(file_id,)) for file_id in held]
    for thread in threads:
        thread.start()
    _wait_until(lambda: len(reading) == 2)
    queued_thread = threading.Thread(target=copy, args=(queued,))
    queued_thread.start()
    threads.append(queued_thread)
    try:
        _wait_until(lambda: queued in queued_writes)
        # Longer than twice the queued write's timeout.
        time.sleep(1.0)  # test-flakes: allow the wait must outlast a timeout
        assert queued not in results
        release.set()
        for thread in threads:
            thread.join(timeout=30)
        assert [results[file_id].is_error for file_id in (*held, queued)] == [False] * 3

        # Two new copies hold the slots, and pod shutdown drops the queued one.
        release.clear()
        reading.clear()
        held[:] = [_publish(source, f"again{index}.txt", b"x") for index in range(2)]
        threads = [threading.Thread(target=copy, args=(file_id,)) for file_id in held]
        for thread in threads:
            thread.start()
        _wait_until(lambda: len(reading) == 2)
        dropped_thread = threading.Thread(target=copy, args=(dropped,))
        dropped_thread.start()
        threads.append(dropped_thread)
        _wait_until(lambda: dropped in queued_writes)
        pool.shutdown()
        dropped_thread.join(timeout=10)
        assert results[dropped].content == (
            "No file was copied:\n- The copy stopped: the server is shutting "
            "down; try again"
        )
        _wait_until(lambda: all(file_id in results for file_id in held))
        assert [results[file_id].content for file_id in held] == [
            results[dropped].content
        ] * 2
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=30)


@pytest.mark.usefixtures("sandbox")
def test_the_chat_file_copies_leave_copied_artifacts_alone(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
    new_file_copy_pool: NewFileCopyPool,
) -> None:
    source, calling = chats
    pool = new_file_copy_pool()
    file_id = _publish(source, "kept.txt", b"kept")
    turn = _turn(user, calling)
    _copy(
        LibraryPrepareMaterializeTool(turn),
        [{"file_id": file_id}],
    )
    ref = _ref(db_session, user, calling)
    _put_vm_file(node, ref, "attachments/project/x.txt", b"left")

    store = get_default_file_store()
    project_file = _publish(source, "p.txt", b"project")
    TurnFileCopies(
        ref,
        turn.sandbox,
        [VmChatFile(file_id=project_file, path="attachments/project/p.txt")],
        generation=turn.copy_target().generation,
    )
    _wait_until(pool.idle)
    assert _vm_file(node, ref, "attachments/project/p.txt") == b"project"
    assert _vm_file(node, ref, "attachments/project/x.txt") is None
    assert _vm_file(node, ref, _landed(file_id, "kept.txt")) == b"kept"
    assert store.read_file(file_id).read() == b"kept"


def _card_packets(parts: Sequence[object]) -> list[packets.PacketObj]:
    """The generic tool card packets of streamed parts or replayed packets,
    and their section ends."""
    card_types = (
        packets.CustomToolStart,
        packets.CustomToolArgs,
        packets.CustomToolDelta,
    )
    objects = [
        part.obj if isinstance(part, packets.Packet) else part
        for part in parts
        if isinstance(part, (packets.Packet, BaseModel))
    ]
    return [
        obj
        for index, obj in enumerate(objects)
        if isinstance(obj, card_types)
        or (
            isinstance(obj, packets.SectionEnd)
            and index > 0
            and isinstance(objects[index - 1], card_types)
        )
    ]


def _sandbox_chat(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch, title: str
) -> SandboxChat:
    return SandboxChat(
        user=owner,
        chat_session_id=_chat(db_session, owner, title),
        monkeypatch=monkeypatch,
    )


@pytest.mark.usefixtures("node")
def test_a_chat_lists_and_copies_files_published_in_other_chats(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """Chat A publishes a report, a subagent of chat B publishes its notes,
    and chat C finds both with a cursor, then copies the report. The generic
    cards stream as the reload replays them."""
    chat_a = _sandbox_chat(db_session, user, monkeypatch, "Quarter")
    chat_b = _sandbox_chat(db_session, user, monkeypatch, "Notes")
    chat_c = _sandbox_chat(db_session, user, monkeypatch, "Today")
    sandbox.write_file(chat_a.ref(db_session), "out/report.csv", b"a,b\n1,2\n")
    chat_a.send(
        ChatLLM(
            [
                tool_step(
                    LibraryCreateLibraryFileTool.NAME,
                    "publish",
                    {"file": "out/report.csv", "title": "Report"},
                ),
                Delta(content="Done."),
            ]
        )
    )
    sandbox.write_file(chat_b.ref(db_session), "report-notes.md", b"# Notes\n")

    def generate(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        texts = [message.text for message in request.messages]
        results = [
            message
            for message in request.messages
            if isinstance(message, ToolResultMessage)
        ]
        if "Task helper" in texts:
            if results:
                return AssistantMessage(content=[TextContent(text="Helped.")])
            return AssistantMessage(
                content=[
                    ToolCall(
                        id="child-publish",
                        name=LibraryCreateLibraryFileTool.NAME,
                        arguments={"file": "report-notes.md"},
                    )
                ]
            )
        if results:
            return AssistantMessage(content=[TextContent(text="Done.")])
        return AssistantMessage(
            content=[
                ToolCall(
                    id="spawn",
                    name=SPAWN_AGENT_TOOL_NAME,
                    arguments={"task_name": "helper", "message": "Task helper"},
                )
            ]
        )

    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", False)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona",
        lambda **_kwargs: WaitAgentLLM(generate),
    )
    for _part in handle_stream_message_objects(
        new_msg_req=SendMessageRequest(
            message="Work in the sandbox.",
            chat_session_id=chat_b.chat_session_id,
            tool_options=ToolOptions(allowed=[]),
            accepts_follow_ups=True,
        ),
        user=chat_b.user,
    ):
        pass
    assert chat_turn_work.wait_idle(timeout=30)

    found = get_user_published_files(
        db_session,
        user.id,
        chat_session_id=None,
        filters=LibraryListFilters(),
        sort="modified_at",
        sort_order="desc",
        limit=2,
        cursor=None,
    )
    assert found is not None
    [(notes, after), (report, _)] = found
    assert (notes.chat_id, notes.path) == (chat_b.chat_session_id, "report-notes.md")
    assert (report.chat_id, report.path, report.title) == (
        chat_a.chat_session_id,
        "out/report.csv",
        "Report",
    )
    cursor = base64.urlsafe_b64encode(ARTIFACT_CURSOR.dump_json(after)).decode()

    llm = ChatLLM(
        [
            tool_step(LibraryListTool.NAME, "list", {"limit": 1}),
            tool_step(LibraryListTool.NAME, "next", {"limit": 1, "cursor": cursor}),
            tool_step(
                LibraryPrepareMaterializeTool.NAME,
                "copy",
                {"items": [{"file_id": report.file_id}]},
            ),
            Delta(content="Done."),
        ]
    )
    parts = chat_c.send(llm)

    listed = json.loads(last_tool_text(llm, "list"))
    assert [entry["file_id"] for entry in listed["files"]] == [notes.file_id]
    assert listed["next_cursor"] == cursor
    following = json.loads(last_tool_text(llm, "next"))
    assert [entry["file_id"] for entry in following["files"]] == [report.file_id]
    assert following["next_cursor"] is None
    [copied] = json.loads(last_tool_text(llm, "copy"))["items"]
    path = _landed(report.file_id, "report.csv")
    assert copied["path"] == path
    assert _vm_file(node, chat_c.ref(db_session), path) == b"a,b\n1,2\n"

    live = _card_packets(parts)
    assert [
        obj.display_name for obj in live if isinstance(obj, packets.CustomToolStart)
    ] == [
        LibraryListTool.display_name,
        LibraryListTool.display_name,
        LibraryPrepareMaterializeTool.display_name,
    ]
    [replayed] = chat_c.replayed(db_session)
    assert _card_packets(replayed) == live


@pytest.mark.usefixtures("sandbox")
def test_a_program_finds_the_artifact_tools_with_tool_search(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _chat(db_session, user, "Reports")
    file_id = _publish(source, "report.csv", b"a,b\n")
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = ChatLLM(
        [
            code_step(
                OPENAI_CODE_MODE,
                "code",
                "matches = await tool_search('copy a published file')\n"
                "print([match['name'] for match in matches['tools']])\n"
                "r = await tools.library__prepare_materialize(\n"
                f"    items=[{{'file_id': '{file_id}'}}]\n"
                ")\n"
                "print(r['items'][0]['path'], r['items'][0]['status'])\n",
            ),
            Delta(content="Done."),
        ]
    )
    chat.send(llm, code_mode=True)

    [description] = [
        tool["function"]["description"]
        for tool in llm.requests[0]["tools"]
        if tool["function"]["name"] == "execute_code"
    ]
    assert (
        f"\n  - library: {LibraryListTool.CODE_MODE_NAMESPACE_DESCRIPTION}\n"
        in description
    )
    assert "library__prepare_materialize" not in description
    text = last_tool_text(llm, "code")
    assert "'library__prepare_materialize'" in text
    path = _landed(file_id, "report.csv")
    assert f"{path} written" in text
    assert _vm_file(node, chat.ref(db_session), path) == b"a,b\n"


@pytest.mark.usefixtures("sandbox", "node")
def test_a_program_finds_the_publish_tool_with_tool_search(
    db_session: Session, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = ChatLLM(
        [
            code_step(
                OPENAI_CODE_MODE,
                "code",
                "matches = await tool_search('publish a file for the user')\n"
                "print([match['name'] for match in matches['tools']][:3])\n",
            ),
            Delta(content="Done."),
        ]
    )
    chat.send(llm, code_mode=True)

    [description] = [
        tool["function"]["description"]
        for tool in llm.requests[0]["tools"]
        if tool["function"]["name"] == OPENAI_CODE_MODE.run_name
    ]
    assert "library__create_library_file" not in description
    # It is among the three best matches.
    assert "'library__create_library_file'" in last_tool_text(llm, "code")


@pytest.mark.usefixtures("sandbox", "node")
def test_only_the_chats_owner_gets_the_sandbox_tools(
    db_session: Session, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any user can open a chat without an owner; such a chat gets no
    sandbox, so nothing publishes into it."""
    ownerless = create_chat_session(
        db_session, "No owner", None, persona_id=DEFAULT_PERSONA_ID
    ).id
    try:
        owned = _chat(db_session, user, "Mine")

        def offered(chat_session_id: UUID) -> set[str]:
            llm = ChatLLM([Delta(content="Done.")])
            SandboxChat(
                user=user, chat_session_id=chat_session_id, monkeypatch=monkeypatch
            ).send(llm)
            return {tool["function"]["name"] for tool in llm.requests[0]["tools"]}

        assert {LibraryCreateLibraryFileTool.NAME, LibraryListTool.NAME} <= offered(
            owned
        )
        assert not {LibraryCreateLibraryFileTool.NAME, LibraryListTool.NAME} & offered(
            ownerless
        )
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatSession).where(ChatSession.id == ownerless))
        db_session.commit()


# Both tool families, the library tools and the artifact tool of Claude
# models, run the same operations, so each case runs through both.


class _Family:
    """How one tool family calls each operation."""

    def llm(self, steps: list[Delta]) -> ChatLLM:
        raise NotImplementedError

    def publish(
        self, call_id: str, paths: list[str], title: str | None = None
    ) -> Delta:
        raise NotImplementedError

    def list(
        self, call_id: str, category: str | None, limit: int, cursor: str | None
    ) -> Delta:
        raise NotImplementedError

    def read(
        self,
        call_id: str,
        artifact_id: UUID,
        version: int | None,
        out_dir: str,
    ) -> Delta:
        raise NotImplementedError

    def search(self, call_id: str, query: str, limit: int, cursor: str | None) -> Delta:
        raise NotImplementedError

    def replace(
        self,
        call_id: str,
        artifact_id: UUID,
        file: str,
        seen: int,
        force: bool,
        reason: str | None = None,
    ) -> Delta:
        """A new version of the artifact from `file`, by a caller that last
        saw version `seen`; `force` saves it as it is, without a merge."""
        raise NotImplementedError

    def delete(
        self, call_id: str, artifact_id: UUID, version: int | None = None
    ) -> Delta:
        """A delete of the artifact, by the url or the target of its
        version `version` when there is one."""
        raise NotImplementedError

    def rename(self, call_id: str, artifact_id: UUID, name: str) -> Delta:
        raise NotImplementedError

    def rename_folder(self, call_id: str, folder_id: UUID, name: str) -> Delta:
        raise NotImplementedError

    def delete_folder(self, call_id: str, folder_id: UUID) -> Delta:
        raise NotImplementedError

    def restore(
        self, call_id: str, artifact_id: UUID, version: int, reason: str | None
    ) -> Delta:
        raise NotImplementedError

    def update(
        self,
        call_id: str,
        artifact_id: UUID,
        file_id: str,
        seen: int,
        reason: str | None = None,
    ) -> Delta:
        """A copy of the published file `file_id` as the artifact's next
        version, by a caller that last saw version `seen`."""
        raise NotImplementedError

    def read_text(
        self,
        call_id: str,
        file: UUID | str,
        version: int | None = None,
        start_line: int | None = None,
        max_lines: int | None = None,
    ) -> Delta:
        """The numbered lines of `file`: an artifact (at `version`, by
        default its newest) or a version's file ID."""
        raise NotImplementedError

    def find(
        self,
        call_id: str,
        file: UUID | str,
        text: str,
        offset: int | None = None,
        limit: int | None = None,
    ) -> Delta:
        """The lines of `file` that contain `text`, in any case."""
        raise NotImplementedError


def _without_none(values: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {key: value for key, value in values.items() if value is not None}


def _library_reference(file: UUID | str, version: int | None) -> dict[str, JsonValue]:
    if isinstance(file, str):
        return {"file_id": file}
    return _without_none({"library_file_id": str(file), "version_number": version})


def _artifact_tool_reference(
    file: UUID | str, version: int | None
) -> dict[str, JsonValue]:
    if isinstance(file, str):
        return {"path": file}
    return {
        "url": f"/app/artifacts/{file}"
        if version is None
        else artifact_url(file, version)
    }


class _Library(_Family):
    def llm(self, steps: list[Delta]) -> ChatLLM:
        return ChatLLM(steps)

    def publish(
        self, call_id: str, paths: list[str], title: str | None = None
    ) -> Delta:
        return tool_step(
            LibraryCreateLibraryFileTool.NAME,
            call_id,
            {"file": paths[0], "title": title} if len(paths) == 1 else {"files": paths},
        )

    def list(
        self, call_id: str, category: str | None, limit: int, cursor: str | None
    ) -> Delta:
        return tool_step(
            LibraryListTool.NAME,
            call_id,
            {"filters": {"category": category}, "limit": limit, "cursor": cursor},
        )

    def read(
        self,
        call_id: str,
        artifact_id: UUID,
        version: int | None,
        out_dir: str,
    ) -> Delta:
        return tool_step(
            LibraryPrepareMaterializeTool.NAME,
            call_id,
            {
                "items": [
                    {"library_file_id": str(artifact_id), "version_number": version}
                ],
                "destination": {"directory": out_dir},
            },
        )

    def search(self, call_id: str, query: str, limit: int, cursor: str | None) -> Delta:
        return tool_step(
            LibrarySearchTool.NAME,
            call_id,
            {"search_query": [{"q": query}], "top_k": limit, "cursor": cursor},
        )

    def replace(
        self,
        call_id: str,
        artifact_id: UUID,
        file: str,
        seen: int,
        force: bool,
        reason: str | None = None,
    ) -> Delta:
        return tool_step(
            LibraryReplaceLibraryFileTool.NAME,
            call_id,
            {
                "library_file_id": str(artifact_id),
                "file": file,
                "expected_current_version": seen,
                "force": force,
                "version_reason": reason,
            },
        )

    def delete(
        self, call_id: str, artifact_id: UUID, version: int | None = None
    ) -> Delta:
        target: dict[str, JsonValue] = {"library_file_id": str(artifact_id)}
        if version is not None:
            target["version_number"] = version
        return tool_step(
            LibraryManageLibraryTool.NAME,
            call_id,
            {"operations": [{"operation": "delete", "target": target}]},
        )

    def rename(self, call_id: str, artifact_id: UUID, name: str) -> Delta:
        return tool_step(
            LibraryManageLibraryTool.NAME,
            call_id,
            {
                "operations": [
                    {
                        "operation": "rename",
                        "target": {"library_file_id": str(artifact_id)},
                        "new_name": name,
                    }
                ]
            },
        )

    def rename_folder(self, call_id: str, folder_id: UUID, name: str) -> Delta:
        target = {"kind": "folder", "folder_id": str(folder_id)}
        return tool_step(
            LibraryManageLibraryTool.NAME,
            call_id,
            {
                "operations": [
                    {"operation": "rename", "target": target, "new_name": name}
                ]
            },
        )

    def delete_folder(self, call_id: str, folder_id: UUID) -> Delta:
        target = {"kind": "folder", "folder_id": str(folder_id)}
        return tool_step(
            LibraryManageLibraryTool.NAME,
            call_id,
            {"operations": [{"operation": "delete", "target": target}]},
        )

    def restore(
        self, call_id: str, artifact_id: UUID, version: int, reason: str | None
    ) -> Delta:
        return tool_step(
            LibraryManageLibraryTool.NAME,
            call_id,
            {
                "operations": [
                    {
                        "operation": "restore_version",
                        "library_file_id": str(artifact_id),
                        "version_number": version,
                        "version_reason": reason,
                    }
                ]
            },
        )

    def update(
        self,
        call_id: str,
        artifact_id: UUID,
        file_id: str,
        seen: int,
        reason: str | None = None,
    ) -> Delta:
        return tool_step(
            LibraryManageLibraryTool.NAME,
            call_id,
            {
                "operations": [
                    {
                        "operation": "update",
                        "library_file_id": str(artifact_id),
                        "file_uri": {"file_id": file_id},
                        "expected_current_version": seen,
                        "version_reason": reason,
                    }
                ]
            },
        )

    def read_text(
        self,
        call_id: str,
        file: UUID | str,
        version: int | None = None,
        start_line: int | None = None,
        max_lines: int | None = None,
    ) -> Delta:
        return tool_step(
            LibraryReadTool.NAME,
            call_id,
            {
                "read": [
                    _library_reference(file, version)
                    | _without_none({"start_line": start_line, "max_lines": max_lines})
                ]
            },
        )

    def find(
        self,
        call_id: str,
        file: UUID | str,
        text: str,
        offset: int | None = None,
        limit: int | None = None,
    ) -> Delta:
        return tool_step(
            LibraryFindTool.NAME,
            call_id,
            {
                "find": [
                    _library_reference(file, None)
                    | _without_none(
                        {"pattern": text, "match_offset": offset, "max_matches": limit}
                    )
                ]
            },
        )


class _Artifact(_Family):
    def llm(self, steps: list[Delta]) -> ChatLLM:
        return ChatLLM(steps, family=ToolFamily.CLAUDE)

    def publish(
        self, call_id: str, paths: list[str], title: str | None = None
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"file_path": paths[0], "title": title}
            if len(paths) == 1
            else {"file_paths": paths},
        )

    def list(
        self, call_id: str, category: str | None, limit: int, cursor: str | None
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "list", "type": category, "limit": limit, "after": cursor},
        )

    def read(
        self,
        call_id: str,
        artifact_id: UUID,
        version: int | None,
        out_dir: str,
    ) -> Delta:
        url = (
            f"/app/artifacts/{artifact_id}"
            if version is None
            else artifact_url(artifact_id, version)
        )
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "read", "url": url, "out_dir": out_dir},
        )

    def search(self, call_id: str, query: str, limit: int, cursor: str | None) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "list", "query": query, "limit": limit, "after": cursor},
        )

    def replace(
        self,
        call_id: str,
        artifact_id: UUID,
        file: str,
        seen: int,
        force: bool,
        reason: str | None = None,
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {
                "file_path": file,
                "url": artifact_url(artifact_id, seen),
                "force": force or None,
                "label": reason,
            },
        )

    def delete(
        self, call_id: str, artifact_id: UUID, version: int | None = None
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {
                "action": "delete",
                "url": f"/app/artifacts/{artifact_id}"
                if version is None
                else artifact_url(artifact_id, version),
            },
        )

    def rename(self, call_id: str, artifact_id: UUID, name: str) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "rename", "url": artifact_url(artifact_id, 1), "name": name},
        )

    def rename_folder(self, call_id: str, folder_id: UUID, name: str) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "rename", "target_folder_id": str(folder_id), "name": name},
        )

    def delete_folder(self, call_id: str, folder_id: UUID) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "delete", "target_folder_id": str(folder_id)},
        )

    def restore(
        self, call_id: str, artifact_id: UUID, version: int, reason: str | None
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {
                "action": "restore",
                "url": artifact_url(artifact_id, version),
                "label": reason,
            },
        )

    def update(
        self,
        call_id: str,
        artifact_id: UUID,
        file_id: str,
        seen: int,
        reason: str | None = None,
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"url": artifact_url(artifact_id, seen), "path": file_id, "label": reason},
        )

    def read_text(
        self,
        call_id: str,
        file: UUID | str,
        version: int | None = None,
        start_line: int | None = None,
        max_lines: int | None = None,
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "read", "offset": start_line, "limit": max_lines}
            | _artifact_tool_reference(file, version),
        )

    def find(
        self,
        call_id: str,
        file: UUID | str,
        text: str,
        offset: int | None = None,
        limit: int | None = None,
    ) -> Delta:
        return tool_step(
            ArtifactTool.NAME,
            call_id,
            {"action": "read", "query": text, "offset": offset, "limit": limit}
            | _artifact_tool_reference(file, None),
        )


_LIBRARY_CONFLICT = (
    "Current version is 2, not the one you named; nothing changed. Read the "
    "newest version, redo your change and try again"
)
_ARTIFACT_CONFLICT = (
    "Current version is 2; nothing changed. Read it, redo your change and try again"
)


@pytest.fixture(params=[_Library(), _Artifact()], ids=["library", "artifact"])
def family(request: pytest.FixtureRequest) -> _Family:
    return request.param


def _publish_packets(parts: Sequence[object]) -> list[packets.PacketObj]:
    """The publish cards of streamed parts or replayed packets, and their
    section ends."""
    objects = [
        part.obj if isinstance(part, packets.Packet) else part
        for part in parts
        if isinstance(part, (packets.Packet, BaseModel))
    ]
    card = (packets.PublishFilesStart, packets.PublishFilesEnd)
    return [
        obj
        for index, obj in enumerate(objects)
        if isinstance(obj, card)
        or (
            isinstance(obj, packets.SectionEnd)
            and index > 0
            and isinstance(objects[index - 1], card)
        )
    ]


@pytest.mark.usefixtures("node")
def test_a_publish_gives_the_same_card_rows_and_message_files_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    family: _Family,
) -> None:
    chat = _sandbox_chat(db_session, user, monkeypatch, "Report")
    ref = chat.ref(db_session)
    for path, data in (("out/report.csv", b"a,b\n"), ("a.md", b"a"), ("b.md", b"b")):
        sandbox.write_file(ref, path, data)
    llm = family.llm(
        [
            family.publish("one", ["out/report.csv"], "Report"),
            family.publish("two", ["a.md", "b.md"]),
            Delta(content="Done."),
        ]
    )
    parts = chat.send(llm)

    live = _publish_packets(parts)
    (
        first_start,
        first_end,
        first_section_end,
        second_start,
        second_end,
        second_section_end,
    ) = live
    assert first_start == packets.PublishFilesStart(
        files=[PublishFileArgument(path="out/report.csv", title="Report")]
    )
    assert second_start == packets.PublishFilesStart(
        files=[PublishFileArgument(path="a.md"), PublishFileArgument(path="b.md")]
    )
    assert first_section_end == second_section_end == packets.SectionEnd()
    assert isinstance(first_end, packets.PublishFilesEnd)
    assert isinstance(second_end, packets.PublishFilesEnd)
    assert first_end.error is None and second_end.error is None
    # Each card lists only the files that its own call published.
    assert [(file.name, file.title, file.version) for file in first_end.files] == [
        ("report.csv", "Report", 1)
    ]
    assert [(file.name, file.title, file.version) for file in second_end.files] == [
        ("a.md", None, 1),
        ("b.md", None, 1),
    ]
    published = [*first_end.files, *second_end.files]
    [replayed] = chat.replayed(db_session)
    assert _publish_packets(replayed) == live
    db_session.expire_all()
    for call_id, file in zip(("one", "two", "two"), published, strict=True):
        assert file.artifact_id is not None and file.version is not None
        artifact = db_session.get_one(ChatArtifact, file.artifact_id)
        assert artifact.chat_session_id == chat.chat_session_id
        assert artifact_url(file.artifact_id, file.version) in last_tool_text(
            llm, call_id
        )
    [answer] = db_session.scalars(
        select(ChatMessage).where(
            ChatMessage.chat_session_id == chat.chat_session_id,
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
    )
    assert [descriptor["id"] for descriptor in answer.files or []] == [
        file.file_id for file in published
    ]


@pytest.mark.usefixtures("node")
def test_a_failed_publish_publishes_nothing_and_ends_its_card_with_the_error(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    family: _Family,
) -> None:
    chat = _sandbox_chat(db_session, user, monkeypatch, "Report")
    sandbox.write_file(chat.ref(db_session), "a.md", b"a")
    parts = chat.send(
        family.llm(
            [family.publish("publish", ["a.md", "missing.md"]), Delta(content="Done.")]
        )
    )

    start, end, section_end = _publish_packets(parts)
    assert start == packets.PublishFilesStart(
        files=[PublishFileArgument(path="a.md"), PublishFileArgument(path="missing.md")]
    )
    assert isinstance(end, packets.PublishFilesEnd)
    assert end.files == [] and end.error is not None and "missing.md" in end.error
    assert section_end == packets.SectionEnd()
    assert not db_session.scalars(
        select(ChatArtifact).where(ChatArtifact.chat_session_id == chat.chat_session_id)
    ).all()


@pytest.mark.usefixtures("node", "sandbox")
def test_a_list_filters_pages_and_links_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    source = _chat(db_session, user, "Reports")
    for name in ("report.pdf", "data.csv", "deck.pptx"):
        _publish(source, name, name.encode())
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [
            family.list("sheets", "sheet", 10, None),
            family.list("first", None, 2, None),
            Delta(content="Done."),
        ]
    )
    parts = chat.send(llm)

    sheets = ArtifactList.model_validate_json(last_tool_text(llm, "sheets"))
    assert [entry.file_name for entry in sheets.files] == ["data.csv"]
    [entry] = sheets.files
    assert entry.url == artifact_url(entry.library_file_id, 1)
    first = ArtifactList.model_validate_json(last_tool_text(llm, "first"))
    assert [entry.file_name for entry in first.files] == ["deck.pptx", "data.csv"]
    assert first.next_cursor is not None

    llm = family.llm(
        [
            family.list("rest", None, 2, first.next_cursor),
            family.list("bad", None, 2, "junk"),
            Delta(content="Done."),
        ]
    )
    parts = chat.send(llm)
    rest = ArtifactList.model_validate_json(last_tool_text(llm, "rest"))
    assert [entry.file_name for entry in rest.files] == ["report.pdf"]
    assert rest.next_cursor is None
    assert last_tool_text(llm, "bad").startswith("The cursor is not a next_cursor")
    # A failed list ends on the generic card, never a publish card.
    assert _publish_packets(parts) == []
    calls: dict[tuple[int, int], list[packets.PacketObj]] = {}
    for part in parts:
        if isinstance(part, packets.Packet):
            calls.setdefault(
                (part.placement.turn_index, part.placement.tab_index), []
            ).append(part.obj)
    [bad] = [
        objects
        for objects in calls.values()
        if any(
            isinstance(obj, packets.CustomToolArgs) and "junk" in str(obj.tool_args)
            for obj in objects
        )
    ]
    assert isinstance(bad[0], packets.CustomToolStart)
    assert bad[-1] == packets.SectionEnd()


@pytest.mark.usefixtures("sandbox")
def test_a_read_copies_the_newest_or_a_named_version_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    family: _Family,
) -> None:
    source = _chat(db_session, user, "Reports")
    _publish(source, "report.md", b"first")
    newest = _publish(source, "report.md", b"second")
    artifact_id = _artifact_id(newest)
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [
            family.read("newest", artifact_id, None, "work"),
            family.read("old", artifact_id, 1, "work"),
            Delta(content="Done."),
        ]
    )
    chat.send(llm)

    [copied] = MaterializedItems.model_validate_json(
        last_tool_text(llm, "newest")
    ).items
    assert (copied.path, copied.version_number, copied.url) == (
        "work/report.md",
        2,
        artifact_url(artifact_id, 2),
    )
    [old] = MaterializedItems.model_validate_json(last_tool_text(llm, "old")).items
    assert (old.path, old.version_number) == ("work/report (1).md", 1)
    ref = chat.ref(db_session)
    assert _vm_file(node, ref, "work/report.md") == b"second"
    assert _vm_file(node, ref, "work/report (1).md") == b"first"


@pytest.mark.usefixtures("sandbox", "node")
def test_a_read_of_a_missing_version_names_the_version_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    source = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(source, "report.md", b"first"))
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [family.read("missing", artifact_id, 9, "work"), Delta(content="Done.")]
    )
    chat.send(llm)

    assert last_tool_text(llm, "missing") == (
        f"No file was copied:\n- No version 9 of {artifact_id}; its newest is 1"
    )


@pytest.mark.usefixtures("sandbox")
def test_an_artifact_read_takes_urls_and_file_ids_in_path_and_paths(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    source = _chat(db_session, user, "Reports")
    first = _publish(source, "report.md", b"first")
    _publish(source, "report.md", b"second")
    notes = _publish(source, "notes.md", b"notes")
    artifact_id = _artifact_id(first)
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = ChatLLM(
        [
            tool_step(
                ArtifactTool.NAME,
                "read",
                {
                    "action": "read",
                    "path": artifact_url(artifact_id, 1),
                    "paths": [f"/app/artifacts/{artifact_id}", notes],
                    "out_dir": "work",
                },
            ),
            Delta(content="Done."),
        ],
        family=ToolFamily.CLAUDE,
    )
    chat.send(llm)

    items = MaterializedItems.model_validate_json(last_tool_text(llm, "read")).items
    assert [(item.path, item.version_number) for item in items] == [
        ("work/report.md", 1),
        ("work/report (1).md", 2),
        ("work/notes.md", 1),
    ]
    ref = chat.ref(db_session)
    assert _vm_file(node, ref, "work/report.md") == b"first"
    assert _vm_file(node, ref, "work/report (1).md") == b"second"
    assert _vm_file(node, ref, "work/notes.md") == b"notes"


@pytest.mark.usefixtures("node")
def test_a_claude_program_finds_the_artifact_tool_and_publishes_with_it(
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    sandbox.write_file(chat.ref(db_session), "out/a.md", b"# A\n")
    llm = ChatLLM(
        [
            code_step(
                CLAUDE_CODE_MODE,
                "code",
                "matches = await search_tools('publish a file')\n"
                "print([match['name'] for match in matches])\n"
                "r = await tools.artifact__artifact(file_path='out/a.md')\n"
                "print(r['files'][0]['url'])\n",
            ),
            Delta(content="Done."),
        ],
        family=ToolFamily.CLAUDE,
    )
    parts = chat.send(llm, code_mode=True)

    [description] = [
        tool["function"]["description"]
        for tool in llm.requests[0]["tools"]
        if tool["function"]["name"] == CLAUDE_CODE_MODE.run_name
    ]
    assert "\n  - artifact: Give files from the VM to the user" in description
    assert "artifact__artifact" not in description
    db_session.expire_all()
    [artifact] = db_session.scalars(
        select(ChatArtifact).where(ChatArtifact.chat_session_id == chat.chat_session_id)
    ).all()
    text = last_tool_text(llm, "code")
    assert "'artifact__artifact'" in text
    assert artifact_url(artifact.id, 1) in text
    assert any(
        isinstance(part, packets.Packet)
        and isinstance(part.obj, packets.PublishFilesEnd)
        and [file.artifact_id for file in part.obj.files] == [artifact.id]
        for part in parts
    )


@pytest.mark.usefixtures("node")
def test_a_replace_from_another_chat_versions_its_artifact_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    family: _Family,
) -> None:
    """Chat B adds version 2 to chat A's report: the artifact keeps its name,
    path and title, A's panel shows the new version, B's card and message
    files hold it, and a hard delete of B keeps it while one of A deletes
    it."""
    chat_a = _chat(db_session, user, "Reports")
    first = save_chat_artifact(
        b"v1",
        name="report.md",
        mime_type="text/markdown",
        title="Report",
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=chat_a, path=f"{session_workspace(chat_a)}/report.md"
        ),
    )
    assert first.artifact_id is not None
    chat_b = _sandbox_chat(db_session, user, monkeypatch, "Today")
    # The extension matches in any case.
    sandbox.write_file(chat_b.ref(db_session), "draft-v2.MD", b"v2")
    llm = family.llm(
        [
            family.replace("replace", first.artifact_id, "draft-v2.MD", 1, False),
            Delta(content="Done."),
        ]
    )
    parts = chat_b.send(llm)

    start, end, section_end = _publish_packets(parts)
    assert start == packets.PublishFilesStart(
        files=[PublishFileArgument(path="draft-v2.MD")]
    )
    assert isinstance(end, packets.PublishFilesEnd) and end.error is None
    [second] = end.files
    assert (
        second.artifact_id,
        second.version,
        second.chat_id,
        second.name,
        second.title,
        second.path,
    ) == (first.artifact_id, 2, chat_a, "report.md", "Report", first.path)
    assert section_end == packets.SectionEnd()
    [replayed] = chat_b.replayed(db_session)
    assert _publish_packets(replayed) == [start, end, section_end]
    [_, replayed_end, _] = _publish_packets(replayed)
    assert isinstance(replayed_end, packets.PublishFilesEnd)
    assert replayed_end.files[0].chat_id == chat_a
    assert artifact_url(first.artifact_id, 2) in last_tool_text(llm, "replace")
    # Chat A's panel lists the new version; chat B's answer holds it.
    db_session.expire_all()
    [listed] = get_chat_published_files(chat_a, db_session)
    assert (listed.file_id, listed.version) == (second.file_id, 2)
    [answer] = db_session.scalars(
        select(ChatMessage).where(
            ChatMessage.chat_session_id == chat_b.chat_session_id,
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
    )
    assert [descriptor["id"] for descriptor in answer.files or []] == [second.file_id]

    store = get_default_file_store()
    delete_chat_session_by_id(chat_b.chat_session_id, hard_delete=True, user=user)
    assert store.read_file(second.file_id).read() == b"v2"
    db_session.expire_all()
    [listed] = get_chat_published_files(chat_a, db_session)
    assert listed.file_id == second.file_id
    # Library files outlive the chat that made them.
    delete_chat_session_by_id(chat_a, hard_delete=True, user=user)
    db_session.expire_all()
    assert db_session.get(FileRecord, second.file_id) is not None


@pytest.mark.usefixtures("node")
def test_a_replace_that_names_a_version_above_the_newest_says_they_differ(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
) -> None:
    source = _chat(db_session, user, "Reports")
    _publish(source, "report.md", b"v1")
    artifact_id = _artifact_id(_publish(source, "report.md", b"v2"))
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    sandbox.write_file(chat.ref(db_session), "mine.md", b"mine")
    family = _Library()
    llm = family.llm(
        [
            family.replace("ahead", artifact_id, "mine.md", 5, False),
            Delta(content="Done."),
        ]
    )
    chat.send(llm)

    assert last_tool_text(llm, "ahead") == (
        "report.md has no version 5; its newest is v2. Read v2 into your work "
        "directory and edit that copy."
    )


@pytest.mark.usefixtures("node")
def test_a_replace_from_an_old_base_conflicts_and_force_overwrites(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    family: _Family,
) -> None:
    """A replace based on v1 of a file whose v2 changed the same line saves
    nothing and gets the markers; force saves the copy as it is."""
    source = _chat(db_session, user, "Reports")
    _publish(source, "report.md", b"v1")
    artifact_id = _artifact_id(_publish(source, "report.md", b"v2"))
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    ref = chat.ref(db_session)
    sandbox.write_file(ref, "mine.md", b"mine")
    records = db_session.scalars(select(func.count(FileRecord.file_id))).one()
    llm = family.llm(
        [
            family.replace("stale", artifact_id, "mine.md", 1, False),
            Delta(content="Done."),
        ]
    )
    chat.send(llm)

    [conflict] = ArtifactPublished.model_validate_json(
        last_tool_text(llm, "stale")
    ).files
    assert (conflict.status, conflict.version_number) == ("conflict", 2)
    assert sandbox.read_file(ref, "mine.md", max_bytes=1000) == (
        b"<<<<<<< library v2\nv2\n=======\nmine\n>>>>>>> your copy\n"
    )
    db_session.expire_all()
    # The conflict left no file record.
    assert db_session.scalars(select(func.count(FileRecord.file_id))).one() == records

    sandbox.write_file(ref, "mine.md", b"mine")
    llm = family.llm(
        [
            family.replace("forced", artifact_id, "mine.md", 1, True),
            Delta(content="Done."),
        ]
    )
    parts = chat.send(llm)
    [forced] = ArtifactPublished.model_validate_json(
        last_tool_text(llm, "forced")
    ).files
    assert (forced.status, forced.version_number) == ("saved", 3)
    [forced_end] = [
        obj
        for obj in _publish_packets(parts)
        if isinstance(obj, packets.PublishFilesEnd)
    ]
    assert [file.version for file in forced_end.files] == [3]


@pytest.mark.usefixtures("node")
def test_a_replace_reads_the_type_from_the_normalized_path(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    family: _Family,
) -> None:
    """A trailing slash or dot names the same file, so the type check passes
    and the file publishes."""
    artifact_id = _artifact_id(
        _publish(_chat(db_session, user, "Reports"), "report.md", b"v1")
    )
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    sandbox.write_file(chat.ref(db_session), "draft.md", b"v2")
    llm = family.llm(
        [
            family.replace("slash", artifact_id, "draft.md/", 1, False),
            family.replace("dot", artifact_id, "./draft.md/.", 2, False),
            Delta(content="Done."),
        ]
    )
    parts = chat.send(llm)

    # The second call names the same file, which already is v2.
    assert [
        (obj.error, [file.version for file in obj.files])
        for obj in _publish_packets(parts)
        if isinstance(obj, packets.PublishFilesEnd)
    ] == [(None, [2]), (None, [])]


@pytest.mark.usefixtures("sandbox")
def test_a_replace_of_a_file_that_is_not_yours_never_starts_the_vm(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    make_test_user: MakeTestUser,
) -> None:
    stranger = make_test_user("artifact_tools_replace_stranger")
    theirs = _artifact_id(_publish(_chat(db_session, stranger), "a.md", b"a"))
    in_deleted = _artifact_id(_publish(_chat(db_session, user), "b.md", b"b"))
    _delete(db_session, user, in_deleted)
    calling = _chat(db_session, user)
    tool = LibraryReplaceLibraryFileTool(_turn(user, calling))
    for artifact_id in (theirs, in_deleted, uuid4()):
        result = _call(tool, {"library_file_id": str(artifact_id), "file": "x.md"})
        assert result.is_error
        assert result.content == f"No published file {artifact_id} in your chats"

    mine = _publish(_chat(db_session, user), "report.md", b"v1")
    refusal = (
        "draft.txt is not a file of the type of report.md; a new version keeps "
        "the file's name and type, so publish it as a new file instead"
    )
    other_type = _call(
        tool, {"library_file_id": str(_artifact_id(mine)), "file": "out/draft.txt"}
    )
    assert other_type.content == refusal
    other_type = _call(
        ArtifactTool(_turn(user, calling, ToolFamily.CLAUDE)),
        {"file_path": "out/draft.txt", "url": artifact_url(_artifact_id(mine), 1)},
    )
    assert other_type.content == refusal
    assert node.agent.create_calls == 0


def _requests(db_session: Session, chat_session_id: UUID) -> list[ApprovalRequest]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(ApprovalRequest)
            .where(ApprovalRequest.chat_session_id == chat_session_id)
            .order_by(ApprovalRequest.created_at)
        )
    )


def _decide(
    db_session: Session, chat: SandboxChat, choice: ApprovalChoice
) -> ApprovalRequest:
    """Decide the chat's open request, and wait until its resumed response
    completes."""
    [request] = [
        request
        for request in _requests(db_session, chat.chat_session_id)
        if request.decision is None
    ]
    with get_session_with_current_tenant() as session:
        decide_approval(
            approval_id=request.id,
            body=ChatApprovalDecisionRequest(decision=choice),
            request=Request({"type": "http", "headers": []}),
            user=chat.user,
            db_session=session,
        )

    def completed() -> bool:
        with get_session_with_current_tenant() as session:
            status = session.get_one(ChatMessage, request.chat_message_id)
        return status.response_status == RunStatus.COMPLETE

    _wait_until(completed)
    assert chat_turn_work.wait_idle(timeout=30)
    return request


def _report(chat_session_id: UUID, data: bytes) -> PublishedFile:
    return save_chat_artifact(
        data,
        name="report.pdf",
        mime_type="application/pdf",
        title=None,
        thumbnail=b"thumb-" + data,
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=chat_session_id,
            path=f"{session_workspace(chat_session_id)}/report.pdf",
        ),
    )


@pytest.mark.usefixtures("node", "sandbox")
def test_a_delete_from_another_chat_asks_then_deletes_the_file(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    """The card names the file, its version count and its chat; after the
    approval, the file, its versions and their stored files are gone, and
    the owning chat's panel leaves it out."""
    chat_a = _chat(db_session, user, "Q3 planning")
    first = _report(chat_a, b"v1")
    second = _report(chat_a, b"v2")
    assert first.artifact_id is not None
    artifact_id = first.artifact_id
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm([family.delete("delete", artifact_id), Delta(content="Done.")])
    # The resumed response runs after the send returns.
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    assert _stops(chat.send(llm)) == [packets.AWAITING_USER]

    [request] = _requests(db_session, chat.chat_session_id)
    assert (request.display_name, request.arguments) == (
        "Delete report.pdf. This cannot be undone.",
        {"Delete": ["report.pdf (2 versions) from chat \u201cQ3 planning\u201d"]},
    )
    assert (
        request.integration_id,
        request.integration_action_id,
        request.builtin_action,
    ) == (None, None, "onyx:artifacts.delete")
    assert db_session.get(ChatArtifact, artifact_id) is not None

    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    [result] = ManageResults.model_validate_json(last_tool_text(llm, "delete")).results
    assert (result.ok, result.file_name, result.deleted) == (
        True,
        "report.pdf",
        True,
    )
    assert _deleted(db_session, artifact_id)
    assert not db_session.scalars(
        select(FileRecord.file_id).where(
            FileRecord.file_id.in_([first.file_id, second.file_id])
        )
    ).all()
    assert get_chat_published_files(chat_a, db_session) == []


@pytest.mark.usefixtures("node", "sandbox")
def test_a_delete_of_a_file_that_is_not_yours_asks_with_only_its_id(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    make_test_user: MakeTestUser,
    family: _Family,
) -> None:
    """The card shows the target as given and nothing of the other user's
    file; the approved call finds no file and deletes nothing."""
    stranger = make_test_user("artifact_tools_delete_stranger")
    theirs = _artifact_id(_publish(_chat(db_session, stranger), "a.md", b"a"))
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm([family.delete("theirs", theirs), Delta(content="Done.")])
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    assert _stops(chat.send(llm)) == [packets.AWAITING_USER]

    [request] = _requests(db_session, chat.chat_session_id)
    assert (request.display_name, request.arguments) == (
        f"Delete {theirs}. This cannot be undone.",
        {"Delete": [f"{theirs} (not found yet)"]},
    )
    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    assert f"No published file {theirs} in your chats" in last_tool_text(llm, "theirs")
    assert db_session.get(ChatArtifact, theirs) is not None


@pytest.mark.usefixtures("node", "sandbox")
def test_a_delete_asks_every_time_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
) -> None:
    """A delete cannot be undone, so its card offers no "Approve for this
    chat"; a chat approval counts once, and the next delete, by the other
    family, asks again."""
    source = _chat(db_session, user, "Reports")
    first = _artifact_id(_publish(source, "a.md", b"a"))
    second = _artifact_id(_publish(source, "b.md", b"b"))
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    library_llm = _Library().llm(
        [_Library().delete("one", first), Delta(content="Done.")]
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: library_llm
    )
    parts = list(chat.send(library_llm))
    assert _stops(parts) == [packets.AWAITING_USER]
    [card] = [
        obj
        for part in parts
        for obj in [part.obj if isinstance(part, packets.Packet) else part]
        if isinstance(obj, packets.ToolApprovalRequest)
    ]
    assert not card.can_approve_for_chat
    _decide(db_session, chat, ApprovalChoice.APPROVE_SESSION)
    assert _deleted(db_session, first)

    artifact_llm = _Artifact().llm(
        [_Artifact().delete("two", second), Delta(content="Done.")]
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: artifact_llm
    )
    assert _stops(chat.send(artifact_llm)) == [packets.AWAITING_USER]
    db_session.expire_all()
    assert not _deleted(db_session, second)
    assert len(_requests(db_session, chat.chat_session_id)) == 2


@pytest.mark.usefixtures("node", "sandbox")
def test_a_turn_that_runs_without_asking_refuses_a_delete(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    artifact_id = _artifact_id(_publish(_chat(db_session, user), "a.md", b"a"))
    chat_session_id = _chat(db_session, user, "Eval")
    llm = family.llm([family.delete("delete", artifact_id), Delta(content="Done.")])
    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", False)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    parts = list(
        handle_stream_message_objects(
            new_msg_req=SendMessageRequest(
                message="Clean up.", chat_session_id=chat_session_id, stream=True
            ),
            user=user,
            approval_mode=ApprovalMode.RUN_WITHOUT_ASKING,
        )
    )

    assert _stops(parts) != [packets.AWAITING_USER]
    assert "this run cannot ask for it, so it did not run" in last_tool_text(
        llm, "delete"
    )
    assert _requests(db_session, chat_session_id) == []
    assert not _deleted(db_session, artifact_id)


@pytest.mark.usefixtures("sandbox")
def test_a_publish_after_a_delete_makes_a_new_file(
    db_session: Session, user: User
) -> None:
    """A publish of a deleted file's VM path makes a new file: no link of
    the deleted file opens the new content."""
    source = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(source, "a.md", b"v1"))
    result = _call(
        LibraryManageLibraryTool(_turn(user, _chat(db_session, user))),
        {
            "operations": [
                {
                    "operation": "delete",
                    "target": {"library_file_id": str(artifact_id)},
                }
            ]
        },
    )
    assert not result.is_error, result.content
    assert _deleted(db_session, artifact_id)
    file_id = _publish(source, "a.md", b"v2")
    version = db_session.scalars(
        select(ChatArtifactVersion).where(ChatArtifactVersion.file_id == file_id)
    ).one()
    assert version.artifact_id != artifact_id
    assert version.version == 1


@pytest.mark.usefixtures("sandbox")
def test_a_stop_after_the_first_delete_keeps_the_next_file(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, user: User
) -> None:
    """A Stop ends the call between operations, as in materialize: the
    started delete ends, and the next one does not start."""
    source = _chat(db_session, user, "Reports")
    first = _artifact_id(_publish(source, "a.md", b"a"))
    second = _artifact_id(_publish(source, "b.md", b"b"))
    signal = CancellationSignal()
    real_delete = artifact_operations.delete_owned_library_items

    def delete_then_stop(
        user_id: UUID, items: list[library_db.LibraryItemRef]
    ) -> library_db.LibraryDeleteResult:
        deleted = real_delete(user_id, items)
        signal.cancel("user")
        return deleted

    monkeypatch.setattr(
        artifact_operations, "delete_owned_library_items", delete_then_stop
    )
    with pytest.raises(AgentCancelled):
        _call(
            LibraryManageLibraryTool(_turn(user, _chat(db_session, user))),
            {
                "operations": [
                    {"operation": "delete", "target": {"library_file_id": str(first)}},
                    {"operation": "delete", "target": {"library_file_id": str(second)}},
                ]
            },
            signal,
        )

    assert _deleted(db_session, first)
    assert not _deleted(db_session, second)


def test_the_delete_card_tells_apart_same_name_files_by_their_folders(
    db_session: Session, user: User
) -> None:
    source = _chat(db_session, user, "Reports")
    artifact_ids = [
        save_chat_artifact(
            b"report",
            name="report.md",
            mime_type="text/plain",
            target=ArtifactAtPath(
                chat_session_id=source,
                path=f"{session_workspace(source)}/{folder}/report.md",
            ),
            title=None,
            thumbnail=None,
            preview_pdf=None,
        ).artifact_id
        for folder in ("q3", "q4")
    ]

    targets = [
        LibraryFileTarget(library_file_id=artifact_id)
        for artifact_id in artifact_ids
        if artifact_id is not None
    ]

    both = artifact_operations.delete_approval_details(
        user.id,
        ManageLibraryArguments(
            operations=[
                DeleteOperation(operation="delete", target=target) for target in targets
            ]
        ),
    )
    one = artifact_operations.delete_approval_details(
        user.id,
        ManageLibraryArguments(
            operations=[
                DeleteOperation(operation="delete", target=targets[0]),
                RenameOperation(operation="rename", target=targets[1], new_name="a.md"),
            ]
        ),
    )

    assert both is not None and one is not None
    assert both.payload == {
        "Delete": [
            "q3/report.md (1 version) from chat \u201cReports\u201d",
            "q4/report (2).md (1 version) from chat \u201cReports\u201d",
        ]
    }
    assert one.display_name == "Delete q3/report.md. This cannot be undone."
    assert one.payload == {
        "Delete": ["q3/report.md (1 version) from chat \u201cReports\u201d"],
        "Also in this call": [
            "rename q4/report (2).md from chat \u201cReports\u201d to a.md"
        ],
    }


def test_the_delete_card_names_the_chat_of_each_other_operations_file(
    db_session: Session, user: User
) -> None:
    deleted = _artifact_id(
        _publish(_chat(db_session, user, "Reports"), "notes.md", b"a")
    )
    renamed = _artifact_id(
        _publish(_chat(db_session, user, "Drafts"), "notes.md", b"b")
    )

    card = artifact_operations.delete_approval_details(
        user.id,
        ManageLibraryArguments(
            operations=[
                DeleteOperation(
                    operation="delete",
                    target=LibraryFileTarget(library_file_id=deleted),
                ),
                RenameOperation(
                    operation="rename",
                    target=LibraryFileTarget(library_file_id=renamed),
                    new_name="final.md",
                ),
            ]
        ),
    )

    assert card is not None
    assert card.payload == {
        "Delete": ["notes.md (1 version) from chat \u201cReports\u201d"],
        "Also in this call": [
            "rename notes (2).md from chat \u201cDrafts\u201d to final.md"
        ],
    }


def test_a_delete_of_a_file_that_is_not_found_yet_still_asks(
    db_session: Session, user: User
) -> None:
    """Another chat can still publish the version or the file, so the card
    names the artifact of a missing version and shows a target that finds
    nothing as given."""
    artifact_id = _artifact_id(_publish(_chat(db_session, user), "a.md", b"v1"))
    missing = uuid4()

    card = artifact_operations.delete_approval_details(
        user.id,
        ManageLibraryArguments(
            operations=[
                DeleteOperation(
                    operation="delete",
                    target=LibraryFileTarget(
                        library_file_id=artifact_id, version_number=2
                    ),
                ),
                DeleteOperation(
                    operation="delete",
                    target=LibraryFileTarget(library_file_id=missing),
                ),
            ]
        ),
    )

    assert card is not None
    assert card.display_name == "Delete 2 published files. This cannot be undone."
    assert card.payload == {
        "Delete": [
            "a.md (version 2 not published yet; the file is deleted with every version)",
            f"{missing} (not found yet)",
        ]
    }


def test_the_delete_card_cuts_a_long_path_and_chat_title_as_the_list_does(
    db_session: Session, user: User
) -> None:
    title = "T" * (ARTIFACTS_CHAT_TITLE_MAX_CHARS + 50)
    source = _chat(db_session, user, title)
    folder = "/".join(f"folder{index:02d}" for index in range(40))
    artifact_ids = [
        save_chat_artifact(
            b"report",
            name=name,
            mime_type="text/plain",
            target=ArtifactAtPath(
                chat_session_id=source,
                path=f"{session_workspace(source)}/{folder}/{name}",
            ),
            title=None,
            thumbnail=None,
            preview_pdf=None,
        ).artifact_id
        for name in ("report.md", "notes.md")
    ]
    deleted, renamed = [
        LibraryFileTarget(library_file_id=artifact_id)
        for artifact_id in artifact_ids
        if artifact_id is not None
    ]
    shown = [
        "\u2026" + path[-(ARTIFACTS_PATH_MAX_CHARS - 1) :]
        for path in (f"{folder}/report.md", f"{folder}/notes.md")
    ]
    assert len(folder) > ARTIFACTS_PATH_MAX_CHARS

    card = artifact_operations.delete_approval_details(
        user.id,
        ManageLibraryArguments(
            operations=[
                DeleteOperation(operation="delete", target=deleted),
                RenameOperation(operation="rename", target=renamed, new_name="b.md"),
            ]
        ),
    )

    assert card is not None
    assert card.display_name == f"Delete {shown[0]}. This cannot be undone."
    assert card.payload == {
        "Delete": [
            f"{shown[0]} (1 version) from chat "
            f"\u201c{title[:ARTIFACTS_CHAT_TITLE_MAX_CHARS]}\u201d"
        ],
        "Also in this call": [
            f"rename {shown[1]} from chat "
            f"\u201c{title[:ARTIFACTS_CHAT_TITLE_MAX_CHARS]}\u201d to b.md"
        ],
    }


def test_a_delete_of_the_version_that_an_earlier_update_makes_asks(
    db_session: Session, user: User
) -> None:
    """The update makes version 2 of a.md, which the delete names: the card
    shows that version as not published yet, so the call never deletes
    unasked."""
    source = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(source, "a.md", b"v1"))
    other = _publish(source, "b.md", b"b")
    tool = LibraryManageLibraryTool(_turn(user, _chat(db_session, user)))

    card = tool.approval_details(
        {
            "operations": [
                {
                    "operation": "update",
                    "library_file_id": str(artifact_id),
                    "file_uri": {"file_id": other},
                },
                {
                    "operation": "delete",
                    "target": {
                        "library_file_id": str(artifact_id),
                        "version_number": 2,
                    },
                },
            ]
        }
    )

    assert card is not None
    assert card.payload == {
        "Delete": [
            "a.md (version 2 not published yet; the file is deleted with every version)"
        ],
        "Also in this call": [
            f"add {other} as a new version of a.md from chat \u201cReports\u201d"
        ],
    }


def test_the_delete_card_names_the_new_name_of_a_restore_or_update(
    db_session: Session, user: User
) -> None:
    source = _chat(db_session, user, "Reports")
    deleted = _artifact_id(_publish(source, "gone.md", b"x"))
    artifact_id = _artifact_id(_publish(source, "a.md", b"v1"))
    other = _publish(source, "b.md", b"b")

    card = artifact_operations.delete_approval_details(
        user.id,
        ManageLibraryArguments(
            operations=[
                DeleteOperation(
                    operation="delete",
                    target=LibraryFileTarget(library_file_id=deleted),
                ),
                UpdateOperation(
                    operation="update",
                    library_file_id=artifact_id,
                    file_uri=FileUri(file_id=other),
                    file_name="c.md",
                ),
                RestoreVersionOperation(
                    operation="restore_version",
                    library_file_id=artifact_id,
                    version_number=1,
                    file_name="d.md",
                ),
            ]
        ),
    )

    assert card is not None and card.payload is not None
    assert card.payload["Also in this call"] == [
        f"add {other} as a new version of a.md from chat \u201cReports\u201d and rename it to c.md",
        "restore version 1 of a.md from chat \u201cReports\u201d and rename it to d.md",
    ]


def test_a_failed_delete_keeps_the_newest_version_and_its_number(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, user: User
) -> None:
    """The versions go oldest first and the first failure stops the
    delete, so the newest version stays, and a later publish never takes
    the number of a deleted version."""
    source = _chat(db_session, user, "Reports")
    first = _publish(source, "a.md", b"v1")
    artifact_id = _artifact_id(first)
    _publish(source, "a.md", b"v2")
    store_type = type(get_default_file_store())
    real_delete_file = store_type.delete_file

    def fail_on_the_first_version(
        store: FileStore,
        file_id: str,
        error_on_missing: bool = True,
        db_session: Session | None = None,
    ) -> None:
        if file_id == first:
            raise RuntimeError("The store is down")
        real_delete_file(store, file_id, error_on_missing, db_session)

    monkeypatch.setattr(store_type, "delete_file", fail_on_the_first_version)
    with pytest.raises(RuntimeError):
        library_db.delete_chat_artifact(artifact_id)
    monkeypatch.undo()

    third = _publish(source, "a.md", b"v3")
    assert _artifact_id(third) == artifact_id
    assert sorted(
        db_session.scalars(
            select(ChatArtifactVersion.version).where(
                ChatArtifactVersion.artifact_id == artifact_id
            )
        )
    ) == [1, 2, 3]


def test_a_delete_that_stopped_after_its_files_never_lends_its_id_to_a_publish(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, user: User
) -> None:
    """A delete that removed every file but not the artifact row leaves a
    row without a version. A publish at its path makes a new artifact, so
    the deleted artifact's links never open the new file, and a save by
    its ID finds nothing."""
    source = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(source, "a.md", b"v1"))
    real_delete_files = library_db.delete_chat_artifact_files

    def delete_then_stop(
        file_ids: Sequence[str],
    ) -> None:
        real_delete_files(file_ids)
        raise RuntimeError("The pod stopped")

    monkeypatch.setattr(library_db, "delete_chat_artifact_files", delete_then_stop)
    with pytest.raises(RuntimeError):
        library_db.delete_chat_artifact(artifact_id)
    monkeypatch.undo()
    db_session.expire_all()
    assert db_session.get(ChatArtifact, artifact_id) is not None

    with pytest.raises(ArtifactNotFound):
        save_chat_artifact(
            b"by id",
            name="a.md",
            mime_type="text/plain",
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=ArtifactById(artifact_id=artifact_id),
        )
    republished = _publish(source, "a.md", b"new")
    new_id = _artifact_id(republished)
    assert new_id != artifact_id
    db_session.expire_all()
    assert db_session.get(ChatArtifact, artifact_id) is None
    assert db_session.scalars(
        select(ChatArtifactVersion.version).where(
            ChatArtifactVersion.artifact_id == new_id
        )
    ).all() == [1]


@pytest.mark.usefixtures("node", "sandbox")
def test_a_delete_by_the_newest_version_asks_then_removes_the_file(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    """Every url that the tools return names a version; the newest one's
    deletes the whole file."""
    source = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(source, "a.md", b"v1"))
    _publish(source, "a.md", b"v2")
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [family.delete("delete", artifact_id, version=2), Delta(content="Done.")]
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    assert _stops(chat.send(llm)) == [packets.AWAITING_USER]

    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    [result] = ManageResults.model_validate_json(last_tool_text(llm, "delete")).results
    assert (result.ok, result.deleted) == (True, True)
    assert _deleted(db_session, artifact_id)


@pytest.mark.usefixtures("node", "sandbox")
def test_a_delete_by_an_older_version_asks_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    source = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(source, "a.md", b"v1"))
    _publish(source, "a.md", b"v2")
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [family.delete("delete", artifact_id, version=1), Delta(content="Done.")]
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    assert _stops(chat.send(llm)) == [packets.AWAITING_USER]

    [request] = _requests(db_session, chat.chat_session_id)
    assert (request.display_name, request.arguments) == (
        "Delete a.md. This cannot be undone.",
        {
            "Delete": [
                "a.md version 1 (not its newest version, 2; the delete refuses it "
                "while it is not the newest)"
            ]
        },
    )
    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    assert (
        f"Version 1 of a.md is not its newest, 2; {DELETE_OF_A_VERSION}"
        in last_tool_text(llm, "delete")
    )
    db_session.expire_all()
    assert db_session.get(ChatArtifact, artifact_id) is not None


def test_a_rename_by_an_older_version_gives_the_newest_version(
    db_session: Session, user: User
) -> None:
    chat = _chat(db_session, user, "Notes")
    older = _publish(chat, "notes.md", b"v1")
    newest = _publish(chat, "notes.md", b"v2")
    artifact_id = _artifact_id(older)

    [result] = artifact_operations.manage(
        user.id,
        CancellationSignal(),
        ManageLibraryArguments.model_validate(
            {
                "operations": [
                    {
                        "operation": "rename",
                        "target": {"file_id": older},
                        "new_name": "summary.md",
                    }
                ]
            }
        ),
        conflict_message=str,
    ).results

    assert (
        result.ok,
        result.file_id,
        result.version_number,
        result.file_name,
        result.url,
    ) == (True, newest, 2, "summary.md", artifact_url(artifact_id, 2))


def test_a_rename_of_a_file_deleted_during_it_writes_no_name(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, user: User
) -> None:
    """The file is checked again when the rename writes: a file deleted
    after the lookup gets the not-found error."""
    chat = _chat(db_session, user, "Notes")
    artifact_id = _artifact_id(_publish(chat, "notes.md", b"v1"))
    real_rename = artifact_operations.rename_library_file__no_commit

    def delete_the_file_then_rename(
        session: Session, owner_id: UUID, renamed_id: UUID, name: str
    ) -> None:
        with get_session_with_current_tenant() as other:
            _delete(other, user, renamed_id)
        real_rename(session, owner_id, renamed_id, name)

    monkeypatch.setattr(
        artifact_operations,
        "rename_library_file__no_commit",
        delete_the_file_then_rename,
    )
    with pytest.raises(ToolCallException) as refused:
        artifact_operations.manage(
            user.id,
            CancellationSignal(),
            ManageLibraryArguments.model_validate(
                {
                    "operations": [
                        {
                            "operation": "rename",
                            "target": {"library_file_id": str(artifact_id)},
                            "new_name": "summary.md",
                        }
                    ]
                }
            ),
            conflict_message=str,
        )

    assert "File not found" in refused.value.llm_facing_message
    assert _deleted(db_session, artifact_id)


def test_a_rename_keeps_the_extension_by_the_lists_last_dot_rule(
    db_session: Session, user: User
) -> None:
    """The list reads a file's type from the text after the last dot, so a
    rename that adds an extension to a file without one is refused."""
    artifact_id = _artifact_id(_publish(_chat(db_session, user), "README", b"r"))

    with pytest.raises(ToolCallException) as refused:
        artifact_operations.manage(
            user.id,
            CancellationSignal(),
            ManageLibraryArguments.model_validate(
                {
                    "operations": [
                        {
                            "operation": "rename",
                            "target": {"library_file_id": str(artifact_id)},
                            "new_name": ".csv",
                        }
                    ]
                }
            ),
            conflict_message=str,
        )

    assert "README, so its name must have no extension" in (
        refused.value.llm_facing_message
    )
    db_session.expire_all()
    assert db_session.get_one(ChatArtifact, artifact_id).name == "README"


def test_a_rename_needs_a_name_before_the_extension(
    db_session: Session, user: User
) -> None:
    """A name that is only an extension has no stem, so the rename is
    refused and the file keeps its name and type."""
    artifact_id = _artifact_id(_publish(_chat(db_session, user), "chart.png", b"p"))

    with pytest.raises(ToolCallException) as refused:
        artifact_operations.manage(
            user.id,
            CancellationSignal(),
            ManageLibraryArguments.model_validate(
                {
                    "operations": [
                        {
                            "operation": "rename",
                            "target": {"library_file_id": str(artifact_id)},
                            "new_name": ".png",
                        }
                    ]
                }
            ),
            conflict_message=str,
        )

    assert "'.png' has no name before its extension" in (
        refused.value.llm_facing_message
    )
    db_session.expire_all()
    assert db_session.get_one(ChatArtifact, artifact_id).name == "chart.png"


def test_the_delete_card_lists_the_other_operations_of_the_call(
    db_session: Session, user: User
) -> None:
    """One approval covers the whole call, so the card shows what else it
    does."""
    chat = _chat(db_session, user, "Reports")
    doomed = _artifact_id(_publish(chat, "old.md", b"old"))
    kept = _artifact_id(_publish(chat, "draft.md", b"draft"))
    turn = MagicMock(spec=SandboxTurn)
    turn.user_id = user.id
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]

    details = LibraryManageLibraryTool(turn).approval_details(
        {
            "operations": [
                {"operation": "delete", "target": {"library_file_id": str(doomed)}},
                {
                    "operation": "rename",
                    "target": {"library_file_id": str(kept)},
                    "new_name": "final.md",
                },
                {
                    "operation": "restore_version",
                    "library_file_id": str(kept),
                    "version_number": 1,
                },
            ]
        }
    )

    assert details is not None
    assert details.payload == {
        "Delete": ["old.md (1 version) from chat \u201cReports\u201d"],
        "Also in this call": [
            "rename draft.md from chat \u201cReports\u201d to final.md",
            "restore version 1 of draft.md from chat \u201cReports\u201d",
        ],
    }


def test_a_rename_names_the_file_everywhere_and_later_publishes_keep_it(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
    family: _Family,
) -> None:
    """A rename shows in the list, the name sort, the panel, a copy's name
    and the card of a later publish of the same path, which keeps it. A
    name with another extension, or one that the VM would change, is
    refused."""
    _publish(_chat(db_session, user, "Other"), "b.md", b"b")
    chat = _sandbox_chat(db_session, user, monkeypatch, "Notes")
    ref = chat.ref(db_session)
    sandbox.write_file(ref, "notes.md", b"v1")
    llm = family.llm([family.publish("publish", ["notes.md"]), Delta(content="Done.")])
    chat.send(llm)
    [published] = ArtifactPublished.model_validate_json(
        last_tool_text(llm, "publish")
    ).files
    artifact_id = published.library_file_id
    assert artifact_id is not None
    published_at = db_session.get_one(ChatArtifact, artifact_id).updated_at
    sandbox.write_file(ref, "notes.md", b"v2")
    llm = family.llm(
        [
            family.rename("extension", artifact_id, "summary.txt"),
            family.rename("unsafe", artifact_id, "sum:mary.md"),
            family.rename("rename", artifact_id, "a-summary.md"),
            family.list("list", None, 10, None),
            family.read("read", artifact_id, None, "work"),
            family.publish("again", ["notes.md"]),
            Delta(content="Done."),
        ]
    )
    parts = chat.send(llm)

    assert "its name must end in '.md'" in last_tool_text(llm, "extension")
    assert "try 'sum_mary.md'" in last_tool_text(llm, "unsafe")
    assert '"file_name":"a-summary.md"' in last_tool_text(llm, "rename")
    listed = ArtifactList.model_validate_json(last_tool_text(llm, "list")).files
    assert [entry.file_name for entry in listed] == ["a-summary.md", "b.md"]
    assert listed[0].modified_at > published_at
    [copied] = MaterializedItems.model_validate_json(last_tool_text(llm, "read")).items
    assert copied.path == "work/a-summary.md"
    assert _vm_file(node, ref, "work/a-summary.md") == b"v1"
    [again] = [
        obj
        for obj in _publish_packets(parts)
        if isinstance(obj, packets.PublishFilesEnd)
    ]
    assert [(file.name, file.version) for file in again.files] == [("a-summary.md", 2)]
    db_session.expire_all()
    [panel] = get_chat_published_files(chat.chat_session_id, db_session)
    assert (panel.name, panel.version) == ("a-summary.md", 2)
    page = get_user_published_files(
        db_session,
        user.id,
        chat_session_id=None,
        filters=LibraryListFilters(),
        sort="name",
        sort_order="asc",
        limit=10,
        cursor=None,
    )
    assert page is not None
    assert [entry.file_name for entry, _ in page] == ["a-summary.md", "b.md"]


@pytest.mark.usefixtures("node", "sandbox")
def test_a_delete_batched_with_a_rename_runs_both_only_after_approval(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, user: User
) -> None:
    """One request covers the whole call: its card lists the delete, and
    nothing runs before the approval."""
    source = _chat(db_session, user, "Reports")
    doomed = _artifact_id(_publish(source, "old.md", b"old"))
    kept = _artifact_id(_publish(source, "notes.md", b"notes"))
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = ChatLLM(
        [
            tool_step(
                LibraryManageLibraryTool.NAME,
                "manage",
                {
                    "operations": [
                        {
                            "operation": "rename",
                            "target": {"library_file_id": str(kept)},
                            "new_name": "summary.md",
                        },
                        {
                            "operation": "delete",
                            "target": {"library_file_id": str(doomed)},
                        },
                    ]
                },
            ),
            Delta(content="Done."),
        ]
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    assert _stops(chat.send(llm)) == [packets.AWAITING_USER]

    [request] = _requests(db_session, chat.chat_session_id)
    assert request.display_name == "Delete old.md. This cannot be undone."
    db_session.expire_all()
    assert db_session.get_one(ChatArtifact, kept).name == "notes.md"
    assert db_session.get(ChatArtifact, doomed) is not None

    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    db_session.expire_all()
    assert db_session.get_one(ChatArtifact, kept).name == "summary.md"
    assert _deleted(db_session, doomed)


def _versions(
    db_session: Session, artifact_id: UUID
) -> list[tuple[str, str | None, str | None, str | None]]:
    """Each version's file ID, thumbnail file ID, title and reason."""
    db_session.expire_all()
    return [
        (row.file_id, row.thumbnail_file_id, row.title, row.version_reason)
        for row in db_session.scalars(
            select(ChatArtifactVersion)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        )
    ]


@pytest.mark.usefixtures("node")
def test_a_restore_and_an_update_copy_a_version_and_its_thumbnail(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    family: _Family,
) -> None:
    """A restore copies version 1 of chat A's report, with its thumbnail and
    title, into new records as version 3; an update copies another
    artifact's file as version 4 with the newest title; a replace adds
    version 5. Each keeps its reason and the name, and shows the generic
    card."""
    chat_a = _chat(db_session, user, "Reports")
    path = f"{session_workspace(chat_a)}/report.md"
    first = save_chat_artifact(
        b"v1",
        name="report.md",
        mime_type="text/markdown",
        title="First",
        thumbnail=b"thumb-1",
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=chat_a,
            path=path,
        ),
    )
    save_chat_artifact(
        b"v2",
        name="report.md",
        mime_type="text/markdown",
        title="Second",
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=chat_a,
            path=path,
        ),
    )
    assert first.artifact_id is not None and first.thumbnail_file_id is not None
    artifact_id = first.artifact_id
    other = _publish(_chat(db_session, user, "Other"), "notes.md", b"other")
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    sandbox.write_file(chat.ref(db_session), "merged.md", b"merged")
    llm = family.llm(
        [
            family.restore("restore", artifact_id, 1, "back to v1"),
            family.update("update", artifact_id, other, 3, "from notes"),
            family.replace("replace", artifact_id, "merged.md", 4, False, "merged"),
            Delta(content="Done."),
        ]
    )
    parts = chat.send(llm)

    [restored] = ManageResults.model_validate_json(
        last_tool_text(llm, "restore")
    ).results
    assert (restored.version_number, restored.url, restored.version_reason) == (
        3,
        artifact_url(artifact_id, 3),
        "back to v1",
    )
    [updated] = ManageResults.model_validate_json(last_tool_text(llm, "update")).results
    assert (updated.version_number, updated.file_name) == (4, "report.md")
    versions = _versions(db_session, artifact_id)
    assert [(title, reason) for _, _, title, reason in versions] == [
        ("First", None),
        ("Second", None),
        ("First", "back to v1"),
        ("First", "from notes"),
        ("First", "merged"),
    ]
    file_ids = [file_id for file_id, _, _, _ in versions]
    assert len(set(file_ids)) == 5
    assert file_ids[2:4] == [restored.file_id, updated.file_id]
    store = get_default_file_store()
    assert [store.read_file(file_id).read() for file_id in file_ids] == [
        b"v1",
        b"v2",
        b"v1",
        b"other",
        b"merged",
    ]
    thumbnail = versions[2][1]
    assert thumbnail is not None and thumbnail != first.thumbnail_file_id
    assert store.read_file(thumbnail).read() == b"thumb-1"
    assert versions[3][1] is None
    names = db_session.scalars(
        select(FileRecord.display_name).where(FileRecord.file_id.in_(file_ids[2:4]))
    ).all()
    assert names == ["report.md", "report.md"]
    # Only the replace shows the publish card.
    start, end, section_end = _publish_packets(parts)
    assert start == packets.PublishFilesStart(
        files=[PublishFileArgument(path="merged.md")]
    )
    assert isinstance(end, packets.PublishFilesEnd)
    assert [file.version for file in end.files] == [5]
    assert section_end == packets.SectionEnd()
    [panel] = get_chat_published_files(chat_a, db_session)
    assert panel.version == 5


def test_an_update_renames_only_with_its_own_file_name_and_keeps_the_type(
    db_session: Session, user: User
) -> None:
    """The operation's file_name renames the artifact within its extension;
    file_uri.file_name does not rename. The artifact tool's path takes a
    url too."""
    chat = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(chat, "report.md", b"v1"))
    source = _publish(chat, "notes.md", b"notes")

    def update(operation: dict[str, JsonValue]) -> ManageResult:
        [result] = artifact_operations.manage(
            user.id,
            CancellationSignal(),
            ManageLibraryArguments.model_validate(
                {
                    "operations": [
                        {
                            "operation": "update",
                            "library_file_id": str(artifact_id),
                            "file_uri": {"file_id": source},
                        }
                        | operation
                    ]
                }
            ),
            conflict_message=str,
        ).results
        return result

    renamed = update({"file_name": "final.md"})
    assert (renamed.ok, renamed.file_name, renamed.version_number) == (
        True,
        "final.md",
        2,
    )
    kept = update({"file_uri": {"file_id": source, "file_name": "ignored.md"}})
    assert (kept.ok, kept.file_name, kept.version_number) == (True, "final.md", 3)
    with pytest.raises(
        ToolCallException,
        match="The file's content is final.md, so its name must end in '.md'",
    ):
        update({"file_name": "final.csv"})

    result = _call(
        ArtifactTool(_turn(user, _chat(db_session, user), ToolFamily.CLAUDE)),
        {
            "url": artifact_url(artifact_id, 3),
            "path": artifact_url(_artifact_id(source), 1),
        },
    )
    [by_url] = ManageResults.model_validate_json(result.content).results
    assert (by_url.ok, by_url.file_name, by_url.version_number) == (
        True,
        "final.md",
        4,
    )
    newest_file_id = _versions(db_session, artifact_id)[-1][0]
    assert get_default_file_store().read_file(newest_file_id).read() == b"notes"


@pytest.mark.usefixtures("node", "sandbox")
def test_a_stale_or_foreign_update_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    make_test_user: MakeTestUser,
    family: _Family,
) -> None:
    source = _chat(db_session, user, "Reports")
    # A source with a thumbnail, whose copy a refused update must not keep.
    first = save_chat_artifact(
        b"v1",
        name="report.md",
        mime_type="text/markdown",
        title=None,
        thumbnail=b"thumb-1",
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=source,
            path=f"{session_workspace(source)}/report.md",
        ),
    ).file_id
    _publish(source, "report.md", b"v2")
    artifact_id = _artifact_id(first)
    sheet = _publish(source, "data.csv", b"a,b\n")
    theirs = _publish(
        _chat(db_session, make_test_user("artifact_tools_update_stranger")),
        "a.md",
        b"a",
    )
    upload = get_default_file_store().save_file(
        content=BytesIO(b"upload"),
        display_name="upload.md",
        file_origin=FileOrigin.CHAT_UPLOAD,
        file_type="text/markdown",
    )
    try:
        chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
        before = _versions(db_session, artifact_id)
        uploaded = _spy_on_stored_files(monkeypatch)
        llm = family.llm(
            [
                family.update("stale", artifact_id, first, 1),
                family.update("theirs", artifact_id, theirs, 2),
                family.update("upload", artifact_id, upload, 2),
                family.update("sheet", artifact_id, sheet, 2),
                family.restore("missing", artifact_id, 9, None),
                Delta(content="Done."),
            ]
        )
        chat.send(llm)

        assert (
            _LIBRARY_CONFLICT if isinstance(family, _Library) else _ARTIFACT_CONFLICT
        ) in last_tool_text(llm, "stale")
        assert f"No published file {theirs} in your chats" in last_tool_text(
            llm, "theirs"
        )
        assert f"No published file {upload} in your chats" in last_tool_text(
            llm, "upload"
        )
        assert "data.csv is not a file of the type of report.md" in last_tool_text(
            llm, "sheet"
        )
        assert f"No version 9 of {artifact_id}; its newest is 2" in last_tool_text(
            llm, "missing"
        )
        assert _versions(db_session, artifact_id) == before
        # The stale copy left no file record or thumbnail behind.
        assert uploaded != []
        assert _kept_files(db_session, uploaded) == []
    finally:
        get_default_file_store().delete_file(upload)


# Reading and finding text: library_read, library_find and the artifact
# tool's read without out_dir


def _birds_pdf() -> bytes:
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer)
    for line in ("Page one about herons.", "Page two about egrets."):
        pdf.drawString(72, 720, line)
        pdf.drawString(72, 700, "Birds wade.")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


@pytest.mark.usefixtures("sandbox")
def test_a_read_pages_through_a_published_pdf_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    family: _Family,
) -> None:
    """Chat C reads a PDF that chat A published, one line and then the
    rest, without starting the VM; the generic cards stream as the reload
    replays them."""
    file_id = _publish(_chat(db_session, user, "Reports"), "birds.pdf", _birds_pdf())
    artifact_id = _artifact_id(file_id)
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [family.read_text("first", artifact_id, max_lines=1), Delta(content="Done.")]
    )
    parts = chat.send(llm)

    [first] = ArtifactsRead.model_validate_json(last_tool_text(llm, "first")).items
    assert (
        first.file.file_id,
        first.file.version_number,
        first.file.latest_version_number,
        first.total_pages,
    ) == (file_id, 1, 1, 2)
    assert first.text == "--- page 1 ---\n     1\tPage one about herons.\n"
    assert (first.start_line, first.end_line, first.next_start_line) == (1, 1, 2)

    llm = family.llm(
        [
            family.read_text("rest", artifact_id, start_line=first.next_start_line),
            Delta(content="Done."),
        ]
    )
    chat.send(llm)
    [rest] = ArtifactsRead.model_validate_json(last_tool_text(llm, "rest")).items
    assert rest.text.startswith("--- page 1 ---\n     2\tBirds wade.\n--- page 2 ---\n")
    assert "Page two about egrets." in rest.text
    assert (rest.end_line, rest.next_start_line) == (rest.total_lines, None)

    live = _card_packets(parts)
    assert any(isinstance(obj, packets.CustomToolStart) for obj in live)
    first_turn, _ = chat.replayed(db_session)
    assert _card_packets(first_turn) == live
    assert node.agent.create_calls == 0


@pytest.mark.usefixtures("sandbox", "node")
def test_a_page_read_that_the_limit_cuts_resumes_at_its_next_start_line(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, user: User
) -> None:
    file_id = _publish(_chat(db_session, user, "Reports"), "birds.pdf", _birds_pdf())
    tool = LibraryReadTool(_turn(user, _chat(db_session, user)))
    pages: dict[str, JsonValue] = {
        "file_id": file_id,
        "mode": "pages",
        "start_page": 1,
        "end_page": 2,
    }

    whole = _call(tool, {"read": [pages]}).content
    text = ArtifactsRead.model_validate_json(whole).items[0].text
    page_two = text[text.index("--- page 2 ---") :]
    # Room for page 1 only.
    monkeypatch.setattr(
        artifact_operations,
        "ARTIFACT_RESULT_MAX_CHARS",
        len(whole)
        + artifact_operations._ITEM_NUMBERS_CHARS
        - (len(json.dumps(page_two)) - 2)
        + 5,
    )
    [cut] = ArtifactsRead.model_validate_json(
        _call(tool, {"read": [pages]}).content
    ).items
    assert (cut.end_line, cut.next_start_line) == (2, 3)

    [rest] = ArtifactsRead.model_validate_json(
        _call(tool, {"read": [pages | {"start_line": cut.next_start_line}]}).content
    ).items
    assert rest.text == page_two
    assert (rest.start_line, rest.end_line, rest.next_start_line) == (3, 4, None)


@pytest.mark.usefixtures("sandbox", "node")
def test_a_whole_page_read_ends_and_refuses_a_start_line_outside_its_pages(
    db_session: Session, user: User
) -> None:
    file_id = _publish(_chat(db_session, user, "Reports"), "birds.pdf", _birds_pdf())
    tool = LibraryReadTool(_turn(user, _chat(db_session, user)))
    page_one: dict[str, JsonValue] = {"file_id": file_id, "mode": "pages"}

    [read] = ArtifactsRead.model_validate_json(
        _call(tool, {"read": [page_one]}).content
    ).items
    assert (read.start_line, read.end_line, read.total_lines) == (1, 2, 4)
    assert read.next_start_line is None

    outside = _call(tool, {"read": [page_one | {"start_line": 3}]})
    assert outside.is_error
    assert outside.content == (
        "start_line 3 is outside pages 1 to 1 of birds.pdf, lines 1 to 2"
    )


@pytest.mark.usefixtures("sandbox", "node")
def test_a_read_reaches_any_version_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    source = _chat(db_session, user, "Reports")
    old = _publish(source, "notes.md", b"first draft\n")
    _publish(source, "notes.md", b"second draft\nmore\n")
    artifact_id = _artifact_id(old)
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [
            family.read_text("old", artifact_id, version=1),
            family.read_text("newest", artifact_id),
            family.read_text("by_file_id", old),
            family.read_text("missing", artifact_id, version=7),
            Delta(content="Done."),
        ]
    )
    chat.send(llm)

    def read(call_id: str) -> tuple[int, int | None, str]:
        [item] = ArtifactsRead.model_validate_json(last_tool_text(llm, call_id)).items
        return item.file.version_number, item.file.latest_version_number, item.text

    assert read("old") == (1, 2, "     1\tfirst draft\n")
    assert read("newest") == (2, 2, "     1\tsecond draft\n     2\tmore\n")
    assert read("by_file_id") == (1, 2, "     1\tfirst draft\n")
    assert last_tool_text(llm, "missing") == (
        f"No version 7 of {artifact_id}; its newest is 2"
    )


@pytest.mark.usefixtures("sandbox", "node")
def test_a_find_matches_literal_text_in_any_case_and_pages_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    file_id = _publish(
        _chat(db_session, user, "Reports"),
        "log.txt",
        b"alpha\nBeta needle\ngamma\nNEEDLE delta\nneedle.\n",
    )
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [
            family.find("all", file_id, "needle"),
            family.find("page", file_id, "needle", offset=1, limit=1),
            family.find("literal", file_id, "needle."),
            Delta(content="Done."),
        ]
    )
    chat.send(llm)

    def found(call_id: str) -> tuple[list[int], int, int | None]:
        [item] = ArtifactsFound.model_validate_json(last_tool_text(llm, call_id)).items
        assert not item.timed_out
        return (
            [match.line for match in item.matches],
            item.total_matches_seen,
            item.next_match_offset,
        )

    assert found("all") == ([2, 4, 5], 3, None)
    assert found("page") == ([4], 3, 2)
    # Literal text: the dot matches only a dot.
    assert found("literal") == ([5], 1, None)


@pytest.mark.usefixtures("sandbox", "node")
def test_a_find_takes_a_regex_case_pages_and_context(
    db_session: Session, user: User
) -> None:
    file_id = _publish(_chat(db_session, user, "Reports"), "birds.pdf", _birds_pdf())
    tool = LibraryFindTool(_turn(user, _chat(db_session, user)))

    def found(item: dict[str, JsonValue]) -> FoundText:
        [result] = ArtifactsFound.model_validate_json(
            _call(tool, {"find": [{"file_id": file_id} | item]}).content
        ).items
        return result

    egrets = found(
        {
            "pattern": r"about \w+",
            "regex": True,
            "start_page": 2,
            "context_before_lines": 1,
        }
    )
    [match] = egrets.matches
    assert (match.page, match.text, match.before) == (
        2,
        "Page two about egrets.",
        ["Birds wade."],
    )
    assert found({"pattern": "page", "case_sensitive": True}).matches == []
    assert len(found({"pattern": "page"}).matches) == 2

    bad = _call(tool, {"find": [{"file_id": file_id, "pattern": "(", "regex": True}]})
    assert bad.is_error
    assert bad.content.startswith("The pattern '(' is not a regular expression")


@pytest.mark.usefixtures("sandbox", "node")
def test_a_find_in_a_sheet_cut_at_the_cell_cap_says_truncated(
    db_session: Session, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract_file_text, "MAX_XLSX_CELLS_PER_SHEET", 4)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert isinstance(sheet, Worksheet)
    for row in range(5):
        sheet.append([f"needle {row}", "hay"])
    data = BytesIO()
    workbook.save(data)
    file_id = _publish(_chat(db_session, user, "Reports"), "big.xlsx", data.getvalue())

    [found] = ArtifactsFound.model_validate_json(
        _call(
            LibraryFindTool(_turn(user, _chat(db_session, user))),
            {"find": [{"file_id": file_id, "pattern": "needle"}]},
        ).content
    ).items

    assert found.matches
    assert found.truncated


@pytest.mark.usefixtures("sandbox", "node")
def test_refused_files_fail_the_whole_read_with_every_reason(
    db_session: Session, user: User, make_test_user: MakeTestUser
) -> None:
    source = _chat(db_session, user, "Reports")
    text_file = _publish(source, "notes.md", b"notes\n")
    picture = _publish(source, "pixel.png", b"\x89PNG\r\n\x1a\n")
    big = _publish(source, "big.txt", b"big\n")
    db_session.execute(
        update(FileRecord)
        .where(FileRecord.file_id == big)
        .values(file_size=ARTIFACT_TEXT_MAX_FILE_BYTES + 1)
    )
    db_session.commit()
    theirs = _publish(
        _chat(db_session, make_test_user("artifact_text_stranger")), "a.md", b"a\n"
    )
    tool = LibraryReadTool(_turn(user, _chat(db_session, user)))

    refused = _call(
        tool,
        {"read": [{"file_id": text_file}, {"file_id": theirs}, {"file_id": "nope"}]},
    )
    assert refused.is_error
    assert refused.content == (
        f"No published file {theirs} in your chats\nNo published file nope in your chats"
    )
    no_text = _call(
        tool, {"read": [{"file_id": text_file}, {"file_id": picture}, {"file_id": big}]}
    )
    assert no_text.is_error
    assert no_text.content == (
        "pixel.png has no text; copy it into the sandbox to work with it\n"
        "big.txt is larger than 50 MiB; copy it into the sandbox to work with it"
    )
    pages = _call(tool, {"read": [{"file_id": text_file, "mode": "pages"}]})
    assert pages.is_error
    assert pages.content == "notes.md has no pages; read or search it by line instead"


@pytest.mark.usefixtures("sandbox", "node")
def test_read_and_find_results_stay_within_their_limit_at_worst_case_sizes(
    db_session: Session, user: User
) -> None:
    """Five items of long lines that JSON escapes share one result of at
    most ARTIFACT_RESULT_MAX_CHARS, and say where each continues."""
    line = '"\t\\' * 400 + "x"
    file_id = _publish(
        _chat(db_session, user, "Reports"),
        "wide.txt",
        "\n".join([line] * 3_000).encode(),
    )
    turn = _turn(user, _chat(db_session, user))
    read = _call(
        LibraryReadTool(turn),
        {"read": [{"file_id": file_id, "max_lines": 2_000}] * 5},
    )
    assert not read.is_error, read.content
    assert len(read.content) <= ARTIFACT_RESULT_MAX_CHARS
    items = ArtifactsRead.model_validate_json(read.content).items
    assert items[0].end_line > 0
    assert [item.next_start_line for item in items] == [
        item.end_line + 1 for item in items
    ]

    found = _call(
        LibraryFindTool(turn),
        {
            "find": [
                {
                    "file_id": file_id,
                    "pattern": "x",
                    "max_matches": 100,
                    "context_before_lines": 5,
                    "context_after_lines": 5,
                }
            ]
            * 5
        },
    )
    assert not found.is_error, found.content
    assert len(found.content) <= ARTIFACT_RESULT_MAX_CHARS
    finds = ArtifactsFound.model_validate_json(found.content).items
    assert finds[0].matches
    assert all(
        item.next_match_offset == len(item.matches) and item.total_matches_seen == 3_000
        for item in finds
    )


Index = Callable[[Sequence[str]], list[UUID]]


@pytest.fixture
def index() -> Generator[Index, None, None]:
    """Indexes published files, by file ID, with their task as a worker
    does, and refreshes the index so that a search sees them; deletes their
    documents at the end."""
    indexed: list[UUID] = []

    def run(file_ids: Sequence[str]) -> list[UUID]:
        artifact_ids = [_artifact_id(file_id) for file_id in file_ids]
        indexed.extend(artifact_ids)
        cache = get_cache_backend(tenant_id=TENANT_ID)
        for artifact_id in artifact_ids:
            # A stack worker that indexes the file now holds this lock; the
            # run below skips while it is held, so wait for it to end.
            lock = cache.lock(
                f"{OnyxRedisLocks.CHAT_ARTIFACT_INDEXING_LOCK_PREFIX}:{artifact_id}",
                timeout=60,
            )
            if not lock.acquire(blocking=True, blocking_timeout=60):
                raise TimeoutError(f"A worker kept indexing {artifact_id}")
            lock.release()
            process_single_chat_artifact.run(
                artifact_id=str(artifact_id),  # ty: ignore[invalid-argument-type]
                tenant_id=TENANT_ID,  # ty: ignore[invalid-argument-type]
            )
        with get_session_with_current_tenant() as db_session:
            search_settings = get_current_search_settings(db_session)
        # The lookup refreshes the index first.
        build_opensearch_document_index(search_settings).get_documents_with_any_chunk(
            [str(artifact_id) for artifact_id in artifact_ids]
        )
        return artifact_ids

    yield run
    delete_chat_artifacts_from_index(indexed)


def _search(
    user: User, chat_session_id: UUID, arguments: dict[str, JsonValue]
) -> LibrarySearchResult:
    result = _call(
        LibrarySearchTool(_turn(user, chat_session_id)),
        arguments,
    )
    assert not result.is_error, result.content
    return LibrarySearchResult.model_validate_json(result.content)


def _names(result: LibrarySearchResult) -> list[str]:
    return [hit.file.file_name for hit in result.results]


def _published_at(file_id: str, created_at: datetime, updated_at: datetime) -> None:
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == _artifact_id(file_id))
            # PENDING again: a stack worker may have indexed the old dates.
            .values(created_at=created_at, updated_at=updated_at, **INDEX_PENDING)
        )
        db_session.commit()


@pytest.mark.usefixtures("full_deployment_setup", "fake_embeddings")
def test_a_chat_finds_a_file_by_its_content_and_copies_it_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
    family: _Family,
    make_test_user: MakeTestUser,
    index: Index,
) -> None:
    """Chat A publishes a survey; chat C finds it by a word of its body,
    with a snippet, then copies it. Another user's file with the same word
    never shows. The generic cards stream as the reload replays them."""
    word = f"quokka{uuid4().hex[:8]}"
    body = f"# Survey\n\nThe team counted {word} near the river bend.\n".encode()
    chat_a = _sandbox_chat(db_session, user, monkeypatch, "Field work")
    sandbox.write_file(chat_a.ref(db_session), "out/survey.md", body)
    chat_a.send(
        family.llm(
            [
                family.publish("publish", ["out/survey.md"], "Survey"),
                Delta(content="Done."),
            ]
        )
    )
    db_session.expire_all()
    [artifact] = db_session.scalars(
        select(ChatArtifact).where(
            ChatArtifact.chat_session_id == chat_a.chat_session_id
        )
    ).all()
    [file_id] = db_session.scalars(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == artifact.id
        )
    ).all()
    stranger = make_test_user("artifact_search_stranger")
    theirs = _publish(
        _chat(db_session, stranger), "theirs.md", f"{word} lives here.".encode()
    )
    index([file_id, theirs])

    chat_c = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [
            family.search("search", word, 5, None),
            family.read("copy", artifact.id, None, "work"),
            Delta(content="Done."),
        ]
    )
    parts = chat_c.send(llm)

    found = LibrarySearchResult.model_validate_json(last_tool_text(llm, "search"))
    [hit] = found.results
    assert (hit.file.library_file_id, hit.file.file_name, hit.file.title) == (
        artifact.id,
        "survey.md",
        "Survey",
    )
    assert (hit.file.chat_id, hit.file.url) == (
        chat_a.chat_session_id,
        artifact_url(artifact.id, 1),
    )
    assert hit.content_indexed
    assert hit.snippets and word in hit.snippets[0]
    assert (found.next_cursor, found.complete, found.content_search) == (
        None,
        True,
        None,
    )
    [copied] = MaterializedItems.model_validate_json(last_tool_text(llm, "copy")).items
    assert copied.path == "work/survey.md"
    assert _vm_file(node, chat_c.ref(db_session), "work/survey.md") == body
    live = _card_packets(parts)
    assert len([obj for obj in live if isinstance(obj, packets.CustomToolStart)]) == 2
    [replayed] = chat_c.replayed(db_session)
    assert _card_packets(replayed) == live


@pytest.mark.usefixtures("sandbox", "full_deployment_setup", "fake_embeddings")
def test_content_matches_need_the_index_and_names_match_without_it(
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
    index: Index,
) -> None:
    source, calling = chats
    word = f"wombat{uuid4().hex[:8]}"
    survey = _publish(source, "survey.md", f"Counting {word} at dusk.".encode())
    index([survey])
    plan = f"{word}-plan.md"
    _publish(source, plan, b"Nothing to see.")

    def search(query: str, *, title_only: bool = False) -> LibrarySearchResult:
        return _search(
            user,
            calling,
            {"search_query": [{"q": query, "search_title_only": title_only}]},
        )

    found = search(word)
    assert [(hit.file.file_name, hit.content_indexed) for hit in found.results] == [
        ("survey.md", True),
        (plan, False),
    ]
    assert found.results[0].snippets and word in found.results[0].snippets[0]
    assert found.results[1].snippets == []
    # Title only: every word in the name, the title or the chat title.
    assert _names(search(word, title_only=True)) == [plan]
    assert _names(search("REPORTS survey", title_only=True)) == ["survey.md"]
    assert _names(search("reports elephant", title_only=True)) == []

    # A new version waits for the index: the result shows it, and its
    # content still matches the version before it.
    newer = _publish(source, "survey.md", b"Rewritten without the animal.")
    [hit] = [hit for hit in search(word).results if hit.file.file_name == "survey.md"]
    assert (hit.file.file_id, hit.file.version_number, hit.content_indexed) == (
        newer,
        2,
        False,
    )
    assert hit.snippets and word in hit.snippets[0]
    index([newer])
    [hit] = [hit for hit in search(word).results if hit.file.file_name == "survey.md"]
    assert hit.content_indexed
    assert word not in " ".join(hit.snippets or [])
    # Search reads the database and the index only.
    assert node.agent.create_calls == 0


@pytest.mark.usefixtures("sandbox", "full_deployment_setup", "fake_embeddings")
def test_a_name_match_not_indexed_yet_stays_on_the_first_page(
    user: User,
    chats: tuple[UUID, UUID],
    index: Index,
) -> None:
    """The nearest chunks of a dozen unrelated indexed files never push a
    file whose name matches off the first page."""
    source, calling = chats
    word = f"lemur{uuid4().hex[:8]}"
    index(
        [
            _publish(
                source, f"memo-{number}.md", f"Memo {number} on logistics.".encode()
            )
            for number in range(12)
        ]
    )
    plan = f"{word}-plan.md"
    _publish(source, plan, b"Nothing to see.")

    found = _search(user, calling, {"search_query": [{"q": word}]})

    assert plan in _names(found)


@pytest.mark.usefixtures("sandbox", "full_deployment_setup", "fake_embeddings")
def test_a_sort_other_than_relevance_lists_only_matching_files(
    user: User,
    chats: tuple[UUID, UUID],
    index: Index,
) -> None:
    source, calling = chats
    word = f"tapir{uuid4().hex[:8]}"
    survey = _publish(source, "survey.md", f"Counting {word} at dawn.".encode())
    unrelated = _publish(source, "unrelated.md", b"Quarterly logistics memo.")
    index([survey, unrelated])

    found = _search(
        user, calling, {"search_query": [{"q": word}], "sort": "modified_at"}
    )

    assert _names(found) == ["survey.md"]


@pytest.mark.usefixtures("sandbox", "full_deployment_setup", "fake_embeddings")
def test_a_long_file_never_hides_the_shorter_files_that_match(
    user: User,
    chats: tuple[UUID, UUID],
    index: Index,
) -> None:
    """The matching chunks of one long file are more than a content query
    retrieves; the short files that match still show."""
    source, calling = chats
    word = f"okapi{uuid4().hex[:8]}"
    long = _publish(
        source,
        "long.md",
        " ".join(
            [f"The {word} grazes."] * LIBRARY_SEARCH_CHUNKS_PER_QUERY * 100
        ).encode(),
    )
    filler = " ".join(["Trucks carry the freight."] * 50)
    shorts = [
        _publish(source, f"short-{number}.md", f"{filler} A {word}. {filler}".encode())
        for number in range(3)
    ]
    with get_session_with_current_tenant() as db_session:
        settings = get_current_search_settings(db_session)
    # Not needed once the indexing tokenizer counts without truncation: a
    # tokenizer that cuts at 128 tokens leaves the long file one chunk.
    tokenizer = get_tokenizer(settings.model_name, settings.provider_type)
    assert isinstance(tokenizer, HuggingFaceTokenizer)
    truncation = tokenizer.encoder.truncation
    tokenizer.encoder.no_truncation()
    try:
        index([long, *shorts])
    finally:
        if truncation is not None:
            tokenizer.encoder.enable_truncation(**truncation)

    found = _search(
        user,
        calling,
        {"search_query": [{"q": word}], "sort": "name", "sort_order": "asc"},
    )

    assert _names(found) == ["long.md", "short-0.md", "short-1.md", "short-2.md"]


@pytest.mark.usefixtures("sandbox")
@pytest.mark.parametrize(
    "question", ["What is the Q3 budget?", "What's the Q3 budget?", "Q3_budget"]
)
def test_a_question_matches_a_file_name_without_its_stopwords_and_punctuation(
    user: User,
    chats: tuple[UUID, UUID],
    question: str,
) -> None:
    source, calling = chats
    _publish(source, "q3-budget.xlsx", b"x")
    _publish(source, "q4-budget.xlsx", b"x")

    found = _search(
        user,
        calling,
        {"search_query": [{"q": question, "search_title_only": True}]},
    )

    assert _names(found) == ["q3-budget.xlsx"]


@pytest.mark.usefixtures("sandbox", "full_deployment_setup", "fake_embeddings")
def test_filters_the_chat_and_file_refs_keep_the_files_that_a_search_reaches(
    db_session: Session,
    user: User,
    chats: tuple[UUID, UUID],
    index: Index,
) -> None:
    source, calling = chats
    archive = _chat(db_session, user, "Archive")
    word = f"numbat{uuid4().hex[:8]}"
    notes_v1 = _publish(source, "notes.md", f"First notes on {word}.".encode())
    notes = _publish(source, "notes.md", f"Notes on {word}.".encode())
    table = _publish(source, "table.csv", f"animal,count\n{word},3\n".encode())
    log = _publish(archive, "log.txt", f"Saw a {word} today.".encode())
    now = datetime.now(timezone.utc)
    for file_id, days in ((notes, 10), (table, 5), (log, 1)):
        _published_at(file_id, now - timedelta(days=days), now - timedelta(days=days))
    index([notes, table, log])

    def found(**arguments: JsonValue) -> list[str]:
        return sorted(
            _names(_search(user, calling, {"search_query": [{"q": word}], **arguments}))
        )

    assert found() == ["log.txt", "notes.md", "table.csv"]
    assert found(filters={"include_file_types": ["CSV"]}) == ["table.csv"]
    assert found(filters={"exclude_file_types": [".md", "csv"]}) == ["log.txt"]
    assert found(filters={"category": "sheet"}) == ["table.csv"]
    cutoff = (now - timedelta(days=3)).isoformat()
    assert found(filters={"created_after": cutoff}) == ["log.txt"]
    assert found(filters={"created_before": cutoff}) == ["notes.md", "table.csv"]
    assert found(filters={"modified_after": cutoff}) == ["log.txt"]
    assert found(filters={"modified_before": cutoff}) == ["notes.md", "table.csv"]
    assert found(chat_id=str(archive)) == ["log.txt"]
    notes_id = str(_artifact_id(notes))
    assert found(scope={"file_refs": [{"library_file_id": notes_id}]}) == ["notes.md"]
    assert found(scope={"file_refs": [{"file_id": notes}, {"file_id": table}]}) == [
        "notes.md",
        "table.csv",
    ]

    tool = LibrarySearchTool(_turn(user, calling))
    unknown = str(uuid4())
    for arguments, error in (
        (
            {"scope": {"file_refs": [{"file_id": notes_v1}]}},
            f"{notes_v1} is version 1 of {notes_id}; only the newest version is "
            "searchable: find text in that version instead",
        ),
        (
            {
                "scope": {
                    "file_refs": [{"library_file_id": notes_id, "version_number": 1}]
                }
            },
            f"{notes_id} is version 1 of {notes_id}; only the newest version is "
            "searchable: find text in that version instead",
        ),
        (
            {"scope": {"file_refs": [{"library_file_id": unknown}]}},
            f"No published file {unknown} in your chats",
        ),
        ({"chat_id": unknown}, f"No chat {unknown} of yours"),
    ):
        refused = _call(tool, {"search_query": [{"q": word}], **arguments})
        assert refused.is_error
        assert refused.content == error


@pytest.mark.usefixtures("sandbox")
def test_each_sort_orders_the_matches_and_pages_never_overlap(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    word = f"kiwi{uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    # (name, size, days since the first publish, days since the latest)
    shapes = [
        ("b", 30, 5, 1),
        ("d", 10, 4, 3),
        ("a", 50, 3, 2),
        ("e", 20, 2, 5),
        ("c", 40, 1, 4),
    ]
    for name, size, created, updated in shapes:
        file_id = _publish(source, f"{name}-{word}.txt", b"x" * size)
        _published_at(
            file_id, now - timedelta(days=created), now - timedelta(days=updated)
        )
    _publish(_chat(db_session, user), "unrelated.txt", b"x")
    by_name = {
        name: (size, created, updated) for name, size, created, updated in shapes
    }
    expected = {
        # The name matches rank by the latest change (publish or rename).
        "relevance": sorted(by_name, key=lambda name: by_name[name][2]),
        "created_at": sorted(by_name, key=lambda name: -by_name[name][1]),
        "modified_at": sorted(by_name, key=lambda name: -by_name[name][2]),
        "name": sorted(by_name),
        "size": sorted(by_name, key=lambda name: by_name[name][0]),
    }

    for sort, order in product(expected, ("asc", "desc")):
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(3):
            page = _search(
                user,
                calling,
                {
                    "search_query": [{"q": word, "search_title_only": True}],
                    "sort": sort,
                    "sort_order": order,
                    "top_k": 2,
                    "cursor": cursor,
                },
            )
            seen += [name.split("-")[0] for name in _names(page)]
            cursor = page.next_cursor
        assert cursor is None, (sort, order)
        assert seen == (
            expected[sort]
            if sort == "relevance" or order == "asc"
            else expected[sort][::-1]
        ), (sort, order)
    assert node.agent.create_calls == 0


@pytest.mark.usefixtures("sandbox")
def test_without_a_search_index_only_names_and_titles_match(
    monkeypatch: pytest.MonkeyPatch,
    user: User,
    chats: tuple[UUID, UUID],
) -> None:
    source, calling = chats
    word = f"emu{uuid4().hex[:8]}"
    _publish(source, "body.md", f"The {word} runs.".encode())
    _publish(source, f"{word}.md", b"Nothing here.")

    def no_index(*_args: object) -> None:
        raise AssertionError("no search index to query")

    monkeypatch.setattr(artifact_operations, "DISABLE_VECTOR_DB", True)
    monkeypatch.setattr(artifact_operations, "search_chunks", no_index)
    found = _search(user, calling, {"search_query": [{"q": word}]})
    assert _names(found) == [f"{word}.md"]
    assert found.content_search == "unavailable"
    assert not found.results[0].content_indexed


# --- The agent write path: checkouts, merges, conflicts and write-backs ---

_REPORT = "".join(f"line {n}\n" for n in range(1, 11))


def _edited(text: str, line: int, new: str) -> str:
    lines = text.splitlines(keepends=True)
    lines[line - 1] = new + "\n"
    return "".join(lines)


def _published(result: ToolResult) -> list[dict[str, JsonValue]]:
    assert not result.is_error, result.content
    return json.loads(result.content)["files"]


def _checkout(
    db_session: Session, chat_session_id: UUID, path: str
) -> tuple[UUID, int]:
    db_session.expire_all()
    checkout = db_session.get_one(
        LibraryCheckout,
        (chat_session_id, f"{session_workspace(chat_session_id)}/{path}"),
    )
    return checkout.file_id, checkout.base_version


def _add_version(artifact_id: UUID, data: bytes, chat_session_id: UUID) -> None:
    """Another chat's save of the next version."""
    save_chat_artifact(
        data,
        name="report.md",
        mime_type="text/markdown",
        title=KeptTitle.NEWEST,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=artifact_id),
        writer_chat_session_id=chat_session_id,
    )


@pytest.mark.usefixtures("sandbox")
def test_a_copied_file_publishes_as_its_library_file_and_merges_newer_versions(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """A file read into the VM and published without a url becomes the next
    version of the file it came from. A later publish merges another chat's
    version, writes the merge into the VM copy and moves the checkout."""
    other = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(other, "report.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    [copied] = _items(
        _call(
            LibraryPrepareMaterializeTool(turn),
            {
                "items": [{"library_file_id": str(artifact_id)}],
                "destination": {"directory": "work"},
            },
        )
    )
    assert copied["path"] == "work/report.md"
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 1)

    publish_tool = LibraryCreateLibraryFileTool(turn)
    mine = _edited(_REPORT, 2, "mine")
    _put_vm_file(node, ref, "work/report.md", mine.encode())
    result = _call(publish_tool, {"file": "work/report.md"})
    [saved] = _published(result)
    assert (saved["status"], saved["library_file_id"], saved["version_number"]) == (
        "saved",
        str(artifact_id),
        2,
    )
    assert saved["message"] == "Saved report.md v2."
    # The reply's card shows the saved version
    assert isinstance(result.details, PublishedFiles)
    assert [file.version for file in result.details.files] == [2]
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 2)

    theirs = _edited(mine, 9, "theirs")
    _add_version(artifact_id, theirs.encode(), other)
    again = _edited(mine, 3, "again")
    _put_vm_file(node, ref, "work/report.md", again.encode())
    [merged] = _published(_call(publish_tool, {"file": "work/report.md"}))
    expected = _edited(theirs, 3, "again")
    assert (merged["status"], merged["version_number"]) == ("merged", 4)
    assert str(merged["message"]).startswith(
        "Merged with v3 (chat 'Q3 notes') and saved v4. Your copy at "
        "work/report.md now holds v4. Changes that came in:\n"
    )
    assert "+theirs" in str(merged["message"])
    assert _vm_file(node, ref, "work/report.md") == expected.encode()
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 4)

    # The merged copy is the head: nothing to save, so the reply shows no card.
    result = _call(publish_tool, {"file": "work/report.md"})
    [unchanged] = _published(result)
    assert unchanged["status"] == "unchanged"
    assert unchanged["message"] == "No changes to save: your copy matches v4."
    assert isinstance(result.details, PublishedFiles) and result.details.files == []


@pytest.mark.usefixtures("node")
def test_a_replace_without_a_base_is_refused_with_the_needs_base_text(
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
) -> None:
    artifact_id = _artifact_id(
        _publish(_chat(db_session, user, "Reports"), "report.md", b"v1")
    )
    calling = _chat(db_session, user, "Today")
    sandbox.write_file(_ref(db_session, user, calling), "mine.md", b"mine")
    result = _call(
        LibraryReplaceLibraryFileTool(_turn(user, calling)),
        {"library_file_id": str(artifact_id), "file": "mine.md"},
    )
    assert result.is_error
    assert result.content == (
        "report.md exists (v1). Pass expected_current_version = the version "
        "your file is based on, so other changes merge in."
    )
    # With the base, the same replace saves.
    [saved] = _published(
        _call(
            LibraryReplaceLibraryFileTool(_turn(user, calling)),
            {
                "library_file_id": str(artifact_id),
                "file": "mine.md",
                "expected_current_version": 1,
            },
        )
    )
    assert (saved["status"], saved["version_number"]) == ("saved", 2)


@pytest.mark.usefixtures("sandbox")
def test_a_conflict_in_a_multi_file_publish_keeps_the_others(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """One file of the call conflicts: it gets the markers in its VM copy
    and is not saved; the other file saves. A copy that still holds the
    markers is refused."""
    other = _chat(db_session, user, "Q3 notes")
    first = _artifact_id(_publish(other, "a.md", _REPORT.encode()))
    second = _artifact_id(_publish(other, "b.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    _items(
        _call(
            LibraryPrepareMaterializeTool(turn),
            {
                "items": [
                    {"library_file_id": str(first)},
                    {"library_file_id": str(second)},
                ],
                "destination": {"directory": "work"},
            },
        )
    )
    save_chat_artifact(
        _edited(_REPORT, 1, "theirs").encode(),
        name="a.md",
        mime_type="text/markdown",
        title=KeptTitle.NEWEST,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=first),
        writer_chat_session_id=other,
    )
    _put_vm_file(node, ref, "work/a.md", _edited(_REPORT, 1, "mine").encode())
    _put_vm_file(node, ref, "work/b.md", _edited(_REPORT, 5, "mine").encode())
    publish_tool = LibraryCreateLibraryFileTool(turn)
    conflict, saved = _published(
        _call(publish_tool, {"files": ["work/a.md", "work/b.md"]})
    )
    assert (conflict["status"], conflict["version_number"]) == ("conflict", 2)
    assert str(conflict["message"]).startswith(
        "Not saved. 1 region in work/a.md overlaps with v2 (chat 'Q3 notes'): "
        "lines 1-5.\n<<<<<<< library v2\ntheirs\n=======\nmine\n>>>>>>> your copy\n"
    )
    assert str(conflict["message"]).endswith(
        "Remove the markers, keep both intents, then publish again. If you "
        "can't tell which to keep, ask the user."
    )
    assert (saved["status"], saved["version_number"]) == ("saved", 2)
    marked = _vm_file(node, ref, "work/a.md")
    assert marked is not None and marked.startswith(b"<<<<<<< library v2\n")
    # The conflict copy is now based on the head that it shows.
    assert _checkout(db_session, calling, "work/a.md") == (first, 2)

    refused = _call(publish_tool, {"file": "work/a.md"})
    assert refused.is_error
    assert refused.content == "Resolve the 1 conflict region in work/a.md first."

    _put_vm_file(
        node, ref, "work/a.md", _edited(_REPORT, 1, "theirs and mine").encode()
    )
    [resolved] = _published(_call(publish_tool, {"file": "work/a.md"}))
    assert (resolved["status"], resolved["version_number"]) == ("saved", 3)


@pytest.mark.usefixtures("sandbox")
def test_a_copy_that_changed_during_the_publish_keeps_its_text_and_base(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    other = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(other, "report.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    _items(
        _call(
            LibraryPrepareMaterializeTool(turn),
            {
                "items": [{"library_file_id": str(artifact_id)}],
                "destination": {"directory": "work"},
            },
        )
    )
    _add_version(artifact_id, _edited(_REPORT, 9, "theirs").encode(), other)
    _put_vm_file(node, ref, "work/report.md", _edited(_REPORT, 2, "mine").encode())
    real_commit = artifact_operations.commit_version
    meanwhile = _edited(_REPORT, 2, "mine, edited again").encode()

    def commit_then_edit(*args: Any, **kwargs: Any) -> object:
        result = real_commit(*args, **kwargs)
        _put_vm_file(node, ref, "work/report.md", meanwhile)
        return result

    monkeypatch.setattr(artifact_operations, "commit_version", commit_then_edit)
    [merged] = _published(
        _call(LibraryCreateLibraryFileTool(turn), {"file": "work/report.md"})
    )
    assert (merged["status"], merged["version_number"]) == ("merged", 3)
    assert merged["message"] == (
        "Merged with v2 (chat 'Q3 notes') and saved v3. Your copy changed "
        "meanwhile, so it was not updated. Your next publish merges."
    )
    assert _vm_file(node, ref, "work/report.md") == meanwhile
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 1)


@pytest.mark.usefixtures("sandbox")
def test_a_chats_own_file_without_a_checkout_merges_from_its_newest_version(
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """A file that old code published has no checkout: its base is the
    newest version that this chat wrote."""
    calling = _chat(db_session, user, "Today")
    artifact_id = _artifact_id(_publish(calling, "report.md", _REPORT.encode()))
    other = _chat(db_session, user, "Q3 notes")
    _add_version(artifact_id, _edited(_REPORT, 9, "theirs").encode(), other)
    ref = _ref(db_session, user, calling)
    sandbox.write_file(ref, "report.md", _edited(_REPORT, 1, "mine").encode())
    [merged] = _published(
        _call(LibraryCreateLibraryFileTool(_turn(user, calling)), {"file": "report.md"})
    )
    assert (merged["status"], merged["version_number"]) == ("merged", 3)
    assert (
        _vm_file(node, ref, "report.md")
        == _edited(_edited(_REPORT, 9, "theirs"), 1, "mine").encode()
    )


@pytest.mark.usefixtures("sandbox", "node")
def test_a_rename_or_update_into_a_taken_name_is_a_clean_tool_error(
    db_session: Session,
    user: User,
) -> None:
    chat = _chat(db_session, user, "Reports")
    _publish(chat, "taken.md", b"taken")
    first = _publish(chat, "report.md", b"v1")
    artifact_id = _artifact_id(first)
    tool = LibraryManageLibraryTool(_turn(user, chat))
    rename = _call(
        tool,
        {
            "operations": [
                {
                    "operation": "rename",
                    "target": {"library_file_id": str(artifact_id)},
                    "new_name": "TAKEN.md",
                }
            ]
        },
    )
    assert (
        rename.content
        == "No operation succeeded:\n- 'TAKEN.md' already exists in this folder"
    )
    update = _call(
        tool,
        {
            "operations": [
                {
                    "operation": "update",
                    "library_file_id": str(artifact_id),
                    "file_uri": {"file_id": first},
                    "file_name": "taken.md",
                }
            ]
        },
    )
    assert (
        update.content
        == "No operation succeeded:\n- 'taken.md' already exists in this folder"
    )


@pytest.mark.usefixtures("node")
def test_folders_take_new_files_and_moves(
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
) -> None:
    chat = _chat(db_session, user, "Reports")
    turn = _turn(user, chat, ToolFamily.CLAUDE)
    tool = ArtifactTool(turn)
    created = json.loads(
        _call(tool, {"action": "create_folder", "name": "Q3"}).content
    )["results"][0]
    assert (created["ok"], created["folder_name"]) == (True, "Q3")
    folder_id = UUID(created["folder_id"])
    ref = _ref(db_session, user, chat)
    sandbox.write_file(ref, "plan.md", b"# Plan\n")
    sandbox.write_file(ref, "notes.md", b"# Notes\n")
    [plan] = _published(
        _call(tool, {"file_path": "plan.md", "folder_id": str(folder_id)})
    )
    [notes] = _published(_call(tool, {"file_path": "notes.md"}))
    moved = json.loads(
        _call(
            tool,
            {
                "action": "move",
                "url": f"/app/artifacts/{notes['library_file_id']}",
                "folder_id": str(folder_id),
            },
        ).content
    )["results"][0]
    assert (moved["ok"], moved["folder_name"]) == (True, "Q3")
    db_session.expire_all()
    for entry in (plan, notes):
        assert (
            db_session.get_one(
                ChatArtifact, UUID(str(entry["library_file_id"]))
            ).folder_id
            == folder_id
        )


def _listed(result: ToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    return json.loads(result.content)


def _folder(entry: dict[str, Any]) -> tuple[str, str]:
    return entry["name"], entry["path"]


@pytest.mark.usefixtures("node")
def test_an_agent_lists_folders_and_moves_one_with_everything_in_it(
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
) -> None:
    """A list shows each file's folder and the listed folder's child
    folders; folder_id lists one folder. A move takes a folder too, in both
    tool families."""
    chat = _chat(db_session, user, "Reports")
    turn = _turn(user, chat, ToolFamily.CLAUDE)
    tool = ArtifactTool(turn)

    def create_folder(name: str, parent: str | None = None) -> str:
        result = _listed(
            _call(
                tool,
                _without_none(
                    {"action": "create_folder", "name": name, "folder_id": parent}
                ),
            )
        )["results"][0]
        assert result["ok"], result
        return result["folder_id"]

    reports = create_folder("Reports")
    q3 = create_folder("Q3", reports)
    sandbox.write_file(_ref(db_session, user, chat), "plan.md", b"# Plan\n")
    [plan] = _published(_call(tool, {"file_path": "plan.md", "folder_id": q3}))

    top = _listed(_call(tool, {"action": "list"}))
    [entry] = top["files"]
    assert (entry["library_file_id"], entry["folder_id"], entry["folder_path"]) == (
        plan["library_file_id"],
        q3,
        "My Library/Reports/Q3",
    )
    assert _folder(top["folder"]) == ("My Library", "My Library")
    root = top["folder"]["folder_id"]
    assert [_folder(folder) for folder in top["folders"]] == [
        ("Reports", "My Library/Reports")
    ]
    inside = _listed(_call(tool, {"action": "list", "folder_id": reports}))
    assert inside["files"] == []
    assert [folder["folder_id"] for folder in inside["folders"]] == [q3]
    assert _folder(inside["folders"][0]) == ("Q3", "My Library/Reports/Q3")
    in_q3 = _listed(_call(LibraryListTool(turn), {"folder_id": q3}))
    assert [file["library_file_id"] for file in in_q3["files"]] == [
        plan["library_file_id"]
    ]
    assert in_q3["folders"] == []
    refused = _call(tool, {"action": "list", "folder_id": q3, "query": "plan"})
    assert refused.is_error

    moved = _listed(
        _call(tool, {"action": "move", "target_folder_id": q3, "folder_id": root})
    )["results"][0]
    assert (moved["ok"], moved["moved_folder_id"], moved["folder_name"]) == (
        True,
        q3,
        "My Library",
    )
    again = _listed(_call(tool, {"action": "list"}))
    assert again["files"][0]["folder_path"] == "My Library/Q3"
    assert sorted(_folder(folder) for folder in again["folders"]) == [
        ("Q3", "My Library/Q3"),
        ("Reports", "My Library/Reports"),
    ]

    back = _listed(
        _call(
            LibraryManageLibraryTool(turn),
            {
                "operations": [
                    {
                        "operation": "move",
                        "target": {"kind": "folder", "folder_id": q3},
                        "folder_id": reports,
                    }
                ]
            },
        )
    )["results"][0]
    assert (back["ok"], back["folder_name"]) == (True, "Reports")
    db_session.expire_all()
    assert db_session.get_one(LibraryFolder, UUID(q3)).ancestor_ids == [
        UUID(root),
        UUID(reports),
    ]
    # A folder cannot move into itself.
    into_itself = _call(
        tool, {"action": "move", "target_folder_id": reports, "folder_id": q3}
    )
    assert into_itself.is_error
    assert "cannot move into itself" in str(into_itself.content)


def _folder_with_files(db_session: Session, owner: User, chat: UUID) -> UUID:
    """A folder "Q3" with two files, and a child folder with one more."""
    q3 = library_db.create_library_folder__no_commit(db_session, owner.id, None, "Q3")
    drafts = library_db.create_library_folder__no_commit(
        db_session, owner.id, q3.id, "Drafts"
    )
    db_session.commit()
    for name, folder in (("a.md", q3), ("b.md", q3), ("c.md", drafts)):
        save_chat_artifact(
            name.encode(),
            name=name,
            mime_type="text/markdown",
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=ArtifactAtPath(
                chat_session_id=chat, path=f"{session_workspace(chat)}/{name}"
            ),
            folder_id=folder.id,
            writer_user_id=owner.id,
        )
    return q3.id


@pytest.mark.usefixtures("node", "sandbox")
def test_an_agent_renames_then_deletes_a_folder_after_approval_in_both_families(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    family: _Family,
) -> None:
    """A folder rename runs at once. A folder delete asks with a card that
    counts the files below it, then deletes the folder, its child folder
    and their files."""
    owner_chat = _chat(db_session, user, "Q3 planning")
    folder_id = _folder_with_files(db_session, user, owner_chat)
    file_ids = list(
        db_session.scalars(
            select(ChatArtifact.id).where(ChatArtifact.chat_session_id == owner_chat)
        )
    )
    assert len(file_ids) == 3
    chat = _sandbox_chat(db_session, user, monkeypatch, "Today")
    llm = family.llm(
        [
            family.rename_folder("rename", folder_id, "Q4"),
            family.delete_folder("delete", folder_id),
            Delta(content="Done."),
        ]
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    assert _stops(chat.send(llm)) == [packets.AWAITING_USER]

    [request] = _requests(db_session, chat.chat_session_id)
    assert (request.display_name, request.arguments) == (
        "Delete the folder Q4 and the 3 files in it. This cannot be undone.",
        {"Delete": ["the folder Q4 and the 3 files in it"]},
    )
    assert request.builtin_action == "onyx:artifacts.delete"
    db_session.expire_all()
    assert db_session.get_one(LibraryFolder, folder_id).name == "Q4"

    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    [renamed] = ManageResults.model_validate_json(last_tool_text(llm, "rename")).results
    assert (renamed.ok, renamed.folder_id, renamed.folder_name) == (
        True,
        folder_id,
        "Q4",
    )
    [deleted] = ManageResults.model_validate_json(last_tool_text(llm, "delete")).results
    assert (deleted.ok, deleted.folder_name, deleted.deleted) == (True, "Q4", True)
    db_session.expire_all()
    assert db_session.get(LibraryFolder, folder_id) is None
    assert all(_deleted(db_session, file_id) for file_id in file_ids)


@pytest.mark.parametrize("whose", ["stranger", "root"])
@pytest.mark.usefixtures("node", "sandbox")
def test_a_strangers_folder_and_my_library_refuse_rename_and_delete_in_both_families(
    db_session: Session, user: User, make_test_user: MakeTestUser, whose: str
) -> None:
    """A stranger's folder is not found, and My Library gets the Library's
    own refusal. A delete card shows nothing for a missing folder and names
    My Library apart."""
    if whose == "stranger":
        stranger = make_test_user("artifact_tools_folder_stranger")
        folder_id = _folder_with_files(
            db_session, stranger, _chat(db_session, stranger)
        )
        rename_error = delete_error = "Folder not found"
    else:
        folder_id = library_db.library_root_id(user.id)
        rename_error = "My Library cannot be renamed"
        delete_error = "My Library cannot be deleted"
    chat = _chat(db_session, user, "Today")
    manage = LibraryManageLibraryTool(_turn(user, chat))
    artifact = ArtifactTool(_turn(user, chat, ToolFamily.CLAUDE))
    target: dict[str, JsonValue] = {"kind": "folder", "folder_id": str(folder_id)}
    delete: dict[str, JsonValue] = {
        "operations": [{"operation": "delete", "target": target}]
    }
    rename = {
        "operations": [{"operation": "rename", "target": target, "new_name": "X"}]
    }
    calls: list[tuple[SandboxTool, dict[str, JsonValue], str]] = [
        (manage, rename, rename_error),
        (manage, delete, delete_error),
        (
            artifact,
            {"action": "rename", "target_folder_id": str(folder_id), "name": "X"},
            rename_error,
        ),
        (
            artifact,
            {"action": "delete", "target_folder_id": str(folder_id)},
            delete_error,
        ),
    ]
    for tool, arguments, error in calls:
        result = _call(tool, arguments)
        assert (result.is_error, result.content) == (
            True,
            f"No operation succeeded:\n- {error}",
        )
    card = manage.approval_details(delete)
    if whose == "stranger":
        assert card is None
        db_session.expire_all()
        assert db_session.get_one(LibraryFolder, folder_id).name == "Q3"
    else:
        assert card is not None
        assert card.payload == {"Delete": ["My Library (cannot be deleted)"]}


@pytest.mark.usefixtures("node", "sandbox")
def test_an_artifact_read_of_a_bare_library_file_id_reads_its_newest_version(
    db_session: Session, user: User
) -> None:
    """Ask Onyx and list results give a library_file_id; the artifact tool
    reads it as the file's newest version."""
    chat = _chat(db_session, user, "Reports")
    artifact_id = _artifact_id(_publish(chat, "notes.md", b"first\n"))
    _publish(chat, "notes.md", b"second\n")
    result = _call(
        ArtifactTool(_turn(user, _chat(db_session, user), ToolFamily.CLAUDE)),
        {"action": "read", "path": str(artifact_id)},
    )
    assert not result.is_error, result.content
    [item] = json.loads(result.content)["items"]
    assert (item["file"]["library_file_id"], item["file"]["version_number"]) == (
        str(artifact_id),
        2,
    )
    assert "second" in item["text"]


def _move_vm_file(
    node: RunningFakeAgent, ref: HarnessSandboxRef, source: str, target: str
) -> None:
    """`mv source target` in the VM."""
    data = node.agent.files.pop((str(ref.sandbox_id), str(ref.session_id), source))
    _put_vm_file(node, ref, target, data)


@pytest.mark.usefixtures("sandbox")
def test_a_moved_copy_publishes_as_a_new_file_with_a_hint(
    db_session: Session, node: RunningFakeAgent, user: User
) -> None:
    """After `mv` of checked-out copies, a publish of a new path makes a new
    file, and the result names at most three old paths, most recently
    changed file first, with the url to publish to. The old checkouts
    stay."""
    other = _chat(db_session, user, "Q3 notes")
    names = ["a.md", "b.md", "c.md", "d.md"]
    ids = [_artifact_id(_publish(other, name, _REPORT.encode())) for name in names]
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    for artifact_id in ids:
        _materialize(turn, artifact_id, "work")
    for name in names:
        _move_vm_file(node, ref, f"work/{name}", f"old/{name}")
    _put_vm_file(node, ref, "work/final.md", _REPORT.encode())

    [saved] = _published(
        _call(LibraryCreateLibraryFileTool(turn), {"file": "work/final.md"})
    )
    assert saved["status"] == "saved"
    assert saved["library_file_id"] not in [str(i) for i in ids]
    assert (
        saved["message"]
        == "Saved final.md v1. Published as a new file. "
        + " ".join(
            f"If you moved {name} from work/{name}, publish to its url "
            f"({artifact_url(artifact_id, 1)}) to add a version."
            for name, artifact_id in reversed(list(zip(names, ids, strict=True)))
            if name != "a.md"
        )
        + " And 1 more."
    )
    assert _checkout(db_session, calling, "work/a.md") == (ids[0], 1)


def test_the_moved_hint_needs_a_new_file_of_the_same_type_and_a_stat(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """A new file of another type, a new version of a checked-out file, and
    a new file when the stat fails get no hint, though a checked-out copy
    is gone."""
    other = _chat(db_session, user, "Q3 notes")
    moved_id = _artifact_id(_publish(other, "report.md", _REPORT.encode()))
    kept_id = _artifact_id(_publish(other, "kept.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    _materialize(turn, moved_id, "work")
    _materialize(turn, kept_id, "work")
    _move_vm_file(node, ref, "work/report.md", "old/report.md")
    _put_vm_file(node, ref, "work/notes.txt", b"notes\n")
    _put_vm_file(node, ref, "work/kept.md", _edited(_REPORT, 1, "mine").encode())
    publish = LibraryCreateLibraryFileTool(turn)

    [text] = _published(_call(publish, {"file": "work/notes.txt"}))
    assert text["message"] == "Saved notes.txt v1."
    [version] = _published(_call(publish, {"file": "work/kept.md"}))
    assert (version["library_file_id"], version["message"]) == (
        str(kept_id),
        "Saved kept.md v2.",
    )

    def fail(*_args: object, **_kwargs: object) -> None:
        raise HarnessSandboxError("The VM did not answer")

    monkeypatch.setattr(sandbox, "stat_files", fail)
    _put_vm_file(node, ref, "work/final.md", _REPORT.encode())
    [saved] = _published(_call(publish, {"file": "work/final.md"}))
    assert (saved["status"], saved["message"]) == ("saved", "Saved final.md v1.")


@pytest.mark.usefixtures("node", "sandbox")
def test_the_delete_card_names_folders_and_says_when_one_is_empty(
    db_session: Session, user: User
) -> None:
    empty = library_db.create_library_folder__no_commit(
        db_session, user.id, None, "Empty"
    )
    q3 = library_db.create_library_folder__no_commit(
        db_session, user.id, empty.id, "Q3"
    )
    db_session.commit()
    root = library_db.library_root_id(user.id)
    manage = LibraryManageLibraryTool(_turn(user, _chat(db_session, user)))
    card = manage.approval_details(
        {
            "operations": [
                {
                    "operation": "move",
                    "target": {"kind": "folder", "folder_id": str(q3.id)},
                    "folder_id": str(root),
                },
                {
                    "operation": "rename",
                    "target": {"kind": "folder", "folder_id": str(q3.id)},
                    "new_name": "Q4",
                },
                {
                    "operation": "delete",
                    "target": {"kind": "folder", "folder_id": str(empty.id)},
                },
            ]
        }
    )
    assert card is not None
    assert (card.display_name, card.payload) == (
        "Delete the folder Empty (empty). This cannot be undone.",
        {
            "Delete": ["the folder Empty (empty)"],
            "Also in this call": [
                "move the folder Q3 to My Library",
                "rename the folder Q3 to Q4",
            ],
        },
    )


@pytest.mark.usefixtures("sandbox")
def test_a_merge_with_this_chats_own_version_names_its_earlier_publish(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """Two copies of one file in one chat: the second publish merges the
    first one's version, which the result calls this chat's earlier
    publish, not a chat by its title."""
    other = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(other, "report.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    for directory in ("one", "two"):
        _items(
            _call(
                LibraryPrepareMaterializeTool(turn),
                {
                    "items": [{"library_file_id": str(artifact_id)}],
                    "destination": {"directory": directory},
                },
            )
        )
    publish_tool = LibraryCreateLibraryFileTool(turn)
    _put_vm_file(node, ref, "one/report.md", _edited(_REPORT, 2, "first").encode())
    [saved] = _published(_call(publish_tool, {"file": "one/report.md"}))
    assert (saved["status"], saved["version_number"]) == ("saved", 2)

    _put_vm_file(node, ref, "two/report.md", _edited(_REPORT, 9, "second").encode())
    [merged] = _published(_call(publish_tool, {"file": "two/report.md"}))
    assert (merged["status"], merged["version_number"]) == ("merged", 3)
    assert str(merged["message"]).startswith(
        "Merged with v2 (your earlier publish) and saved v3."
    )


def _version_texts(db_session: Session, artifact_id: UUID) -> list[str]:
    db_session.expire_all()
    return [
        get_default_file_store().read_file(file_id, mode="b").read().decode()
        for file_id in db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        )
    ]


def _materialize(turn: SandboxTurn, artifact_id: UUID, directory: str) -> None:
    _items(
        _call(
            LibraryPrepareMaterializeTool(turn),
            {
                "items": [{"library_file_id": str(artifact_id)}],
                "destination": {"directory": directory},
            },
        )
    )


@pytest.mark.parametrize("ending", ["stop", "error"])
@pytest.mark.usefixtures("sandbox")
def test_a_publish_that_ends_after_a_save_onto_a_file_keeps_that_version(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
    ending: str,
) -> None:
    """A Stop or an error after a save onto an existing file deletes only
    the file that the call created. The saved version stays, so its number
    is never reused, and another chat's later publish from the old base
    merges with it: no change is lost."""
    owner = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(owner, "report.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    _materialize(turn, artifact_id, "work")
    other = _chat(db_session, user, "Review")
    other_turn = _turn(user, other)
    other_ref = _ref(db_session, user, other)
    _materialize(other_turn, artifact_id, "work")

    mine = _edited(_REPORT, 2, "mine")
    _put_vm_file(node, ref, "work/report.md", mine.encode())
    _put_vm_file(node, ref, "work/new.md", b"# New\n")
    _put_vm_file(node, ref, "work/late.md", b"# Late\n")
    signal = CancellationSignal()
    real_commit = artifact_operations.commit_version
    real_save = artifact_operations.save_chat_artifact

    def commit_then_stop(*args: Any, **kwargs: Any) -> object:
        result = real_commit(*args, **kwargs)
        signal.cancel("user")
        return result

    def late_save_fails(content: bytes, **kwargs: Any) -> PublishedFile:
        if kwargs["name"] == "late.md":
            raise RuntimeError("the database is gone")
        return real_save(content, **kwargs)

    publish_tool = LibraryCreateLibraryFileTool(turn)
    arguments: dict[str, JsonValue] = {
        "files": ["work/new.md", "work/report.md", "work/late.md"]
    }
    with monkeypatch.context() as patched:
        if ending == "stop":
            patched.setattr(artifact_operations, "commit_version", commit_then_stop)
            with pytest.raises(AgentCancelled):
                _call(publish_tool, arguments, signal)
        else:
            patched.setattr(artifact_operations, "save_chat_artifact", late_save_fails)
            assert _call(publish_tool, arguments).is_error

    # The created file is gone; the version on the existing file stays.
    db_session.expire_all()
    assert (
        db_session.scalars(
            select(ChatArtifact).where(ChatArtifact.chat_session_id == calling)
        ).all()
        == []
    )
    assert _version_texts(db_session, artifact_id) == [_REPORT, mine]
    # The copy's checkout still names its base, so a publish again finds
    # its change already saved.
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 1)

    # Another chat, still on v1, edits another line: it merges with v2.
    theirs = _edited(_REPORT, 9, "theirs")
    _put_vm_file(node, other_ref, "work/report.md", theirs.encode())
    [merged] = _published(
        _call(LibraryCreateLibraryFileTool(other_turn), {"file": "work/report.md"})
    )
    assert (merged["status"], merged["version_number"]) == ("merged", 3)
    both = _edited(mine, 9, "theirs")
    assert _version_texts(db_session, artifact_id)[-1] == both

    [again] = _published(_call(publish_tool, {"file": "work/report.md"}))
    assert (again["status"], again["version_number"]) == ("unchanged", 3)
    assert _vm_file(node, ref, "work/report.md") == both.encode()
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 3)


@pytest.mark.usefixtures("sandbox")
def test_an_explicit_base_below_the_chats_one_checkout_wins(
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """The chat's one checkout of a file is at v2, and the copy at another
    path names v1 as its base. The lower base wins, so v2's change merges
    in and is not dropped."""
    owner = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(owner, "report.md", _REPORT.encode()))
    theirs = _edited(_REPORT, 9, "theirs")
    _add_version(artifact_id, theirs.encode(), owner)
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    _materialize(turn, artifact_id, "work")
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 2)

    _put_vm_file(node, ref, "mine.md", _edited(_REPORT, 2, "mine").encode())
    [merged] = _published(
        _call(
            LibraryReplaceLibraryFileTool(turn),
            {
                "library_file_id": str(artifact_id),
                "file": "mine.md",
                "expected_current_version": 1,
            },
        )
    )
    assert (merged["status"], merged["version_number"]) == ("merged", 3)
    assert _version_texts(db_session, artifact_id)[-1] == _edited(theirs, 2, "mine")


@pytest.mark.usefixtures("node")
def test_a_base_from_the_arguments_is_recorded_before_the_save(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
) -> None:
    """A publish that fails after its save still leaves the copy's base in
    its checkout, so the next publish of the copy needs no base and finds
    its change saved."""
    owner = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(owner, "report.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    sandbox.write_file(ref, "mine.md", _edited(_REPORT, 2, "mine").encode())
    real_commit = artifact_operations.commit_version

    def commit_then_fail(*args: Any, **kwargs: Any) -> object:
        real_commit(*args, **kwargs)
        raise RuntimeError("the pod stopped")

    with monkeypatch.context() as patched:
        patched.setattr(artifact_operations, "commit_version", commit_then_fail)
        failed = _call(
            LibraryReplaceLibraryFileTool(turn),
            {
                "library_file_id": str(artifact_id),
                "file": "mine.md",
                "expected_current_version": 1,
            },
        )
    assert failed.is_error
    assert _checkout(db_session, calling, "mine.md") == (artifact_id, 1)

    [again] = _published(_call(LibraryCreateLibraryFileTool(turn), {"file": "mine.md"}))
    assert again["status"] == "unchanged"
    assert again["message"] == "No changes to save: your copy matches v2."
    assert _checkout(db_session, calling, "mine.md") == (artifact_id, 2)


@pytest.mark.usefixtures("sandbox")
def test_a_conflict_whose_write_back_fails_shows_its_regions(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    owner = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(owner, "report.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    _materialize(turn, artifact_id, "work")
    _add_version(artifact_id, _edited(_REPORT, 1, "theirs").encode(), owner)
    mine = _edited(_REPORT, 1, "mine").encode()
    _put_vm_file(node, ref, "work/report.md", mine)

    def write_fails(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the VM is gone")

    monkeypatch.setattr(turn.sandbox, "write_file", write_fails)
    [conflict] = _published(
        _call(LibraryCreateLibraryFileTool(turn), {"file": "work/report.md"})
    )
    assert (conflict["status"], conflict["version_number"]) == ("conflict", 2)
    db_session.expire_all()
    head = db_session.get_one(ChatArtifactVersion, (artifact_id, 2))
    assert conflict["file_id"] == head.file_id
    assert conflict["message"] == (
        "Not saved. 1 region in work/report.md overlaps with v2 (chat 'Q3 "
        "notes'): lines 1-5. The markers were not written to your copy: it "
        "changed meanwhile, or the write failed. The regions, with v2 first "
        "and your copy second:\n"
        "<<<<<<< library v2\ntheirs\n=======\nmine\n>>>>>>> your copy\n"
        "Your copy is unchanged. Publish again to get the markers in it."
    )
    assert _vm_file(node, ref, "work/report.md") == mine
    assert _checkout(db_session, calling, "work/report.md") == (artifact_id, 1)


@pytest.mark.usefixtures("sandbox")
def test_the_marker_guard_counts_only_our_labeled_markers(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """Git's own markers and one lone label in a new file publish. A copy
    of a Library file with our markers is refused with their count, even
    when it is over the merge limits."""
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    publish_tool = LibraryCreateLibraryFileTool(turn)
    owner = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(owner, "report.md", _REPORT.encode()))
    _materialize(turn, artifact_id, "work")
    _put_vm_file(
        node,
        ref,
        "git.md",
        b"<<<<<<< HEAD\na\n=======\nb\n>>>>>>> main\nQuoted:\n>>>>>>> your copy\n",
    )
    [saved] = _published(_call(publish_tool, {"file": "git.md"}))
    assert saved["status"] == "saved"

    region = "<<<<<<< library v1\na\n=======\nb\n>>>>>>> your copy\n"
    _put_vm_file(node, ref, "work/report.md", (region + "text\n" + region).encode())
    monkeypatch.setattr(commit, "MERGE_MAX_BYTES", 10)
    refused = _call(publish_tool, {"file": "work/report.md"})
    assert refused.is_error
    assert refused.content == (
        "Resolve the 2 conflict regions in work/report.md first."
    )


@pytest.mark.usefixtures("sandbox", "node")
def test_a_copy_whose_checkout_is_not_recorded_is_an_item_error(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
) -> None:
    owner = _chat(db_session, user, "Q3 notes")
    first = _artifact_id(_publish(owner, "a.md", b"a\n"))
    second = _artifact_id(_publish(owner, "b.md", b"b\n"))
    calling = _chat(db_session, user, "Today")
    real_upsert = artifact_operations.upsert_library_checkout
    calls: list[str] = []

    def upsert_fails_first(
        chat_session_id: UUID, vm_path: str, file_id: UUID, base_version: int
    ) -> None:
        calls.append(vm_path)
        if len(calls) == 1:
            raise RuntimeError("the database is gone")
        real_upsert(chat_session_id, vm_path, file_id, base_version)

    monkeypatch.setattr(
        artifact_operations, "upsert_library_checkout", upsert_fails_first
    )
    failed, copied = _items(
        _call(
            LibraryPrepareMaterializeTool(_turn(user, calling)),
            {
                "items": [
                    {"library_file_id": str(first)},
                    {"library_file_id": str(second)},
                ],
                "destination": {"directory": "work"},
            },
        )
    )
    assert failed["status"] == "error"
    assert failed["error"] == (
        "work/a.md was copied, but its version was not recorded; copy it again"
    )
    assert copied["status"] == "written"
    assert _checkout(db_session, calling, "work/b.md") == (second, 1)


# Permission and delete checks at the save (plans/library-build.md,
# "Permissions and agent tools (v3)", decision 3 and fix 2)


@pytest.fixture
def stranger(
    db_session: Session,
    tenant_cache: CacheBackend,
    make_test_user: MakeTestUser,
    idle: Idle,
) -> Generator[User, None, None]:
    """A second real user, with a drive and a sandbox of their own."""
    stranger = make_test_user("artifact_tools_stranger")
    yield stranger
    assert chat_turn_work.wait_idle(timeout=30)
    _wait_until(idle)
    _forget_sandboxes(db_session, tenant_cache, stranger.id)


def _give_to(db_session: Session, artifact_id: UUID, owner: User) -> None:
    """Move the file into the root of `owner`'s drive: after this, only
    `owner` has a role on it."""
    root = library_db.get_or_create_library_root(db_session, owner.id)
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == artifact_id)
        .values(root_id=root.id, folder_id=root.id)
    )
    db_session.commit()


_SAVED_ORIGINS = (
    FileOrigin.CHAT_ARTIFACT,
    FileOrigin.CHAT_ARTIFACT_THUMBNAIL,
    FileOrigin.CHAT_FILE_PREVIEW,
)


def _spy_on_stored_files(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The ids of the published files, thumbnails and previews that saves
    upload from now on, whether their save keeps them or not. It patches the
    store's class, so other tests' class patches still apply after it."""
    store_class = type(get_default_file_store())
    real_save = store_class.save_file
    uploaded: list[str] = []

    def save_file(self: FileStore, *args: Any, **kwargs: Any) -> str:
        if kwargs.get("file_origin") in _SAVED_ORIGINS:
            # Named first: a refused save raises from save_file.
            kwargs["file_id"] = kwargs.get("file_id") or str(uuid4())
            uploaded.append(kwargs["file_id"])
        return real_save(self, *args, **kwargs)

    monkeypatch.setattr(store_class, "save_file", save_file)
    return uploaded


def _kept_files(db_session: Session, file_ids: Sequence[str]) -> list[str]:
    """The files of `file_ids` that still have a record or an object."""
    db_session.expire_all()
    store = get_default_file_store()
    if not isinstance(store, S3BackedFileStore):
        raise RuntimeError("Bug: the tests need the S3 file store")
    client = store._get_s3_client()
    kept: list[str] = []
    for file_id in file_ids:
        try:
            client.head_object(
                Bucket=store._get_bucket_name(), Key=store._get_s3_key(file_id)
            )
            has_object = True
        except ClientError:
            has_object = False
        if has_object or db_session.get(FileRecord, file_id) is not None:
            kept.append(file_id)
    return kept


_REFUSED = {
    "forbidden": "Not saved: you can no longer edit {}. Publish your copy under "
    "another name to save it as a new file.",
    "deleted": "Not saved: {} was deleted. Publish again to save your copy as a "
    "new file.",
}


def _assert_refused(
    item: dict[str, JsonValue], status: str, file_id: UUID | None, name: str
) -> None:
    assert (item["status"], item["message"], item.get("library_file_id")) == (
        status,
        _REFUSED[status].format(name),
        None if file_id is None else str(file_id),
    )
    assert not {"version_number", "file_id", "url"} & item.keys()


def _publish_during(
    monkeypatch: pytest.MonkeyPatch,
    tool: SandboxTool,
    arguments: dict[str, JsonValue],
    patch: tuple[object, str, Callable[..., object]],
) -> tuple[list[dict[str, JsonValue]], list[str]]:
    """The files of a publish that runs with the attribute `patch` replaced,
    and the ids of the files that its saves stored."""
    with monkeypatch.context() as patched:
        uploaded = _spy_on_stored_files(patched)
        patched.setattr(*patch)
        return _published(_call(tool, arguments)), uploaded


def _assert_new_file(tool: SandboxTool, path: str, old_id: UUID) -> None:
    [again] = _published(_call(tool, {"file": path}))
    assert (again["status"], again["version_number"]) == ("saved", 1)
    assert again["library_file_id"] != str(old_id)


@pytest.mark.usefixtures("node")
def test_a_publish_onto_a_file_that_the_user_cannot_edit_is_forbidden_per_file(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    stranger: User,
) -> None:
    """User B's chat publishes onto user A's files: through a checkout of
    the path, through B's own file that A got after the lookup (the save's
    check), and at a path whose placed file A got after the lookup. Each is
    a per-file forbidden result with no version and no stored file; the
    other files of the call save. A url of A's file is the uniform not
    found, which tells B nothing (test_a_replace_of_a_file_that_is_not_yours_never_starts_the_vm)."""
    theirs = _artifact_id(_publish(_chat(db_session, user, "Plans"), "plan.md", b"a"))
    calling = _chat(db_session, stranger, "Today")
    ref = _ref(db_session, stranger, calling)
    publish_tool = LibraryCreateLibraryFileTool(_turn(stranger, calling))

    # A checkout of the path names A's file.
    checkout_key = (calling, f"{session_workspace(calling)}/work/plan.md")
    library_db.upsert_library_checkout(*checkout_key, theirs, 1)
    sandbox.write_file(ref, "work/plan.md", b"b's change")
    sandbox.write_file(ref, "work/notes.md", b"notes")
    forbidden, saved = _published(
        _call(publish_tool, {"files": ["work/plan.md", "work/notes.md"]})
    )
    _assert_refused(forbidden, "forbidden", theirs, "plan.md")
    assert (saved["status"], saved["file_name"]) == ("saved", "notes.md")
    assert _version_texts(db_session, theirs) == ["a"]
    # The refused checkout is gone, so the path publishes as a new file.
    assert db_session.get(LibraryCheckout, checkout_key) is None
    _assert_new_file(publish_tool, "work/plan.md", theirs)

    # B's own file goes to A's drive between the lookup and the save.
    draft = _artifact_id(_publish(calling, "draft.md", b"draft\n"))
    sandbox.write_file(ref, "draft.md", b"draft, edited\n")
    sandbox.write_file(ref, "extra.md", b"extra")
    real_commit = artifact_operations.commit_version

    def commit_after_a_transfer(file_id: UUID, *args: Any, **kwargs: Any) -> object:
        _give_to(db_session, file_id, user)
        return real_commit(file_id, *args, **kwargs)

    (forbidden, saved), uploaded = _publish_during(
        monkeypatch,
        publish_tool,
        {"files": ["draft.md", "extra.md"]},
        (artifact_operations, "commit_version", commit_after_a_transfer),
    )
    _assert_refused(forbidden, "forbidden", draft, "draft.md")
    assert (saved["status"], saved["file_name"]) == ("saved", "extra.md")
    assert _version_texts(db_session, draft) == ["draft\n"]
    assert _kept_files(db_session, uploaded) == [saved["file_id"]]

    # The placed file at the path goes to A's drive after the lookup, so the
    # save at the path finds it.
    late = _artifact_id(_publish(calling, "late.md", b"late"))
    _give_to(db_session, late, user)
    sandbox.write_file(ref, "late.md", b"late, edited")
    sandbox.write_file(ref, "extra2.md", b"extra2")
    (forbidden, saved), uploaded = _publish_during(
        monkeypatch,
        publish_tool,
        {"files": ["late.md", "extra2.md"]},
        (artifact_operations, "get_chat_file_at_path", lambda *_args: None),
    )
    _assert_refused(forbidden, "forbidden", late, "late.md")
    assert saved["status"] == "saved"
    assert _version_texts(db_session, late) == ["late"]
    assert _kept_files(db_session, uploaded) == [saved["file_id"]]

    # The chat's own path of a file that A has is forbidden at the lookup;
    # a call whose every file is refused is a tool error with the texts.
    refused = _call(publish_tool, {"file": "late.md"})
    assert refused.is_error
    assert refused.content == _REFUSED["forbidden"].format("late.md")
    assert _version_texts(db_session, late) == ["late"]

    # A refused save of a file with a thumbnail and a preview keeps none of
    # its three stored files.
    deck = _artifact_id(_publish(calling, "deck.pdf", b"%PDF-1"))
    _give_to(db_session, deck, user)
    uploaded = _spy_on_stored_files(monkeypatch)
    with pytest.raises(library_db.LibraryForbidden):
        save_chat_artifact(
            b"%PDF-2",
            name="deck.pdf",
            mime_type="application/pdf",
            title=None,
            thumbnail=b"thumb",
            preview_pdf=BytesIO(b"%PDF-preview"),
            target=ArtifactById(artifact_id=deck),
            writer_user_id=stranger.id,
            writer_chat_session_id=calling,
        )
    assert len(uploaded) == 3
    assert _kept_files(db_session, uploaded) == []
    assert _version_texts(db_session, deck) == ["%PDF-1"]


@pytest.mark.usefixtures("node")
def test_an_update_or_a_publish_into_a_folder_that_the_user_cannot_edit_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    user: User,
    stranger: User,
) -> None:
    """An update of a file that A got after the lookup is refused at the
    save. A publish into A's folder is the uniform not found before any
    save, so a version of another file of the call is not saved unseen.
    When B's own folder is deleted after that check, only the new file is
    forbidden: the version saved onto another file stays and is reported."""
    calling = _chat(db_session, stranger, "Today")
    target = _artifact_id(_publish(calling, "target.md", b"target"))
    source = _publish(calling, "source.md", b"source")
    real_copy = artifact_operations.append_copied_artifact_version

    def copy_after_a_transfer(*args: Any, artifact_id: UUID, **kwargs: Any) -> object:
        _give_to(db_session, artifact_id, user)
        return real_copy(*args, artifact_id=artifact_id, **kwargs)

    uploaded = _spy_on_stored_files(monkeypatch)
    with monkeypatch.context() as patched:
        patched.setattr(
            artifact_operations, "append_copied_artifact_version", copy_after_a_transfer
        )
        with pytest.raises(ToolCallException) as refused:
            artifact_operations.manage(
                stranger.id,
                CancellationSignal(),
                ManageLibraryArguments(
                    operations=[
                        UpdateOperation(
                            operation="update",
                            library_file_id=target,
                            file_uri=FileUri(file_id=source),
                        )
                    ]
                ),
                conflict_message=lambda error: f"now v{error.current_version}",
                chat_session_id=calling,
            )
    assert refused.value.llm_facing_message == (
        "No operation succeeded:\n- Not saved: you can no longer edit target.md."
    )
    assert _version_texts(db_session, target) == ["target"]
    assert len(uploaded) == 1
    assert _kept_files(db_session, uploaded) == []

    theirs = library_db.create_library_folder__no_commit(
        db_session, user.id, None, "Shared"
    )
    mine = library_db.create_library_folder__no_commit(
        db_session, stranger.id, None, "Mine"
    )
    db_session.commit()
    draft = _artifact_id(_publish(calling, "draft.md", b"draft\n"))
    ref = _ref(db_session, stranger, calling)
    publish_tool = LibraryCreateLibraryFileTool(_turn(stranger, calling))
    sandbox.write_file(ref, "draft.md", b"draft, edited\n")
    sandbox.write_file(ref, "new.md", b"new")
    uploaded.clear()
    result = _call(
        publish_tool, {"files": ["draft.md", "new.md"], "folder_id": str(theirs.id)}
    )
    assert result.is_error
    assert result.content == "Folder not found"
    assert _version_texts(db_session, draft) == ["draft\n"]
    assert uploaded == []

    real_check = artifact_operations.require_library_folder

    def check_then_delete(*args: Any, **kwargs: Any) -> LibraryFolder:
        checked = real_check(*args, **kwargs)
        items = [LibraryItemRef(kind=LibraryItemKind.FOLDER, id=mine.id)]
        assert delete_owned_library_items(stranger.id, items).failed_ids == []
        return checked

    (saved, forbidden), uploaded = _publish_during(
        monkeypatch,
        publish_tool,
        {"files": ["draft.md", "new.md"], "folder_id": str(mine.id)},
        (artifact_operations, "require_library_folder", check_then_delete),
    )
    assert (saved["status"], saved["library_file_id"], saved["version_number"]) == (
        "saved",
        str(draft),
        2,
    )
    _assert_refused(forbidden, "forbidden", None, "new.md")
    assert _version_texts(db_session, draft) == ["draft\n", "draft, edited\n"]
    assert _kept_files(db_session, uploaded) == [saved["file_id"]]


def test_a_restore_that_loses_edit_during_the_save_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user: User,
    stranger: User,
) -> None:
    """The restore route checks EDIT, then the file goes to another drive
    before the save: the save refuses it, and the route gives the same 404
    as for a file that the user never had."""
    chat = _chat(db_session, user, "Reports")
    _publish(chat, "report.md", b"v1")
    artifact_id = _artifact_id(_publish(chat, "report.md", b"v2"))
    real_copy = library_api.append_copied_artifact_version

    def copy_after_a_transfer(*args: Any, artifact_id: UUID, **kwargs: Any) -> object:
        _give_to(db_session, artifact_id, stranger)
        return real_copy(*args, artifact_id=artifact_id, **kwargs)

    monkeypatch.setattr(
        library_api, "append_copied_artifact_version", copy_after_a_transfer
    )
    with pytest.raises(OnyxError) as refused:
        library_api.restore_library_file_version(
            artifact_id, 1, None, user=user, db_session=db_session
        )
    assert refused.value.error_code == OnyxErrorCode.NOT_FOUND
    assert _version_texts(db_session, artifact_id) == ["v1", "v2"]


@pytest.mark.usefixtures("sandbox")
def test_a_file_deleted_during_a_publish_is_deleted_per_file(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    node: RunningFakeAgent,
    user: User,
) -> None:
    """A delete between the commit's head read and its save, or just before
    the publish records a base from the arguments in the path's checkout,
    gives the file the deleted result, not a failed call; the call's new
    file stays. A publish of the path afterwards makes a new file."""
    other = _chat(db_session, user, "Q3 notes")
    artifact_id = _artifact_id(_publish(other, "report.md", _REPORT.encode()))
    calling = _chat(db_session, user, "Today")
    turn = _turn(user, calling)
    ref = _ref(db_session, user, calling)
    _materialize(turn, artifact_id, "work")
    _put_vm_file(node, ref, "work/report.md", _edited(_REPORT, 2, "mine").encode())
    _put_vm_file(node, ref, "work/new.md", b"# New\n")
    real_save = commit.save_chat_artifact

    def save_after_a_delete(content: bytes, **kwargs: Any) -> PublishedFile:
        _delete(db_session, user, artifact_id)
        return real_save(content, **kwargs)

    publish_tool = LibraryCreateLibraryFileTool(turn)
    (saved, deleted), uploaded = _publish_during(
        monkeypatch,
        publish_tool,
        {"files": ["work/new.md", "work/report.md"]},
        (commit, "save_chat_artifact", save_after_a_delete),
    )
    assert (saved["status"], saved["file_name"]) == ("saved", "new.md")
    _assert_refused(deleted, "deleted", artifact_id, "report.md")
    assert _deleted(db_session, artifact_id)
    # The refused save left no stored file.
    assert len(uploaded) == 2
    assert _kept_files(db_session, uploaded) == [saved["file_id"]]
    _assert_new_file(publish_tool, "work/report.md", artifact_id)

    plan = _artifact_id(_publish(other, "plan.md", b"v1"))
    _put_vm_file(node, ref, "mine.md", b"mine")
    real_upsert = artifact_operations.upsert_library_checkout

    def upsert_after_a_delete(
        chat_session_id: UUID, vm_path: str, file_id: UUID, base_version: int
    ) -> None:
        _delete(db_session, user, file_id)
        real_upsert(chat_session_id, vm_path, file_id, base_version)

    with monkeypatch.context() as patched:
        patched.setattr(
            artifact_operations, "upsert_library_checkout", upsert_after_a_delete
        )
        result = _call(
            LibraryReplaceLibraryFileTool(turn),
            {
                "library_file_id": str(plan),
                "file": "mine.md",
                "expected_current_version": 1,
            },
        )
    assert result.is_error
    assert result.content == _REFUSED["deleted"].format("plan.md")
    assert _deleted(db_session, plan)
    _assert_new_file(publish_tool, "mine.md", plan)


# --- Approvals of writes that others can read (v3 decision 4) ---------------


class _Shared(BaseModel):
    """A user's private file a.md in My Library and a folder "Team" that an
    ORG grant and a USER grant for `reader` share."""

    model_config = {"arbitrary_types_allowed": True}

    owner: User
    reader: User
    team: UUID
    private_file: UUID


def _grant(
    db_session: Session,
    *,
    folder_id: UUID | None = None,
    file_id: UUID | None = None,
    user_id: UUID | None = None,
) -> None:
    db_session.add(
        LibraryGrant(
            folder_id=folder_id,
            file_id=file_id,
            principal_kind=LibraryGrantPrincipal.ORG
            if user_id is None
            else LibraryGrantPrincipal.USER,
            user_id=user_id,
            role=LibraryRole.READ,
        )
    )
    db_session.commit()


@pytest.fixture
def shared(db_session: Session, user: User, make_test_user: MakeTestUser) -> _Shared:
    reader = make_test_user("artifact_tools_reader")
    team = library_db.create_library_folder__no_commit(
        db_session, user.id, None, "Team"
    )
    db_session.commit()
    _grant(db_session, folder_id=team.id)
    _grant(db_session, folder_id=team.id, user_id=reader.id)
    private_file = _artifact_id(
        _publish(_chat(db_session, user, "Notes"), "a.md", b"a")
    )
    return _Shared(owner=user, reader=reader, team=team.id, private_file=private_file)


def _in_team(db_session: Session, shared: _Shared, name: str) -> tuple[UUID, str]:
    """A file of a new chat, moved into Team: its id and its first version's
    file id."""
    first = _publish(_chat(db_session, shared.owner), name, b"v1")
    library_db.move_library_file__no_commit(
        db_session, shared.owner.id, _artifact_id(first), shared.team
    )
    db_session.commit()
    return _artifact_id(first), first


def _folder_of(db_session: Session, file_id: UUID) -> UUID | None:
    db_session.expire_all()
    return db_session.get_one(ChatArtifact, file_id).folder_id


def _audience() -> str:
    company = load_settings().company_name or "your organization"
    return f"Visible to 1 more person and Anyone at {company}"


def _move(file_id: UUID, folder_id: UUID) -> dict[str, JsonValue]:
    return {
        "operation": "move",
        "target": {"library_file_id": str(file_id)},
        "folder_id": str(folder_id),
    }


def _manage(*operations: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {"operations": list(operations)}


def _manage_step(call_id: str, *operations: dict[str, JsonValue]) -> Delta:
    return tool_step(
        LibraryManageLibraryTool.NAME, call_id, {"operations": list(operations)}
    )


def _send(
    monkeypatch: pytest.MonkeyPatch, chat: SandboxChat, *steps: Delta
) -> tuple[ChatLLM, list[str | None]]:
    """Send a message whose response makes the calls `steps`: the model and
    the response's stops."""
    llm = _Library().llm([*steps, Delta(content="Done.")])
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    return llm, _stops(chat.send(llm))


@pytest.mark.parametrize(
    ("family", "tool", "arguments", "line"),
    [
        (
            ToolFamily.OPENAI,
            LibraryManageLibraryTool,
            lambda shared: _manage(_move(shared.private_file, shared.team)),
            "Move a.md into Team",
        ),
        (
            ToolFamily.CLAUDE,
            ArtifactTool,
            lambda shared: {
                "action": "move",
                "url": f"/app/artifacts/{shared.private_file}",
                "folder_id": str(shared.team),
            },
            "Move a.md into Team",
        ),
        (
            ToolFamily.OPENAI,
            LibraryCreateLibraryFileTool,
            lambda shared: {"file": "new.md", "folder_id": str(shared.team)},
            "Publish new.md into Team",
        ),
        (
            ToolFamily.CLAUDE,
            ArtifactTool,
            lambda shared: {"file_path": "new.md", "folder_id": str(shared.team)},
            "Publish new.md into Team",
        ),
    ],
)
def test_a_move_or_a_new_file_into_a_shared_folder_asks_to_widen(
    db_session: Session,
    shared: _Shared,
    family: ToolFamily,
    tool: Callable[[SandboxTurn], SandboxTool],
    arguments: Callable[[_Shared], dict[str, JsonValue]],
    line: str,
) -> None:
    """The card names the new readers and keeps them for the write. The
    action always asks: no "Always allow"."""
    turn = _turn(shared.owner, _chat(db_session, shared.owner, "Today"), family)
    card = tool(turn).approval_details(arguments(shared))
    assert card is not None and card.payload is not None
    assert (card.builtin_action, card.display_name) == (
        LIBRARY_WIDEN_ACTION,
        f"{line}. {_audience()}.",
    )
    assert card.payload["_approved_readers"] == sorted(
        [library_db.ORG_PRINCIPAL, f"USER:{shared.reader.id}"]
    )
    assert action_always_asks(db_session, None, LIBRARY_WIDEN_ACTION)


def test_a_publish_to_a_path_whose_row_has_no_versions_asks_to_widen(
    db_session: Session, shared: _Shared
) -> None:
    """The publish makes a new file for such a row."""
    chat = _chat(db_session, shared.owner, "Today")
    db_session.add(
        ChatArtifact(
            chat_session_id=chat,
            user_id=shared.owner.id,
            path=f"{session_workspace(chat)}/new.md",
        )
    )
    db_session.commit()
    card = LibraryCreateLibraryFileTool(_turn(shared.owner, chat)).approval_details(
        {"file": "new.md", "folder_id": str(shared.team)}
    )
    assert card is not None and card.builtin_action == LIBRARY_WIDEN_ACTION


def test_a_narrowing_move_a_new_folder_and_a_private_publish_do_not_ask(
    db_session: Session, shared: _Shared
) -> None:
    chat = _chat(db_session, shared.owner, "Today")
    turn = _turn(shared.owner, chat)
    in_team, _first = _in_team(db_session, shared, "t.md")
    root = library_db.library_root_id(shared.owner.id)
    manage = LibraryManageLibraryTool(turn)
    new_folder: dict[str, JsonValue] = {
        "operation": "create_folder",
        "name": "Inner",
        "parent_folder_id": str(shared.team),
    }
    assert manage.approval_details(_manage(_move(in_team, root))) is None
    assert manage.approval_details(_manage(new_folder)) is None
    assert (
        ArtifactTool(_turn(shared.owner, chat, ToolFamily.CLAUDE)).approval_details(
            {"action": "create_folder", "name": "Inner", "folder_id": str(shared.team)}
        )
        is None
    )
    assert LibraryCreateLibraryFileTool(turn).approval_details({"file": "x.md"}) is None


def test_a_new_version_of_a_shared_file_asks_with_the_publish_action(
    db_session: Session, shared: _Shared
) -> None:
    """By url (replace, and the Claude family), by the chat's own path, and
    by restore_version. A file that only the user reads, also through a
    grant, does not ask."""
    chat = _chat(db_session, shared.owner, "Team notes")
    file_id = _artifact_id(_publish(chat, "plan.md", b"v1"))
    turn = _turn(shared.owner, chat)
    replace: dict[str, JsonValue] = {
        "library_file_id": str(file_id),
        "file": "plan.md",
        "expected_current_version": 1,
    }
    _grant(db_session, file_id=file_id, user_id=shared.owner.id)
    assert LibraryReplaceLibraryFileTool(turn).approval_details(replace) is None
    library_db.move_library_file__no_commit(
        db_session, shared.owner.id, file_id, shared.team
    )
    db_session.commit()
    restore: dict[str, JsonValue] = {
        "operation": "restore_version",
        "library_file_id": str(file_id),
        "version_number": 1,
    }
    for card in [
        LibraryReplaceLibraryFileTool(turn).approval_details(replace),
        LibraryCreateLibraryFileTool(turn).approval_details({"file": "plan.md"}),
        LibraryManageLibraryTool(turn).approval_details(_manage(restore)),
        ArtifactTool(_turn(shared.owner, chat, ToolFamily.CLAUDE)).approval_details(
            {"file_path": "plan.md", "url": f"/app/artifacts/{file_id}"}
        ),
    ]:
        assert card is not None
        assert (card.builtin_action, card.display_name) == (
            LIBRARY_PUBLISH_ACTION,
            "Save a new version of plan.md. Others can read it.",
        )


@pytest.mark.usefixtures("node")
def test_a_grant_added_after_the_approval_refuses_the_write(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    sandbox: FirecrackerHarnessSandbox,
    shared: _Shared,
    make_test_user: MakeTestUser,
) -> None:
    """The write rechecks the readers under its lock: a move fails and a
    publish into the folder is a refused file. Asked again, the card names
    the new reader and the publish runs."""
    chat = _sandbox_chat(db_session, shared.owner, monkeypatch, "Today")
    sandbox.write_file(chat.ref(db_session), "new.md", b"# N\n")

    def publish(call_id: str) -> Delta:
        return tool_step(
            LibraryCreateLibraryFileTool.NAME,
            call_id,
            {"file": "new.md", "folder_id": str(shared.team)},
        )

    texts: dict[str, str] = {}
    for call_id, step in [
        ("move", _manage_step("move", _move(shared.private_file, shared.team))),
        ("publish", publish("publish")),
    ]:
        llm, stops = _send(monkeypatch, chat, step)
        assert stops == [packets.AWAITING_USER]
        late = make_test_user(f"artifact_tools_late_{call_id}")
        _grant(db_session, folder_id=shared.team, user_id=late.id)
        _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
        texts[call_id] = last_tool_text(llm, call_id)
    assert (
        "would become visible to people that the user did not approve"
        in (texts["move"])
    )
    assert _folder_of(db_session, shared.private_file) != shared.team
    assert (
        "Not saved: the folder of new.md is visible to people that the user "
        "did not approve. Publish again to ask the user." in texts["publish"]
    )

    llm, _stops_again = _send(monkeypatch, chat, publish("again"))
    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    [saved] = _published(ToolResult(content=last_tool_text(llm, "again")))
    assert saved["status"] == "saved"
    assert _folder_of(db_session, UUID(str(saved["library_file_id"]))) == shared.team


@pytest.mark.usefixtures("node", "sandbox")
def test_a_program_runs_an_approved_widening_move(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, shared: _Shared
) -> None:
    """A code mode program's call waits under the program's call; after the
    approval, the call finds its card by its request and the move runs."""
    chat = _sandbox_chat(db_session, shared.owner, monkeypatch, "Today")
    llm = ChatLLM(
        [
            code_step(
                CLAUDE_CODE_MODE,
                "code",
                "r = await tools.artifact__artifact(action='move', "
                f"url='/app/artifacts/{shared.private_file}', "
                f"folder_id='{shared.team}')\n"
                "print(r['results'][0]['ok'])\n",
            ),
            Delta(content="Done."),
        ],
        family=ToolFamily.CLAUDE,
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    assert _stops(chat.send(llm, code_mode=True)) == [packets.AWAITING_USER]
    [request] = _requests(db_session, chat.chat_session_id)
    assert request.builtin_action == LIBRARY_WIDEN_ACTION
    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    assert "True" in last_tool_text(llm, "code"), last_tool_text(llm, "code")
    assert _folder_of(db_session, shared.private_file) == shared.team


@pytest.mark.usefixtures("node", "sandbox")
def test_an_approved_delete_covers_no_shared_write_in_a_later_call(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, shared: _Shared
) -> None:
    """After an approved delete, a delete with a widening move asks with the
    widening action, and a delete with an update of a shared file asks with
    the publish action; each card lists every write. "Approve for this chat"
    of a widening card is a single approval."""
    notes = _chat(db_session, shared.owner)
    doomed, spare, last = (
        _artifact_id(_publish(notes, name, b"x")) for name in ("o.md", "b.md", "c.md")
    )
    plan, plan_v1 = _in_team(db_session, shared, "plan.md")
    chat = _sandbox_chat(db_session, shared.owner, monkeypatch, "Today")

    def delete(file_id: UUID) -> dict[str, JsonValue]:
        return {"operation": "delete", "target": {"library_file_id": str(file_id)}}

    _send(monkeypatch, chat, _Library().delete("one", doomed))
    _decide(db_session, chat, ApprovalChoice.APPROVE_ONCE)
    assert _deleted(db_session, doomed)

    llm, stops = _send(
        monkeypatch,
        chat,
        _manage_step("mixed", delete(spare), _move(shared.private_file, shared.team)),
    )
    assert stops == [packets.AWAITING_USER]
    request = _requests(db_session, chat.chat_session_id)[-1]
    assert (request.builtin_action, request.display_name) == (
        LIBRARY_WIDEN_ACTION,
        f"Move a.md into Team. {_audience()}. Delete b.md. This cannot be undone.",
    )
    _decide(db_session, chat, ApprovalChoice.APPROVE_SESSION)
    assert '"ok":true' in last_tool_text(llm, "mixed")
    assert _deleted(db_session, spare)
    assert _folder_of(db_session, shared.private_file) == shared.team
    granted = get_session_granted_builtin_actions(db_session, chat.chat_session_id)
    assert LIBRARY_WIDEN_ACTION not in granted

    update_plan: dict[str, JsonValue] = {
        "operation": "update",
        "library_file_id": str(plan),
        "file_uri": {"file_id": plan_v1},
        "expected_current_version": 1,
    }
    _llm, stops = _send(
        monkeypatch, chat, _manage_step("update", delete(last), update_plan)
    )
    assert stops == [packets.AWAITING_USER]
    request = _requests(db_session, chat.chat_session_id)[-1]
    assert (request.decision, request.builtin_action, request.display_name) == (
        None,
        LIBRARY_PUBLISH_ACTION,
        "Save a new version of plan.md. Others can read it. Delete c.md. This "
        "cannot be undone.",
    )


@pytest.mark.usefixtures("node", "sandbox")
def test_an_unattended_run_refuses_a_widening_move_and_a_delete_and_parks_on_a_shared_publish(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, shared: _Shared
) -> None:
    chat = _sandbox_chat(db_session, shared.owner, monkeypatch, "Daily digest")
    task = create_scheduled_task(
        db_session=db_session,
        user_id=shared.owner.id,
        name="Daily digest",
        prompt="Share my notes",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
    )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat.chat_session_id,
    )
    db_session.commit()
    try:
        llm, stops = _send(
            monkeypatch,
            chat,
            _manage_step("move", _move(shared.private_file, shared.team)),
        )
        assert stops != [packets.AWAITING_USER]
        assert "this run cannot ask for it, so it did not run" in last_tool_text(
            llm, "move"
        )
        assert _requests(db_session, chat.chat_session_id) == []
        assert _folder_of(db_session, shared.private_file) != shared.team

        llm, stops = _send(
            monkeypatch, chat, _Library().delete("delete", shared.private_file)
        )
        assert stops != [packets.AWAITING_USER]
        assert "this run cannot ask for it, so it did not run" in last_tool_text(
            llm, "delete"
        )
        assert _requests(db_session, chat.chat_session_id) == []
        assert not _deleted(db_session, shared.private_file)

        in_team, _first = _in_team(db_session, shared, "s.md")
        _llm, stops = _send(
            monkeypatch, chat, _Library().restore("restore", in_team, 1, None)
        )
        assert stops == [packets.AWAITING_USER]
        [request] = _requests(db_session, chat.chat_session_id)
        assert request.builtin_action == LIBRARY_PUBLISH_ACTION
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == shared.owner.id)
        )
        db_session.commit()


@pytest.mark.usefixtures("node", "sandbox")
def test_a_turn_that_runs_without_asking_refuses_only_a_widening_move(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, shared: _Shared
) -> None:
    """A widening move is refused; a version of a shared file runs."""
    chat_session_id = _chat(db_session, shared.owner, "Eval")
    in_team, _first = _in_team(db_session, shared, "s.md")
    llm = _Library().llm(
        [
            _manage_step("move", _move(shared.private_file, shared.team)),
            _Library().restore("restore", in_team, 1, None),
            Delta(content="Ok"),
        ]
    )
    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", False)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
    )
    parts = list(
        handle_stream_message_objects(
            new_msg_req=SendMessageRequest(
                message="Share it.", chat_session_id=chat_session_id, stream=True
            ),
            user=shared.owner,
            approval_mode=ApprovalMode.RUN_WITHOUT_ASKING,
        )
    )
    assert _stops(parts) != [packets.AWAITING_USER]
    assert "this run cannot ask for it, so it did not run" in last_tool_text(
        llm, "move"
    )
    assert '"ok":true' in last_tool_text(llm, "restore")
    assert _requests(db_session, chat_session_id) == []
    assert _folder_of(db_session, shared.private_file) != shared.team
