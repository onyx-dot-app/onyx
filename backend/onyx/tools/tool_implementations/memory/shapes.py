"""The arguments of the memory functions. Claude models get one function for
each memory operation, with the names and arguments they are trained on;
OpenAI models get `bio`, which takes the new information in plain words."""

from typing import Annotated

from pydantic import BaseModel, Field

from onyx.secondary_llm_flows.models import RememberPlan
from onyx.tools.models import MemoryRequest, ToolArguments

_VERSION_DESCRIPTION = (
    "Pass the 12-character version token from your most recent memory_read or "
    "memory_write of this file"
)


class MemoryListArguments(BaseModel):
    cursor: str | None = Field(
        default=None,
        description=(
            "Path of the last entry from a previous call. Returns entries after "
            "this path. Use with the same path_prefix to page through a large "
            "directory."
        ),
    )
    include_preview: bool = Field(
        default=False,
        description=(
            "If true, include a one-line preview of each file's content (the "
            "frontmatter ``description:`` value, or first non-empty body line if "
            "absent). Slower — requires reading every file. Use when deciding "
            "which files to memory_read."
        ),
    )
    path_prefix: str | None = Field(
        default=None,
        description=(
            "Optional path prefix to filter results (e.g. /topics/ lists only "
            "docs under /topics/). Matching is directory-aligned: a bare prefix "
            "is treated as a directory (/topics and /topics/ are equivalent), and "
            "a file path matches nothing — use memory_read for a single file. "
            "Results are capped — narrow with a prefix or page with cursor for "
            "large stores."
        ),
    )


MAX_MEMORY_READ_PATHS = 20


class MemoryReadArguments(BaseModel):
    path: (
        str
        | Annotated[list[str], Field(min_length=1, max_length=MAX_MEMORY_READ_PATHS)]
    ) = Field(
        description=(
            "Path of the memory document to read (e.g. /topics/schedule.md), or a "
            f"list of up to {MAX_MEMORY_READ_PATHS} paths to read together in one "
            "call."
        )
    )


class MemoryWriteArguments(ToolArguments[MemoryRequest]):
    path: str = Field(
        description=(
            "Path of the document to create or update (e.g. /topics/schedule.md)."
        )
    )
    content: str = Field(
        description=(
            "Full text content to write (UTF-8). Replaces the entire document — any "
            "line you omit is deleted. Empty or whitespace-only content is rejected. "
            "Size-capped; oversized writes are rejected with the limit in the error."
        )
    )
    if_version: str = Field(
        description=(
            f"{_VERSION_DESCRIPTION}. For a file that does not yet exist (not shown "
            "in the listing), pass the literal word new (without quotes). For any "
            "file already in the listing, memory_read it first to get its version "
            "token — the listing itself does not contain version tokens. Never "
            "invent a value."
        )
    )

    def request(self) -> MemoryRequest:
        return MemoryRequest(
            command="write",
            path=self.path,
            content=self.content,
            if_version=self.if_version,
        )


class MemoryStrReplaceArguments(ToolArguments[MemoryRequest]):
    path: str = Field(
        description="Path of the memory document to edit (e.g. /topics/schedule.md)."
    )
    old_str: str = Field(
        min_length=1,
        description=(
            "Exact text to replace. Must match the file content in exactly one "
            "place, including whitespace and newlines — the edit is rejected on "
            "zero or multiple matches. Make it unique by including surrounding text."
        ),
    )
    new_str: str = Field(
        description="Replacement text. Pass an empty string to delete the matched text."
    )
    if_version: str = Field(
        description=(
            f"{_VERSION_DESCRIPTION}. Required — if you do not have one, "
            "memory_read the file first. Never invent a value."
        )
    )

    def request(self) -> MemoryRequest:
        return MemoryRequest(
            command="str_replace",
            path=self.path,
            old_str=self.old_str,
            new_str=self.new_str,
            if_version=self.if_version,
        )


class MemoryAppendArguments(ToolArguments[MemoryRequest]):
    path: str = Field(
        description=(
            "Path of the memory document to append to (e.g. /topics/schedule.md)."
        )
    )
    content: str = Field(
        min_length=1,
        description=(
            "Text to add at the end of the file (UTF-8). A newline separates it "
            "from the existing content. The merged file is size-capped; oversized "
            "results are rejected with the limit in the error."
        ),
    )
    if_version: str = Field(
        description=(
            f"{_VERSION_DESCRIPTION}, or the literal word new (without quotes) for "
            "a file that does not yet exist. Never invent a value."
        )
    )

    def request(self) -> MemoryRequest:
        return MemoryRequest(
            command="append",
            path=self.path,
            content=self.content,
            if_version=self.if_version,
        )


class MemoryDeleteArguments(ToolArguments[MemoryRequest]):
    path: str = Field(
        description="Path of the memory document to delete (e.g. /topics/schedule.md)."
    )
    if_version: str = Field(
        description=f"{_VERSION_DESCRIPTION}. Never invent a value."
    )

    def request(self) -> MemoryRequest:
        return MemoryRequest(
            command="delete", path=self.path, if_version=self.if_version
        )


class BioArguments(BaseModel):
    new_information: str = Field(
        description=(
            "The information to save, correct or forget, in plain words, such as "
            '"The user is vegetarian".'
        )
    )


class PlannedBioArguments(BioArguments):
    """A `bio` call's arguments once the remember planner planned it
    (`BioTool.complete_arguments`)."""

    plan: RememberPlan
