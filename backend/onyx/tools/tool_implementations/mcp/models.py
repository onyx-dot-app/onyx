from pydantic import BaseModel, JsonValue

from onyx.tools.models import ToolResultFile


class MCPResultView(BaseModel):
    """What the model reads and the chat shows, and the files of the media."""

    # Without structured content: {"tool_result": text}. With it:
    # {"structured_content": value}, plus "text" when the text says more
    # than the value's own JSON. "media" lists the media blocks in order:
    # the name, type and ID of the file each one became (with the text of a
    # text file), or why it has none.
    payload: dict[str, JsonValue]
    files: list[ToolResultFile]
    # What a code mode program gets: `program_call_result`.
    call_result: dict[str, JsonValue]


class SavedFile(BaseModel):
    """A file that Onyx saved from an MCP tool result: the reference that the
    model and code mode programs get (file_references.py)."""

    file_id: str | None = None
    filename: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    # Why Onyx did not save the file.
    error: str | None = None
