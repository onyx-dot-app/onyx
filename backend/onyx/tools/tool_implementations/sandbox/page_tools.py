from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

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
from onyx.llm.models import ToolResult
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.interface import parse_tool_arguments
from onyx.tools.models import CodeModeExposure, CustomToolCallSummary, ToolContext
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox.artifact_operations import publish_page
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactPublished,
    ArtifactVersionConflict,
    PublishedFiles,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    FILE_CHANGES_SEQUENCE,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

NO_PAGE_ERROR = "This run has no page to refresh; nothing was published"
PAGE_CHANGED_ERROR = (
    "The automation refreshes another page now, or none; nothing was "
    "published. Its next run refreshes the page that it names then"
)

PAGES_NAMESPACE = "pages"
# One line for the group of the page tools: code mode shows the first one's.
PAGES_NAMESPACE_DESCRIPTION = (
    "Host a published HTML file as a page that runs in Onyx, and read and "
    "write a page's saved data."
)


class HostPageArguments(BaseModel):
    library_file_id: UUID = Field(
        description="The published HTML file's `library_file_id`, from the publish result."
    )


class HostPageTool(SandboxTool):
    """Hosts an HTML file that the turn's chat published as a page."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "host_page"
    DESCRIPTION = (
        "Hosts a published HTML file as a page: it then runs with its scripts "
        "in the file's tab of the chat and at its own link. Only the chat's "
        "owner, and the people that the owner shares the page with, can open "
        "the link.\n\n"
        "Usage:\n"
        "- Build the page with the hosted-page skill first. Any other HTML "
        "file can load unstyled or fail as a page.\n"
        "- Call it one time, after you publish the first version of the page "
        "in this chat. "
        "A later version of the same file needs no call: the page shows the "
        "newest version.\n"
        f"- Only an HTML file of at most {HOSTED_PAGE_MAX_BYTES >> 20} MiB "
        "can be a page.\n"
        "- It returns the page's link.\n"
    )
    arguments = HostPageArguments
    display_name = "Host page"
    RUNS_AGAIN = True

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "host"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(HostPageArguments, invocation.arguments)
        artifact_id = arguments.library_file_id
        # An admin can turn hosted pages off while the turn runs.
        if not load_hosted_pages_enabled():
            raise tool_error("Hosted pages are turned off.")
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
        url = f"{WEB_DOMAIN.rstrip('/')}/pages/{artifact_id}"
        return ToolResult(
            content=f"The page runs in the file's tab of the chat and at {url}",
            details=CustomToolCallSummary(
                tool_name=self.name,
                response_type="json",
                tool_result={
                    "library_file_id": str(artifact_id),
                    "name": file.name,
                    "title": file.title,
                },
            ),
        )


class PublishPageArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str = Field(
        description="The page's new content: an HTML file in the VM, relative "
        "to the working directory or absolute."
    )
    expected_current_version: int = Field(
        description="The version_number of the page that you built this file "
        "from. The publish fails when the page has a newer one."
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
    names the version that the file was built from, so it replaces no newer one."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "publish_page"
    DESCRIPTION = (
        "Publishes a file from the VM as the new version of the hosted page "
        "that this automation refreshes. The page keeps its link, its name "
        "and its earlier versions, and everyone who opens it sees the new "
        "version.\n\n"
        "Usage:\n"
        "- It takes no page: a run publishes only to its automation's page, "
        "and it cannot host a page.\n"
        "- `file` is the whole page, an HTML file of at most "
        f"{HOSTED_PAGE_MAX_BYTES >> 20} MiB. Start from the page's newest "
        "version, and check the file as the hosted-page skill says.\n"
        "- Pass the version_number that you built the file from as "
        "`expected_current_version`. If the page has a newer version, the "
        "call fails and changes nothing: copy the newest version, put your "
        "change in it, and publish again.\n"
        "- `title` defaults to the current version's title. `version_reason` "
        "is a short note on why the version exists.\n"
    )
    arguments = PublishPageArguments
    display_name = "Publish page"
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
            raise tool_error("Hosted pages are turned off.")
        chat_session_id = self._turn.chat_session_id
        with get_session_with_current_tenant() as db_session:
            page = get_page_of_run_chat(db_session, chat_session_id)
        if page is None:
            raise tool_error(NO_PAGE_ERROR)
        if not page.task_names_it:
            raise tool_error(PAGE_CHANGED_ERROR)
        try:
            published = publish_page(
                self._turn,
                invocation.cancellation,
                page.page_id,
                file=arguments.file,
                title=arguments.title,
                expected_version=arguments.expected_current_version,
                version_reason=arguments.version_reason,
            )
        except ArtifactVersionConflict as error:
            raise tool_error(
                f"The page is at version {error.current_version}, not the one "
                "you named; nothing changed. Copy the newest version, put your "
                "change in it and publish again with its version_number"
            ) from error
        if published.version is None:
            raise RuntimeError("Bug: a published page version has no number")
        # The shared save commits the version, so the record cannot join it.
        with get_session_with_current_tenant() as db_session:
            record_page_publish__no_commit(
                db_session, chat_session_id, published.version
            )
            db_session.commit()
        return ToolResult(
            content=ArtifactPublished.of([published]).model_dump_json(),
            details=PublishedFiles(files=[published]),
        )


def build_page_tools(
    turn: SandboxTurn, *, host: bool, publish: bool
) -> list[SandboxTool]:
    """The page tools of a turn: with `host`, the tool that hosts a page of
    the turn's chat, and with `publish`, the tool that publishes the page of
    the run whose chat it is. A turn gets one of the two at most: a run with
    a page updates that page and hosts none."""
    offered = ((HostPageTool, host), (PublishPageTool, publish))
    return [tool(turn) for tool, wanted in offered if wanted]
