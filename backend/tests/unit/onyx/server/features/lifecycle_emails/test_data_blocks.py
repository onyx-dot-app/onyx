"""Data blocks read data for one person when the email is resolved, and an
email with data blocks left cannot be rendered."""

from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

from onyx.server.features.lifecycle_emails import models
from onyx.server.features.lifecycle_emails.models import (
    Button,
    EmailDefinition,
    FromStart,
    Link,
    Paragraph,
    PromptLinks,
    RangedConditionedEmail,
)

DB = MagicMock()

DOMAIN = "https://app.example.com"
USER = MagicMock()


@pytest.fixture(autouse=True)
def web_domain() -> Iterator[None]:
    with patch.object(models, "WEB_DOMAIN", DOMAIN):
        yield


def _email(prompts: list[str], *, as_buttons: bool) -> EmailDefinition:
    return EmailDefinition(
        key="test",
        subject="s",
        heading="h",
        body=(
            PromptLinks(
                intro="Try one of these:",
                source=lambda _db, _user: prompts,
                as_buttons=as_buttons,
            ),
            Paragraph(text="After."),
        ),
    )


@pytest.mark.parametrize(("as_buttons", "kind"), [(True, Button), (False, Link)])
def test_prompts_become_an_intro_and_one_block_each(
    as_buttons: bool, kind: type
) -> None:
    resolved = _email(["First?", "Second?"], as_buttons=as_buttons).resolve(DB, USER)

    intro, first, second, after = resolved.body
    assert intro == Paragraph(text="Try one of these:")
    assert isinstance(first, kind) and isinstance(second, kind)
    assert isinstance(first, (Button, Link))
    assert first.as_text({}) == f"First?: {DOMAIN}/app?user-prompt=First%3F"
    assert after == Paragraph(text="After.")


def test_no_prompts_leave_out_the_intro_too() -> None:
    resolved = _email([], as_buttons=True).resolve(DB, USER)

    assert resolved.body == (Paragraph(text="After."),)


def test_the_outro_follows_the_prompts_and_goes_with_them() -> None:
    links = PromptLinks(
        intro="Try:", source=lambda _db, _user: ["First?"], outro="Or ask."
    )
    no_prompts = links.model_copy(update={"source": lambda _db, _user: []})

    assert links.resolve(DB, USER)[-1] == Paragraph(text="Or ask.")
    assert no_prompts.resolve(DB, USER) == ()


def test_braces_in_a_prompt_stay_text() -> None:
    rendered = _email(["What is {name}?"], as_buttons=False).resolve(DB, USER).render()

    assert "What is {name}?" in rendered.text
    assert (
        f'<a href="{DOMAIN}/app?user-prompt=What%20is%20%7Bname%7D%3F">'
        in rendered.html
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
        _email(["x"], as_buttons=True).render()
