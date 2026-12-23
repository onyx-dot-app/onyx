"""The pieces an email body is made of. Each one is plain text and HTML; the
HTML comes from its template in ``templates/blocks``."""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import ClassVar
from urllib.parse import quote

from markupsafe import Markup
from pydantic import BaseModel, ConfigDict

from onyx.configs.app_configs import WEB_DOMAIN
from onyx.server.features.email_layout.template_env import render_block


class Block(BaseModel, ABC):
    """One piece of an email body. ``{placeholders}`` in its text are filled
    from the fields given at render time."""

    model_config = ConfigDict(frozen=True)

    @abstractmethod
    def as_text(self, fields: Mapping[str, str]) -> str: ...

    @abstractmethod
    def as_html(self, fields: Mapping[str, str]) -> Markup: ...


class Paragraph(Block):
    template: ClassVar[str] = "paragraph"

    text: str

    def as_text(self, fields: Mapping[str, str]) -> str:
        return self.text.format_map(fields)

    def as_html(self, fields: Mapping[str, str]) -> Markup:
        return render_block(self.template, text=self.as_text(fields))


class Note(Paragraph):
    """A quiet line, such as what to do with an email the person did not expect."""

    template = "note"


class _LinkBlock(Block):
    """Opens ``path`` on the web app. Field values in the path are URL-encoded."""

    template: ClassVar[str]

    label: str
    path: str

    def href(self, fields: Mapping[str, str]) -> str:
        encoded = {name: quote(value, safe="") for name, value in fields.items()}
        return f"{WEB_DOMAIN}{self.path.format_map(encoded)}"

    def as_text(self, fields: Mapping[str, str]) -> str:
        return f"{self.label.format_map(fields)}: {self.href(fields)}"

    def as_html(self, fields: Mapping[str, str]) -> Markup:
        return render_block(
            self.template, label=self.label.format_map(fields), href=self.href(fields)
        )


class Button(_LinkBlock):
    """The email's main action."""

    template = "button"


class Link(_LinkBlock):
    template = "link"


class Chip(_LinkBlock):
    """One of a few equal choices, quieter than a button. Chips go in ``Chips``."""

    template = "chip"


class Chips(Block):
    """A stack of chips, spaced as one block."""

    chips: tuple[Chip, ...]

    def as_text(self, fields: Mapping[str, str]) -> str:
        return "\n\n".join(chip.as_text(fields) for chip in self.chips)

    def as_html(self, fields: Mapping[str, str]) -> Markup:
        return render_block(
            "chips", chips=[chip.as_html(fields) for chip in self.chips]
        )
