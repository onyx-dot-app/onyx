from onyx.chat.mention_models import IntegrationMention, Mention, SkillMention
from onyx.scheduled_tasks.operations import _mentions_in_prompt


def _names(prompt: str, mentions: list[Mention]) -> list[str | None]:
    return [mention.name for mention in _mentions_in_prompt(prompt, mentions)]


def test_a_pick_stays_only_while_its_name_is_a_whole_word() -> None:
    review: list[Mention] = [SkillMention(name="review")]

    assert _names("Use /review.", review) == ["review"]
    assert _names("(/review) first", review) == ["review"]
    assert _names("Use /review-weekly", review) == []
    assert _names("Use a/review", review) == []


def test_a_longer_name_claims_its_text_first() -> None:
    picks: list[Mention] = [
        SkillMention(name="pptx"),
        SkillMention(name="pptx-notes"),
    ]

    assert _names("Make /pptx-notes", picks) == ["pptx-notes"]
    assert _names("Make /pptx and /pptx-notes", picks) == ["pptx", "pptx-notes"]


def test_an_integration_name_with_spaces_is_kept() -> None:
    drive: list[Mention] = [
        IntegrationMention(integration_id=7, name="Google Drive"),
    ]

    assert _names("Save it to /Google Drive, then stop", drive) == ["Google Drive"]
