"""builder_lookup: the user's scheduled tasks and the integrations that a
task or a plugin can use, for the ids that the save tools take."""

import json

from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationKind
from onyx.db.integration_policy import list_task_integration_links
from onyx.db.models import User
from onyx.db.scheduled_task import list_scheduled_tasks_for_user
from onyx.integrations.craft import list_task_integration_views
from onyx.integrations.service import list_member_integrations
from onyx.llm.models import ToolResult
from onyx.server.features.scheduled_tasks.schedule import human_readable
from onyx.tools.constants import (
    BUILDER_LOOKUP_TOOL_NAME,
    SCHEDULED_TASK_SAVE_TOOL_NAME,
    SKILL_SAVE_TOOL_NAME,
)
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.builder.base import BuilderTool
from onyx.tools.tool_implementations.builder.models import LookupArgs
from onyx.utils.url import mcp_server_url_problem

DESCRIPTION = f"""Read the user's scheduled tasks and integrations. Use it for \
the ids that {SKILL_SAVE_TOOL_NAME} and {SCHEDULED_TASK_SAVE_TOOL_NAME} take; \
never guess an id or a URL. It saves nothing.

- kind "tasks": each task's id, name, status, schedule in UTC, prompt and \
integration settings.
- kind "integrations": the integrations a task can use: id, name, kind, status \
and action keys. An MCP integration also has the server_url that a plugin's \
.mcp.json may use."""


def mcp_integration_urls(user: User, db_session: Session) -> dict[int, str]:
    """The server URL of each MCP integration that the user can see, when it
    holds no credential or variable."""
    return {
        integration.id: integration.server_url
        for integration in list_member_integrations(user, db_session)
        if integration.kind is IntegrationKind.MCP
        and integration.server_url is not None
        and mcp_server_url_problem(integration.server_url) is None
    }


class BuilderLookupTool(BuilderTool[LookupArgs]):
    arguments = LookupArgs

    @property
    def name(self) -> str:
        return BUILDER_LOOKUP_TOOL_NAME

    @property
    def description(self) -> str:
        return DESCRIPTION

    def _run(
        self,
        invocation: ToolInvocation,
        context: ToolContext,  # noqa: ARG002
    ) -> ToolResult:
        args = self.parse(invocation.arguments)
        with get_session_with_current_tenant() as db_session:
            value: list[JsonValue]
            if args.kind == "tasks":
                value = [
                    {
                        "id": str(task.id),
                        "name": task.name,
                        "status": task.status.value.lower(),
                        "schedule": f"{human_readable(task.cron_expression)} (UTC)",
                        "prompt": task.prompt,
                        "integrations": [
                            {
                                "integration_id": link.integration_id,
                                "action_settings": link.action_settings,
                            }
                            for link in list_task_integration_links(db_session, task.id)
                        ],
                    }
                    for task in list_scheduled_tasks_for_user(
                        db_session=db_session, user_id=self.user.id
                    )
                ]
            else:
                urls = mcp_integration_urls(self.user, db_session)
                value = [
                    {
                        "id": view.id,
                        "name": view.name,
                        "kind": view.kind.value,
                        "status": view.status.state.value,
                        "action_keys": [action.key for action in view.actions],
                        **({"server_url": urls[view.id]} if view.id in urls else {}),
                    }
                    for view in list_task_integration_views(db_session, self.user, None)
                ]
        return ToolResult(content=json.dumps(value, ensure_ascii=False))
