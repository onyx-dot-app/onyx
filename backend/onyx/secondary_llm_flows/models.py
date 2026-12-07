from typing import Literal

from pydantic import BaseModel


class DreamOperation(BaseModel):
    op: Literal["add", "update", "merge", "remove"]
    path: str
    entry: str | None = None
    # update and remove: one line; merge: two or more lines.
    old: str | list[str] | None = None
    new: str | None = None


class DreamPlan(BaseModel):
    operations: list[DreamOperation]


class DreamResult(BaseModel):
    applied: list[DreamOperation] = []
    # Each operation that was not applied, with why.
    skipped: list[str] = []
    # Exact duplicate entries removed, by path.
    duplicates_removed: dict[str, int] = {}
    input_tokens: int = 0
    output_tokens: int = 0
