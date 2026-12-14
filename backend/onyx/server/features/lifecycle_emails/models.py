"""What a lifecycle email says: a subject, a heading and body blocks."""

import html
from abc import ABC, abstractmethod
from collections.abc import Mapping
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict

from onyx.auth.email_utils import build_cta_button, build_html_email
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.constants import ONYX_DEFAULT_APPLICATION_NAME


class Block(BaseModel, ABC):
    """One piece of an email body. ``{placeholders}`` in its text are filled
    from the fields given at render time."""

    model_config = ConfigDict(frozen=True)

    @abstractmethod
    def as_text(self, fields: Mapping[str, str]) -> str: ...

    @abstractmethod
    def as_html(self, fields: Mapping[str, str]) -> str: ...


class Paragraph(Block):
    text: str

    def as_text(self, fields: Mapping[str, str]) -> str:
        return self.text.format_map(fields)

    def as_html(self, fields: Mapping[str, str]) -> str:
        return f"<p>{html.escape(self.as_text(fields))}</p>"


class Button(Block):
    """A button that opens ``path`` on the web app. Field values in the path
    are URL-encoded."""

    label: str
    path: str

    def _link(self, fields: Mapping[str, str]) -> str:
        encoded = {name: quote(value, safe="") for name, value in fields.items()}
        return f"{WEB_DOMAIN}{self.path.format_map(encoded)}"

    def as_text(self, fields: Mapping[str, str]) -> str:
        return f"{self.label.format_map(fields)}: {self._link(fields)}"

    def as_html(self, fields: Mapping[str, str]) -> str:
        button = build_cta_button(
            html.escape(self.label.format_map(fields)),
            html.escape(self._link(fields)),
        )
        return f"<p>{button}</p>"


class RenderedEmail(BaseModel):
    subject: str
    text: str
    html: str


class EmailDefinition(BaseModel):
    """One email. ``key`` names it in logs and in the record of what was sent."""

    model_config = ConfigDict(frozen=True)

    key: str
    subject: str
    heading: str
    body: tuple[Block, ...]

    def render(
        self,
        fields: Mapping[str, str] | None = None,
        application_name: str = ONYX_DEFAULT_APPLICATION_NAME,
    ) -> RenderedEmail:
        """Fills the placeholders and builds the plain-text and HTML bodies."""
        values = fields or {}
        heading = self.heading.format_map(values)
        return RenderedEmail(
            subject=self.subject.format_map(values),
            text="\n\n".join([heading, *(block.as_text(values) for block in self.body)])
            + "\n",
            html=build_html_email(
                application_name,
                html.escape(heading),
                "".join(block.as_html(values) for block in self.body),
            ),
        )
