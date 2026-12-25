"""An email as body blocks with placeholders, and the data blocks that read
one person's data before it is laid out."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.email.layout.blocks import Block, Chip, Chips, Link, Paragraph, literal
from onyx.email.layout.layout import render_email
from onyx.email.layout.models import Branding, Footer, RenderedEmail


class DataBlock(BaseModel, ABC):
    """A body piece that reads data for one person when the email is resolved,
    and turns into plain blocks."""

    model_config = ConfigDict(frozen=True)

    @abstractmethod
    def resolve(self, db_session: Session, user: User) -> tuple[Block, ...]: ...


class PromptLinks(DataBlock):
    """``intro``, then one link per prompt that ``source`` returns, or one
    stack of chips, each opening a chat with the prompt filled in, then
    ``outro``. Nothing when there are no prompts."""

    intro: str
    source: Callable[[Session, User], list[str]]
    as_chips: bool = False
    outro: str | None = None

    def resolve(self, db_session: Session, user: User) -> tuple[Block, ...]:
        prompts = self.source(db_session, user)
        if not prompts:
            return ()
        links = [
            (literal(prompt), f"/app?user-prompt={quote(prompt, safe='')}")
            for prompt in prompts
        ]
        choices: tuple[Block, ...] = (
            (Chips(chips=tuple(Chip(label=label, path=path) for label, path in links)),)
            if self.as_chips
            else tuple(Link(label=label, path=path) for label, path in links)
        )
        return (
            Paragraph(text=self.intro),
            *choices,
            *([Paragraph(text=self.outro)] if self.outro else []),
        )


class EmailDefinition(BaseModel):
    """One email. ``key`` names it in logs and in the record of what was sent.
    On its own it is sent by code that handles an event."""

    model_config = ConfigDict(frozen=True)

    key: str
    subject: str
    heading: str
    body: tuple[Block | DataBlock, ...]
    # Shown after the subject in the inbox.
    preheader: str = ""
    # The footer's sentence on why the person got the email. ``{recipient}``
    # is filled with their address.
    reason: str = ""
    # True for an email the person can stop getting: it carries an unsubscribe
    # link and stops after they use it. The others are about their account.
    optional: bool = False

    def resolve(self, db_session: Session, user: User) -> "EmailDefinition":
        """This email with its data blocks turned into plain blocks for ``user``."""
        body: list[Block | DataBlock] = []
        for block in self.body:
            if isinstance(block, DataBlock):
                body.extend(block.resolve(db_session, user))
            else:
                body.append(block)
        return self.model_copy(update={"body": tuple(body)})

    def render(
        self,
        fields: Mapping[str, str],
        branding: Branding,
        recipient: str,
        unsubscribe_url: str | None = None,
    ) -> RenderedEmail:
        """Fills the placeholders and lays the email out. Data blocks must be
        resolved first."""
        blocks: list[Block] = []
        for block in self.body:
            if isinstance(block, DataBlock):
                raise RuntimeError(f"Bug: resolve email {self.key} before rendering")
            blocks.append(block)
        return render_email(
            branding,
            self.subject,
            self.heading,
            blocks,
            fields,
            Footer(
                recipient=recipient,
                reason=self.reason,
                unsubscribe_url=unsubscribe_url,
            ),
            self.preheader,
        )
