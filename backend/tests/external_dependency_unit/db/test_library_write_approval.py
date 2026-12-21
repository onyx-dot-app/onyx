"""The approval card of each Library tool write path. A write to the user's
own file asks nothing; a delete and a save with no merge (forced) ask."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from functools import partial
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.runtime import Run
from onyx.agents.tools import PendingToolInput, ToolInvocation
from onyx.cache.factory import get_cache_backend
from onyx.chat.run_store import ChatRunStore
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.library_names import effective_file_name
from onyx.db.models import ApprovalRequest, User
from onyx.integrations.models import (
    LIBRARY_FORCED_WRITE_ACTION,
    LIBRARY_UNRULED_WRITE_ACTION,
    ApprovalMode,
)
from onyx.integrations.policy import always_asks
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolCall
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.query_and_chat import chat_backend
from onyx.tools.models import ToolApprovalDetails, ToolCallException, ToolContext
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.artifact_operations import (
    _FORCED_KEY,
    _FORCED_LINE,
    CANNOT_ASK,
    NOT_APPROVED_FORCED,
)
from onyx.tools.tool_implementations.sandbox.models import (
    RenameOperation,
    artifact_url,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    ARTIFACTS_DELETE_APPROVAL,
    ARTIFACTS_WRITE_APPROVAL,
    ArtifactTool,
    LibraryEditTool,
    LibraryManageLibraryTool,
    LibraryReplaceLibraryFileTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.chat.test_chat_tool_approvals import _saved_turn
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
)
from tests.external_dependency_unit.db.test_library_tool_reach import (
    _calling_chat,
    _case,
    _own_chat_file,
    _publish_in_chat,
    _Tools,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_FORCE = "artifact publish url force"


def _cards(tools: _Tools, file_id: UUID) -> dict[str, ToolApprovalDetails | None]:
    """The card of each write path of both tool families on the file."""
    tools.turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    target = {"library_file_id": str(file_id)}
    url = artifact_url(file_id, 1)
    # No card looks at the source of an update.
    source = str(uuid4())
    manage = partial(
        LibraryManageLibraryTool(tools.turn).approval_details,
        run_id="run",
        call_id="call",
    )
    artifact = partial(
        ArtifactTool(tools.turn).approval_details, run_id="run", call_id="call"
    )
    return {
        "replace": LibraryReplaceLibraryFileTool(tools.turn).approval_details(
            {**target, "file": "notes.md"}, run_id="run", call_id="call"
        ),
        "edit": LibraryEditTool(tools.turn).approval_details(
            {
                "file": str(file_id),
                "version_number": 1,
                "edits": [{"old_text": "version", "new_text": "edition"}],
                "purpose": "Fix a word.",
            },
            run_id="run",
            call_id="call",
        ),
        "artifact publish url": artifact(
            {"action": "publish", "url": url, "file_path": "notes.md"}
        ),
        _FORCE: artifact(
            {"action": "publish", "url": url, "file_path": "notes.md", "force": True}
        ),
        "artifact publish url path": artifact(
            {"action": "publish", "url": url, "path": source}
        ),
        "restore": manage(
            {
                "operations": [
                    {"operation": "restore_version", **target, "version_number": 1}
                ]
            }
        ),
        "artifact restore": artifact({"action": "restore", "url": url}),
        "update": manage(
            {
                "operations": [
                    {"operation": "update", **target, "file_uri": {"file_id": source}}
                ]
            }
        ),
        "rename": manage(
            {
                "operations": [
                    {"operation": "rename", "target": target, "new_name": "new.md"}
                ]
            }
        ),
        "artifact rename": artifact({"action": "rename", "url": url, "name": "new.md"}),
    }


@pytest.mark.parametrize("relation", ["own", "own_upload", "other"])
def test_only_a_forced_save_of_a_reached_file_asks(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
    relation: str,
) -> None:
    with _case(db_session, make_test_user, relation) as (caller, file_id, owner):
        tools = _Tools(monkeypatch, caller)
        tools.turn.chat_session_id = _calling_chat(
            db_session, caller, relation, file_id
        )
        cards = _cards(tools, file_id)
        forced = cards.pop(_FORCE)
        assert all(card is None for card in cards.values()), cards
        if relation == "other":
            # The write refuses the file, so no card names it.
            assert forced is None
            return
        assert forced is not None and forced.payload is not None
        assert forced.builtin_action == LIBRARY_FORCED_WRITE_ACTION
        assert forced.scope == ARTIFACTS_WRITE_APPROVAL
        assert forced.display_name.endswith(" with no merge")
        assert forced.payload[_FORCED_KEY] == _FORCED_LINE
        assert owner.email not in forced.model_dump_json()


class _Chat:
    """A saved chat turn of the caller with its run store and the Library
    tools, and a chat grant for the delete action."""

    def __init__(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        caller: User,
        own: CoeditFile,
    ) -> None:
        self.db_session = db_session
        self.own = own
        self.tools = _Tools(monkeypatch, caller)
        self.chat = _saved_turn(db_session, caller, 0, 0)
        # A decision only saves: no run waits for it here.
        monkeypatch.setattr(
            chat_backend,
            "_continue_response",
            lambda session, *_args, **_kwargs: session.commit(),
        )
        self.tools.turn.chat_session_id = self.chat.chat_session_id
        self.tools.turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
        self.manage = LibraryManageLibraryTool(self.tools.turn)
        self.artifact = ArtifactTool(self.tools.turn)
        self.store = ChatRunStore(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            chat_session_id=self.chat.chat_session_id,
            response_id=self.chat.response_id,
            visible_response_ids=[],
            cache=get_cache_backend(tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE),
            follow_up_steps=2,
            user=caller,
            persona_id=0,
            tools=[self.manage, self.artifact],
            approval_mode=ApprovalMode.INTERACTIVE,
        )
        self.calls = 0
        # The request that each call waited for, by call ID.
        self.requests: dict[str, ApprovalRequest] = {}
        self.delete = {
            "operation": "delete",
            "target": {
                "library_file_id": str(
                    _publish_in_chat(own, "old.md", self.chat.chat_session_id)
                )
            },
        }
        _call_id, row, _decision = self.ask_tool(
            self.manage.name, {"operations": [self.delete]}
        )
        assert row is not None
        assert row.builtin_action == ARTIFACTS_DELETE_APPROVAL.builtin_action
        self.chat.decide(db_session, row.id, ApprovalChoice.APPROVE_SESSION)
        # The chat grant approves the next delete with no question.
        assert self.ask_tool(self.manage.name, {"operations": [self.delete]})[1] is None

    def ask_tool(
        self,
        name: str,
        arguments: dict[str, JsonValue],
        program: ToolCall | None = None,
    ) -> tuple[str, ApprovalRequest | None, PendingToolInput | None]:
        """Ask for the approval of a call of the tool `name`, as a run does:
        the call ID, the request that waits for the user and its decision;
        None: the call runs with no question. With `program`, the call is
        the program's next call (`program:<index>`), whose request the run
        store records under the program's call."""
        self.calls += 1
        if program is None:
            call = ToolCall(id=f"call-{self.calls}", name=name, arguments=arguments)
        else:
            call = ToolCall(
                id=f"{program.id}:{self.calls}", name=name, arguments=arguments
            )
        before = {row.id for row in self.chat.rows(self.db_session)}
        decision = self.store.request_approval(
            MagicMock(spec=Run, id=str(self.chat.response_id)),
            program or call,
            None if program is None else call,
            next(tool for tool in (self.manage, self.artifact) if tool.name == name),
        )
        if decision is None:
            return call.id, None, None
        assert isinstance(decision, PendingToolInput)
        [row] = [row for row in self.chat.rows(self.db_session) if row.id not in before]
        assert row.tool_call_id == (call.id if program is None else program.id)
        self.requests[call.id] = row
        return call.id, row, decision

    def run_artifact(
        self,
        call_id: str,
        arguments: dict[str, JsonValue],
        approval: ApprovalRequest | None = None,
    ) -> str:
        """The result or the tool error of the artifact call, with the
        request that it waited for: `approval`, or else the request of the
        call."""
        approval = approval or self.requests.get(call_id)
        invocation = ToolInvocation(
            call_id=call_id,
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
            in_program=":" in call_id,
            approval_id=None if approval is None else str(approval.id),
        )
        try:
            return self.artifact._run(invocation, ToolContext()).content
        except ToolCallException as error:
            return error.llm_facing_message

    def run(self, call_id: str, *operations: Mapping[str, object]) -> str:
        """The result or the tool error of the manage call, with the request
        that the call waited for."""
        approval = self.requests.get(call_id)
        invocation = ToolInvocation(
            call_id=call_id,
            arguments={"operations": [dict(operation) for operation in operations]},
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
            approval_id=None if approval is None else str(approval.id),
        )
        try:
            return self.manage._run(invocation, ToolContext()).content
        except ToolCallException as error:
            return error.llm_facing_message.removeprefix("No operation succeeded:\n- ")


