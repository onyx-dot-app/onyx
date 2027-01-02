import json
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.approval_request import approved_request
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    HOSTED_PAGE_MAX_BYTES,
    host_own_chat_artifact__no_commit,
    note_page_version_published,
)
from onyx.db.models import User
from onyx.db.scheduled_task import (
    get_page_of_run_chat,
    get_run_of_chat_session,
    record_page_publish__no_commit,
)
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import (
    PAGE_HOST_ACTION,
    PAGE_PUBLISH_VERSION_ACTION,
    PAGE_REQUESTS_ACTION,
)
from onyx.integrations.page_requests import (
    PageRequestsApproval,
    PageRequestSpec,
    plan_page_requests,
    publish_page_requests__no_commit,
    same_json,
)
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.interface import parse_tool_arguments, tool_definition_from_arguments
from onyx.tools.models import (
    CodeModeExposure,
    CustomToolCallSummary,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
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

UNASKED_REQUESTS_NOTE = (
    "Its data requests were not published: only the user's approval publishes "
    "a list, and this run cannot ask the user. The artifact keeps the data "
    "requests that it had."
)

RUN_REQUESTS_ERROR = (
    "An automation cannot change the data requests of an artifact. Nothing "
    "was published. Call it again without data_requests. The user "
    "changes an artifact's data requests in a chat that is not an automation's run"
)

PAGES_NAMESPACE = "pages"
# One line for the group of the page tools: code mode shows the first one's.
PAGES_NAMESPACE_DESCRIPTION = (
    "Publish a published HTML file as an artifact that runs in Onyx, publish "
    "versions of the published artifacts that the user can edit, and read and "
    "write an artifact's saved data."
)
PAGE_HOST_APPROVAL = ToolApprovalScope(builtin_action=PAGE_HOST_ACTION)
PAGE_PUBLISH_VERSION_APPROVAL = ToolApprovalScope(
    builtin_action=PAGE_PUBLISH_VERSION_ACTION
)
# A publish of data requests asks each time: a person approves each list,
# and a turn with nobody to ask is refused.
PAGE_REQUESTS_APPROVAL = ToolApprovalScope(builtin_action=PAGE_REQUESTS_ACTION)


def _page_url(page_id: UUID) -> str:
    return f"{WEB_DOMAIN.rstrip('/')}/artifacts/{page_id}"


def _is_run_chat(db_session: Session, turn: SandboxTurn) -> bool:
    """Whether the turn's chat is the chat of an automation's run. Only a
    person publishes data requests, so such a chat never does, also when
    its owner would approve the card later."""
    return (
        get_run_of_chat_session(db_session, turn.chat_session_id, turn.user_id)
        is not None
    )


def _requests_card(
    turn: SandboxTurn, page_id: UUID, specs: list[PageRequestSpec]
) -> ToolApprovalDetails | None:
    """The publish card of a call that names `specs` as the data requests of
    the page. None: the page has this list, or the call runs and reports
    what is wrong with it."""
    try:
        with get_session_with_current_tenant() as db_session:
            user = fetch_user_by_id(db_session, turn.user_id)
            # No card in a run's chat: the call runs and refuses the list.
            if user is None or _is_run_chat(db_session, turn):
                return None
            plan = plan_page_requests(db_session, page_id, user, specs)
    except (ToolCallException, OnyxError):
        return None
    except Exception:
        logger.exception("Could not read the data requests of a page tool call")
        return None
    if plan is None:
        return None
    return ToolApprovalDetails(
        display_name="Publish data requests",
        payload=plan.model_dump(mode="json"),
        builtin_action=PAGE_REQUESTS_ACTION,
    )


def _approved_requests(
    db_session: Session,
    turn: SandboxTurn,
    page_id: UUID,
    specs: list[PageRequestSpec],
    approval_id: str | None,
    *,
    asks: bool,
) -> tuple[User, PageRequestsApproval | None] | None:
    """The turn's user and the list of the call as that user approved it. No
    list: the page has it already. An approval counts only when it is the
    publish card of exactly this page, this version and this list as Onyx
    resolves it now. A hook's card for a call with no new list is no publish
    card. None: the list
    is new and the turn runs without asking (`asks` is False), so nobody
    approved it."""
    if _is_run_chat(db_session, turn):
        raise tool_error(RUN_REQUESTS_ERROR)
    user = fetch_user_by_id(db_session, turn.user_id)
    if user is None:
        raise tool_error("The user was not found.")
    plan = plan_page_requests(db_session, page_id, user, specs)
    if plan is None:
        return user, None
    if not asks:
        return None
    approved = approved_request(db_session, approval_id, PAGE_REQUESTS_APPROVAL)
    if approved is None or not same_json(
        approved.arguments, plan.model_dump(mode="json")
    ):
        raise tool_error(
            "The user did not approve these data requests for this version "
            "of the artifact. A new call asks the user."
        )
    return user, plan


class HostPageArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    library_file_id: UUID = Field(
        description="The published HTML file's `library_file_id`, from the publish result."
    )
    data_requests: list[PageRequestSpec] | None = Field(
        default=None,
        description="The whole list of the artifact's data requests. Leave it out "
        "to keep the list that the artifact has. An empty list removes every "
        "request.",
    )


class HostPageTool(SandboxTool):
    """Hosts an HTML file that the turn's chat published as a page, and
    publishes the page's data requests after the user approved their list."""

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
        "- `data_requests` gives the artifact live data. Each request is one read "
        "action of an app that the user connected, with fixed arguments. The "
        "artifact asks for a request by its name, and the request runs on the "
        "login of the artifact's owner for everyone who opens the artifact. Use it "
        "only for a page that reads its data requests as the artifact "
        "skill describes.\n"
        "- The user approves each new list of data requests on a card. To "
        "change the requests, call it again with the whole new list. A later "
        "version of the file keeps the list.\n"
        "- In a run of an automation, leave `data_requests` out: a run cannot "
        "change an artifact's data requests.\n"
    )
    arguments = HostPageArguments
    display_name = "Publish artifact"
    RUNS_AGAIN = True
    approval: ToolApprovalScope | None = PAGE_HOST_APPROVAL

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "host"

    def tool_definition(self) -> ToolDefinition:
        # A strict definition takes no list of objects.
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )

    def approval_details(
        self,
        arguments: dict[str, JsonValue],
        *,
        run_id: str,  # noqa: ARG002
        call_id: str,  # noqa: ARG002
    ) -> ToolApprovalDetails | None:
        try:
            parsed = parse_tool_arguments(HostPageArguments, arguments)
        except ToolCallException:
            # The call runs and reports what is wrong with its arguments.
            return None
        if parsed.data_requests is None:
            return None
        return _requests_card(self._turn, parsed.library_file_id, parsed.data_requests)

    def _publish_requests(
        self,
        db_session: Session,
        artifact_id: UUID,
        specs: list[PageRequestSpec],
        approval_id: str | None,
    ) -> list[str] | None:
        """Stores the list of the call after the user approved it, and
        returns the names of the page's data requests. A call whose list the
        page already has stores nothing. None: the turn runs without asking,
        so nobody approved the new list and the page keeps the list that it
        has."""
        found = _approved_requests(
            db_session,
            self._turn,
            artifact_id,
            specs,
            approval_id,
            asks=self.approval is not None,
        )
        if found is None:
            return None
        user, plan = found
        if plan is None:
            return [spec.name for spec in specs]
        publish_page_requests__no_commit(db_session, plan, approver=user)
        return [request.name for request in plan.requests]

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
                data_requests = (
                    None
                    if arguments.data_requests is None
                    else self._publish_requests(
                        db_session,
                        artifact_id,
                        arguments.data_requests,
                        invocation.approval_id,
                    )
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
        if arguments.data_requests is not None and data_requests is None:
            content += f". {UNASKED_REQUESTS_NOTE}"
        if data_requests is not None:
            tool_result["data_requests"] = list(data_requests)
            content += (
                f". Its data requests: {', '.join(data_requests)}."
                if data_requests
                else ". It has no data requests."
            )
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
    requests: PageRequestsApproval | None = None,
) -> PagePublish:
    """Publishes the file as the page's next version. `requests`: the list
    that the turn's user approved for the version before, stored for the new
    one. It runs on the owner's login, whoever published it."""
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
    if requests is not None:
        try:
            with get_session_with_current_tenant() as db_session:
                approver = fetch_user_by_id(db_session, tool.turn.user_id)
                if approver is None:
                    raise tool_error("The user was not found.")
                publish_page_requests__no_commit(
                    db_session,
                    requests.model_copy(update={"version": version}),
                    approver=approver,
                )
                db_session.commit()
        except OnyxError as error:
            raise tool_error(
                f"Version {version} of the artifact is published with the data "
                "requests that the artifact had. The new data requests were not "
                f"stored: {error.detail}"
            ) from error
    try:
        note_page_version_published(
            page_id, tool.turn.user_id, arguments.expected_current_version, version
        )
    except Exception:
        # The version is live: a lost notice must not read as a failed publish.
        logger.exception("Could not tell the owner of page %s of its version", page_id)
    return published


