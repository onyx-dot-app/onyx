from uuid import UUID

from pydantic import BaseModel, Field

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
from onyx.tools.models import CodeModeExposure, CustomToolCallSummary, ToolContext
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SandboxTool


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
    code_mode_namespace = "pages"
    code_mode_namespace_description = (
        "Host a published HTML file as a page that runs in Onyx."
    )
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
