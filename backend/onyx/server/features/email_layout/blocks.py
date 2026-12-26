"""The pieces an email body is made of. Each one is plain text and HTML; the
HTML comes from its template in ``templates/blocks``."""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import ClassVar
from urllib.parse import quote, urlsplit

from markupsafe import Markup
from pydantic import BaseModel, ConfigDict

from onyx.configs.app_configs import WEB_DOMAIN
from onyx.server.features.email_layout.template_env import render_block


def literal(text: str) -> str:
    """Keeps braces in data, such as a link or a name, from reading as
    placeholders."""
    return text.replace("{", "{{").replace("}", "}}")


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
    """Opens ``path`` on the web app, or ``path`` itself when it is a full URL.
    Field values in the path are URL-encoded."""

    template: ClassVar[str]

    label: str
    path: str

    def href(self, fields: Mapping[str, str]) -> str:
        encoded = {name: quote(value, safe="") for name, value in fields.items()}
        url = self.path.format_map(encoded)
        return url if urlsplit(url).scheme else f"{WEB_DOMAIN}{url}"

    def as_text(self, fields: Mapping[str, str]) -> str:
        return f"{self.label.format_map(fields)}: {self.href(fields)}"

    def as_html(self, fields: Mapping[str, str]) -> Markup:
        return render_block(
            self.template, label=self.label.format_map(fields), href=self.href(fields)
        )


class Button(_LinkBlock):
    """The email's main action. ``show_url`` adds the address under it in the
    HTML, for a person who would rather paste it."""

    template = "button"

    show_url: bool = False

    def as_html(self, fields: Mapping[str, str]) -> Markup:
        return render_block(
            self.template,
            label=self.label.format_map(fields),
            href=self.href(fields),
            show_url=self.show_url,
        )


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


class Facts(Block):
    """Labelled values in two columns, shown as given, without placeholders."""

    rows: tuple[tuple[str, str], ...]

    def as_text(self, fields: Mapping[str, str]) -> str:  # noqa: ARG002
        return "\n".join(f"{label}: {value}" for label, value in self.rows)

    def as_html(self, fields: Mapping[str, str]) -> Markup:  # noqa: ARG002
        return render_block("facts", rows=self.rows)
