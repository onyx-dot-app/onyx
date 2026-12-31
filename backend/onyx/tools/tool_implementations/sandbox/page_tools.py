from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    HOSTED_PAGE_MAX_BYTES,
    host_own_chat_artifact__no_commit,
)
from onyx.db.scheduled_task import (
    get_page_of_run_chat,
    record_page_publish__no_commit,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import PAGE_HOST_ACTION
from onyx.llm.models import ToolResult
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.interface import parse_tool_arguments
from onyx.tools.models import (
    CodeModeExposure,
    CustomToolCallSummary,
    ToolApprovalScope,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox.artifact_operations import (
    PagePublish,
    copy_page,
    publish_page,
)
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactPublished,
    ArtifactVersionConflict,
    PublishedFiles,
    PublishedPageVersion,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    FILE_CHANGES_SEQUENCE,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.utils.logger import setup_logger

logger = setup_logger()

NO_PAGE_ERROR = "This run has no artifact to refresh; nothing was published"
PAGE_CHANGED_ERROR = (
    "The automation refreshes another artifact now, or none; nothing was "
    "published. Its next run refreshes the artifact that it names then"
)

PAGES_NAMESPACE = "pages"
# One line for the group of the page tools: code mode shows the first one's.
PAGES_NAMESPACE_DESCRIPTION = (
    "Publish a published HTML file as an artifact that runs in Onyx, publish "
    "versions of the published artifacts that the user can edit, and read and "
    "write an artifact's saved data."
)
PAGE_HOST_APPROVAL = ToolApprovalScope(builtin_action=PAGE_HOST_ACTION)


def _page_url(page_id: UUID) -> str:
    return f"{WEB_DOMAIN.rstrip('/')}/artifacts/{page_id}"


class HostPageArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    library_file_id: UUID = Field(
        description="The published HTML file's `library_file_id`, from the publish result."
    )


class HostPageTool(SandboxTool):
    """Hosts an HTML file that the turn's chat published as a page."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "host_page"
    DESCRIPTION = (
        "Publishes a published HTML file as an artifact: it then runs with its scripts "
        "in the file's tab of the chat and at its own link. Only the chat's "
        "owner, and the people that the owner shares the artifact with, can open "
        "the link.\n\n"
        "Usage:\n"
        "- Build the page with the artifact skill first. Any other HTML "
        "file can load unstyled or fail as an artifact.\n"
        "- Call it one time, after you publish the first version of the file "
        "in this chat. "
        "A later version of the same file needs no call: the artifact shows the "
        "newest version.\n"
        f"- Only an HTML file of at most {HOSTED_PAGE_MAX_BYTES >> 20} MiB "
        "can be an artifact.\n"
        "- It returns the artifact's link, which ends in `/artifacts/<id>`.\n"
    )
    arguments = HostPageArguments
    display_name = "Publish artifact"
    RUNS_AGAIN = True
    approval: ToolApprovalScope | None = PAGE_HOST_APPROVAL

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "host"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(HostPageArguments, invocation.arguments)
        artifact_id = arguments.library_file_id
        # An admin can turn hosted pages off while the turn runs.
        if not load_hosted_pages_enabled():
            raise tool_error("Published artifacts are turned off.")
        try:
            with get_session_with_current_tenant() as db_session:
                file = host_own_chat_artifact__no_commit(
                    db_session,
                    artifact_id,
                    self._turn.user_id,
                    chat_id=self._turn.chat_session_id,
                )
                db_session.commit()
        except OnyxError as error:
            raise tool_error(error.detail) from error
        url = _page_url(artifact_id)
        tool_result: dict[str, JsonValue] = {
            "library_file_id": str(artifact_id),
            "name": file.name,
            "title": file.title,
        }
        content = f"The artifact runs in the file's tab of the chat and at {url}"
        return ToolResult(
            content=content,
            details=CustomToolCallSummary(
                tool_name=self.name, response_type="json", tool_result=tool_result
            ),
        )


class PublishPageArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str = Field(
        description="The artifact's new content: an HTML file in the VM, relative "
        "to the working directory or absolute."
    )
    expected_current_version: int = Field(
        description="The version_number of the artifact that you built this file "
        "from. The publish fails when the artifact has a newer one."
    )
    title: str | None = Field(
        default=None,
        description="A short title for the new version. Defaults to the "
        "current version's title.",
    )
    version_reason: str | None = Field(
        default=None,
        description="A short note on why this version exists, for the version history.",
    )


class PublishPageTool(SandboxTool):
    """Publishes a version of the page that the automation named when the run
    started. It takes no page, so a run cannot publish to another one, and it
    names the version it was built from. A lost call is not run again."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "publish_page"
    DESCRIPTION = (
        "Publishes a file from the VM as the new version of the published artifact "
        "that this automation refreshes. The artifact keeps its link, its name "
        "and its earlier versions, and everyone who opens it sees the new "
        "version.\n\n"
        "Usage:\n"
        "- It takes no artifact: a run publishes only to its automation's artifact, "
        "and it cannot publish a file as a new artifact.\n"
        "- `file` is the whole page, an HTML file of at most "
        f"{HOSTED_PAGE_MAX_BYTES >> 20} MiB. Start from the artifact's newest "
        "version, and check the file as the artifact skill says.\n"
        "- Pass the version_number that you built the file from as "
        "`expected_current_version`. If the artifact has a newer version, the "
        "call fails and changes nothing: copy the newest version, put your "
        "change in it, and publish again.\n"
        "- `title` defaults to the current version's title. `version_reason` "
        "is a short note on why the version exists.\n"
    )
    arguments = PublishPageArguments
    display_name = "Update artifact"
    sequence_group = FILE_CHANGES_SEQUENCE

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "publish"

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(PublishPageArguments, invocation.arguments)
        if not load_hosted_pages_enabled():
            raise tool_error("Published artifacts are turned off.")
        chat_session_id = self._turn.chat_session_id
        with get_session_with_current_tenant() as db_session:
            page = get_page_of_run_chat(db_session, chat_session_id)
        if page is None:
            raise tool_error(NO_PAGE_ERROR)
        if not page.task_names_it:
            raise tool_error(PAGE_CHANGED_ERROR)
        published = _publish_version(self, invocation, page.page_id, arguments)
        if published.file.version is None:
            raise RuntimeError("Bug: a published page version has no number")
        # The shared save commits the version, so the record cannot join it.
        with get_session_with_current_tenant() as db_session:
            record_page_publish__no_commit(
                db_session, chat_session_id, page.page_id, published.file.version
            )
            db_session.commit()
        return _publish_result(published)


def _publish_version(
    tool: SandboxTool,
    invocation: ToolInvocation,
    page_id: UUID,
    arguments: PublishPageArguments,
) -> PagePublish:
    """Publishes the file as the page's next version."""
    try:
        published = publish_page(
            tool.turn,
            invocation.cancellation,
            page_id,
            file=arguments.file,
            title=arguments.title,
            expected_version=arguments.expected_current_version,
            version_reason=arguments.version_reason,
        )
    except ArtifactVersionConflict as error:
        raise tool_error(
            f"The artifact is at version {error.current_version}, not the one "
            "you named; nothing changed. Copy the newest version, put your "
            "change in it and publish again with its version_number"
        ) from error
    version = published.file.version
    if version is None:
        raise RuntimeError("Bug: a published page version has no number")
    return published


def _publish_result(
    published: PagePublish,
) -> ToolResult:
    """Every page publish ends the publish card. The owner's chat gets the
    file too. An editor's chat gets the page's link and no file: the file
    would name the owner's chat and stay readable after the share ends."""
    file = published.file
    if file.artifact_id is None or file.version is None:
        raise RuntimeError("Bug: a published page version has no page or number")
    page = PublishedPageVersion(
        page_id=file.artifact_id,
        name=file.name,
        title=file.title,
        version_number=file.version,
        url=_page_url(file.artifact_id),
    )
    shown = ArtifactPublished.of([file]) if published.by_owner else page
    content = shown.model_dump_json()
    return ToolResult(
        content=content,
        details=PublishedFiles(files=[file] if published.by_owner else [], page=page),
    )


class CopyPageArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_id: UUID = Field(
        description="The published artifact's id: the last part of its link."
    )


class CopyPageTool(SandboxTool):
    """Copies the newest version of a hosted page that the turn's user can
    edit into the VM (artifact_operations.copy_page), to change it and
    publish it."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "copy_page"
    DESCRIPTION = (
        "Copies the newest version of a published artifact into the VM, to change "
        "it and publish it as the artifact's new version. It works for an artifact "
        "that the user can edit: their own artifact, or an artifact that another user "
        "shares with them as editor.\n\n"
        "Usage:\n"
        "- `page_id` is the last part of the artifact's link.\n"
        "- It returns the copy's path, `pages/<page_id>/<the artifact's file "
        "name>` in the working directory, and the artifact's version_number. "
        "Edit the copy in place, and name that number as the expected "
        "current version when you publish.\n"
        "- A second copy of the same artifact replaces the first, with the "
        "changes that you made in it.\n"
    )
    arguments = CopyPageArguments
    display_name = "Copy artifact"
    sequence_group = FILE_CHANGES_SEQUENCE
    RUNS_AGAIN = True

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "copy"

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(CopyPageArguments, invocation.arguments)
        if not load_hosted_pages_enabled():
            raise tool_error("Published artifacts are turned off.")
        return ToolResult(
            content=copy_page(self._turn, arguments.page_id).model_dump_json()
        )


def build_page_tools(
    turn: SandboxTurn, *, host: bool, publish: bool
) -> list[SandboxTool]:
    """The page tools of a turn, which gets `host` or `publish` at most.
    `host`: host a page of the chat. `publish`, in a run with a page: publish
    to that page only."""
    offered = (
        (HostPageTool, host),
        (PublishPageTool, publish),
        (CopyPageTool, publish),
    )
    return [tool(turn) for tool, wanted in offered if wanted]
