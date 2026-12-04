from pydantic import BaseModel, JsonValue

from onyx.tools.models import ToolResultFile


class MCPResultView(BaseModel):
    """What the model reads and the chat shows, and the files of the media."""

    # Without structured content: {"tool_result": text}. With it:
    # {"structured_content": value}, plus "text" when the text says more
    # than the value's own JSON. "media" lists the media blocks in order:
    # the file each one became, or why it has none.
    payload: dict[str, JsonValue]
    files: list[ToolResultFile]


class MCPCallContinuation(BaseModel):
    """What an MCP call that waits for the user keeps to continue: the
    server's opaque request state and the round of elicitation. A call that
    waits for the user to reconnect after the user answered also keeps the
    answers (``ElicitResult`` JSON by request key) and a message that the user
    typed instead, so the call sends them once it can sign in."""

    request_state: str | None
    rounds: int
    responses: dict[str, dict[str, JsonValue]] | None = None
    typed_message: str | None = None