@contextmanager
def _chat(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[_Chat, UUID], None, None]:
    """The chat and a file of the caller's chat."""
    caller = make_test_user("write_approval_owner")
    with coedit_file(db_session, caller) as own:
        chat = _Chat(db_session, monkeypatch, caller, own)
        try:
            yield chat, _own_chat_file(db_session, own, chat.tools).library_file_id
        finally:
            db_session.rollback()
            delete_messages_and_files_from_chat_session(
                chat.chat.chat_session_id, db_session
            )


def _forced_publish(file_id: UUID) -> dict[str, JsonValue]:
    return {
        "action": "publish",
        "url": artifact_url(file_id, 1),
        "file_path": "notes.md",
        "force": True,
    }


def test_a_forced_publish_asks_each_time(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _chat(db_session, make_test_user, monkeypatch) as (chat, file_id):
        arguments = _forced_publish(file_id)
        call_id, row, decision = chat.ask_tool(chat.artifact.name, arguments)
        assert row is not None and decision is not None
        assert row.builtin_action == LIBRARY_FORCED_WRITE_ACTION
        assert row.arguments[_FORCED_KEY] == _FORCED_LINE
        assert not decision.can_approve_for_chat
        chat.chat.decide(db_session, row.id, ApprovalChoice.APPROVE_SESSION)
        # No chat grant: the next forced publish asks again.
        assert chat.ask_tool(chat.artifact.name, arguments)[1] is not None
        # The approved call passes the approval and the lookup; the VM is
        # the next step.
        assert chat.run_artifact(call_id, arguments) == "the VM started"
        assert chat.run_artifact("another-call", arguments) == NOT_APPROVED_FORCED


def test_a_plain_publish_and_a_rename_ask_nothing(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _chat(db_session, make_test_user, monkeypatch) as (chat, file_id):
        publish: dict[str, JsonValue] = {
            "action": "publish",
            "url": artifact_url(file_id, 1),
            "file_path": "notes.md",
        }
        assert chat.ask_tool(chat.artifact.name, publish)[1] is None
        assert chat.run_artifact("no-card", publish) == "the VM started"
        rename: dict[str, JsonValue] = {
            "operation": "rename",
            "target": {"library_file_id": str(file_id)},
            "new_name": "taken.md",
        }
        assert chat.ask_tool(chat.manage.name, {"operations": [rename]})[1] is None
        assert '"ok":true' in chat.run("no-card", rename).replace(" ", "")
        db_session.expire_all()
        assert effective_file_name(db_session, file_id) == "taken.md"


def _program() -> ToolCall:
    return ToolCall(id=f"program-{uuid4().hex[:8]}", name="execute_code", arguments={})


def test_a_programs_forced_call_runs_on_the_approval_of_that_call_only(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _chat(db_session, make_test_user, monkeypatch) as (chat, file_id):
        program = _program()
        forced = _forced_publish(file_id)
        call_id, row, _decision = chat.ask_tool(chat.artifact.name, forced, program)
        assert row is not None and row.builtin_action == LIBRARY_FORCED_WRITE_ACTION
        assert chat.run_artifact(call_id, forced, row) == NOT_APPROVED_FORCED
        chat.chat.decide(db_session, row.id, ApprovalChoice.APPROVE_ONCE)
        assert chat.run_artifact(call_id, forced, row) == "the VM started"
        # Another call of the program gets no approved request: it asks.
        assert chat.run_artifact(f"{program.id}:99", forced) == NOT_APPROVED_FORCED


def test_an_operation_with_no_rule_asks_each_time(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _chat(db_session, make_test_user, monkeypatch) as (chat, file_id):
        monkeypatch.delitem(artifact_operations.OPERATION_APPROVAL, RenameOperation)
        rename: dict[str, JsonValue] = {
            "operation": "rename",
            "target": {"library_file_id": str(file_id)},
            "new_name": "taken.md",
        }
        operations: dict[str, JsonValue] = {"operations": [chat.delete, rename]}
        _call_id, row, _decision = chat.ask_tool(chat.manage.name, operations)
        assert row is not None
        assert row.builtin_action == LIBRARY_UNRULED_WRITE_ACTION
        chat.chat.decide(db_session, row.id, ApprovalChoice.APPROVE_SESSION)
        # The approval gave no chat grant: the same call asks again.
        assert chat.ask_tool(chat.manage.name, operations)[1] is not None
        assert always_asks(None, LIBRARY_UNRULED_WRITE_ACTION)


def test_a_reference_with_a_control_character_is_not_a_call(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _chat(db_session, make_test_user, monkeypatch) as (chat, file_id):
        rename: dict[str, JsonValue] = {
            "operation": "rename",
            "target": {"library_file_id": str(file_id)},
            "new_name": "taken.md",
        }
        poison: dict[str, JsonValue] = {
            "operation": "rename",
            "target": {"file_id": "a\x00b"},
            "new_name": "x",
        }
        # The arguments do not parse, so no card and no run.
        call_id, row, _decision = chat.ask_tool(
            chat.manage.name, {"operations": [rename, poison]}
        )
        assert row is None
        assert "control characters" in chat.run(call_id, rename, poison)
        db_session.expire_all()
        assert effective_file_name(db_session, file_id) == "report.md"


def test_a_run_that_cannot_ask_says_so(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _chat(db_session, make_test_user, monkeypatch) as (chat, file_id):
        chat.tools.turn.can_ask = False
        # A run without asking (evals) gates nothing, so no card was shown.
        assert (
            chat.run_artifact("no-card", _forced_publish(file_id))
            == f"{NOT_APPROVED_FORCED} {CANNOT_ASK}"
        )
