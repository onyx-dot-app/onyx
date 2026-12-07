from pydantic import BaseModel

from onyx.tools.models import MemoryArguments


class DreamPlan(BaseModel):
    # Memory tool commands; a dream may only append and replace entries.
    commands: list[MemoryArguments]


class DreamResult(BaseModel):
    applied: list[MemoryArguments] = []
    # Each command that was not applied, with why.
    skipped: list[str] = []
    input_tokens: int = 0
    output_tokens: int = 0
