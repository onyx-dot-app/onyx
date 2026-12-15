from typing import Literal

from pydantic import BaseModel

from onyx.tools.models import MemoryRequest


class MemoryPlanCommand(BaseModel):
    """One memory change in a plan of the remember planner or the daily
    memory pass, as the model writes it. create makes a file with `content`;
    str_replace replaces `old_str`, found once, with `new_str` (empty
    deletes); append adds `content` as lines at the end, making the file
    when needed; delete removes a file. `path` is relative to the memory
    folder, such as MEMORY.md or projects/onyx.md."""

    command: Literal["create", "str_replace", "append", "delete"]
    path: str | None = None
    content: str | None = None
    old_str: str | None = None
    new_str: str | None = None

    def request(self) -> MemoryRequest:
        return MemoryRequest(
            command=self.command,
            path=self.path,
            content=self.content,
            old_str=self.old_str,
            new_str=self.new_str,
        )


class DreamCommand(MemoryPlanCommand):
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

    commands: list[MemoryPlanCommand]
    # The version token of each file that a command names, as the planner read
    # it; None for a file that did not exist.
    versions: dict[str, str | None] = {}
    # The entries the plan removes and the entries that replace them, which
    # the approval card shows; a plan with no removals asks nothing.
    removes: list[str] = []
    replaces_with: list[str] = []
