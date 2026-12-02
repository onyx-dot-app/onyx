"""What the builder tools tell the model when a call fails: JSON that names
each wrong file or field."""

import json

from pydantic import BaseModel, ValidationError

from onyx.tools.models import ToolCallException


class BuilderError(BaseModel):
    file: str | None = None
    field: str | None = None
    message: str


def refusal(
    errors: BuilderError | list[BuilderError] | ValidationError,
) -> ToolCallException:
    """An "invalid" result, with one error per Pydantic error."""
    if isinstance(errors, ValidationError):
        errors = [
            BuilderError(
                field=".".join(map(str, error["loc"])) or None, message=error["msg"]
            )
            for error in errors.errors(include_input=False, include_url=False)
        ]
    elif isinstance(errors, BuilderError):
        errors = [errors]
    text = json.dumps(
        {
            "outcome": "invalid",
            "errors": [error.model_dump(exclude_none=True) for error in errors],
        },
        ensure_ascii=False,
    )
    return ToolCallException(text, text)
