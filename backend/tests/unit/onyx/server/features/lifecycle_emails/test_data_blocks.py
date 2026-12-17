"""Data blocks read data for one person when the email is resolved, and an
email with data blocks left cannot be rendered."""

from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

from onyx.server.features.email_layout import blocks
from onyx.server.features.email_layout.blocks import Chip, Chips, Link, Paragraph
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.lifecycle_emails.models import (
    EmailDefinition,
    FromStart,
    PromptLinks,
    RangedConditionedEmail,
)

DB = MagicMock()

DOMAIN = "https://app.example.com"
USER = MagicMock()


@pytest.fixture(autouse=True)
def web_domain() -> Iterator[None]:
    with patch.object(blocks, "WEB_DOMAIN", DOMAIN):
        yield


def _email(prompts: list[str], *, as_chips: bool) -> EmailDefinition:
    return EmailDefinition(
        key="test",
        subject="s",
        heading="h",
        body=(
            PromptLinks(
                intro="Try one of these:",
                source=lambda _db, _user: prompts,
                as_chips=as_chips,
            ),
            Paragraph(text="After."),
        ),
    )


def test_prompts_become_an_intro_and_one_link_each() -> None:
    resolved = _email(["First?", "Second?"], as_chips=False).resolve(DB, USER)

    intro, first, second, after = resolved.body
    assert intro == Paragraph(text="Try one of these:")
    assert isinstance(first, Link) and isinstance(second, Link)
    assert first.as_text({}) == f"First?: {DOMAIN}/app?user-prompt=First%3F"
    assert after == Paragraph(text="After.")


def test_prompts_as_chips_become_one_stack() -> None:
    resolved = _email(["First?", "Second?"], as_chips=True).resolve(DB, USER)

    intro, chips, after = resolved.body
    assert intro == Paragraph(text="Try one of these:")
    assert isinstance(chips, Chips)
    assert [chip.label for chip in chips.chips] == ["First?", "Second?"]
    assert all(isinstance(chip, Chip) for chip in chips.chips)
    assert after == Paragraph(text="After.")


def test_no_prompts_leave_out_the_intro_too() -> None:
    resolved = _email([], as_chips=True).resolve(DB, USER)

    assert resolved.body == (Paragraph(text="After."),)


def test_the_outro_follows_the_prompts_and_goes_with_them() -> None:
    links = PromptLinks(
        intro="Try:", source=lambda _db, _user: ["First?"], outro="Or ask."
    )
    no_prompts = links.model_copy(update={"source": lambda _db, _user: []})

    assert links.resolve(DB, USER)[-1] == Paragraph(text="Or ask.")
    assert no_prompts.resolve(DB, USER) == ()


def test_braces_in_a_prompt_stay_text() -> None:
    rendered = (
        _email(["What is {name}?"], as_chips=False)
        .resolve(DB, USER)
        .render({}, onyx_branding(), "ada@example.com")
    )

    assert "What is {name}?" in rendered.text
    assert f'href="{DOMAIN}/app?user-prompt=What%20is%20%7Bname%7D%3F"' in (
        rendered.html
    )


def test_resolving_keeps_the_email_type() -> None:
    email = RangedConditionedEmail(
        key="test",
        subject="s",
        heading="h",
        body=(Paragraph(text="x"),),
        range=FromStart(from_day=1, to_day=3),
        condition=lambda _db, _user: True,
    )

    assert type(email.resolve(DB, USER)) is RangedConditionedEmail


def test_an_unresolved_email_does_not_render() -> None:
    with pytest.raises(RuntimeError, match="resolve email test"):
        _email(["x"], as_chips=True).render({}, onyx_branding(), "ada@example.com")
