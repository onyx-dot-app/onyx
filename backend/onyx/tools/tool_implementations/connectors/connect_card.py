"""The connect card of an app: the ids that an integration's authentication
failure gives the agent to show it, and which sign-ins it makes."""

from onyx.db.enums import IntegrationAuthMethod
from onyx.llm.models import ToolResult
from onyx.tools.models import (
    ConnectorAuthFailure,
    CustomToolCallSummary,
    ToolContext,
)


def with_connector_auth_note(
    failure: ToolResult, context: ToolContext, auth: ConnectorAuthFailure
) -> ToolResult:
    """`failure` with the ids that the agent's connector functions take to
    show the user a connect card (`ToolContext.connector_auth_note`). A
    program also reads them in the CallToolResult of an MCP server."""
    if context.connector_auth_note is None:
        return failure
    note = context.connector_auth_note(auth)
    details = failure.details
    return failure.model_copy(
        update={
            "content": f"{failure.content}\n{note}",
            "details": details.model_copy(
                update={
                    "call_result": {
                        **details.call_result,
                        "content": [
                            *(
                                content
                                if isinstance(
                                    content := details.call_result.get("content"),
                                    list,
                                )
                                else []
                            ),
                            {"type": "text", "text": note},
                        ],
                    }
                }
            )
            if isinstance(details, CustomToolCallSummary)
            and details.call_result is not None
            else details,
        }
    )


def card_can_connect(auth_method: IntegrationAuthMethod | None) -> bool:
    """Whether the user signs in to the integration from its card: with an
    OAuth sign-in or an API key. Any other sign-in has no connect action."""
    return auth_method in (IntegrationAuthMethod.OAUTH2, IntegrationAuthMethod.API_KEY)
