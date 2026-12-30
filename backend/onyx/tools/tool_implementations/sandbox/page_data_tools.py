import json
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue
from sqlalchemy.orm import Session
from typing_extensions import override

from onyx.agents.tools import ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import user_can_edit_hosted_page
from onyx.db.hosted_page_data import (
    HOSTED_PAGE_DATA_MAX_BYTES,
    HOSTED_PAGE_DATA_MAX_DEPTH,
    HOSTED_PAGE_DATA_MAX_NAMES,
    HOSTED_PAGE_DATA_NAME_RULE,
    get_page_data_entries,
    get_page_data_value,
    write_page_data__no_commit,
)
from onyx.db.scheduled_task import (
    get_page_of_run_chat,
    record_page_data_write__no_commit,
)
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.models import ToolResult
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.interface import (
    ToolDefinition,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.code_mode.stubs import MAX_TOOL_ARGUMENT_BYTES
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.page_tools import (
    PAGES_NAMESPACE,
    PAGES_NAMESPACE_DESCRIPTION,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SandboxTool
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

_PAGE = "The published artifact's `library_file_id`."
_RUN_PAGE_RULE = (
    "- A run of an automation that refreshes an artifact uses the saved data of "
    "that artifact only.\n"
)
OTHER_PAGE_ERROR = (
    "This run uses the saved data of the artifact that its automation refreshes, "
    "and of no other artifact"
)
TOO_LARGE_ERROR = (
    f"One call can save a value of at most {MAX_TOOL_ARGUMENT_BYTES >> 10} KiB. "
    "Save larger data under several names."
)
PAGE_CHANGED_ERROR = (
    "The automation refreshes another artifact now, or none, so this run cannot "
    "use the saved data of this artifact"
)
_JSON_OBJECT = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)


class ReadPageDataArguments(BaseModel):
    library_file_id: UUID = Field(description=_PAGE)
    name: str | None = Field(
        default=None,
        description="The name of the value to read. null lists every name.",
    )


class WritePageDataArguments(BaseModel):
    library_file_id: UUID = Field(description=_PAGE)
    name: str = Field(description="The name of the value.")
    # JsonValue alone has an empty schema, and code mode leaves out a None
    # argument unless its schema accepts null.
    value: JsonValue | None = Field(description="The new value: any JSON value.")
    revision: int | None = Field(
        description=(
            "The `revision` that the last read of this name returned. null "
            "for a name that has no value."
        )
    )


@contextmanager
def _editable_page(turn: SandboxTurn, artifact_id: UUID) -> Iterator[Session]:
    """A session for a call on the hosted page `artifact_id`. A tool error
    while hosted pages are off, for a page that the user cannot edit, in a
    run with a page for any other page, and for each OnyxError of the call."""
    # An admin can turn hosted pages off while the turn runs.
    if not load_hosted_pages_enabled():
        raise tool_error("Published artifacts are turned off.")
    try:
        with get_session_with_current_tenant() as db_session:
            run_page = get_page_of_run_chat(db_session, turn.chat_session_id)
            if run_page is not None and run_page.page_id != artifact_id:
                raise tool_error(OTHER_PAGE_ERROR)
            if run_page is not None and not run_page.task_names_it:
                raise tool_error(PAGE_CHANGED_ERROR)
            user = fetch_user_by_id(db_session, turn.user_id)
            if user is None or not user_can_edit_hosted_page(
                db_session, artifact_id, user
            ):
                raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
            yield db_session
    except OnyxError as error:
        raise tool_error(error.detail) from error


def _result(
    tool_name: str, artifact_id: UUID, name: str | None, returned: dict[str, JsonValue]
) -> ToolResult:
    """`returned` for the model and for a program. The chat's row gets the
    page and the name, not the value."""
    return ToolResult(
        content=json.dumps(returned, ensure_ascii=False),
        details=CustomToolCallSummary(
            tool_name=tool_name,
            response_type="json",
            tool_result={"library_file_id": str(artifact_id), "name": name},
        ),
    )


class ReadPageDataTool(SandboxTool):
    """Reads the saved data of a hosted page that the turn's user can edit."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "read_page_data"
    DESCRIPTION = (
        "Reads the saved data of a published artifact that the user can edit. Saved "
        "data is the artifact's own store of named JSON values. Everyone who "
        "opens the artifact shares it, and a new version of the artifact keeps it.\n\n"
        "Usage:\n"
        "- With `name`, it returns that value with its `revision`. A name "
        "that has no value returns `revision` null.\n"
        "- Without `name`, it returns `values`: every name with its "
        "revision, its size in bytes and the time of its last write, without "
        "the values.\n"
        "- Read a value before you write it: a write names the revision "
        "that the read returned.\n" + _RUN_PAGE_RULE
    )
    arguments = ReadPageDataArguments
    display_name = "Read artifact data"
    RUNS_AGAIN = True

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "read_data"
    code_mode_result = _JSON_OBJECT

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(ReadPageDataArguments, invocation.arguments)
        page_id, name = arguments.library_file_id, arguments.name
        returned: dict[str, JsonValue]
        with _editable_page(self._turn, page_id) as db_session:
            if name is None:
                returned = {
                    "values": [
                        entry.model_dump(mode="json")
                        for entry in get_page_data_entries(db_session, page_id)
                    ]
                }
            else:
                found = get_page_data_value(db_session, page_id, name)
                returned = (
                    {"name": name, "revision": None, "value": None}
                    if found is None
                    else found.model_dump(mode="json")
                )
        return _result(self.name, page_id, name, returned)


class WritePageDataTool(SandboxTool):
    """Saves one value of the saved data of a hosted page that the turn's
    user can edit, under the revision rule of every write."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "write_page_data"
    DESCRIPTION = (
        "Saves one named JSON value in the saved data of a published artifact that "
        "the user can edit. The artifact shows the value to everyone who opens "
        "it, with no new version of the artifact.\n\n"
        "Usage:\n"
        "- `revision` is the revision that the last read of this name "
        "returned, or null for a name that has no value. A write that names "
        "an older revision is refused: read the value again, make your "
        "change to what you read, and write with its revision.\n"
        "- It returns the value's new revision.\n"
        f"- {HOSTED_PAGE_DATA_NAME_RULE}\n"
        f"- The arguments of one call have at most "
        f"{MAX_TOOL_ARGUMENT_BYTES >> 10} KiB together. Save larger data "
        "under several names.\n"
        f"- A value has at most {HOSTED_PAGE_DATA_MAX_DEPTH} levels of lists "
        f"and objects. An artifact has at most {HOSTED_PAGE_DATA_MAX_NAMES} values "
        f"and {HOSTED_PAGE_DATA_MAX_BYTES >> 20} MiB of saved data.\n" + _RUN_PAGE_RULE
    )
    arguments = WritePageDataArguments
    display_name = "Write artifact data"
    # A second run of a write that landed is refused as stale.
    RUNS_AGAIN = True

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "write_data"
    code_mode_result = _JSON_OBJECT

    @override
    def tool_definition(self) -> ToolDefinition:
        # A strict definition cannot take `value`, which is any JSON.
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(WritePageDataArguments, invocation.arguments)
        page_id, name = arguments.library_file_id, arguments.name
        # Code mode bounds a program's arguments. A direct call gets the same.
        text = json.dumps(arguments.value, ensure_ascii=False, separators=(",", ":"))
        if len(text.encode(errors="surrogatepass")) > MAX_TOOL_ARGUMENT_BYTES:
            raise tool_error(TOO_LARGE_ERROR)
        with _editable_page(self._turn, page_id) as db_session:
            entry = write_page_data__no_commit(
                db_session,
                page_id,
                name,
                arguments.value,
                revision=arguments.revision,
                user_id=self._turn.user_id,
            )
            # With the write, so a run is a success exactly when one landed.
            record_page_data_write__no_commit(
                db_session, self._turn.chat_session_id, page_id, entry.revision
            )
            db_session.commit()
        return _result(self.name, page_id, name, entry.model_dump(mode="json"))


def build_page_data_tools(
    turn: SandboxTurn, *, host: bool, publish: bool
) -> list[SandboxTool]:
    """The saved data tools, for a turn that has either page tool
    (`build_page_tools`): the chat of an automation run with a page reads and
    writes the data of that page."""
    return [ReadPageDataTool(turn), WritePageDataTool(turn)] if host or publish else []
