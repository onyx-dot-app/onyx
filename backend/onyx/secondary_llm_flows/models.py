from pydantic import BaseModel

from onyx.tools.models import MemoryArguments


class DreamCommand(MemoryArguments):
    # The numbers of the chats the change comes from, as the prompt shows
    # them; the lines it adds link to these chats.
    chats: list[int] = []


class DreamPlan(BaseModel):
    # Memory changes; a dream may only append and replace entries.
    commands: list[DreamCommand]


class DreamResult(BaseModel):
    applied: list[DreamCommand] = []
    # Each command that was not applied, with why.
    skipped: list[str] = []
    input_tokens: int = 0
    output_tokens: int = 0


class RememberPlan(BaseModel):
    """The memory changes that the remember planner made for one `bio` call.
    The call runs them only while each file it names is still at the version
    the planner read."""

    commands: list[MemoryArguments]
    # The version token of each file that a command names, as the planner read
    # it; None for a file that did not exist.
    versions: dict[str, str | None] = {}
    # The entries the plan removes and the entries that replace them, which
    # the approval card shows; a plan with no removals asks nothing.
    removes: list[str] = []
    replaces_with: list[str] = []
