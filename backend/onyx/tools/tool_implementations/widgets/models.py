"""The arguments of the widget tools and their limits."""

import re
from typing import Final, Literal, get_args

from pydantic import BaseModel, Field, field_validator

# Literals, not enums: a strict tool definition needs inline argument types.
# The guide joins the modules in this order.
WidgetModule = Literal[
    "diagram", "mockup", "interactive", "data_viz", "art", "chart", "elicitation"
]
WidgetPlatform = Literal["desktop", "mobile", "unknown"]
WIDGET_MODULES: Final[tuple[WidgetModule, ...]] = get_args(WidgetModule)
WIDGET_PLATFORMS: Final[tuple[WidgetPlatform, ...]] = get_args(WidgetPlatform)

MAX_WIDGET_CODE_BYTES: Final = 64 * 1024
MAX_WIDGET_TITLE_CHARS: Final = 64
_TITLE_PATTERN: Final = re.compile(
    rf"^[a-z][a-z0-9_]{{0,{MAX_WIDGET_TITLE_CHARS - 1}}}$"
)


class WidgetGuideArguments(BaseModel):
    modules: list[WidgetModule] = Field(
        default=[],
        description="The modules of the visual that you will draw.",
    )
    platform: WidgetPlatform = Field(
        default="unknown",
        description="The user's device, when you know it.",
    )


class ShowWidgetArguments(BaseModel):
    title: str = Field(
        description=(
            "A snake_case ID, such as sales_by_region, of at most "
            f"{MAX_WIDGET_TITLE_CHARS} characters. It is also the download "
            "file name."
        ),
    )
    widget_code: str = Field(
        description=(
            "SVG markup that starts with <svg, or an HTML fragment: the "
            "content of a page body."
        ),
    )

    @field_validator("title")
    @classmethod
    def snake_case_title(cls, title: str) -> str:
        if not _TITLE_PATTERN.fullmatch(title):
            raise ValueError(
                "Use a snake_case title: a lowercase letter, then lowercase "
                f"letters, digits and underscores, at most "
                f"{MAX_WIDGET_TITLE_CHARS} characters in total, such as "
                "sales_by_region."
            )
        return title

    @field_validator("widget_code")
    @classmethod
    def bounded_code(cls, widget_code: str) -> str:
        if not widget_code.strip():
            raise ValueError("Give the SVG or HTML code of the visual.")
        size = len(widget_code.encode("utf-8"))
        if size > MAX_WIDGET_CODE_BYTES:
            raise ValueError(
                f"The code is {size // 1024} KB; the limit is "
                f"{MAX_WIDGET_CODE_BYTES // 1024} KB. Draw a simpler visual, "
                "or compute repeated parts in a script loop."
            )
        return widget_code
