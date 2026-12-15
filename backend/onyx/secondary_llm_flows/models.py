from pydantic import BaseModel

from onyx.tools.models import MemoryArguments


class DreamCommand(MemoryArguments):
    # The numbers of the chats the change comes from, as the prompt shows
    # them; the lines it adds link to these chats.
    chats: list[int] = []


class DreamPlan(BaseModel):
    # Memory tool commands; a dream may only append and replace entries.
    commands: list[DreamCommand]


class DreamResult(BaseModel):
    applied: list[DreamCommand] = []
    # Each command that was not applied, with why.
    skipped: list[str] = []
    input_tokens: int = 0
    output_tokens: int = 0