def _publish_result(
    published: PagePublish,
    data_requests: list[str] | None = None,
    *,
    unasked: bool = False,
) -> ToolResult:
    """Every page publish ends the publish card. The owner's chat gets the
    file too. An editor's chat gets the page's link and no file: the file
    would name the owner's chat and stay readable after the share ends.
    `data_requests`: the names of the list that the call named. `unasked`:
    the call named a new list in a turn that cannot ask the user."""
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
    if data_requests is not None:
        named: dict[str, JsonValue] = {
            **shown.model_dump(mode="json"),
            "data_requests": list(data_requests),
        }
        content = json.dumps(named)
    if unasked:
        content = json.dumps(
            {**shown.model_dump(mode="json"), "note": UNASKED_REQUESTS_NOTE}
        )
    return ToolResult(
        content=content,
        details=PublishedFiles(files=[file] if published.by_owner else [], page=page),
    )


class PublishPageVersionArguments(PublishPageArguments):
    page_id: UUID = Field(
        description="The published artifact's id: the last part of its link, and the "
        "`page_id` of the artifact's copy."
    )
    data_requests: list[PageRequestSpec] | None = Field(
        default=None,
        description="The whole list of the artifact's data requests. Leave it out "
        "to keep the list that the artifact has. An empty list removes every "
        "request.",
    )


