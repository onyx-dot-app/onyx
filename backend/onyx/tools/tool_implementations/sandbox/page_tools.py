from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    HOSTED_PAGE_MAX_BYTES,
    host_own_chat_artifact__no_commit,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.models import ToolResult
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.interface import parse_tool_arguments
from onyx.tools.models import (
    CodeModeExposure,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

PAGES_NAMESPACE = "pages"
# One line for the group of the page tools: code mode shows the first one's.
PAGES_NAMESPACE_DESCRIPTION = (
    "Publish a published HTML file as an artifact that runs in Onyx."
)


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


def build_page_tools(turn: SandboxTurn, *, host: bool) -> list[SandboxTool]:
    """The page tools of a turn. `host`: host a page of the chat."""
    offered = ((HostPageTool, host),)
    return [tool(turn) for tool, wanted in offered if wanted]