class PublishPageVersionTool(SandboxTool):
    """Publishes a version of a hosted page that the turn's user can edit,
    by the page's id. A publish is not idempotent, so a call that a lost
    server left running is not run again."""

    rank = ToolRank.PUBLISHED_FILES
    NAME = "publish_page_version"
    DESCRIPTION = (
        "Publishes a file from the VM as the new version of a published artifact "
        "that the user can edit: their own artifact, or an artifact that another user "
        "shares with them as editor. The artifact keeps its link, its name and "
        "its earlier versions, and everyone who opens it sees the new "
        "version at once.\n\n"
        "Usage:\n"
        "- Copy the artifact into the VM first, with the operation that copies a "
        "published artifact, and put the change in that copy.\n"
        "- `file` is the whole page, an HTML file of at most "
        f"{HOSTED_PAGE_MAX_BYTES >> 20} MiB. Check it as the artifact "
        "skill says.\n"
        "- Pass the version_number of the copy as `expected_current_version`. "
        "If the artifact has a newer version, the call fails and changes "
        "nothing: copy the artifact again, put your change in it, and publish "
        "again.\n"
        "- `title` defaults to the current version's title. `version_reason` "
        "is a short note on why the version exists.\n"
        "- `data_requests` changes the artifact's data requests, as for the "
        "operation that publishes a file as an artifact: the whole new list, which the user "
        "approves on a card. Leave it out to keep the list. The requests run "
        "on the login of the artifact's owner at once, also when another user "
        "publishes the list, and Onyx tells the owner of the change.\n"
    )
    arguments = PublishPageVersionArguments
    display_name = "Publish artifact version"
    sequence_group = FILE_CHANGES_SEQUENCE
    approval: ToolApprovalScope | None = PAGE_PUBLISH_VERSION_APPROVAL

    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PAGES_NAMESPACE
    code_mode_namespace_description = PAGES_NAMESPACE_DESCRIPTION
    code_mode_function = "publish_version"

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    def tool_definition(self) -> ToolDefinition:
        # A strict definition takes no list of objects.
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )

    def approval_details(
        self,
        arguments: dict[str, JsonValue],
        *,
        run_id: str,  # noqa: ARG002
        call_id: str,  # noqa: ARG002
    ) -> ToolApprovalDetails | None:
        try:
            parsed = parse_tool_arguments(PublishPageVersionArguments, arguments)
        except ToolCallException:
            # The call runs and reports what is wrong with its arguments.
            return None
        if parsed.data_requests is None:
            return None
        return _requests_card(self._turn, parsed.page_id, parsed.data_requests)

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(
            PublishPageVersionArguments, invocation.arguments
        )
        if not load_hosted_pages_enabled():
            raise tool_error("Published artifacts are turned off.")
        specs = arguments.data_requests
        requests: PageRequestsApproval | None = None
        unasked = False
        if specs is not None:
            # Before the file's version: a list without its approval publishes nothing.
            try:
                with get_session_with_current_tenant() as db_session:
                    found = _approved_requests(
                        db_session,
                        self._turn,
                        arguments.page_id,
                        specs,
                        invocation.approval_id,
                        asks=self.approval is not None,
                    )
                    unasked = found is None
                    requests = None if found is None else found[1]
            except OnyxError as error:
                raise tool_error(error.detail) from error
        return _publish_result(
            _publish_version(self, invocation, arguments.page_id, arguments, requests),
            None if specs is None or unasked else [spec.name for spec in specs],
            unasked=unasked,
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
    `host`: host a page of the chat, and publish to any page that the user
    can edit. `publish`, in a run with a page: publish to that page only."""
    offered = (
        (HostPageTool, host),
        (PublishPageVersionTool, host),
        (PublishPageTool, publish),
        (CopyPageTool, host or publish),
    )
    return [tool(turn) for tool, wanted in offered if wanted]
